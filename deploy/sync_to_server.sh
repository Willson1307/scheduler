#!/usr/bin/env bash
# sync_to_server.sh —— 把本地 main 代码同步到腾讯云试用服务器（TRIAL-SYNC-2）
#
# 做四件事（幂等，可重复跑）：
#   1. 备份服务器 data/（data.bak.<时间戳>），失败可回滚
#   2. tar over ssh 同步代码（src web scripts tests docs deploy + 根文档；不含 .git / data）
#   3. 写 systemd user unit（**不钉 today**，运行期跟系统日期走）+ reload/restart
#   4. enable-linger + 复验 + 服务器侧自检 + 外网连通性（3 次 curl）
# ⛔ 本脚本**不再**重建库、不再重置账号口令（2026-12-06 移出，见第 3 节注释）。
#
# 用法：
#   bash deploy/sync_to_server.sh
# 可覆盖：
#   SCHEDULER_HOST=106.53.214.131  SCHEDULER_SSH_KEY=$HOME/.ssh/wb_deploy
#   日期不在此脚本配置：systemd unit 不写 today，交给系统日期；
#   要复现固定日期请用命令行 --today。
#
# 通道：tar over ssh（唯一实测可用）；rsync 本机未装、服务器私有库无凭据、不 git clone。
set -euo pipefail

# ── 可配置 ──────────────────────────────────────────────
HOST="${SCHEDULER_HOST:-106.53.214.131}"
SSH_USER="ubuntu"
KEY="${SCHEDULER_SSH_KEY:-$HOME/.ssh/wb_deploy}"
REMOTE_ROOT="/home/ubuntu/scheduler"
UNIT_NAME="scheduler-trial"
TRIAL_PORT="8000"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

SSH=(ssh -o StrictHostKeyChecking=no -o ConnectTimeout=15 -i "$KEY" "$SSH_USER@$HOST")

PY_LOCAL="python3"; command -v python3 >/dev/null 2>&1 || PY_LOCAL="python"

log()  { printf '\033[1;32m[+]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

BACKUP_DIR=""

rollback_data() {
  [ -n "$BACKUP_DIR" ] || return 0
  warn "回滚 data/（$BACKUP_DIR → data）"
  "${SSH[@]}" "cd '$REMOTE_ROOT' && rm -rf data && mv '$BACKUP_DIR' data" \
    || warn "回滚失败，请手工：cd $REMOTE_ROOT && rm -rf data && mv $BACKUP_DIR data"
}

# ── 0. 预检 ─────────────────────────────────────────────
log "预检：SSH 通道"
"${SSH[@]}" "echo SSH_OK_\$(whoami)" | grep -q "SSH_OK_$SSH_USER" \
  || die "SSH 不通（检查 KEY=$KEY / 用户 $SSH_USER / 主机 $HOST）"

cd "$REPO"
BRANCH="$(git branch --show-current 2>/dev/null || echo '(no-git)')"
log "预检：本地分支 = $BRANCH"
[ "$BRANCH" = "main" ] || warn "当前分支非 main，同步的是本地工作区内容（如需 main，先 git checkout main）"
git diff --quiet && git diff --cached --quiet || warn "工作区有未提交改动，仍会同步当前文件内容"

# ── 1. 备份服务器 data/ ──────────────────────────────────
TS="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="data.bak.$TS"
log "备份服务器 data/ → $BACKUP_DIR"
"${SSH[@]}" "cd '$REMOTE_ROOT' && cp -a data '$BACKUP_DIR'" || die "备份 data/ 失败，中止"
# 2026-12-06：备份轮转 —— 只留最近 5 份。每份约 7M，之前没有任何清理，
# 部署次数多了会把磁盘慢慢吃掉（.bak 目录本身也在 data/ 之外，不影响服务）。
"${SSH[@]}" "cd '$REMOTE_ROOT' && ls -dt data.bak.* 2>/dev/null | tail -n +6 | xargs -r rm -rf" \
  || log "WARN 旧备份清理失败（不阻断部署）"

# ── 2. 同步代码（不含 .git / data）────────────────────────
log "同步代码（tar over ssh）"
tar -czf - -C "$REPO" src web scripts tests docs deploy AGENTS.md README.md requirements.txt \
  | "${SSH[@]}" "cd '$REMOTE_ROOT' && tar -xzf -" \
  || { rollback_data; die "代码同步失败（已回滚 data/）"; }

# ── 3. （已移除）重建试用库 / 重置口令 ─────────────────────
# 🔴 2026-12-06（卡 fix/ui-cleanup-and-deploy）：非试用期，部署**不再**重建库、
#    不再重置任何账号口令。原第 3、4 步会调用 build_trial_org.py 清空 trial.db、
#    并把 13 个账号口令全部作废 —— 对已投产的库是数据事故（真实试用数据是
#    章程第八条(六)的资格证据）。
#    如确需重建，属独立运维动作（用 scripts/build_trial_org.py 手工执行），不在本脚本内。
#    本脚本只做：备份 data/ → 同步代码 → 重启 → 自检 → 回滚。

# ── 4. 写 systemd user unit ─────────────────────────────
# 🔴 日期**不写进 unit**（2026-11-12 起）：钉死会让服务器上的「今天」停在部署
#    那天，第二天起老师看到的日期就是错的且不报错。交给系统日期。

# 🔴 2026-11-11：把「服务器上有没有 .env.local」打出来。
#    没有 = 问答走手册原文（retrieval），属**正常**状态，不是故障；
#    有 = 问答会走 LLM 润色（mode="llm"）。两句话写清楚，避免把
#    「没配」误判成「配了但坏了」，也避免把「没配」当成缺陷去排查。
ENV_STATE="$("${SSH[@]}" "[ -f '$REMOTE_ROOT/.env.local' ] && echo present || echo absent" 2>/dev/null || echo unknown)"
log "服务器 .env.local: $ENV_STATE（absent = 问答只答手册原文，正常；present = 会走 LLM 润色）"
UNIT_CONTENT="$(cat <<EOF
[Unit]
Description=Scheduler Trial Server (TRIAL-SYNC-2)
After=network.target

[Service]
WorkingDirectory=$REMOTE_ROOT
# 🔴 2026-11-12：**不再写 Environment=SCHEDULER_TODAY=...**
#    原因：钉死后服务器上的「今天」会停在上次部署那天，第二天起老师看到的
#    日期就是错的（实测 11/12 部署后 health 仍报 server_date=2026-11-11）。
#    日期每天都要准，所以交给系统日期；演示要复现固定日期时用命令行 --today。
# 🔴 2026-11-11（feat/llm-config）：LLM 问答层的三件套（BASE/KEY/MODEL）只从
#    os.environ 读（b_llm_client.py）。没有这一行，写在 .env.local 里的配置
#    进程根本看不到 → 问答永远停在 mode="retrieval" 且**不报任何错**
#    （典型静默失效：功能在、只是变笨）。
#    前面的 `-` 是「文件不存在也不报错」：没配 LLM 的机器必须仍能起服，
#    不配 = 不启用（AGENTS §4.1 跨人契约）。
EnvironmentFile=-$REMOTE_ROOT/.env.local
ExecStart=/usr/bin/python3 $REMOTE_ROOT/scripts/run_server.py --host :: --port $TRIAL_PORT --db $REMOTE_ROOT/data/trial.db
Restart=always
RestartSec=5
StandardOutput=append:/home/ubuntu/server.log
StandardError=append:/home/ubuntu/server.log

[Install]
WantedBy=default.target
EOF
)"
printf '%s\n' "$UNIT_CONTENT" \
  | "${SSH[@]}" "mkdir -p ~/.config/systemd/user && cat > ~/.config/systemd/user/$UNIT_NAME.service" \
  || die "写 unit 失败"

# ── 5. reload + restart（SSH 进去就是 ubuntu，走 user bus）──
log "daemon-reload + restart"
"${SSH[@]}" "systemctl --user daemon-reload && systemctl --user restart $UNIT_NAME" \
  || die "restart 失败（若 Failed to connect to bus，检查是否非 ubuntu 身份）"

# ── 6. enable-linger + 复验 ──────────────────────────────
log "enable-linger + 复验"
"${SSH[@]}" "sudo loginctl enable-linger $SSH_USER 2>/dev/null || true; loginctl show-user $SSH_USER | grep -i linger" \
  || warn "linger 复验失败"

# ── 7. 等 health + 服务器侧自检 ───────────────────────────
log "等待服务就绪"
for i in $(seq 1 15); do
  code="$("${SSH[@]}" "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:$TRIAL_PORT/api/health" 2>/dev/null || echo 000)"
  [ "$code" = "200" ] && break
  sleep 2
done
"${SSH[@]}" "curl -s http://127.0.0.1:$TRIAL_PORT/api/health" || true
echo

log "服务器侧自检：trial_smoke.py"
"${SSH[@]}" "cd '$REMOTE_ROOT' && python3 deploy/trial_smoke.py" || warn "trial_smoke 有红项（见上）"

log "服务器侧自检：doctor.py"
"${SSH[@]}" "cd '$REMOTE_ROOT' && python3 scripts/doctor.py" || warn "doctor 有红项"

log "服务器侧自检：smoke.py --offline"
"${SSH[@]}" "cd '$REMOTE_ROOT' && python3 scripts/smoke.py --offline" || warn "smoke 有红项"

# ── 8. 外网连通性（本机 → 公网 IP，3 次）──────────────────
log "外网连通性（本机 → $HOST:$TRIAL_PORT，3 次）"
ok=0
for i in 1 2 3; do
  code="$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' "http://$HOST:$TRIAL_PORT/api/health" 2>/dev/null || echo 000)"
  [ "$code" = "200" ] && ok=$((ok + 1))
  log "第 $i 次 http_code=$code"
done
[ "$ok" = "3" ] || warn "外网 3 次非全 200（$ok/3），请检查防火墙/端口，勿只看 systemctl status"

log "完成。口令表位置（本地，不入库）：$REPO/data/trial-passwords.txt"
log "服务器备份：$REMOTE_ROOT/$BACKUP_DIR（确认无误后可手工删除）"

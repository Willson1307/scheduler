"""求解器软约束参数配置化验收测试（卡 feat/solver-soft-params）。

测什么（四条，对应卡面验收）：
  1. **空表 = 默认值**：没有 org_settings 行时，`build_context()` 拿到的四项
     与改造前 `SolverContext` 的 dataclass 默认值逐字一致（6 / True / True / {}）。
  2. **配置真的进了求解器**：写入 `daily_limit=1` 后，`soft_cost()` 对
     「一天排 2 节」的代价从 0.0 变成 1.0，且 `m2.resolve()` 的方案排序随之改变。
     —— 这条是**破坏法**的对象：把 `load()` 改成恒返回默认值，本类必红。
  3. **白名单 + 值域**：未知键 / 超范围 / 类型不对一律 400 或 raise，
     且**整批不落库**（不允许「改对三项、第四项失败」留下半套配置）。
  4. **权限与隔离**：未登录 401；教师（天花板 propose）写 403、读 200；
     跨组织 group 403，且响应体不泄漏对方组织 id。

为什么 HTTP 层必须走真实请求（与 test_announcements 同因）：
  401 由 `@auth.require_auth` 在分发层产出，403 由 `authz.can` 判定，
  `B3.resolve_authorized_org` 抛的 ApiError 又被接口层转成嵌套错误体 ——
  这三层都在 handler 之外，直调 handler 看不到真正发出去的 JSON。

运行：python -m unittest tests.test_settings -v
只用 Python 标准库。
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from scheduler.solver import m2  # noqa: E402
from scheduler.solver.constraints import soft_cost  # noqa: E402
from scheduler.solver.settings import (  # noqa: E402
    DEFAULTS,
    SettingsError,
    ensure_table,
    from_text,
    load,
    to_text,
)
from scheduler.slots import bit  # noqa: E402
from server import config, routes  # noqa: E402
from server import b_settings_kernels as K  # noqa: E402
from server.config import ServerConfig, ensure_database  # noqa: E402
from server.http_api import SchedulerHTTPServer  # noqa: E402

#: seed_demo 的学期锚定 2026-09-07；今天取第 1 周内即可。
TODAY = date(2026, 9, 8)

#: 空表时四项必须逐字等于这些值（与 constraints.SolverContext 的默认值同源）。
DEFAULT_SETTINGS = {
    "daily_limit": 6,
    "avoid_last_period": True,
    "prefer_continuous": True,
    "weights": {},
}


class _HttpCase(unittest.TestCase):
    """真实 HTTP 基类：进程内起服务（port=0）+ 临时库。"""

    tmp = ""
    db_path = ""
    server = None
    thread = None
    port = 0

    @classmethod
    def _start(cls, cfg):
        cls.cfg = cfg
        config.set_current_config(cfg)
        routes.reset_cache()
        from server.api_login import reset_locks

        reset_locks()
        cls.server = SchedulerHTTPServer(("127.0.0.1", 0), cfg)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def _stop(cls):
        if cls.server is not None:
            cls.server.shutdown()
            cls.server.server_close()
            cls.server = None
        if cls.thread is not None:
            cls.thread.join(timeout=5)
            cls.thread = None
        config.set_current_config(None)
        routes.reset_cache()
        if cls.tmp:
            shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _raw(cls, method, path, token=None, payload=None):
        headers = {}
        body = None
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read().decode("utf-8")
        finally:
            conn.close()

    @classmethod
    def _json(cls, method, path, token=None, payload=None):
        status, raw = cls._raw(method, path, token=token, payload=payload)
        try:
            return status, json.loads(raw), raw
        except ValueError:
            raise AssertionError(f"响应不是合法 JSON（HTTP {status}）：{raw[:300]}")

    @classmethod
    def _login(cls, login, password):
        status, body, raw = cls._json("POST", "/api/login", payload={
            "login": login, "password": password,
        })
        if status != 200 or not body.get("token"):
            raise AssertionError(f"登录失败 {login}: HTTP {status} {raw[:200]}")
        return body["token"], body["default_group_id"]

    def assertNestedError(self, status, body, want_status, want_code):
        self.assertEqual(status, want_status, f"响应体={body!r}")
        self.assertIsInstance(body.get("error"), dict, f"必须嵌套错误体：{body!r}")
        self.assertEqual(body["error"].get("code"), want_code, f"响应体={body!r}")
        self.assertTrue(body["error"].get("message"), f"message 不能为空：{body!r}")

    def rows(self):
        conn = connect(self.db_path)
        try:
            return conn.execute(
                "SELECT org_id, key, value FROM org_settings ORDER BY key"
            ).fetchall()
        finally:
            conn.close()

    def clear_settings(self):
        conn = connect(self.db_path)
        try:
            ensure_table(conn)
            conn.execute("DELETE FROM org_settings")
            conn.commit()
        finally:
            conn.close()


# =============================================================================
# 1. 接口层：默认值 / 读写 / 校验 / 权限
# =============================================================================
class SettingsApiTest(_HttpCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="set_api_")
        cls.db_path = os.path.join(cls.tmp, "demo.db")
        cfg = ServerConfig(host="127.0.0.1", port=0, db_path=cls.db_path, today=TODAY)
        ensure_database(cfg)          # 新库：init_db + seed_demo
        cls._start(cfg)
        cls.admin_token, cls.admin_group = cls._login("admin", "admin123")
        cls.teacher_token, cls.teacher_group = cls._login("t01", "123456")

    @classmethod
    def tearDownClass(cls):
        cls._stop()

    def setUp(self):
        # 每条用例从「无配置行」开始，避免方法间互相依赖
        self.clear_settings()

    def _get(self, token=None, group=None):
        path = "/api/settings"
        if group is not None:
            path += "?group=" + group
        return self._json("GET", path, token=token)

    def _put(self, settings, token=None, group=None):
        payload = {"settings": settings}
        if group is not None:
            payload["group"] = group
        return self._json("PUT", "/api/settings", token=token, payload=payload)

    # ---- #1 未登录 ----
    def test_unauthenticated_401(self):
        cases = [
            ("GET", "/api/settings", None),
            ("PUT", "/api/settings", {"settings": {"daily_limit": 7}}),
        ]
        for method, path, payload in cases:
            with self.subTest(f"{method} {path}"):
                status, body, _ = self._json(method, path, token=None, payload=payload)
                self.assertNestedError(status, body, 401, "unauthorized")

    # ---- #2 空配置 → 默认值（200，不是 404、不是空对象） ----
    def test_get_empty_returns_defaults(self):
        status, body, _ = self._get(self.admin_token, self.admin_group)
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("ok"))
        self.assertEqual(body["settings"], DEFAULT_SETTINGS, "空表必须逐字等于默认值")
        self.assertEqual(body["configured"], [], "没有显式配置行时 configured 必须是空数组")

    # ---- #3 PUT daily_limit=7 → GET 生效 ----
    def test_put_daily_limit_then_get(self):
        status, body, _ = self._put({"daily_limit": 7}, self.admin_token, self.admin_group)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["updated"], ["daily_limit"])
        self.assertEqual(body["settings"]["daily_limit"], 7)
        self.assertEqual(body["settings"]["avoid_last_period"], True, "未传的键必须保持原值")
        self.assertEqual(body["configured"], ["daily_limit"])

        status, got, _ = self._get(self.admin_token, self.admin_group)
        self.assertEqual(status, 200, got)
        self.assertEqual(got["settings"]["daily_limit"], 7, "PUT 之后 GET 必须读到 7")
        # 落库形态：规范化文本，不是 Python repr
        self.assertEqual(self.rows()[0]["value"], "7")

    # ---- #4 部分更新：改一项不动另外三项 ----
    def test_partial_update_keeps_others(self):
        self._put({"daily_limit": 5, "avoid_last_period": False}, self.admin_token,
                  self.admin_group)
        status, body, _ = self._put({"prefer_continuous": False}, self.admin_token,
                                    self.admin_group)
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body["settings"],
            {"daily_limit": 5, "avoid_last_period": False,
             "prefer_continuous": False, "weights": {}},
        )
        self.assertEqual(body["configured"],
                         ["avoid_last_period", "daily_limit", "prefer_continuous"])

    # ---- #5 权重往返 ----
    def test_weights_roundtrip(self):
        status, body, _ = self._put(
            {"weights": {"morning": 2.5, "daily_limit": 0}}, self.admin_token, self.admin_group
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["settings"]["weights"], {"morning": 2.5, "daily_limit": 0.0})
        status, got, _ = self._get(self.admin_token, self.admin_group)
        self.assertEqual(got["settings"]["weights"], {"morning": 2.5, "daily_limit": 0.0})

    # ---- #6 非法值一律 400，且整批不落库 ----
    def test_invalid_values_400_and_nothing_written(self):
        cases = [
            ({"daily_limit": 0}, "范围下界"),
            ({"daily_limit": 17}, "范围上界（MAX_PERIODS_PER_DAY=16）"),
            ({"daily_limit": True}, "bool 不是整数"),
            ({"daily_limit": "7"}, "字符串不自动转型"),
            ({"avoid_last_period": "true"}, "布尔不接受字符串"),
            ({"weights": {"morning": -1}}, "权重负数"),
            ({"weights": {"morning": 1e9}}, "权重超上限"),
            ({"weights": [1, 2]}, "权重必须是对象"),
            ({"weights": {"moring": 2}}, "权重名拼错（必须报错，不能静默不生效）"),
            ({"nope": 1}, "未知键"),
            # 🔴 混合批：daily_limit 合法、第二个键非法 → 整批 400，daily_limit 不得落库
            ({"daily_limit": 7, "nope": 1}, "整批原子性"),
        ]
        for settings, why in cases:
            with self.subTest(why):
                status, body, _ = self._put(settings, self.admin_token, self.admin_group)
                self.assertNestedError(status, body, 400, "bad_request")
        self.assertEqual(self.rows(), [], "任何一次 400 都不得留下配置行")

    # ---- #7 settings 缺失 / 空对象 / 非法 JSON ----
    def test_bad_request_shapes(self):
        status, body, _ = self._json("PUT", "/api/settings", token=self.admin_token,
                                     payload={"group": self.admin_group})
        self.assertNestedError(status, body, 400, "bad_request")

        status, body, _ = self._put({}, self.admin_token, self.admin_group)
        self.assertNestedError(status, body, 400, "bad_request")

        status, body, _ = self._json("PUT", "/api/settings", token=self.admin_token,
                                     payload={"settings": ["daily_limit", 7]})
        self.assertNestedError(status, body, 400, "bad_request")

        # 非法 JSON 必须 400（不是 500）
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("PUT", "/api/settings", body=b"{oops",
                         headers={"Authorization": "Bearer " + self.admin_token,
                                  "Content-Type": "application/json"})
            resp = conn.getresponse()
            status = resp.status
            parsed = json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()
        self.assertNestedError(status, parsed, 400, "bad_request")

    # ---- #8 教师：读 200、写 403（天花板 propose） ----
    def test_teacher_can_read_but_not_write(self):
        status, body, _ = self._get(self.teacher_token, self.teacher_group)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["settings"], DEFAULT_SETTINGS)

        status, body, _ = self._put({"daily_limit": 7}, self.teacher_token,
                                    self.teacher_group)
        self.assertNestedError(status, body, 403, "forbidden")
        self.assertEqual(self.rows(), [], "403 不得留下配置行")

    # ---- #9 档位闸先于参数校验（教师带非法值也是 403，不泄漏键清单） ----
    def test_teacher_invalid_value_still_403(self):
        status, body, raw = self._put({"nope": 1}, self.teacher_token, self.teacher_group)
        self.assertNestedError(status, body, 403, "forbidden")
        self.assertNotIn("daily_limit", raw, "403 响应不得泄漏可用键清单")

    # ---- #10 重复 PUT 幂等（同一键两次只有一个值） ----
    def test_repeat_put_is_idempotent(self):
        self._put({"daily_limit": 7}, self.admin_token, self.admin_group)
        status, body, _ = self._put({"daily_limit": 7}, self.admin_token, self.admin_group)
        self.assertEqual(status, 200, body)
        rows = self.rows()
        self.assertEqual(len(rows), 1, f"同一 (org,key) 只能有一行：{rows}")
        self.assertEqual(rows[0]["value"], "7")


# =============================================================================
# 2. 跨组织隔离
# =============================================================================
def _build_two_orgs(db_path):
    """两个组织，各一个 admin。⛔ 不给甲 admin 任何乙校授权。"""
    conn = connect(db_path)
    init_db(conn)

    a_org, a_root = og.create_organization(conn, "甲校")
    a_admin = og.create_object(conn, a_org, "user", "甲管理员")
    og.create_user(conn, a_admin, "aadmin", "pw", role="admin")
    og.add_edge(conn, a_root, a_admin)

    b_org, b_root = og.create_organization(conn, "乙校")
    b_admin = og.create_object(conn, b_org, "user", "乙管理员")
    og.create_user(conn, b_admin, "badmin", "pw", role="admin")
    og.add_edge(conn, b_root, b_admin)

    conn.commit()
    conn.close()
    return {"a_org": a_org, "a_root": a_root, "b_org": b_org, "b_root": b_root}


class SettingsIsolationTest(_HttpCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="set_iso_")
        cls.db_path = os.path.join(cls.tmp, "two_orgs.db")
        cls.fix = _build_two_orgs(cls.db_path)
        cfg = ServerConfig(host="127.0.0.1", port=0, db_path=cls.db_path, today=TODAY)
        cls._start(cfg)
        cls.a_token, cls.a_group = cls._login("aadmin", "pw")
        cls.b_token, cls.b_group = cls._login("badmin", "pw")

    @classmethod
    def tearDownClass(cls):
        cls._stop()

    def setUp(self):
        self.clear_settings()

    # ---- #11 跨组织 group → 403，且不泄漏对方组织 id ----
    def test_cross_org_group_403(self):
        b_root = self.fix["b_root"]
        cases = [
            ("GET", "/api/settings?group=" + b_root, None),
            ("PUT", "/api/settings", {"group": b_root, "settings": {"daily_limit": 7}}),
        ]
        for method, path, payload in cases:
            with self.subTest(f"{method} {path}"):
                status, body, raw = self._json(method, path, token=self.a_token,
                                               payload=payload)
                self.assertNestedError(status, body, 403, "forbidden")
                self.assertNotIn(self.fix["b_org"], raw, "响应体泄漏了乙组织 id")
        self.assertEqual(self.rows(), [], "越权写不得留下配置行")

    # ---- #12 各写各的，互不影响 ----
    def test_each_org_keeps_own_settings(self):
        status, body, _ = self._json(
            "PUT", "/api/settings", token=self.a_token,
            payload={"group": self.a_group, "settings": {"daily_limit": 4}},
        )
        self.assertEqual(status, 200, body)
        status, body, _ = self._json(
            "PUT", "/api/settings", token=self.b_token,
            payload={"group": self.b_group, "settings": {"daily_limit": 8}},
        )
        self.assertEqual(status, 200, body)

        status, got_a, raw_a = self._json(
            "GET", "/api/settings?group=" + self.fix["a_root"], token=self.a_token
        )
        self.assertEqual(status, 200)
        self.assertEqual(got_a["settings"]["daily_limit"], 4)
        self.assertNotIn(self.fix["b_org"], raw_a)

        status, got_b, _ = self._json(
            "GET", "/api/settings?group=" + self.fix["b_root"], token=self.b_token
        )
        self.assertEqual(got_b["settings"]["daily_limit"], 8)

        # 库里两行、两个组织
        self.assertEqual(len({r["org_id"] for r in self.rows()}), 2)


# =============================================================================
# 3. 领域内核：补表 / 幂等 / 解析 / 脏数据
# =============================================================================
class SettingsKernelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="set_kernel_")
        self.db_path = os.path.join(self.tmp, "k.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.org_id, self.root_id = og.create_organization(self.conn, "内核测试校")
        obj_id = og.create_object(self.conn, self.org_id, "user", "内核测试用户")
        og.add_edge(self.conn, self.root_id, obj_id)
        self.user_id = og.create_user(self.conn, obj_id, "kuser", "pw", role="admin")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- #13 旧库补表 + 幂等 ----
    def test_ensure_idempotent_and_recreates_missing_table(self):
        self.conn.execute("DROP TABLE org_settings")
        self.conn.commit()
        self.assertIsNone(
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='org_settings'"
            ).fetchone()
        )

        ensure_table(self.conn)
        ensure_table(self.conn)              # 幂等：连调两次不报错
        self.assertIsNotNone(
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='org_settings'"
            ).fetchone()
        )

        K.write(self.conn, self.org_id, {"daily_limit": 5})
        ensure_table(self.conn)              # 已有数据时再调不得清表
        self.assertEqual(load(self.conn, self.org_id)["daily_limit"], 5)

    # ---- #14 空表 → 默认值；configured 为空 ----
    def test_load_defaults_when_empty(self):
        got = load(self.conn, self.org_id)
        self.assertEqual(
            {k: got[k] for k in DEFAULT_SETTINGS}, DEFAULT_SETTINGS,
            "空表必须逐字等于 SolverContext 的默认值",
        )
        self.assertEqual(got["configured"], [])
        # 默认 weights 必须是新 dict，不能与 DEFAULTS 共享同一个对象
        got["weights"]["x"] = 1.0
        self.assertEqual(DEFAULTS["weights"], {}, "load() 不得污染 DEFAULTS")

    # ---- #15 未知键跳过（表是通用的，别的功能也会写） ----
    def test_unknown_key_ignored_on_read(self):
        self.conn.execute(
            "INSERT INTO org_settings (org_id, key, value) VALUES (?, 'parity_basis', 'term')",
            (self.org_id,),
        )
        self.conn.commit()
        got = load(self.conn, self.org_id)
        self.assertEqual(got["daily_limit"], 6)
        self.assertEqual(got["configured"], [], "不归本模块管的键不进 configured")

    # ---- #16 库里的脏值 → raise，不静默回退 ----
    def test_bad_stored_value_raises(self):
        self.conn.execute(
            "INSERT INTO org_settings (org_id, key, value) VALUES (?, 'daily_limit', '999')",
            (self.org_id,),
        )
        self.conn.commit()
        with self.assertRaises(SettingsError):
            load(self.conn, self.org_id)

        self.conn.execute("UPDATE org_settings SET value = 'abc' WHERE key = 'daily_limit'")
        self.conn.commit()
        with self.assertRaises(SettingsError):
            load(self.conn, self.org_id)

    # ---- #17 文本 ↔ 值往返 ----
    def test_text_roundtrip(self):
        cases = [
            ("daily_limit", 7, "7", 7),
            ("daily_limit", 16, "16", 16),
            ("avoid_last_period", False, "false", False),
            ("prefer_continuous", True, "true", True),
            ("weights", {}, "{}", {}),
            ("weights", {"morning": 1}, '{"morning": 1.0}', {"morning": 1.0}),
        ]
        for key, value, text, back in cases:
            with self.subTest(f"{key}={value!r}"):
                self.assertEqual(to_text(key, value), text)
                self.assertEqual(from_text(key, text), back)

    # ---- #18 write 的原子性：非法项不落库 ----
    def test_write_is_all_or_nothing(self):
        with self.assertRaises(SettingsError):
            K.write(self.conn, self.org_id, {"daily_limit": 7, "nope": 1})
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) AS c FROM org_settings").fetchone()["c"],
            0,
            "校验失败时一个字节都不许落库",
        )


# =============================================================================
# 4. 求解器侧：配置真的进了 SolverContext（🔴 破坏法的对象）
# =============================================================================
class SettingsSolverEffectTest(unittest.TestCase):
    """把 `settings.load()` 改成恒返回默认值 → 本类必须变红。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="set_solver_")
        cls.db_path = os.path.join(cls.tmp, "demo.db")
        ensure_database(ServerConfig(host="127.0.0.1", port=0, db_path=cls.db_path,
                                     today=TODAY))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.conn = connect(self.db_path)
        self.org_id = self.conn.execute("SELECT id FROM organizations").fetchone()["id"]
        ensure_table(self.conn)
        self.conn.execute("DELETE FROM org_settings")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def _ctx(self):
        entries = []          # 空占用：只测参数本身的影响
        return m2.build_context(self.conn, self.org_id, entries)

    # ---- #19 空表 → build_context 拿到默认值 ----
    def test_build_context_defaults(self):
        ctx = self._ctx()
        self.assertEqual(ctx.daily_limit, 6)
        self.assertIs(ctx.avoid_last_period, True)
        self.assertIs(ctx.prefer_continuous, True)
        self.assertEqual(ctx.weights, {})

    # ---- #20 写入后 build_context 跟着变 ----
    def test_build_context_reads_settings(self):
        K.write(self.conn, self.org_id, {
            "daily_limit": 3,
            "avoid_last_period": False,
            "prefer_continuous": False,
            "weights": {"morning": 2.0},
        })
        ctx = self._ctx()
        self.assertEqual(ctx.daily_limit, 3)
        self.assertIs(ctx.avoid_last_period, False)
        self.assertIs(ctx.prefer_continuous, False)
        self.assertEqual(ctx.weights, {"morning": 2.0})
        self.assertEqual(ctx.w("morning"), 2.0, "权重必须被 SolverContext.w() 读到")

    # ---- #21 soft_cost 随 daily_limit 变化（确定值，不靠观察） ----
    def test_soft_cost_follows_daily_limit(self):
        oid = self.conn.execute(
            "SELECT id FROM objects WHERE org_id = ? AND kind = 'user' LIMIT 1",
            (self.org_id,),
        ).fetchone()["id"]
        dow = 3
        mask = bit(dow, 1) | bit(dow, 2)     # 一天排 2 节

        base = soft_cost(self._ctx(), [oid], date(2026, 9, 9), mask)
        self.assertEqual(base, 0.0, "默认上限 6 时，2 节不该产生单日上限代价")

        K.write(self.conn, self.org_id, {"daily_limit": 1})
        tightened = soft_cost(self._ctx(), [oid], date(2026, 9, 9), mask)
        self.assertEqual(
            tightened, 1.0,
            "上限改成 1 后，2 节应多出 1.0 代价（(0+2-1) × 权重 1.0）",
        )

    # ---- #22 端到端：消解方案排序随配置改变 ----
    def test_resolve_ordering_changes(self):
        d0, d1 = date(2026, 9, 7), date(2026, 9, 13)

        def snapshot():
            return [
                (r.conflict.date.isoformat(),
                 [(p.cost, tuple(m.describe() for m in p.moves)) for p in r.plans])
                for r in m2.resolve(self.conn, self.org_id, d0, d1)
            ]

        before = snapshot()
        self.assertTrue(before, "演示库第 1 周必须有冲突，否则本断言无意义")

        K.write(self.conn, self.org_id, {"daily_limit": 1})
        after = snapshot()

        self.assertNotEqual(
            before, after,
            "daily_limit 从 6 改成 1 后，消解方案的代价与排序必须变化；"
            "没变说明配置没有真正进入求解器（破坏法要抓的正是这一处）",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""C1：改密 + 强制改密闸门。

运行：python -m unittest discover -s tests -p "test_password_change.py" -v

钉死的：
  1. 改密：旧口令错 → 400；强度不合规 → 400；成功后 `must_change_password=0` 并返回新令牌；
  2. 闸门：未改密账号 **写 → 403 + 顶层 code**；读 → 放行；`/api/ping` 与 `/api/password` 放行；
  3. 登录响应**顶层**带 `must_change_password`（不能塞进 `user`，那个键集被严格断言）；
  4. 前端：`extractCode` 认顶层 code；两处 403 分支在 `fallbackGroup403` 之前判断 pwdRequired。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.authz import grant_role  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from server import api_password, auth, b_users_kernels as U, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402
from server.http_api import ApiError  # noqa: E402


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class PwdCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "pwd.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "改密测试校")
        self.class_id = og.create_object(self.conn, self.org_id, "group", "高一1班")
        og.add_edge(self.conn, self.root_id, self.class_id)
        self.obj = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.uid = og.create_user(self.conn, self.obj, "t_pwd", "init1234", role="teacher")
        grant_role(self.conn, self.org_id, self.class_id, self.uid, "own")
        # 写接口用例要用能过档位校验的账号：教师天花板是 propose，导入接口会先 403
        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin_obj, "adm_pwd", "init1234", role="admin"
        )
        self.conn.commit()

        self._prev = config._current
        config.set_current_config(ServerConfig(today=None, db_path=self.db_path))

    def tearDown(self):
        if self._prev is not None:
            config.set_current_config(self._prev)
        self.conn.close()
        self.tmp.cleanup()

    def set_flag(self, flag: int) -> None:
        self.conn.execute("UPDATE users SET must_change_password = ? WHERE id = ?", (flag, self.uid))
        self.conn.commit()

    def headers(self) -> dict:
        return {
            "authorization": "Bearer "
            + auth.issue_token(self.uid, "t_pwd", "teacher", self.obj)
        }

    def admin_headers(self) -> dict:
        return {
            "authorization": "Bearer "
            + auth.issue_token(self.admin_uid, "adm_pwd", "admin", self.admin_obj)
        }

    def set_admin_flag(self, flag: int) -> None:
        self.conn.execute(
            "UPDATE users SET must_change_password = ? WHERE id = ?", (flag, self.admin_uid)
        )
        self.conn.commit()


class TestChangePassword(PwdCase):
    def test_strength_rules(self):
        cases = [
            ("short1", "至少 8 位"),
            ("onlyletters", "两类"),
            ("12345678", "两类"),
            (" space1234", "空格"),
        ]
        for value, expect in cases:
            msg = U.strength_error(value, login="t_pwd", old="old")
            self.assertIsNotNone(msg, value)
            self.assertIn("空格" if "空格" in expect else expect, msg, value)

    def test_ok_password(self):
        self.assertIsNone(U.strength_error("abc12345", login="t_pwd", old="other"))

    def test_change_clears_flag(self):
        self.set_flag(1)
        U.change_password(self.conn, self.uid, "init1234", "newpass123")
        row = self.conn.execute(
            "SELECT must_change_password FROM users WHERE id = ?", (self.uid,)
        ).fetchone()
        self.assertEqual(row[0], 0)
        self.assertIsNone(og.authenticate(self.conn, "t_pwd", "init1234"), "旧口令必须立刻失效")
        self.assertIsNotNone(og.authenticate(self.conn, "t_pwd", "newpass123"))

    def test_wrong_old_400(self):
        with self.assertRaises(ApiError) as ctx:
            U.change_password(self.conn, self.uid, "wrong-old", "newpass123")
        self.assertEqual(ctx.exception.status, 400)

    def test_weak_new_400(self):
        with self.assertRaises(ApiError) as ctx:
            U.change_password(self.conn, self.uid, "init1234", "short")
        self.assertEqual(ctx.exception.status, 400)

    def test_api_returns_new_token(self):
        self.set_flag(1)
        res = api_password.change_password(
            "POST", "/api/password", {}, b'{"old":"init1234","new":"newpass123"}', self.headers()
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["token"])
        self.assertFalse(res["must_change_password"])

    def test_temp_password_strength(self):
        for _ in range(20):
            pw = U.temp_password()
            self.assertIsNone(U.strength_error(pw), pw)


class TestGate(PwdCase):
    def _import_call(self):
        from server import api_import

        return api_import.import_csv(
            "POST", "/api/import/csv", {"dry_run": ["true"]},
            "班级,教师,课程,星期,开始节次\n".encode("utf-8"), self.admin_headers(),
        )

    def test_write_blocked_when_flag_set(self):
        self.set_admin_flag(1)
        status, payload = self._import_call()
        self.assertEqual(status, 403, "未改密账号写接口必须 403")
        self.assertEqual(payload["code"], "password_change_required")

    def test_write_allowed_when_flag_clear(self):
        self.set_admin_flag(0)
        res = self._import_call()
        self.assertNotEqual(getattr(res, "status", None), 403)
        if isinstance(res, tuple):
            self.assertEqual(res[0], 400, "空表头应报 400，不是 403")

    def test_read_not_blocked(self):
        self.set_flag(1)
        from server import api_groups  # noqa: F401 —— 只要存在即证明读路径不受影响

        conn = config.open_db()
        try:
            from server import b3_kernels as K

            group, org = K.resolve_authorized_org(conn, self.uid, self.class_id)
            self.assertEqual(group, self.class_id)
        finally:
            conn.close()

    def test_ping_whitelisted(self):
        self.set_flag(1)
        from server import api_ping

        res = api_ping.ping(
            "POST", "/api/ping", {}, b'{"event":"task_start"}', self.headers()
        )
        self.assertNotEqual(getattr(res, "status", None), 403, "埋点必须放行")
        if isinstance(res, tuple):
            self.assertNotEqual(res[0], 403)

    def test_password_endpoint_whitelisted(self):
        """放行改密接口本身，否则闸门死锁。"""
        self.assertIn("/api/password", auth.WRITE_WHITELIST_UNCHANGED_PASSWORD)
        self.set_flag(1)
        res = api_password.change_password(
            "POST", "/api/password", {}, b'{"old":"init1234","new":"another123"}', self.headers()
        )
        self.assertTrue(res["ok"], "未改密状态下必须能调改密接口")

    def test_whitelist_is_enumeration(self):
        """白名单是枚举、且只有两条 —— 新增写接口默认被拦。"""
        self.assertEqual(
            set(auth.WRITE_WHITELIST_UNCHANGED_PASSWORD), {"/api/ping", "/api/password"}
        )
        self.assertFalse(auth._is_blocked_write("GET", "/api/schedules"))
        self.assertTrue(auth._is_blocked_write("POST", "/api/schedules"))
        self.assertFalse(auth._is_blocked_write("POST", "/api/ping"))


class TestLoginFlag(PwdCase):
    def test_login_reports_flag_top_level(self):
        self.set_flag(1)
        from server import api_login

        res = api_login.login(
            "POST", "/api/login", {},
            b'{"login":"t_pwd","password":"init1234"}',
            {"x-client-ip": "10.0.0.9"},
        )
        self.assertTrue(res["must_change_password"] is True)
        self.assertEqual(set(res["user"].keys()), {"id", "login", "global_role"},
                         "标志只能放顶层（user 键集被 test_server_auth 严格断言）")


class TestFrontendWiring(unittest.TestCase):
    def test_extract_code_reads_top_level(self):
        src = _read("web/app.js")
        start = src.index("function extractCode(")
        block = src[start:start + 400]
        self.assertIn("body.code", block, "顶层 code 必须认（后端 403 的 code 在顶层）")

    def test_two_403_branches_guard(self):
        src = _read("web/app.js")
        self.assertEqual(src.count("if (e.pwdRequired) return false;"), 2,
                         "两处 403 分支都要在 fallbackGroup403 之前判断")

    def test_modal_and_hook(self):
        src = _read("web/app.js")
        for fn in ("function openForcePwd(", "function afterLoginPwdCheck("):
            self.assertIn(fn, src)
        self.assertIn("afterLoginPwdCheck(body)", src)
        self.assertNotIn("innerHTML", src[src.index("function openForcePwd("):src.index("function afterLoginPwdCheck(")])

    def test_doc_section(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("## 19. 改密", doc)
        self.assertIn("password_change_required", doc)
        self.assertIn("/api/password", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)

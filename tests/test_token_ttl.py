"""C3：令牌 7 天有效期 + token_version 吊销 + 退出登录。

运行：python -m unittest discover -s tests -p "test_token_ttl.py" -v

钉死的：
  1. 过期令牌 → 401；`ttl_seconds=-1` 造的令牌直接无效；
  2. 没有 `exp` 的旧令牌按 `iat + 7d` 折算（不能因为"老令牌没 exp"就永生）；
  3. `token_version` 自增后，此前签发的令牌全部 401（改密 / 退出 / 停用都走这条）；
  4. 登录响应顶层带 `expires_at ≈ now + 7d`（前端以此为硬边界）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.authz import grant_role  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from server import auth, b_users_kernels as U, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _sign_without_exp(payload: dict) -> str:
    """造一个**没有 exp** 的旧令牌（模拟 C3 之前签发的）。"""
    pb = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    sig = hmac.new(auth._SECRET, pb.encode("ascii"), hashlib.sha256).digest()
    return f"{pb}.{base64.urlsafe_b64encode(sig).decode('ascii')}"


class TokenCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "ttl.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.org_id, self.root_id = og.create_organization(self.conn, "令牌测试校")
        self.class_id = og.create_object(self.conn, self.org_id, "group", "高一1班")
        og.add_edge(self.conn, self.root_id, self.class_id)
        self.obj = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.uid = og.create_user(self.conn, self.obj, "t_ttl", "init1234", role="teacher")
        grant_role(self.conn, self.org_id, self.class_id, self.uid, "own")
        self.conn.commit()
        self._prev = config._current
        config.set_current_config(ServerConfig(today=None, db_path=self.db_path))

    def tearDown(self):
        if self._prev is not None:
            config.set_current_config(self._prev)
        self.conn.close()
        self.tmp.cleanup()

    def token(self, **kw) -> str:
        return auth.issue_token(self.uid, "t_ttl", "teacher", self.obj, **kw)

    def ctx(self, token: str):
        return auth.resolve_context({"authorization": "Bearer " + token})


class TestExpiry(TokenCase):
    def test_default_ttl_is_seven_days(self):
        payload = auth.verify_token(self.token())
        self.assertEqual(payload["exp"] - payload["iat"], 7 * 24 * 3600)

    def test_expired_token_rejected(self):
        self.assertIsNone(self.ctx(self.token(ttl_seconds=-1)), "过期令牌必须 401")

    def test_valid_token_accepted(self):
        self.assertIsNotNone(self.ctx(self.token()))

    def test_legacy_token_without_exp_dies_after_ttl(self):
        """没有 exp 的旧令牌：7 天内可用，超过就死（否则持久化 _SECRET 会让人永生）。"""
        fresh = {"user_id": self.uid, "login": "t_ttl", "role": "teacher",
                 "object_id": self.obj, "iat": int(time.time()) - 60}
        self.assertIsNotNone(self.ctx(_sign_without_exp(fresh)))

        ancient = dict(fresh, iat=int(time.time()) - 8 * 24 * 3600)
        self.assertIsNone(self.ctx(_sign_without_exp(ancient)))


class TestRevocation(TokenCase):
    def test_bump_invalidates_old_token(self):
        token = self.token()
        self.assertIsNotNone(self.ctx(token))
        U.bump_token_version(self.conn, self.uid)
        self.assertIsNone(self.ctx(token), "版本号 +1 后旧令牌必须失效")

    def test_logout_bumps_version(self):
        from server import api_logout

        token = self.token()
        headers = {"authorization": "Bearer " + token}
        res = api_logout.logout("POST", "/api/logout", {}, b"{}", headers)
        self.assertTrue(res["ok"])
        self.assertIsNone(self.ctx(token), "退出登录后同令牌必须 401")

    def test_password_change_invalidates_old_token(self):
        token = self.token()
        U.change_password(self.conn, self.uid, "init1234", "newpass123")
        self.assertIsNone(self.ctx(token), "改密后旧令牌必须失效")

    def test_new_token_after_change_works(self):
        from server import api_password

        res = api_password.change_password(
            "POST", "/api/password", {}, b'{"old":"init1234","new":"newpass123"}',
            {"authorization": "Bearer " + self.token()},
        )
        self.assertIsNotNone(self.ctx(res["token"]), "改密返回的新令牌必须能直接用")

    def test_disabled_account_rejected(self):
        token = self.token()
        self.conn.execute("UPDATE users SET status='disabled' WHERE id = ?", (self.uid,))
        self.conn.commit()
        self.assertIsNone(self.ctx(token))


class TestLoginExpiry(TokenCase):
    def test_login_returns_expires_at(self):
        from server import api_login

        res = api_login.login(
            "POST", "/api/login", {},
            b'{"login":"t_ttl","password":"init1234"}',
            {"x-client-ip": "10.0.0.11"},
        )
        self.assertIn("expires_at", res)
        delta = res["expires_at"] - int(time.time())
        self.assertGreater(delta, 7 * 24 * 3600 - 120)
        self.assertLessEqual(delta, 7 * 24 * 3600 + 5)


class TestFrontend(unittest.TestCase):
    def test_abs_limit_is_seven_days(self):
        src = _read("web/app.js")
        self.assertIn("const AUTH_ABS_MS = 7 * 24 * 60 * 60 * 1000", src)

    def test_server_exp_honored(self):
        src = _read("web/app.js")
        self.assertIn("state.serverExpSec", src)
        self.assertIn("r.serverExp", src)

    def test_logout_calls_api(self):
        src = _read("web/app.js")
        start = src.index("function endSession(")
        block = src[start:start + 900]
        self.assertIn("/api/logout", block, "退出必须通知服务端吊销，不能只删本地")

    def test_doc_updated(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("token_version", doc)
        self.assertIn("7 天", doc)
        self.assertIn("/api/logout", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)

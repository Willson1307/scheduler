"""C2：账号管理（列表可见性 / 新建 / 停用 / 重置）。

运行：python -m unittest discover -s tests -p "test_users_admin.py" -v

钉死的（第 3 条是安全口径，不能放松）：
  1. 管理员看得到全组织；教师只看得到**本班学生 + 自己**；
  2. 新建账号能登录，且首次登录被要求改密（must_change_password=1）；
  3. 可见集合 = 有授权组的 user 后代 ∪ {自己} —— 去掉「自己」必须有断言变红；
  4. 停用 / 重置 → 旧令牌立刻 401（token_version 吊销）；
  5. 跨组织组 → 403；教师调管理接口 → 403（档位不够）。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.authz import grant_role  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from server import auth, b_users_kernels as U, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402
from server.http_api import ApiError  # noqa: E402


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class UsersCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "users.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "账号测试校")
        self.c1 = og.create_object(self.conn, self.org_id, "group", "高一1班")
        self.c2 = og.create_object(self.conn, self.org_id, "group", "高一2班")
        og.add_edge(self.conn, self.root_id, self.c1)
        og.add_edge(self.conn, self.root_id, self.c2)

        # 1 班两个学生、2 班一个学生
        self.s1 = og.create_object(self.conn, self.org_id, "user", "学生甲")
        self.s2 = og.create_object(self.conn, self.org_id, "user", "学生乙")
        self.s3 = og.create_object(self.conn, self.org_id, "user", "学生丙")
        og.add_edge(self.conn, self.c1, self.s1)
        og.add_edge(self.conn, self.c1, self.s2)
        og.add_edge(self.conn, self.c2, self.s3)
        # 学生默认不建账号；这里给甲/丙各建一个，用来验证「按组闭包」的可见性
        og.create_user(self.conn, self.s1, "stu1", "init1234", role="student")
        og.create_user(self.conn, self.s3, "stu3", "init1234", role="student")

        self.t_obj = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.t_uid = og.create_user(self.conn, self.t_obj, "t_usr", "init1234", role="teacher")
        grant_role(self.conn, self.org_id, self.c1, self.t_uid, "own")

        self.a_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.a_uid = og.create_user(self.conn, self.a_obj, "adm_usr", "init1234", role="admin")
        self.conn.commit()

        self._prev = config._current
        config.set_current_config(ServerConfig(today=None, db_path=self.db_path))

    def tearDown(self):
        if self._prev is not None:
            config.set_current_config(self._prev)
        self.conn.close()
        self.tmp.cleanup()

    def headers(self, uid=None, obj=None, login="x", role="admin") -> dict:
        return {
            "authorization": "Bearer "
            + auth.issue_token(uid or self.a_uid, login, role, obj or self.a_obj)
        }

    def teacher_headers(self):
        return self.headers(self.t_uid, self.t_obj, "t_usr", "teacher")

    def call(self, handler_name, query, payload=None, headers=None):
        from server import api_users

        handler = api_users.ROUTES[("POST", "/api/users")] if handler_name == "create" else None
        mapping = {
            "create": ("POST", "/api/users"),
            "status": ("POST", "/api/users/status"),
            "reset": ("POST", "/api/users/reset"),
        }
        method, path = mapping[handler_name]
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        return api_users.ROUTES[(method, path)](
            method, path, query or {}, body, headers or self.headers()
        )

    def list_users(self, query=None, headers=None):
        from server import api_users

        return api_users.list_users(
            "GET", "/api/users", query or {"group": [self.root_id]}, b"", headers or self.headers()
        )


class TestVisibility(UsersCase):
    def test_admin_sees_org(self):
        users = self.list_users()["users"]
        names = {u["name"] for u in users}
        self.assertTrue({"管理员甲", "张老师", "学生甲", "学生丙"} <= names)

    def test_teacher_sees_own_class_and_self(self):
        users = self.list_users(query={"group": [self.c1]}, headers=self.teacher_headers())["users"]
        names = {u["name"] for u in users}
        self.assertIn("张老师", names, "必须包含自己（有人不挂在任何组下）")
        self.assertIn("学生甲", names)
        self.assertNotIn("学生丙", names, "2 班的账号不该出现在 1 班老师视野里")
        self.assertNotIn("管理员甲", names)

    def test_self_always_included(self):
        """破坏法守卫：把「自己」从集合里去掉必须变红。"""
        ids = U.visible_object_ids(self.conn, self.t_uid)
        self.assertIn(self.t_obj, ids)

    def test_cross_org_403(self):
        org2, root2 = og.create_organization(self.conn, "别的学校")
        other = og.create_object(self.conn, org2, "group", "高二1班")
        og.add_edge(self.conn, root2, other)
        self.conn.commit()
        with self.assertRaises(ApiError) as ctx:
            self.list_users(query={"group": [other]})
        self.assertEqual(ctx.exception.status, 403)


class TestCreate(UsersCase):
    def test_create_and_login(self):
        res = self.call("create", {"group": [self.c1]},
                        {"name": "李老师", "login": "li_usr", "role": "teacher"})
        self.assertTrue(res["ok"])
        pw = res["user"]["password"]
        self.assertGreaterEqual(len(pw), 8)
        row = og.authenticate(self.conn, "li_usr", pw)
        self.assertIsNotNone(row, "新建账号必须能用返回的一次性口令登录")
        self.assertEqual(row["must_change_password"], 1, "首次登录必须改密")

    def test_duplicate_login_409(self):
        with self.assertRaises(ApiError) as ctx:
            self.call("create", {"group": [self.c1]}, {"name": "重复", "login": "t_usr"})
        self.assertEqual(ctx.exception.status, 409)

    def test_teacher_cannot_create(self):
        with self.assertRaises(ApiError) as ctx:
            self.call("create", {"group": [self.c1]},
                      {"name": "别人", "login": "x_usr"}, headers=self.teacher_headers())
        self.assertEqual(ctx.exception.status, 403)


class TestStatusAndReset(UsersCase):
    def test_disable_kills_old_token(self):
        token_headers = self.headers(self.t_uid, self.t_obj, "t_usr", "teacher")
        self.assertIsNotNone(auth.resolve_context(token_headers))
        self.call("status", {"group": [self.root_id]},
                  {"object_id": self.t_obj, "status": "disabled"})
        self.assertIsNone(auth.resolve_context(token_headers), "停用后旧令牌必须失效")

    def test_enable_restores_login(self):
        self.call("status", {"group": [self.root_id]},
                  {"object_id": self.t_obj, "status": "disabled"})
        self.call("status", {"group": [self.root_id]},
                  {"object_id": self.t_obj, "status": "active"})
        self.assertIsNotNone(og.authenticate(self.conn, "t_usr", "init1234"))

    def test_reset_gives_temp_and_kills_token(self):
        token_headers = self.headers(self.t_uid, self.t_obj, "t_usr", "teacher")
        res = self.call("reset", {"group": [self.root_id]}, {"object_id": self.t_obj})
        pw = res["user"]["password"]
        self.assertIsNone(auth.resolve_context(token_headers), "重置后旧令牌必须失效")
        row = og.authenticate(self.conn, "t_usr", pw)
        self.assertIsNotNone(row)
        self.assertEqual(row["must_change_password"], 1, "重置后的口令必须要求首次改密")

    def test_cannot_touch_invisible_user(self):
        with self.assertRaises(ApiError) as ctx:
            self.call("status", {"group": [self.c1]},
                      {"object_id": self.s3, "status": "disabled"},
                      headers=self.teacher_headers())
        self.assertEqual(ctx.exception.status, 403, "1 班老师不能停用 2 班学生")


class TestFrontendAndDocs(unittest.TestCase):
    def test_routes_registered(self):
        sys.path.insert(0, os.path.join(ROOT, "src"))
        try:
            from server import api_users, routes
        finally:
            sys.path.pop()
        for key in (("GET", "/api/users"), ("POST", "/api/users"),
                    ("POST", "/api/users/status"), ("POST", "/api/users/reset")):
            self.assertIn(key, api_users.ROUTES)
        routes.reset_cache()
        try:
            scanned = routes.scan()
        finally:
            routes.reset_cache()
        self.assertIn(("GET", "/api/users"), scanned)


    def test_frontend_panel(self):
        html = _read("web/index.html")
        for node in ('id="secUsers"', 'id="usrBox"', 'id="usrBtn"'):
            self.assertIn(node, html)
        src = _read("web/app.js")
        for fn in ("function loadUsers(", "function renderUsers(", "function resetUser("):
            self.assertIn(fn, src)
        self.assertIn("一次性口令", src)

    def test_doc_section(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("## 20.", doc)
        self.assertIn("/api/users/reset", doc)
        self.assertIn("∪ {自己}", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)

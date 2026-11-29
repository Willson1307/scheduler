"""对象与名单导入（卡 P0-1）+ 导入模板（卡 P0-4）：静态约定、行为、三件套。

运行：python -m unittest discover -s tests -p "test_import_objects.py" -v

本文件钉死的六个「静默失效」高危点（每处都有会红的断言）：
  1. 上级不存在却隐式创建 → 一个错别字多一个垃圾班级
     → TestClasses.test_missing_parent_is_error_not_created
  2. 重导一次翻倍建对象（不幂等）
     → TestClasses.test_reimport_is_idempotent
  3. 学生同名被静默丢掉（跳过必须看得见）
     → TestStudents.test_duplicate_name_skipped_with_warning
  4. 教师只建了账号却没授权 → 登录后什么都看不到（第 12 处静默失效的同型）
     → TestTeachers.test_grant_is_written
  5. 非 own 档也能导入 → 等于给审批流开后门
     → TestPermissions.test_teacher_forbidden
  6. 三件套漏一条（ROUTES / doctor / docs/07）→ 「整个 api 文件没合进 main」时无人报警
     → TestTrinity.*

⛔ 不打网络：直接调 handler（与 test_import.py 同范式），断网也能跑。
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from datetime import date

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.authz import effective_level, grant_role  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from server import auth, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

#: 测试锚定日期（与 test_import.py 同一天，便于对照）
TODAY = date(2026, 9, 15)


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _csv(*rows: str, header: str) -> str:
    return "\n".join((header, *rows)) + "\n"


class ImportObjectsCase(unittest.TestCase):
    """公共底座：每个测试一个全新临时库（完全隔离，互不污染）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "obj_import_test.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "对象导入测试校")
        self.class_id = og.create_object(self.conn, self.org_id, "group", "高一(1)班")
        og.add_edge(self.conn, self.root_id, self.class_id)

        # 管理员：本组织短路 own
        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(self.conn, self.admin_obj, "adm_obj", "pw123456", role="admin")

        # 教师：授 own 也被天花板封顶成 propose → 必须 403
        self.teacher_obj = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.teacher_uid = og.create_user(
            self.conn, self.teacher_obj, "t_obj", "pw123456", role="teacher"
        )
        grant_role(self.conn, self.org_id, self.class_id, self.teacher_uid, "own")

        self._prev_cfg = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))

        self.admin_headers = self._headers(self.admin_uid, "adm_obj", "admin", self.admin_obj)
        self.teacher_headers = self._headers(self.teacher_uid, "t_obj", "teacher", self.teacher_obj)

    def tearDown(self):
        if self._prev_cfg is not None:
            config.set_current_config(self._prev_cfg)
        self.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def _headers(user_id, login, role, object_id):
        return {"authorization": "Bearer " + auth.issue_token(user_id, login, role, object_id)}

    # -- 请求构造 ----------------------------------------------------------

    def post(self, object_type: str, csv_text, *, dry_run: bool = False,
             headers: dict | None = None, encoding: str = "utf-8"):
        from server import api_import_objects

        query = {"type": [object_type], "dry_run": ["false" if not dry_run else "true"],
                 "group": [self.class_id]}
        body = csv_text if isinstance(csv_text, bytes) else csv_text.encode(encoding)
        return api_import_objects.import_objects(
            "POST", "/api/import/objects", query, body,
            headers if headers is not None else self.admin_headers,
        )

    # -- 计数 --------------------------------------------------------------

    def count_objects(self, kind: str, name: str | None = None) -> int:
        sql = "SELECT COUNT(*) AS c FROM objects WHERE org_id = ? AND kind = ?"
        args: list = [self.org_id, kind]
        if name is not None:
            sql += " AND name = ?"
            args.append(name)
        return self.conn.execute(sql, args).fetchone()["c"]

    def is_child(self, parent_id: str, child_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM object_edges WHERE ancestor_id = ? AND descendant_id = ? AND depth = 1",
            (parent_id, child_id),
        ).fetchone()
        return row is not None


# ---------------------------------------------------------------------------
# 三件套 + 前端接线（漏一条就是静默失效）
# ---------------------------------------------------------------------------


class TestTrinity(unittest.TestCase):
    """ROUTES / doctor 白名单 / docs/07 契约条目 / 前端入口 —— 一个都不能少。"""

    def test_routes_exported(self):
        sys.path.insert(0, os.path.join(ROOT, "src"))
        try:
            from server import api_import_objects, routes
        finally:
            sys.path.pop()
        for key in (("POST", "/api/import/objects"), ("GET", "/api/import/template")):
            self.assertIn(key, api_import_objects.ROUTES)
        routes.reset_cache()
        try:
            table = routes.scan()
        finally:
            routes.reset_cache()
        for key in (("POST", "/api/import/objects"), ("GET", "/api/import/template")):
            self.assertIn(key, table, "约定式扫描必须能发现该路由")

    def test_doctor_whitelist_covers_them(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        try:
            import doctor
        finally:
            sys.path.pop()
        self.assertIn(("POST", "/api/import/objects"), doctor.EXPECTED_ROUTES)
        self.assertIn(("GET", "/api/import/template"), doctor.EXPECTED_ROUTES)

    def test_contract_doc_has_entry(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("/api/import/objects", doc, "R12.8：接口变了契约文档必须同改")
        self.assertIn("/api/import/template", doc)
        self.assertIn("## 16.", doc, "契约条目应带编号，便于对照")

    def test_frontend_entry_present(self):
        html = _read("web/index.html")
        self.assertIn('id="secObjImport"', html, "缺少「导入对象」区块")
        self.assertGreater(
            html.index('id="secObjImport"'), html.index('id="secWeek"'),
            "导入属于工具区，不应排在周视图之前",
        )
        src = _read("web/app.js")
        self.assertIn("function runObjectImport(", src, "缺少 runObjectImport")
        self.assertIn("'/api/import/objects'", src, "请求路径必须与后端 ROUTES 一致")

    def test_asset_version_synced(self):
        """改前端必须同改 config.ASSET_VERSION 与 index.html 全部 ?v=（R8.3）。"""
        cfg = _read("src/server/config.py")
        m = re.search(r'ASSET_VERSION\s*=\s*"([^"]+)"', cfg)
        self.assertIsNotNone(m)
        version = m.group(1)
        html = _read("web/index.html")
        used = set(re.findall(r"\?v=(\d+)", html))
        self.assertEqual(used, {version}, "index.html 的 ?v= 与 ASSET_VERSION 必须同一值")


# ---------------------------------------------------------------------------
# 班级
# ---------------------------------------------------------------------------


class TestClasses(ImportObjectsCase):
    HEADER = "名称,上级"

    def test_creates_class_tree(self):
        text = _csv("高一年级,", "高一(2)班,高一年级", header=self.HEADER)
        payload = self.post("classes", text)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["created"], 2)
        self.assertEqual(self.count_objects("group", "高一年级"), 1)
        grade = self.conn.execute(
            "SELECT id FROM objects WHERE org_id = ? AND name = '高一年级'", (self.org_id,)
        ).fetchone()["id"]
        klass = self.conn.execute(
            "SELECT id FROM objects WHERE org_id = ? AND name = '高一(2)班'", (self.org_id,)
        ).fetchone()["id"]
        self.assertTrue(self.is_child(self.root_id, grade), "上级为空应挂到全校根组")
        self.assertTrue(self.is_child(grade, klass), "班级应挂到本文件前面行建的年级下")

    def test_reimport_is_idempotent(self):
        text = _csv("高一年级,", "高一(2)班,高一年级", header=self.HEADER)
        first = self.post("classes", text)
        self.assertEqual(first["created"], 2)
        before = self.count_objects("group")
        second = self.post("classes", text)
        self.assertTrue(second["ok"])
        self.assertEqual(second["created"], 0, "第二次导入不应再建对象")
        self.assertEqual(second["skipped"], 2)
        self.assertEqual(self.count_objects("group"), before, "对象总数必须不变")

    def test_missing_parent_is_error_not_created(self):
        text = _csv("高一(2)班,不存在的年级", header=self.HEADER)
        status, payload = self.post("classes", text)
        self.assertEqual(status, 400)
        self.assertEqual(payload["errors"][0]["line"], 2, "错误必须带物理行号")
        self.assertEqual(self.count_objects("group", "不存在的年级"), 0,
                         "🔴 绝不隐式创建上级")
        self.assertEqual(self.count_objects("group", "高一(2)班"), 0, "整份不写")

    def test_parent_declared_later_is_error(self):
        text = _csv("高一(2)班,高一年级", "高一年级,", header=self.HEADER)
        status, payload = self.post("classes", text)
        self.assertEqual(status, 400)
        self.assertIn("请把上级排在它前面", payload["errors"][0]["message"])

    def test_unknown_column_rejected(self):
        text = _csv("高一(2)班,,备注", header="名称,上级,备注")
        status, payload = self.post("classes", text)
        self.assertEqual(status, 400)
        self.assertIn("备注", payload["errors"][0]["message"])


# ---------------------------------------------------------------------------
# 学生
# ---------------------------------------------------------------------------


class TestStudents(ImportObjectsCase):
    HEADER = "姓名,班级"

    def test_creates_students_under_class(self):
        text = _csv("李小明,高一(1)班", "王红,高一(1)班", header=self.HEADER)
        payload = self.post("students", text)
        self.assertEqual(payload["created"], 2, payload)
        sid = self.conn.execute(
            "SELECT id FROM objects WHERE org_id = ? AND name = '李小明'", (self.org_id,)
        ).fetchone()["id"]
        self.assertTrue(self.is_child(self.class_id, sid))

    def test_missing_class_is_error(self):
        text = _csv("李小明,不存在的班", header=self.HEADER)
        status, payload = self.post("students", text)
        self.assertEqual(status, 400)
        self.assertEqual(payload["errors"][0]["line"], 2)
        self.assertEqual(self.count_objects("user", "李小明"), 0)

    def test_duplicate_name_skipped_with_warning(self):
        text = _csv("李小明,高一(1)班", header=self.HEADER)
        self.post("students", text)
        second = self.post("students", text)
        self.assertTrue(second["ok"])
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(len(second["warnings"]), 1, "跳过必须看得见，不能静默丢学生")
        self.assertEqual(self.count_objects("user", "李小明"), 1)


# ---------------------------------------------------------------------------
# 教师
# ---------------------------------------------------------------------------


class TestTeachers(ImportObjectsCase):
    HEADER = "姓名,登录名,所属组"

    def _uid_by_login(self, login: str) -> str | None:
        row = self.conn.execute("SELECT id FROM users WHERE login = ?", (login,)).fetchone()
        return row["id"] if row else None

    def test_creates_account_and_grant(self):
        text = _csv("李老师,li_laoshi,高一(1)班", header=self.HEADER)
        payload = self.post("teachers", text)
        self.assertEqual(payload["created"], 1, payload)
        self.assertEqual(payload["grants"], 1)
        self.assertEqual(len(payload["credentials"]), 1, "必须回传一次性初始口令")
        self.assertEqual(payload["credentials"][0]["login"], "li_laoshi")

        uid = self._uid_by_login("li_laoshi")
        self.assertIsNotNone(uid)
        # 🔴 只建账号不授权 = 登录后什么都看不到（第 12 处静默失效同型）
        self.assertEqual(
            effective_level(self.conn, uid, self.class_id), "propose",
            "teacher 天花板是 propose：授 own 的有效档必须是 propose（不是 None）",
        )

    def test_grant_is_written(self):
        text = _csv("李老师,li_laoshi,高一(1)班", header=self.HEADER)
        self.post("teachers", text)
        uid = self._uid_by_login("li_laoshi")
        row = self.conn.execute(
            "SELECT level FROM group_roles WHERE org_id = ? AND group_id = ? AND user_id = ?",
            (self.org_id, self.class_id, uid),
        ).fetchone()
        self.assertIsNotNone(row, "🔴 授权行必须真落库")

    def test_dry_run_returns_no_credentials(self):
        text = _csv("李老师,li_laoshi,高一(1)班", header=self.HEADER)
        payload = self.post("teachers", text, dry_run=True)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["credentials"], [], "预演口令不会落库，给了会误导")
        self.assertIsNone(self._uid_by_login("li_laoshi"), "预演不得写库")

    def test_login_conflict_with_other_name(self):
        text = _csv("另一个人,t_obj,高一(1)班", header=self.HEADER)
        status, payload = self.post("teachers", text)
        self.assertEqual(status, 400)
        self.assertIn("已被「张老师」占用", payload["errors"][0]["message"])

    def test_same_person_two_groups(self):
        other = og.create_object(self.conn, self.org_id, "group", "高一(3)班")
        og.add_edge(self.conn, self.root_id, other)
        text = _csv("李老师,li_laoshi,高一(1)班", "李老师,li_laoshi,高一(3)班", header=self.HEADER)
        payload = self.post("teachers", text)
        self.assertEqual(payload["created"], 1, "同一人只建一个对象")
        self.assertEqual(payload["skipped"], 1)
        self.assertEqual(payload["grants"], 2, "两个组都要授权")
        uid = self._uid_by_login("li_laoshi")
        self.assertEqual(effective_level(self.conn, uid, other), "propose")


# ---------------------------------------------------------------------------
# 场地
# ---------------------------------------------------------------------------


class TestResources(ImportObjectsCase):
    HEADER = "名称,资源类型,容量"

    def test_creates_resource_with_capacity_and_type(self):
        text = _csv("化学实验室,实验室,40", header=self.HEADER)
        payload = self.post("resources", text)
        self.assertEqual(payload["created"], 1, payload)
        row = self.conn.execute(
            "SELECT capacity, resource_type FROM objects WHERE org_id = ? AND name = '化学实验室'",
            (self.org_id,),
        ).fetchone()
        self.assertEqual(row["capacity"], 40)
        self.assertEqual(row["resource_type"], "实验室")

    def test_bad_capacity_is_error(self):
        text = _csv("化学实验室,实验室,四十", header=self.HEADER)
        status, payload = self.post("resources", text)
        self.assertEqual(status, 400)
        self.assertEqual(payload["errors"][0]["line"], 2)


# ---------------------------------------------------------------------------
# 分批 / 编码 / 权限
# ---------------------------------------------------------------------------


class TestBatchAndEncoding(ImportObjectsCase):
    def test_truncates_instead_of_400(self):
        from server import b_import_common as C

        old = C.MAX_ROWS
        C.MAX_ROWS = 3
        try:
            rows = [f"学生{i},高一(1)班" for i in range(4)]
            payload = self.post("students", _csv(*rows, header="姓名,班级"))
        finally:
            C.MAX_ROWS = old
        self.assertTrue(payload["ok"], "超上限不是错误：必须先写前 3 行")
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["created"], 3)
        self.assertIn("还剩 1 行", payload["next_hint"])

    def test_gb18030_raw_body(self):
        text = _csv("李小明,高一(1)班", header="姓名,班级")
        payload = self.post("students", text, encoding="gb18030")
        self.assertEqual(payload["encoding"], "gb18030")
        self.assertEqual(payload["created"], 1)

    def test_xlsx_bytes_hint(self):
        """xlsx 是压缩包，任何编码都解不开；文案必须直接说「另存为」。"""
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post("students", b"PK\x03\x04fake")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("另存为", ctx.exception.message)


class TestPermissions(ImportObjectsCase):
    def test_teacher_forbidden(self):
        text = _csv("李小明,高一(1)班", header="姓名,班级")
        with self.assertRaises(Exception) as ctx:
            self.post("students", text, headers=self.teacher_headers)
        self.assertEqual(getattr(ctx.exception, "status", None), 403)

    def test_unknown_type_rejected(self):
        with self.assertRaises(Exception) as ctx:
            self.post("buildings", "名称\nA\n", headers=self.admin_headers)
        self.assertEqual(getattr(ctx.exception, "status", None), 400)

    def test_default_dry_run_is_true(self):
        """不显式要求写库时绝不写（安全默认值，与 /api/import/csv 同口径）。"""
        from server import api_import_objects

        text = _csv("李小明,高一(1)班", header="姓名,班级")
        payload = api_import_objects.import_objects(
            "POST", "/api/import/objects",
            {"type": ["students"], "group": [self.class_id]},
            text.encode("utf-8"), self.admin_headers,
        )
        self.assertTrue(payload["dry_run"])
        self.assertEqual(self.count_objects("user", "李小明"), 0)


# ---------------------------------------------------------------------------
# 模板
# ---------------------------------------------------------------------------


class TestTemplate(unittest.TestCase):
    def test_all_types_have_templates(self):
        sys.path.insert(0, os.path.join(ROOT, "src"))
        try:
            from server import b_import_common as C
        finally:
            sys.path.pop()
        for kind in ("schedules", "classes", "teachers", "students", "resources"):
            text = C.build_template(kind)
            self.assertFalse(text.startswith("#"), f"{kind} 模板第一行必须是表头")
            self.assertIn("\n", text)
        # 判据：星期「周五」与「5」两种写法都要说明清楚
        sched = C.build_template("schedules")
        self.assertIn("周五", sched)
        self.assertIn("1=周一", sched)

    def test_template_is_parseable(self):
        """模板本身必须能被导入器解析（说明行以 # 开头 → 跳过）。"""
        sys.path.insert(0, os.path.join(ROOT, "src"))
        try:
            from server import b_import_common as C
        finally:
            sys.path.pop()
        for kind, text in C.TEMPLATES.items():
            header, rows = C.parse_table(text)
            self.assertTrue(header, f"{kind} 模板没有表头")
            self.assertEqual(len(rows), 1, f"{kind} 模板应恰好 1 行示例数据")


if __name__ == "__main__":
    unittest.main(verbosity=2)

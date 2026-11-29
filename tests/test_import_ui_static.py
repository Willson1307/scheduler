"""批量导入前端入口（卡 import-ui，2026-11-28）：静态约定与「三件套」回归断言。

为什么要有：
  1. 导入功能由三处拼成：后端路由 `api_import.py`（早已存在）、前端区块
     （`#secImport` + `#impFile` + `#impBtn`）、文档条目（`docs/07` §15）。
     少任何一处都表现为**静默失效**——2026-11-28 实测前，后端接口一直可用，
     而页面上根本没有入口，于是对外只能口头说「后端支持」。
  2. 「新增接口三件套」（ROUTES 自动注册 / doctor 白名单 / 契约条目）靠人记
     一定会漏：本文件把这三条变成会红的断言，漏一条就红。
  3. 前端两条安全/安全默认断言：`dry_run` 缺省为真（不勾「确认写入」绝不写库）、
     全站零 `innerHTML` 赋值（AGENTS §8）。

⛔ 只做静态断言 + 模块级检查：不打网络、不动数据库，断网也能跑。
"""

from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class TestImportEntryDom(unittest.TestCase):
    """前端区块：三处 id 少一个，按钮就是哑的。"""

    def test_section_exists_in_tools_belt(self):
        html = _read("web/index.html")
        self.assertIn('id="secImport"', html, "缺少「批量导入」区块")
        # 位置约束：属于工具区，必须排在周视图之后（不要挤进主线三块）
        self.assertGreater(html.index('id="secImport"'), html.index('id="secWeek"'),
                           "批量导入属于工具，不应排在周视图之前")

    def test_form_nodes_present(self):
        html = _read("web/index.html")
        for node in ('id="impFile"', 'id="impBtn"', 'id="impBox"', 'id="impErr"',
                     'id="impCommit"', 'id="impSum"'):
            self.assertIn(node, html, "缺少节点 %s" % node)
        self.assertIn('accept=".csv', html, "文件选择框必须限定 .csv（提示性过滤）")

    def test_error_banner_outside_details(self):
        """失败横幅必须留在折叠区之外：折起来也要看得见失败。"""
        html = _read("web/index.html")
        banner = html.index('id="impErr"')
        details = html.index('id="impDetails"')
        self.assertLess(banner, details, "impErr 必须在 impDetails 之前，否则折叠后看不见失败")


class TestImportScript(unittest.TestCase):
    """app.js：请求形态与安全默认值。"""

    def test_posts_raw_bytes_not_json(self):
        src = _read("web/app.js")
        self.assertIn("function runImport(", src, "缺少 runImport")
        self.assertIn("'/api/import/csv'", src, "请求路径必须与后端 ROUTES 一致")
        self.assertIn("'Content-Type': 'text/csv'", src,
                      "必须按原始字节发 text/csv：先 decode 会把 GB18030 救不回来")

    def test_dry_run_defaults_to_true(self):
        """不勾「确认写入」时 dry_run 必须为 true —— 误点不能写库。"""
        src = _read("web/app.js")
        m = re.search(r"const dryRun = ([^;]+);", src)
        self.assertIsNotNone(m, "找不到 dryRun 的取值处")
        expr = m.group(1)
        self.assertIn("impCommit", expr)
        self.assertTrue(expr.strip().startswith("!"),
                        "dryRun 必须是「未勾选即 true」：%r" % expr)

    def test_no_innerHTML_assignment(self):
        src = _read("web/app.js")
        hits = re.findall(r"\.innerHTML\s*(?:\+)?=", src)
        self.assertEqual(hits, [], "AGENTS §8：全站禁止 innerHTML 赋值")

    def test_both_error_shapes_handled(self):
        """后端 400 有两种形状（{"error":...} / {"ok":false,"errors":[...]}）。"""
        src = _read("web/app.js")
        self.assertIn("function importErrorsOf(", src)
        block = src[src.index("function importErrorsOf("):]
        block = block[:block.index("\n}")]
        self.assertIn("errors", block, "必须优先读 errors 数组（带行号）")
        self.assertIn("extractMessage", block, "编码错是扁平 {\"error\":...}，必须兜住")


class TestImportTrinity(unittest.TestCase):
    """三件套：ROUTES 注册 / doctor 白名单 / 契约条目。"""

    def test_route_registered(self):
        sys.path.insert(0, os.path.join(ROOT, "src"))
        try:
            from server import api_import, routes
        finally:
            sys.path.pop()
        key = ("POST", "/api/import/csv")
        self.assertIn(key, api_import.ROUTES)
        routes.reset_cache()
        try:
            self.assertIn(key, routes.scan(), "约定式扫描必须能发现该路由")
        finally:
            routes.reset_cache()

    def test_doctor_whitelist_covers_it(self):
        """doctor 的 EXPECTED_ROUTES 必须登记（同 ASSET_VERSION 同步约定）。"""
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        try:
            import doctor
        finally:
            sys.path.pop()
        self.assertIn(("POST", "/api/import/csv"), doctor.EXPECTED_ROUTES)

    def test_contract_doc_has_entry(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("/api/import/csv", doc, "R12.8：接口变了契约文档必须同改")
        self.assertIn("## 15.", doc, "契约条目应带编号，便于对照")


class TestImportFileGuard(unittest.TestCase):
    """B2（2026-11-29）：.xlsx 必须在**两条导入路径**上都被拦下。

    只拦一条的后果：另一条路径的用户拿到「CSV 编码既不是 UTF-8 也不是 GB18030」，
    然后去反复改编码 —— 改十次也不会对（xlsx 是 zip 包，不是文本）。
    """

    def test_single_shared_guard(self):
        src = _read("web/app.js")
        self.assertEqual(
            src.count("function rejectBadImportFile("), 1,
            "闸门只应有一个实现（文案两处写会漂移）",
        )
        self.assertEqual(
            src.count("if (rejectBadImportFile(file, errBox)) return;"), 2,
            "课表导入与对象导入都要调用同一个闸门（少一处 = 那条路径仍会误导用户）",
        )

    def test_guard_covers_xlsx(self):
        src = _read("web/app.js")
        block = src[src.index("function rejectBadImportFile("):]
        block = block[:block.index("\n}\n")]
        self.assertIn("xlsx", block, "必须识别 .xlsx")
        self.assertIn("另存为", block, "文案要告诉用户怎么做")

    def test_server_side_magic_bytes_still_guarded(self):
        """前端拦不住 curl 直传：服务端魔数拦截是第二道保险。"""
        src = _read("src/server/b_import_common.py")
        self.assertIn(r"PK\x03\x04", src, "服务端必须按 zip 魔数识别 .xlsx")
        self.assertIn("另存为", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)

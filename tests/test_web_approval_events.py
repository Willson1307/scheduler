"""D2：审批审计界面（前端消费 `GET /api/approvals/events`）。

运行：python -m unittest discover -s tests -p "test_web_approval_events.py" -v

这一类只能静态钉（前端无 DOM 运行环境）：断言「入口在、动作清单全、不越权过滤、
不用 innerHTML、动作中文映射覆盖后端 6 种」。
行为本身由后端 test_b8_approval 的审计用例保证。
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


class TestAuditUI(unittest.TestCase):
    def setUp(self):
        self.src = _read("web/app.js")

    def test_entry_wired(self):
        self.assertIn("function openAuditTrail(", self.src)
        self.assertIn("/api/approvals/events", self.src)
        self.assertIn("审计轨迹", self.src)

    def test_button_per_request(self):
        """每条请求卡片都要有入口（不是只在页面顶部放一个）。"""
        start = self.src.index("function renderRequestItem(")
        block = self.src[start:start + 3000]
        self.assertIn("openAuditTrail(", block)

    def test_all_actions_have_chinese(self):
        raw = self.src[self.src.index("const AUDIT_ACTION_CN"):]
        block = raw[:raw.index("};")]
        for action in ("submit", "approve", "reject", "withdraw", "apply", "fail"):
            self.assertIn(action + ":", block, f"缺 {action} 的中文映射")

    def test_no_client_side_filtering(self):
        """可见性由后端 can_view_request 决定，前端不得自己过滤。"""
        start = self.src.index("async function openAuditTrail(")
        block = self.src[start:start + 2200]
        self.assertNotIn("can_view", block)
        self.assertNotIn("requester_id ===", block)

    def test_no_innerhtml(self):
        start = self.src.index("async function openAuditTrail(")
        block = self.src[start:start + 2200]
        self.assertNotIn("innerHTML", block)

    def test_detail_never_throws(self):
        """detail 是外部 JSON：解析失败不能把弹层搞崩。"""
        self.assertIn("function auditDetailText(", self.src)
        start = self.src.index("function auditDetailText(")
        block = self.src[start:start + 600]
        self.assertIn("typeof detail !== 'object'", block)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""T31 前端界面核对：主界面「智能体」列表 + 添加/编辑弹窗 + 样式与接口调用。

断言：
- index.html 里有智能体区块、添加弹窗、编辑弹窗的关键 id 和中文文案；
- 智能体区块放在会话列表上方；
- app.js 调用了 /api/agents、/api/agents/candidates、POST/PATCH/DELETE、/test，
  发消息时会带 agent_id，轮询会定时刷新智能体；
- 动态文本只用 textContent（前端没有 innerHTML 赋值）；
- style.css 里存在 T31 用到的主要样式类和窄屏规则。
"""

from __future__ import annotations

import html
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "agent_router" / "web"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class AgentsUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index_html = read_text(WEB / "index.html")
        cls.index_text = html.unescape(cls.index_html)
        cls.app_js = read_text(WEB / "app.js")
        cls.style_css = read_text(WEB / "style.css")

    # ---- 主界面智能体区块 ----

    def test_sidebar_agent_section_exists_above_sessions(self):
        for needle in (
            'id="agentSidebar"',
            'id="agentSidebarToggle"',
            'id="agentSidebarBody"',
            'id="agentCount"',
            'id="agentAddBtn"',
            'id="agentSideList"',
            "智能体",
            "＋ 添加",
        ):
            self.assertIn(needle, self.index_text, f"index.html 缺少智能体区块要素：{needle}")
        agent_pos = self.index_text.index('id="agentSidebar"')
        sessions_pos = self.index_text.index('id="searchInput"')
        self.assertLess(agent_pos, sessions_pos, "智能体区块应该放在会话列表上方")
        self.assertIn('id="chatAgentChip"', self.index_html)
        self.assertIn("aria-expanded", self.index_text)

    def test_sidebar_agent_styles_exist(self):
        for cls in (
            ".agent-side",
            ".agent-side-head",
            ".agent-side-toggle",
            ".agent-side-body",
            ".agent-side-list",
            ".agent-side-item",
            ".agent-side-main",
            ".agent-side-name",
            ".agent-side-sub",
            ".agent-side-status",
            ".agent-side-dot",
            ".agent-side-badge",
            ".agent-side-edit",
        ):
            self.assertIn(cls, self.style_css, f"style.css 缺少样式类：{cls}")
        self.assertRegex(self.style_css, r"@media\s*\(max-width:759px\)")
        self.assertIn(".agent-side-body{max-height:28vh}", self.style_css)

    # ---- 添加弹窗 ----

    def test_add_dialog_has_candidates_and_manual_form(self):
        for needle in (
            'id="agentAddOverlay"',
            'id="agentAddModal"',
            'id="agentAddCloseBtn"',
            'id="agentCandidateList"',
            'id="agentManualToggle"',
            'id="agentManualForm"',
            'id="agentManualName"',
            'id="agentManualCommand"',
            'id="agentManualProvider"',
            'id="agentManualKey"',
            'id="agentManualError"',
            'id="agentManualSaveBtn"',
            "添加智能体",
            "＋ 自己填一个（手动添加）",
            "my-cli --chat",
            "可不填：不填就用该供应商已存的 Key；填了就单独存给这个智能体",
        ):
            self.assertIn(needle, self.index_text, f"添加弹窗缺少：{needle}")

    def test_candidates_ui_mentions_installed_missing_and_copy(self):
        for needle in ("已装", "没装", "已添加", "复制", "建议安装提示", "/api/agents/candidates", "install_hint", "copyInstallHint"):
            self.assertIn(needle, self.app_js, f"候选 CLI 界面缺少：{needle}")

    # ---- 编辑弹窗 ----

    def test_edit_dialog_exists_with_test_and_delete(self):
        for needle in (
            'id="agentEditOverlay"',
            'id="agentEditModal"',
            'id="agentEditName"',
            'id="agentEditProvider"',
            'id="agentEditModel"',
            'id="agentEditKey"',
            'id="agentEditKeyMasked"',
            'id="agentEditTestBtn"',
            'id="agentEditDeleteBtn"',
            'id="agentEditSaveBtn"',
            'id="agentEditTestResult"',
            'id="agentEditError"',
            "编辑智能体",
            "留空 = 不改 Key",
        ):
            self.assertIn(needle, self.index_text, f"编辑弹窗缺少：{needle}")
        self.assertIn("当前 Key", self.app_js)
        edit_pos = self.index_html.index('id="agentEditTitle"')
        self.assertIn("测试", self.index_html[edit_pos - 200:edit_pos + 4000])

    # ---- 接口调用 ----

    def test_app_js_calls_agent_endpoints(self):
        for needle in (
            '"/api/agents"',
            '"/api/agents/candidates"',
            '"/api/agents/"',
            '"/test"',
            '"/api/agent/settings"',
            'apiJson("/api/agents", "POST", payload)',
            'apiJson("/api/agents/" + encodeURIComponent(id), "PATCH", payload)',
            '{ method: "DELETE" }',
            'apiJson("/api/agents/" + encodeURIComponent(id) + "/test", "POST", {})',
        ):
            self.assertIn(needle, self.app_js, f"app.js 缺少接口调用：{needle}")

    def test_app_js_selects_agent_for_session_and_sends_agent_id(self):
        for needle in (
            "agent_id",
            "createSessionRemote(agentId)",
            "payload.agent_id = agentId",
            "agentForSession",
            "chooseAgent",
            "SESSION_AGENTS_KEY",
        ):
            self.assertIn(needle, self.app_js, f"app.js 缺少智能体会话逻辑：{needle}")
        # 发消息时把 agent_id 放进 POST /messages 的请求体
        send_pos = self.app_js.index("function sendMessage")
        send_body = self.app_js[send_pos:send_pos + 2000]
        self.assertIn('"/messages"', send_body)
        self.assertIn("payload.agent_id = agentId", send_body)

    def test_app_js_polls_agents_and_updates_status_text(self):
        poll_pos = self.app_js.index("function pollTick")
        poll_body = self.app_js[poll_pos:poll_pos + 2500]
        self.assertIn("loadAgents()", poll_body)
        self.assertIn(">= 3000", poll_body)
        for text in ("空闲", "正在干活", "没装 CLI", "没配 Key", "agentRunningTitle"):
            self.assertIn(text, self.app_js, f"智能体状态文案/逻辑缺少：{text}")

    # ---- 渲染安全 ----

    def test_dynamic_text_uses_textcontent_not_innerhtml(self):
        self.assertNotIn("innerHTML", self.app_js)
        # textContent 刷新的同时不重建正在编辑的输入：智能体列表按 id 复用行
        self.assertIn("agentRowEls", self.app_js)
        self.assertIn("insertBefore(row, expected)", self.app_js)
        self.assertNotIn("alert(", self.app_js)


if __name__ == "__main__":
    unittest.main()

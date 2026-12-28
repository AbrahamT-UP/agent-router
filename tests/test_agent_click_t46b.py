"""T46b 验收：点选智能体自动打开第一个对话 + 回复颜色保存后立即生效（前端静态检查）。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "agent_router" / "web"
APP_JS = WEB / "app.js"
STYLE_CSS = WEB / "style.css"


class AgentClickAndColorRefreshUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = APP_JS.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")

    def test_click_agent_row_opens_first_session_via_shared_function(self):
        # 按会话列表顺序找第一条非群聊会话，不再按更新时间挑
        self.assertIn("function agentFirstSession(agentId)", self.js)
        self.assertNotIn("function agentLatestSession", self.js)
        first_pos = self.js.index("function agentFirstSession")
        first_block = self.js[first_pos:first_pos + 800]
        self.assertIn('session.kind === "group"', first_block)
        self.assertIn("agentForSession(session.id) !== agentId", first_block)
        self.assertIn("return session;", first_block)

        # 左侧点选智能体和快捷键都调用 switchToAgentChat
        choose_pos = self.js.index("function chooseAgent(agentId)")
        choose_block = self.js[choose_pos:choose_pos + 900]
        self.assertIn("switchToAgentChat(agentId);", choose_block)
        switch_pos = self.js.index("function switchToAgentChat(agentId)")
        switch_block = self.js[switch_pos:switch_pos + 1800]
        self.assertIn("agentFirstSession(agentId)", switch_block)
        self.assertIn("createSessionRemote(agentId)", switch_block)
        self.assertIn("focusMessageInput();", switch_block)
        # 已经在它的会话里就提前返回，不重建会话
        self.assertIn("agentForSession(active.id) === agentId", switch_block)

    def test_row_click_ignores_edit_badge_and_new_session_buttons(self):
        row_pos = self.js.index("function buildAgentRow(id)")
        row_block = self.js[row_pos:row_pos + 2600]
        self.assertIn("li.addEventListener(\"click\"", row_block)
        self.assertIn('.agent-side-edit"', row_block)
        self.assertIn('.agent-side-badge"', row_block)
        self.assertIn("chooseAgent(id);", row_block)
        # ＋ 会话 按钮独立绑定，不在行点击里
        self.assertIn(
            'agentNewSessionBtn.addEventListener("click", openSessionAgentDialog)',
            self.js,
        )

    def test_save_color_rerenders_chat_sidebar_and_chip_immediately(self):
        self.assertIn("function mergeSavedAgentLocally(updated)", self.js)
        save_pos = self.js.index("function saveEditAgent()")
        save_block = self.js[save_pos:save_pos + 1800]
        self.assertIn("mergeSavedAgentLocally(data && data.agent);", save_block)
        self.assertIn("renderAgents();", save_block)
        self.assertIn("renderChat();", save_block)
        # 本地保存后让更早发出的旧 /api/agents 响应失效
        self.assertIn("state.agents.loadSeq", self.js)

    def test_sidebar_name_and_hotkey_use_agent_color_in_both_themes(self):
        for token in (
            ".agent-side-item.has-agent-color .agent-side-main .agent-side-name",
            ".agent-side-item.has-agent-color .agent-side-main .agent-side-hotkey",
            ":root[data-theme=\"light\"] .agent-side-item.has-agent-color .agent-side-main .agent-side-hotkey",
            "var(--agent-reply-color-light,var(--agent-reply-color))",
        ):
            self.assertIn(token, self.css, f"style.css 缺少 T46b 颜色规则：{token}")

    def test_existing_group_and_mention_colors_untouched(self):
        self.assertIn(".conv-item.is-group .conv-title{color:var(--red-strong)}", self.css)
        self.assertIn(".mention-item:hover,.mention-item.is-active", self.css)
        self.assertRegex(self.css, re.escape("rgba(var(--green-rgb),.09)"))


if __name__ == "__main__":
    unittest.main()

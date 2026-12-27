"""T33 群聊前端核对：新建群聊、群聊窗口、成员状态、@名字联想、工作过程与样式。

字符串断言 index.html / app.js / style.css 的关键结构与接口用法。
"""

from __future__ import annotations

import html
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "agent_router" / "web"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class GroupChatUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index_html = read_text(WEB / "index.html")
        cls.index_text = html.unescape(cls.index_html)
        cls.app_js = read_text(WEB / "app.js")
        cls.style_css = read_text(WEB / "style.css")

    # ---- index.html 结构 ----

    def test_index_has_group_create_dialog(self):
        for needle in (
            'id="newGroupBtn"',
            'id="groupCreateOverlay"',
            'id="groupCreateModal"',
            'id="groupTitleInput"',
            'id="groupMemberList"',
            'id="groupPickCount"',
            'id="groupCreateConfirmBtn"',
            'id="groupCreateCancelBtn"',
            'id="groupCreateError"',
            "新建群聊",
            "建群聊",
            "群成员",
            "群名",
        ):
            self.assertIn(needle, self.index_text, f"index.html 缺少建群聊要素：{needle}")

    def test_index_has_member_bar_work_container_and_mention_popover(self):
        for needle in (
            'id="groupMemberBar"',
            'id="groupWorkTemplate"',
            'id="mentionPopover"',
            'id="mentionList"',
            'id="sessionFilterClearBtn"',
            'class="conv-kind"',
            "群成员状态",
            "群成员名字候选",
        ):
            self.assertIn(needle, self.index_text, f"index.html 缺少群聊 UI 要素：{needle}")

    # ---- app.js 建群、群聊发送、任务与步骤 ----

    def test_app_js_creates_group_session_with_kind_group(self):
        for needle in (
            'apiJson("/api/sessions", "POST", payload)',
            'kind:"group"',
            'members: ids',
            "openGroupCreateDialog",
            "createGroupFromDialog",
            "groupChoiceBoxes",
            "box.checked = true",
            "loadSessionTasks(session.id)",
        ):
            self.assertIn(needle, self.app_js, f"app.js 缺少建群聊逻辑：{needle}")

    def test_app_js_group_message_send_and_tasks_handling(self):
        send_pos = self.app_js.index("function sendMessage")
        send_body = self.app_js[send_pos:send_pos + 2600]
        for needle in (
            '"/messages"',
            'isGroupRequest = session.kind === "group"',
            "payload = { content: text }",
            "payload.agent_id = agentId",
            "registerGroupSendTasks(targetId, data)",
        ):
            self.assertIn(needle, send_body, f"sendMessage 缺少群聊发送逻辑：{needle}")
        for needle in (
            "Array.isArray(data.tasks)",
            "item.task_id",
            "refreshGroupWork(item.task_id)",
            '"/api/tasks/"',
            "pollGroupWorkTick",
            "正在干活",
        ):
            self.assertIn(needle, self.app_js, f"app.js 缺少群聊任务轮询逻辑：{needle}")

    def test_app_js_renders_agent_name_color_avatar_and_error(self):
        for needle in (
            "agent_name",
            "makeAgentAvatar",
            "agentColorFor",
            "GROUP_AGENT_PALETTE",
            "groupMessageError",
            "msg-error",
            "出错了：",
            "group-msg",
            "conv-kind",
            "群 · ",
        ):
            self.assertIn(needle, self.app_js, f"app.js 缺少群聊消息渲染：{needle}")

    def test_app_js_reuses_steps_for_group_work_process(self):
        for needle in (
            "buildStepItem",
            "renderSteps",
            "renderGroupWorkBlock",
            "groupWorkTemplate",
            "group-work-toggle",
            "step-head",
            "step-summary",
            "groupStepExpanded",
            "toggleGroupWork",
            "自动展开",
        ):
            self.assertIn(needle, self.app_js, f"app.js 缺少群聊工作过程：{needle}")

    def test_app_js_mention_popover_and_keyboard_navigation(self):
        for needle in (
            "updateMentionPopover",
            "groupMentionMembers",
            "renderMentionList",
            "selectMention",
            "moveMentionActive",
            '"@" + item.name + " "',
            'event.key === "ArrowDown"',
            'event.key === "ArrowUp"',
            'event.key === "Escape"',
            "mention-item",
            "群聊里写 @名字 说话（不 @ 就是全员都要回）",
        ):
            self.assertIn(needle, self.app_js, f"app.js 缺少 @联想逻辑：{needle}")

    def test_app_js_member_status_bar_and_agent_filter(self):
        for needle in (
            "renderGroupMemberBar",
            "groupMemberStatus",
            "activeGroupWorkForAgent",
            "工作中 · 第",
            "空闲",
            "没装 CLI",
            "没配 Key",
            "state.agentFilter",
            "sessionFilterClearBtn",
            "s.members.indexOf(filterId)",
            "reconcileGroupWork",
        ):
            self.assertIn(needle, self.app_js, f"app.js 缺少成员状态/筛选逻辑：{needle}")
        poll_pos = self.app_js.index("function pollTick")
        poll_body = self.app_js[poll_pos:poll_pos + 2600]
        self.assertIn("loadAgents()", poll_body)
        self.assertIn("pollGroupWorkTick()", poll_body)
        self.assertIn(">= 3000", poll_body)

    def test_app_js_keeps_textcontent_only(self):
        self.assertNotIn("innerHTML", self.app_js)
        self.assertNotIn("insertAdjacentHTML", self.app_js)
        self.assertIn("makeEl(", self.app_js)

    # ---- style.css ----

    def test_style_css_has_group_chat_classes(self):
        for cls in (
            ".conv-kind",
            ".session-filter-clear",
            ".group-member-bar",
            ".group-member",
            ".group-member-dot",
            ".group-member-status",
            ".agent-avatar",
            ".msg-error",
            ".group-running-status",
            ".group-work",
            ".group-work-toggle",
            ".group-work-steps",
            ".mention-popover",
            ".mention-list",
            ".mention-item",
            ".mention-item.is-active",
            ".group-member-list",
            ".group-member-choice",
        ):
            self.assertIn(cls, self.style_css, f"style.css 缺少群聊样式类：{cls}")
        self.assertRegex(self.style_css, r"@media\s*\(max-width:759px\)")


if __name__ == "__main__":
    unittest.main()

"""T46 验收：智能体快捷键（后端校验/规范化/冲突 + 前端录制控件、侧栏显示、快捷键一览与触发）。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import agents, clis, providers, web  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "agent_router" / "web"
INDEX_HTML = WEB / "index.html"
APP_JS = WEB / "app.js"

HOTKEY_FORMAT_ERROR = "快捷键要带修饰键，例如 Alt+1 或 Ctrl+Shift+K"

BASE_PROVIDER = {
    "label": "DeepSeek",
    "kind": "anthropic",
    "base_url": "https://api.deepseek.com/anthropic",
    "model": "deepseek-v4-flash",
    "api_key": "",
}


def make_agent(agent_id: str = "ag_aaaaaaaa", name: str = "默认智能体", hotkey: str = "") -> dict:
    item = {
        "id": agent_id,
        "name": name,
        "cli": "claude",
        "command": "",
        "provider_id": "deepseek",
        "model": "deepseek-v4-flash",
        "base_url": "",
        "work_dir": "",
        "created_at": 1,
    }
    if hotkey:
        item["hotkey"] = hotkey
    return item


class AgentHotkeyApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        cls._old_key_env = {}
        for preset in providers.PRESETS.values():
            if preset.key_env:
                cls._old_key_env[preset.key_env] = os.environ.pop(preset.key_env, None)
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.data = Path(cls.tmp.name) / "data"
        cls.data.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.data)
        cls.server = web.create_server("127.0.0.1", 0)
        cls.host, cls.port = cls.server.server_address[0], cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        if cls._old_env is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = cls._old_env
        for name, old in cls._old_key_env.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        cls.tmp.cleanup()

    def setUp(self):
        self._detect_patcher = mock.patch.object(
            clis, "detect_cli", side_effect=self._fake_detect
        )
        self._detect_patcher.start()
        self.addCleanup(self._detect_patcher.stop)
        self._write_config(
            {
                "cli": "claude",
                "provider": {
                    "default": "deepseek",
                    "providers": {"deepseek": dict(BASE_PROVIDER)},
                },
                "agents": [make_agent()],
            }
        )

    def _fake_detect(self, cli_id, registry=None, **kwargs):
        spec = clis.get_cli(cli_id, registry)
        return clis.CliStatus(
            id=spec.id,
            name=spec.name,
            found=True,
            path=f"/usr/local/bin/{spec.executable}",
            version="1.2.3",
            supported=True,
            install_hint=spec.install_hint(),
        )

    def _write_config(self, cfg: dict) -> None:
        (self.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _read_config(self) -> dict:
        return json.loads((self.data / "config.json").read_text(encoding="utf-8"))

    def _request(self, method: str, path: str, payload=None):
        import http.client

        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            headers = {}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            data = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, data, raw
        finally:
            conn.close()

    def _agent_item(self, agent_id: str = "ag_aaaaaaaa") -> dict:
        status, data, raw = self._request("GET", "/api/agents")
        self.assertEqual(status, 200, raw)
        return next(it for it in data["items"] if it["id"] == agent_id)

    # ---- 后端 ----

    def test_default_hotkey_is_empty_string(self):
        item = self._agent_item()
        self.assertEqual(item["hotkey"], "")

    def test_update_hotkey_normalized_saved_and_returned(self):
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"hotkey": "meta+shift+k"}
        )
        self.assertEqual(status, 200, raw)
        # 修饰键按 Ctrl+Alt+Shift+Meta 排序，主键大写
        self.assertEqual(data["agent"]["hotkey"], "Shift+Meta+K")
        self.assertEqual(self._agent_item()["hotkey"], "Shift+Meta+K")
        self.assertEqual(self._read_config()["agents"][0]["hotkey"], "Shift+Meta+K")

        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"hotkey": " alt + ctrl + f12 "}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["hotkey"], "Ctrl+Alt+F12")

    def test_empty_hotkey_clears_and_missing_key_keeps_old_value(self):
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"hotkey": "Alt+1"}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["hotkey"], "Alt+1")

        # 不传 hotkey = 不改
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"name": "只改名字"}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["name"], "只改名字")
        self.assertEqual(data["agent"]["hotkey"], "Alt+1")
        self.assertEqual(self._agent_item()["hotkey"], "Alt+1")

        # 传空字符串 = 清空快捷键
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"hotkey": ""}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["hotkey"], "")
        self.assertEqual(self._agent_item()["hotkey"], "")

    def test_invalid_hotkey_rejected_with_chinese_error(self):
        for bad in (
            "1",
            "K",
            "Ctrl",
            "Ctrl+Shift",
            "Ctrl++K",
            "Ctrl+Space",
            "Ctrl+F13",
            "Ctrl+F0",
            "Ctrl+1+2",
            "Win+K",
            "Ctrl+Shift+K+J",
            "Ctrl+1-2",
            123,
            ["Alt+1"],
        ):
            with self.subTest(hotkey=bad):
                status, data, _raw = self._request(
                    "PATCH", "/api/agents/ag_aaaaaaaa", {"hotkey": bad}
                )
                self.assertEqual(status, 400)
                self.assertEqual(data.get("error"), HOTKEY_FORMAT_ERROR)
        self.assertEqual(self._agent_item()["hotkey"], "")

    def test_duplicate_hotkey_rejected_ignoring_case_and_order(self):
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"hotkey": "Ctrl+Shift+K"}
        )
        self.assertEqual(status, 200, raw)

        # 新建第二个智能体，用大小写和顺序不同但冲突的快捷键
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {
                "name": "第二个",
                "cli": "claude",
                "provider_id": "deepseek",
                "hotkey": "shift+ctrl+k",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(data.get("error"), "这个快捷键已经被「默认智能体」占用了")

        # 先建第二个智能体（不设快捷键），再用 PATCH 抢同一个快捷键
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {"name": "第二个", "cli": "claude", "provider_id": "deepseek"},
        )
        self.assertEqual(status, 200, raw)
        second_id = data["agent"]["id"]
        status, data, raw = self._request(
            "PATCH", f"/api/agents/{second_id}", {"hotkey": "K+Shift+Ctrl"}
        )
        self.assertEqual(status, 400)
        self.assertEqual(data.get("error"), "这个快捷键已经被「默认智能体」占用了")
        self.assertEqual(self._agent_item(second_id)["hotkey"], "")

        # 第二个设自己的快捷键后，第一个改成一样的也要被拒
        status, data, raw = self._request(
            "PATCH", f"/api/agents/{second_id}", {"hotkey": "Alt+2"}
        )
        self.assertEqual(status, 200, raw)
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"hotkey": "alt+2"}
        )
        self.assertEqual(status, 400)
        self.assertEqual(data.get("error"), "这个快捷键已经被「第二个」占用了")
        self.assertEqual(self._agent_item()["hotkey"], "Ctrl+Shift+K")

        # 自己保存同一个快捷键不算冲突
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"hotkey": "ctrl+shift+k"}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["hotkey"], "Ctrl+Shift+K")

    def test_create_agent_accepts_hotkey(self):
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {
                "name": "快捷助手",
                "cli": "claude",
                "provider_id": "deepseek",
                "hotkey": "Alt+3",
            },
        )
        self.assertEqual(status, 200, raw)
        new_id = data["agent"]["id"]
        self.assertEqual(data["agent"]["hotkey"], "Alt+3")
        self.assertEqual(self._agent_item(new_id)["hotkey"], "Alt+3")

    def test_hotkey_normalizer_helper(self):
        self.assertEqual(agents.normalize_agent_hotkey(""), "")
        self.assertEqual(agents.normalize_agent_hotkey(None), "")
        self.assertEqual(
            agents.normalize_agent_hotkey("meta+alt+shift+ctrl+1"),
            "Ctrl+Alt+Shift+Meta+1",
        )
        self.assertEqual(agents.normalize_agent_hotkey("Ctrl+g"), "Ctrl+G")
        with self.assertRaises(agents.AgentError) as ctx:
            agents.normalize_agent_hotkey("Shift")
        self.assertEqual(str(ctx.exception), HOTKEY_FORMAT_ERROR)


class AgentHotkeyUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")

    def test_edit_modal_has_hotkey_recording_controls(self):
        for needle in (
            'id="agentEditHotkey"',
            'id="agentEditHotkeyClearBtn"',
            'readonly',
            "快捷键",
            "清除",
        ):
            self.assertIn(needle, self.html, f"编辑弹窗缺少快捷键控件：{needle}")
        hotkey_pos = self.html.index('id="agentEditHotkey"')
        modal_start = self.html.index('id="agentEditModal"')
        modal_end = self.html.index('id="groupCreateOverlay"')
        self.assertTrue(modal_start < hotkey_pos < modal_end)

    def test_js_has_hotkey_recording_and_matching_logic(self):
        for token in (
            "HOTKEY_FORMAT_ERROR_ZH",
            "normalizeHotkeyString",
            "hotkeyDisplayText",
            "parseHotkeySpec",
            "hotkeyEventMainKey",
            "hotkeyMatchesEvent",
            "findAgentByHotkey",
            "agentHotkeyKeydown",
            "triggerAgentHotkey",
            "switchToAgentChat",
            "initAgentHotkeyInput",
            'document.addEventListener("keydown", agentHotkeyKeydown, true)',
            'agentEditHotkey.addEventListener("click"',
            'agentEditHotkey.addEventListener("keydown"',
            'agentEditHotkeyClearBtn.addEventListener("click"',
            "请按下快捷键…",
            "未设置",
            "event.preventDefault();",
            'hotkey: state.agents.editHotkey || ""',
            "state.agents.editHotkey = normalizeHotkeyString(item.hotkey)",
            'createSessionRemote(agentId)',
            "只在工作台窗口聚焦时生效",
            "系统级热键",
            'makeEl("span", "agent-side-hotkey")',
            "row._hotkey.hidden = !item.hotkey",
        ):
            self.assertIn(token, self.js, f"app.js 缺少 T46 逻辑：{token}")
        self.assertNotIn("innerHTML", self.js)

    def test_shortcuts_modal_has_agent_hotkey_section(self):
        for needle in (
            'id="shortcutAgentList"',
            "智能体快捷键",
        ):
            self.assertIn(needle, self.html, f"快捷键弹窗缺少智能体快捷键一栏：{needle}")
        self.assertIn("renderShortcutAgentList", self.js)
        self.assertIn(
            "还没有智能体设置快捷键（在左侧智能体「编辑」里设置）", self.js
        )
        self.assertIn("切到它的聊天窗口", self.js)
        self.assertIn("renderShortcutAgentList();", self.js)


if __name__ == "__main__":
    unittest.main()

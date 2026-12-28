"""T45 验收：智能体回复颜色（后端校验/持久化 + 前端弹窗控件与消息着色静态检查）。"""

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
STYLE_CSS = WEB / "style.css"

COLOR_FORMAT_ERROR = "颜色格式不对，请输入像 #ff8a8a 这样的六位十六进制颜色"

BASE_PROVIDER = {
    "label": "DeepSeek",
    "kind": "anthropic",
    "base_url": "https://api.deepseek.com/anthropic",
    "model": "deepseek-v4-flash",
    "api_key": "",
}


def make_agent(agent_id: str = "ag_aaaaaaaa", name: str = "默认智能体") -> dict:
    return {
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


class AgentColorApiTest(unittest.TestCase):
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

    def test_default_color_is_empty_string(self):
        item = self._agent_item()
        self.assertEqual(item["color"], "")
        self.assertEqual(item["color_light"], "")

    def test_update_color_saved_and_returned_by_get_agents(self):
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"color": "#8FB7E8"}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["color"], "#8fb7e8")
        # 亮色版本已经压暗到浅色底上对比度 >= 4.5:1
        light = data["agent"]["color_light"]
        self.assertRegex(light, r"^#[0-9a-f]{6}$")
        contrast = agents._contrast_ratio(
            agents._relative_luminance(agents._hex_to_rgb(light)),
            agents._relative_luminance(agents.LIGHT_BG_RGB),
        )
        self.assertGreaterEqual(contrast, 4.5)

        item = self._agent_item()
        self.assertEqual(item["color"], "#8fb7e8")
        self.assertEqual(item["color_light"], light)
        self.assertEqual(self._read_config()["agents"][0]["color"], "#8fb7e8")

    def test_invalid_color_rejected_with_chinese_error(self):
        for bad in ("red", "ff8a8a", "#12345", "#1234567", "#gggggg", "#", 123, ["#ff8a8a"]):
            with self.subTest(color=bad):
                status, data, _raw = self._request(
                    "PATCH", "/api/agents/ag_aaaaaaaa", {"color": bad}
                )
                self.assertEqual(status, 400)
                self.assertEqual(data.get("error"), COLOR_FORMAT_ERROR)
        # 太暗 / 太亮也拒绝
        for bad in ("#000000", "#111111", "#333333", "#ffffff", "#f0f0f0"):
            with self.subTest(color=bad):
                status, data, _raw = self._request(
                    "PATCH", "/api/agents/ag_aaaaaaaa", {"color": bad}
                )
                self.assertEqual(status, 400)
                self.assertIn("颜色", data.get("error", ""))
        self.assertEqual(self._agent_item()["color"], "")

    def test_empty_color_clears_and_missing_key_keeps_old_value(self):
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"color": "#7ff0ab"}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["color"], "#7ff0ab")

        # 不传 color = 不改
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"name": "只改名字"}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["name"], "只改名字")
        self.assertEqual(data["agent"]["color"], "#7ff0ab")
        self.assertEqual(self._agent_item()["color"], "#7ff0ab")

        # 传空字符串 = 恢复默认色
        status, data, raw = self._request(
            "PATCH", "/api/agents/ag_aaaaaaaa", {"color": ""}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["color"], "")
        self.assertEqual(data["agent"]["color_light"], "")
        item = self._agent_item()
        self.assertEqual(item["color"], "")
        self.assertEqual(item["color_light"], "")

    def test_create_agent_accepts_color(self):
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {
                "name": "彩色助手",
                "cli": "claude",
                "provider_id": "deepseek",
                "color": "#ff9ecd",
            },
        )
        self.assertEqual(status, 200, raw)
        new_id = data["agent"]["id"]
        self.assertEqual(data["agent"]["color"], "#ff9ecd")
        self.assertRegex(data["agent"]["color_light"], r"^#[0-9a-f]{6}$")
        self.assertEqual(self._agent_item(new_id)["color"], "#ff9ecd")

    def test_all_preset_colors_pass_validation(self):
        for color in (
            "#ff8a8a", "#ffb86b", "#ffd23f", "#7ff0ab",
            "#67e8f9", "#8fb7e8", "#c4a7ff", "#ff9ecd",
        ):
            with self.subTest(color=color):
                normalized = agents.normalize_agent_color(color)
                self.assertEqual(normalized, color)
                light = agents.agent_color_light(color)
                self.assertRegex(light, r"^#[0-9a-f]{6}$")
                contrast = agents._contrast_ratio(
                    agents._relative_luminance(agents._hex_to_rgb(light)),
                    agents._relative_luminance(agents.LIGHT_BG_RGB),
                )
                self.assertGreaterEqual(contrast, 4.5)


class AgentColorUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")

    def test_edit_modal_has_color_controls_under_name(self):
        for needle in (
            'id="agentEditColorSwatches"',
            'id="agentEditColor"',
            'type="color"',
            'id="agentEditColorResetBtn"',
            'id="agentEditColorValue"',
            "回复颜色",
            "自定义",
            "恢复默认",
        ):
            self.assertIn(needle, self.html, f"编辑弹窗缺少颜色控件：{needle}")
        name_pos = self.html.index('id="agentEditName"')
        color_pos = self.html.index('id="agentEditColorSwatches"')
        self.assertGreater(color_pos, name_pos, "回复颜色应该放在名字下面")
        # 仍然在编辑弹窗范围内
        modal_start = self.html.index('id="agentEditModal"')
        modal_end = self.html.index('id="groupCreateOverlay"')
        self.assertTrue(modal_start < color_pos < modal_end)

    def test_js_has_color_picker_logic_and_saves_color(self):
        for token in (
            "AGENT_REPLY_COLOR_PRESETS",
            "function initAgentColorPicker",
            "function renderEditColorPicker",
            "function setEditColor",
            "initAgentColorPicker();",
            'getElementById("agentEditColor")',
            "agentEditColorResetBtn.addEventListener",
            'color: state.agents.editColor || ""',
            "state.agents.editColor = String(item.color || \"\").toLowerCase()",
            "applyAgentReplyColor",
            "agentReplyColorsFor",
            "has-agent-color",
            "--agent-reply-color-light",
        ):
            self.assertIn(token, self.js, f"app.js 缺少 T45 逻辑：{token}")
        self.assertIn("恢复默认", self.html)
        self.assertNotIn("innerHTML", self.js)

    def test_js_has_eight_preset_colors(self):
        start = self.js.index("AGENT_REPLY_COLOR_PRESETS = [")
        block = self.js[start:self.js.index("];", start)]
        colors = [line.strip().strip('",') for line in block.splitlines()[1:] if "#" in line]
        self.assertEqual(len(colors), 8, f"预设色块应为 8 个：{colors}")
        for color in colors:
            self.assertRegex(color, r"^#[0-9a-f]{6}$")

    def test_message_rendering_uses_agent_color_and_light_variant(self):
        for token in (
            "applyAgentReplyColor(\n          item,",
            "agentReplyColorsFor(agentId, agentName)",
            "applyAgentReplyColor(row, item.color",
            "applyAgentReplyColor(chatAgentChip",
        ):
            self.assertIn(token, self.js, f"app.js 缺少按智能体着色调用：{token}")
        for token in (
            ".msg.agent.has-agent-color .msg-body",
            ".msg.agent.has-agent-color .msg-text",
            ".msg.agent.has-agent-color .who",
            ".agent-side-item.has-agent-color .agent-side-name",
            ".agent-color-swatch.is-selected",
            ":root[data-theme=\"light\"] .msg.agent.has-agent-color .msg-body",
            "var(--agent-reply-color-light,var(--agent-reply-color))",
        ):
            self.assertIn(token, self.css, f"style.css 缺少 T45 样式：{token}")


if __name__ == "__main__":
    unittest.main()

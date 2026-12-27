"""T29 验收：设置页「智能体与模型」接口。

覆盖：
- GET /api/agent/settings 的 CLI 与供应商列表字段
- 切换默认 CLI：找不到报 400 中文、成功写 config["cli"]
- 保存供应商 Key：has_key 变 true、只回打码、同 id 覆盖、不回显明文
- 切换默认供应商：没 Key 报 400、填 Key 后成功写 provider.default
- 测连通：没 Key 报 400、mock 掉网络调用（成功 / 401 都翻译成中文）

全部在临时 AGENT_ROUTER_HOME 里跑，不连真实供应商。
"""

from __future__ import annotations

import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import agent_settings, clis, providers, web, wizard  # noqa: E402


class _FakeResponse:
    """假 HTTP 响应：给向导测 Key 逻辑用。"""

    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self) -> None:
        pass


class AgentSettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        # 清掉本机可能存在的供应商 Key 环境变量，避免干扰 has_key 判断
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
        self._write_config(
            {
                "cli": "",
                "provider": {
                    "default": "deepseek",
                    "providers": {
                        "deepseek": {
                            "label": "DeepSeek",
                            "kind": "anthropic",
                            "base_url": "https://api.deepseek.com/anthropic",
                            "model": "deepseek-v4-flash",
                            "api_key": "",
                        },
                        "myproxy": {
                            "label": "自建代理",
                            "kind": "openai",
                            "base_url": "https://proxy.example/v1",
                            "model": "proxy-model",
                            "api_key": "",
                        },
                    },
                },
            }
        )
        keys_file = self.data / "keys.json"
        if keys_file.exists():
            keys_file.unlink()

    # ---- 工具 ----

    def _write_config(self, cfg: dict) -> None:
        (self.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _read_config(self) -> dict:
        return json.loads((self.data / "config.json").read_text(encoding="utf-8"))

    def _request(self, method: str, path: str, payload=None):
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

    @staticmethod
    def _fake_detect(found_ids=None, version="1.2.3"):
        found_ids = set(found_ids or [])

        def _detect(cli_id, registry=None, **kwargs):
            spec = clis.get_cli(cli_id, registry)
            found = spec.id in found_ids
            return clis.CliStatus(
                id=spec.id,
                name=spec.name,
                found=found,
                path=f"/usr/local/bin/{spec.executable}" if found else None,
                version=version if found else None,
                supported=True,
                install_hint=f"npm install -g {spec.install_source}",
            )

        return _detect

    # ---- GET 列表 ----

    def test_get_settings_lists_cli_and_provider_fields(self):
        with mock.patch.object(agent_settings.clis, "detect_cli", side_effect=self._fake_detect(["claude"])):
            status, data, raw = self._request("GET", "/api/agent/settings")
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"))

        # CLI：4 个内置 CLI 都列出来，已找到 / 没找到 状态和安装提示都有
        cli = data["cli"]
        self.assertEqual(cli["current"], "")
        items = {item["id"]: item for item in cli["items"]}
        self.assertEqual(set(items.keys()), set(clis.CLI_REGISTRY.keys()))
        claude = items["claude"]
        for field in ("id", "name", "found", "version", "path", "status_text", "install_hint"):
            self.assertIn(field, claude)
        self.assertTrue(claude["found"])
        self.assertEqual(claude["version"], "1.2.3")
        self.assertIn("已找到", claude["status_text"])
        self.assertIn("1.2.3", claude["status_text"])
        self.assertIn("claude", claude["path"])
        codex = items["codex"]
        self.assertFalse(codex["found"])
        self.assertEqual(codex["status_text"], "没找到")
        self.assertTrue(codex["install_hint"])

        # 供应商：全部内置预设 + 配置里额外添加的自定义条目
        prov = data["providers"]
        self.assertEqual(prov["current"], "deepseek")
        pids = [item["id"] for item in prov["items"]]
        for preset_id in providers.PRESETS:
            self.assertIn(preset_id, pids)
        self.assertIn("myproxy", pids)
        by_id = {item["id"]: item for item in prov["items"]}
        for field in ("id", "name", "base_url", "model", "key_masked", "has_key", "is_default"):
            self.assertIn(field, by_id["deepseek"])
        self.assertTrue(by_id["deepseek"]["is_default"])
        self.assertFalse(by_id["deepseek"]["has_key"])
        self.assertFalse(by_id["kimi"]["is_default"])
        self.assertEqual(by_id["myproxy"]["name"], "自建代理")
        self.assertEqual(by_id["myproxy"]["base_url"], "https://proxy.example/v1")
        self.assertNotIn(b"sk-", raw)

    # ---- 切换默认 CLI ----

    def test_set_cli_not_found_returns_400_chinese(self):
        with mock.patch.object(agent_settings.clis, "detect_cli", side_effect=self._fake_detect([])):
            status, data, raw = self._request("POST", "/api/agent/cli", {"id": "codex"})
        self.assertEqual(status, 400)
        msg = data.get("error", "")
        self.assertIn("没找到", msg)
        self.assertIn("安装", msg)
        self.assertNotIn("Traceback", raw.decode("utf-8", "replace"))
        self.assertEqual(self._read_config().get("cli", ""), "")

    def test_set_cli_unknown_id_returns_400_chinese(self):
        with mock.patch.object(agent_settings.clis, "detect_cli", side_effect=self._fake_detect(["claude"])):
            status, data, _raw = self._request("POST", "/api/agent/cli", {"id": "not-a-cli"})
        self.assertEqual(status, 400)
        self.assertIn("没有这个 CLI", data.get("error", ""))

    def test_set_cli_success_writes_config(self):
        with mock.patch.object(agent_settings.clis, "detect_cli", side_effect=self._fake_detect(["claude"])):
            status, data, _raw = self._request("POST", "/api/agent/cli", {"id": "claude"})
            self.assertEqual(status, 200)
            self.assertTrue(data.get("ok"))
            self.assertEqual(data["cli"]["current"], "claude")
            claude = {it["id"]: it for it in data["cli"]["items"]}["claude"]
            self.assertTrue(claude["found"])
            # 返回完整新状态，供应商部分也在
            self.assertIn("providers", data)
        self.assertEqual(self._read_config()["cli"], "claude")
        # 再 GET 一次确认 current 读的是持久化后的配置
        with mock.patch.object(agent_settings.clis, "detect_cli", side_effect=self._fake_detect(["claude"])):
            status, data, _raw = self._request("GET", "/api/agent/settings")
        self.assertEqual(status, 200)
        self.assertEqual(data["cli"]["current"], "claude")

    # ---- 保存 Key ----

    def test_save_kimi_key_masked_and_overwrites_without_plaintext(self):
        key1 = "sk-kimi-secret-12345678"
        status, data, raw = self._request(
            "POST", "/api/agent/provider-key", {"id": "kimi", "api_key": key1}
        )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"))
        self.assertTrue(data.get("has_key"))
        self.assertIn("****", data.get("key_masked", ""))
        self.assertNotIn(key1, raw.decode("utf-8"))
        self.assertNotIn(key1, json.dumps(data, ensure_ascii=False))

        status, settings, raw_settings = self._request("GET", "/api/agent/settings")
        self.assertEqual(status, 200)
        by_id = {item["id"]: item for item in settings["providers"]["items"]}
        kimi = by_id["kimi"]
        self.assertTrue(kimi["has_key"])
        self.assertIn("****", kimi["key_masked"])
        self.assertNotIn(key1, raw_settings.decode("utf-8"))
        # 配置里自动补上 kimi 条目（但 Key 不写进 config.json）
        cfg = self._read_config()
        self.assertIn("kimi", cfg["provider"]["providers"])
        self.assertNotIn(key1, (self.data / "config.json").read_text(encoding="utf-8"))

        # 同一个 id 再 POST 覆盖：返回新打码，明文仍不回显
        key2 = "sk-kimi-second-99998888"
        status, data2, raw2 = self._request(
            "POST", "/api/agent/provider-key", {"id": "kimi", "api_key": key2}
        )
        self.assertEqual(status, 200, raw2)
        self.assertNotEqual(data.get("key_masked"), data2.get("key_masked"))
        self.assertIn("****", data2.get("key_masked", ""))
        self.assertNotIn(key2, raw2.decode("utf-8"))
        self.assertEqual(providers.get_api_key("kimi"), key2)

    def test_save_empty_key_returns_400_chinese(self):
        status, data, _raw = self._request(
            "POST", "/api/agent/provider-key", {"id": "kimi", "api_key": "   "}
        )
        self.assertEqual(status, 400)
        self.assertIn("不能为空", data.get("error", ""))

    # ---- 切换默认供应商 ----

    def test_set_default_provider_requires_key_then_succeeds(self):
        status, data, _raw = self._request("POST", "/api/agent/provider", {"id": "kimi"})
        self.assertEqual(status, 400)
        self.assertIn("先给这个供应商填 Key", data.get("error", ""))
        self.assertEqual(self._read_config()["provider"]["default"], "deepseek")

        key = "sk-kimi-default-12345678"
        status, _data, _raw = self._request(
            "POST", "/api/agent/provider-key", {"id": "kimi", "api_key": key}
        )
        self.assertEqual(status, 200)

        status, data, raw = self._request("POST", "/api/agent/provider", {"id": "kimi"})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"))
        self.assertEqual(data["providers"]["current"], "kimi")
        by_id = {item["id"]: item for item in data["providers"]["items"]}
        self.assertTrue(by_id["kimi"]["is_default"])
        self.assertFalse(by_id["deepseek"]["is_default"])
        self.assertNotIn(key, raw.decode("utf-8"))
        self.assertEqual(self._read_config()["provider"]["default"], "kimi")

    # ---- 测连通 ----

    def test_provider_test_without_key_returns_400_chinese(self):
        status, data, _raw = self._request("POST", "/api/agent/provider-test", {"id": "kimi"})
        self.assertEqual(status, 400)
        self.assertIn("Key", data.get("error", ""))
        self.assertIn("填 Key", data.get("error", ""))

    def test_provider_test_uses_stored_key_with_mocked_network(self):
        key = "sk-kimi-test-12345678"
        status, _data, _raw = self._request(
            "POST", "/api/agent/provider-key", {"id": "kimi", "api_key": key}
        )
        self.assertEqual(status, 200)

        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append((req, timeout))
            body = json.dumps({"data": [{"id": "kimi-latest"}]}).encode("utf-8")
            return _FakeResponse(200, body)

        with mock.patch.object(wizard.urllib.request, "urlopen", side_effect=fake_urlopen):
            status, data, raw = self._request("POST", "/api/agent/provider-test", {"id": "kimi"})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"), data)
        self.assertIn("通了", data.get("message", ""))
        self.assertEqual(len(calls), 1)
        req, timeout = calls[0]
        self.assertEqual(req.full_url, "https://api.moonshot.cn/v1/models")
        self.assertEqual(req.get_header("Authorization"), f"Bearer {key}")
        self.assertEqual(timeout, 10.0)
        # 响应里不能出现明文 Key
        self.assertNotIn(key, raw.decode("utf-8"))

    def test_provider_test_401_mocked_network_returns_chinese_message(self):
        key = "sk-kimi-bad-12345678"
        status, _data, _raw = self._request(
            "POST", "/api/agent/provider-key", {"id": "kimi", "api_key": key}
        )
        self.assertEqual(status, 200)

        def fake_urlopen(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                {},
                io.BytesIO(b'{"error":{"message":"Incorrect API key provided"}}'),
            )

        with mock.patch.object(wizard.urllib.request, "urlopen", side_effect=fake_urlopen):
            status, data, raw = self._request("POST", "/api/agent/provider-test", {"id": "kimi"})
        self.assertEqual(status, 200, raw)
        self.assertFalse(data.get("ok"))
        self.assertIn("Key 不对", data.get("message", ""))
        self.assertNotIn(key, raw.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()

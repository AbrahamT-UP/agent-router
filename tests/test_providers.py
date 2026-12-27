"""T13 验收：供应商预设、密钥单独存放与打码、切默认供应商、测连接中文提示。

测连接全部用本机临时 http.server 模拟（成功 / 401 / 402 / 404 / 超时 / 连不上），
不连真实供应商；配置和密钥都写在临时 AGENT_ROUTER_HOME 里。
"""

from __future__ import annotations

import contextlib
import gc
import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import __main__ as cli_main  # noqa: E402
from agent_router import config as cfgmod  # noqa: E402
from agent_router import logs, providers  # noqa: E402


def _restore_env(name: str, old: str | None) -> None:
    if old is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = old


class _FakeProviderHandler(BaseHTTPRequestHandler):
    """本地假供应商：按 server.mode 返回不同结果。"""

    def log_message(self, format, *args):  # noqa: A002
        pass  # 测试输出别刷屏

    def _send_json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # 超时测试里客户端先断开了，正常

    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.requests.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            }
        )
        mode = self.server.mode
        if mode == "slow":
            time.sleep(self.server.delay)
            self._send_json(200, {"data": []})
            return
        if mode == "401":
            self._send_json(401, {"error": {"message": "Incorrect API key provided"}})
            return
        if mode == "402":
            self._send_json(402, {"error": {"message": "Insufficient Balance"}})
            return
        if mode == "404":
            self._send_json(404, {"error": {"message": "Not Found"}})
            return
        if self.command == "POST":
            self._send_json(
                200,
                {
                    "id": "msg_test",
                    "type": "message",
                    "content": [{"type": "text", "text": "pong"}],
                },
            )
        else:
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [{"id": "test-model"}, {"id": "other-model"}],
                },
            )

    do_GET = _handle
    do_POST = _handle


class FakeProviderServer:
    """上下文管理器：在 127.0.0.1 随机端口起一个假供应商。"""

    def __init__(self, mode: str = "success", delay: float = 1.0):
        self.mode = mode
        self.delay = delay
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.url = ""

    def __enter__(self) -> "FakeProviderServer":
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeProviderHandler)
        httpd.daemon_threads = True
        httpd.mode = self.mode  # type: ignore[attr-defined]
        httpd.delay = self.delay  # type: ignore[attr-defined]
        httpd.requests = []  # type: ignore[attr-defined]
        self.httpd = httpd
        self.thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{httpd.server_address[1]}"
        return self

    def set_mode(self, mode: str) -> None:
        assert self.httpd is not None
        self.httpd.mode = mode  # type: ignore[attr-defined]

    def requests(self) -> list[dict]:
        assert self.httpd is not None
        return self.httpd.requests  # type: ignore[attr-defined]

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self.thread is not None:
            self.thread.join(timeout=2)


class ProviderTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self._old_env: dict[str, str | None] = {}
        for name in ("AGENT_ROUTER_HOME", "NO_PROXY", "no_proxy"):
            self._old_env[name] = os.environ.get(name)
        os.environ["AGENT_ROUTER_HOME"] = str(self.home)
        # 本地假服务器不走代理
        os.environ["NO_PROXY"] = "127.0.0.1,localhost"
        os.environ["no_proxy"] = "127.0.0.1,localhost"
        # 清掉可能真实存在的 Key 环境变量，保证测试只用临时密钥文件
        self._old_key_env: dict[str, str | None] = {}
        for preset in providers.list_presets().values():
            if preset.key_env:
                self._old_key_env[preset.key_env] = os.environ.pop(preset.key_env, None)
        logs.shutdown_logging()
        # 让日志写进临时目录，测试输出不被告警刷屏，也顺便隔离真实日志
        logs.configure_logging()

    def tearDown(self):
        logs.shutdown_logging()
        for name, old in self._old_env.items():
            _restore_env(name, old)
        for name, old in self._old_key_env.items():
            _restore_env(name, old)
        gc.collect()
        self.tmp.cleanup()

    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_main.main(argv)
        return code, out.getvalue(), err.getvalue()

    def configure_local(
        self,
        server_url: str,
        kind: str = "openai",
        provider_id: str = "local",
        label: str = "本地测试",
        model: str = "test-model",
        base_url: str | None = None,
        key: str = "sk-local-1234567890",
        with_key: bool = True,
    ) -> tuple[dict, str]:
        if base_url is None:
            base_url = server_url + ("/v1" if kind == "openai" else "")
        cfg = cfgmod.load_config()
        cfg["provider"]["providers"][provider_id] = {
            "label": label,
            "kind": kind,
            "base_url": base_url,
            "model": model,
            "api_key": "",
        }
        cfgmod.save_config(cfg)
        if with_key:
            providers.set_provider_key(provider_id, key, cfg)
        return cfg, key


class PresetTest(ProviderTestBase):
    def test_builtin_presets_cover_required_providers_and_fields(self):
        presets = providers.list_presets()
        self.assertGreaterEqual(len(presets), 8)
        required = [
            "deepseek",
            "kimi",
            "qwen",
            "zhipu",
            "siliconflow",
            "doubao",
            "minimax",
            "openai",
            "anthropic",
        ]
        for pid in required:
            self.assertIn(pid, presets)
        names = " ".join(p.name for p in presets.values())
        for keyword in (
            "DeepSeek",
            "Kimi",
            "通义千问",
            "智谱",
            "硅基流动",
            "火山方舟",
            "MiniMax",
            "OpenAI",
            "Anthropic",
        ):
            self.assertIn(keyword, names)

        protocols = set()
        for pid, preset in presets.items():
            self.assertEqual(preset.id, pid)
            self.assertTrue(preset.name.strip())
            self.assertIn(preset.protocol, ("anthropic", "openai"))
            protocols.add(preset.protocol)
            self.assertTrue(preset.base_url.startswith(("http://", "https://")))
            self.assertTrue(preset.models)
            self.assertTrue(all(isinstance(m, str) and m for m in preset.models))
            self.assertTrue(preset.key_env.strip())
            self.assertTrue(preset.key_env == preset.key_env.upper())
            self.assertTrue(preset.console_url.startswith(("http://", "https://")))
            self.assertTrue(preset.notes.strip())
            self.assertIsInstance(preset.verified, bool)
            if not preset.verified:
                # 没核实就写清楚，别装成核实过
                self.assertIn("未联网核实", preset.notes)
        # 两种协议都要有代表
        self.assertEqual(protocols, {"anthropic", "openai"})

    def test_default_config_matches_deepseek_preset(self):
        cfg = cfgmod.load_config()
        self.assertEqual(cfg["provider"]["default"], "deepseek")
        entry = cfg["provider"]["providers"]["deepseek"]
        preset = providers.get_preset("deepseek")
        self.assertEqual(entry["kind"], preset.protocol)
        self.assertEqual(entry["base_url"], preset.base_url)
        self.assertEqual(entry["api_key"], "")


class KeyStorageTest(ProviderTestBase):
    def test_mask_key_shows_only_first_and_last_four(self):
        key = "sk-1234567890abcdef"
        masked = providers.mask_key(key)
        self.assertEqual(masked, "sk-1****cdef")
        self.assertTrue(masked.startswith(key[:4]))
        self.assertTrue(masked.endswith(key[-4:]))
        self.assertNotIn("7890", masked)
        self.assertEqual(providers.mask_key(""), "（未设置）")
        for short in ("a", "abc", "12345678"):
            m = providers.mask_key(short)
            self.assertEqual(m, "****")
            self.assertNotIn(short, m)

    def test_key_written_to_separate_file_with_tight_permissions(self):
        key = "sk-live-abcdef1234567890"
        cfg = cfgmod.load_config()
        providers.add_provider("kimi", cfg)
        cfgmod.save_config(cfg)
        masked = providers.set_provider_key("kimi", key, cfg)

        key_file = providers.keys_path()
        self.assertEqual(key_file.name, "keys.json")
        self.assertTrue(key_file.exists())
        self.assertEqual(key_file.parent, self.home)

        # config.json 里绝不放明文 Key
        config_text = cfgmod.config_path().read_text(encoding="utf-8")
        self.assertNotIn(key, config_text)
        self.assertNotIn(key, json.dumps(cfg, ensure_ascii=False))
        # Key 在单独的 keys.json 里（加密接口预留，本版靠权限+打码）
        self.assertIn(key, key_file.read_text(encoding="utf-8"))
        self.assertEqual(providers.get_api_key("kimi"), key)
        self.assertEqual(masked, providers.mask_key(key))

        if os.name != "nt":
            mode = stat.S_IMODE(key_file.stat().st_mode)
            self.assertEqual(mode, 0o600)
            self.assertEqual(mode & 0o077, 0)

    def test_set_key_requires_added_provider_and_non_empty_key(self):
        with self.assertRaises(providers.ProviderError) as ctx:
            providers.set_provider_key("zhipu", "sk-1234567890")
        self.assertIn("还没添加", str(ctx.exception))
        self.assertIn("provider add", str(ctx.exception))

        providers.add_provider("kimi")
        with self.assertRaises(providers.ProviderError) as ctx:
            providers.set_provider_key("kimi", "   ")
        self.assertIn("不能为空", str(ctx.exception))

    def test_env_var_fallback_when_key_file_missing(self):
        cfg = cfgmod.load_config()
        providers.add_provider("kimi", cfg)
        cfgmod.save_config(cfg)
        os.environ["MOONSHOT_API_KEY"] = "sk-env-1234567890"
        self.assertEqual(providers.get_api_key("kimi"), "sk-env-1234567890")

    def test_legacy_plaintext_config_key_is_cleared_after_set_key(self):
        cfg = cfgmod.load_config()
        providers.add_provider("kimi", cfg)
        cfg["provider"]["providers"]["kimi"]["api_key"] = "sk-legacy-1234567890"
        cfgmod.save_config(cfg)
        providers.set_provider_key("kimi", "sk-new-abcdef12345678")
        again = cfgmod.load_config()
        self.assertEqual(again["provider"]["providers"]["kimi"]["api_key"], "")
        self.assertEqual(providers.get_api_key("kimi"), "sk-new-abcdef12345678")


class ProviderCliTest(ProviderTestBase):
    def test_cli_list_shows_presets_and_masks_key(self):
        key = "sk-secret-1234567890"
        cfg = cfgmod.load_config()
        providers.add_provider("kimi", cfg)
        cfgmod.save_config(cfg)
        providers.set_provider_key("kimi", key, cfg)

        code, out, err = self.run_main(["provider", "list"])
        self.assertEqual(code, 0, err)
        for text in (
            "DeepSeek",
            "Kimi",
            "通义千问",
            "硅基流动",
            "火山方舟",
            "MiniMax",
            "OpenAI",
            "Anthropic",
        ):
            self.assertIn(text, out)
        self.assertNotIn(key, out)
        self.assertNotIn(key, err)
        self.assertIn(providers.mask_key(key), out)
        # 默认供应商标记
        self.assertIn("默认", out)

    def test_cli_set_key_uses_getpass_and_never_echoes_key(self):
        key = "sk-very-secret-key-987654321"
        self.assertEqual(self.run_main(["provider", "add", "kimi"])[0], 0)
        with mock.patch(
            "agent_router.__main__.getpass.getpass", return_value=key
        ) as fake:
            code, out, err = self.run_main(["provider", "set-key", "kimi"])
        self.assertEqual(code, 0, err)
        fake.assert_called_once()
        prompt = fake.call_args.args[0]
        self.assertIn("不回显", prompt)
        self.assertNotIn(key, prompt)
        self.assertNotIn(key, out + err)
        self.assertIn(providers.mask_key(key), out)
        self.assertNotIn(key, cfgmod.config_path().read_text(encoding="utf-8"))
        self.assertEqual(providers.get_api_key("kimi"), key)

    def test_cli_set_key_empty_is_rejected(self):
        self.assertEqual(self.run_main(["provider", "add", "kimi"])[0], 0)
        with mock.patch("agent_router.__main__.getpass.getpass", return_value="  "):
            code, out, err = self.run_main(["provider", "set-key", "kimi"])
        self.assertNotEqual(code, 0)
        self.assertIn("不能为空", err)

    def test_log_only_contains_masked_key(self):
        key = "sk-log-secret-abcdef123456"
        self.assertEqual(self.run_main(["provider", "add", "kimi"])[0], 0)
        logs.configure_logging()
        providers.set_provider_key("kimi", key)
        logs.shutdown_logging()
        log_file = logs.default_log_dir() / logs.LOG_FILE_NAME
        self.assertTrue(log_file.exists())
        text = log_file.read_text(encoding="utf-8")
        self.assertNotIn(key, text)
        self.assertIn(providers.mask_key(key), text)

    def test_add_and_switch_default_provider_persists(self):
        code, out, err = self.run_main(["provider", "add", "kimi"])
        self.assertEqual(code, 0, err)
        self.assertIn("已添加", out)
        cfg = cfgmod.load_config()
        entry = cfg["provider"]["providers"]["kimi"]
        preset = providers.get_preset("kimi")
        self.assertEqual(entry["kind"], preset.protocol)
        self.assertEqual(entry["base_url"], preset.base_url)
        self.assertEqual(entry["model"], preset.default_model)
        self.assertEqual(entry["api_key"], "")

        code, out, err = self.run_main(["provider", "use", "kimi"])
        self.assertEqual(code, 0, err)
        self.assertIn("Kimi", out)
        self.assertEqual(cfgmod.load_config()["provider"]["default"], "kimi")

        # 切换默认时顺便改默认模型
        code, out, err = self.run_main(
            ["provider", "use", "kimi", "moonshot-v1-32k"]
        )
        self.assertEqual(code, 0, err)
        cfg = cfgmod.load_config()
        self.assertEqual(cfg["provider"]["default"], "kimi")
        self.assertEqual(
            cfg["provider"]["providers"]["kimi"]["model"], "moonshot-v1-32k"
        )

        # 再切回 DeepSeek
        code, out, err = self.run_main(["provider", "use", "deepseek"])
        self.assertEqual(code, 0, err)
        self.assertEqual(cfgmod.load_config()["provider"]["default"], "deepseek")

    def test_add_existing_keeps_custom_model(self):
        self.assertEqual(self.run_main(["provider", "add", "kimi"])[0], 0)
        cfg = cfgmod.load_config()
        cfg["provider"]["providers"]["kimi"]["model"] = "my-custom-model"
        cfgmod.save_config(cfg)
        code, out, err = self.run_main(["provider", "add", "kimi"])
        self.assertEqual(code, 0, err)
        self.assertIn("已存在", out)
        cfg = cfgmod.load_config()
        self.assertEqual(
            cfg["provider"]["providers"]["kimi"]["model"], "my-custom-model"
        )

    def test_aliases_work(self):
        code, out, err = self.run_main(["provider", "add", "moonshot"])
        self.assertEqual(code, 0, err)
        cfg = cfgmod.load_config()
        self.assertIn("kimi", cfg["provider"]["providers"])
        code, out, err = self.run_main(["provider", "use", "kimi"])
        self.assertEqual(code, 0, err)
        self.assertEqual(cfgmod.load_config()["provider"]["default"], "kimi")

    def test_unknown_provider_and_unadded_use_give_chinese_errors(self):
        code, out, err = self.run_main(["provider", "add", "nope"])
        self.assertNotEqual(code, 0)
        self.assertIn("没有这个供应商", err)
        self.assertEqual(out, "")

        code, out, err = self.run_main(["provider", "use", "zhipu"])
        self.assertNotEqual(code, 0)
        self.assertIn("还没添加", err)
        self.assertIn("provider add", err)


class TestConnectionTest(ProviderTestBase):
    def test_openai_compatible_success(self):
        with FakeProviderServer("success") as srv:
            cfg, key = self.configure_local(srv.url, kind="openai")
            result = providers.test_provider("local", cfg=cfg, timeout=2)
            self.assertTrue(result.ok, result.message)
            self.assertIn("成功", result.message)
            self.assertEqual(result.status, 200)
            self.assertNotIn(key, result.message)
            reqs = srv.requests()
            self.assertEqual(len(reqs), 1)
            req = reqs[0]
            self.assertEqual(req["method"], "GET")
            self.assertEqual(req["path"], "/v1/models")
            self.assertEqual(req["headers"].get("authorization"), f"Bearer {key}")

    def test_anthropic_compatible_success(self):
        with FakeProviderServer("success") as srv:
            cfg, key = self.configure_local(srv.url, kind="anthropic")
            result = providers.test_provider("local", cfg=cfg, timeout=2)
            self.assertTrue(result.ok, result.message)
            self.assertIn("成功", result.message)
            self.assertNotIn(key, result.message)
            reqs = srv.requests()
            self.assertEqual(len(reqs), 1)
            req = reqs[0]
            self.assertEqual(req["method"], "POST")
            self.assertEqual(req["path"], "/v1/messages")
            self.assertEqual(req["headers"].get("x-api-key"), key)
            self.assertEqual(req["headers"].get("anthropic-version"), "2023-06-01")
            body = json.loads(req["body"].decode("utf-8"))
            self.assertEqual(body["model"], "test-model")
            self.assertEqual(body["max_tokens"], 1)

    def test_http_errors_translated_to_chinese(self):
        cases = (
            ("401", "Key 不对"),
            ("402", "余额不足"),
            ("404", "地址不对"),
        )
        for mode, expected in cases:
            with self.subTest(mode=mode):
                with FakeProviderServer(mode) as srv:
                    cfg, key = self.configure_local(srv.url, kind="openai")
                    result = providers.test_provider("local", cfg=cfg, timeout=2)
                    self.assertFalse(result.ok)
                    self.assertIn(expected, result.message)
                    self.assertEqual(result.status, int(mode))
                    self.assertNotIn(key, result.message)

    def test_timeout_translated_to_chinese(self):
        with FakeProviderServer("slow", delay=1.2) as srv:
            cfg, key = self.configure_local(srv.url, kind="openai")
            start = time.monotonic()
            result = providers.test_provider("local", cfg=cfg, timeout=0.2)
            elapsed = time.monotonic() - start
            self.assertFalse(result.ok)
            self.assertIn("超时", result.message)
            self.assertIn("0.2", result.message)
            self.assertLess(elapsed, 1.0)
            self.assertNotIn(key, result.message)

    def test_network_unreachable_translated_to_chinese(self):
        # Windows 上连本机关闭的端口也可能被系统拖到超时，这里直接模拟网络层报错，
        # 保证两边的中文提示判断都稳定（真实超时由上面的 slow 服务器覆盖）。
        cfg, key = self.configure_local("", base_url="http://127.0.0.1:9/v1")
        refused = urllib.error.URLError(ConnectionRefusedError("Connection refused"))
        with mock.patch(
            "agent_router.providers.urllib.request.urlopen", side_effect=refused
        ):
            result = providers.test_provider("local", cfg=cfg, timeout=2)
        self.assertFalse(result.ok)
        self.assertIn("网络不通", result.message)
        self.assertNotIn(key, result.message)

    def test_invalid_base_url_translated_to_chinese(self):
        for bad in ("not-a-url", "ftp://example.com/v1", "http://"):
            with self.subTest(bad=bad):
                cfg, key = self.configure_local("", base_url=bad)
                result = providers.test_provider("local", cfg=cfg, timeout=2)
                self.assertFalse(result.ok)
                self.assertIn("地址不对", result.message)

    def test_missing_key_does_not_use_network(self):
        with FakeProviderServer("success") as srv:
            cfg, key = self.configure_local(srv.url, with_key=False)
            result = providers.test_provider("local", cfg=cfg, timeout=2)
            self.assertFalse(result.ok)
            self.assertIn("API Key", result.message)
            self.assertIn("set-key", result.message)
            self.assertEqual(srv.requests(), [])

    def test_unadded_or_unknown_provider_result(self):
        result = providers.test_provider("zhipu")
        self.assertFalse(result.ok)
        self.assertIn("还没添加", result.message)
        self.assertIn("provider add", result.message)

        result = providers.test_provider("nope")
        self.assertFalse(result.ok)
        self.assertIn("没有这个供应商", result.message)

    def test_cli_provider_test_success_then_401(self):
        with FakeProviderServer("success") as srv:
            self.configure_local(srv.url, kind="openai")
            code, out, err = self.run_main(["provider", "test", "local"])
            self.assertEqual(code, 0, out + err)
            self.assertIn("成功", out)

            srv.set_mode("401")
            code, out, err = self.run_main(["provider", "test", "local"])
            self.assertEqual(code, 1)
            self.assertIn("Key 不对", out)
            self.assertNotIn("sk-local-1234567890", out)


if __name__ == "__main__":
    unittest.main()

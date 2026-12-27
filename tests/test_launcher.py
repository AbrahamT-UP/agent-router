"""T20 验收：启动器（单实例/找端口/兜底打开）、首次向导四步、升级检查与打包文件。

不联网、不开窗口：CLI 检测注入假的 which，连通测试注入假的 request_fn，
升级检查注入假的 fetch，pywebview/pystray 用假 import 屏蔽。
"""

from __future__ import annotations

import gc
import http.client
import io
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import __version__, config as cfgmod, launcher, updates, web, wizard  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGING_DIR = REPO_ROOT / "packaging"
CJK_RE = re.compile(r"[一-鿿]")
WIZARD_API_PATHS = (
    "/api/wizard/state",
    "/api/wizard/step",
    "/api/wizard/test-key",
    "/api/wizard/detect-clis",
    "/api/wizard/finish",
)


def has_chinese(text: str) -> bool:
    return bool(CJK_RE.search(str(text or "")))


class FakeResponse:
    """模拟 urllib 的响应对象（支持 close / read / status）。"""

    def __init__(self, status=200, body=b"{}"):
        self.status = status
        self._body = body

    def read(self, limit=None):
        return self._body if limit is None else self._body[:limit]

    def getcode(self):
        return self.status

    def close(self):
        return None


class FakeServer:
    """不绑端口的假服务，只用来验证 launcher.main 的启动/关闭流程。"""

    def __init__(self, host="127.0.0.1", port=0):
        self.server_address = (host, int(port))
        self._stop = threading.Event()
        self.closed = False

    def serve_forever(self, poll_interval=0.2):
        self._stop.wait(2)

    def shutdown(self):
        self._stop.set()

    def server_close(self):
        self.closed = True


class LauncherUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        os.environ["AGENT_ROUTER_HOME"] = str(self.root / "data")

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    # ---- ② 端口被占会往上找 ----

    def test_find_free_port_skips_occupied_port(self):
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        occupied = holder.getsockname()[1]
        try:
            found = launcher.find_free_port(occupied, "127.0.0.1")
            self.assertGreater(found, occupied)
            self.assertLessEqual(found, 65535)
        finally:
            holder.close()

    def test_find_free_port_returns_free_start_port(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
        probe.close()
        self.assertEqual(launcher.find_free_port(free_port, "127.0.0.1"), free_port)

    def test_find_free_port_rejects_bad_port(self):
        with self.assertRaises(launcher.LauncherError):
            launcher.find_free_port(70000)
        with self.assertRaises(launcher.LauncherError):
            launcher.find_free_port(-1)

    # ---- ① 单实例锁 ----

    def test_single_instance_lock_second_acquire_detects_running(self):
        data_dir = self.root / "inst"
        ok1, info1 = launcher.acquire_launcher_lock(
            data_dir,
            "127.0.0.1",
            8765,
            alive_fn=lambda pid: True,
            probe=lambda url: True,
        )
        self.assertTrue(ok1)
        self.assertEqual(info1["port"], 8765)
        self.assertTrue(launcher.launcher_lock_path(data_dir).exists())
        ok2, info2 = launcher.acquire_launcher_lock(
            data_dir,
            "127.0.0.1",
            8765,
            alive_fn=lambda pid: True,
            probe=lambda url: True,
        )
        self.assertFalse(ok2)
        self.assertEqual(info2["url"], "http://127.0.0.1:8765/")
        self.assertEqual(info2["pid"], info1["pid"])

    def test_check_existing_instance_uses_pid_from_lock_file(self):
        data_dir = self.root / "inst2"
        data_dir.mkdir(parents=True, exist_ok=True)
        lock = launcher.launcher_lock_path(data_dir)
        lock.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "host": "127.0.0.1",
                    "port": 9123,
                    "url": "http://127.0.0.1:9123/",
                }
            ),
            encoding="utf-8",
        )
        existing = launcher.check_existing_instance(
            data_dir, alive_fn=lambda pid: pid == os.getpid(), probe=lambda url: url.endswith(":9123/")
        )
        self.assertIsNotNone(existing)
        self.assertEqual(existing["port"], 9123)
        # 进程不在 / 端口探测不通都算过期锁
        self.assertIsNone(
            launcher.check_existing_instance(data_dir, alive_fn=lambda pid: False)
        )
        self.assertFalse(lock.exists())

    def test_stale_lock_is_replaced_and_release_only_own_pid(self):
        data_dir = self.root / "inst3"
        lock = launcher.launcher_lock_path(data_dir)
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": 999999, "port": 8765}), encoding="utf-8")
        ok, info = launcher.acquire_launcher_lock(
            data_dir, "127.0.0.1", 8766, alive_fn=lambda pid: pid == os.getpid()
        )
        self.assertTrue(ok)
        self.assertEqual(info["port"], 8766)
        # 传了别人的 pid 不会删掉自己的锁
        self.assertFalse(launcher.release_launcher_lock(data_dir, pid=123))
        self.assertTrue(lock.exists())
        self.assertTrue(launcher.release_launcher_lock(data_dir, pid=os.getpid()))
        self.assertFalse(lock.exists())

    def test_main_opens_existing_instance_without_starting_server(self):
        data_dir = self.root / "main_existing"
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "launcher.lock").write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "host": "127.0.0.1",
                    "port": 8765,
                    "url": "http://127.0.0.1:8765/",
                }
            ),
            encoding="utf-8",
        )
        opened = []
        factory_called = []

        def factory(**kwargs):
            factory_called.append(kwargs)
            return FakeServer(**kwargs)

        rc = launcher.main(
            ["--data-dir", str(data_dir), "--port", "8765", "--no-window"],
            wait=False,
            open_ui_fn=lambda url, **kw: opened.append(url) or "browser",
            server_factory=factory,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(opened, ["http://127.0.0.1:8765/"])
        self.assertEqual(factory_called, [])

    def test_main_writes_port_to_config_and_releases_lock(self):
        data_dir = self.root / "main_fresh"
        opened = []
        servers = []

        def factory(host, port):
            srv = FakeServer(host, port)
            servers.append(srv)
            return srv

        rc = launcher.main(
            ["--data-dir", str(data_dir), "--port", "0", "--no-window"],
            wait=False,
            open_ui_fn=lambda url, **kw: opened.append(url) or "window",
            server_factory=factory,
        )
        self.assertEqual(rc, 0)
        self.assertTrue(opened)
        self.assertTrue(opened[0].startswith("http://127.0.0.1:"))
        cfg = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
        self.assertGreater(cfg["server"]["port"], 0)
        self.assertEqual(cfg["server"]["host"], "127.0.0.1")
        self.assertFalse((data_dir / "launcher.lock").exists())
        self.assertTrue(servers and servers[0].closed)

    # ---- ⑧ pywebview / pystray 缺了也不报错 ----

    def test_open_ui_falls_back_to_browser_without_pywebview_or_tray(self):
        opened = []
        with mock.patch.dict(sys.modules, {"webview": None, "pystray": None, "PIL": None}):
            mode = launcher.open_ui(
                "http://127.0.0.1:8765/",
                opener=lambda url: opened.append(url) or True,
            )
        self.assertEqual(mode, "browser")
        self.assertEqual(opened, ["http://127.0.0.1:8765/"])

    def test_open_ui_uses_pywebview_window_and_skips_missing_pystray(self):
        calls = {}

        class FakeWindow:
            def __init__(self):
                self.shown = False
                self.destroyed = False

            def show(self):
                self.shown = True

            def hide(self):
                pass

            def destroy(self):
                self.destroyed = True

        class FakeWebview:
            def create_window(self, title, url, width=0, height=0):
                calls["title"] = title
                calls["url"] = url
                calls["size"] = (width, height)
                return FakeWindow()

            def start(self):
                calls["started"] = True

        imported = []

        def importer(name):
            imported.append(name)
            if name == "webview":
                return FakeWebview()
            return None

        opened = []
        # 托盘只在 Windows/Linux 起；macOS 上会和 pywebview 抢主线程，这里固定成 Windows 测原路径
        with mock.patch("agent_router.launcher.sys.platform", "win32"):
            mode = launcher.open_ui(
                "http://127.0.0.1:8765/",
                importer=importer,
                opener=lambda url: opened.append(url) or True,
            )
        self.assertEqual(mode, "window")
        self.assertEqual(calls["title"], "agent router")
        self.assertEqual(calls["url"], "http://127.0.0.1:8765/")
        self.assertEqual(calls["size"], (1200, 800))
        self.assertTrue(calls.get("started"))
        self.assertEqual(opened, [])
        self.assertIn("pystray", imported)

    def test_start_tray_disabled_on_macos(self):
        imported = []

        def importer(name):
            imported.append(name)
            return None

        with mock.patch("agent_router.launcher.sys.platform", "darwin"):
            self.assertIsNone(launcher.start_tray(None, "http://127.0.0.1:8765/", importer=importer))
        self.assertEqual(imported, [])

    def test_open_ui_no_window_skips_pywebview_import(self):
        imported = []

        def importer(name):
            imported.append(name)
            return None

        opened = []
        mode = launcher.open_ui(
            "http://127.0.0.1:8765/",
            no_window=True,
            importer=importer,
            opener=lambda url: opened.append(url) or True,
        )
        self.assertEqual(mode, "browser")
        self.assertNotIn("webview", imported)
        self.assertEqual(opened, ["http://127.0.0.1:8765/"])

    def test_try_import_module_returns_none_when_blocked(self):
        with mock.patch.dict(sys.modules, {"webview": None}):
            self.assertIsNone(launcher.try_import_module("webview"))
        self.assertIsNone(launcher.try_import_module("definitely_not_a_real_module_xyz"))

    def test_app_dir_windows_uses_localappdata(self):
        old_env = os.environ.copy()
        try:
            os.environ.pop("AGENT_ROUTER_HOME", None)
            os.environ["LOCALAPPDATA"] = str(self.root / "localappdata")
            with mock.patch.object(cfgmod.sys, "platform", "win32"):
                self.assertEqual(
                    cfgmod.app_dir(),
                    self.root / "localappdata" / "agent-router",
                )
        finally:
            os.environ.clear()
            os.environ.update(old_env)


class WizardUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        os.environ["AGENT_ROUTER_HOME"] = str(self.root / "data")
        self.work = self.root / "work"
        self.work.mkdir()

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        gc.collect()
        self.tmp.cleanup()

    # ---- ③ 向导状态机 ----

    def test_wizard_state_machine_four_steps_then_done(self):
        cfg = cfgmod.load_config()
        state = wizard.get_state(cfg)
        self.assertFalse(state["done"])
        self.assertEqual(state["step"], 1)
        self.assertTrue(has_chinese(state["message"]))

        # 跳步不允许
        with self.assertRaises(wizard.WizardError):
            wizard.save_step(cfg, {"step": 2, "later": True})

        res1 = wizard.save_step(cfg, {"step": 1, "work_dir": str(self.work)})
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["step"], 2)
        self.assertEqual(cfg["dirs"]["work_dir"], str(self.work.resolve()))

        res2 = wizard.save_step(cfg, {"step": 2, "later": True})
        self.assertEqual(res2["step"], 3)
        self.assertTrue(cfg["wizard"]["cli_later"])

        res3 = wizard.save_step(
            cfg,
            {
                "step": 3,
                "provider": "deepseek",
                "api_key": "sk-test-1234567890",
            },
        )
        self.assertEqual(res3["step"], 4)
        self.assertFalse(res3["done"])
        self.assertNotIn("sk-test-1234567890", json.dumps(res3, ensure_ascii=False))
        self.assertIn("7890", res3["key_masked"])
        self.assertIn("****", res3["key_masked"])

        res4 = wizard.save_step(cfg, {"step": 4})
        self.assertTrue(res4["ok"])
        self.assertFalse(res4["done"])

        finished = wizard.finish(cfg)
        self.assertTrue(finished["done"])
        self.assertEqual(finished["message"], "全部就绪，开始使用吧")
        self.assertTrue(cfg["wizard_done"])
        # 重读配置也是完成状态
        again = cfgmod.load_config()
        self.assertTrue(again["wizard_done"])
        self.assertTrue(wizard.get_state(again)["done"])

    def test_finish_before_steps_reports_chinese_error(self):
        cfg = cfgmod.load_config()
        with self.assertRaises(wizard.WizardError) as ctx:
            wizard.finish(cfg)
        self.assertTrue(has_chinese(str(ctx.exception)))

    def test_step1_rejects_missing_or_file_path(self):
        cfg = cfgmod.load_config()
        for bad in ("", str(self.root / "no-such-dir"), str(self.work / "file.txt")):
            if bad.endswith("file.txt"):
                Path(bad).write_text("x", encoding="utf-8")
            with self.subTest(path=bad):
                with self.assertRaises(wizard.WizardError) as ctx:
                    wizard.save_step(cfg, {"step": 1, "work_dir": bad})
                self.assertTrue(has_chinese(str(ctx.exception)))

    def test_step1_test_only_validates_without_advancing(self):
        cfg = cfgmod.load_config()
        res = wizard.save_step(
            cfg, {"step": 1, "work_dir": str(self.work), "test": True}
        )
        self.assertEqual(res["step"], 1)
        self.assertFalse(res["saved"])
        self.assertEqual(wizard.get_state(cfg)["step"], 1)

    def test_step2_requires_found_cli_or_later(self):
        cfg = cfgmod.load_config()
        wizard.save_step(cfg, {"step": 1, "work_dir": str(self.work)})
        # 注入假 which：只装了 claude
        fake_which = lambda name: "/usr/bin/claude" if name == "claude" else None
        with self.assertRaises(wizard.WizardError) as ctx:
            wizard.save_step(cfg, {"step": 2, "cli": "codex"}, which=fake_which)
        self.assertTrue(has_chinese(str(ctx.exception)))
        res = wizard.save_step(cfg, {"step": 2, "cli": "claude"}, which=fake_which)
        self.assertEqual(res["cli"], "claude")
        self.assertEqual(res["step"], 3)

    def test_step3_custom_provider_requires_base_url_and_model(self):
        cfg = cfgmod.load_config()
        wizard.save_step(cfg, {"step": 1, "work_dir": str(self.work)})
        wizard.save_step(cfg, {"step": 2, "later": True})
        with self.assertRaises(wizard.WizardError) as ctx:
            wizard.save_step(cfg, {"step": 3, "provider": "custom", "api_key": "sk-xxxx"})
        self.assertTrue(has_chinese(str(ctx.exception)))
        res = wizard.save_step(
            cfg,
            {
                "step": 3,
                "provider": "custom",
                "base_url": "https://example.invalid/v1",
                "model": "my-model",
                "api_key": "sk-custom-12345678",
            },
        )
        self.assertEqual(res["provider"], "custom")
        self.assertEqual(res["model"], "my-model")
        self.assertEqual(res["base_url"], "https://example.invalid/v1")
        self.assertEqual(res["step"], 4)

    def test_config_defaults_include_wizard_and_update(self):
        cfg = cfgmod.load_config()
        self.assertIn("wizard_done", cfg)
        self.assertFalse(cfg["wizard_done"])
        self.assertEqual(cfg["wizard"]["step"], 1)
        self.assertEqual(cfg["update"]["url"], "")

    # ---- ④ detect-clis 注入 which ----

    def test_detect_clis_with_injected_which_found_and_missing(self):
        installed = {"claude": "/usr/local/bin/claude", "node": "/usr/bin/node", "git": "/usr/bin/git"}

        def fake_which(name):
            return installed.get(name)

        report = wizard.detect_clis(which=fake_which)
        self.assertTrue(report["ok"])
        self.assertTrue(has_chinese(report["message"]))
        ids = [item["id"] for item in report["items"]]
        self.assertEqual(ids, ["claude", "codex", "opencode", "node", "python", "git"])
        by_id = {item["id"]: item for item in report["items"]}
        for name in ("claude", "node", "git"):
            self.assertTrue(by_id[name]["found"])
            self.assertEqual(by_id[name]["mark"], "✓")
            self.assertEqual(by_id[name]["path"], installed[name])
        for name in ("codex", "opencode", "python"):
            self.assertFalse(by_id[name]["found"])
            self.assertEqual(by_id[name]["mark"], "✗")
            self.assertTrue(by_id[name]["hint"])
            self.assertTrue(has_chinese(by_id[name]["hint"]))
            self.assertTrue(by_id[name]["url"].startswith("https://"))
            # 没装时 message 里带中文说明和网址
            self.assertIn("没找到", by_id[name]["message"])
            self.assertIn(by_id[name]["url"], by_id[name]["message"])
        self.assertEqual(report["found"], ["claude", "node", "git"])
        self.assertEqual(report["missing"], ["codex", "opencode", "python"])

    def test_detect_clis_all_missing_and_python3_fallback(self):
        report = wizard.detect_clis(which=lambda name: "/usr/bin/python3" if name == "python3" else None)
        by_id = {item["id"]: item for item in report["items"]}
        self.assertTrue(by_id["python"]["found"])
        self.assertEqual(by_id["python"]["command"], "python3")
        self.assertEqual(report["found"], ["python"])
        report2 = wizard.detect_clis(which=lambda name: None)
        self.assertEqual(report2["found"], [])
        self.assertTrue(has_chinese(report2["message"]))
        self.assertEqual(len(report2["missing"]), 6)

    # ---- ⑤ test-key 注入假请求函数 ----

    def test_test_key_success_returns_chinese(self):
        captured = {}

        def fake_request(req, timeout=10.0):
            captured["url"] = req.full_url
            captured["timeout"] = timeout
            return FakeResponse(200, b'{"data":[]}')

        result = wizard.test_provider_key(
            cfg=cfgmod.load_config(),
            data={
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/anthropic",
                "model": "deepseek-v4-flash",
                "api_key": "sk-test-key",
            },
            request_fn=fake_request,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["timeout"] if "timeout" in result else captured["timeout"], 10.0)
        self.assertIn("通了，用的是 deepseek-v4-flash", result["message"])
        self.assertTrue(has_chinese(result["message"]))
        self.assertEqual(result["model"], "deepseek-v4-flash")
        self.assertIn("api.deepseek.com", captured["url"])

    def test_test_key_401_reports_key_error_in_chinese(self):
        def fake_request(req, timeout=10.0):
            raise urllib.error.HTTPError(
                req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":"invalid key"}')
            )

        result = wizard.test_provider_key(
            cfg=cfgmod.load_config(),
            data={
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/anthropic",
                "api_key": "sk-wrong",
            },
            request_fn=fake_request,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 401)
        self.assertEqual(result.get("reason"), "key_error")
        self.assertTrue(has_chinese(result["message"]))
        self.assertIn("Key", result["message"])
        self.assertIn("401", result["message"])

    def test_test_key_timeout_reports_chinese(self):
        def timeout_request(req, timeout=10.0):
            raise urllib.error.URLError(TimeoutError("timed out"))

        result = wizard.test_provider_key(
            cfg=cfgmod.load_config(),
            data={
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/anthropic",
                "api_key": "sk-slow",
            },
            request_fn=timeout_request,
            timeout=10,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result.get("reason"), "timeout")
        self.assertTrue(has_chinese(result["message"]))
        self.assertIn("超时", result["message"])

        def socket_timeout(req, timeout=10.0):
            raise socket.timeout("timed out")

        result2 = wizard.test_provider_key(
            cfg=cfgmod.load_config(),
            data={"provider": "custom", "base_url": "https://x.invalid/v1", "model": "m", "api_key": "k"},
            request_fn=socket_timeout,
        )
        self.assertFalse(result2["ok"])
        self.assertIn("超时", result2["message"])

    def test_test_key_404_and_network_error_and_missing_key_are_chinese(self):
        def not_found(req, timeout=10.0):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))

        res404 = wizard.test_provider_key(
            cfg={},
            data={"provider": "openai", "base_url": "https://bad.invalid/v1", "api_key": "sk-123"},
            request_fn=not_found,
        )
        self.assertFalse(res404["ok"])
        self.assertIn("地址不对", res404["message"])

        def net_fail(req, timeout=10.0):
            raise urllib.error.URLError("Name or service not known")

        resnet = wizard.test_provider_key(
            cfg={},
            data={"provider": "openai", "base_url": "https://x.invalid/v1", "api_key": "sk-123"},
            request_fn=net_fail,
        )
        self.assertFalse(resnet["ok"])
        self.assertTrue(has_chinese(resnet["message"]))
        self.assertIn("网络不通", resnet["message"])

        resnokey = wizard.test_provider_key(
            cfg={},
            data={"provider": "deepseek", "api_key": ""},
            request_fn=None,
        )
        self.assertFalse(resnokey["ok"])
        self.assertTrue(has_chinese(resnokey["message"]))

    def test_test_key_response_context_manager(self):
        class CtxResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit=None):
                return b"{}"

        def fake_request(req, timeout=10.0):
            return CtxResponse()

        res = wizard.test_provider_key(
            cfg={},
            data={"provider": "openai", "base_url": "https://x.invalid/v1", "model": "gpt-x", "api_key": "sk-1"},
            request_fn=fake_request,
        )
        self.assertTrue(res["ok"])
        self.assertIn("通了，用的是 gpt-x", res["message"])


class UpdateUnitTest(unittest.TestCase):
    def test_version_compare_newer_equal_older(self):
        self.assertEqual(updates.compare_versions("0.2.0", "0.1.0"), 1)
        self.assertEqual(updates.compare_versions("0.1.0", "0.2.0"), -1)
        self.assertEqual(updates.compare_versions("v0.1.0", "0.1.0"), 0)
        self.assertEqual(updates.compare_versions("1.0", "1.0.0"), 0)
        self.assertEqual(updates.compare_versions("1.0.0-beta", "1.0.0"), 0)
        self.assertEqual(updates.compare_versions("1.0.1", "1.0.10"), -1)
        self.assertEqual(updates.compare_versions("2.0", "1.99.99"), 1)
        self.assertTrue(updates.is_newer("0.2.0", __version__))
        self.assertFalse(updates.is_newer(__version__, "0.2.0"))
        self.assertFalse(updates.is_newer(__version__, __version__))

    def test_check_update_has_update_same_older_bad_json_no_url(self):
        cfg = {"update": {"url": "https://example.invalid/latest.json"}}

        newer = updates.check_update(
            cfg,
            current="0.1.0",
            fetch=lambda url, timeout: json.dumps(
                {"version": "0.2.0", "url": "https://example.invalid/dl", "notes": "修了问题"}
            ),
        )
        self.assertTrue(newer["has_update"])
        self.assertEqual(newer["current"], "0.1.0")
        self.assertEqual(newer["latest"], "0.2.0")
        self.assertEqual(newer["notes"], "修了问题")
        self.assertEqual(newer["url"], "https://example.invalid/dl")
        self.assertTrue(has_chinese(newer["message"]))

        same = updates.check_update(
            cfg,
            current="0.2.0",
            fetch=lambda url, timeout: {"version": "0.2.0", "url": "", "notes": ""},
        )
        self.assertFalse(same["has_update"])
        self.assertTrue(has_chinese(same["message"]))

        older = updates.check_update(
            cfg,
            current="0.3.0",
            fetch=lambda url, timeout: {"version": "0.2.0"},
        )
        self.assertFalse(older["has_update"])
        self.assertTrue(has_chinese(older["message"]))

        bad = updates.check_update(cfg, current="0.1.0", fetch=lambda url, timeout: "{not json")
        self.assertFalse(bad["has_update"])
        self.assertTrue(has_chinese(bad["message"]))
        self.assertIn("JSON", bad["message"])

        bad_type = updates.check_update(
            cfg, current="0.1.0", fetch=lambda url, timeout: "[1, 2, 3]"
        )
        self.assertFalse(bad_type["has_update"])
        self.assertTrue(has_chinese(bad_type["message"]))

        missing_ver = updates.check_update(
            cfg, current="0.1.0", fetch=lambda url, timeout: {"url": "x"}
        )
        self.assertFalse(missing_ver["has_update"])
        self.assertTrue(has_chinese(missing_ver["message"]))

        no_url = updates.check_update({"update": {"url": ""}}, current="0.1.0")
        self.assertFalse(no_url["has_update"])
        self.assertTrue(has_chinese(no_url["message"]))
        self.assertIn("更新地址", no_url["message"])

    def test_check_update_network_errors_never_raise(self):
        cfg = {"update": {"url": "https://example.invalid/latest.json"}}

        def fail_url(url, timeout):
            raise urllib.error.URLError("offline")

        res = updates.check_update(cfg, fetch=fail_url)
        self.assertFalse(res["has_update"])
        self.assertTrue(has_chinese(res["message"]))

        def fail_http(url, timeout):
            raise urllib.error.HTTPError(url, 500, "err", {}, io.BytesIO(b""))

        res_http = updates.check_update(cfg, fetch=fail_http)
        self.assertFalse(res_http["has_update"])
        self.assertTrue(has_chinese(res_http["message"]))

        def fail_timeout(url, timeout):
            raise TimeoutError("timed out")

        res_timeout = updates.check_update(cfg, fetch=fail_timeout)
        self.assertFalse(res_timeout["has_update"])
        self.assertTrue(has_chinese(res_timeout["message"]))

        def fail_unknown(url, timeout):
            raise RuntimeError("boom")

        res_unknown = updates.check_update(cfg, fetch=fail_unknown)
        self.assertFalse(res_unknown["has_update"])
        self.assertTrue(has_chinese(res_unknown["message"]))

    def test_update_url_validation_and_save(self):
        with self.assertRaises(ValueError) as ctx:
            updates.set_update_url({}, "ftp://bad")
        self.assertTrue(has_chinese(str(ctx.exception)))
        cfg = {"update": {"url": ""}}
        res = updates.set_update_url(cfg, "https://example.invalid/latest.json", save=False)
        self.assertTrue(res["ok"])
        self.assertEqual(updates.get_update_url(cfg), "https://example.invalid/latest.json")
        res_empty = updates.set_update_url(cfg, "", save=False)
        self.assertEqual(res_empty["url"], "")


class PackTest(unittest.TestCase):
    def test_packaging_files_exist_with_key_lines(self):
        req = PACKAGING_DIR / "requirements-pack.txt"
        spec = PACKAGING_DIR / "ar.spec"
        win = PACKAGING_DIR / "build_win.bat"
        mac = PACKAGING_DIR / "build_mac.sh"
        for path in (req, spec, win, mac):
            self.assertTrue(path.is_file(), f"缺少打包文件：{path}")

        req_text = req.read_text(encoding="utf-8")
        for token in (
            "pyinstaller",
            "pywebview",
            "pystray",
            "pillow",
            "tree-sitter",
            "tree-sitter-language-pack==0.7.0",
        ):
            self.assertIn(token, req_text.lower() if token != "tree-sitter-language-pack==0.7.0" else req_text)
        self.assertIn("可选", req_text)
        self.assertIn("必装", req_text)

        spec_text = spec.read_text(encoding="utf-8")
        for token in (
            "Analysis",
            "launcher.py",
            "agent_router",
            "web",
            "datas",
            'name="agent-router"',
            "console=False",
            "EXE",
            "PYZ",
        ):
            self.assertIn(token, spec_text)
        self.assertNotIn("COLLECT(", spec_text)

        win_text = win.read_text(encoding="utf-8")
        for token in (
            "venv",
            "requirements-pack.txt",
            "PyInstaller",
            "ar.spec",
            "dist\\agent-router.exe",
            "出错",
        ):
            self.assertIn(token, win_text)

        mac_text = mac.read_text(encoding="utf-8")
        for token in (
            "venv",
            "requirements-pack.txt",
            "PyInstaller",
            "ar.spec",
            "dist/agent-router",
            "出错",
        ):
            self.assertIn(token, mac_text)
        self.assertTrue(os.access(mac, os.X_OK))


class WebWizardUpdateTest(unittest.TestCase):
    """向导接口、升级检查接口与中文提示（只走 127.0.0.1）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.root = Path(cls.tmp.name)
        cls._old_home = os.environ.get("AGENT_ROUTER_HOME")
        cls.home = cls.root / "ar_home"
        cls.home.mkdir(parents=True, exist_ok=True)
        cls.work_dir = cls.root / "work"
        cls.work_dir.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.home)
        cls.db_path = cls.root / "test.db"
        cls.server = web.create_server("127.0.0.1", 0, db_path=cls.db_path)
        cls.host, cls.port = cls.server.server_address
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
        except Exception:
            pass
        if cls._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = cls._old_home
        gc.collect()
        cls.tmp.cleanup()

    def setUp(self):
        # 每个用例用干净的配置目录，避免互相影响
        case_home = tempfile.mkdtemp(dir=str(self.root), prefix="case_")
        self._prev_home = os.environ.get("AGENT_ROUTER_HOME")
        os.environ["AGENT_ROUTER_HOME"] = case_home
        self.case_home = Path(case_home)

    def tearDown(self):
        if self._prev_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._prev_home

    def request(self, method: str, path: str, payload=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            headers = {}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            data = {}
            if raw:
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    data = {}
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data, raw
        finally:
            conn.close()

    def test_wizard_static_page_serves_index(self):
        status, headers, _data, raw = self.request("GET", "/wizard")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        html = raw.decode("utf-8")
        self.assertIn("首次向导", html)
        self.assertIn("工作目录", html)
        self.assertIn("干活工具", html)
        self.assertIn("测试连通", html)
        self.assertIn("全部就绪", html)
        self.assertIn("检查更新", html)
        self.assertIn("关于", html)

    def test_wizard_state_false_initially_and_four_steps_done_via_api(self):
        status, _h, data, raw = self.request("GET", "/api/wizard/state")
        self.assertEqual(status, 200, raw)
        self.assertIs(data["done"], False)
        self.assertTrue(has_chinese(data["message"]))
        self.assertEqual(data["step"], 1)

        # 第 1 步目录不可用给中文错误
        status, _h, err, raw = self.request(
            "POST", "/api/wizard/step", {"step": 1, "work_dir": str(self.root / "missing")}
        )
        self.assertEqual(status, 400, raw)
        self.assertTrue(has_chinese(err["error"]))

        status, _h, data, raw = self.request(
            "POST", "/api/wizard/step", {"step": 1, "work_dir": str(self.work_dir)}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["step"], 2)
        self.assertTrue(has_chinese(data["message"]))

        status, _h, data, raw = self.request(
            "POST", "/api/wizard/step", {"step": 2, "later": True}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["step"], 3)
        self.assertTrue(has_chinese(data["message"]))

        # 第 3 步：测试连通用假请求（成功）
        def fake_urlopen(req, timeout=0):
            self.assertEqual(timeout, 10)
            return FakeResponse(200, b"{}")

        with mock.patch("agent_router.wizard.urllib.request.urlopen", fake_urlopen):
            status, _h, data, raw = self.request(
                "POST",
                "/api/wizard/test-key",
                {
                    "provider": "deepseek",
                    "api_key": "sk-wizard-12345678",
                    "model": "deepseek-v4-flash",
                },
            )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"])
        self.assertIn("通了，用的是", data["message"])

        # 401 也回中文
        def fake_401(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))

        with mock.patch("agent_router.wizard.urllib.request.urlopen", fake_401):
            status, _h, data401, raw = self.request(
                "POST",
                "/api/wizard/test-key",
                {"provider": "deepseek", "api_key": "sk-bad-key"},
            )
        self.assertEqual(status, 200, raw)
        self.assertFalse(data401["ok"])
        self.assertTrue(has_chinese(data401["message"]))

        status, _h, data, raw = self.request(
            "POST",
            "/api/wizard/step",
            {
                "step": 3,
                "provider": "deepseek",
                "api_key": "sk-wizard-12345678",
            },
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["step"], 4)
        self.assertFalse(data["done"])
        self.assertNotIn("sk-wizard-12345678", json.dumps(data, ensure_ascii=False))

        status, _h, data, raw = self.request("POST", "/api/wizard/step", {"step": 4})
        self.assertEqual(status, 200, raw)
        self.assertFalse(data["done"])
        self.assertEqual(wizard.get_state(cfgmod.load_config())["step"], 4)

        # 完成前 state 仍是 done:false
        status, _h, state, _raw = self.request("GET", "/api/wizard/state")
        self.assertFalse(state["done"])
        self.assertTrue(has_chinese(state["message"]))
        self.assertIn("****", state["key_masked"])

        status, _h, data, raw = self.request("POST", "/api/wizard/finish", {})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["done"])
        self.assertTrue(has_chinese(data["message"]))

        status, _h, state, _raw = self.request("GET", "/api/wizard/state")
        self.assertIs(state["done"], True)
        self.assertEqual(state["work_dir"], str(self.work_dir.resolve()))
        self.assertEqual(state["key_masked"], wizard.providers.mask_key("sk-wizard-12345678"))
        self.assertIn("deepseek", state["summary"]["provider"])

    def test_wizard_detect_clis_api_lists_six_tools(self):
        status, _h, data, raw = self.request("POST", "/api/wizard/detect-clis", {})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"])
        ids = [item["id"] for item in data["items"]]
        for name in ("claude", "codex", "opencode", "node", "python", "git"):
            self.assertIn(name, ids)
        for item in data["items"]:
            self.assertTrue(has_chinese(item["status_text"]))
            self.assertTrue(item["url"].startswith("https://"))
            if not item["found"]:
                self.assertTrue(has_chinese(item["hint"]))
        self.assertTrue(has_chinese(data["message"]))

    def test_wizard_test_key_timeout_via_api_chinese(self):
        def fake_timeout(req, timeout=0):
            raise socket.timeout("timed out")

        with mock.patch("agent_router.wizard.urllib.request.urlopen", fake_timeout):
            status, _h, data, raw = self.request(
                "POST",
                "/api/wizard/test-key",
                {"provider": "deepseek", "api_key": "sk-timeout"},
            )
        self.assertEqual(status, 200, raw)
        self.assertFalse(data["ok"])
        self.assertTrue(has_chinese(data["message"]))
        self.assertIn("超时", data["message"])

    def test_wizard_finish_before_ready_returns_chinese_400(self):
        status, _h, data, raw = self.request("POST", "/api/wizard/finish", {})
        self.assertEqual(status, 400, raw)
        self.assertTrue(has_chinese(data["error"]))

    def test_update_check_no_url_returns_chinese_not_error(self):
        status, _h, data, raw = self.request("GET", "/api/update/check")
        self.assertEqual(status, 200, raw)
        self.assertFalse(data["has_update"])
        self.assertEqual(data["current"], __version__)
        self.assertTrue(has_chinese(data["message"]))

    def test_update_config_and_check_with_mocked_network(self):
        status, _h, data, raw = self.request(
            "POST", "/api/update/config", {"url": "ftp://nope"}
        )
        self.assertEqual(status, 400, raw)
        self.assertTrue(has_chinese(data["error"]))

        tail = self.request("POST", "/api/update/config", {"url": "not-a-url"})
        self.assertEqual(tail[0], 400)
        self.assertTrue(has_chinese(tail[2]["error"]))

        status, _h, data, raw = self.request(
            "POST", "/api/update/config", {"url": "https://example.invalid/latest.json"}
        )
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"])
        self.assertTrue(has_chinese(data["message"]))

        status, _h, data, raw = self.request("GET", "/api/update/config")
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["url"], "https://example.invalid/latest.json")

        body = json.dumps(
            {"version": "9.9.9", "url": "https://example.invalid/dl", "notes": "新功能"}
        ).encode("utf-8")

        class Ctx:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit=None):
                return body

        with mock.patch("agent_router.updates.urllib.request.urlopen", lambda req, timeout=0: Ctx()):
            status, _h, data, raw = self.request("GET", "/api/update/check")
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["has_update"])
        self.assertEqual(data["latest"], "9.9.9")
        self.assertEqual(data["url"], "https://example.invalid/dl")
        self.assertEqual(data["notes"], "新功能")
        self.assertTrue(has_chinese(data["message"]))

        def fail(req, timeout=0):
            raise urllib.error.URLError("offline")

        with mock.patch("agent_router.updates.urllib.request.urlopen", fail):
            status, _h, data, raw = self.request("GET", "/api/update/check")
        self.assertEqual(status, 200, raw)
        self.assertFalse(data["has_update"])
        self.assertTrue(has_chinese(data["message"]))

        # 坏 JSON 也不抛错
        class BadCtx(Ctx):
            def read(self, limit=None):
                return b"{bad json"

        with mock.patch("agent_router.updates.urllib.request.urlopen", lambda req, timeout=0: BadCtx()):
            status, _h, data, raw = self.request("GET", "/api/update/check")
        self.assertEqual(status, 200, raw)
        self.assertFalse(data["has_update"])
        self.assertTrue(has_chinese(data["message"]))

    def test_wizard_apis_and_frontend_are_chinese(self):
        # 前端里引用了五个向导接口
        app_js = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        for path in WIZARD_API_PATHS:
            self.assertIn(path, app_js)
        self.assertIn("/api/update/check", app_js)
        self.assertIn("wizard_done", (REPO_ROOT / "src" / "agent_router" / "config.py").read_text(encoding="utf-8"))
        # 所有向导状态的说明字段都是中文
        status, _h, data, _raw = self.request("GET", "/api/wizard/state")
        self.assertEqual(status, 200)
        self.assertTrue(has_chinese(data["message"]))
        for step in data["steps"]:
            self.assertTrue(has_chinese(step["title"]))
            self.assertTrue(has_chinese(step["description"]))


if __name__ == "__main__":
    unittest.main()

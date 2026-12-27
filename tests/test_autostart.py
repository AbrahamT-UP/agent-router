"""T4 验收：开机自启文件生成/删除（macOS LaunchAgent / Windows 启动项）。

测试全部指向临时目录或 dry-run，不会往本机真实位置安装任何东西。
"""

from __future__ import annotations

import io
import gc
import os
import plistlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import autostart  # noqa: E402


class AutostartTest(unittest.TestCase):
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

    # ---- macOS LaunchAgent ----

    def test_macos_plist_install_and_uninstall(self):
        home = self.root / "fakehome"
        data_dir = self.root / "data"
        argv = ["/usr/bin/python3", "-m", "agent_router", "start"]
        path = autostart.install(
            platform="darwin",
            home=home,
            data_dir=data_dir,
            argv=argv,
            env={"PYTHONPATH": "/some/src"},
            working_dir=str(self.root),
        )
        self.assertEqual(path, home / "Library" / "LaunchAgents" / f"{autostart.LABEL}.plist")
        self.assertTrue(path.exists())

        plist = plistlib.loads(path.read_bytes())
        self.assertEqual(plist["Label"], "com.agentrouter.app")
        self.assertEqual(plist["ProgramArguments"], argv)
        self.assertTrue(plist["RunAtLoad"])
        self.assertTrue(plist["KeepAlive"])
        self.assertEqual(plist["WorkingDirectory"], str(self.root))
        self.assertEqual(plist["EnvironmentVariables"], {"PYTHONPATH": "/some/src"})
        self.assertEqual(plist["StandardOutPath"], str(data_dir / "logs" / "launchd.out.log"))
        self.assertEqual(plist["StandardErrorPath"], str(data_dir / "logs" / "launchd.err.log"))
        self.assertTrue((data_dir / "logs").is_dir())

        self.assertTrue(autostart.uninstall(platform="darwin", home=home))
        self.assertFalse(path.exists())
        self.assertFalse(autostart.uninstall(platform="darwin", home=home))

    def test_macos_plist_content_builder_defaults(self):
        raw = autostart.build_macos_plist(["/bin/python", "-m", "agent_router", "start"])
        plist = plistlib.loads(raw)
        self.assertEqual(plist["Label"], "com.agentrouter.app")
        self.assertEqual(plist["ProgramArguments"], ["/bin/python", "-m", "agent_router", "start"])
        self.assertNotIn("EnvironmentVariables", plist)
        self.assertNotIn("StandardOutPath", plist)

    # ---- Windows 启动文件夹 .bat ----

    def test_windows_bat_install_and_uninstall(self):
        appdata = self.root / "appdata"
        argv = [r"C:\Python\pythonw.exe", "-m", "agent_router", "start"]
        work = self.root / "工作 目录"
        path = autostart.install(
            platform="win32",
            appdata=appdata,
            argv=argv,
            working_dir=work,
        )
        expected = (
            appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
            / "agent-router.bat"
        )
        self.assertEqual(path, expected)
        self.assertTrue(path.exists())
        raw = path.read_bytes()
        self.assertIn(b"\r\n", raw)
        text = raw.decode("utf-8")
        self.assertIn("@echo off", text)
        self.assertIn("chcp 65001", text)
        self.assertIn(f'cd /d "{work}"', text)
        self.assertIn('start "" /min', text)
        self.assertIn(r"C:\Python\pythonw.exe", text)
        self.assertIn("-m agent_router start", text)

        self.assertTrue(autostart.uninstall(platform="win32", appdata=appdata))
        self.assertFalse(path.exists())
        self.assertFalse(autostart.uninstall(platform="win32", appdata=appdata))

    def test_windows_bat_quotes_args_with_spaces(self):
        content = autostart.build_windows_bat([r"C:\Program Files\Python\pythonw.exe", "-m", "agent_router"])
        self.assertIn('"C:\\Program Files\\Python\\pythonw.exe"', content)
        self.assertNotIn("cd /d", content)

    # ---- 通用 ----

    def test_dry_run_does_not_write(self):
        home = self.root / "fakehome"
        path = autostart.install(platform="darwin", home=home, dry_run=True)
        self.assertFalse(path.exists())
        self.assertFalse(path.parent.exists())

    def test_unsupported_platform_reports_error(self):
        with self.assertRaises(autostart.AutostartError):
            autostart.target_path("linux")
        with self.assertRaises(autostart.AutostartError):
            autostart.install(platform="linux")
        with self.assertRaises(autostart.AutostartError):
            autostart.uninstall(platform="linux")

    def test_default_launch_argv_and_env(self):
        argv = autostart.default_launch_argv()
        if os.name == "nt":
            # Windows 上为了开机不弹黑框，会优先用同目录的 pythonw.exe
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            expected = str(pythonw) if pythonw.exists() else sys.executable
        else:
            expected = sys.executable
        self.assertEqual(argv[0], expected)
        self.assertEqual(argv[1:], ["-m", "agent_router", "start"])
        env = autostart.default_launch_env()
        # 从源码目录跑时把 src 放进 PYTHONPATH
        self.assertIn("PYTHONPATH", env)
        self.assertTrue((Path(env["PYTHONPATH"]) / "agent_router").is_dir())

    @unittest.skipUnless(
        sys.platform.startswith(("darwin", "win")),
        "当前系统不支持开机自启",
    )
    def test_cli_install_uninstall_dry_run(self):
        from agent_router.__main__ import main

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["install", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("将安装开机自启", buf.getvalue())

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["uninstall", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("开机自启", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

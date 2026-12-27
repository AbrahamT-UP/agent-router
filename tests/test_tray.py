"""T4 验收：托盘接口预留（具体实现在 T20 的 pywebview 外壳）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import tray  # noqa: E402


class TrayTest(unittest.TestCase):
    def test_null_tray_implements_interface_without_side_effects(self):
        t = tray.NullTray()
        self.assertIsInstance(t, tray.TrayInterface)
        self.assertIsNone(t.start())
        self.assertIsNone(t.set_status("运行中 · 端口 8790"))
        self.assertIsNone(t.notify("提示", "测试通知"))
        self.assertIsNone(t.set_menu([("show", "显示主窗口"), ("quit", "退出")]))
        self.assertIsNone(t.show_window())
        self.assertIsNone(t.hide_window())
        self.assertIsNone(t.stop())

    def test_factory_and_injection(self):
        self.assertIsInstance(tray.create_tray(), tray.TrayInterface)
        self.assertIsInstance(tray.get_tray(), tray.NullTray)

        class FakeTray(tray.TrayInterface):
            def __init__(self):
                self.status = ""

            def start(self):
                pass

            def stop(self):
                pass

            def set_status(self, text):
                self.status = text

            def notify(self, title, message):
                pass

            def show_window(self):
                pass

            def hide_window(self):
                pass

            def set_menu(self, items):
                pass

        fake = FakeTray()
        try:
            self.assertIs(tray.install_tray(fake), fake)
            self.assertIs(tray.get_tray(), fake)
            tray.get_tray().set_status("已连接")
            self.assertEqual(fake.status, "已连接")
        finally:
            tray.install_tray(None)
        self.assertIsInstance(tray.get_tray(), tray.NullTray)

    def test_interface_is_abstract(self):
        with self.assertRaises(TypeError):
            tray.TrayInterface()


if __name__ == "__main__":
    unittest.main()

"""T42：本地目标路径 / file:// 写法规范化（Windows 盘符、Unix 路径、UNC、百分号编码）。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import understand  # noqa: E402


class NormalizeLocalTargetTest(unittest.TestCase):
    def test_windows_file_uri_three_slashes(self):
        self.assertEqual(
            understand._normalize_local_target("file:///C:/Users/x/a.apk"),
            r"C:\Users\x\a.apk",
        )

    def test_windows_file_uri_drive_after_scheme_backslashes(self):
        self.assertEqual(
            understand._normalize_local_target(r"file://C:\Users\x\a.apk"),
            r"C:\Users\x\a.apk",
        )

    def test_windows_file_uri_drive_after_scheme_slashes(self):
        self.assertEqual(
            understand._normalize_local_target("file://C:/Users/x/a.apk"),
            r"C:\Users\x\a.apk",
        )

    def test_windows_uri_keeps_drive_letter_case(self):
        self.assertEqual(
            understand._normalize_local_target("file:///d:/Data/A.apk"),
            r"d:\Data\A.apk",
        )

    def test_unix_file_uri(self):
        self.assertEqual(
            understand._normalize_local_target("file:///home/me/a.apk"),
            "/home/me/a.apk",
        )

    def test_unix_file_uri_localhost(self):
        self.assertEqual(
            understand._normalize_local_target("file://localhost/home/me/a.apk"),
            "/home/me/a.apk",
        )

    def test_localhost_windows_drive(self):
        self.assertEqual(
            understand._normalize_local_target("file://localhost/C:/Users/x/a.apk"),
            r"C:\Users\x\a.apk",
        )

    def test_unc_four_slashes(self):
        self.assertEqual(
            understand._normalize_local_target("file:////server/share/a.apk"),
            r"\\server\share\a.apk",
        )

    def test_unc_host_form(self):
        self.assertEqual(
            understand._normalize_local_target("file://server/share/a.apk"),
            r"\\server\share\a.apk",
        )

    def test_percent_encoding(self):
        self.assertEqual(
            understand._normalize_local_target(
                "file:///C:/Users/%E5%B1%B1%E9%82%A3%E8%BE%B9/a%20b.apk"
            ),
            r"C:\Users\山那边\a b.apk",
        )
        self.assertEqual(
            understand._normalize_local_target("file:///home/me/a%20b.apk"),
            "/home/me/a b.apk",
        )

    def test_plain_local_paths_unchanged(self):
        self.assertEqual(
            understand._normalize_local_target(r"C:\Users\山那边\a.apk"),
            r"C:\Users\山那边\a.apk",
        )
        self.assertEqual(
            understand._normalize_local_target("C:/Users/x/a.apk"),
            "C:/Users/x/a.apk",
        )
        self.assertEqual(
            understand._normalize_local_target("/home/me/山那边_v5.2.apk"),
            "/home/me/山那边_v5.2.apk",
        )
        self.assertEqual(
            understand._normalize_local_target(r"\\server\share\a.apk"),
            r"\\server\share\a.apk",
        )

    def test_file_uri_backslash_absolute_path(self):
        # Windows 上 "file://" + str(Path(...)) 会得到 file://\tmp\x.apk 这种写法
        self.assertEqual(
            understand._normalize_local_target(r"file://\tmp\x.apk"),
            r"\tmp\x.apk",
        )
        self.assertEqual(
            understand._normalize_local_target(r"file://\C:\Users\x\a.apk"),
            r"C:\Users\x\a.apk",
        )

    def test_file_uri_with_native_path_string(self):
        # 在 Mac 和 Windows 上都成立的写法：用本机 Path 拼出临时路径再拼 file://
        with tempfile.TemporaryDirectory() as tmpdir:
            apk = Path(tmpdir) / "山那边_v5.2.apk"
            self.assertEqual(
                understand._normalize_local_target("file://" + str(apk)),
                str(apk),
            )

    def test_http_urls_not_treated_as_local(self):
        for url in ("http://example.com/a.apk", "https://example.com/a%20b.apk"):
            self.assertEqual(understand._normalize_local_target(url), url)


class ResolveApkTargetRegressionTest(unittest.TestCase):
    def test_apk_file_uri_still_resolves_to_apk(self):
        # 现有用例用 "file://" + 本地路径调用 analyze，确认仍能识别为 APK 分支
        # 用临时目录替代写死的 /tmp，保证跨平台路径一致
        with tempfile.TemporaryDirectory() as tmpdir:
            apk = Path(tmpdir) / "山那边_v5.2.apk"
            got = understand._resolve_apk_target("file://" + str(apk))
            self.assertEqual(got, apk)

    @unittest.skipIf(os.name == "nt", "POSIX 字面量路径在 Windows 上语义不同")
    def test_apk_file_uri_unix_three_slashes(self):
        got = understand._resolve_apk_target("file:///tmp/%E5%B1%B1%E9%82%A3%E8%BE%B9_v5.2.apk")
        self.assertEqual(got, Path("/tmp/山那边_v5.2.apk"))

    def test_apk_file_uri_windows_string(self):
        # 在非 Windows 上也能解析出 Windows 风格的路径
        got = understand._resolve_apk_target(r"file://C:\Users\x\山那边_v5.2.apk")
        self.assertEqual(str(got), r"C:\Users\x\山那边_v5.2.apk")

    def test_non_apk_file_uri_returns_none(self):
        self.assertIsNone(understand._resolve_apk_target("file:///tmp/a.txt"))
        self.assertIsNone(understand._resolve_apk_target("https://example.com/a.apk"))


if __name__ == "__main__":
    unittest.main()

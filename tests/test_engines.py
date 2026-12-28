"""T27 验收：转换引擎检测、LibreOffice/Pandoc/FFmpeg/PDF 真接入、缺引擎提示与 /api/engines。

不联网；真引擎用例只在 pymupdf 可用时跑，其余全部用注入 runner / 假检测。
"""

from __future__ import annotations

import http.client
import json
import os
import re
import stat
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import convert as conv  # noqa: E402
from agent_router import engines, web  # noqa: E402

CJK_RE = re.compile(r"[一-鿿]")


def has_chinese(text: str) -> bool:
    return bool(CJK_RE.search(str(text or "")))


def make_exe(path: Path, content: bytes = b"fake-binary") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    try:
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    except OSError:
        pass
    return path


def all_missing_detect() -> dict:
    result = {}
    for eid in engines.ENGINE_IDS:
        info = {
            "found": False,
            "path": "",
            "version": "",
            "source": "",
            "display_name": engines.ENGINE_DISPLAY[eid],
            "status_text": "没找到",
            "mark": "✗",
            "install_command": engines.install_command(eid),
            "install_hint": engines.install_command(eid),
            "message": engines.missing_message(eid),
        }
        if eid == "pdf":
            info["backend"] = ""
        result[eid] = info
    return result


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        engines.clear_engine_cache()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.root / "data"
        self.data.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        self._old_env = {}
        keys = (
            "AGENT_ROUTER_HOME",
            "AGENT_ROUTER_FFMPEG",
            "AGENT_ROUTER_SOFFICE",
            "AGENT_ROUTER_PANDOC",
            "AGENT_ROUTER_GS",
            "AGENT_ROUTER_PANDOC_LIB",
            "AGENT_ROUTER_PANDOC_REFERENCE_DOC",
            "LOCALAPPDATA",
            "USERPROFILE",
            "ProgramFiles",
            "ProgramFiles(x86)",
        )
        for key in keys:
            self._old_env[key] = os.environ.get(key)
        os.environ["AGENT_ROUTER_HOME"] = str(self.data)
        for key in keys[1:]:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, val in self._old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        engines.clear_engine_cache()
        self.tmp.cleanup()

    def make_file(self, name: str, content: bytes = b"sample") -> Path:
        p = self.work / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p


class DetectEnginesTest(EngineTestBase):
    def test_detect_all_four_engines_by_injected_paths_and_which(self):
        ffmpeg_env = make_exe(self.root / "env-bin" / "ffmpeg-custom")
        env = {
            "AGENT_ROUTER_FFMPEG": str(ffmpeg_env),
            "ProgramFiles": str(self.root / "pf"),
        }
        lo_com = make_exe(
            self.root / "pf" / "LibreOffice" / "program" / "soffice.com"
        )
        # soffice.exe 也在，但绝不能被选中
        make_exe(self.root / "pf" / "LibreOffice" / "program" / "soffice.exe")
        pandoc_exe = make_exe(self.home / "bin" / "pandoc.exe")
        gs_exe = make_exe(self.root / "bin" / "gs")

        def fake_which(name: str):
            if name in ("gs", "gswin64c.exe", "gswin32c.exe"):
                return str(gs_exe)
            return None

        def fake_version(exe: str, kind: str):
            return {
                "ffmpeg": "ffmpeg version 9.0.1-darwin",
                "libreoffice": "LibreOffice 24.8.4.2 abc",
                "pandoc": "pandoc 3.5.1\nfeatures",
                "pdf": "10.04.0\n",
            }.get(kind, "")

        with mock.patch.object(engines, "load_pymupdf", return_value=None):
            res = engines.detect_engines(
                force=True,
                platform="windows",
                which=fake_which,
                env=env,
                home=self.home,
                version_runner=fake_version,
            )

        self.assertEqual(set(res), {"ffmpeg", "libreoffice", "pandoc", "pdf"})
        self.assertTrue(res["ffmpeg"]["found"])
        self.assertEqual(res["ffmpeg"]["path"], str(ffmpeg_env))
        self.assertEqual(res["ffmpeg"]["source"], "env")
        self.assertEqual(res["ffmpeg"]["version"], "9.0.1-darwin")

        self.assertTrue(res["libreoffice"]["found"])
        self.assertEqual(res["libreoffice"]["path"], str(lo_com))
        self.assertTrue(res["libreoffice"]["path"].endswith("soffice.com"))
        self.assertEqual(res["libreoffice"]["source"], "fixed")
        self.assertEqual(res["libreoffice"]["version"], "24.8.4.2")

        self.assertTrue(res["pandoc"]["found"])
        self.assertEqual(res["pandoc"]["path"], str(pandoc_exe))
        self.assertEqual(res["pandoc"]["source"], "fixed")
        self.assertEqual(res["pandoc"]["version"], "3.5.1")

        self.assertTrue(res["pdf"]["found"])
        self.assertEqual(res["pdf"]["path"], str(gs_exe))
        self.assertEqual(res["pdf"]["source"], "path")
        self.assertEqual(res["pdf"]["version"], "10.04.0")

    def test_ffmpeg_windows_winget_fixed_path_glob_and_pdf_package(self):
        local = self.root / "local"
        ff = make_exe(
            local
            / "Microsoft"
            / "WinGet"
            / "Packages"
            / "Gyan.FFmpeg_abc123"
            / "ffmpeg-7.1-full_build"
            / "bin"
            / "ffmpeg.exe"
        )
        fake_mod = types.SimpleNamespace(
            __file__=str(self.root / "pymupdf" / "__init__.py"),
            __version__="1.24.11",
        )
        env = {"LOCALAPPDATA": str(local), "ProgramFiles": str(self.root / "empty-pf")}
        with mock.patch.object(engines, "load_pymupdf", return_value=fake_mod):
            res = engines.detect_engines(
                force=True,
                platform="windows",
                which=lambda name: None,
                env=env,
                home=self.home,
                probe_version=False,
            )
            pdf = res["pdf"]
            ff_info = res["ffmpeg"]
        self.assertTrue(ff_info["found"])
        self.assertEqual(ff_info["path"], str(ff))
        self.assertEqual(ff_info["source"], "fixed")
        self.assertTrue(pdf["found"])
        self.assertEqual(pdf["source"], "package")
        self.assertEqual(pdf["version"], "1.24.11")
        self.assertEqual(pdf["path"], fake_mod.__file__)
        self.assertEqual(pdf.get("backend"), "pymupdf")

    def test_missing_engines_return_chinese_install_commands_windows_and_mac(self):
        expected_windows = {
            "ffmpeg": "winget install --id Gyan.FFmpeg -e",
            "libreoffice": "winget install --id TheDocumentFoundation.LibreOffice -e",
            "pandoc": "winget install --id JohnMacFarlane.Pandoc -e",
            "pdf": "pip install pymupdf",
        }
        expected_mac = {
            "ffmpeg": "brew install ffmpeg",
            "libreoffice": "brew install --cask libreoffice",
            "pandoc": "brew install pandoc",
            "pdf": "pip3 install pymupdf",
        }
        for platform, expected in (
            ("windows", expected_windows),
            ("darwin", expected_mac),
        ):
            with self.subTest(platform=platform):
                with mock.patch.object(engines, "load_pymupdf", return_value=None), \
                     mock.patch.object(engines, "_fixed_candidates", return_value=[]):
                    res = engines.detect_engines(
                        force=True,
                        platform=platform,
                        which=lambda name: None,
                        env={"ProgramFiles": str(self.root / "none"), "LOCALAPPDATA": str(self.root / "none")},
                        home=self.home,
                        probe_version=False,
                    )
                for eid, cmd in expected.items():
                    info = res[eid]
                    self.assertFalse(info["found"], eid)
                    self.assertEqual(info["path"], "")
                    self.assertEqual(info["source"], "")
                    self.assertEqual(info["install_command"], cmd)
                    self.assertIn(cmd, info["message"])
                    self.assertIn("重启 agent router", info["message"])
                    self.assertIn("没找到", info["message"])
                    self.assertTrue(has_chinese(info["message"]))

    def test_env_var_has_priority_over_path(self):
        env_exe = make_exe(self.root / "my-tools" / "my-ffmpeg")
        path_exe = make_exe(self.root / "path" / "ffmpeg")
        res = engines.detect_engines(
            force=True,
            platform="darwin",
            which=lambda name: str(path_exe) if name == "ffmpeg" else None,
            env={"AGENT_ROUTER_FFMPEG": str(env_exe)},
            home=self.home,
            probe_version=False,
        )
        self.assertEqual(res["ffmpeg"]["path"], str(env_exe))
        self.assertEqual(res["ffmpeg"]["source"], "env")

        # AGENT_ROUTER_PANDOC_LIB 也能定位 pandoc
        lib_dir = self.root / "pandoc-lib"
        p_exe = make_exe(lib_dir / "pandoc")
        res2 = engines.detect_engines(
            force=True,
            platform="darwin",
            which=lambda name: "/from/path/pandoc",
            env={"AGENT_ROUTER_PANDOC_LIB": str(lib_dir)},
            home=self.home,
            probe_version=False,
        )
        self.assertEqual(res2["pandoc"]["path"], str(p_exe))
        self.assertEqual(res2["pandoc"]["source"], "env")

    def test_detection_is_cached_and_force_rechecks(self):
        calls = {"n": 0}

        def which(name: str):
            if name == "ffmpeg":
                calls["n"] += 1
                return "/fake/ffmpeg"
            return None

        env = {"PATH": "/fake"}
        engines.detect_engines(
            force=True, platform="darwin", which=which, env=env, home=self.home,
            probe_version=False,
        )
        before = calls["n"]
        engines.detect_engines(
            force=False, platform="darwin", which=which, env=env, home=self.home,
            probe_version=False,
        )
        self.assertEqual(calls["n"], before)
        engines.detect_engines(
            force=True, platform="darwin", which=which, env=env, home=self.home,
            probe_version=False,
        )
        self.assertGreater(calls["n"], before)


class LibreOfficeBehaviorTest(EngineTestBase):
    def test_libreoffice_args_use_com_headless_and_private_profile(self):
        src = self.make_file("报告.docx")
        outdir = self.root / "out"
        profile = self.root / "lo_profile_1"
        for platform, expected_uri_prefix in (
            ("windows", "-env:UserInstallation=file:///"),
            ("darwin", "-env:UserInstallation=file:///"),
        ):
            with self.subTest(platform=platform):
                args = conv._build_libreoffice_args(
                    src,
                    outdir,
                    "pdf",
                    {"page_size": "A4"},
                    profile_dir=profile,
                    platform=platform,
                )
                self.assertIn("--headless", args)
                self.assertIn("--norestore", args)
                self.assertIn("--convert-to", args)
                self.assertIn("--outdir", args)
                self.assertEqual(args[-1], str(src))
                env_args = [a for a in args if a.startswith("-env:UserInstallation=")]
                self.assertEqual(len(env_args), 1)
                self.assertTrue(env_args[0].startswith(expected_uri_prefix), env_args[0])
                self.assertIn("lo_profile_1", env_args[0])
                for a in args:
                    self.assertNotIn("soffice.exe", a.lower())

    def test_windows_libreoffice_path_never_uses_soffice_exe(self):
        program_dir = self.root / "pf" / "LibreOffice" / "program"
        com = make_exe(program_dir / "soffice.com")
        exe = make_exe(program_dir / "soffice.exe")
        # PATH 注入返回 soffice.exe 也会被纠正成 .com
        res = engines.detect_engines(
            force=True,
            platform="windows",
            which=lambda name: str(exe) if name == "soffice.com" else None,
            env={"ProgramFiles": str(self.root / "pf")},
            home=self.home,
            probe_version=False,
        )
        self.assertTrue(res["libreoffice"]["found"])
        self.assertEqual(res["libreoffice"]["path"], str(com))
        self.assertTrue(res["libreoffice"]["path"].lower().endswith("soffice.com"))
        self.assertNotIn("soffice.exe", res["libreoffice"]["path"].lower())

        # 环境变量指向 soffice.exe 时也换成同目录的 soffice.com
        res2 = engines.detect_engines(
            force=True,
            platform="windows",
            which=lambda name: None,
            env={"AGENT_ROUTER_SOFFICE": str(exe), "ProgramFiles": str(self.root / "empty")},
            home=self.home,
            probe_version=False,
        )
        self.assertEqual(res2["libreoffice"]["path"], str(com))
        self.assertEqual(res2["libreoffice"]["source"], "env")

    def test_default_runner_launches_soffice_com_with_headless_profile(self):
        com = make_exe(
            self.root / "LibreOffice" / "program" / "soffice.com"
        )
        args = conv._build_libreoffice_args(
            self.make_file("a.docx"),
            self.root / "out",
            "pdf",
            {},
            profile_dir=self.root / "profile",
            platform="windows",
        )
        fake_detect = {
            "libreoffice": {
                "found": True,
                "path": str(com),
                "version": "24.8",
                "source": "fixed",
            }
        }
        proc = __import__("subprocess").CompletedProcess([str(com)], 0, "", "")
        with mock.patch.object(engines, "detect_engines", return_value=fake_detect), \
             mock.patch("agent_router.convert.subprocess.run", return_value=proc) as run:
            conv.default_runner("libreoffice", args)
        cmd = run.call_args.args[0]
        self.assertTrue(cmd[0].lower().endswith("soffice.com"), cmd[0])
        self.assertNotIn("soffice.exe", " ".join(cmd).lower())
        self.assertIn("--headless", cmd)
        self.assertTrue(any(a.startswith("-env:UserInstallation=file:///") for a in cmd))


class FakeRunner:
    def __init__(self, content: bytes = b"converted", fail_at: int | None = None):
        self.calls: list[dict] = []
        self.content = content
        self.fail_at = fail_at

    def __call__(self, engine: str, args: list[str], timeout: int = 600):
        self.calls.append({"engine": engine, "args": list(args), "timeout": timeout})
        if self.fail_at is not None and len(self.calls) - 1 == self.fail_at:
            import subprocess

            return subprocess.CompletedProcess([engine] + args, 1, "", "假引擎失败")
        if engine == "libreoffice":
            outdir = Path(args[args.index("--outdir") + 1])
            target = args[args.index("--convert-to") + 1].split(":", 1)[0]
            out = outdir / f"{Path(args[-1]).stem}.{target}"
        elif engine == "pandoc":
            out = Path(args[args.index("-o") + 1])
        else:
            out = Path(args[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(self.content)
        import subprocess

        return subprocess.CompletedProcess([engine] + args, 0, "", "")


class ConversionBehaviorTest(EngineTestBase):
    def test_ffmpeg_args_have_no_y_and_include_required_flags(self):
        src = self.make_file("photo.heic")
        dst = self.root / "out.png"
        args = conv._build_ffmpeg_args(src, dst, "png", {"quality": 85}, from_ext="heic")
        self.assertNotIn("-y", args)
        self.assertGreaterEqual(args.count("-hide_banner"), 1)
        self.assertIn("-loglevel", args)
        self.assertEqual(args[args.index("-loglevel") + 1], "error")
        self.assertIn("-nostdin", args)
        self.assertIn("-i", args)
        self.assertIn("-q:v", args)
        self.assertEqual(args[-1], str(dst))

    def test_ffmpeg_failure_puts_stderr_tail_in_chinese_error(self):
        fake_ffmpeg = make_exe(self.root / "ffmpeg")
        fake_detect = {
            "ffmpeg": {
                "found": True,
                "path": str(fake_ffmpeg),
                "version": "9.0",
                "source": "env",
            }
        }
        import subprocess

        stderr = ("A" * 500) + "STDERR_TAIL_UNIQUE"
        bad = subprocess.CompletedProcess([str(fake_ffmpeg)], 1, "", stderr)
        with mock.patch.object(engines, "detect_engines", return_value=fake_detect), \
             mock.patch("agent_router.convert.subprocess.run", return_value=bad):
            with self.assertRaises(conv.ConvertError) as ctx:
                conv.default_runner("ffmpeg", ["-i", "a.heic", "a.jpg"])
        msg = str(ctx.exception)
        self.assertIn("转换失败：", msg)
        self.assertTrue(has_chinese(msg))
        self.assertIn("STDERR_TAIL_UNIQUE", msg)
        self.assertNotIn("A" * 400, msg)  # 只保留最后 300 字

    def test_empty_output_file_is_failure_and_intermediate_cleaned(self):
        src = self.make_file("a.heic", b"x")
        runner = FakeRunner(content=b"")
        res = conv.convert_file(src, "jpg", runner=runner)
        self.assertFalse(res["ok"])
        self.assertIsNone(res["out_path"])
        self.assertTrue(has_chinese(res["error"]))
        self.assertIn("空", res["error"])
        self.assertFalse(src.with_suffix(".jpg").exists())
        base = self.data / "tmp" / "convert"
        self.assertFalse(base.exists() and list(base.iterdir()))

    def test_pandoc_md_to_docx_args_and_reference_doc_from_config(self):
        src = self.make_file("说明.md", b"# hi")
        runner = FakeRunner()
        res = conv.convert_file(src, "docx", runner=runner)
        self.assertTrue(res["ok"], res)
        call = runner.calls[0]
        self.assertEqual(call["engine"], "pandoc")
        args = call["args"]
        self.assertEqual(args[0], str(src))
        self.assertIn("-o", args)
        out_arg = Path(args[args.index("-o") + 1])
        self.assertEqual(out_arg.name, "step_0.docx")
        self.assertEqual(out_arg.parent.parent.name, "convert")
        self.assertNotIn("--reference-doc", args)

        ref = self.make_file("模板.docx", b"docx-template")
        cfg_path = self.data / "config.json"
        cfg_path.write_text(
            json.dumps({"convert": {"pandoc_reference_doc": str(ref)}}, ensure_ascii=False),
            encoding="utf-8",
        )
        res2 = conv.convert_file(src, "docx", runner=runner)
        self.assertTrue(res2["ok"], res2)
        args2 = runner.calls[1]["args"]
        self.assertIn("--reference-doc", args2)
        self.assertEqual(args2[args2.index("--reference-doc") + 1], str(ref))

    def test_libreoffice_output_found_by_actual_product_name_and_renamed(self):
        src = self.make_file("表格.xlsx", b"xlsx")
        runner = FakeRunner()

        def weird_runner(engine, args, timeout=600):
            runner.calls.append({"engine": engine, "args": list(args), "timeout": timeout})
            outdir = Path(args[args.index("--outdir") + 1])
            # LibreOffice 产物名字/后缀和预期不完全一样，还在目录里留下两个文件
            first = outdir / "表格_导出的.csv"
            second = outdir / "其它.csv"
            first.write_bytes(b"a,b\n1,2\n")
            second.write_bytes(b"later")
            os.utime(first, (1000, 1000))
            os.utime(second, (2000, 2000))
            import subprocess

            return subprocess.CompletedProcess([engine] + args, 0, "", "")

        res = conv.convert_file(src, "csv", runner=weird_runner)
        self.assertTrue(res["ok"], res)
        out = Path(res["out_path"])
        self.assertEqual(out.name, "表格.csv")
        self.assertEqual(out.read_bytes(), b"a,b\n1,2\n")

    def test_missing_engine_errors_include_platform_install_commands(self):
        heic = self.make_file("a.heic", b"x")
        md = self.make_file("a.md", b"# a")
        docx = self.make_file("a.docx", b"x")
        pdf = self.make_file("a.pdf", b"%PDF-1.4")

        cases = [
            ("windows", "heic", "jpg", heic, "winget install --id Gyan.FFmpeg -e"),
            ("windows", "md", "docx", md, "winget install --id JohnMacFarlane.Pandoc -e"),
            ("windows", "docx", "pdf", docx, "winget install --id TheDocumentFoundation.LibreOffice -e"),
            ("windows", "pdf", "png", pdf, "PDF 需要 PyMuPDF：pip install pymupdf"),
            ("mac", "heic", "jpg", heic, "brew install ffmpeg"),
            ("mac", "md", "docx", md, "brew install pandoc"),
            ("mac", "docx", "pdf", docx, "brew install --cask libreoffice"),
            ("mac", "pdf", "png", pdf, "PDF 需要 PyMuPDF：pip3 install pymupdf"),
        ]
        # 本机装了 pymupdf 也要按「缺引擎」走提示，所以连 load_pymupdf 一起假掉
        with mock.patch.object(engines, "detect_engines", return_value=all_missing_detect()), \
                mock.patch.object(engines, "load_pymupdf", return_value=None):
            for platform, _s, dst, path, expected in cases:
                with self.subTest(platform=platform, dst=dst):
                    with mock.patch.object(engines, "current_platform", return_value=platform):
                        res = conv.convert_file(path, dst)
                    self.assertFalse(res["ok"])
                    self.assertIn("装完请重启 agent router", res["error"])
                    self.assertIn(expected, res["error"])
                    self.assertTrue(has_chinese(res["error"]))


class PdfEngineTest(EngineTestBase):
    def test_pdf_to_png_with_real_pymupdf(self):
        pymupdf = engines.load_pymupdf()
        if pymupdf is None:
            self.skipTest("本机没有 pymupdf，跳过真实 PDF 转 PNG")
        pdf_path = self.root / "空白.pdf"
        png_path = self.root / "空白.png"
        doc = pymupdf.open()
        doc.new_page(width=120, height=80)
        doc.save(str(pdf_path))
        doc.close()
        self.assertGreater(pdf_path.stat().st_size, 0)

        out = conv.pdf_to_png(pdf_path, png_path, dpi=72)
        self.assertEqual(Path(out), png_path)
        self.assertTrue(png_path.exists())
        self.assertGreater(png_path.stat().st_size, 0)
        self.assertEqual(png_path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

        # 走 convert_file 真实后端（不注入 runner）
        engines.clear_engine_cache()
        res = conv.convert_file(pdf_path, "png", options={"dpi": 72})
        self.assertTrue(res["ok"], res)
        out2 = Path(res["out_path"])
        self.assertTrue(out2.exists())
        self.assertGreater(out2.stat().st_size, 0)

    def test_pdf_page_range_selects_requested_page(self):
        pymupdf = engines.load_pymupdf()
        if pymupdf is None:
            self.skipTest("本机没有 pymupdf，跳过页范围测试")
        pdf_path = self.root / "两页.pdf"
        doc = pymupdf.open()
        doc.new_page(width=60, height=40)
        doc.new_page(width=120, height=90)
        doc.save(str(pdf_path))
        doc.close()
        png1 = self.root / "p1.png"
        png2 = self.root / "p2.png"
        conv.pdf_to_png(pdf_path, png1, dpi=72, pages="1")
        conv.pdf_to_png(pdf_path, png2, dpi=72, pages="2")
        self.assertEqual(png1.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(png2.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        # 第二页尺寸更大，两张图字节内容应不同
        self.assertNotEqual(png1.read_bytes(), png2.read_bytes())


class EnginesApiTest(EngineTestBase):
    @classmethod
    def setUpClass(cls):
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

    def _get(self, path: str):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, headers, body
        finally:
            conn.close()

    def test_api_engines_structure_and_chinese(self):
        payload = {
            "ffmpeg": {
                "found": True,
                "path": "/tools/ffmpeg",
                "version": "9.0.1",
                "source": "env",
                "display_name": "FFmpeg",
                "status_text": "已找到",
                "mark": "✓",
                "install_command": "brew install ffmpeg",
                "install_hint": "brew install ffmpeg",
                "message": "已找到 FFmpeg：/tools/ffmpeg（版本 9.0.1）",
            },
            "libreoffice": {
                "found": False,
                "path": "",
                "version": "",
                "source": "",
                "display_name": "LibreOffice",
                "status_text": "没找到",
                "mark": "✗",
                "install_command": "brew install --cask libreoffice",
                "install_hint": "brew install --cask libreoffice",
                "message": "没找到 LibreOffice（你缺的是 LibreOffice 引擎）。请先安装：brew install --cask libreoffice，装完请重启 agent router 后再试。",
            },
            "pandoc": {
                "found": True,
                "path": "/tools/pandoc",
                "version": "3.5",
                "source": "path",
                "display_name": "Pandoc",
                "status_text": "已找到",
                "mark": "✓",
                "install_command": "brew install pandoc",
                "install_hint": "brew install pandoc",
                "message": "已找到 Pandoc：/tools/pandoc（版本 3.5）",
            },
            "pdf": {
                "found": True,
                "path": "/pkg/pymupdf/__init__.py",
                "version": "1.24",
                "source": "package",
                "backend": "pymupdf",
                "display_name": "PDF（PyMuPDF）",
                "status_text": "已找到",
                "mark": "✓",
                "install_command": "pip3 install pymupdf",
                "install_hint": "pip3 install pymupdf",
                "message": "已找到 PDF（PyMuPDF）：/pkg/pymupdf/__init__.py（版本 1.24）",
            },
        }
        with mock.patch.object(engines, "detect_engines", return_value=payload), \
             mock.patch.object(engines, "current_platform", return_value="mac"):
            status, headers, body = self._get("/api/engines?force=1")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("content-type", ""))
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual([item["id"] for item in data["items"]],
                         ["ffmpeg", "libreoffice", "pandoc", "pdf"])
        self.assertEqual(set(data["engines"]), {"ffmpeg", "libreoffice", "pandoc", "pdf"})
        self.assertEqual(data["found"], ["ffmpeg", "pandoc", "pdf"])
        self.assertEqual(data["missing"], ["libreoffice"])
        self.assertEqual(data["found_count"], 3)
        self.assertEqual(data["missing_count"], 1)
        self.assertTrue(has_chinese(data["message"]))
        self.assertTrue(has_chinese(data["platform_label"]))
        for item in data["items"]:
            for key in (
                "id", "name", "found", "path", "version", "source",
                "status_text", "mark", "install_command", "install_hint", "message",
            ):
                self.assertIn(key, item)
            self.assertTrue(has_chinese(item["status_text"]))
            self.assertTrue(has_chinese(item["message"]))
            self.assertTrue(item["mark"] in ("✓", "✗"))
        missing_lo = next(i for i in data["items"] if i["id"] == "libreoffice")
        self.assertIn("brew install --cask libreoffice", missing_lo["install_command"])
        self.assertIn("重启 agent router", missing_lo["message"])


if __name__ == "__main__":
    unittest.main()

"""T26 验收：转换核心 convert.py 与命令行 convert/watch/formats。

不联网、不依赖真实引擎：所有转换用假 runner 记录调用并生成占位输出文件。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import __main__ as cli_main  # noqa: E402
from agent_router import cli as format_cli  # noqa: E402
from agent_router import convert  # noqa: E402
from agent_router import convert as conv  # noqa: E402

CJK_RE = re.compile(r"[一-鿿]")
ENGINE_ENV_VARS = tuple(conv.ENGINE_ENV.values())


def has_chinese(text: str) -> bool:
    return bool(CJK_RE.search(str(text or "")))


def _extract_output(engine: str, args: list[str]) -> Path:
    if engine == "ffmpeg":
        return Path(args[-1])
    if engine == "pandoc":
        return Path(args[args.index("-o") + 1])
    if engine == "ghostscript":
        for item in args:
            if item.startswith("-sOutputFile="):
                return Path(item.split("=", 1)[1])
        raise AssertionError("ghostscript 参数里没有 -sOutputFile")
    if engine == "libreoffice":
        outdir = Path(args[args.index("--outdir") + 1])
        target = args[args.index("--convert-to") + 1].split(":", 1)[0]
        src = Path(args[-1])
        return outdir / f"{src.stem}.{target}"
    raise AssertionError(f"不认识的引擎：{engine}")


class FakeRunner:
    """记录每次引擎调用，并像真引擎一样把输出文件写出来。"""

    def __init__(self, fail_at: int | None = None, fail_exc: BaseException | None = None):
        self.calls: list[dict] = []
        self.fail_at = fail_at
        self.fail_exc = fail_exc

    def __call__(self, engine: str, args: list[str], timeout: int = 600):
        self.calls.append({"engine": engine, "args": list(args), "timeout": timeout})
        index = len(self.calls) - 1
        if self.fail_at is not None and index == self.fail_at:
            if self.fail_exc is not None:
                raise self.fail_exc
            return subprocess.CompletedProcess(
                [engine] + list(args), 1, "", "假引擎故意失败"
            )
        out = _extract_output(engine, args)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"converted:" + out.suffix.encode("utf-8"))
        return subprocess.CompletedProcess([engine] + list(args), 0, "", "")


class ConvertTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.root / "data"
        self.data.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()

        self._old_env = {}
        for key in ("AGENT_ROUTER_HOME", "PATH", "HOME", "USERPROFILE", *ENGINE_ENV_VARS):
            self._old_env[key] = os.environ.get(key)
        os.environ["AGENT_ROUTER_HOME"] = str(self.data)
        os.environ["PATH"] = str(self.bin)
        os.environ["HOME"] = str(self.home)
        os.environ["USERPROFILE"] = str(self.home)
        for key in ENGINE_ENV_VARS:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, val in self._old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self.tmp.cleanup()

    def make_file(self, name: str, content: bytes = b"sample") -> Path:
        p = self.work / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def tmp_convert_children(self) -> list[Path]:
        base = self.data / "tmp" / "convert"
        if not base.exists():
            return []
        return list(base.iterdir())

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_main.main(argv)
        return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# ① 注册表、边、路线规划
# ---------------------------------------------------------------------------


class RegistryAndRouteTest(ConvertTestBase):
    def test_formats_register_categories_and_extensions(self):
        self.assertTrue(
            {"image", "audio", "video", "document", "spreadsheet", "presentation", "pdf"}
            <= set(conv.FORMATS)
        )
        all_exts = set()
        for spec in conv.FORMATS.values():
            all_exts.update(spec["exts"])
            self.assertTrue(spec.get("label"))
            self.assertTrue(spec.get("engines"))
            for eng in spec["engines"]:
                self.assertIn(eng, conv.ENGINES)
        for ext in (
            "png", "jpg", "jpeg", "webp", "bmp", "tiff", "gif", "heic", "heif",
            "mp3", "wav", "flac", "aac", "m4a", "ogg",
            "mp4", "mov", "mkv", "avi", "webm",
            "md", "docx", "odt", "rtf", "txt", "html", "tex",
            "xlsx", "ods", "csv", "pptx", "odp", "pdf",
        ):
            self.assertIn(ext, all_exts, f"注册表缺格式：{ext}")
        self.assertEqual(set(conv.ENGINES), {"ffmpeg", "libreoffice", "pandoc", "ghostscript"})

    def test_edges_are_enumerable_and_include_required_examples(self):
        self.assertTrue(conv.EDGES)
        for edge in conv.EDGES:
            self.assertEqual(len(edge), 4)
            src, dst, engine, budget = edge
            self.assertEqual(src, edge.from_ext)
            self.assertEqual(dst, edge.to_ext)
            self.assertIn(engine, conv.ENGINES)
            self.assertIsInstance(budget, dict)

        def has(src, dst, engine):
            return any(
                e.src == src and e.dst == dst and e.engine == engine for e in conv.EDGES
            )

        for src, dst, engine in (
            ("heic", "jpg", "ffmpeg"),
            ("mov", "mp4", "ffmpeg"),
            ("md", "docx", "pandoc"),
            ("docx", "pdf", "libreoffice"),
            ("pdf", "png", "ghostscript"),
            ("xlsx", "csv", "libreoffice"),
        ):
            self.assertTrue(has(src, dst, engine), f"缺边 {src}->{dst}({engine})")
            filtered = conv.enumerate_edges(src, dst)
            self.assertTrue(any(e.engine == engine for e in filtered))

    def test_typical_routes(self):
        r = conv.plan_route("heic", "jpg")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["steps"], 1)
        self.assertEqual([s["engine"] for s in r["route"]], ["ffmpeg"])
        self.assertEqual(r["formats"], ["heic", "jpg"])

        r = conv.plan_route("md", "pdf")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["steps"], 2)
        self.assertEqual(r["formats"], ["md", "docx", "pdf"])
        self.assertEqual([s["engine"] for s in r["route"]], ["pandoc", "libreoffice"])
        self.assertEqual(str(r), "md → docx → pdf")

        r = conv.plan_route("pdf", "png")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["steps"], 1)
        self.assertEqual(r["route"][0]["engine"], "ghostscript")

        r = conv.plan_route("xlsx", "csv")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["route"][0]["engine"], "libreoffice")

        r = conv.plan_route("mov", "mp4")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["steps"], 1)
        self.assertEqual(r["route"][0]["engine"], "ffmpeg")

    def test_unsupported_and_unknown_formats_give_chinese_reason(self):
        r = conv.plan_route("mp3", "docx")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "mp3 转 docx 暂时不支持")
        self.assertTrue(has_chinese(r["error"]))

        r = conv.plan_route("png", "xyz")
        self.assertFalse(r["ok"])
        self.assertIn("不支持", r["error"])
        self.assertTrue(has_chinese(r["error"]))

        r = conv.plan_route("png", "png")
        self.assertFalse(r["ok"])
        self.assertTrue(has_chinese(r["error"]))

    def test_more_than_three_hops_is_rejected(self):
        # md → docx(pandoc) → pdf(libreoffice) → png(ghostscript) → jpg(ffmpeg)
        r = conv.plan_route("md", "jpg")
        self.assertFalse(r["ok"])
        self.assertIn("最多允许 3 步中转", r["error"])
        self.assertIn("4 步", r["error"])
        self.assertEqual(r["steps"], 4)
        self.assertTrue(has_chinese(r["error"]))

        # 正好 3 步是允许的
        r3 = conv.plan_route("md", "png")
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(r3["steps"], 3)

        # pdf → jpg 走 pdf → png → jpg 两步，允许
        r2 = conv.plan_route("pdf", "jpg")
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["steps"], 2)
        self.assertEqual(r2["formats"], ["pdf", "png", "jpg"])

    def test_same_hop_tie_prefers_higher_priority_engine(self):
        # docx→html 同时有 pandoc 和 libreoffice 两条边，优先 pandoc
        engines = {
            e.engine for e in conv.EDGES if e.src == "docx" and e.dst == "html"
        }
        self.assertEqual(engines, {"pandoc", "libreoffice"})
        r = conv.plan_route("docx", "html")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["steps"], 1)
        self.assertEqual(r["route"][0]["engine"], "pandoc")

        r = conv.plan_route("docx", "txt")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["route"][0]["engine"], "pandoc")

        # 2 跳里 md→pdf 同跳同引擎序列时稳定选 md→docx→pdf
        r = conv.plan_route("md", "pdf")
        self.assertEqual(r["formats"], ["md", "docx", "pdf"])

    def test_preset_for_returns_args_and_chinese_notes(self):
        for src, dst in (
            ("png", "jpg"),
            ("mp4", "mov"),
            ("pdf", "pdf"),
            ("docx", "pdf"),
            ("md", "pdf"),
            ("xyz", "png"),
        ):
            p = conv.preset_for(src, dst)
            self.assertIsInstance(p["args"], dict)
            self.assertTrue(has_chinese(p["notes"]), f"{src}->{dst} 说明不是中文")

        self.assertEqual(conv.preset_for("png", "jpg")["args"].get("quality"), 85)
        video_args = conv.preset_for("mov", "mp4")["args"]
        self.assertEqual(video_args.get("vcodec"), "libx264")
        self.assertIn("faststart", str(video_args.get("movflags", "")))
        pdf_args = conv.preset_for("pdf", "pdf")["args"]
        self.assertEqual(pdf_args.get("compression"), "medium")
        word_args = conv.preset_for("docx", "pdf")["args"]
        self.assertEqual(word_args.get("page_size"), "A4")
        # 大小写和点号也能识别
        self.assertEqual(conv.preset_for(".PNG", ".JPG")["args"].get("quality"), 85)
        self.assertIn("PRESETS", vars(conv))


# ---------------------------------------------------------------------------
# ② 单文件转换、输出规则、中间目录清理、缺引擎
# ---------------------------------------------------------------------------


class ConvertFileTest(ConvertTestBase):
    def test_heic_to_jpg_calls_ffmpeg_and_creates_output(self):
        src = self.make_file("photo.heic", b"heic-bytes")
        runner = FakeRunner()
        res = conv.convert_file(src, "jpg", runner=runner)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["steps"], 1)
        self.assertEqual(res["error"], None)
        self.assertIn("用时", res)
        out = Path(res["out_path"])
        self.assertEqual(out, src.with_suffix(".jpg"))
        self.assertTrue(out.exists())
        self.assertEqual(src.read_bytes(), b"heic-bytes")
        self.assertEqual(len(runner.calls), 1)
        call = runner.calls[0]
        self.assertEqual(call["engine"], "ffmpeg")
        self.assertEqual(call["timeout"], 600)
        self.assertIn("-i", call["args"])
        self.assertEqual(call["args"][call["args"].index("-i") + 1], str(src))
        self.assertEqual(res["route"][0]["engine"], "ffmpeg")
        self.assertEqual(self.tmp_convert_children(), [])

    def test_md_to_pdf_two_hops_and_intermediate_dir_cleaned(self):
        src = self.make_file("说明.md", "你好".encode("utf-8"))
        runner = FakeRunner()
        res = conv.convert_file(src, ".pdf", runner=runner)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["steps"], 2)
        self.assertEqual([c["engine"] for c in runner.calls], ["pandoc", "libreoffice"])
        out = Path(res["out_path"])
        self.assertEqual(out.name, "说明.pdf")
        self.assertTrue(out.exists())
        # 第一步 pandoc 输出在私有临时目录里，结束后整个目录都没了
        step0_out = Path(runner.calls[0]["args"][runner.calls[0]["args"].index("-o") + 1])
        workdir = step0_out.parent
        self.assertFalse(workdir.exists())
        self.assertEqual(self.tmp_convert_children(), [])
        # LibreOffice 参数里有 A4 纸张
        lo_args = runner.calls[1]["args"]
        self.assertIn("--headless", lo_args)
        self.assertIn("A4", lo_args[lo_args.index("--convert-to") + 1])

    def test_failure_also_cleans_intermediate_dir(self):
        src = self.make_file("说明.md", b"md")
        runner = FakeRunner(fail_at=1, fail_exc=RuntimeError("boom"))
        res = conv.convert_file(src, "pdf", runner=runner)
        self.assertFalse(res["ok"])
        self.assertTrue(has_chinese(res["error"]))
        self.assertIn("执行失败", res["error"])
        self.assertIsNone(res["out_path"])
        self.assertFalse(src.with_suffix(".pdf").exists())
        step0_out = Path(runner.calls[0]["args"][runner.calls[0]["args"].index("-o") + 1])
        self.assertFalse(step0_out.parent.exists())
        self.assertEqual(self.tmp_convert_children(), [])

    def test_runner_nonzero_returncode_gives_chinese_error(self):
        src = self.make_file("a.heic", b"x")
        runner = FakeRunner(fail_at=0)
        res = conv.convert_file(src, "jpg", runner=runner)
        self.assertFalse(res["ok"])
        self.assertIn("FFmpeg", res["error"])
        self.assertIn("执行失败", res["error"])
        self.assertFalse(src.with_suffix(".jpg").exists())
        self.assertEqual(self.tmp_convert_children(), [])

    def test_output_collision_adds_suffix_and_never_overwrites(self):
        src = self.make_file("笔记.md", b"source-md")
        existing = self.work / "笔记.pdf"
        existing.write_bytes(b"old-pdf")
        existing1 = self.work / "笔记_1.pdf"
        existing1.write_bytes(b"old-pdf-1")
        runner = FakeRunner()
        res = conv.convert_file(src, "pdf", runner=runner)
        self.assertTrue(res["ok"], res)
        out = Path(res["out_path"])
        self.assertEqual(out.name, "笔记_2.pdf")
        self.assertEqual(existing.read_bytes(), b"old-pdf")
        self.assertEqual(existing1.read_bytes(), b"old-pdf-1")
        self.assertTrue(out.exists())
        # 源文件一字节都没变
        self.assertEqual(src.read_bytes(), b"source-md")

        res2 = conv.convert_file(src, "pdf", runner=runner)
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(Path(res2["out_path"]).name, "笔记_3.pdf")

        # --out 指定另一目录时同名文件从干净的名字开始
        out_dir = self.root / "导出"
        res3 = conv.convert_file(src, "pdf", out_dir=out_dir, runner=runner)
        self.assertTrue(res3["ok"], res3)
        self.assertEqual(Path(res3["out_path"]), out_dir / "笔记.pdf")
        self.assertTrue((out_dir / "笔记.pdf").exists())

    def test_missing_readonly_unknown_source_errors_are_chinese(self):
        missing = self.work / "不存在.heic"
        res = conv.convert_file(missing, "jpg", runner=FakeRunner())
        self.assertFalse(res["ok"])
        self.assertIn("源文件不存在", res["error"])
        self.assertTrue(has_chinese(res["error"]))

        res = conv.convert_file(self.work, "jpg", runner=FakeRunner())
        self.assertFalse(res["ok"])
        self.assertIn("不是文件", res["error"])

        src = self.make_file("bad.xyz", b"x")
        res = conv.convert_file(src, "jpg", runner=FakeRunner())
        self.assertFalse(res["ok"])
        self.assertIn("不支持", res["error"])
        self.assertTrue(has_chinese(res["error"]))

        res = conv.convert_file(self.make_file("a.heic"), "xyz", runner=FakeRunner())
        self.assertFalse(res["ok"])
        self.assertIn("不支持", res["error"])

        same = self.make_file("same.jpg", b"jpg")
        res = conv.convert_file(same, "jpg", runner=FakeRunner())
        self.assertFalse(res["ok"])
        self.assertIn("不需要转换", res["error"])

        readonly = self.make_file("只读.heic", b"ro")
        os.chmod(readonly, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        try:
            res = conv.convert_file(readonly, "jpg", runner=FakeRunner())
            self.assertFalse(res["ok"])
            self.assertIn("只读", res["error"])
            self.assertTrue(has_chinese(res["error"]))
            self.assertFalse(readonly.with_suffix(".jpg").exists())
        finally:
            os.chmod(readonly, stat.S_IREAD | stat.S_IWRITE)

    def test_dry_run_creates_no_files_and_calls_no_runner(self):
        src = self.make_file("dry.md", b"md")
        out_dir = self.root / "还没有的目录"
        runner = FakeRunner()
        res = conv.convert_file(src, "pdf", out_dir=out_dir, runner=runner, dry=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["steps"], 2)
        self.assertEqual(runner.calls, [])
        self.assertFalse(out_dir.exists())
        self.assertFalse((self.data / "tmp").exists())
        self.assertFalse(src.with_suffix(".pdf").exists())
        self.assertEqual(src.read_bytes(), b"md")
        self.assertIn("preset", res)
        self.assertTrue(has_chinese(res["preset"]["notes"]))

    def test_missing_engine_returns_chinese_and_no_english_exception(self):
        # 本机真装了 FFmpeg 时这个用例也得成立：把「引擎在不在」固定成没装
        with mock.patch.object(conv, "engine_available", return_value=False):
            self.assertFalse(conv.engine_available("ffmpeg"))
            src = self.make_file("a.heic", b"x")
            res = conv.convert_file(src, "jpg")  # 不注入 runner，走默认引擎检查
            self.assertFalse(res["ok"])
            self.assertIn("没找到 FFmpeg", res["error"])
            self.assertIn("装完请重启 agent router", res["error"])
            self.assertTrue(has_chinese(res["error"]))
            self.assertNotIn("FileNotFoundError", res["error"])
            self.assertNotIn("Errno", res["error"])
            self.assertNotIn("Traceback", res["error"])
            self.assertIn("没找到", conv.missing_engine_message("libreoffice"))
            self.assertIn("LibreOffice", conv.missing_engine_message("libreoffice"))
            self.assertFalse(src.with_suffix(".jpg").exists())

    def test_env_var_engine_path_works(self):
        envs = {
            "ffmpeg": "AGENT_ROUTER_FFMPEG",
            "libreoffice": "AGENT_ROUTER_SOFFICE",
            "pandoc": "AGENT_ROUTER_PANDOC",
            "ghostscript": "AGENT_ROUTER_GS",
        }
        for engine, env_name in envs.items():
            fake_exe = self.root / f"自定义-{engine}"
            fake_exe.write_bytes(b"fake-binary")
            os.environ[env_name] = str(fake_exe)
            try:
                self.assertTrue(conv.engine_available(engine), engine)
                self.assertEqual(conv.find_engine(engine), str(fake_exe))
            finally:
                os.environ.pop(env_name, None)

        # 默认 runner 会拿环境变量指定的路径去起进程（用 mock 拦掉真执行）
        fake_ffmpeg = self.root / "自定义-ffmpeg"
        os.environ["AGENT_ROUTER_FFMPEG"] = str(fake_ffmpeg)
        proc = subprocess.CompletedProcess([str(fake_ffmpeg)], 0, "ok", "")
        with mock.patch("agent_router.convert.subprocess.run", return_value=proc) as run:
            conv.default_runner("ffmpeg", ["-version"])
        self.assertEqual(run.call_args.args[0][0], str(fake_ffmpeg))
        self.assertEqual(run.call_args.kwargs["timeout"], 600)
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_path_is_checked_before_env_and_tools_dir_is_checked_last(self):
        # PATH 优先于环境变量
        env_exe = self.root / "env-ffmpeg"
        env_exe.write_bytes(b"x")
        os.environ["AGENT_ROUTER_FFMPEG"] = str(env_exe)
        with mock.patch(
            "agent_router.convert.shutil.which", side_effect=lambda name: "/from/path/ffmpeg"
        ):
            self.assertEqual(conv.find_engine("ffmpeg"), "/from/path/ffmpeg")
        os.environ.pop("AGENT_ROUTER_FFMPEG", None)

        # PATH 和环境变量都没有时，查 ~/.hermes/tools/ffmpeg-*/ffmpeg
        exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
        tool_dir = self.home / ".hermes" / "tools" / "ffmpeg-9.0.1-test"
        tool_dir.mkdir(parents=True)
        tool_exe = tool_dir / exe_name
        tool_exe.write_bytes(b"x")
        self.assertTrue(conv.engine_available("ffmpeg"))
        self.assertEqual(conv.find_engine("ffmpeg"), str(tool_exe))

    def test_runner_failures_are_wrapped_in_chinese(self):
        src = self.make_file("a.heic", b"x")
        # 假 runner 只收两个参数也能兼容
        def runner_two_args(engine, args):
            out = Path(args[-1])
            out.write_bytes(b"x")
            return 0

        res = conv.convert_file(src, "jpg", runner=runner_two_args)
        self.assertTrue(res["ok"], res)

        runner_timeout = FakeRunner(fail_at=0, fail_exc=subprocess.TimeoutExpired("ffmpeg", 600))
        res = conv.convert_file(src, "jpg", runner=runner_timeout)
        self.assertFalse(res["ok"])
        self.assertIn("超时", res["error"])
        self.assertTrue(has_chinese(res["error"]))

        # 假 runner 没生成文件也要中文报错并清理
        def runner_no_output(engine, args, timeout=600):
            return 0

        res = conv.convert_file(src, "jpg", runner=runner_no_output)
        self.assertFalse(res["ok"])
        self.assertIn("没有生成输出文件", res["error"])
        self.assertEqual(self.tmp_convert_children(), [])

    def test_default_runner_nonzero_and_timeout_give_chinese(self):
        fake_ffmpeg = self.root / "ffmpeg-fake"
        fake_ffmpeg.write_bytes(b"x")
        os.environ["AGENT_ROUTER_FFMPEG"] = str(fake_ffmpeg)

        bad = subprocess.CompletedProcess([str(fake_ffmpeg)], 1, "", "坏掉了")
        with mock.patch("agent_router.convert.subprocess.run", return_value=bad):
            with self.assertRaises(conv.ConvertError) as ctx:
                conv.default_runner("ffmpeg", [])
        self.assertIn("FFmpeg", str(ctx.exception))
        self.assertIn("执行失败", str(ctx.exception))
        self.assertTrue(has_chinese(str(ctx.exception)))

        with mock.patch(
            "agent_router.convert.subprocess.run",
            side_effect=subprocess.TimeoutExpired("ffmpeg", 600),
        ):
            with self.assertRaises(conv.ConvertError) as ctx:
                conv.default_runner("ffmpeg", [])
        self.assertIn("超时", str(ctx.exception))


# ---------------------------------------------------------------------------
# ③ 批量与目录监听
# ---------------------------------------------------------------------------


class BatchAndWatchTest(ConvertTestBase):
    def test_convert_many_bad_file_does_not_affect_others(self):
        good1 = self.make_file("a.heic", b"a")
        good2 = self.make_file("b.heic", b"b")
        missing = self.work / "missing.heic"
        bad_ext = self.make_file("c.xyz", b"c")
        readonly = self.make_file("d.heic", b"d")
        os.chmod(readonly, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        runner = FakeRunner()
        try:
            results = conv.convert_many(
                [good1, missing, bad_ext, readonly, good2], "jpg", runner=runner
            )
        finally:
            os.chmod(readonly, stat.S_IREAD | stat.S_IWRITE)
        self.assertEqual(len(results), 5)
        self.assertTrue(results[0]["ok"], results[0])
        self.assertTrue(results[4]["ok"], results[4])
        for idx in (1, 2, 3):
            self.assertFalse(results[idx]["ok"])
            self.assertTrue(has_chinese(results[idx]["error"]))
        self.assertTrue(good1.with_suffix(".jpg").exists())
        self.assertTrue(good2.with_suffix(".jpg").exists())
        self.assertEqual(len(runner.calls), 2)

    def test_convert_many_engine_failure_continues_to_next(self):
        first = self.make_file("first.heic", b"1")
        second = self.make_file("second.heic", b"2")
        runner = FakeRunner(fail_at=0)
        results = conv.convert_many([first, second], "jpg", runner=runner)
        self.assertEqual(len(results), 2)
        self.assertFalse(results[0]["ok"])
        self.assertTrue(has_chinese(results[0]["error"]))
        self.assertTrue(results[1]["ok"], results[1])
        self.assertTrue(second.with_suffix(".jpg").exists())

    def test_watch_once_converts_new_files_and_records_state(self):
        watch_dir = self.root / "watch"
        watch_dir.mkdir()
        (watch_dir / "a.heic").write_bytes(b"aaa")
        (watch_dir / "b.heic").write_bytes(b"bbb")
        (watch_dir / "empty.heic").write_bytes(b"")  # 空文件跳过
        (watch_dir / "skip.xyz").write_bytes(b"xyz")  # 不支持的格式跳过
        (watch_dir / "already.jpg").write_bytes(b"jpg")  # 目标后缀跳过
        runner = FakeRunner()
        results = conv.watch_dir(watch_dir, "jpg", runner=runner, once=True)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r["ok"] for r in results), results)
        self.assertEqual([Path(r["out_path"]).name for r in results], ["a.jpg", "b.jpg"])
        self.assertEqual(len(runner.calls), 2)
        state_path = watch_dir / ".agent-router-watch.json"
        self.assertTrue(state_path.exists())
        state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertIn("a.heic", state["files"])
        self.assertIn("b.heic", state["files"])
        self.assertEqual(state["files"]["a.heic"]["size"], 3)
        self.assertTrue(state["files"]["a.heic"]["ok"])

        # 再扫一遍不会重复转换
        results2 = conv.watch_dir(watch_dir, "jpg", runner=runner, once=True)
        self.assertEqual(results2, [])
        self.assertEqual(len(runner.calls), 2)

        # 新出现一个文件只转新的那个
        (watch_dir / "c.heic").write_bytes(b"ccc")
        results3 = conv.watch_dir(watch_dir, "jpg", runner=runner, once=True)
        self.assertEqual(len(results3), 1)
        self.assertEqual(Path(results3[0]["out_path"]).name, "c.jpg")
        self.assertEqual(len(runner.calls), 3)

    def test_watch_records_failure_and_does_not_retry_unchanged_file(self):
        watch_dir = self.root / "watch-fail"
        watch_dir.mkdir()
        (watch_dir / "bad.heic").write_bytes(b"bad")
        runner = FakeRunner(fail_at=0)
        results = conv.watch_dir(watch_dir, "jpg", runner=runner, once=True)
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])
        self.assertTrue(has_chinese(results[0]["error"]))
        # 失败也记录进状态，同一个文件没变就不重复折腾
        results2 = conv.watch_dir(watch_dir, "jpg", runner=runner, once=True)
        self.assertEqual(results2, [])
        self.assertEqual(len(runner.calls), 1)

    def test_watch_size_and_mtime_filters(self):
        watch_dir = self.root / "watch-filter"
        watch_dir.mkdir()
        zero = watch_dir / "zero.heic"
        zero.write_bytes(b"")
        normal = watch_dir / "normal.heic"
        normal.write_bytes(b"hello")
        old = 1_600_000_000
        os.utime(normal, (old, old))
        candidates = conv.scan_watch_dir(watch_dir, "jpg", min_size=1)
        self.assertEqual([p.name for p in candidates], ["normal.heic"])
        # 只收最近 10 秒内修改过的文件
        self.assertEqual(conv.scan_watch_dir(watch_dir, "jpg", max_age=10), [])
        # 只收 10 秒以前修改过的文件
        self.assertEqual(
            [p.name for p in conv.scan_watch_dir(watch_dir, "jpg", min_age=10)],
            ["normal.heic"],
        )
        # 文件刚写、还没超过 10 秒，min_age 会跳过
        fresh = watch_dir / "fresh.heic"
        fresh.write_bytes(b"new")
        self.assertEqual(
            [p.name for p in conv.scan_watch_dir(watch_dir, "jpg", min_age=10)],
            ["normal.heic"],
        )

    def test_watch_stop_condition_injection(self):
        watch_dir = self.root / "watch-stop"
        watch_dir.mkdir()
        (watch_dir / "one.heic").write_bytes(b"one")
        runner = FakeRunner()
        checks = {"n": 0}

        def stop_when():
            checks["n"] += 1
            return checks["n"] >= 2

        results = conv.watch_dir(
            watch_dir, "jpg", runner=runner, interval=0.01, stop_when=stop_when
        )
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(len(runner.calls), 1)

    def test_watch_invalid_dir_or_format_raises_chinese(self):
        with self.assertRaises(conv.ConvertError) as ctx:
            conv.watch_dir(self.root / "no-such-dir", "jpg", once=True)
        self.assertIn("监听目录不存在", str(ctx.exception))
        self.assertTrue(has_chinese(str(ctx.exception)))

        watch_dir = self.root / "watch-bad"
        watch_dir.mkdir()
        with self.assertRaises(conv.ConvertError) as ctx:
            conv.watch_dir(watch_dir, "xyz", once=True)
        self.assertIn("不支持", str(ctx.exception))


# ---------------------------------------------------------------------------
# ④ 命令行
# ---------------------------------------------------------------------------


class ConvertCliTest(ConvertTestBase):
    def test_convert_dry_run_cli_prints_plan_without_files(self):
        src = self.make_file("方案.md", b"# title")
        code, out, err = self.run_cli(
            ["convert", str(src), "--to", "pdf", "--dry-run"]
        )
        self.assertEqual(code, 0, err)
        self.assertIn("md → docx → pdf", out)
        self.assertIn("pandoc", out)
        self.assertIn("libreoffice", out)
        self.assertIn("dry-run", out)
        self.assertIn("dry-run：只规划路线，没有生成任何文件", out)
        self.assertTrue(has_chinese(out))
        self.assertFalse(src.with_suffix(".pdf").exists())

    def test_convert_argument_parsing_and_chinese_help(self):
        parser = format_cli.build_parser()
        args = parser.parse_args(
            ["convert", "a.png", "--to", "jpg", "--out", "导出", "--quality", "90", "--dry-run"]
        )
        self.assertEqual(args.command, "convert")
        self.assertEqual(args.file, "a.png")
        self.assertEqual(args.to, "jpg")
        self.assertEqual(args.out, "导出")
        self.assertEqual(args.quality, 90)
        self.assertTrue(args.dry_run)

        wargs = parser.parse_args(["watch", "某个目录", "--to", "pdf", "--out", "out"])
        self.assertEqual(wargs.command, "watch")
        self.assertEqual(wargs.dir, "某个目录")
        self.assertEqual(wargs.to, "pdf")

        code, out, err = self.run_cli(["convert", "--help"])
        self.assertEqual(code, 0, err)
        self.assertIn("用法：", out)
        self.assertIn("目标扩展名", out)
        self.assertIn("--dry-run", out)
        self.assertNotIn("usage:", out)
        self.assertNotIn("show this help message", out)

        code, out, err = self.run_cli(["--help"])
        self.assertEqual(code, 0, err)
        self.assertIn("用法：", out)
        self.assertTrue(has_chinese(out))

        # cli.py 单独当入口也能跑 --help
        out2, err2 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            code2 = format_cli.main(["formats", "--help"])
        self.assertEqual(code2, 0, err2.getvalue())
        self.assertIn("用法：", out2.getvalue())
        self.assertTrue(has_chinese(out2.getvalue()))

    def test_convert_unknown_format_and_missing_args_are_chinese_nonzero(self):
        src = self.make_file("a.png", b"png")
        code, out, err = self.run_cli(["convert", str(src), "--to", "xyz"])
        self.assertNotEqual(code, 0)
        self.assertIn("不支持", err)
        self.assertTrue(has_chinese(err))
        self.assertNotIn("Traceback", err)
        self.assertFalse(out.strip())

        code, out, err = self.run_cli(["convert", str(src)])
        self.assertNotEqual(code, 0)
        self.assertIn("缺少必填参数", err)
        self.assertIn("--to", err)
        self.assertTrue(has_chinese(err))

        code, out, err = self.run_cli(
            ["convert", str(src), "--to", "jpg", "--quality", "999", "--dry-run"]
        )
        self.assertEqual(code, 2)
        self.assertIn("1~100", err)
        self.assertTrue(has_chinese(err))

        code, out, err = self.run_cli(["convert", str(self.work / "没有.png"), "--to", "jpg"])
        self.assertNotEqual(code, 0)
        self.assertIn("源文件不存在", err)
        self.assertTrue(has_chinese(err))

    def test_convert_cli_success_with_fake_engine_env(self):
        # 给 convert_file 注入假 runner，验证 CLI 成功分支
        src = self.make_file("p.heic", b"heic")
        real_convert = conv.convert_file

        def fake_convert(file, dst_ext, out_dir=None, runner=None, dry=False, quality=None):
            return real_convert(
                file, dst_ext, out_dir=out_dir, runner=runner or FakeRunner(), dry=dry, quality=quality
            )

        with mock.patch.object(conv, "convert_file", side_effect=fake_convert):
            code, out, err = self.run_cli(["convert", str(src), "--to", "jpg"])
        self.assertEqual(code, 0, err)
        self.assertIn("已转换", out)
        self.assertIn("heic → jpg", out)
        self.assertIn("用时", out)
        self.assertTrue(src.with_suffix(".jpg").exists())

    def test_formats_command_lists_formats_and_routes(self):
        code, out, err = self.run_cli(["formats"])
        self.assertEqual(code, 0, err)
        for text in ("支持的格式", "图片", "视频", "文档", "heic", "ffmpeg", "pandoc",
                     "libreoffice", "ghostscript", "md → docx → pdf", "最多允许 3 步"):
            self.assertIn(text, out)
        self.assertTrue(has_chinese(out))

        # cli.py 单独入口也能跑 formats
        out2, err2 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            code2 = format_cli.main(["formats"])
        self.assertEqual(code2, 0, err2.getvalue())
        self.assertIn("支持的格式", out2.getvalue())

    def test_watch_cli_once_and_missing_dir(self):
        watch_dir = self.root / "watch-cli"
        watch_dir.mkdir()
        (watch_dir / "x.heic").write_bytes(b"x")
        runner = FakeRunner()
        real_convert = conv.convert_file

        def fake_convert(file, dst_ext, out_dir=None, runner=None, dry=False, quality=None):
            return real_convert(
                file, dst_ext, out_dir=out_dir, runner=runner or FakeRunner(), dry=dry, quality=quality
            )

        with mock.patch.object(conv, "convert_file", side_effect=fake_convert):
            code, out, err = self.run_cli(
                ["watch", str(watch_dir), "--to", "jpg", "--once"]
            )
        self.assertEqual(code, 0, err)
        self.assertIn("已转换", out)
        self.assertIn("监听结束", out)
        self.assertTrue((watch_dir / "x.jpg").exists())
        self.assertTrue((watch_dir / ".agent-router-watch.json").exists())

        code, out, err = self.run_cli(
            ["watch", str(self.root / "没有这个目录"), "--to", "jpg", "--once"]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("监听目录不存在", err)
        self.assertTrue(has_chinese(err))

        code, out, err = self.run_cli(
            ["watch", str(watch_dir), "--to", "xyz", "--once"]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("不支持", err)


if __name__ == "__main__":
    unittest.main()

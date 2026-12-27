"""T28 验收：PDF 编辑模块（pymupdf）与不覆盖/清理/中文报错。

不联网；本机没装 pymupdf 时真实转换用例跳过，缺 pymupdf 的提示用例用打补丁模拟。
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import engines, pdfedit  # noqa: E402

CJK_RE = __import__("re").compile(r"[一-鿿]")


def has_chinese(text: str) -> bool:
    return bool(CJK_RE.search(str(text or "")))


def make_text_pdf(pymupdf, path: Path, sizes=None, texts=None) -> Path:
    sizes = sizes or [(200, 300), (210, 310), (220, 320)]
    doc = pymupdf.open()
    try:
        for idx, (w, h) in enumerate(sizes):
            page = doc.new_page(width=w, height=h)
            line = (texts[idx] if texts and idx < len(texts) else f"Page {idx + 1} sample text")
            page.insert_text((24, 48), line, fontsize=14)
        doc.save(str(path))
    finally:
        doc.close()
    return path


def write_noise_png(path: Path, width: int = 320, height: int = 240) -> Path:
    """用标准库造一张不好压缩的 PNG（随机噪点），用来测试压缩。"""
    raw = bytearray()
    state = 123456789
    for _y in range(height):
        raw.append(0)
        for _x in range(width):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            raw.extend(((state >> 16) & 0xFF, (state >> 8) & 0xFF, state & 0xFF))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 1))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)
    return path


class PdfEditBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pymupdf = engines.load_pymupdf()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.work = self.root / "work"
        self.work.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def require_pymupdf(self):
        if self.pymupdf is None:
            self.skipTest("本机没有 pymupdf，跳过真实 PDF 编辑用例")
        return self.pymupdf

    def make_pdf(self, name="样例.pdf", sizes=None, texts=None) -> Path:
        mod = self.require_pymupdf()
        return make_text_pdf(mod, self.work / name, sizes=sizes, texts=texts)

    def reopen(self, path: Path):
        mod = self.pymupdf
        return mod.open(str(path))


class ParsePagesTest(PdfEditBase):
    def test_parse_pages_valid_forms(self):
        self.require_pymupdf()
        self.assertEqual(pdfedit.parse_pages("1-3,5,8-10", 10), [1, 2, 3, 5, 8, 9, 10])
        self.assertEqual(pdfedit.parse_pages(" 2，4-5 ", 5), [2, 4, 5])
        self.assertEqual(pdfedit.parse_pages("3,1", 3), [3, 1])
        self.assertEqual(pdfedit.parse_pages("1,1,2", 3), [1, 2])
        self.assertEqual(pdfedit.parse_pages(2, 5), [2])
        self.assertEqual(pdfedit.parse_pages(["1", "2-3"], 4), [1, 2, 3])
        self.assertEqual(pdfedit.parse_pages("1", 1), [1])

    def test_parse_pages_errors_are_chinese(self):
        self.require_pymupdf()
        cases = [
            "",
            "   ",
            None,
            "0",
            "6",
            "1-6",
            "4-2",
            "1-",
            "-2",
            "1-2-3",
            "abc",
            "1,x",
            [],
        ]
        for spec in cases:
            with self.subTest(spec=spec):
                with self.assertRaises(pdfedit.PdfEditError) as ctx:
                    pdfedit.parse_pages(spec, 5)
                msg = str(ctx.exception)
                self.assertTrue(has_chinese(msg), msg)
                self.assertIn("页", msg)


class PdfOpsTest(PdfEditBase):
    def test_merge_split_delete_rotate_verify_with_pymupdf(self):
        mod = self.require_pymupdf()
        a = self.make_pdf(
            "报告.pdf",
            sizes=[(200, 300), (210, 310), (220, 320)],
            texts=["第一页", "第二页", "第三页"],
        )
        b = self.make_pdf(
            "附录.pdf", sizes=[(230, 330), (240, 340)], texts=["附一", "附二"]
        )

        # 合并
        merged = self.root / "out" / "合并结果.pdf"
        res = pdfedit.pdf_merge([a, b], merged)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["error"], None)
        self.assertEqual(Path(res["out_path"]), merged)
        self.assertEqual(res["size_before"], a.stat().st_size + b.stat().st_size)
        self.assertGreater(res["size_after"], 0)
        self.assertTrue(merged.exists())
        doc = self.reopen(merged)
        try:
            self.assertEqual(doc.page_count, 5)
            sizes = [
                (round(doc.load_page(i).rect.width, 1), round(doc.load_page(i).rect.height, 1))
                for i in range(5)
            ]
            self.assertEqual(sizes, [(200, 300), (210, 310), (220, 320), (230, 330), (240, 340)])
        finally:
            doc.close()
        # 不覆盖：再合并到同一路径会生成 _1
        res2 = pdfedit.pdf_merge([a], merged)
        self.assertTrue(res2["ok"], res2)
        self.assertNotEqual(Path(res2["out_path"]), merged)
        self.assertTrue(Path(res2["out_path"]).name.endswith("_1.pdf"))
        self.assertTrue(Path(res2["out_path"]).exists())

        # 拆分
        split_dir = self.root / "split"
        sres = pdfedit.pdf_split(a, ["1-2", "3"], split_dir)
        self.assertTrue(sres["ok"], sres)
        names = sorted(Path(p).name for p in sres["out_paths"])
        self.assertEqual(names, ["报告_页1-2.pdf", "报告_页3.pdf"])
        p12 = split_dir / "报告_页1-2.pdf"
        p3 = split_dir / "报告_页3.pdf"
        self.assertEqual(pdfedit.parse_pages("1-2", 3), [1, 2])
        doc = self.reopen(p12)
        try:
            self.assertEqual(doc.page_count, 2)
            self.assertEqual(round(doc.load_page(0).rect.width, 1), 200)
            self.assertEqual(round(doc.load_page(1).rect.width, 1), 210)
        finally:
            doc.close()
        doc = self.reopen(p3)
        try:
            self.assertEqual(doc.page_count, 1)
            self.assertEqual(round(doc.load_page(0).rect.width, 1), 220)
            self.assertEqual(round(doc.load_page(0).rect.height, 1), 320)
        finally:
            doc.close()
        # 分号写法也支持
        sres2 = pdfedit.pdf_split(a, "1;2-3", self.root / "split2")
        self.assertTrue(sres2["ok"], sres2)
        self.assertEqual(len(sres2["out_paths"]), 2)

        # 删页：删第 2 页
        deleted = self.root / "删页.pdf"
        dres = pdfedit.pdf_delete_pages(a, "2", deleted)
        self.assertTrue(dres["ok"], dres)
        doc = self.reopen(deleted)
        try:
            self.assertEqual(doc.page_count, 2)
            widths = [round(doc.load_page(i).rect.width, 1) for i in range(2)]
            self.assertEqual(widths, [200, 220])
        finally:
            doc.close()
        # 不能删光
        bad_del = pdfedit.pdf_delete_pages(a, "1-3", self.root / "删光.pdf")
        self.assertFalse(bad_del["ok"])
        self.assertTrue(has_chinese(bad_del["error"]))
        self.assertIn("保留", bad_del["error"])

        # 旋转：第 1、3 页旋转 90 度
        rotated = self.root / "旋转.pdf"
        rres = pdfedit.pdf_rotate(a, "1,3", 90, rotated)
        self.assertTrue(rres["ok"], rres)
        doc = self.reopen(rotated)
        try:
            self.assertEqual(doc.page_count, 3)
            self.assertEqual(doc.load_page(0).rotation, 90)
            self.assertEqual(doc.load_page(1).rotation, 0)
            self.assertEqual(doc.load_page(2).rotation, 90)
        finally:
            doc.close()
        # 再转 180 度 → 第 1 页累计 270 度
        rotated2 = self.root / "旋转2.pdf"
        rres2 = pdfedit.pdf_rotate(rotated, "1", 180, rotated2)
        self.assertTrue(rres2["ok"], rres2)
        doc = self.reopen(rotated2)
        try:
            self.assertEqual(doc.load_page(0).rotation, 270)
        finally:
            doc.close()
        # 非法角度中文报错
        bad_rot = pdfedit.pdf_rotate(a, "1", 45, self.root / "bad_rot.pdf")
        self.assertFalse(bad_rot["ok"])
        self.assertIn("90、180 或 270", bad_rot["error"])

    def test_source_never_overwritten(self):
        self.require_pymupdf()
        a = self.make_pdf("源文件.pdf")
        before = a.read_bytes()
        res = pdfedit.pdf_delete_pages(a, "2", None)
        self.assertTrue(res["ok"], res)
        self.assertNotEqual(Path(res["out_path"]), a)
        self.assertIn("_删页", Path(res["out_path"]).name)
        self.assertEqual(a.read_bytes(), before)
        # 把输出路径故意指到源文件，也必须改名不覆盖
        res2 = pdfedit.pdf_rotate(a, "1", 90, a)
        self.assertTrue(res2["ok"], res2)
        self.assertNotEqual(Path(res2["out_path"]), a)
        self.assertEqual(a.read_bytes(), before)
        self.assertTrue(Path(res2["out_path"]).exists())


class CompressImageTest(PdfEditBase):
    def test_compress_with_images_becomes_smaller_and_reports_sizes(self):
        mod = self.require_pymupdf()
        img = write_noise_png(self.work / "噪点.png", 420, 320)
        self.assertGreater(img.stat().st_size, 100 * 1024)
        src = self.work / "带图.pdf"
        doc = mod.open()
        try:
            for _ in range(2):
                page = doc.new_page(width=420, height=320)
                page.insert_image(page.rect, filename=str(img))
            doc.save(str(src), garbage=4, deflate=True)
        finally:
            doc.close()
        before = src.stat().st_size

        out = self.work / "压缩后.pdf"
        res = pdfedit.pdf_compress(src, "低", out)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["size_before"], before)
        self.assertGreater(res["size_after"], 0)
        self.assertLess(res["size_after"], before)
        self.assertIn("压缩前", res["message"])
        self.assertIn("压缩后", res["message"])
        self.assertEqual(Path(res["out_path"]), out)
        self.assertTrue(out.exists())
        doc = self.reopen(out)
        try:
            self.assertEqual(doc.page_count, 2)
        finally:
            doc.close()

        # 质量参数也接受 高/中/低，非法值中文报错
        res_mid = pdfedit.pdf_compress(src, "中", self.work / "压缩中.pdf")
        self.assertTrue(res_mid["ok"], res_mid)
        bad = pdfedit.pdf_compress(src, "超级", self.work / "压缩坏.pdf")
        self.assertFalse(bad["ok"])
        self.assertTrue(has_chinese(bad["error"]))
        self.assertIn("高、中、低", bad["error"])


class ImagesPdfTest(PdfEditBase):
    def test_pdf_to_images_count_png_and_dpi_size_diff(self):
        mod = self.require_pymupdf()
        src = self.make_pdf(
            "三页.pdf",
            sizes=[(144, 144), (216, 144), (288, 144)],
            texts=["一", "二", "三"],
        )
        d72 = self.root / "dpi72"
        res72 = pdfedit.pdf_to_images(src, dpi=72, fmt="png", out_dir=d72)
        self.assertTrue(res72["ok"], res72)
        self.assertEqual(len(res72["out_paths"]), 3)
        for p in res72["out_paths"]:
            path = Path(p)
            self.assertTrue(path.exists())
            self.assertGreater(path.stat().st_size, 0)
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        pix72 = mod.Pixmap(res72["out_paths"][0])
        self.assertEqual((pix72.width, pix72.height), (144, 144))

        d150 = self.root / "dpi150"
        res150 = pdfedit.pdf_to_images(src, dpi=150, fmt="png", out_dir=d150)
        self.assertTrue(res150["ok"], res150)
        pix150 = mod.Pixmap(res150["out_paths"][0])
        self.assertGreater(pix150.width, pix72.width)
        self.assertAlmostEqual(pix150.width / pix72.width, 150 / 72, delta=0.05)

        # 只转第 1、3 页
        d_sel = self.root / "选中页"
        res_sel = pdfedit.pdf_to_images(src, dpi=72, pages="1,3", fmt="jpg", out_dir=d_sel)
        self.assertTrue(res_sel["ok"], res_sel)
        self.assertEqual(len(res_sel["out_paths"]), 2)
        for p in res_sel["out_paths"]:
            path = Path(p)
            self.assertEqual(path.suffix, ".jpg")
            self.assertGreater(path.stat().st_size, 0)

    def test_images_to_pdf_page_count(self):
        mod = self.require_pymupdf()
        p1 = write_noise_png(self.work / "图1.png", 120, 80)
        p2 = write_noise_png(self.work / "图2.png", 200, 100)
        out = self.root / "图片合成.pdf"
        res = pdfedit.images_to_pdf([p1, p2], out)
        self.assertTrue(res["ok"], res)
        self.assertEqual(Path(res["out_path"]), out)
        self.assertEqual(res["page_count"], 2)
        self.assertEqual(res["size_before"], p1.stat().st_size + p2.stat().st_size)
        doc = self.reopen(out)
        try:
            self.assertEqual(doc.page_count, 2)
            w1 = doc.load_page(0).rect.width
            w2 = doc.load_page(1).rect.width
            self.assertAlmostEqual(w1, 120 * 72 / 96, delta=1.0)
            self.assertAlmostEqual(w2, 200 * 72 / 96, delta=1.0)
        finally:
            doc.close()


class PdfMiscTest(PdfEditBase):
    def test_pdf_watermark_chinese_no_error_and_font_missing_skips(self):
        self.require_pymupdf()
        src = self.make_pdf("水印.pdf")
        out = self.root / "带水印.pdf"
        res = pdfedit.pdf_watermark(src, "内部资料 请勿外传", out)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["error"], None)
        self.assertTrue(out.exists())
        self.assertGreater(out.stat().st_size, 0)
        self.assertTrue(has_chinese(res.get("message") or "已加水印"))
        doc = self.reopen(out)
        try:
            self.assertEqual(doc.page_count, 3)
        finally:
            doc.close()

        # 模拟找不到系统中文字体：跳过加水印并给中文提示，不报错
        out2 = self.root / "跳过了水印.pdf"
        with mock.patch.object(pdfedit, "find_cjk_font", return_value=""):
            res2 = pdfedit.pdf_watermark(src, "内部资料", out2)
        self.assertTrue(res2["ok"], res2)
        self.assertFalse(res2.get("watermark"))
        self.assertIn("跳过", res2["message"])
        self.assertIn("字体", res2["message"])
        self.assertTrue(has_chinese(res2["message"]))
        self.assertTrue(out2.exists())
        self.assertGreater(out2.stat().st_size, 0)

    def test_pdf_encrypt_and_decrypt(self):
        mod = self.require_pymupdf()
        src = self.make_pdf("机密.pdf")
        enc = self.root / "加密.pdf"
        res = pdfedit.pdf_encrypt(src, "abc123", enc)
        self.assertTrue(res["ok"], res)
        self.assertTrue(enc.exists())
        doc = mod.open(str(enc))
        try:
            self.assertTrue(doc.needs_pass)
            self.assertFalse(doc.authenticate("wrong"))
            self.assertTrue(doc.authenticate("abc123"))
            self.assertEqual(doc.page_count, 3)
        finally:
            doc.close()

        bad = pdfedit.pdf_decrypt(enc, "wrong", self.root / "去不掉.pdf")
        self.assertFalse(bad["ok"])
        self.assertIn("密码不对", bad["error"])
        self.assertFalse((self.root / "去不掉.pdf").exists())

        dec = self.root / "去密码.pdf"
        res2 = pdfedit.pdf_decrypt(enc, "abc123", dec)
        self.assertTrue(res2["ok"], res2)
        doc = mod.open(str(dec))
        try:
            self.assertFalse(doc.needs_pass)
            self.assertEqual(doc.page_count, 3)
        finally:
            doc.close()

        empty = pdfedit.pdf_encrypt(src, "", self.root / "空密码.pdf")
        self.assertFalse(empty["ok"])
        self.assertIn("密码不能为空", empty["error"])

    def test_pdf_to_docx_real_or_fallback(self):
        mod = self.require_pymupdf()
        src = self.make_pdf(
            "文档.pdf",
            texts=["Hello world paragraph one", "Second page text", "Third page text"],
        )
        if pdfedit._import_pdf2docx() is not None:
            out = self.root / "文档.docx"
            res = pdfedit.pdf_to_docx(src, out)
            self.assertTrue(res["ok"], res)
            self.assertEqual(Path(res["out_path"]), out)
            self.assertEqual(out.read_bytes()[:2], b"PK")
            with zipfile.ZipFile(out) as zf:
                names = zf.namelist()
                self.assertIn("word/document.xml", names)
                xml = zf.read("word/document.xml").decode("utf-8", "replace")
                self.assertGreaterEqual(xml.count("<w:p"), 1)
        else:
            # 没装 pdf2docx 时自动退化 txt
            out = self.root / "文档.txt"
            res = pdfedit.pdf_to_docx(src, self.root / "文档.docx")
            self.assertTrue(res["ok"], res)
            self.assertEqual(Path(res["out_path"]).suffix, ".txt")
            self.assertIn("没装 pdf2docx", res["note"])
            self.assertIn("pip install pdf2docx", res["note"])
            self.assertTrue(out.exists())

        # 强制走退化路径
        out_txt = self.root / "退化.docx"
        with mock.patch.object(pdfedit, "_import_pdf2docx", return_value=None):
            res_fb = pdfedit.pdf_to_docx(src, out_txt)
        self.assertTrue(res_fb["ok"], res_fb)
        self.assertEqual(res_fb["format"], "txt")
        self.assertIn("没装 pdf2docx，先给文本版", res_fb["note"])
        self.assertIn("pip install pdf2docx", res_fb["note"])
        txt_path = Path(res_fb["out_path"])
        self.assertEqual(txt_path.suffix, ".txt")
        self.assertTrue(txt_path.exists())
        self.assertIn("Hello world paragraph one", txt_path.read_text(encoding="utf-8"))

    def test_doc_to_pdf_reuses_convert_engine_with_fake_runner(self):
        md = self.work / "说明.md"
        md.write_text("# 标题\n\n正文内容\n", encoding="utf-8")
        calls = []

        def fake_runner(engine, args, timeout=600):
            calls.append({"engine": engine, "args": list(args)})
            if engine == "pandoc":
                out = Path(args[args.index("-o") + 1])
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"fake-docx")
            elif engine == "libreoffice":
                outdir = Path(args[args.index("--outdir") + 1])
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / f"{Path(args[-1]).stem}.pdf").write_bytes(b"%PDF-1.4 fake")
            else:
                return subprocess.CompletedProcess([engine] + args, 1, "", "意外引擎")
            return subprocess.CompletedProcess([engine] + args, 0, "", "")

        out = self.root / "说明.pdf"
        res = pdfedit.doc_to_pdf(md, out=out, runner=fake_runner)
        self.assertTrue(res["ok"], res)
        self.assertTrue(out.exists())
        self.assertGreater(out.stat().st_size, 0)
        engines_used = [c["engine"] for c in calls]
        self.assertIn("libreoffice", engines_used)
        self.assertEqual(res["size_before"], md.stat().st_size)

    def test_missing_pymupdf_all_operations_chinese_hint(self):
        src = self.work / "x.pdf"
        src.write_bytes(b"not pdf")
        with mock.patch.object(pdfedit, "_load_pymupdf", return_value=None):
            with self.assertRaises(pdfedit.PdfEditError) as ctx:
                pdfedit.parse_pages("1-2", 3)
            self.assertEqual(str(ctx.exception), pdfedit.PYMUPDF_MISSING)

            operations = [
                ("合并", lambda: pdfedit.pdf_merge([src], self.root / "m.pdf")),
                ("拆分", lambda: pdfedit.pdf_split(src, "1", self.root)),
                ("删页", lambda: pdfedit.pdf_delete_pages(src, "1", self.root / "d.pdf")),
                ("旋转", lambda: pdfedit.pdf_rotate(src, "1", 90, self.root / "r.pdf")),
                ("压缩", lambda: pdfedit.pdf_compress(src, "中", self.root / "c.pdf")),
                ("转图片", lambda: pdfedit.pdf_to_images(src, out_dir=self.root)),
                ("图片转PDF", lambda: pdfedit.images_to_pdf([src], self.root / "i.pdf")),
                ("水印", lambda: pdfedit.pdf_watermark(src, "水印", self.root / "w.pdf")),
                ("加密", lambda: pdfedit.pdf_encrypt(src, "p", self.root / "e.pdf")),
                ("去密码", lambda: pdfedit.pdf_decrypt(src, "p", self.root / "u.pdf")),
                ("转Word", lambda: pdfedit.pdf_to_docx(src, self.root / "x.docx")),
            ]
            for label, fn in operations:
                with self.subTest(op=label):
                    res = fn()
                    self.assertFalse(res["ok"])
                    self.assertEqual(res["error"], pdfedit.PYMUPDF_MISSING)
                    self.assertEqual(res["out_path"], None)
                    self.assertEqual(res["out_paths"], [])
                    self.assertTrue(has_chinese(res["error"]))


if __name__ == "__main__":
    unittest.main()

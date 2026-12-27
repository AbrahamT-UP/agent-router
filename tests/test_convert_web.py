"""T28 验收：转换接口（/api/convert、任务轮询、白名单、限制）与前端 JS 语法。"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import engines, web  # noqa: E402

CJK_RE = __import__("re").compile(r"[一-鿿]")


def has_chinese(text: str) -> bool:
    return bool(CJK_RE.search(str(text or "")))


def make_text_pdf(pymupdf, path: Path, pages: int = 3) -> Path:
    doc = pymupdf.open()
    try:
        for idx in range(pages):
            page = doc.new_page(width=200 + idx * 10, height=300 + idx * 10)
            page.insert_text((24, 48), f"Page {idx + 1} text", fontsize=14)
        doc.save(str(path))
    finally:
        doc.close()
    return path


class ConvertWebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.root = Path(cls.tmp.name)
        cls.data = cls.root / "data"
        cls.work = cls.root / "work"
        cls.out = cls.root / "out"
        cls.outside = cls.root / "outside"
        for d in (cls.data, cls.work, cls.out, cls.outside):
            d.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.data)
        cfg = {
            "dirs": {
                "work_dir": str(cls.work),
                "allowed_dirs": [str(cls.work), str(cls.out)],
            }
        }
        (cls.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False), encoding="utf-8"
        )
        engines.clear_engine_cache()
        cls.server = web.create_server("127.0.0.1", 0)
        cls.host, cls.port = cls.server.server_address[0], cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        cls.thread.start()
        cls.pymupdf = engines.load_pymupdf()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        if cls._old_env is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = cls._old_env
        engines.clear_engine_cache()
        cls.tmp.cleanup()

    def _request(self, method: str, path: str, payload=None, timeout: float = 10):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            headers = {}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            data = None
            if raw:
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    data = None
            return resp.status, data, raw
        finally:
            conn.close()

    def _wait_job(self, job_id: str, timeout: float = 20.0) -> dict:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            status, data, _raw = self._request("GET", f"/api/convert/jobs/{job_id}")
            self.assertEqual(status, 200, data)
            last = data
            label = (data or {}).get("状态") or (data or {}).get("status_label")
            if label in ("完成", "失败"):
                return data
            time.sleep(0.05)
        self.fail(f"转换任务超时未完成：{last}")

    def require_pymupdf(self):
        if self.pymupdf is None:
            self.skipTest("本机没有 pymupdf，跳过真实转换接口用例")
        return self.pymupdf

    def make_pdf(self, name="测试.pdf", pages=3) -> Path:
        mod = self.require_pymupdf()
        return make_text_pdf(mod, self.work / name, pages=pages)

    # ---- ① 格式与预设 ----

    def test_formats_endpoint_lists_formats_categories_presets_and_ops(self):
        status, data, _raw = self._request("GET", "/api/convert/formats")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertIn("formats", data)
        self.assertIn("categories", data)
        labels = [c["label"] for c in data["categories"]]
        self.assertIn("PDF", labels)
        self.assertIn("图片", labels)
        self.assertIn("presets", data)
        self.assertIn("pdf", data["presets"])
        self.assertIn("pdf->png", data["presets"])
        ops = [o["id"] for o in data["ops"]]
        for op in (
            "convert",
            "merge",
            "split",
            "delete_pages",
            "rotate",
            "compress",
            "pdf_to_docx",
            "images_to_pdf",
        ):
            self.assertIn(op, ops)
        self.assertIn("png", data["targets"]["pdf"])
        self.assertIn("docx", data["targets"]["pdf"])
        self.assertIn("pdf", data["targets"]["docx"])
        self.assertEqual(data["limits"]["max_files"], 50)
        self.assertEqual(data["limits"]["max_file_bytes"], 2 * 1024 * 1024 * 1024)
        for item in data["ops"]:
            self.assertTrue(has_chinese(item["label"]))

    # ---- ② 成功任务：提交 → 轮询 → 输出存在 ----

    def test_post_convert_job_runs_and_polls_to_done(self):
        pdf = self.make_pdf("三页.pdf", pages=3)
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {
                "files": [str(pdf)],
                "to": "png",
                "preset": {"dpi": 72},
                "out_dir": str(self.out),
                "op": "convert",
            },
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertTrue(data["job_id"])
        job_id = data["job_id"]
        job = self._wait_job(job_id)
        self.assertEqual(job["状态"], "完成")
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["进度"], 100)
        self.assertIsInstance(job["用时"], (int, float))
        results = job["结果列表"]
        self.assertEqual(job["results"], results)
        self.assertEqual(len(results), 1)
        item = results[0]
        self.assertTrue(item["ok"], item)
        self.assertTrue(item["out_path"])
        out_path = Path(item["out_path"])
        self.assertTrue(out_path.exists())
        self.assertGreater(out_path.stat().st_size, 0)
        self.assertGreater(item["size_after"], 0)
        # 历史记录接口能看到这个任务
        status, hist, _raw = self._request("GET", "/api/convert/jobs")
        self.assertEqual(status, 200)
        self.assertTrue(hist["ok"])
        self.assertLessEqual(len(hist["jobs"]), 20)
        self.assertIn(job_id, [j.get("job_id") for j in hist["jobs"]])

    def test_pdf_ops_via_api_split_delete_rotate(self):
        self.require_pymupdf()
        mod = self.pymupdf
        pdf = self.make_pdf("操作.pdf", pages=3)

        # 拆分
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {
                "files": [str(pdf)],
                "op": "split",
                "pages": "1-2;3",
                "out_dir": str(self.out),
            },
        )
        self.assertEqual(status, 200, data)
        job = self._wait_job(data["job_id"])
        self.assertEqual(job["状态"], "完成", job)
        self.assertEqual(len(job["结果列表"]), 2)
        for item in job["结果列表"]:
            self.assertTrue(item["ok"], item)
            self.assertTrue(Path(item["out_path"]).exists())

        # 删页
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {
                "files": [str(pdf)],
                "op": "delete_pages",
                "pages": "2",
                "out_dir": str(self.out),
            },
        )
        self.assertEqual(status, 200, data)
        job = self._wait_job(data["job_id"])
        self.assertEqual(job["状态"], "完成", job)
        out_path = Path(job["结果列表"][0]["out_path"])
        doc = mod.open(str(out_path))
        try:
            self.assertEqual(doc.page_count, 2)
        finally:
            doc.close()

        # 旋转
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {
                "files": [str(pdf)],
                "op": "rotate",
                "pages": "1",
                "angle": 90,
                "out_dir": str(self.out),
            },
        )
        self.assertEqual(status, 200, data)
        job = self._wait_job(data["job_id"])
        self.assertEqual(job["状态"], "完成", job)
        out_path = Path(job["结果列表"][0]["out_path"])
        doc = mod.open(str(out_path))
        try:
            self.assertEqual(doc.load_page(0).rotation, 90)
        finally:
            doc.close()

    # ---- ③ 失败任务：状态 失败 + 中文原因 ----

    def test_failed_job_status_is_failed_with_chinese_reason(self):
        bad = self.work / "坏文件.pdf"
        bad.write_bytes(b"this is not a real pdf")
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {
                "files": [str(bad)],
                "op": "compress",
                "out_dir": str(self.out),
            },
        )
        self.assertEqual(status, 200, data)
        job = self._wait_job(data["job_id"])
        self.assertEqual(job["状态"], "失败")
        self.assertEqual(job["status"], "failed")
        self.assertIn(job["状态"], ("失败",))
        self.assertTrue(job["error"])
        self.assertTrue(has_chinese(job["error"]))
        self.assertEqual(len(job["结果列表"]), 1)
        self.assertFalse(job["结果列表"][0]["ok"])
        self.assertTrue(has_chinese(job["结果列表"][0]["error"]))
        self.assertIsNone(job["结果列表"][0]["out_path"])

    # ---- ④ 白名单越权 403 ----

    def test_whitelist_violation_returns_403_chinese(self):
        outside_pdf = self.outside / "越权.pdf"
        outside_pdf.write_bytes(b"%PDF-1.4")
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {
                "files": [str(outside_pdf)],
                "to": "png",
                "op": "convert",
            },
        )
        self.assertEqual(status, 403, data)
        self.assertTrue(has_chinese(data["error"]))
        self.assertIn("允许", data["error"])

        good_pdf = self.make_pdf("正常.pdf")
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {
                "files": [str(good_pdf)],
                "to": "png",
                "op": "convert",
                "out_dir": str(self.outside),
            },
        )
        self.assertEqual(status, 403, data)
        self.assertTrue(has_chinese(data["error"]))

        # 带 .. 的路径同样按白名单拒绝
        sneaky = str(self.work / ".." / "outside" / "越权.pdf")
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {"files": [sneaky], "to": "png", "op": "convert"},
        )
        self.assertEqual(status, 403, data)
        self.assertTrue(has_chinese(data["error"]))

    # ---- ⑤ 数量与大小上限 ----

    def test_more_than_50_files_rejected_in_chinese(self):
        files = [str(self.work / "a.pdf")] * 51
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {"files": files, "to": "png", "op": "convert"},
        )
        self.assertEqual(status, 400, data)
        self.assertIn("50", data["error"])
        self.assertTrue(has_chinese(data["error"]))

    def test_single_file_over_size_limit_rejected(self):
        big = self.work / "大文件.pdf"
        big.write_bytes(b"%PDF-1.4" + b"x" * 64)
        with mock.patch.object(web, "MAX_CONVERT_FILE_BYTES", 16):
            status, data, _raw = self._request(
                "POST",
                "/api/convert",
                {"files": [str(big)], "op": "compress"},
            )
        self.assertEqual(status, 413, data)
        self.assertTrue(has_chinese(data["error"]))
        self.assertIn("上限", data["error"])

    def test_missing_params_cannot_create_job(self):
        status, data, _raw = self._request(
            "POST", "/api/convert", {"files": [], "to": "png", "op": "convert"}
        )
        self.assertEqual(status, 400, data)
        self.assertTrue(has_chinese(data["error"]))

        pdf = self.make_pdf("参数.pdf")
        status, data, _raw = self._request(
            "POST",
            "/api/convert",
            {"files": [str(pdf)], "op": "convert", "to": "不存在的格式"},
        )
        self.assertEqual(status, 400, data)
        self.assertTrue(has_chinese(data["error"]))

    def test_drag_upload_fallback_endpoint(self):
        """浏览器拖拽拿不到绝对路径时，先上传到临时目录再走同一套转换任务。"""
        mod = self.require_pymupdf()
        pdf_path = self.work / "拖拽源.pdf"
        make_text_pdf(mod, pdf_path, pages=1)
        raw = pdf_path.read_bytes()
        boundary = "----T28BoundaryTest"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="拖拽源.pdf"\r\n'
            f"Content-Type: application/pdf\r\n\r\n"
        ).encode("utf-8") + raw + f"\r\n--{boundary}--\r\n".encode("utf-8")
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request(
                "POST",
                "/api/convert/upload",
                body=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200, data)
        finally:
            conn.close()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["files"]), 1)
        uploaded = data["files"][0]
        self.assertTrue(Path(uploaded).is_file())
        self.assertTrue(Path(data["default_out_dir"]).is_dir())
        status, job_start, _raw = self._request(
            "POST",
            "/api/convert",
            {
                "files": [uploaded],
                "to": "png",
                "op": "convert",
                "preset": {"dpi": 72},
                "out_dir": data["default_out_dir"],
            },
        )
        self.assertEqual(status, 200, job_start)
        job = self._wait_job(job_start["job_id"])
        self.assertEqual(job["状态"], "完成", job)
        self.assertTrue(job["结果列表"][0]["ok"])
        self.assertTrue(Path(job["结果列表"][0]["out_path"]).exists())

    # ---- ⑥ 界面元素与 JS 语法 ----

    def test_ui_has_convert_panel_ctx_menu_and_chinese_status(self):
        html = (web.WEB_DIR / "index.html").read_text(encoding="utf-8")
        js = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        css = (web.WEB_DIR / "style.css").read_text(encoding="utf-8")
        self.assertIn('data-view="convert"', html)
        self.assertIn("转换 / 压缩 / 拆页", html)
        self.assertIn("convertModal", html)
        self.assertIn("打开所在文件夹", js)
        self.assertIn("fileCtxMenu", html)
        self.assertIn("最近转换记录", html)
        self.assertIn("/api/convert", js)
        self.assertIn("排队", js)
        self.assertIn("处理中", js)
        self.assertIn("完成", js)
        self.assertIn("失败", js)
        self.assertIn("openConvertForDrop", js)
        self.assertIn('.workspace[data-view="convert"]', css)
        self.assertIn("convert-panel", css)

    def test_inline_js_check_script_outputs_js_ok(self):
        if not shutil.which("node"):
            self.skipTest("没有 Node.js，跳过 JS 语法检查")
        repo_root = Path(__file__).resolve().parents[1]
        script = repo_root / "scripts" / "check_inline_js.py"
        self.assertTrue(script.exists())
        proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("JS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()

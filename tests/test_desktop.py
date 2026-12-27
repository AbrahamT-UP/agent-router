"""T19a 验收：文件树、安全读文件、预览、Markdown 安全渲染、浏览器页签与设计模式。"""

from __future__ import annotations

import gc
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import config as cfgmod, db, files, web  # noqa: E402


def has_chinese(text: str) -> bool:
    return bool(re.search(r"[一-鿿]", str(text or "")))


class DesktopFilesTest(unittest.TestCase):
    """覆盖 ①~⑦、⑨、⑩：文件接口、越权防护、Markdown、设计模式脚本与中文报错。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.root = Path(cls.tmp.name)
        cls.ar_home = cls.root / "ar_home"
        cls.home = cls.root / "user_home"
        cls.allowed = cls.root / "allowed"
        cls.extra = cls.root / "extra_allowed"
        cls.outside = cls.root / "outside"
        cls.project_dir = cls.root / "session_project"
        for d in (cls.ar_home, cls.home, cls.allowed, cls.extra, cls.outside, cls.project_dir):
            d.mkdir(parents=True, exist_ok=True)

        os.environ["AGENT_ROUTER_HOME"] = str(cls.ar_home)
        cfg = cfgmod.load_config()
        cfg["dirs"]["work_dir"] = str(cls.allowed)
        cfg["dirs"]["allowed_dirs"] = [str(cls.extra)]
        cfgmod.save_config(cfg)

        # 文件树内容：两个目录 + 若干文件 + 应跳过的忽略目录
        (cls.allowed / "zeta_dir").mkdir()
        (cls.allowed / "alpha_dir").mkdir()
        (cls.allowed / "a.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
        (cls.allowed / "b.txt").write_text("simple text\n", encoding="utf-8")
        (cls.allowed / "big.txt").write_bytes(b"a" * (files.MAX_TEXT_BYTES + 100))
        (cls.allowed / "code.py").write_text(
            "# 注释\nimport os\n\ndef run():\n    return \"ok\"\n", encoding="utf-8"
        )
        (cls.allowed / "note.md").write_text(
            "# 标题一\n\n"
            "- 列表甲\n"
            "- 列表乙\n\n"
            "**粗体** 和 *斜体*，还有 `行内代码`。\n\n"
            "```python\n"
            "print(\"<script>\")\n"
            "```\n\n"
            "| 名称 | 值 |\n"
            "| --- | --- |\n"
            "| 甲 | 1 |\n\n"
            "> 引用一段话\n\n"
            "---\n\n"
            "[正常链接](https://example.com)\n"
            "[危险链接](javascript:alert(1))\n\n"
            "<script>alert(1)</script>\n"
            "<img src=x onerror=alert(1)>\n",
            encoding="utf-8",
        )
        (cls.allowed / "中文名.txt").write_text("中文内容\n第二行\n", encoding="utf-8")
        (cls.allowed / "中文.md").write_text("# 中文\n\n- 条目\n", encoding="utf-8")
        cls.png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
        (cls.allowed / "图 片.png").write_bytes(cls.png_bytes)
        cls.pdf_bytes = b"%PDF-1.4\n%fake pdf\n"
        (cls.allowed / "文档.pdf").write_bytes(cls.pdf_bytes)
        (cls.allowed / "unknown.bin").write_bytes(b"\x00\x01\x02\x03")
        for ignored in (".git", "node_modules", "__pycache__", "dist", "build", ".venv"):
            d = cls.allowed / ignored
            d.mkdir()
            (d / "hidden.txt").write_text("不该出现", encoding="utf-8")
        (cls.allowed / "中文目录").mkdir()
        (cls.extra / "extra.txt").write_text("额外允许目录\n", encoding="utf-8")
        (cls.outside / "secret.txt").write_text("外面的秘密", encoding="utf-8")

        cls.db_path = cls.root / "test.db"
        conn = db.connect(cls.db_path)
        try:
            cls.session_id = db.create_session(conn, "桌面测试会话")
            (cls.project_dir / "proj.txt").write_text("会话项目文件\n", encoding="utf-8")
            db.create_task(
                conn,
                "测试任务",
                session_id=cls.session_id,
                workdir=str(cls.project_dir),
                base_dir=str(cls.project_dir),
            )
        finally:
            conn.close()

        cls.server = web.create_server("127.0.0.1", 0, db_path=cls.db_path)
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
        os.environ.pop("AGENT_ROUTER_HOME", None)
        gc.collect()
        cls.tmp.cleanup()

    def _request(self, path: str, method: str = "GET"):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request(method, path)
            resp = conn.getresponse()
            raw = resp.read()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, headers, raw
        finally:
            conn.close()

    def _json(self, path: str):
        status, headers, raw = self._request(path)
        self.assertIn("application/json", headers.get("content-type", ""))
        return status, json.loads(raw.decode("utf-8"))

    def _preview(self, path: Path | str, session_id: str = ""):
        url = "/api/files/preview?path=" + quote(str(path), safe="")
        if session_id:
            url += "&session_id=" + quote(session_id, safe="")
        return self._json(url)

    # ---- ① 文件树排序、跳过忽略目录、中文文件名 ----

    def test_01_tree_sorting_skip_ignored_and_chinese_names(self):
        status, data = self._json("/api/files/tree?dir=" + quote(str(self.allowed), safe=""))
        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))
        entries = data["entries"]
        names = [e["name"] for e in entries]

        # 跳过忽略目录
        for ignored in (".git", "node_modules", "__pycache__", "dist", "build", ".venv"):
            self.assertNotIn(ignored, names)
        # 中文文件名与中文目录名原样返回
        self.assertIn("中文名.txt", names)
        self.assertIn("中文.md", names)
        self.assertIn("中文目录", names)
        self.assertIn("图 片.png", names)
        # 目录在前，再按名字（字典/拼音）排序
        types = [e["type"] for e in entries]
        first_file = types.index("file")
        self.assertTrue(all(t == "dir" for t in types[:first_file]))
        self.assertTrue(all(t == "file" for t in types[first_file:]))
        dir_names = [e["name"] for e in entries if e["type"] == "dir"]
        self.assertEqual(dir_names[:2], ["alpha_dir", "zeta_dir"])
        self.assertEqual(dir_names[-1], "中文目录")
        file_names = [e["name"] for e in entries if e["type"] == "file"]
        self.assertLess(file_names.index("a.py"), file_names.index("b.txt"))
        self.assertLess(file_names.index("b.txt"), file_names.index("code.py"))

        # 每项带 name/type/size/mtime/previewable
        by_name = {e["name"]: e for e in entries}
        for key in ("name", "type", "size", "mtime", "previewable"):
            self.assertIn(key, by_name["a.py"])
        self.assertTrue(by_name["a.py"]["previewable"])
        self.assertTrue(by_name["图 片.png"]["previewable"])
        self.assertTrue(by_name["note.md"]["previewable"])
        self.assertTrue(by_name["文档.pdf"]["previewable"])
        self.assertFalse(by_name["unknown.bin"]["previewable"])
        self.assertFalse(by_name["alpha_dir"]["previewable"])
        self.assertTrue(has_chinese(data.get("message", "")))

    # ---- ② 目录不存在中文报错 ----

    def test_02_missing_directory_chinese_error(self):
        missing = self.allowed / "不存在的目录"
        status, data = self._json("/api/files/tree?dir=" + quote(str(missing), safe=""))
        self.assertEqual(status, 404)
        self.assertTrue(has_chinese(data.get("error", "")))
        self.assertIn("目录", data.get("error", ""))

        status, data = self._json("/api/files/tree")
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(data.get("error", "")))

    # ---- ③ 预览类型判断和截断标记 ----

    def test_03_preview_kinds_and_truncation(self):
        status, data = self._preview(self.allowed / "图 片.png")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "image")
        self.assertIn("/api/files/raw?path=", data["url"])
        self.assertEqual(data["size"], len(self.png_bytes))

        status, data = self._preview(self.allowed / "文档.pdf")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "pdf")
        self.assertIn("/api/files/raw?path=", data["url"])

        status, data = self._preview(self.allowed / "note.md")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "markdown")
        self.assertIn("html", data)
        self.assertFalse(data["truncated"])

        status, data = self._preview(self.allowed / "code.py")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "text")
        self.assertIn("def run", data["content"])
        self.assertFalse(data["truncated"])

        status, data = self._preview(self.allowed / "big.txt")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "text")
        self.assertTrue(data["truncated"])
        self.assertGreater(data["size"], files.MAX_TEXT_BYTES)
        self.assertLessEqual(len(data["content"]), files.MAX_TEXT_BYTES)

        status, data = self._preview(self.allowed / "unknown.bin")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "other")

        # 纯函数类型判断
        self.assertEqual(files.preview_kind("a.png"), "image")
        self.assertEqual(files.preview_kind("a.md"), "markdown")
        self.assertEqual(files.preview_kind("a.pdf"), "pdf")
        self.assertEqual(files.preview_kind("a.py"), "text")
        self.assertEqual(files.preview_kind("a.bin"), "other")

        # 预览不存在的文件 / 目录都给中文错误
        status, err = self._preview(self.allowed / "missing.txt")
        self.assertEqual(status, 404)
        self.assertTrue(has_chinese(err.get("error", "")))
        status, err = self._preview(self.allowed)
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(err.get("error", "")))

        # 配置里登记的额外允许目录也能预览
        status, data = self._preview(self.extra / "extra.txt")
        self.assertEqual(status, 200)
        self.assertIn("额外允许目录", data["content"])

    # ---- ④ 越权：.. 穿越、白名单外、/etc/passwd、符号链接、会话项目目录 ----

    def test_04_access_control(self):
        # .. 穿越
        traverse = str(self.allowed / ".." / "outside" / "secret.txt")
        for endpoint in ("preview", "raw"):
            status, data = self._json(
                f"/api/files/{endpoint}?path=" + quote(traverse, safe="")
            )
            self.assertEqual(status, 403, endpoint)
            self.assertTrue(has_chinese(data.get("error", "")))
        status, data = self._json(
            "/api/files/tree?dir=" + quote(str(self.allowed / ".." / "outside"), safe="")
        )
        self.assertEqual(status, 403)
        self.assertTrue(has_chinese(data.get("error", "")))

        # 白名单外的绝对路径
        outside = str(self.outside / "secret.txt")
        for endpoint in ("preview", "raw"):
            status, data = self._json(
                f"/api/files/{endpoint}?path=" + quote(outside, safe="")
            )
            self.assertEqual(status, 403, endpoint)
            self.assertTrue(has_chinese(data.get("error", "")))

        # POSIX 下 /etc/passwd 必须 403；Windows 用白名单外绝对路径再验一次
        forbidden = "/etc/passwd" if os.name != "nt" else str(Path(self.root.anchor) / "Windows" / "win.ini")
        for endpoint in ("preview", "raw"):
            status, data = self._json(
                f"/api/files/{endpoint}?path=" + quote(forbidden, safe="")
            )
            self.assertEqual(status, 403, endpoint)
            self.assertTrue(has_chinese(data.get("error", "")))

        # 符号链接指向允许目录之外
        link = self.allowed / "escape_link.txt"
        try:
            if link.exists() or link.is_symlink():
                link.unlink()
            os.symlink(str(self.outside / "secret.txt"), str(link))
        except (OSError, NotImplementedError):
            link = None
        if link is not None:
            for endpoint in ("preview", "raw"):
                status, data = self._json(
                    f"/api/files/{endpoint}?path=" + quote(str(link), safe="")
                )
                self.assertEqual(status, 403, endpoint)
                self.assertTrue(has_chinese(data.get("error", "")))
            # 文件树也不应该把逃逸的符号链接列出来
            _status, tree = self._json(
                "/api/files/tree?dir=" + quote(str(self.allowed), safe="")
            )
            self.assertNotIn("escape_link.txt", [e["name"] for e in tree["entries"]])

        # 当前会话的项目目录：不带 session_id 拒绝，带上就允许
        proj_file = str(self.project_dir / "proj.txt")
        status, data = self._json("/api/files/preview?path=" + quote(proj_file, safe=""))
        self.assertEqual(status, 403)
        self.assertTrue(has_chinese(data.get("error", "")))
        status, data = self._preview(proj_file, session_id=self.session_id)
        self.assertEqual(status, 200)
        self.assertIn("会话项目文件", data.get("content", ""))
        status, data = self._json(
            "/api/files/tree?dir=" + quote(str(self.project_dir), safe="")
            + "&session_id=" + quote(self.session_id, safe="")
        )
        self.assertEqual(status, 200)
        self.assertIn("proj.txt", [e["name"] for e in data["entries"]])

        # 非法 session_id 也是中文错误
        status, data = self._json(
            "/api/files/tree?dir=" + quote(str(self.allowed), safe="") + "&session_id=bad/id"
        )
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(data.get("error", "")))

    # ---- ⑤ /api/files/raw 的 Content-Type、inline 头、中文名不乱码 ----

    def test_05_raw_headers_and_chinese_filename(self):
        name = "中文名.txt"
        status, headers, body = self._request(
            "/api/files/raw?path=" + quote(str(self.allowed / name), safe="")
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, (self.allowed / name).read_bytes())
        self.assertIn("text/plain", headers.get("content-type", ""))
        disposition = headers.get("content-disposition", "")
        self.assertTrue(disposition.startswith("inline"), disposition)
        self.assertIn("filename*=UTF-8''", disposition)
        self.assertIn(quote(name, safe=""), disposition)
        self.assertIn("inline", disposition.lower())

        status, headers, body = self._request(
            "/api/files/raw?path=" + quote(str(self.allowed / "图 片.png"), safe="")
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type", ""), "image/png")
        self.assertEqual(body, self.png_bytes)
        self.assertTrue(headers.get("content-disposition", "").startswith("inline"))

        status, headers, body = self._request(
            "/api/files/raw?path=" + quote(str(self.allowed / "文档.pdf"), safe="")
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type", ""), "application/pdf")
        self.assertEqual(body, self.pdf_bytes)
        self.assertTrue(headers.get("content-disposition", "").startswith("inline"))

        # 不存在 / 越权也给中文错误
        status, data = self._json(
            "/api/files/raw?path=" + quote(str(self.allowed / "missing.png"), safe="")
        )
        self.assertEqual(status, 404)
        self.assertTrue(has_chinese(data.get("error", "")))
        status, data = self._json(
            "/api/files/raw?path=" + quote(str(self.outside / "secret.txt"), safe="")
        )
        self.assertEqual(status, 403)
        self.assertTrue(has_chinese(data.get("error", "")))

    # ---- ⑥ Markdown 渲染：结构齐全 + XSS 转义 + 链接 rel=noopener ----

    def test_06_markdown_rendering_is_escaped(self):
        status, data = self._preview(self.allowed / "note.md")
        self.assertEqual(status, 200)
        rendered = data["html"]
        self.assertIn("<h1>标题一</h1>", rendered)
        self.assertIn("<ul><li>列表甲</li><li>列表乙</li></ul>", rendered)
        self.assertIn("<strong>粗体</strong>", rendered)
        self.assertIn("<em>斜体</em>", rendered)
        self.assertIn("<code>行内代码</code>", rendered)
        self.assertIn('<pre class="md-code"', rendered)
        self.assertIn("<table><thead><tr><th>名称</th><th>值</th></tr></thead>", rendered)
        self.assertIn("<td>甲</td>", rendered)
        self.assertIn("<blockquote>", rendered)
        self.assertIn("<hr>", rendered)
        # 链接统一 target=_blank + rel=noopener；javascript: 链接不生成 href
        self.assertIn('href="https://example.com"', rendered)
        self.assertIn('target="_blank" rel="noopener"', rendered)
        self.assertNotIn("javascript:alert", rendered)
        # 原文件里的 HTML 必须转义成文本
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", rendered)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", rendered)
        self.assertNotIn("<script>alert(1)", rendered)
        self.assertNotIn("<img src=x", rendered)
        # 代码块里的尖括号也转义
        self.assertIn("print(&quot;&lt;script&gt;&quot;)", rendered)

        # 纯函数直接测试
        out = files.render_markdown(
            "# 标题\n\n<script>alert(1)</script>\n\n[链接](https://example.com)\n\n"
            "<img src=x onerror=alert(1)>"
        )
        self.assertTrue(out.startswith("<h1>标题</h1>"))
        self.assertIn('rel="noopener"', out)
        self.assertNotIn("<script>", out)
        self.assertNotIn("<img", out)

    # ---- ⑦ text 预览有行号的结构（接口 / 纯函数级） ----

    def test_07_text_preview_line_numbers_structure(self):
        status, data = self._preview(self.allowed / "code.py")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "text")
        lines = data.get("lines")
        self.assertIsInstance(lines, list)
        self.assertGreaterEqual(len(lines), 3)
        self.assertEqual(lines[0], {"no": 1, "text": "# 注释"})
        self.assertEqual([item["no"] for item in lines], list(range(1, len(lines) + 1)))
        self.assertEqual(lines[1]["text"], "import os")
        self.assertIn("def run():", [item["text"] for item in lines])

        numbered = files.numbered_lines("甲\n乙\n")
        self.assertEqual(numbered, [{"no": 1, "text": "甲"}, {"no": 2, "text": "乙"}])
        self.assertEqual(files.numbered_lines(""), [])

        # 前端文本预览用带行号的 DOM 结构渲染
        script = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn("code-line", script)
        self.assertIn("code-no", script)
        self.assertIn("文件太大，只显示前 200KB", script)

    # ---- ⑨ 设计模式注入脚本存在且只注入一次 ----

    def test_09_design_mode_injection_script(self):
        script = files.build_design_injection(False)
        self.assertTrue(script)
        self.assertEqual(files.build_design_injection(True), "")
        self.assertEqual(script, files.design_mode_script())
        for token in (
            "__agentRouterDesignMode",
            "__ar-design-overlay",
            "Escape",
            "preventDefault",
            "stopPropagation",
            "getComputedStyle",
            "outerHTML",
            "postMessage",
            "mousemove",
            "click",
            "background-color",
            "font-size",
            "border-radius",
            "padding",
            "margin",
            "display",
            "position",
            "×",
        ):
            self.assertIn(token, script, token)
        # 脚本自带防重复注入守卫
        self.assertIn("if (window.__agentRouterDesignMode) { return false; }", script)
        self.assertIn('if (document.getElementById("__ar-design-overlay")) { return false; }', script)

        status, data = self._json("/api/files/design-script")
        self.assertEqual(status, 200)
        self.assertEqual(data.get("script"), script)
        self.assertTrue(has_chinese(data.get("message", "")))

        app_js = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn("browserInjectDesignScriptOnce", app_js)
        self.assertIn("__agentRouterDesignMode", app_js)
        self.assertIn("__ar-design-overlay", app_js)
        self.assertIn("agent-router-design-select", app_js)
        self.assertIn("复制给智能体", (web.WEB_DIR / "index.html").read_text(encoding="utf-8"))

    # ---- ⑩ 接口错误全部中文 ----

    def test_10_api_errors_are_chinese(self):
        error_urls = [
            "/api/files/tree",
            "/api/files/tree?dir=" + quote(str(self.allowed / "没有这个目录"), safe=""),
            "/api/files/preview",
            "/api/files/preview?path=" + quote(str(self.allowed / "没有这个文件.txt"), safe=""),
            "/api/files/preview?path=" + quote(str(self.allowed), safe=""),
            "/api/files/preview?path=" + quote(str(self.outside / "secret.txt"), safe=""),
            "/api/files/raw",
            "/api/files/raw?path=" + quote(str(self.allowed / "没有这个文件.bin"), safe=""),
            "/api/files/raw?path=" + quote(str(self.outside / "secret.txt"), safe=""),
            "/api/files/raw?path=" + quote(str(self.allowed / ".." / "outside" / "secret.txt"), safe=""),
            "/api/files/tree?dir=" + quote(str(self.allowed), safe="") + "&session_id=bad/id",
        ]
        for url in error_urls:
            with self.subTest(url=url):
                status, data = self._json(url)
                self.assertGreaterEqual(status, 400)
                message = data.get("error", "")
                self.assertTrue(message, f"{url} 没有返回错误文案")
                self.assertTrue(has_chinese(message), f"{url} 报错不是中文：{message}")


class DesktopUITest(unittest.TestCase):
    """⑧ 界面元素检查：工作区 / 浏览器页签、设计模式按钮与窄屏样式。"""

    def test_index_has_workspace_browser_and_design_ids(self):
        html = (web.WEB_DIR / "index.html").read_text(encoding="utf-8")
        required_ids = (
            "filesOpenBtn",
            "browserOpenBtn",
            "panel-files",
            "filesBackBtn",
            "fileTree",
            "fileTreeDir",
            "fileTreeRefreshBtn",
            "fileTabs",
            "filePreview",
            "fileOpenBrowserBtn",
            "panel-browser",
            "browserBackBtn",
            "browserUrlInput",
            "browserNavBackBtn",
            "browserNavForwardBtn",
            "browserNavReloadBtn",
            "browserExternalBtn",
            "browserFrame",
            "browserDesignBtn",
            "browserHint",
            "designPanel",
            "designSelector",
            "designHtml",
            "designStyles",
            "designCopyBtn",
        )
        for element_id in required_ids:
            self.assertRegex(
                html,
                r'id="' + re.escape(element_id) + r'"',
                f"index.html 缺少 id={element_id}",
            )
        for keyword in ("工作区", "浏览器", "设计模式", "复制给智能体", "文件树", "刷新", "后退", "前进", "在外层浏览器打开"):
            self.assertIn(keyword, html)
        self.assertIn('data-view="files"', html)
        self.assertIn('data-view="browser"', html)
        self.assertIn("跨域页面读不到样式，要抓请打开本地文件或本地起服务的页面", html)

    def test_styles_and_js_have_narrow_layout_and_safe_dom(self):
        css = (web.WEB_DIR / "style.css").read_text(encoding="utf-8")
        self.assertIn('@media (max-width:420px)', css)
        self.assertIn('.workspace[data-view="files"]', css)
        self.assertIn('.workspace[data-view="browser"]', css)
        self.assertIn(".files-main", css)
        self.assertIn(".browser-main", css)
        self.assertIn(".design-panel", css)

        js = (web.WEB_DIR / "app.js").read_text(encoding="utf-8")
        # 动态内容一律走 DOM / textContent；Markdown 用 DOMParser 逐节点插入
        self.assertNotIn("innerHTML", js)
        self.assertIn("DOMParser", js)
        for token in (
            "文件太大，只显示前 200KB",
            "跨域页面读不到样式，要抓请打开本地文件或本地起服务的页面",
            "选中元素的 HTML、样式和文件路径放进输入框",
            "tok-kw",
            "tok-str",
            "tok-com",
        ):
            self.assertIn(token, js)


if __name__ == "__main__":
    unittest.main()

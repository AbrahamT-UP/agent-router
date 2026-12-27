"""T5 验收：网页界面服务、健康检查、静态资源、路径穿越防护、JS 语法。"""

from __future__ import annotations

import http.client
import json
import re
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import __version__, web  # noqa: E402


class WebUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 端口 0 让系统随机分配，不占固定端口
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

    def _request(self, path: str, method: str = "GET"):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            conn.request(method, path)
            resp = conn.getresponse()
            body = resp.read()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, headers, body
        finally:
            conn.close()

    # ---- 页面 ----

    def test_index_returns_200_with_chinese_keywords_and_viewport(self):
        status, headers, body = self._request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        html = body.decode("utf-8")

        for keyword in ("会话", "聊天", "任务", "新建", "改名", "删除", "发送", "附件", "输入消息"):
            self.assertIn(keyword, html)

        self.assertRegex(html, r'<meta[^>]+name=["\']viewport["\']')
        self.assertIn('name="viewport"', html)
        self.assertIn("/style.css", html)
        self.assertIn("/app.js", html)

    def test_static_css_and_js_served(self):
        status, headers, body = self._request("/style.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", headers.get("content-type", ""))
        css = body.decode("utf-8")
        self.assertIn("PingFang SC", css)
        self.assertIn("Microsoft YaHei", css)
        # 窄屏（<760px）自动单栏切换
        self.assertIn("@media (max-width:759px)", css)
        self.assertIn("data-view", css)

        status, headers, body = self._request("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("content-type", ""))
        self.assertTrue(body.decode("utf-8").strip())

    def test_ui_has_no_private_content(self):
        forbidden = (
            "微信",
            "kidchat",
            "tank",
            "尺子",
            "/Users/xiangshang",
            "口令",
            "8787",
            "192.168.",
        )
        files = [p for p in web.WEB_DIR.rglob("*") if p.is_file()]
        self.assertTrue(files)
        for path in files:
            text = path.read_text(encoding="utf-8").lower()
            for token in forbidden:
                self.assertNotIn(token, text, f"{path.name} 含有不允许的内容：{token}")

    # ---- 健康检查 ----

    def test_api_health(self):
        status, headers, body = self._request("/api/health")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("content-type", ""))
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data, {"ok": True, "version": __version__})

    def test_api_health_head_has_no_body(self):
        status, headers, body = self._request("/api/health", method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertGreater(int(headers.get("content-length", "0")), 0)

    # ---- 路径穿越 ----

    def test_path_traversal_rejected(self):
        attempts = [
            "/../src/agent_router/web.py",
            "/%2e%2e/src/agent_router/web.py",
            "/..%2f..%2fpyproject.toml",
            "/%2e%2e%2f%2e%2e%2fconfig.py",
            "/style.css/../../web.py",
            "/..\\src\\agent_router\\web.py",
            "/%00",
            "/api/../src/agent_router/web.py",
        ]
        for path in attempts:
            with self.subTest(path=path):
                status, _headers, body = self._request(path)
                self.assertIn(status, (400, 403, 404))
                text = body.decode("utf-8", "replace")
                self.assertNotIn("ThreadingHTTPServer", text)
                self.assertNotIn("def create_server", text)
                self.assertNotIn("[project]", text)

    def test_unknown_path_returns_404(self):
        status, _headers, _body = self._request("/not-found-page.html")
        self.assertEqual(status, 404)

    # ---- JS 语法 ----

    def test_js_syntax_with_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有找到 Node.js，跳过 node --check")
        app_js = web.WEB_DIR / "app.js"
        proc = subprocess.run(
            [node, "--check", str(app_js)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()

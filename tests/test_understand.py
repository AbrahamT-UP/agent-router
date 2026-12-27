"""T23 验收：「看懂它」纯静态分析（Electron 按钮 → IPC → 写文件链、接口、授权、中文文件名、坏 JS）。"""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import web  # noqa: E402

CJK_RE = re.compile(r"[一-鿿]")


def has_chinese(text: str) -> bool:
    return bool(CJK_RE.search(str(text or "")))


def line_no_of(text: str, needle: str) -> int:
    for idx, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return idx
    raise AssertionError(f"样例里找不到 {needle!r}")


MAIN_JS = """const { app, BrowserWindow, ipcMain } = require('electron');
const fs = require('fs');
const path = require('path');
ipcMain.on('save', (event, data) => {
  fs.writeFileSync(path.join(__dirname, 'out.txt'), data);
});
app.whenReady().then(() => new BrowserWindow({ webPreferences: { preload: path.join(__dirname, 'preload.js') } }));
"""

PRELOAD_JS = """const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('demoApi', {
  save: (text) => ipcRenderer.send('save', text)
});
"""

INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>样例应用</title></head>
<body>
<button id="btn">保存</button>
<script src="renderer.js"></script>
</body>
</html>
"""

RENDERER_JS = """const btn = document.getElementById('btn');
btn.addEventListener('click', () => {
  ipcRenderer.send('save', 'hi');
});
"""


class UnderstandApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.root = Path(cls.tmp.name)
        cls.data = cls.root / "data"
        cls.data.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.data)
        (cls.data / "config.json").write_text(
            json.dumps({"dirs": {"work_dir": str(cls.root / "work")}}), encoding="utf-8"
        )
        # 现造一个最小 Electron 样例（只放在临时目录，不往仓库塞大文件）
        cls.electron = cls.root / "样例 Electron 应用"
        cls.electron.mkdir()
        (cls.electron / "package.json").write_text(
            json.dumps(
                {
                    "name": "demo-electron",
                    "version": "1.0.0",
                    "main": "main.js",
                    "dependencies": {"electron": "^30.0.0"},
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        (cls.electron / "main.js").write_text(MAIN_JS, encoding="utf-8")
        (cls.electron / "preload.js").write_text(PRELOAD_JS, encoding="utf-8")
        (cls.electron / "index.html").write_text(INDEX_HTML, encoding="utf-8")
        (cls.electron / "renderer.js").write_text(RENDERER_JS, encoding="utf-8")

        # 普通网页目录（没有 package.json，用来触发 inferred 规则）
        cls.web_dir = cls.root / "plain-web"
        cls.web_dir.mkdir()
        (cls.web_dir / "index.html").write_text(
            "<!doctype html><html><body><h1>普通网页</h1></body></html>\n",
            encoding="utf-8",
        )
        (cls.web_dir / "app.js").write_text(
            "document.title = '普通网页';\n", encoding="utf-8"
        )

        # 文件名带中文 + 渲染进程直接写文件
        cls.cn_dir = cls.root / "中文目录"
        cls.cn_dir.mkdir()
        (cls.cn_dir / "页面.html").write_text(
            "<button id=\"go\">导出</button>\n<script src=\"中文脚本.js\"></script>\n",
            encoding="utf-8",
        )
        (cls.cn_dir / "中文脚本.js").write_text(
            "const go = document.getElementById('go');\n"
            "go.addEventListener('click', () => {\n"
            "  fs.writeFileSync('结果.txt', 'ok');\n"
            "});\n",
            encoding="utf-8",
        )

        # 坏 JS：括号不配对，不能崩
        cls.bad_dir = cls.root / "bad-js"
        cls.bad_dir.mkdir()
        (cls.bad_dir / "index.html").write_text(
            "<button id=\"btn\">坏按钮</button>\n<script src=\"renderer.js\"></script>\n",
            encoding="utf-8",
        )
        (cls.bad_dir / "renderer.js").write_text(
            "const btn = document.getElementById('btn');\n"
            "btn.addEventListener('click', () => {\n"
            "  ipcRenderer.send('save', 'hi');\n",
            encoding="utf-8",
        )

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
        if cls._old_env is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = cls._old_env
        cls.tmp.cleanup()

    def _request(self, method: str, path: str, payload=None, timeout: float = 20):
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

    def _run(self, target: str, authorized=True):
        payload = {"target": target}
        if authorized is not None:
            payload["authorized"] = authorized
        return self._request("POST", "/api/understand/run", payload)

    # ---- 1. 核心验收：按钮 → IPC → 主进程写文件，带出处和行号 ----

    def test_electron_click_chain_reaches_write_file_with_sources(self):
        status, data, raw = self._run(str(self.electron))
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"])
        report = data["report"]
        self.assertEqual(data["id"], report["id"])
        self.assertTrue(report["summary"])
        self.assertTrue(has_chinese(report["summary"]))
        self.assertEqual(report["framework"], "Electron 应用")
        self.assertGreater(report["stats"]["evidence"], 0)

        renderer_send_line = line_no_of(RENDERER_JS, "ipcRenderer.send")
        main_handler_line = line_no_of(MAIN_JS, "ipcMain.on('save'")
        main_write_line = line_no_of(MAIN_JS, "writeFileSync")

        items = report["items"]
        chain_items = [
            it for it in items
            if it.get("kind") == "evidence" and it.get("chain")
            and any("保存" in step for step in it["chain"])
            and any("renderer.js" in step for step in it["chain"])
            and any("main.js" in step for step in it["chain"])
        ]
        self.assertTrue(chain_items, f"没找到按钮到写文件的链：{items}")
        item = chain_items[0]
        joined = "\n".join(item["chain"])
        # 链里必须同时出现按钮、renderer.js 行号和 main.js 写文件那一行行号
        self.assertIn("保存", joined)
        self.assertIn(f"renderer.js 第 {renderer_send_line} 行", joined)
        self.assertIn(f"main.js 第 {main_handler_line} 行", joined)
        self.assertIn(f"main.js 第 {main_write_line} 行", joined)
        self.assertIn("out.txt", joined)
        self.assertIn("writeFileSync", joined)
        # source 对得上：指向 main.js 写文件那一行，原文 snippet 也包含该行
        src = item["source"]
        self.assertEqual(src["file"], "main.js")
        self.assertEqual(src["line"], main_write_line)
        self.assertIn("writeFileSync", src["snippet"])
        self.assertIn("out.txt", src["snippet"])
        # 报告里也单独有写文件证据
        write_items = [
            it for it in items
            if it.get("kind") == "evidence" and it.get("source")
            and it["source"].get("file") == "main.js"
            and it["source"].get("line") == main_write_line
        ]
        self.assertTrue(write_items)

        # 顶层结构化信息：页面、IPC 通道、读写路径、项目信息、依赖
        self.assertTrue(any(p["file"] == "index.html" for p in report["pages"]))
        channel_names = [c["channel"] for c in report["ipc_channels"]]
        self.assertIn("save", channel_names)
        self.assertIn("electron@^30.0.0", report["dependencies"])
        self.assertTrue(any(p["path"].endswith("out.txt") and p["op"] == "write"
                            for p in report["local_paths"]))
        self.assertTrue(any("preload" in it["title"] for it in items))
        self.assertTrue(any("contextBridge" in it["title"] for it in items))

    # ---- 2. unknown / inferred 规则 ----

    def test_unknown_and_inferred_items_are_produced(self):
        # Electron 样例：没找到注册表/自启动 → unknown
        status, data, _raw = self._run(str(self.electron))
        self.assertEqual(status, 200)
        unknown = [it for it in data["report"]["items"] if it["kind"] == "unknown"]
        self.assertTrue(unknown)
        self.assertTrue(any("注册表" in it["title"] or "开机自启" in it["title"] for it in unknown))

        # 普通网页目录：没有 package.json → inferred 规则
        status, data, raw = self._run(str(self.web_dir))
        self.assertEqual(status, 200, raw)
        report = data["report"]
        inferred = [it for it in report["items"] if it["kind"] == "inferred"]
        self.assertTrue(inferred, report["items"])
        self.assertTrue(any("推断" in it["title"] for it in inferred))
        self.assertTrue(all(it.get("detail") for it in inferred))
        self.assertEqual(report["framework"], "网页")

    # ---- 3. 授权门禁 ----

    def test_run_requires_authorized_true(self):
        for auth in (False, None, "true"):
            status, data, raw = self._run(str(self.electron), authorized=auth)
            self.assertEqual(status, 400, raw)
            self.assertIn("需要先勾选授权确认", data["error"])
            self.assertTrue(has_chinese(data["error"]))
            self.assertNotIn("Traceback", raw.decode("utf-8", errors="replace"))

    # ---- 4. GET 列表 / 单个 ----

    def test_get_report_and_list(self):
        status, data, raw = self._run(str(self.electron))
        self.assertEqual(status, 200, raw)
        report_id = data["id"]

        status, got, raw = self._request("GET", f"/api/understand/{report_id}")
        self.assertEqual(status, 200, raw)
        self.assertTrue(got["ok"])
        self.assertEqual(got["report"]["id"], report_id)
        self.assertEqual(got["report"]["target"], str(self.electron))

        status, listing, raw = self._request("GET", "/api/understand")
        self.assertEqual(status, 200, raw)
        self.assertTrue(listing["ok"])
        self.assertTrue(listing["items"])
        entry = next((it for it in listing["items"] if it["id"] == report_id), None)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["target"], str(self.electron))
        self.assertTrue(entry["created_at"])
        self.assertTrue(entry.get("摘要"))
        self.assertTrue(has_chinese(entry["摘要"]))

        status, missing, raw = self._request("GET", "/api/understand/un_missing_id")
        self.assertEqual(status, 404)
        self.assertIn("不存在", missing["error"])

    # ---- 5. 中文文件名 + 渲染进程直接写文件链 ----

    def test_chinese_filenames_and_direct_write_chain(self):
        status, data, raw = self._run(str(self.cn_dir))
        self.assertEqual(status, 200, raw)
        self.assertTrue(data["ok"])
        report = data["report"]
        self.assertTrue(any(p["file"] == "页面.html" for p in report["pages"]))
        items = report["items"]
        chain_items = [
            it for it in items
            if it.get("kind") == "evidence" and it.get("chain")
            and any("导出" in step for step in it["chain"])
            and any("中文脚本.js" in step for step in it["chain"])
        ]
        self.assertTrue(chain_items, items)
        joined = "\n".join(chain_items[0]["chain"])
        self.assertIn("结果.txt", joined)
        self.assertIn("writeFileSync", joined)
        self.assertEqual(chain_items[0]["source"]["file"], "中文脚本.js")
        self.assertNotIn("Traceback", raw.decode("utf-8", errors="replace"))

    # ---- 6. 坏 JS 不炸，给中文提示 ----

    def test_bad_js_does_not_crash_and_gives_chinese_hint(self):
        status, data, raw = self._run(str(self.bad_dir))
        text = raw.decode("utf-8", errors="replace")
        self.assertNotIn("Traceback", text)
        self.assertIn(status, (200, 400), text)
        if status == 200:
            self.assertTrue(data["ok"])
            items = data["report"]["items"]
            self.assertTrue(
                any(it["kind"] == "unknown" and ("语法" in it["title"] or "括号" in it["title"])
                    for it in items),
                items,
            )
            self.assertTrue(all(has_chinese(it["title"]) for it in items))
        else:
            self.assertTrue(has_chinese(data["error"]))

    # ---- 7. exe/apk 本轮提示 + 不存在路径 ----

    def test_exe_apk_and_missing_target_errors_are_chinese(self):
        exe = self.root / "demo.exe"
        exe.write_bytes(b"MZ")
        status, data, raw = self._run(str(exe))
        self.assertEqual(status, 400, raw)
        self.assertIn("这一版先支持 Electron 目录和网页，exe/apk 下一轮", data["error"])
        apk = self.root / "demo.apk"
        apk.write_bytes(b"PK")
        status, data, _raw = self._run(str(apk))
        self.assertEqual(status, 400)
        self.assertIn("exe/apk 下一轮", data["error"])

        status, data, _raw = self._run(str(self.root / "不存在目录"))
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(data["error"]))
        self.assertIn("找不到", data["error"])

        status, data, _raw = self._request(
            "POST", "/api/understand/run", {"target": "", "authorized": True}
        )
        self.assertEqual(status, 400)
        self.assertTrue(has_chinese(data["error"]))

    # ---- 8. 单个文件目标 ----

    def test_single_js_file_target(self):
        single = self.root / "single.js"
        single.write_text(
            "const fs = require('fs');\n"
            "fs.writeFileSync('单独输出.txt', 'x');\n",
            encoding="utf-8",
        )
        status, data, raw = self._run(str(single))
        self.assertEqual(status, 200, raw)
        report = data["report"]
        self.assertEqual(report["target_kind"], "single_file")
        self.assertTrue(any("单独输出.txt" in it["title"] for it in report["items"]))

    # ---- T36：contextBridge + 箭头函数 + 跨行 handler + invoke/handle ----

    def _make_app(self, name: str, files: dict[str, str]) -> Path:
        folder = self.root / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "package.json").write_text(
            json.dumps(
                {
                    "name": name,
                    "version": "1.0.0",
                    "main": "main.js",
                    "dependencies": {"electron": "^30.0.0"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        for rel, text in files.items():
            (folder / rel).write_text(text, encoding="utf-8")
        return folder

    def test_context_bridge_exposed_method_chain(self):
        html = (
            "<!doctype html>\n"
            "<html lang=\"zh-CN\">\n"
            "<head><meta charset=\"utf-8\"><title>记事本</title></head>\n"
            "<body>\n"
            "  <textarea id=\"note\"></textarea>\n"
            "  <button id=\"saveBtn\">保存</button>\n"
            "  <script src=\"renderer.js\"></script>\n"
            "</body>\n"
            "</html>\n"
        )
        renderer = (
            "const btn = document.getElementById('saveBtn');\n"
            "btn.addEventListener('click', () => { window.api.save(document.getElementById('note').value); });\n"
        )
        preload = (
            "const { contextBridge, ipcRenderer } = require('electron');\n"
            "contextBridge.exposeInMainWorld('api', { save: (t) => ipcRenderer.send('save-note', t) });\n"
        )
        main = (
            "const { app, ipcMain } = require('electron');\n"
            "const fs = require('fs');\n"
            "const path = require('path');\n"
            "const os = require('os');\n"
            "\n"
            "ipcMain.on('save-note', (event, text) => { fs.writeFileSync(path.join(app.getPath('userData'), 'notes.txt'), text, 'utf-8'); });\n"
        )
        app_dir = self._make_app(
            "t36-bridge",
            {"index.html": html, "renderer.js": renderer, "preload.js": preload, "main.js": main},
        )
        status, data, raw = self._run(str(app_dir))
        self.assertEqual(status, 200, raw)
        report = data["report"]
        candidates = [
            it for it in report["items"]
            if it.get("chain")
            and any("saveBtn" in step for step in it["chain"])
            and any("save-note" in step for step in it["chain"])
            and any("notes.txt" in step for step in it["chain"])
        ]
        self.assertTrue(candidates, f"没找到 contextBridge 链：{report['items']}")
        item = candidates[0]
        joined = " → ".join(item["chain"])
        self.assertIn("saveBtn", joined)
        self.assertIn("index.html:6", joined)
        self.assertIn("renderer.js:2", joined)
        self.assertIn("preload.js:2", joined)
        self.assertIn("main.js:6", joined)
        self.assertIn("save-note", joined)
        self.assertIn("notes.txt", joined)
        self.assertEqual(item["source"]["file"], "index.html")
        self.assertEqual(item["source"]["line"], 6)
        self.assertEqual(len(report["chains"]), len([c for c in report["chains"] if c.get("chain")]))
        self.assertTrue(any("save-note" in " ".join(c["chain"]) for c in report["chains"]))

    def test_ipc_renderer_invoke_and_ipc_main_handle_chain(self):
        html = (
            "<!doctype html>\n"
            "<html><body>\n"
            "<button id=\"loadBtn\">加载</button>\n"
            "<script src=\"renderer.js\"></script>\n"
            "</body></html>\n"
        )
        renderer = (
            "const b = document.getElementById('loadBtn');\n"
            "b.addEventListener('click', () => {\n"
            "  window.api.load('q')\n"
            "    .then((x) => console.log(x));\n"
            "});\n"
        )
        preload = (
            "const { contextBridge, ipcRenderer } = require('electron');\n"
            "contextBridge.exposeInMainWorld('api', {\n"
            "  load: async (q) => ipcRenderer.invoke('load-data', q)\n"
            "});\n"
        )
        main = (
            "const { ipcMain } = require('electron');\n"
            "const fs = require('fs');\n"
            "const path = require('path');\n"
            "ipcMain.handle('load-data', async (event, q) => {\n"
            "  const out = path.join(__dirname, 'cache.json');\n"
            "  fs.writeFileSync(out, JSON.stringify({ q }));\n"
            "  return out;\n"
            "});\n"
        )
        app_dir = self._make_app(
            "t36-invoke",
            {"index.html": html, "renderer.js": renderer, "preload.js": preload, "main.js": main},
        )
        status, data, raw = self._run(str(app_dir))
        self.assertEqual(status, 200, raw)
        report = data["report"]
        candidates = [
            it for it in report["items"]
            if it.get("chain")
            and any("loadBtn" in step for step in it["chain"])
            and any("load-data" in step for step in it["chain"])
            and any("cache.json" in step for step in it["chain"])
        ]
        self.assertTrue(candidates, f"没找到 invoke/handle 链：{report['items']}")
        joined = " → ".join(candidates[0]["chain"])
        self.assertIn("loadBtn", joined)
        self.assertIn("renderer.js:3", joined)
        self.assertIn("preload.js:3", joined)
        self.assertIn("main.js:6", joined)
        self.assertIn("load-data", joined)
        self.assertIn("cache.json", joined)
        self.assertEqual(candidates[0]["source"]["file"], "index.html")
        self.assertEqual(candidates[0]["source"]["line"], 3)

    def test_direct_ipc_renderer_send_in_click_handler_chain(self):
        html = (
            "<!doctype html>\n"
            "<html><body>\n"
            "<button id=\"sendBtn\">直接发送</button>\n"
            "<script src=\"renderer.js\"></script>\n"
            "</body></html>\n"
        )
        renderer = (
            "const s = document.getElementById('sendBtn');\n"
            "s.addEventListener('click', function () {\n"
            "  ipcRenderer.send('direct-chan', 'hi');\n"
            "});\n"
        )
        main = (
            "const { ipcMain } = require('electron');\n"
            "const fs = require('fs');\n"
            "ipcMain.on('direct-chan', (e, d) => {\n"
            "  fs.appendFile('out.log', d, () => {});\n"
            "});\n"
        )
        app_dir = self._make_app(
            "t36-direct",
            {"index.html": html, "renderer.js": renderer, "main.js": main},
        )
        status, data, raw = self._run(str(app_dir))
        self.assertEqual(status, 200, raw)
        report = data["report"]
        candidates = [
            it for it in report["items"]
            if it.get("chain")
            and any("sendBtn" in step for step in it["chain"])
            and any("direct-chan" in step for step in it["chain"])
            and any("out.log" in step for step in it["chain"])
        ]
        self.assertTrue(candidates, f"没找到直接 ipcRenderer.send 链：{report['items']}")
        joined = " → ".join(candidates[0]["chain"])
        self.assertIn("sendBtn", joined)
        self.assertIn("renderer.js:3", joined)
        self.assertIn("main.js:4", joined)
        self.assertIn("direct-chan", joined)
        self.assertIn("out.log", joined)
        self.assertEqual(candidates[0]["source"]["file"], "index.html")
        self.assertEqual(candidates[0]["source"]["line"], 3)

    # ---- 9. 前端页面与脚本入口齐备 ----

    def test_ui_has_understand_panel_gate_tabs_and_api(self):
        web_dir = Path(__file__).resolve().parents[1] / "src" / "agent_router" / "web"
        html = (web_dir / "index.html").read_text(encoding="utf-8")
        js = (web_dir / "app.js").read_text(encoding="utf-8")
        css = (web_dir / "style.css").read_text(encoding="utf-8")
        self.assertIn('id="understandOpenBtn"', html)
        self.assertIn(">看懂它</button>", html)
        self.assertIn('id="panel-understand"', html)
        self.assertIn('data-view="understand"', html)
        self.assertIn('id="understandAuth"', html)
        self.assertIn("我确认这个文件/网站是我有权分析的", html)
        self.assertIn("只读：只读文件，不改你的文件、不运行目标程序", html)
        self.assertIn(">概览</button>", html)
        self.assertIn(">证据</button>", html)
        self.assertIn(">未知项</button>", html)
        self.assertIn("正在看…", js)
        self.assertIn("/api/understand/run", js)
        self.assertIn('data-view="understand"', css)
        self.assertIn(".understand-panel", css)


if __name__ == "__main__":
    unittest.main()

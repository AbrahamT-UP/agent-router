"""T23 验收：「看懂它」纯静态分析（Electron 按钮 → IPC → 写文件链、接口、授权、中文文件名、坏 JS）。"""

from __future__ import annotations

import http.client
import json
import os
import re
import struct
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import engines, understand, web  # noqa: E402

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

    # ---- 7. 损坏 exe 提示 / 不存在路径 ----

    def test_exe_and_missing_target_errors_are_chinese(self):
        exe = self.root / "demo.exe"
        exe.write_bytes(b"MZ")
        status, data, raw = self._run(str(exe))
        self.assertEqual(status, 400, raw)
        self.assertTrue(has_chinese(data["error"]), data["error"])
        self.assertIn("PE 头不完整或已损坏", data["error"])
        self.assertNotIn("Traceback", raw.decode("utf-8", errors="replace"))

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


APK_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.demo.app" android:versionName="5.2" android:versionCode="52">
    <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="34"/>
    <uses-permission android:name="android.permission.INTERNET"/>
    <uses-permission android:name="android.permission.CAMERA"/>
    <uses-permission android:name="android.permission.INTERNET"/>
    <uses-permission android:name="android.permission.MY_WEIRD_PERMISSION"/>
    <application android:label="@string/app_name">
        <activity android:name=".MainActivity" android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity>
        <activity android:name="com.demo.app.HiddenActivity"/>
        <service android:name=".SyncService" android:exported="false"/>
        <service android:name=".FilteredService">
            <intent-filter><action android:name="com.demo.SYNC"/></intent-filter>
        </service>
        <receiver android:name=".BootReceiver" android:exported="true"/>
        <provider android:name=".DataProvider" android:authorities="com.demo.provider"/>
    </application>
</manifest>
"""

APK_MAIN_JAVA = """package com.demo.app;

import android.webkit.WebView;
import okhttp3.OkHttpClient;

public class MainActivity extends Activity {
    private WebView webView;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        String a = "https://api.example.com/v1";
        String b = "https://api.example.com/v1";
        String ip = "10.0.0.8";
        loadPage(a);
    }

    private void loadPage(String u) {
        this.webView.loadUrl(u);
        String id = telephony.getDeviceId();
    }
}
"""


class ApkUnderstandTest(unittest.TestCase):
    """T24a：APK 解析纯函数 + 假导出目录走完整 analyze。"""

    def test_parse_manifest_permissions_duplicate_and_exported_rules(self):
        info = understand.parse_apk_manifest(APK_MANIFEST)
        self.assertEqual(info["package"], "com.demo.app")
        self.assertEqual(info["version_name"], "5.2")
        self.assertEqual(info["version_code"], "52")
        self.assertEqual(info["min_sdk"], "24")
        self.assertEqual(info["target_sdk"], "34")
        # 重复权限去重
        self.assertEqual(
            info["permissions"],
            [
                "android.permission.INTERNET",
                "android.permission.CAMERA",
                "android.permission.MY_WEIRD_PERMISSION",
            ],
        )
        self.assertEqual(info["launcher"], "com.demo.app.MainActivity")
        by_name = {c["name"]: c for c in info["components"]}
        self.assertTrue(by_name["com.demo.app.MainActivity"]["exported"])
        self.assertFalse(by_name["com.demo.app.HiddenActivity"]["exported"])
        self.assertFalse(by_name["com.demo.app.SyncService"]["exported"])
        # 没有显式 exported 但有 intent-filter：默认导出
        self.assertTrue(by_name["com.demo.app.FilteredService"]["exported"])
        self.assertTrue(by_name["com.demo.app.BootReceiver"]["exported"])
        # Provider 默认不导出
        self.assertFalse(by_name["com.demo.app.DataProvider"]["exported"])
        # 显式规则直接测
        self.assertFalse(understand.is_component_exported("activity", "false", True))
        self.assertTrue(understand.is_component_exported("service", None, True))
        self.assertFalse(understand.is_component_exported("receiver", None, False))
        self.assertTrue(understand.is_component_exported("provider", None, False, "16"))
        self.assertFalse(understand.is_component_exported("provider", None, False, "34"))
        # 权限中文解释 + 不认识的权限留空（报告里原样写）
        self.assertIn("相机", understand.explain_permission("android.permission.CAMERA"))
        self.assertIn("定位", understand.explain_permission("android.permission.ACCESS_FINE_LOCATION"))
        self.assertEqual(understand.explain_permission("android.permission.MY_WEIRD_PERMISSION"), "")

    def test_resolve_app_name_from_strings_xml(self):
        files = [
            understand.SourceFile(
                "resources/res/values/strings.xml",
                '<resources><string name="app_name">山那边</string></resources>',
                kind="xml",
            )
        ]
        self.assertEqual(understand.resolve_apk_app_name("@string/app_name", files), "山那边")
        self.assertEqual(understand.resolve_apk_app_name("直接写的名字", files), "直接写的名字")
        self.assertEqual(understand.resolve_apk_app_name("@string/missing", files), "")

    def test_third_party_lib_detection_by_package_prefix(self):
        files = [
            understand.SourceFile(
                "sources/com/demo/app/MainActivity.java",
                "package com.demo.app;\nimport okhttp3.OkHttpClient;\nimport retrofit2.Retrofit;\n",
                kind="java",
            ),
            understand.SourceFile(
                "sources/com/tencent/mm/opensdk/openapi/WXApiImpl.java",
                "package com.tencent.mm.opensdk.openapi;\n",
                kind="java",
            ),
            understand.SourceFile(
                "sources/io/flutter/embedding/FlutterActivity.java",
                "package io.flutter.embedding;\n",
                kind="java",
            ),
            understand.SourceFile(
                "sources/com/example/NoLibrary.java",
                "package com.example;\nimport com.tencent.mmkv.MMKV;\n",
                kind="java",
            ),
        ]
        found = understand.detect_apk_third_party_libs(files)
        names = [item["name"] for item in found]
        self.assertTrue(any("OkHttp" in n for n in names), names)
        self.assertTrue(any("Retrofit" in n for n in names), names)
        self.assertTrue(any("微信" in n for n in names), names)
        self.assertTrue(any("Flutter" in n for n in names), names)
        # com.tencent.mm 不能把 com.tencent.mmkv 误认成微信
        self.assertFalse(
            any("微信" in item["name"] and "NoLibrary" in item["file"].rel for item in found)
        )

    def test_url_extraction_dedupes_urls_and_ips(self):
        files = [
            understand.SourceFile(
                "sources/A.java",
                'String a = "https://api.example.com/v1";\n'
                'String b = "https://api.example.com/v1";\n'
                'String c = "10.0.0.8";\n'
                'String d = "http://schemas.android.com/apk/res/android";\n',
                kind="java",
            ),
            understand.SourceFile(
                "resources/res/values/strings.xml",
                "<resources><string name=\"x\">http://10.0.0.9:8080/api</string>"
                "<string name=\"ip\">10.0.0.8</string></resources>",
                kind="xml",
            ),
        ]
        urls = understand.extract_apk_urls(files)
        values = [item["url"] for item in urls]
        self.assertEqual(values.count("https://api.example.com/v1"), 1)
        self.assertEqual(values.count("10.0.0.8"), 1)
        self.assertIn("http://10.0.0.9:8080/api", values)
        self.assertNotIn("http://schemas.android.com/apk/res/android", values)
        first = next(item for item in urls if item["url"] == "https://api.example.com/v1")
        self.assertEqual(first["file"].rel, "sources/A.java")
        self.assertEqual(first["line"], 1)

    def test_sensitive_action_line_numbers_and_snippets(self):
        files = [understand.SourceFile("sources/com/demo/app/MainActivity.java", APK_MAIN_JAVA, kind="java")]
        hits = understand.scan_apk_sensitive_actions(files)
        cats = {h["category"] for h in hits}
        self.assertIn("WebView 加载 / JS 桥", cats)
        self.assertIn("读取设备标识", cats)
        load_line = line_no_of(APK_MAIN_JAVA, "loadUrl")
        dev_line = line_no_of(APK_MAIN_JAVA, "getDeviceId")
        load_hit = next(h for h in hits if h["category"] == "WebView 加载 / JS 桥")
        dev_hit = next(h for h in hits if h["category"] == "读取设备标识")
        self.assertEqual(load_hit["line"], load_line)
        self.assertEqual(dev_hit["line"], dev_line)
        self.assertIn("loadUrl", load_hit["code"])
        self.assertEqual(load_hit["source"]["file"], "sources/com/demo/app/MainActivity.java")
        self.assertEqual(load_hit["source"]["line"], load_line)
        self.assertIn("loadUrl", load_hit["source"]["snippet"])

    def test_call_chain_from_launcher_oncreate_to_webview_loadurl(self):
        files = [
            understand.SourceFile(
                "sources/com/demo/app/MainActivity.java", APK_MAIN_JAVA, kind="java"
            )
        ]
        info = understand.parse_apk_manifest(APK_MANIFEST)
        chains = understand.find_apk_call_chains(files, info)
        self.assertTrue(chains)
        joined = " → ".join(chains[0]["chain"])
        self.assertIn("MainActivity#onCreate", joined)
        self.assertIn("loadPage", joined)
        self.assertIn("WebView.loadUrl", joined)
        self.assertIn(f"MainActivity.java:{line_no_of(APK_MAIN_JAVA, 'loadUrl')}", joined)
        self.assertEqual(chains[0]["source"]["line"], line_no_of(APK_MAIN_JAVA, "loadUrl"))

    def test_missing_jadx_raises_chinese_understand_error_with_install_command(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        apk = Path(tmp.name) / "demo.apk"
        apk.write_bytes(b"PK")
        with mock.patch.object(
            understand.engmod,
            "detect_engine",
            return_value={"found": False, "path": "", "version": ""},
        ):
            with self.assertRaises(understand.UnderstandError) as ctx:
                understand.analyze(str(apk))
        msg = str(ctx.exception)
        self.assertTrue(has_chinese(msg), msg)
        self.assertIn("jadx", msg)
        self.assertIn(engines.install_command("jadx"), msg)
        self.assertIn("重启 agent router", msg)
        self.assertNotIn("Traceback", msg)

    def test_analyze_apk_with_fake_jadx_export_dir(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        data = root / "data"
        data.mkdir()
        old_env = os.environ.get("AGENT_ROUTER_HOME")
        os.environ["AGENT_ROUTER_HOME"] = str(data)
        self.addCleanup(
            lambda: os.environ.__setitem__("AGENT_ROUTER_HOME", old_env)
            if old_env is not None
            else os.environ.pop("AGENT_ROUTER_HOME", None)
        )
        apk = root / "山那边_v5.2.apk"
        with zipfile.ZipFile(apk, "w") as zf:
            zf.writestr("AndroidManifest.xml", "dummy")
            zf.writestr("lib/arm64-v8a/libjiagu_a64.so", b"fake")
            zf.writestr("lib/arm64-v8a/libnative.so", b"fake")

        def fake_export(apk_path: Path, jadx_exe: str, out_dir: Path) -> None:
            res = out_dir / "resources"
            (res / "res" / "values").mkdir(parents=True)
            (res / "AndroidManifest.xml").write_text(APK_MANIFEST, encoding="utf-8")
            (res / "res" / "values" / "strings.xml").write_text(
                '<resources><string name="app_name">山那边</string></resources>',
                encoding="utf-8",
            )
            src = out_dir / "sources" / "com" / "demo" / "app"
            src.mkdir(parents=True)
            (src / "MainActivity.java").write_text(APK_MAIN_JAVA, encoding="utf-8")

        with mock.patch.object(understand, "_find_jadx", return_value="/fake/jadx"), \
             mock.patch.object(understand, "_run_jadx_export", side_effect=fake_export):
            report = understand.analyze("file://" + str(apk))

        self.assertEqual(report["target_kind"], "apk")
        self.assertEqual(report["framework"], "Android APK")
        self.assertIn("山那边_v5.2.apk", report["summary"])
        self.assertIn("山那边_v5.2.apk", report["title"])
        self.assertIn("com.demo.app", report["summary"])
        self.assertEqual(report["dependencies"], ["OkHttp（网络库）"])
        items = report["items"]
        titles = [it["title"] for it in items]
        self.assertTrue(any("包名：com.demo.app" in t for t in titles))
        self.assertTrue(any("版本名：5.2" in t for t in titles))
        self.assertTrue(any("版本号：52" in t for t in titles))
        self.assertTrue(any("minSdk：24" in t for t in titles))
        self.assertTrue(any("targetSdk：34" in t for t in titles))
        self.assertTrue(any("应用名：山那边" in t for t in titles))
        self.assertTrue(any("权限数：3 条" in t for t in titles))
        self.assertTrue(any("组件数：6 个" in t for t in titles))
        self.assertTrue(any("Native 库：有" in t for t in titles))
        self.assertTrue(any(it["kind"] == "inferred" and "加固" in it["title"] for it in items))
        # 权限逐条 + 未知权限原样
        self.assertTrue(any("权限：android.permission.CAMERA（相机" in t for t in titles))
        self.assertTrue(any("权限：android.permission.MY_WEIRD_PERMISSION" in t for t in titles))
        # 组件 exported 单独说明
        exported_items = [
            it for it in items
            if "MainActivity" in it["title"] and "已导出" in it["title"]
        ]
        self.assertTrue(exported_items)
        self.assertIn("别的 App 可以唤起它", exported_items[0]["detail"])
        # 敏感动作带导出目录相对路径和行号，点开能看原文
        load_line = line_no_of(APK_MAIN_JAVA, "loadUrl")
        load_item = next(
            it for it in items
            if "WebView 加载 / JS 桥" in it["title"] and it["source"]
            and it["source"].get("line") == load_line
        )
        self.assertEqual(
            load_item["source"]["file"], "sources/com/demo/app/MainActivity.java"
        )
        self.assertIn("loadUrl", load_item["source"]["snippet"])
        # 网址去重
        urls = [u["url"] for u in report["network_urls"]]
        self.assertEqual(urls.count("https://api.example.com/v1"), 1)
        self.assertIn("10.0.0.8", urls)
        # 调用链
        self.assertTrue(report["chains"])
        self.assertTrue(any("WebView.loadUrl" in " → ".join(c["chain"]) for c in report["chains"]))
        # 未知项至少包含混淆/加壳/native
        unknown_titles = [it["title"] for it in items if it["kind"] == "unknown"]
        self.assertTrue(any("混淆" in t for t in unknown_titles))
        self.assertTrue(any("加壳" in t for t in unknown_titles))
        self.assertTrue(any("native" in t for t in unknown_titles))

    def test_jadx_export_failure_message_is_chinese_without_english_error(self):
        out = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(out, ignore_errors=True))
        fake_result = mock.Mock(returncode=1, stdout="", stderr="Error: bad dex")
        with mock.patch.object(understand.subprocess, "run", return_value=fake_result):
            with self.assertRaises(understand.UnderstandError) as ctx:
                understand._run_jadx_export(Path("/x.apk"), "/fake/jadx", out)
        msg = str(ctx.exception)
        self.assertTrue(has_chinese(msg), msg)
        self.assertIn("jadx", msg)
        self.assertNotIn("bad dex", msg)


def build_minimal_pe32plus(
    imports: dict[str, list[str]] | None = None,
    strings_blob: bytes = b"",
    *,
    timestamp: int = 0x60000000,
    subsystem: int = 3,
    is_dotnet: bool = False,
    signed: bool = False,
    upx: bool = False,
) -> bytes:
    """用 struct 手工拼一个最小可解析的 PE32+（x64）文件。"""
    if imports is None:
        imports = {
            "KERNEL32.dll": ["CreateProcessA", "WinExec", "WriteFile", "IsDebuggerPresent"],
            "WS2_32.dll": ["WSAStartup", "socket"],
        }
    pe_off = 0x80
    opt_off = pe_off + 24
    opt_size = 0xF0
    sec_table = opt_off + opt_size
    sections = [
        (b".text", 0x200, 0x1000, 0x200, 0x200, 0x60000020),
        (b".rdata", 0x1000, 0x2000, 0x1000, 0x400, 0x40000040),
    ]
    data = bytearray(0x400 + 0x1000)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, pe_off)
    data[pe_off:pe_off + 4] = b"PE\x00\x00"
    struct.pack_into(
        "<HHIIIHH", data, pe_off + 4,
        0x8664, len(sections), timestamp, 0, 0, opt_size, 0x22,
    )
    opt = bytearray(opt_size)
    struct.pack_into("<H", opt, 0, 0x20B)
    struct.pack_into("<I", opt, 16, 0x1000)
    struct.pack_into("<Q", opt, 24, 0x140000000)
    struct.pack_into("<II", opt, 32, 0x1000, 0x200)
    struct.pack_into("<II", opt, 56, 0x3000, 0x400)
    struct.pack_into("<H", opt, 68, subsystem)
    struct.pack_into("<I", opt, 108, 16)

    rdata = bytearray(0x1000)
    cursor = (len(imports) + 1) * 20

    def add_blob(blob: bytes, align: int = 2) -> int:
        nonlocal cursor
        if cursor % align:
            cursor += align - (cursor % align)
        off = cursor
        rdata[off:off + len(blob)] = blob
        cursor += len(blob)
        return off

    records: list[tuple[int, int]] = []
    for dll, funcs in imports.items():
        dll_rel = add_blob(dll.encode("ascii", "replace") + b"\x00")
        name_rels = []
        for fn in funcs:
            name_rels.append(add_blob(b"\x00\x00" + fn.encode("ascii", "replace") + b"\x00", 2))
        thunk = b"".join(struct.pack("<Q", 0x2000 + rel) for rel in name_rels) + struct.pack("<Q", 0)
        thunk_rel = add_blob(thunk, 8)
        records.append((dll_rel, thunk_rel))
    for idx, (dll_rel, thunk_rel) in enumerate(records):
        struct.pack_into(
            "<IIIII", rdata, idx * 20,
            0x2000 + thunk_rel, 0, 0, 0x2000 + dll_rel, 0x2000 + thunk_rel,
        )
    imp_size = (len(imports) + 1) * 20
    struct.pack_into("<II", opt, 112 + 1 * 8, 0x2000, imp_size)
    if is_dotnet:
        struct.pack_into("<II", opt, 112 + 14 * 8, 0x3000, 0x48)
    if signed:
        struct.pack_into("<II", opt, 112 + 4 * 8, 0x200, 0x100)
    if strings_blob:
        rdata[0x500:0x500 + len(strings_blob)] = strings_blob
    if upx:
        rdata[0x4F0:0x4F4] = b"UPX!"

    data[opt_off:opt_off + opt_size] = opt
    for idx, (name, vsize, va, rawsize, rawptr, chars) in enumerate(sections):
        off = sec_table + idx * 40
        struct.pack_into(
            "<8sIIIIIIHHI", data, off,
            name.ljust(8, b"\x00"), vsize, va, rawsize, rawptr, 0, 0, 0, 0, chars,
        )
    data[0x400:0x400 + 0x1000] = rdata
    return bytes(data)


def build_minimal_elf64(
    elf_type: int = 2,
    *,
    with_interp: bool = False,
) -> bytes:
    """用 struct 手工拼一个最小 ELF64（.dynstr/.dynsym/.dynamic，无 .symtab）。"""
    buf = bytearray(64)
    buf[0:16] = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\x00" * 8
    ph_off = 64 if with_interp else 0
    if with_interp:
        ph = struct.pack("<IIQQQQQQ", 3, 4, 0, 0, 0, 0, 0, 0)
        buf.extend(ph)
    dynstr = b"\x00libc.so.6\x00socket\x00connect\x00ptrace\x00printf\x00main\x00"

    def off_of(name: str) -> int:
        return dynstr.index(b"\x00" + name.encode() + b"\x00") + 1

    dynstr_off = len(buf)
    buf.extend(dynstr)
    while len(buf) % 8:
        buf.append(0)
    dynsym_off = len(buf)
    dynsym = bytearray(24)
    for fn in ("socket", "connect", "ptrace"):
        dynsym.extend(struct.pack("<IBBHQQ", off_of(fn), 0x12, 0, 0, 0, 0))
    for fn in ("printf", "main"):
        dynsym.extend(struct.pack("<IBBHQQ", off_of(fn), 0x12, 0, 1, 0x401000, 0))
    buf.extend(dynsym)
    while len(buf) % 8:
        buf.append(0)
    dyn_off = len(buf)
    dyn = struct.pack("<QQ", 1, off_of("libc.so.6")) + struct.pack("<QQ", 0, 0)
    buf.extend(dyn)
    buf.extend(b"https://api.example.org/v1\x00")
    buf.extend(b"https://api.example.org/v1\x00")
    buf.extend("https://api.example.org/v1".encode("utf-16le") + b"\x00\x00")
    buf.extend(b"10.1.2.3\x00C:\\Users\\demo\\a.exe\x00--quiet\x00")
    while len(buf) % 8:
        buf.append(0)
    shoff = len(buf)
    secs = [
        b"\x00" * 64,
        struct.pack("<IIQQQQIIQQ", 0, 3, 0, 0, dynstr_off, len(dynstr), 0, 0, 1, 0),
        struct.pack("<IIQQQQIIQQ", 0, 11, 0, 0, dynsym_off, len(dynsym), 1, 0, 8, 24),
        struct.pack("<IIQQQQIIQQ", 0, 6, 0, 0, dyn_off, len(dyn), 1, 0, 8, 16),
    ]
    buf.extend(b"".join(secs))
    struct.pack_into(
        "<HHIQQQIHHHHHH", buf, 16,
        elf_type, 62, 1, 0x401000, ph_off, shoff, 0,
        64, 56, 1 if with_interp else 0, 64, 4, 0,
    )
    return bytes(buf)


def build_minimal_macho64() -> bytes:
    """用 struct 手工拼一个最小 64 位 little-endian Mach-O 可执行文件。"""
    dylib_name = b"/usr/lib/libSystem.B.dylib\x00"
    dylib_size = 24 + len(dylib_name)
    if dylib_size % 8:
        dylib_size += 8 - (dylib_size % 8)
    cmds_total = dylib_size + 24
    data = bytearray(32)
    struct.pack_into("<IIIIIIII", data, 0, 0xFEEDFACF, 0x01000007, 3, 2, 2, cmds_total, 0, 0)
    cmd1 = struct.pack("<IIIIII", 0xC, dylib_size, 24, 2, 0x10000, 0x10000) + dylib_name
    cmd1 += b"\x00" * (dylib_size - len(cmd1))
    data.extend(cmd1)
    symtab_cmd_off = len(data)
    data.extend(b"\x00" * 24)
    symoff = len(data)
    strtab = b"\x00_socket\x00_ptrace\x00_main\x00"

    def strx(name: bytes) -> int:
        return strtab.index(b"\x00" + name + b"\x00") + 1

    syms = bytearray()
    for nm in (b"_socket", b"_ptrace"):
        syms.extend(struct.pack("<IBBHQ", strx(nm), 0x01, 0, 0, 0))
    syms.extend(struct.pack("<IBBHQ", strx(b"_main"), 0x0F, 1, 0, 0x1000))
    data.extend(syms)
    stroff = len(data)
    data.extend(strtab)
    struct.pack_into(
        "<IIIIII", data, symtab_cmd_off,
        2, 24, symoff, 3, stroff, len(strtab),
    )
    data.extend(b"https://mac.example.org/v1\x00")
    data.extend(b"10.2.3.4\x00")
    return bytes(data)


PE_STRINGS = (
    b"https://evil.example.com/api\x00"
    b"https://evil.example.com/api\x00"
    b"http://192.168.1.50/update\x00"
    b"10.0.0.9\x00"
    b"admin@example.com\x00"
    b"C:\\Temp\\drop.exe\x00"
    b"--silent\x00"
    b"/install\x00"
    b"HKEY_LOCAL_MACHINE\\Software\\Demo\x00"
    + "https://evil.example.com/api".encode("utf-16le")
    + b"\x00\x00"
)


class NativeBinaryUnderstandTest(unittest.TestCase):
    """T24b：PE / ELF / Mach-O 静态体检（手工拼最小样本，不依赖外部工具）。"""

    def setUp(self):
        self._old_env = os.environ.get("AGENT_ROUTER_HOME")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        data = self.root / "data"
        data.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(data)

        def restore():
            if self._old_env is None:
                os.environ.pop("AGENT_ROUTER_HOME", None)
            else:
                os.environ["AGENT_ROUTER_HOME"] = self._old_env

        self.addCleanup(restore)

    def _write(self, name: str, content: bytes) -> Path:
        path = self.root / name
        path.write_bytes(content)
        return path

    def _report_for(self, name: str, content: bytes) -> dict:
        path = self._write(name, content)
        return understand.analyze(str(path))

    def test_pe32plus_parse_and_report(self):
        pe = build_minimal_pe32plus(strings_blob=PE_STRINGS)
        info = understand.parse_pe(pe)
        self.assertEqual(info["format"], "pe")
        self.assertEqual(info["kind"], "PE32+")
        self.assertEqual(info["bits"], 64)
        self.assertEqual(info["machine"], "x64")
        self.assertIn("UTC", info["compile_time"])
        self.assertIn("2021", info["compile_time"])
        self.assertIn("控制台", info["subsystem"])
        self.assertFalse(info["is_dotnet"])
        self.assertFalse(info["signed"])
        self.assertFalse(info["is_upx"])
        self.assertEqual(info["libraries"], ["KERNEL32.dll", "WS2_32.dll"])
        names = {imp["name"] for imp in info["imports"]}
        self.assertTrue({"CreateProcessA", "WinExec", "WriteFile", "IsDebuggerPresent",
                         "WSAStartup", "socket"} <= names)
        self.assertIn("进程/命令执行", understand.classify_native_api("CreateProcessA"))
        self.assertIn("写/删文件", understand.classify_native_api("WriteFile"))
        self.assertIn("网络", understand.classify_native_api("socket"))
        self.assertIn("反调试", understand.classify_native_api("IsDebuggerPresent"))
        self.assertIn("加解密", understand.classify_native_api("CryptEncrypt"))
        self.assertIn("服务/驱动", understand.classify_native_api("CreateServiceW"))
        self.assertIn("提权/令牌", understand.classify_native_api("AdjustTokenPrivileges"))
        self.assertIn("键盘钩子/截图", understand.classify_native_api("SetWindowsHookExW"))

        report = self._report_for("demo.exe", pe)
        self.assertEqual(report["target_kind"], "pe")
        self.assertEqual(report["title"], "Windows 程序：demo.exe")
        self.assertIn("Windows 可执行文件（PE32+，x64）", report["summary"])
        self.assertIn("demo.exe", report["summary"])
        self.assertIn("共导入 2 个库、6 个函数", report["summary"])
        self.assertIn("扫到 2 个网址", report["summary"])
        self.assertIn("识别出 4 类敏感动作", report["summary"])
        self.assertEqual(report["dependencies"], ["KERNEL32.dll", "WS2_32.dll"])

        items = report["items"]
        titles = [it["title"] for it in items]
        self.assertTrue(any("编译时间：" in t for t in titles))
        self.assertTrue(any("子系统：" in t for t in titles))
        self.assertTrue(any(".NET 程序：否" in t for t in titles))
        self.assertTrue(any("数字签名：未发现数字签名" in t for t in titles))
        self.assertTrue(any("UPX 压缩：否" in t for t in titles))

        sens_cats = {f["category"] for f in report["sensitive_actions"]}
        self.assertTrue({"进程/命令执行", "写/删文件", "网络", "反调试"} <= sens_cats)
        create_item = next(
            it for it in items
            if it["title"] == "进程/命令执行：CreateProcessA"
        )
        self.assertIn("【证据】", create_item["detail"])
        self.assertIn("第 ", create_item["detail"])
        self.assertIn("字节", create_item["detail"])
        self.assertIsInstance(create_item["source"]["offset"], int)

        # 字符串去重：同一网址 ASCII 两次 + UTF-16LE 一次，只留一条
        url_values = [u["url"] for u in report["network_urls"] if u["kind"] == "url"]
        self.assertEqual(url_values.count("https://evil.example.com/api"), 1)
        self.assertEqual(len(url_values), 2)
        self.assertIn("10.0.0.9", [u["url"] for u in report["network_urls"] if u["kind"] == "ip"])
        self.assertIn("admin@example.com", report["emails"])
        self.assertIn("--silent", report["command_args"])
        self.assertIn("/install", report["command_args"])
        self.assertIn("C:\\Temp\\drop.exe", [p["path"] for p in report["local_paths"]])
        self.assertIn("HKEY_LOCAL_MACHINE\\Software\\Demo", report["registry_paths"])
        url_item = next(it for it in items if it["title"] == "网址：https://evil.example.com/api")
        self.assertIsInstance(url_item["source"]["offset"], int)
        self.assertNotIn("line", url_item["source"])

        unknown = [it for it in items if it["kind"] == "unknown"]
        self.assertTrue(unknown)
        unknown_text = "\n".join(it["title"] + it["detail"] for it in unknown)
        self.assertIn("不反编译", unknown_text)
        self.assertIn("加壳", unknown_text)
        self.assertIn("签名", unknown_text)
        self.assertIn("真伪", unknown_text)
        self.assertTrue(all(it.get("detail") for it in unknown))

    def test_pe_dotnet_signed_upx_and_string_limit(self):
        urls = b"".join(f"http://x{i}.example/p\x00".encode("ascii") for i in range(55))
        pe = build_minimal_pe32plus(
            strings_blob=urls, is_dotnet=True, signed=True, upx=True,
        )
        info = understand.parse_pe(pe)
        self.assertTrue(info["is_dotnet"])
        self.assertTrue(info["signed"])
        self.assertTrue(info["is_upx"])
        report = self._report_for("packed.exe", pe)
        titles = [it["title"] for it in report["items"]]
        self.assertTrue(any("数字签名：有签名（未验真伪）" in t for t in titles))
        self.assertTrue(any(".NET 程序：是" in t for t in titles))
        self.assertTrue(any("UPX 压缩：是" in t for t in titles))
        self.assertTrue(any("壳 / 自解压特征：命中" in t for t in titles))
        self.assertIn("扫到 55 个网址", report["summary"])
        self.assertTrue(any("只列前 50 条，共 55 条" in t for t in titles))
        self.assertEqual(len([u for u in report["network_urls"] if u["kind"] == "url"]), 50)
        unknown_text = "\n".join(
            it["title"] + it["detail"] for it in report["items"] if it["kind"] == "unknown"
        )
        self.assertIn("检测到壳", unknown_text)
        self.assertIn("签名真伪未验证", unknown_text)

    def test_elf64_parse_and_report(self):
        elf = build_minimal_elf64(2)
        info = understand.parse_elf(elf)
        self.assertEqual(info["format"], "elf")
        self.assertEqual(info["bits"], 64)
        self.assertEqual(info["machine"], "x86-64")
        self.assertEqual(info["type"], "可执行")
        self.assertTrue(info["stripped"])
        self.assertEqual(info["libraries"], ["libc.so.6"])
        names = {imp["name"] for imp in info["imports"]}
        self.assertEqual(names, {"socket", "connect", "ptrace"})
        # 动态库 / PIE 类型判断
        self.assertEqual(
            understand.parse_elf(build_minimal_elf64(3, with_interp=False))["type"], "动态库"
        )
        self.assertEqual(
            understand.parse_elf(build_minimal_elf64(3, with_interp=True))["type"], "PIE"
        )
        self.assertIn("网络", understand.classify_native_api("connect"))
        self.assertIn("反调试", understand.classify_native_api("ptrace"))

        report = self._report_for("demo.elf", elf)
        self.assertEqual(report["target_kind"], "elf")
        self.assertIn("demo.elf", report["title"])
        self.assertIn("ELF64", report["summary"])
        self.assertIn("x86-64", report["summary"])
        self.assertIn("已 strip", report["summary"])
        self.assertIn("共读到 1 个依赖库、3 个导入符号", report["summary"])
        self.assertIn("扫到 1 个网址", report["summary"])
        self.assertEqual(report["dependencies"], ["libc.so.6"])
        url_values = [u["url"] for u in report["network_urls"] if u["kind"] == "url"]
        self.assertEqual(url_values, ["https://api.example.org/v1"])
        self.assertIn("10.1.2.3", [u["url"] for u in report["network_urls"] if u["kind"] == "ip"])
        sens_cats = {f["category"] for f in report["sensitive_actions"]}
        self.assertTrue({"网络", "反调试"} <= sens_cats)
        unknown = [it for it in report["items"] if it["kind"] == "unknown"]
        self.assertTrue(unknown)
        self.assertTrue(any("不反编译" in it["title"] for it in unknown))
        self.assertTrue(any("签名" in it["title"] or "真伪" in it["detail"] for it in unknown))

    def test_macho64_parse_and_report(self):
        macho = build_minimal_macho64()
        info = understand.parse_macho(macho)
        self.assertEqual(info["format"], "macho")
        self.assertEqual(info["bits"], 64)
        self.assertEqual(info["cpu"], "x86_64")
        self.assertEqual(info["filetype"], "可执行文件")
        self.assertIn("/usr/lib/libSystem.B.dylib", info["libraries"])
        import_names = {imp["name"] for imp in info["imports"]}
        self.assertIn("_socket", import_names)
        self.assertIn("_ptrace", import_names)
        export_names = {exp["name"] for exp in info["exports"]}
        self.assertIn("_main", export_names)

        report = self._report_for("demo.dylib", macho)
        self.assertEqual(report["target_kind"], "macho")
        self.assertIn("demo.dylib", report["title"])
        self.assertIn("Mach-O 可执行文件（64 位，x86_64）", report["summary"])
        self.assertIn("/usr/lib/libSystem.B.dylib", report["dependencies"])
        self.assertIn("https://mac.example.org/v1",
                      [u["url"] for u in report["network_urls"] if u["kind"] == "url"])
        sens_cats = {f["category"] for f in report["sensitive_actions"]}
        self.assertTrue({"网络", "反调试"} <= sens_cats)
        unknown = [it for it in report["items"] if it["kind"] == "unknown"]
        self.assertTrue(any("不反编译" in it["title"] for it in unknown))
        self.assertTrue(any("Mach-O" in it["title"] for it in unknown))

    def test_string_scanner_dedup_and_limit(self):
        data = (
            b"https://a.example/x\x00https://a.example/x\x00"
            + "https://a.example/x".encode("utf-16le")
            + b"\x00\x00"
            + b"".join(f"https://b{i}.example/y\x00".encode("ascii") for i in range(59))
        )
        result = understand.scan_binary_strings(data, "x.bin")
        urls = result["urls"]
        self.assertEqual(urls["total"], 60)
        self.assertEqual(len(urls["items"]), 50)
        self.assertTrue(urls["truncated"])
        first = urls["items"][0]
        self.assertEqual(first["value"], "https://a.example/x")
        self.assertEqual(first["source"]["offset"], 0)
        self.assertEqual(first["source"]["file"], "x.bin")

    def test_garbage_and_truncated_files_give_chinese_errors(self):
        pe = build_minimal_pe32plus()
        macho = build_minimal_macho64()
        cases = {
            "垃圾.exe": b"this is not a windows executable at all",
            "乱码.elf": b"not an elf file",
            "截断.exe": pe[:0x120],
            "坏头.dll": b"MZ" + b"\x00" * 62,
            "截断.elf": b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8,
            "截断.macho": macho[:0x10],
            "坏通用.macho": b"\xca\xfe\xba\xbe" + b"\x00\x00\x00\x02" + b"\x00" * 8,
        }
        for name, content in cases.items():
            path = self._write(name, content)
            with self.subTest(name=name):
                with self.assertRaises(understand.UnderstandError) as ctx:
                    understand.analyze(str(path))
                msg = str(ctx.exception)
                self.assertTrue(has_chinese(msg), msg)
                self.assertNotIn("Traceback", msg)


if __name__ == "__main__":
    unittest.main()

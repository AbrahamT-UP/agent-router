"""T51 验收：插件库（清单校验、本地 zip / 目录安装、启停、卸载、目录穿越拒绝、插件源与接口）。"""

from __future__ import annotations

import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import db, plugins, web  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "agent_router" / "web"
INDEX_HTML = WEB / "index.html"
APP_JS = WEB / "app.js"


def prompt_manifest(**overrides) -> dict:
    data = {
        "id": "demo-prompts",
        "name": "演示提示词包",
        "version": "1.0.0",
        "description": "测试用的提示词包",
        "type": "prompt",
        "author": "测试",
        "homepage": "",
        "permissions": ["读文件"],
        "prompts": [{"name": "总结", "content": "请总结下面的内容。"}],
    }
    data.update(overrides)
    return data


def mcp_manifest(**overrides) -> dict:
    data = {
        "id": "demo-mcp",
        "name": "演示 MCP",
        "version": "1.2.3",
        "description": "测试用的 MCP 插件",
        "type": "mcp",
        "author": "测试",
        "homepage": "",
        "permissions": ["联网", "读文件"],
        "transport": "stdio",
        "command": "python3",
        "args": ["{plugin_dir}/server.py"],
        "env": {"DEMO": "1"},
        "url": "",
    }
    data.update(overrides)
    return data


def tool_manifest(**overrides) -> dict:
    data = {
        "id": "demo-tool",
        "name": "演示小工具",
        "version": "0.1.0",
        "description": "测试用的小工具",
        "type": "tool",
        "author": "测试",
        "homepage": "",
        "permissions": [],
        "entry": "main.py",
        "inputs": [{"name": "text", "description": "文字"}],
        "outputs": "处理后的文字",
    }
    data.update(overrides)
    return data


def make_zip(path: Path, files: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            if isinstance(content, str):
                content = content.encode("utf-8")
            zf.writestr(name, content)
    return path


def make_package_dir(root: Path, manifest: dict, extra: dict[str, str] | None = None) -> Path:
    pkg = root / str(manifest["id"])
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    for name, content in (extra or {}).items():
        target = pkg / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return pkg


class PluginManifestTest(unittest.TestCase):
    def test_valid_manifests_for_three_types(self):
        m = plugins.validate_manifest(prompt_manifest())
        self.assertEqual(m["type"], "prompt")
        self.assertEqual(m["prompts"][0]["name"], "总结")
        self.assertEqual(m["permissions"], ["读文件"])

        m2 = plugins.validate_manifest(mcp_manifest())
        self.assertEqual(m2["transport"], "stdio")
        self.assertEqual(m2["args"], ["{plugin_dir}/server.py"])
        self.assertEqual(m2["env"], {"DEMO": "1"})

        m3 = plugins.validate_manifest(tool_manifest())
        self.assertEqual(m3["entry"], "main.py")

    def test_missing_required_fields_rejected_in_chinese(self):
        for field in ("id", "name", "version", "type"):
            raw = prompt_manifest()
            raw.pop(field)
            with self.assertRaises(plugins.PluginError) as ctx:
                plugins.validate_manifest(raw)
            self.assertIn(field, str(ctx.exception))
            self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in str(ctx.exception)))

    def test_bad_type_version_and_id_rejected(self):
        with self.assertRaises(plugins.PluginError):
            plugins.validate_manifest(prompt_manifest(type="unknown"))
        for bad_version in ("1.0", "v1.0.0", "abc", ""):
            raw = prompt_manifest()
            if bad_version == "":
                raw["version"] = ""
            else:
                raw["version"] = bad_version
            with self.assertRaises(plugins.PluginError):
                plugins.validate_manifest(raw)
        for bad_id in ("../evil", "a/b", "", ".hidden"):
            with self.assertRaises(plugins.PluginError):
                plugins.validate_manifest(prompt_manifest(id=bad_id))

    def test_type_specific_validation(self):
        with self.assertRaises(plugins.PluginError):
            plugins.validate_manifest(prompt_manifest(prompts=[]))
        with self.assertRaises(plugins.PluginError):
            plugins.validate_manifest(mcp_manifest(transport="stdio", command=""))
        with self.assertRaises(plugins.PluginError):
            plugins.validate_manifest(mcp_manifest(transport="http", url="ftp://x"))
        with self.assertRaises(plugins.PluginError):
            plugins.validate_manifest(tool_manifest(entry="../escape.py"))
        with self.assertRaises(plugins.PluginError):
            plugins.validate_manifest(tool_manifest(permissions="联网"))


class PluginInstallCoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.plugins_dir = self.root / "plugins"
        self.db_path = self.root / "test.db"
        self.conn = db.connect(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_install_from_zip_enable_disable_uninstall(self):
        pkg_zip = make_zip(
            self.root / "prompts.zip",
            {
                "manifest.json": json.dumps(prompt_manifest(), ensure_ascii=False),
                "README.txt": "hello",
            },
        )
        item = plugins.install_plugin(self.conn, str(pkg_zip), self.plugins_dir)
        self.assertEqual(item["id"], "demo-prompts")
        self.assertEqual(item["name"], "演示提示词包")
        self.assertEqual(item["type"], "prompt")
        self.assertTrue(item["enabled"])
        self.assertEqual(item["source"], str(pkg_zip.resolve()))
        installed_dir = self.plugins_dir / "demo-prompts"
        self.assertTrue((installed_dir / "manifest.json").is_file())
        self.assertTrue((installed_dir / "README.txt").is_file())

        listed = plugins.list_plugins(self.conn)
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["enabled"])

        disabled = plugins.set_plugin_enabled(self.conn, "demo-prompts", False)
        self.assertFalse(disabled["enabled"])
        self.assertFalse(db.get_plugin(self.conn, "demo-prompts")["enabled"])
        enabled = plugins.set_plugin_enabled(self.conn, "demo-prompts", True)
        self.assertTrue(enabled["enabled"])

        self.assertTrue(plugins.uninstall_plugin(self.conn, "demo-prompts", self.plugins_dir))
        self.assertFalse(installed_dir.exists())
        self.assertEqual(db.list_plugins(self.conn), [])
        self.assertFalse(plugins.uninstall_plugin(self.conn, "demo-prompts", self.plugins_dir))

    def test_install_from_directory_and_single_top_level_zip(self):
        pkg_dir = make_package_dir(self.root / "src", tool_manifest(), {"main.py": "print('hi')\n"})
        item = plugins.install_plugin(self.conn, str(pkg_dir), self.plugins_dir)
        self.assertEqual(item["type"], "tool")
        self.assertEqual(item["entry"], "main.py")
        self.assertTrue((self.plugins_dir / "demo-tool" / "main.py").is_file())

        zip_with_top = make_zip(
            self.root / "top.zip",
            {
                "wrapped/manifest.json": json.dumps(tool_manifest(id="wrapped-tool"), ensure_ascii=False),
                "wrapped/main.py": "print('wrapped')\n",
            },
        )
        item2 = plugins.install_plugin(self.conn, str(zip_with_top), self.plugins_dir)
        self.assertEqual(item2["id"], "wrapped-tool")
        self.assertTrue((self.plugins_dir / "wrapped-tool" / "main.py").is_file())

    def test_tool_missing_entry_rejected(self):
        pkg = make_package_dir(self.root / "src", tool_manifest(), {})
        with self.assertRaises(plugins.PluginError) as ctx:
            plugins.install_plugin(self.conn, str(pkg), self.plugins_dir)
        self.assertIn("入口脚本", str(ctx.exception))
        self.assertEqual(db.list_plugins(self.conn), [])

    def test_zip_traversal_rejected_and_nothing_written_outside(self):
        for sneaky_name in ("../evil.txt", "pkg/../../evil.txt", "/tmp/evil.txt", "C:/evil.txt"):
            bad_zip = make_zip(
                self.root / "bad.zip",
                {
                    "manifest.json": json.dumps(prompt_manifest(id="bad-plugin"), ensure_ascii=False),
                    sneaky_name: "evil",
                },
            )
            with self.assertRaises(plugins.PluginError) as ctx:
                plugins.install_plugin(self.conn, str(bad_zip), self.plugins_dir)
            self.assertIn("不合法", str(ctx.exception))
            self.assertFalse((self.root / "evil.txt").exists())
            self.assertFalse((self.plugins_dir / "bad-plugin").exists())
            self.assertEqual(db.list_plugins(self.conn), [])

    def test_mcp_plugin_adds_and_removes_mcp_server(self):
        pkg = make_package_dir(
            self.root / "src",
            mcp_manifest(),
            {"server.py": "print('mcp')\n"},
        )
        item = plugins.install_plugin(self.conn, str(pkg), self.plugins_dir)
        self.assertEqual(item["type"], "mcp")
        self.assertTrue(item["mcp_server_id"])
        servers = db.list_mcp_servers(self.conn)
        self.assertEqual(len(servers), 1)
        server = servers[0]
        self.assertEqual(server["id"], item["mcp_server_id"])
        self.assertEqual(server["plugin_id"], "demo-mcp")
        self.assertEqual(server["command"], "python3")
        self.assertEqual(
            server["args"], [str((self.plugins_dir / "demo-mcp" / "server.py").resolve())]
        )
        self.assertEqual(server["env"], {"DEMO": "1"})
        self.assertTrue(server["enabled"])

        plugins.set_plugin_enabled(self.conn, "demo-mcp", False)
        self.assertFalse(db.get_mcp_server(self.conn, server["id"])["enabled"])
        plugins.set_plugin_enabled(self.conn, "demo-mcp", True)
        self.assertTrue(db.get_mcp_server(self.conn, server["id"])["enabled"])

        plugins.uninstall_plugin(self.conn, "demo-mcp", self.plugins_dir)
        self.assertEqual(db.list_mcp_servers(self.conn), [])
        self.assertFalse((self.plugins_dir / "demo-mcp").exists())

    def test_manifest_json_only_for_mcp_and_duplicate_install(self):
        manifest_file = self.root / "manifest.json"
        manifest_file.write_text(
            json.dumps(mcp_manifest(id="http-mcp", transport="http", command="", args=[], url="http://127.0.0.1:9999/mcp"), ensure_ascii=False),
            encoding="utf-8",
        )
        item = plugins.install_plugin(self.conn, str(manifest_file), self.plugins_dir)
        self.assertEqual(item["id"], "http-mcp")
        server = db.list_mcp_servers(self.conn)[0]
        self.assertEqual(server["transport"], "http")
        self.assertEqual(server["url"], "http://127.0.0.1:9999/mcp")

        with self.assertRaises(plugins.PluginError) as ctx:
            plugins.install_plugin(self.conn, str(manifest_file), self.plugins_dir)
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("已经安装", str(ctx.exception))


class _IndexHandler(BaseHTTPRequestHandler):
    files: dict[str, tuple[str, bytes]] = {}

    def do_GET(self):  # noqa: N802
        item = self.files.get(self.path)
        if not item:
            self.send_response(404)
            self.end_headers()
            return
        ctype, body = item
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class PluginWebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.root = Path(cls.tmp.name)
        cls.data = cls.root / "data"
        cls.data.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.data)
        (cls.data / "config.json").write_text(
            json.dumps({"dirs": {"work_dir": str(cls.root / "work")}}, ensure_ascii=False),
            encoding="utf-8",
        )

        # 本地假插件源：索引 + zip 包
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(prompt_manifest(id="source-prompts", permissions=["联网"]), ensure_ascii=False))
        cls.zip_bytes = zip_buf.getvalue()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _IndexHandler)
        cls.host_http = cls.httpd.server_address[0]
        cls.port_http = cls.httpd.server_address[1]
        base = f"http://{cls.host_http}:{cls.port_http}"
        _IndexHandler.files = {
            "/index.json": (
                "application/json",
                json.dumps(
                    {
                        "plugins": [
                            {
                                "id": "source-prompts",
                                "name": "源里的提示词包",
                                "version": "1.0.0",
                                "type": "prompt",
                                "description": "来自插件源",
                                "permissions": ["联网"],
                                "url": "pkg.zip",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
            ),
            "/pkg.zip": ("application/zip", cls.zip_bytes),
        }
        cls.http_thread = threading.Thread(
            target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        cls.http_thread.start()
        cls.base_url = base

        cls.server = web.create_server("127.0.0.1", 0)
        cls.host, cls.port = cls.server.server_address[0], cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.http_thread.join(timeout=5)
        if cls._old_env is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = cls._old_env
        cls.tmp.cleanup()

    def _request(self, method: str, path: str, payload=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=20)
        try:
            headers = {}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            res = conn.getresponse()
            raw = res.read()
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                data = {}
            return res.status, data
        finally:
            conn.close()

    def test_default_empty_list(self):
        status, data = self._request("GET", "/api/plugins")
        self.assertEqual(status, 200)
        self.assertEqual(data["plugins"], [])
        self.assertEqual(data["items"], [])

    def test_inspect_and_install_local_zip_enable_disable_uninstall(self):
        # 先准备一份本地的提示词包 zip
        pkg_zip = make_zip(
            self.root / "local-prompts.zip",
            {"manifest.json": json.dumps(prompt_manifest(id="local-prompts"), ensure_ascii=False)},
        )
        status, data = self._request("POST", "/api/plugins/inspect", {"source": str(pkg_zip)})
        self.assertEqual(status, 200)
        preview = data["plugin"]
        self.assertEqual(preview["name"], "演示提示词包")
        self.assertEqual(preview["permissions"], ["读文件"])
        self.assertIn(str(pkg_zip.resolve()), preview["source"])

        # 检查后还没真的安装
        status, data = self._request("GET", "/api/plugins")
        self.assertEqual(data["plugins"], [])

        status, data = self._request("POST", "/api/plugins/install", {"source": str(pkg_zip)})
        self.assertEqual(status, 201)
        self.assertEqual(data["plugin"]["id"], "local-prompts")
        self.assertTrue(data["plugin"]["enabled"])
        self.assertTrue((self.data / "plugins" / "local-prompts" / "manifest.json").is_file())

        status, data = self._request("POST", "/api/plugins/local-prompts/disable", {})
        self.assertEqual(status, 200)
        self.assertFalse(data["plugin"]["enabled"])
        status, data = self._request("POST", "/api/plugins/local-prompts/enable", {})
        self.assertEqual(status, 200)
        self.assertTrue(data["plugin"]["enabled"])

        status, data = self._request("DELETE", "/api/plugins/local-prompts")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        status, data = self._request("GET", "/api/plugins")
        self.assertEqual(data["plugins"], [])
        self.assertFalse((self.data / "plugins" / "local-prompts").exists())

    def test_install_bad_manifest_and_traversal_via_api_chinese(self):
        bad_zip = make_zip(
            self.root / "bad-api.zip",
            {
                "manifest.json": json.dumps(prompt_manifest(id="bad-api"), ensure_ascii=False),
                "../escape.txt": "bad",
            },
        )
        status, data = self._request("POST", "/api/plugins/install", {"source": str(bad_zip)})
        self.assertEqual(status, 400)
        self.assertIn("不合法", data["error"])
        self.assertFalse((self.data / "escape.txt").exists())

        bad_manifest = make_package_dir(
            self.root, prompt_manifest(id="bad-version", version="v1")
        )
        status, data = self._request("POST", "/api/plugins/install", {"source": str(bad_manifest)})
        self.assertEqual(status, 400)
        self.assertIn("版本号", data["error"])

    def test_plugin_sources_add_list_search_install_by_id_delete(self):
        status, data = self._request("GET", "/api/plugin-sources")
        self.assertEqual(status, 200)
        self.assertEqual(data["sources"], [])
        self.assertEqual(data["items"], [])

        # 没源时按 id 安装给中文提示
        status, data = self._request("POST", "/api/plugins/install", {"source": "source-prompts"})
        self.assertEqual(status, 400)
        self.assertIn("插件源", data["error"])

        source_url = self.base_url + "/index.json"
        status, data = self._request("POST", "/api/plugin-sources", {"url": source_url})
        self.assertEqual(status, 201)
        self.assertEqual(data["source"]["url"], source_url)
        sid = data["id"]

        status, data = self._request("GET", "/api/plugin-sources")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["sources"]), 1)
        self.assertEqual(data["sources"][0]["error"], "")
        self.assertEqual(data["items"][0]["id"], "source-prompts")
        self.assertEqual(data["items"][0]["url"], self.base_url + "/pkg.zip")

        # 按插件源里的插件 id 安装
        status, data = self._request("POST", "/api/plugins/install", {"source": "source-prompts"})
        self.assertEqual(status, 201)
        self.assertEqual(data["plugin"]["id"], "source-prompts")
        self.assertEqual(data["plugin"]["permissions"], ["联网"])
        status, data = self._request("DELETE", "/api/plugins/source-prompts")
        self.assertEqual(status, 200)

        status, data = self._request("DELETE", f"/api/plugin-sources?id={sid}")
        self.assertEqual(status, 200)
        status, data = self._request("GET", "/api/plugin-sources")
        self.assertEqual(data["sources"], [])

    def test_unreachable_source_and_bad_source_give_chinese_error(self):
        status, data = self._request("POST", "/api/plugin-sources", {"url": "ftp://example.com/x"})
        self.assertEqual(status, 400)
        self.assertIn("插件源地址", data["error"])

        # 指向一个关掉的端口，拉取失败要中文提示
        status, data = self._request("POST", "/api/plugin-sources", {"url": "http://127.0.0.1:1/nope.json"})
        self.assertEqual(status, 201)
        status, data = self._request("GET", "/api/plugin-sources")
        self.assertEqual(status, 200)
        self.assertTrue(data["sources"][0]["error"])
        self.assertIn("插件源拉取失败", data["sources"][0]["error"])
        self.assertIn("下载失败", data["sources"][0]["error"])
        # 清理
        for src in data["sources"]:
            self._request("DELETE", f"/api/plugin-sources?id={src['id']}")

    def test_mcp_plugin_endpoint_adds_and_removes_mcp_server(self):
        pkg = make_package_dir(
            self.root,
            mcp_manifest(id="api-mcp"),
            {"server.py": "print('x')\n"},
        )
        status, data = self._request("POST", "/api/plugins/install", {"source": str(pkg)})
        self.assertEqual(status, 201)
        self.assertEqual(data["plugin"]["type"], "mcp")
        mcp_id = data["plugin"]["mcp_server_id"]
        self.assertTrue(mcp_id)

        status, data = self._request("GET", "/api/mcp/servers")
        self.assertEqual(status, 200)
        ids = [s["id"] for s in data["servers"]]
        self.assertIn(mcp_id, ids)

        status, data = self._request("POST", "/api/plugins/api-mcp/disable", {})
        self.assertEqual(status, 200)
        status, data = self._request("GET", "/api/mcp/servers")
        target = [s for s in data["servers"] if s["id"] == mcp_id][0]
        self.assertFalse(target["enabled"])

        status, data = self._request("DELETE", "/api/plugins/api-mcp")
        self.assertEqual(status, 200)
        status, data = self._request("GET", "/api/mcp/servers")
        self.assertNotIn(mcp_id, [s["id"] for s in data["servers"]])

    def test_ui_has_plugins_tab_empty_text_confirm_and_endpoints(self):
        html = INDEX_HTML.read_text(encoding="utf-8")
        js = APP_JS.read_text(encoding="utf-8")
        self.assertIn('data-view="plugins"', html)
        self.assertIn("插件库", html)
        self.assertIn("还没有安装插件。粘贴插件地址（或本地插件包路径）点安装，装什么由你自己定。", html)
        self.assertIn("确认安装", html)
        self.assertIn("pluginConfirmOverlay", html)
        self.assertIn("/api/plugins", js)
        self.assertIn("/api/plugins/inspect", js)
        self.assertIn("/api/plugins/install", js)
        self.assertIn("/api/plugin-sources", js)
        self.assertIn("去 MCP 服务器看看", js)
        self.assertIn("卸载", js)


if __name__ == "__main__":
    unittest.main()

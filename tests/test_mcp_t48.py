"""T48 验收：MCP 客户端（stdio / HTTP）、数据与接口、直连模型工具调用循环与界面静态检查。

不连真实 MCP 服务器 / 模型接口：stdio 用 tests/mock_mcp_server.py，
HTTP 与假模型用本机临时 http.server 打桩。
"""

from __future__ import annotations

import http.client
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import (  # noqa: E402
    agents,
    clis,
    config as cfgmod,
    db,
    direct_model,
    executor,
    mcp_client,
    providers,
    web,
)

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "agent_router" / "web"
INDEX_HTML = WEB / "index.html"
APP_JS = WEB / "app.js"
STYLE_CSS = WEB / "style.css"
MOCK_SERVER = Path(__file__).resolve().with_name("mock_mcp_server.py")


def make_stdio_server(
    name: str = "mock",
    server_id: str = "mcp_mock",
    *,
    env: dict | None = None,
    enabled: bool = True,
) -> dict:
    return {
        "id": server_id,
        "name": name,
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(MOCK_SERVER)],
        "env": env if env is not None else {"MOCK_T48_ENV": "hello-t48"},
        "url": "",
        "enabled": enabled,
        "created_at": 1,
    }


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# MCP 客户端：stdio / HTTP / 缓存 / 中文报错
# ---------------------------------------------------------------------------


class McpClientStdioTest(unittest.TestCase):
    def setUp(self):
        mcp_client.clear_cache()
        self.server = make_stdio_server()

    def tearDown(self):
        mcp_client.clear_cache()

    def test_handshake_list_tools_and_call_tool(self):
        tools = mcp_client.list_tools(self.server)
        by_name = {t["name"]: t for t in tools}
        self.assertIn("add", by_name)
        self.assertIn("echo", by_name)
        self.assertEqual(by_name["add"]["description"], "把两个数相加")
        self.assertEqual(by_name["add"]["inputSchema"]["properties"]["a"]["type"], "number")

        self.assertEqual(mcp_client.call_tool(self.server, "add", {"a": 2, "b": 3}), "5")
        self.assertEqual(
            mcp_client.call_tool(self.server, "echo", {"text": "你好 MCP"}), "你好 MCP"
        )
        # env 配置确实传给了子进程
        self.assertEqual(
            mcp_client.call_tool(self.server, "env", {"name": "MOCK_T48_ENV"}), "hello-t48"
        )

    def test_tools_and_connection_are_cached(self):
        tools1 = mcp_client.list_tools(self.server)
        with mcp_client._cache_lock:
            keys = list(mcp_client._cache.keys())
            self.assertEqual(len(keys), 1)
            entry = mcp_client._cache[keys[0]]
            conn1 = entry["conn"]
            self.assertGreater(entry["expires"], time.monotonic())
        tools2 = mcp_client.list_tools(self.server)
        self.assertIs(tools1, tools2)
        with mcp_client._cache_lock:
            self.assertIs(mcp_client._cache[keys[0]]["conn"], conn1)
        mcp_client.invalidate_server(self.server["id"])
        with mcp_client._cache_lock:
            self.assertEqual(mcp_client._cache, {})

    def test_missing_command_chinese_error(self):
        bad = make_stdio_server("坏服务器", "mcp_bad")
        bad["command"] = "definitely-not-a-real-command-t48"
        with self.assertRaises(mcp_client.McpError) as ctx:
            mcp_client.list_tools(bad)
        msg = str(ctx.exception)
        self.assertIn("MCP 服务器「坏服务器」启动失败", msg)
        self.assertIn("找不到命令 definitely-not-a-real-command-t48", msg)

    def test_handshake_timeout_kills_child_and_reports_chinese(self):
        pid_file = Path(tempfile.mkdtemp(prefix="ar_mcp_timeout_")) / "pid.txt"
        script = (
            "import os,time;"
            f"open(r'{pid_file}','w').write(str(os.getpid()));"
            "time.sleep(10)"
        )
        server = {
            "id": "mcp_slow",
            "name": "慢服务器",
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-c", script],
            "env": {},
            "url": "",
            "enabled": True,
        }
        with mock.patch.object(mcp_client, "HANDSHAKE_TIMEOUT", 0.4):
            with self.assertRaises(mcp_client.McpError) as ctx:
                mcp_client.list_tools(server)
        msg = str(ctx.exception)
        self.assertEqual(msg, "MCP 服务器「慢服务器」握手超时")
        # 握手超时后子进程应被杀掉
        deadline = time.monotonic() + 3
        alive = True
        while time.monotonic() < deadline:
            if pid_file.exists():
                pid = int(pid_file.read_text(encoding="utf-8").strip() or "0")
                try:
                    os.kill(pid, 0)
                    alive = True
                except (ProcessLookupError, PermissionError, OSError):
                    alive = False
                    break
            time.sleep(0.05)
        self.assertFalse(alive, "握手超时后子进程还在")

    def test_invalid_json_chinese_error(self):
        server = {
            "id": "mcp_badjson",
            "name": "乱码服务器",
            "transport": "stdio",
            "command": sys.executable,
            "args": [
                "-u",
                "-c",
                "import sys; sys.stdin.readline(); print('not-json', flush=True); sys.stdin.readline()",
            ],
            "env": {},
            "url": "",
            "enabled": True,
        }
        with self.assertRaises(mcp_client.McpError) as ctx:
            mcp_client.list_tools(server)
        self.assertEqual(str(ctx.exception), "MCP 服务器「乱码服务器」返回的不是合法的 JSON")

    def test_test_server_returns_tool_list_without_raise(self):
        result = mcp_client.test_server(self.server)
        self.assertTrue(result["ok"], result)
        names = [t["name"] for t in result["tools"]]
        self.assertIn("add", names)
        for item in result["tools"]:
            self.assertIn("name", item)
            self.assertIn("description", item)
        bad = make_stdio_server("坏服务器", "mcp_bad2")
        bad["command"] = "no-such-command-t48"
        bad_result = mcp_client.test_server(bad)
        self.assertFalse(bad_result["ok"])
        self.assertIn("启动失败", bad_result["error"])

    def test_truncate_tool_result(self):
        short, truncated = mcp_client.truncate_tool_result("短结果")
        self.assertEqual(short, "短结果")
        self.assertFalse(truncated)
        long_text = "字" * 2500
        cut, truncated = mcp_client.truncate_tool_result(long_text)
        self.assertTrue(truncated)
        self.assertTrue(cut.endswith("…已截断"))
        self.assertEqual(len(cut), 2000 + len("…已截断"))
        self.assertTrue(cut.startswith("字" * 2000))


class _MockMcpHttpHandler(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, format, *args):  # noqa: A002
        return None

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            msg = json.loads(raw.decode("utf-8"))
        except Exception:
            msg = {}
        state = self.server.state  # type: ignore[attr-defined]
        state["requests"].append(
            {
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": msg,
            }
        )
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "notifications/initialized":
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if method == "initialize":
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "http-mock", "version": "1.0"},
                    },
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "sess-t48")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if method == "tools/list":
            payload = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "tools": [
                            {
                                "name": "http_add",
                                "description": "HTTP 加法",
                                "inputSchema": {"type": "object", "properties": {}},
                            }
                        ]
                    },
                },
                ensure_ascii=False,
            )
            body = ("event: message\ndata: " + payload + "\n\n").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if method == "tools/call":
            if state.get("bad_json"):
                body = b"this is not json"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            payload = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": "42"}]},
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        body = json.dumps(
            {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "未知方法"}}
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class McpClientHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockMcpHttpHandler)
        cls.httpd.state = {"requests": []}
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(
            target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        mcp_client.clear_cache()
        self.httpd.state = {"requests": []}
        self.server = {
            "id": "mcp_http",
            "name": "http服务器",
            "transport": "http",
            "command": "",
            "args": [],
            "env": {},
            "url": f"http://127.0.0.1:{self.port}/mcp",
            "enabled": True,
        }

    def tearDown(self):
        mcp_client.clear_cache()

    def test_http_json_and_sse_with_session_header(self):
        tools = mcp_client.list_tools(self.server)
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0]["name"], "http_add")
        self.assertEqual(tools[0]["description"], "HTTP 加法")
        self.assertEqual(mcp_client.call_tool(self.server, "http_add", {}), "42")

        requests = self.httpd.state["requests"]
        methods = [r["body"].get("method") for r in requests]
        self.assertEqual(
            methods[:4], ["initialize", "notifications/initialized", "tools/list", "tools/call"]
        )
        first_headers = requests[0]["headers"]
        self.assertIn("application/json", first_headers["accept"])
        self.assertIn("text/event-stream", first_headers["accept"])
        # initialize 之后带上服务端给的会话号
        for item in requests[1:]:
            self.assertEqual(item["headers"].get("mcp-session-id"), "sess-t48")

    def test_http_invalid_json_chinese_error(self):
        mcp_client.list_tools(self.server)
        self.httpd.state["bad_json"] = True
        with self.assertRaises(mcp_client.McpError) as ctx:
            mcp_client.call_tool(self.server, "http_add", {})
        self.assertEqual(str(ctx.exception), "MCP 服务器「http服务器」返回的不是合法的 JSON")

    def test_http_bad_url_chinese_error(self):
        bad = dict(self.server, url="ftp://example.com/mcp")
        with self.assertRaises(mcp_client.McpError) as ctx:
            mcp_client.list_tools(bad)
        self.assertIn("MCP 服务器「http服务器」启动失败", str(ctx.exception))

    def test_http_unreachable_never_throws_raw(self):
        bad = dict(self.server, url="http://127.0.0.1:9/mcp")
        result = mcp_client.test_server(bad)
        self.assertFalse(result["ok"])
        self.assertIn("MCP 服务器「http服务器」", result["error"])


# ---------------------------------------------------------------------------
# 数据库迁移 + MCP 接口增删改查 + 中文错误
# ---------------------------------------------------------------------------


class McpWebApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        cls._old_key_env = {}
        for preset in providers.PRESETS.values():
            if preset.key_env:
                cls._old_key_env[preset.key_env] = os.environ.pop(preset.key_env, None)
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.data = Path(cls.tmp.name) / "data"
        cls.data.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.data)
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
        for name, old in cls._old_key_env.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        mcp_client.clear_cache()
        cls.tmp.cleanup()

    def setUp(self):
        mcp_client.clear_cache()
        self._detect_patcher = mock.patch.object(
            clis, "detect_cli", side_effect=self._fake_detect
        )
        self._detect_patcher.start()
        self.addCleanup(self._detect_patcher.stop)
        # 清空 mcp_servers 与 agents 配置，每个用例从干净状态开始
        conn = db.connect(self.data / "agent-router.db")
        try:
            conn.execute("DELETE FROM mcp_servers")
            conn.commit()
        finally:
            conn.close()
        self._write_config(
            {
                "cli": "claude",
                "provider": {
                    "default": "openai",
                    "providers": {
                        "openai": {
                            "label": "OpenAI",
                            "kind": "openai",
                            "base_url": "https://api.openai.com/v1",
                            "model": "gpt-test",
                            "api_key": "",
                        },
                        "kimi": {
                            "label": "Kimi",
                            "kind": "openai",
                            "base_url": "https://api.moonshot.cn/v1",
                            "model": "kimi-latest",
                            "api_key": "",
                        },
                    },
                },
                "agents": [
                    {
                        "id": "ag_aaaaaaaa",
                        "name": "默认智能体",
                        "cli": "claude",
                        "command": "",
                        "provider_id": "openai",
                        "model": "gpt-test",
                        "base_url": "",
                        "work_dir": "",
                        "created_at": 1,
                    }
                ],
            }
        )

    def _fake_detect(self, cli_id, registry=None, **kwargs):
        spec = clis.get_cli(cli_id, registry)
        return clis.CliStatus(
            id=spec.id,
            name=spec.name,
            found=True,
            path=f"/usr/local/bin/{spec.executable}",
            version="1.0.0",
            supported=True,
            install_hint=spec.install_hint(),
        )

    def _write_config(self, cfg: dict) -> None:
        (self.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _read_config(self) -> dict:
        return json.loads((self.data / "config.json").read_text(encoding="utf-8"))

    def _request(self, method: str, path: str, payload=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=15)
        try:
            headers = {}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            data = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, data, raw
        finally:
            conn.close()

    def _create_stdio(self, name: str = "mock", **extra):
        payload = {
            "name": name,
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(MOCK_SERVER)],
            "env": {"MOCK_T48_ENV": "hello"},
            "enabled": True,
        }
        payload.update(extra)
        return self._request("POST", "/api/mcp/servers", payload)

    def test_old_db_migration_adds_mcp_servers_table(self):
        old_path = self.data / "old_v14.db"
        conn = sqlite3.connect(str(old_path))
        conn.execute("PRAGMA user_version = 14")
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
        conn.commit()
        conn.close()
        upgraded = db.connect(old_path)
        try:
            self.assertEqual(db.schema_version(upgraded), db.MIGRATIONS[-1][0])
            names = {
                r["name"]
                for r in upgraded.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertIn("mcp_servers", names)
            cols = {r["name"] for r in upgraded.execute("PRAGMA table_info(mcp_servers)")}
            for col in (
                "id", "name", "transport", "command", "args", "env", "url", "enabled", "created_at",
            ):
                self.assertIn(col, cols)
        finally:
            upgraded.close()

    def test_mcp_crud_and_validation_errors_in_chinese(self):
        # 名字空 / 类型错 / stdio 缺命令 / http 地址错
        status, data, _raw = self._request("POST", "/api/mcp/servers", {"name": ""})
        self.assertEqual(status, 400)
        self.assertIn("名字", data.get("error", ""))
        status, data, _raw = self._request(
            "POST", "/api/mcp/servers", {"name": "x", "transport": "sse"}
        )
        self.assertEqual(status, 400)
        self.assertIn("stdio", data.get("error", ""))
        status, data, _raw = self._request(
            "POST", "/api/mcp/servers", {"name": "x", "transport": "stdio"}
        )
        self.assertEqual(status, 400)
        self.assertIn("命令", data.get("error", ""))
        status, data, _raw = self._request(
            "POST", "/api/mcp/servers", {"name": "x", "transport": "http", "url": "ftp://a"}
        )
        self.assertEqual(status, 400)
        self.assertIn("http", data.get("error", "").lower())

        status, data, raw = self._create_stdio("mock")
        self.assertEqual(status, 200, raw)
        server = data["server"]
        sid = server["id"]
        self.assertEqual(server["name"], "mock")
        self.assertEqual(server["transport"], "stdio")
        self.assertEqual(server["args"], [str(MOCK_SERVER)])
        self.assertEqual(server["env"], {"MOCK_T48_ENV": "hello"})
        self.assertTrue(server["enabled"])

        # 重名拒绝
        status, data, _raw = self._create_stdio("mock")
        self.assertEqual(status, 400)
        self.assertIn("已经存在", data.get("error", ""))

        # 列表带工具数；连不上的带 error 但接口仍 200
        status, data, raw = self._create_stdio(
            "坏服务器", command="no-such-mcp-command-t48", args=[]
        )
        self.assertEqual(status, 200, raw)
        bad_id = data["server"]["id"]
        status, data, raw = self._request("GET", "/api/mcp/servers")
        self.assertEqual(status, 200, raw)
        items = {item["id"]: item for item in data["servers"]}
        self.assertEqual(items[sid]["tool_count"], 4)
        self.assertNotIn("error", items[sid])
        self.assertIn("启动失败", items[bad_id].get("error", ""))
        self.assertEqual(items[bad_id]["tool_count"], 0)

        # 试连接口：成功返回 name + description
        status, data, raw = self._request("POST", f"/api/mcp/servers/{sid}/test", {})
        self.assertEqual(status, 200, raw)
        self.assertTrue(data.get("ok"), data)
        tool_map = {t["name"]: t for t in data["tools"]}
        self.assertEqual(tool_map["add"]["description"], "把两个数相加")
        status, data, _raw = self._request("POST", f"/api/mcp/servers/{bad_id}/test", {})
        self.assertEqual(status, 200)
        self.assertFalse(data.get("ok"))
        self.assertIn("启动失败", data.get("error", ""))

        # 修改：局部更新 + 改重名报错 + 停用后不连接
        status, data, raw = self._request(
            "PATCH", f"/api/mcp/servers/{sid}", {"enabled": False, "args": ["--flag"]}
        )
        self.assertEqual(status, 200, raw)
        self.assertFalse(data["server"]["enabled"])
        self.assertEqual(data["server"]["args"], ["--flag"])
        status, data, _raw = self._request("GET", "/api/mcp/servers")
        item = next(it for it in data["servers"] if it["id"] == sid)
        self.assertEqual(item["tool_count"], 0)
        self.assertNotIn("error", item)
        status, data, _raw = self._request(
            "PATCH", f"/api/mcp/servers/{bad_id}", {"name": "mock"}
        )
        self.assertEqual(status, 400)
        self.assertIn("已经存在", data.get("error", ""))

        # 删除
        status, data, _raw = self._request("DELETE", f"/api/mcp/servers/{sid}")
        self.assertEqual(status, 200)
        status, data, _raw = self._request("DELETE", f"/api/mcp/servers/{sid}")
        self.assertEqual(status, 404)
        self.assertIn("不存在", data.get("error", ""))
        status, data, _raw = self._request("POST", "/api/mcp/servers/nope/test", {})
        self.assertEqual(status, 404)

    def test_agent_mcp_ids_create_update_and_validation(self):
        status, data, raw = self._create_stdio("mock")
        self.assertEqual(status, 200, raw)
        sid = data["server"]["id"]

        # 不存在的 mcp id 拒绝
        status, data, _raw = self._request(
            "POST",
            "/api/agents",
            {
                "name": "直连助手",
                "cli": "direct",
                "provider_id": "openai",
                "model": "gpt-test",
                "mcp_ids": ["mcp_not_exist"],
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("MCP 服务器不存在", data.get("error", ""))

        # 正常创建：接口返回数组，配置里存 JSON 数组字符串
        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {
                "name": "直连助手",
                "cli": "direct",
                "provider_id": "openai",
                "model": "gpt-test",
                "mcp_ids": [sid],
            },
        )
        self.assertEqual(status, 200, raw)
        agent = data["agent"]
        self.assertEqual(agent["cli"], "direct")
        self.assertEqual(agent["mcp_ids"], [sid])
        aid = agent["id"]
        stored = next(a for a in self._read_config()["agents"] if a["id"] == aid)
        self.assertEqual(stored["mcp_ids"], json.dumps([sid], ensure_ascii=False))

        # 老智能体没写 mcp_ids 时接口默认 []
        status, data, _raw = self._request("GET", "/api/agents")
        old = next(it for it in data["items"] if it["id"] == "ag_aaaaaaaa")
        self.assertEqual(old["mcp_ids"], [])

        # PATCH 更新 / 清空 / 校验
        status, data, raw = self._request(
            "PATCH", f"/api/agents/{aid}", {"mcp_ids": []}
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(data["agent"]["mcp_ids"], [])
        status, data, _raw = self._request(
            "PATCH", f"/api/agents/{aid}", {"mcp_ids": ["nope"]}
        )
        self.assertEqual(status, 400)
        self.assertIn("MCP 服务器不存在", data.get("error", ""))
        status, data, _raw = self._request(
            "PATCH", f"/api/agents/{aid}", {"mcp_ids": "not-json"}
        )
        self.assertEqual(status, 400)
        self.assertIn("mcp_ids", data.get("error", ""))

    def test_candidates_include_direct_model_agent(self):
        status, data, raw = self._request("GET", "/api/agents/candidates")
        self.assertEqual(status, 200, raw)
        by_cli = {item["cli"]: item for item in data["items"]}
        self.assertIn("direct", by_cli)
        self.assertTrue(by_cli["direct"]["found"])
        self.assertIn("直连", by_cli["direct"]["name"])


# ---------------------------------------------------------------------------
# 直连模型工具调用循环（假模型 + 真 mock stdio MCP 服务器）
# ---------------------------------------------------------------------------


def _fake_model_handler_factory(responses: list[dict], captured: list[dict]):
    """返回一个 HTTP handler 类：按顺序吐出 responses 里的响应。"""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return None

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            captured.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "payload": payload,
                }
            )
            index = min(len(captured) - 1, len(responses) - 1)
            body = json.dumps(responses[index], ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


class DirectModelToolLoopTest(unittest.TestCase):
    def setUp(self):
        mcp_client.clear_cache()
        self.server = make_stdio_server("mock")

    def tearDown(self):
        mcp_client.clear_cache()

    def _fake_request(self, responses: list[dict], captured: list[dict]):
        def _fn(req, timeout=None):
            payload = json.loads(req.data.decode("utf-8"))
            captured.append(
                {
                    "url": req.full_url,
                    "headers": {k.lower(): v for k, v in req.header_items()},
                    "payload": payload,
                    "timeout": timeout,
                }
            )
            index = min(len(captured) - 1, len(responses) - 1)
            return _FakeHTTPResponse(
                json.dumps(responses[index], ensure_ascii=False).encode("utf-8")
            )

        return _fn

    def test_calls_mcp_tool_then_returns_text(self):
        responses = [
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_abc",
                                    "type": "function",
                                    "function": {
                                        "name": "mock__add",
                                        "arguments": '{"a": 2, "b": 3}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 4},
            },
            {
                "choices": [
                    {"message": {"role": "assistant", "content": "结果是 5"}}
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 6},
            },
        ]
        captured: list[dict] = []
        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/v1",
            "",
            "fake-model",
            [{"role": "user", "content": "算一下 2+3"}],
            [self.server],
            request_fn=self._fake_request(responses, captured),
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["content"], "结果是 5")
        self.assertEqual(result["tokens_in"], 31)
        self.assertEqual(result["tokens_out"], 10)
        self.assertEqual(len(result["tool_calls"]), 1)
        record = result["tool_calls"][0]
        self.assertEqual(record["server"], "mock")
        self.assertEqual(record["tool"], "add")
        self.assertEqual(record["name"], "mock__add")
        self.assertEqual(record["result"], "5")
        self.assertEqual(record["arguments"], {"a": 2, "b": 3})
        self.assertGreaterEqual(record["duration_ms"], 0)

        self.assertEqual(len(captured), 2)
        first = captured[0]["payload"]
        self.assertEqual(captured[0]["url"], "http://127.0.0.1:9/v1/chat/completions")
        self.assertEqual(first["model"], "fake-model")
        tool_def = first["tools"][0]
        self.assertEqual(tool_def["type"], "function")
        self.assertEqual(tool_def["function"]["name"], "mock__add")
        self.assertEqual(tool_def["function"]["description"], "把两个数相加")
        self.assertIn("properties", tool_def["function"]["parameters"])
        second = captured[1]["payload"]
        roles = [m["role"] for m in second["messages"]]
        self.assertEqual(roles, ["user", "assistant", "tool"])
        tool_msg = second["messages"][2]
        self.assertEqual(tool_msg["tool_call_id"], "call_abc")
        self.assertEqual(tool_msg["content"], "5")

    def test_stops_after_max_8_tool_rounds(self):
        responses = [
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_loop",
                                    "type": "function",
                                    "function": {
                                        "name": "mock__echo",
                                        "arguments": '{"text": "再来"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        ]
        captured: list[dict] = []
        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/v1",
            "",
            "fake-model",
            [{"role": "user", "content": "无限循环"}],
            [self.server],
            request_fn=self._fake_request(responses, captured),
        )
        self.assertFalse(result["ok"])
        self.assertIn("8 轮", result["error"])
        self.assertIn("超过", result["error"])
        self.assertEqual(result["rounds"], 8)
        self.assertEqual(len(result["tool_calls"]), 8)
        # 8 轮工具调用 + 第 9 次模型响应仍要调工具 → 停下
        self.assertEqual(len(captured), 9)

    def test_unsupported_tools_gives_chinese_hint(self):
        def _fn(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                {},
                io.BytesIO(
                    b'{"error":{"message":"registry.ollama.ai/library/foo does not support tools"}}'
                ),
            )

        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/v1",
            "",
            "fake-model",
            [{"role": "user", "content": "hi"}],
            [self.server],
            request_fn=_fn,
        )
        self.assertFalse(result["ok"])
        self.assertIn("这个模型不支持工具调用", result["error"])
        self.assertIn("qwen3", result["error"])
        self.assertIn("llama3.2", result["error"])

    def test_long_tool_result_truncated_with_marker(self):
        responses = [
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_long",
                                    "type": "function",
                                    "function": {
                                        "name": "mock__long",
                                        "arguments": '{"length": 2500}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
            {"choices": [{"message": {"role": "assistant", "content": "看完了"}}]},
        ]
        captured: list[dict] = []
        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/v1",
            "",
            "fake-model",
            [{"role": "user", "content": "长文本"}],
            [self.server],
            request_fn=self._fake_request(responses, captured),
        )
        self.assertTrue(result["ok"], result)
        record = result["tool_calls"][0]
        self.assertTrue(record["result_truncated"])
        self.assertTrue(record["result"].endswith("…已截断"))
        self.assertEqual(len(record["result"]), 2000 + len("…已截断"))
        # 给模型的工具结果仍是完整内容
        tool_msg = captured[1]["payload"]["messages"][-1]
        self.assertEqual(len(tool_msg["content"]), 2500)

    def test_total_timeout_gives_chinese_message(self):
        def _slow(req, timeout=None):
            time.sleep(0.2)
            return _FakeHTTPResponse(
                json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "c1",
                                            "type": "function",
                                            "function": {
                                                "name": "mock__echo",
                                                "arguments": '{"text": "x"}',
                                            },
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ).encode("utf-8")
            )

        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/v1",
            "",
            "fake-model",
            [{"role": "user", "content": "超时"}],
            [self.server],
            request_fn=_slow,
            total_timeout=0.15,
        )
        self.assertFalse(result["ok"])
        self.assertIn("超过", result["error"])
        self.assertIn("秒", result["error"])

    def test_server_error_not_dragging_loop(self):
        bad = make_stdio_server("坏服务器", "mcp_bad_loop")
        bad["command"] = "no-such-tool-server-t48"
        responses = [{"choices": [{"message": {"role": "assistant", "content": "没有工具也能答"}}]}]
        captured: list[dict] = []
        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/v1",
            "",
            "fake-model",
            [{"role": "user", "content": "hi"}],
            [bad],
            request_fn=self._fake_request(responses, captured),
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["content"], "没有工具也能答")
        # 没有可用工具时请求里不带 tools
        self.assertNotIn("tools", captured[0]["payload"])
        self.assertTrue(result["server_errors"])


class DirectModelWebIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_env = os.environ.get("AGENT_ROUTER_HOME")
        cls._old_key_env = {}
        for preset in providers.PRESETS.values():
            if preset.key_env:
                cls._old_key_env[preset.key_env] = os.environ.pop(preset.key_env, None)
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.data = Path(cls.tmp.name) / "data"
        cls.data.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(cls.data)
        cls.responses = [
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_web_1",
                                    "type": "function",
                                    "function": {
                                        "name": "mock__add",
                                        "arguments": '{"a": 20, "b": 22}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
            {"choices": [{"message": {"role": "assistant", "content": "答案是 42"}}]},
        ]
        cls.captured: list[dict] = []
        handler = _fake_model_handler_factory(cls.responses, cls.captured)
        cls.model_server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.model_port = cls.model_server.server_address[1]
        cls.model_thread = threading.Thread(
            target=cls.model_server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        cls.model_thread.start()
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
        cls.model_server.shutdown()
        cls.model_server.server_close()
        cls.model_thread.join(timeout=5)
        if cls._old_env is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = cls._old_env
        for name, old in cls._old_key_env.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        mcp_client.clear_cache()
        cls.tmp.cleanup()

    def _request(self, method: str, path: str, payload=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=15)
        try:
            headers = {}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            data = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, data, raw
        finally:
            conn.close()

    def _wait_task(self, tid: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            conn = db.connect(self.data / "agent-router.db")
            try:
                task = db.get_task(conn, tid)
            finally:
                conn.close()
            if task:
                last = task
                if task.get("status") not in ("queued", "running"):
                    return task
            time.sleep(0.05)
        raise AssertionError(f"任务没有在 {timeout} 秒内结束：{last}")

    def test_end_to_end_direct_agent_mcp_round_trip_records_message(self):
        mcp_client.clear_cache()
        self.captured.clear()
        cfg = {
            "cli": "claude",
            "provider": {
                "default": "openai",
                "providers": {
                    "openai": {
                        "label": "OpenAI",
                        "kind": "openai",
                        "base_url": "https://api.openai.com/v1",
                        "model": "gpt-test",
                        "api_key": "",
                    }
                },
            },
            "agents": [],
        }
        (self.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        # 清空旧 mcp 服务器 / 任务 / 会话，避免互相影响
        conn = db.connect(self.data / "agent-router.db")
        try:
            conn.execute("DELETE FROM mcp_servers")
            conn.execute("DELETE FROM tasks")
            conn.commit()
        finally:
            conn.close()

        status, data, raw = self._request(
            "POST",
            "/api/mcp/servers",
            {
                "name": "mock",
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(MOCK_SERVER)],
                "env": {},
                "enabled": True,
            },
        )
        self.assertEqual(status, 200, raw)
        mcp_id = data["server"]["id"]

        status, data, raw = self._request(
            "POST",
            "/api/agents",
            {
                "name": "直连小助手",
                "cli": "direct",
                "provider_id": "openai",
                "model": "fake-model",
                "base_url": f"http://127.0.0.1:{self.model_port}/v1",
                "api_key": "sk-test-12345678",
                "mcp_ids": [mcp_id],
            },
        )
        self.assertEqual(status, 200, raw)
        agent_id = data["agent"]["id"]

        status, data, raw = self._request("POST", "/api/sessions", {"title": "MCP 测试"})
        self.assertEqual(status, 201, raw)
        sid = data["session"]["id"]

        status, data, raw = self._request(
            "POST",
            f"/api/sessions/{sid}/messages",
            {"content": "请算 20+22", "agent_id": agent_id},
        )
        self.assertEqual(status, 201, raw)
        tid = data["task"]["id"]
        task = self._wait_task(tid)
        self.assertEqual(task["status"], "done", task)
        self.assertEqual(task["final_answer"], "答案是 42")
        self.assertEqual(task["tokens_out"], 0)

        # 模型请求里确实带了工具清单，第二次调用带回工具结果
        self.assertEqual(len(self.captured), 2)
        first_payload = self.captured[0]["payload"]
        self.assertEqual(first_payload["tools"][0]["function"]["name"], "mock__add")
        second_messages = self.captured[1]["payload"]["messages"]
        self.assertEqual(second_messages[-1]["role"], "tool")
        self.assertEqual(second_messages[-1]["content"], "42")

        # 会话消息里存了可渲染的工具调用记录
        status, data, raw = self._request("GET", f"/api/sessions/{sid}/messages")
        self.assertEqual(status, 200, raw)
        assistant = [m for m in data["messages"] if m["role"] == "assistant"][-1]
        self.assertEqual(assistant["content"], "答案是 42")
        calls = assistant["meta"].get("mcp_tool_calls")
        self.assertIsInstance(calls, list)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tool"], "add")
        self.assertEqual(calls[0]["result"], "42")
        self.assertEqual(calls[0]["server"], "mock")


# ---------------------------------------------------------------------------
# 前端静态检查
# ---------------------------------------------------------------------------


class McpUiStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")

    def test_index_has_mcp_settings_section_and_form(self):
        for needle in (
            'id="mcpPanel"',
            "MCP 服务器",
            'id="mcpServerList"',
            'id="mcpNewBtn"',
            'id="mcpFormBox"',
            'id="mcpName"',
            'id="mcpTransport"',
            'id="mcpCommand"',
            'id="mcpArgs"',
            'id="mcpEnv"',
            'id="mcpUrl"',
            'id="mcpEnabled"',
            'id="mcpSaveBtn"',
            'id="mcpCancelBtn"',
            "stdio",
            "HTTP",
        ):
            self.assertIn(needle, self.html, f"index.html 缺少 MCP 设置要素：{needle}")

    def test_agent_edit_has_mcp_tools_checks_and_cli_hint(self):
        for needle in (
            "MCP 工具",
            'id="agentEditMcpList"',
            "命令行智能体自己管 MCP，这里的设置只对直连模型的智能体生效",
        ):
            self.assertIn(needle, self.html, f"编辑智能体弹窗缺少：{needle}")

    def test_app_js_has_mcp_handlers_and_card_renderer(self):
        for needle in (
            '"/api/mcp/servers"',
            '"/test"',
            "loadMcpServers",
            "renderMcpServers",
            "openMcpForm",
            "saveMcpServer",
            "renderEditMcpList",
            "toggle.checked",
            "mcp_ids",
            "mcp_tool_calls",
            "renderMcpToolCards",
            "buildMcpToolCard",
            "🔧",
            "用时",
        ):
            self.assertIn(needle, self.js, f"app.js 缺少 MCP 逻辑：{needle}")
        self.assertNotIn("innerHTML", self.js)

    def test_css_has_mcp_styles_and_narrow_layout(self):
        for cls in (
            ".mcp-server-row",
            ".mcp-server-list",
            ".mcp-form-box",
            ".mcp-server-result",
            ".agent-mcp-item",
            ".mcp-tool-card",
            ".mcp-tool-summary",
            ".mcp-tool-pre",
        ):
            self.assertIn(cls, self.css, f"style.css 缺少样式：{cls}")
        self.assertIn(".mcp-server-actions .task-btn", self.css)


if __name__ == "__main__":
    unittest.main()

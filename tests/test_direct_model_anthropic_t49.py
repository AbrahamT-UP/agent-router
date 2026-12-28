"""T49 验收：直连模型支持 Anthropic 协议（工具往返、轮数上限、中文报错、usage、DeepSeek 预设）。

外部模型接口用本机临时 http.server 打桩；MCP 工具用 tests/mock_mcp_server.py 真子进程。
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_router import (  # noqa: E402
    db,
    direct_model,
    executor,
    mcp_client,
    providers,
)

MOCK_SERVER = Path(__file__).resolve().with_name("mock_mcp_server.py")


def make_stdio_server(name: str = "mock", server_id: str = "mcp_mock") -> dict:
    return {
        "id": server_id,
        "name": name,
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(MOCK_SERVER)],
        "env": {"MOCK_T49_ENV": "hello-t49"},
        "url": "",
        "enabled": True,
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


def _anthropic_tool_response(tool_id: str, name: str, args: dict, usage=None) -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "deepseek-v4-flash",
        "content": [
            {"type": "text", "text": "我来调用工具"},
            {"type": "tool_use", "id": tool_id, "name": name, "input": args},
        ],
        "stop_reason": "tool_use",
        "usage": usage or {"input_tokens": 11, "output_tokens": 4},
    }


def _anthropic_text_response(text: str, usage=None) -> dict:
    return {
        "id": "msg_2",
        "type": "message",
        "role": "assistant",
        "model": "deepseek-v4-flash",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "usage": usage or {"input_tokens": 20, "output_tokens": 6},
    }


def _fake_anthropic_handler_factory(responses: list[dict], captured: list[dict]):
    """返回 HTTP handler 类：记录路径/请求头/请求体，按顺序吐出 responses。"""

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


class AnthropicToolLoopTest(unittest.TestCase):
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

    def test_tool_use_round_trip_and_usage(self):
        responses = [
            _anthropic_tool_response(
                "toolu_abc", "mock__add", {"a": 2, "b": 3}, {"input_tokens": 11, "output_tokens": 4}
            ),
            _anthropic_text_response("结果是 5", {"input_tokens": 20, "output_tokens": 6}),
        ]
        captured: list[dict] = []
        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/anthropic",
            "sk-ant-test",
            "deepseek-v4-flash",
            [
                {"role": "system", "content": "你是一个算术助手"},
                {"role": "user", "content": "算一下 2+3"},
            ],
            [self.server],
            request_fn=self._fake_request(responses, captured),
            protocol="anthropic",
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["content"], "结果是 5")
        self.assertEqual(result["tokens_in"], 31)
        self.assertEqual(result["tokens_out"], 10)
        self.assertEqual(result["rounds"], 1)
        self.assertEqual(len(result["tool_calls"]), 1)
        record = result["tool_calls"][0]
        self.assertEqual(record["server"], "mock")
        self.assertEqual(record["tool"], "add")
        self.assertEqual(record["name"], "mock__add")
        self.assertEqual(record["result"], "5")
        self.assertEqual(record["arguments"], {"a": 2, "b": 3})

        self.assertEqual(len(captured), 2)
        first = captured[0]
        self.assertEqual(first["url"], "http://127.0.0.1:9/anthropic/v1/messages")
        self.assertEqual(first["headers"].get("x-api-key"), "sk-ant-test")
        self.assertEqual(first["headers"].get("anthropic-version"), "2023-06-01")
        payload = first["payload"]
        self.assertEqual(payload["model"], "deepseek-v4-flash")
        self.assertEqual(payload["max_tokens"], direct_model.ANTHROPIC_MAX_TOKENS)
        self.assertEqual(payload["system"], "你是一个算术助手")
        self.assertEqual(payload["messages"], [{"role": "user", "content": "算一下 2+3"}])
        tool_def = payload["tools"][0]
        self.assertEqual(tool_def["name"], "mock__add")
        self.assertEqual(tool_def["description"], "把两个数相加")
        self.assertIn("properties", tool_def["input_schema"])
        self.assertNotIn("type", tool_def)

        second = captured[1]["payload"]
        roles = [m["role"] for m in second["messages"]]
        self.assertEqual(roles, ["user", "assistant", "user"])
        assistant_blocks = second["messages"][1]["content"]
        tool_use_blocks = [b for b in assistant_blocks if b.get("type") == "tool_use"]
        self.assertEqual(len(tool_use_blocks), 1)
        self.assertEqual(tool_use_blocks[0]["id"], "toolu_abc")
        self.assertEqual(tool_use_blocks[0]["name"], "mock__add")
        self.assertEqual(tool_use_blocks[0]["input"], {"a": 2, "b": 3})
        result_blocks = second["messages"][2]["content"]
        self.assertEqual(
            result_blocks,
            [{"type": "tool_result", "tool_use_id": "toolu_abc", "content": "5"}],
        )

    def test_stops_after_max_8_tool_rounds(self):
        responses = [_anthropic_tool_response("toolu_loop", "mock__echo", {"text": "再来"})]
        captured: list[dict] = []
        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/anthropic",
            "",
            "fake-model",
            [{"role": "user", "content": "无限循环"}],
            [self.server],
            request_fn=self._fake_request(responses, captured),
            protocol="anthropic",
        )
        self.assertFalse(result["ok"])
        self.assertIn("8 轮", result["error"])
        self.assertIn("超过", result["error"])
        self.assertEqual(result["rounds"], 8)
        self.assertEqual(len(result["tool_calls"]), 8)
        # 8 轮工具调用 + 第 9 次模型响应仍要调工具 → 停下
        self.assertEqual(len(captured), 9)

    def test_upstream_errors_are_chinese(self):
        def _raise_401(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                {},
                io.BytesIO(
                    b'{"type":"error","error":{"type":"authentication_error","message":"invalid x-api-key"}}'
                ),
            )

        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/anthropic",
            "bad-key",
            "fake-model",
            [{"role": "user", "content": "hi"}],
            [self.server],
            request_fn=_raise_401,
            protocol="anthropic",
        )
        self.assertFalse(result["ok"])
        self.assertIn("401", result["error"])
        self.assertIn("API Key", result["error"])

        def _raise_500(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url,
                500,
                "Internal Server Error",
                {},
                io.BytesIO(
                    b'{"type":"error","error":{"type":"api_error","message":"upstream overloaded"}}'
                ),
            )

        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/anthropic",
            "",
            "fake-model",
            [{"role": "user", "content": "hi"}],
            [self.server],
            request_fn=_raise_500,
            protocol="anthropic",
        )
        self.assertFalse(result["ok"])
        self.assertIn("HTTP 500", result["error"])
        self.assertIn("模型接口返回", result["error"])

        def _raise_tools_unsupported(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"type":"error","error":{"message":"tools are not supported"}}'),
            )

        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/anthropic",
            "",
            "fake-model",
            [{"role": "user", "content": "hi"}],
            [self.server],
            request_fn=_raise_tools_unsupported,
            protocol="anthropic",
        )
        self.assertFalse(result["ok"])
        self.assertIn("这个模型不支持工具调用", result["error"])

    def test_http_server_stub_round_trip(self):
        responses = [
            _anthropic_tool_response("toolu_http", "mock__add", {"a": 40, "b": 2}),
            _anthropic_text_response("42"),
        ]
        captured: list[dict] = []
        httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), _fake_anthropic_handler_factory(responses, captured)
        )
        port = httpd.server_address[1]
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        try:
            result = direct_model.run_tool_loop(
                f"http://127.0.0.1:{port}/anthropic",
                "sk-http-key",
                "deepseek-v4-flash",
                [{"role": "user", "content": "40+2"}],
                [self.server],
                protocol="anthropic",
            )
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["content"], "42")
        self.assertEqual(result["tokens_in"], 31)
        self.assertEqual(result["tokens_out"], 10)
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0]["path"], "/anthropic/v1/messages")
        self.assertEqual(captured[0]["headers"].get("x-api-key"), "sk-http-key")
        self.assertEqual(captured[0]["headers"].get("anthropic-version"), "2023-06-01")
        self.assertEqual(captured[0]["payload"]["tools"][0]["name"], "mock__add")
        last_blocks = captured[1]["payload"]["messages"][-1]["content"]
        self.assertEqual(last_blocks[0]["content"], "42")
        self.assertEqual(last_blocks[0]["type"], "tool_result")

    def test_build_anthropic_messages_system_and_alternation(self):
        system, messages = direct_model.build_anthropic_messages(
            [
                {"role": "system", "content": "系统一"},
                {"role": "user", "content": "第一句"},
                {"role": "system", "content": "系统二"},
                {"role": "user", "content": "第二句"},
                {"role": "assistant", "content": "纯文字回答"},
                {"role": "user", "content": "继续"},
            ]
        )
        self.assertEqual(system, "系统一\n\n系统二")
        self.assertEqual(
            messages,
            [
                {"role": "user", "content": "第一句\n\n第二句"},
                {"role": "assistant", "content": "纯文字回答"},
                {"role": "user", "content": "继续"},
            ],
        )

    def test_unknown_protocol_returns_chinese_error(self):
        result = direct_model.run_tool_loop(
            "http://127.0.0.1:9/anthropic",
            "",
            "fake-model",
            [{"role": "user", "content": "hi"}],
            [],
            protocol="gemini",
        )
        self.assertFalse(result["ok"])
        self.assertIn("不支持", result["error"])
        self.assertIn("gemini", result["error"])


class DeepSeekPresetDirectTest(unittest.TestCase):
    """DeepSeek 内置预设 kind=anthropic 时，直连模型智能体（带 MCP）也能跑通。"""

    def setUp(self):
        self._old_home = os.environ.get("AGENT_ROUTER_HOME")
        self._old_key_env = {}
        for preset in providers.PRESETS.values():
            if preset.key_env:
                self._old_key_env[preset.key_env] = os.environ.pop(preset.key_env, None)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        os.environ["AGENT_ROUTER_HOME"] = str(self.data)
        mcp_client.clear_cache()
        self.captured: list[dict] = []

    def tearDown(self):
        mcp_client.clear_cache()
        if self._old_home is None:
            os.environ.pop("AGENT_ROUTER_HOME", None)
        else:
            os.environ["AGENT_ROUTER_HOME"] = self._old_home
        for name, old in self._old_key_env.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        self.tmp.cleanup()

    def test_deepseek_anthropic_preset_direct_agent_with_mcp_round_trip(self):
        responses = [
            _anthropic_tool_response(
                "toolu_ds", "mock__add", {"a": 20, "b": 22}, {"input_tokens": 10, "output_tokens": 3}
            ),
            _anthropic_text_response("答案是 42", {"input_tokens": 25, "output_tokens": 5}),
        ]
        httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), _fake_anthropic_handler_factory(responses, self.captured)
        )
        port = httpd.server_address[1]
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        db_path = self.data / "agent-router.db"
        try:
            cfg = {
                "cli": "claude",
                "provider": {
                    "default": "deepseek",
                    "providers": {
                        "deepseek": {
                            "label": "DeepSeek",
                            "kind": "anthropic",
                            "base_url": f"http://127.0.0.1:{port}/anthropic",
                            "model": "deepseek-v4-flash",
                            "api_key": "sk-deepseek-test",
                        }
                    },
                },
                "agents": [],
            }
            (self.data / "config.json").write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            conn = db.connect(db_path)
            try:
                mcp_id = db.create_mcp_server(
                    conn,
                    "mock",
                    "stdio",
                    sys.executable,
                    [str(MOCK_SERVER)],
                    {"MOCK_T49_ENV": "x"},
                )
                sid = db.create_session(conn, "T49 会话")
                db.add_message(conn, sid, "user", "上一句")
                db.add_message(conn, sid, "assistant", "上一答")
                current_mid = db.add_message(conn, sid, "user", "请算 20+22")
            finally:
                conn.close()

            agent = {
                "id": "ag_deepseek49",
                "name": "DeepSeek 直连助手",
                "cli": "direct",
                "provider_id": "deepseek",
                "model": "",
                "base_url": "",
                "api_key": "",
                "mcp_ids": json.dumps([mcp_id], ensure_ascii=False),
            }
            task = {
                "id": "t_t49",
                "session_id": sid,
                "meta": {"from_message": current_mid},
            }
            result = executor._run_direct_model_task(
                str(db_path), task, agent, "请算 20+22"
            )
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

        self.assertEqual(result["status"], "done", result)
        self.assertEqual(result["answer"], "答案是 42")
        self.assertEqual(result["error"], "")
        self.assertEqual(result["tokens_in"], 35)
        self.assertEqual(result["tokens_out"], 8)
        self.assertEqual(len(result["tool_calls"]), 1)
        self.assertEqual(result["tool_calls"][0]["tool"], "add")
        self.assertEqual(result["tool_calls"][0]["result"], "42")

        self.assertEqual(len(self.captured), 2)
        first = self.captured[0]
        self.assertEqual(first["path"], "/anthropic/v1/messages")
        self.assertEqual(first["headers"].get("x-api-key"), "sk-deepseek-test")
        self.assertEqual(first["headers"].get("anthropic-version"), "2023-06-01")
        payload = first["payload"]
        self.assertEqual(payload["model"], "deepseek-v4-flash")
        self.assertEqual(payload["tools"][0]["name"], "mock__add")
        self.assertEqual(
            payload["messages"],
            [
                {"role": "user", "content": "上一句"},
                {"role": "assistant", "content": "上一答"},
                {"role": "user", "content": "请算 20+22"},
            ],
        )
        second = self.captured[1]["payload"]
        tool_result = second["messages"][-1]["content"][0]
        self.assertEqual(tool_result["type"], "tool_result")
        self.assertEqual(tool_result["tool_use_id"], "toolu_ds")
        self.assertEqual(tool_result["content"], "42")

    def test_unknown_kind_gives_chinese_error(self):
        cfg = {
            "cli": "claude",
            "provider": {
                "default": "deepseek",
                "providers": {
                    "deepseek": {
                        "label": "DeepSeek",
                        "kind": "gemini",
                        "base_url": "http://127.0.0.1:9",
                        "model": "m",
                        "api_key": "sk-test-12345678",
                    }
                },
            },
            "agents": [],
        }
        (self.data / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        result = executor._run_direct_model_task(
            str(self.data / "agent-router.db"),
            {"id": "t_bad", "session_id": "", "meta": {}},
            {
                "id": "ag_bad",
                "name": "坏协议",
                "cli": "direct",
                "provider_id": "deepseek",
                "model": "",
                "base_url": "",
                "api_key": "",
            },
            "你好",
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("直连模型只支持", result["error"])
        self.assertIn("gemini", result["error"])


class DirectModelAnthropicHelperTest(unittest.TestCase):
    def test_anthropic_messages_url_variants(self):
        cases = {
            "https://api.anthropic.com": "https://api.anthropic.com/v1/messages",
            "https://api.anthropic.com/": "https://api.anthropic.com/v1/messages",
            "https://api.anthropic.com/v1": "https://api.anthropic.com/v1/messages",
            "https://api.deepseek.com/anthropic": "https://api.deepseek.com/anthropic/v1/messages",
            "https://api.deepseek.com/anthropic/v1": "https://api.deepseek.com/anthropic/v1/messages",
            "https://x.test/v1/messages": "https://x.test/v1/messages",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(direct_model.anthropic_messages_url(raw), expected)
        with self.assertRaises(direct_model.DirectModelError):
            direct_model.anthropic_messages_url("not-a-url")

    def test_direct_chat_messages_keeps_history_for_anthropic(self):
        # 直接验证历史消息整理：Anthropic 下保留 user / assistant 纯文字
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = Path(tmp) / "agent-router.db"
            conn = db.connect(db_path)
            try:
                sid = db.create_session(conn, "历史")
                db.add_message(conn, sid, "user", "旧问题")
                db.add_message(conn, sid, "assistant", "旧回答")
                current = db.add_message(conn, sid, "user", "新问题")
            finally:
                conn.close()
            task = {"session_id": sid, "meta": {}}
            messages = executor._direct_chat_messages(
                str(db_path), task, {"from_message": current}, "新问题", "anthropic"
            )
            self.assertEqual(
                messages,
                [
                    {"role": "user", "content": "旧问题"},
                    {"role": "assistant", "content": "旧回答"},
                    {"role": "user", "content": "新问题"},
                ],
            )
            system, converted = direct_model.build_anthropic_messages(messages)
            self.assertEqual(system, "")
            self.assertEqual(converted, messages)


if __name__ == "__main__":
    unittest.main()

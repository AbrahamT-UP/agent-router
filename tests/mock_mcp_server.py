#!/usr/bin/env python3
"""T48 测试用的 mock MCP stdio 服务器（每行一条 JSON-RPC）。

提供的工具：
- add(a, b)：两个数相加
- echo(text)：原样返回
- long(length)：返回指定长度的长文本（测 2000 字截断）
- env(name)：读取环境变量（测 env 配置传递）
"""

from __future__ import annotations

import json
import os
import sys


def _send(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _ok(req_id, result) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "result": result})


def _err(req_id, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


TOOLS = [
    {
        "name": "add",
        "description": "把两个数相加",
        "inputSchema": {
            "type": "object",
            "properties": {
                "a": {"type": "number", "description": "第一个数"},
                "b": {"type": "number", "description": "第二个数"},
            },
            "required": ["a", "b"],
        },
    },
    {
        "name": "echo",
        "description": "原样返回输入文本",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "long",
        "description": "返回指定长度的长文本",
        "inputSchema": {
            "type": "object",
            "properties": {"length": {"type": "number"}},
        },
    },
    {
        "name": "env",
        "description": "读取一个环境变量",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
        },
    },
]


def _call_tool(name: str, arguments: dict) -> dict:
    args = arguments if isinstance(arguments, dict) else {}
    if name == "add":
        try:
            value = float(args.get("a", 0)) + float(args.get("b", 0))
            if value.is_integer():
                value = int(value)
        except (TypeError, ValueError):
            return {"content": [{"type": "text", "text": "参数不是数字"}], "isError": True}
        return {"content": [{"type": "text", "text": str(value)}]}
    if name == "echo":
        return {"content": [{"type": "text", "text": str(args.get("text", ""))}]}
    if name == "long":
        try:
            length = int(args.get("length", 2500))
        except (TypeError, ValueError):
            length = 2500
        length = max(0, min(length, 20000))
        return {"content": [{"type": "text", "text": "字" * length}]}
    if name == "env":
        env_name = str(args.get("name") or "")
        return {"content": [{"type": "text", "text": str(os.environ.get(env_name, ""))}]}
    return {"content": [{"type": "text", "text": f"没找到工具：{name}"}], "isError": True}


def main() -> int:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(message, dict):
            continue
        method = message.get("method")
        req_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        # 通知没有 id，不需要回复
        if req_id is None:
            continue
        if method == "initialize":
            _ok(
                req_id,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "mock-mcp", "version": "1.0.0"},
                },
            )
        elif method == "tools/list":
            _ok(req_id, {"tools": TOOLS})
        elif method == "tools/call":
            result = _call_tool(str(params.get("name") or ""), params.get("arguments") or {})
            _ok(req_id, result)
        else:
            _err(req_id, -32601, f"不认识的方法：{method}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

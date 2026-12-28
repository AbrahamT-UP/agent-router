"""T48 MCP 客户端（纯标准库）：stdio 子进程与 Streamable HTTP 两种传输。

要点：
- JSON-RPC 2.0；stdio 按 MCP 规范每行一条 JSON（stdin/stdout），握手超时 30 秒；
- HTTP 用 POST，Accept 同时声明 application/json 和 text/event-stream，
  响应可能是普通 JSON 或 SSE（data: 行），服务端给 Mcp-Session-Id 就带上续会话；
- 每个服务器的连接/工具清单在内存里缓存 30 分钟（带线程锁）；
- 所有用户可见错误都是中文，任何调用失败都不该把整个 web 服务拖死。
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from . import __version__

# 协议版本与握手/请求超时（秒）
PROTOCOL_VERSION = "2024-11-05"
HANDSHAKE_TIMEOUT = 30.0
REQUEST_TIMEOUT = 60.0
TOOL_CALL_TIMEOUT = 120.0
# 连接与工具清单缓存 30 分钟
CACHE_TTL_SECONDS = 30 * 60.0
# 工具调用记录里结果摘要最多保留的字符数
TOOL_RESULT_MAX_CHARS = 2000
TOOL_RESULT_TRUNCATED_SUFFIX = "…已截断"


class McpError(Exception):
    """MCP 调用失败（消息是给用户看的中文）。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = status


def _label(server: dict) -> str:
    return str((server or {}).get("name") or (server or {}).get("id") or "未命名")


def _error_start_failed(name: str, reason: str) -> McpError:
    return McpError(f"MCP 服务器「{name}」启动失败：{reason}")


def _error_handshake_timeout(name: str) -> McpError:
    return McpError(f"MCP 服务器「{name}」握手超时")


def _error_invalid_json(name: str) -> McpError:
    return McpError(f"MCP 服务器「{name}」返回的不是合法的 JSON")


def _error_rpc(name: str, detail: str) -> McpError:
    return McpError(f"MCP 服务器「{name}」返回错误：{detail}")


def _error_process_dead(name: str, tail: str = "") -> McpError:
    extra = f"（{tail}）" if tail else ""
    return McpError(f"MCP 服务器「{name}」进程已退出{extra}")


def _preview(text: Any, limit: int = 300) -> str:
    value = str(text or "").strip().replace("\r", " ")
    if len(value) > limit:
        return value[:limit] + "…"
    return value


class _BaseConnection:
    """连接层的公共逻辑：握手、列工具、调工具。"""

    def __init__(self, server: dict):
        self.server = dict(server or {})
        self.name = _label(self.server)
        self._next_id = 0
        self._id_lock = threading.Lock()
        self._req_lock = threading.RLock()

    def _allocate_id(self) -> int:
        with self._id_lock:
            self._next_id += 1
            return self._next_id

    # 由子类实现
    def _rpc(self, method: str, params: dict | None, timeout: float, timeout_label: str) -> Any:
        raise NotImplementedError

    def _notify(self, method: str, params: dict | None = None) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def handshake(self) -> None:
        """initialize → notifications/initialized；握手超时统一给中文提示。"""
        try:
            self._rpc(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "agent-router", "version": __version__},
                },
                HANDSHAKE_TIMEOUT,
                "握手",
            )
            self._notify("notifications/initialized", {})
        except McpError:
            # 握手失败（尤其超时）要把子进程杀掉，别留孤儿进程
            try:
                self.close()
            except Exception:
                pass
            raise
        except Exception as exc:  # 兜底：绝不把英文堆栈抛给界面
            try:
                self.close()
            except Exception:
                pass
            raise _error_start_failed(self.name, str(exc)) from exc

    def list_tools(self) -> list[dict]:
        result = self._rpc("tools/list", {}, REQUEST_TIMEOUT, "列工具")
        if not isinstance(result, dict):
            return []
        tools = result.get("tools")
        if not isinstance(tools, list):
            return []
        out: list[dict] = []
        for item in tools:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            schema = item.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            out.append(
                {
                    "name": name,
                    "description": str(item.get("description") or ""),
                    "inputSchema": schema,
                }
            )
        return out

    def call_tool(self, tool_name: str, arguments: dict | None = None) -> str:
        try:
            result = self._rpc(
                "tools/call",
                {
                    "name": str(tool_name),
                    "arguments": arguments if isinstance(arguments, dict) else {},
                },
                TOOL_CALL_TIMEOUT,
                "调工具",
            )
        except McpError:
            raise
        except Exception as exc:
            raise McpError(f"MCP 服务器「{self.name}」调用工具 {tool_name} 失败：{exc}") from exc
        return extract_tool_result(result)


class McpStdioConnection(_BaseConnection):
    """stdio 传输：subprocess 启动，每行一条 JSON 读写。"""

    def __init__(self, server: dict):
        super().__init__(server)
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue = queue.Queue()
        self._stderr_tail: list[str] = []
        self._closed = False
        self._start_process()

    def _start_process(self) -> None:
        command = str(self.server.get("command") or "").strip()
        args = self.server.get("args")
        args = args if isinstance(args, list) else []
        argv = [command] + [str(a) for a in args]
        if not command:
            raise _error_start_failed(self.name, "没有填写命令")
        # 先找可执行文件，缺命令时给专门的中文提示
        resolved = None
        if os.sep in command or (os.altsep and os.altsep in command):
            expanded = os.path.expanduser(command)
            if os.path.isfile(expanded):
                resolved = expanded
        else:
            resolved = shutil.which(command)
        if not resolved:
            raise _error_start_failed(
                self.name, f"找不到命令 {command}（文件不存在或不在 PATH 里）"
            )
        env = dict(os.environ)
        extra_env = self.server.get("env")
        if isinstance(extra_env, dict):
            for key, value in extra_env.items():
                if str(key).strip():
                    env[str(key)] = str(value if value is not None else "")
        popen_kwargs: dict = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True
        try:
            self._proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                **popen_kwargs,
            )
        except FileNotFoundError as exc:
            raise _error_start_failed(self.name, f"找不到命令 {command}（{exc}）") from exc
        except PermissionError as exc:
            raise _error_start_failed(self.name, f"没有权限执行 {command}（{exc}）") from exc
        except OSError as exc:
            raise _error_start_failed(self.name, f"无法启动 {command}（{exc}）") from exc
        except Exception as exc:
            raise _error_start_failed(self.name, str(exc)) from exc
        threading.Thread(
            target=self._read_stdout, name=f"mcp-stdout-{self.name}", daemon=True
        ).start()
        threading.Thread(
            target=self._read_stderr, name=f"mcp-stderr-{self.name}", daemon=True
        ).start()

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            self._lines.put(None)
            return
        try:
            while True:
                raw = proc.stdout.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                self._lines.put(text)
        except Exception:
            pass
        finally:
            self._lines.put(None)

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                raw = proc.stderr.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").strip()
                if text:
                    self._stderr_tail.append(text)
                    if len(self._stderr_tail) > 20:
                        self._stderr_tail.pop(0)
        except Exception:
            pass

    def _stderr_text(self) -> str:
        return _preview("；".join(self._stderr_tail[-3:]), 200)

    def _send(self, payload: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or self._closed:
            raise _error_process_dead(self.name, self._stderr_text())
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise _error_process_dead(self.name, self._stderr_text() or str(exc)) from exc

    def _timeout_error(self, timeout_label: str) -> McpError:
        if timeout_label == "握手":
            return _error_handshake_timeout(self.name)
        return McpError(f"MCP 服务器「{self.name}」{timeout_label}超时")

    def _rpc(self, method: str, params: dict | None, timeout: float, timeout_label: str) -> Any:
        with self._req_lock:
            req_id = self._allocate_id()
            payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                payload["params"] = params
            self._send(payload)
            deadline = time.monotonic() + max(0.05, float(timeout))
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._timeout_error(timeout_label)
                try:
                    raw = self._lines.get(timeout=remaining)
                except queue.Empty:
                    raise self._timeout_error(timeout_label)
                if raw is None:
                    raise _error_process_dead(self.name, self._stderr_text())
                try:
                    message = json.loads(raw)
                except (TypeError, ValueError) as exc:
                    raise _error_invalid_json(self.name) from exc
                if not isinstance(message, dict):
                    raise _error_invalid_json(self.name)
                # 通知或服务器发来的请求（没有我们等的结果）先跳过
                if message.get("id") != req_id:
                    continue
                if "error" in message and message.get("error") is not None:
                    err = message.get("error")
                    if isinstance(err, dict):
                        detail = str(err.get("message") or json.dumps(err, ensure_ascii=False))
                    else:
                        detail = str(err)
                    raise _error_rpc(self.name, detail)
                return message.get("result")

    def _notify(self, method: str, params: dict | None = None) -> None:
        with self._req_lock:
            payload = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                payload["params"] = params
            self._send(payload)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass


def parse_sse_messages(text: str, name: str = "") -> list[Any]:
    """解析 SSE 文本（data: 行，一条事件可能多行 data），返回所有 JSON 消息。"""
    messages: list[Any] = []
    data_lines: list[str] = []

    def flush() -> None:
        if not data_lines:
            return
        payload = "\n".join(data_lines).strip()
        data_lines.clear()
        if not payload or payload == "[DONE]":
            return
        try:
            messages.append(json.loads(payload))
        except (TypeError, ValueError) as exc:
            raise _error_invalid_json(name) from exc

    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            flush()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line.startswith("event:") or line.startswith("id:") or line.startswith("retry:"):
            continue
    flush()
    return messages


class McpHttpConnection(_BaseConnection):
    """Streamable HTTP 传输：POST JSON-RPC，兼容 JSON / SSE 响应。"""

    def __init__(self, server: dict):
        super().__init__(server)
        self.url = str(self.server.get("url") or "").strip()
        self._session_id = ""
        if not re.match(r"^https?://", self.url, re.IGNORECASE):
            raise _error_start_failed(self.name, "URL 要以 http:// 或 https:// 开头")

    def _post(self, payload: dict, timeout: float, timeout_label: str):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=max(0.05, float(timeout))) as resp:
                raw = resp.read()
                resp_headers = resp.headers
                status = getattr(resp, "status", 200)
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace")
            except Exception:
                detail = ""
            raise McpError(
                f"MCP 服务器「{self.name}」返回错误（HTTP {exc.code}）：{_preview(detail, 200)}"
            ) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                if timeout_label == "握手":
                    raise _error_handshake_timeout(self.name) from exc
                raise McpError(f"MCP 服务器「{self.name}」{timeout_label}超时") from exc
            raise McpError(f"MCP 服务器「{self.name}」连接失败：{reason}") from exc
        except TimeoutError as exc:
            if timeout_label == "握手":
                raise _error_handshake_timeout(self.name) from exc
            raise McpError(f"MCP 服务器「{self.name}」{timeout_label}超时") from exc
        except Exception as exc:
            lowered = str(exc).lower()
            if "timed out" in lowered or "timeout" in lowered:
                if timeout_label == "握手":
                    raise _error_handshake_timeout(self.name) from exc
                raise McpError(f"MCP 服务器「{self.name}」{timeout_label}超时") from exc
            raise McpError(f"MCP 服务器「{self.name}」请求失败：{exc}") from exc

        try:
            session = resp_headers.get("Mcp-Session-Id") if resp_headers is not None else None
        except Exception:
            session = None
        if session:
            self._session_id = str(session).strip()

        if status == 202 or not raw:
            return None
        try:
            text = raw.decode("utf-8", errors="replace")
        except Exception as exc:
            raise _error_invalid_json(self.name) from exc
        try:
            content_type = str(resp_headers.get("Content-Type") or "").lower()
        except Exception:
            content_type = ""
        stripped = text.lstrip()
        if "text/event-stream" in content_type or stripped.startswith(("data:", "event:", ":")):
            return parse_sse_messages(text, self.name)
        try:
            return json.loads(text)
        except (TypeError, ValueError) as exc:
            raise _error_invalid_json(self.name) from exc

    @staticmethod
    def _pick_response(data: Any, req_id: int | None, name: str):
        if req_id is None:
            return None
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("id") == req_id:
                if item.get("error") is not None:
                    err = item.get("error")
                    detail = (
                        str(err.get("message") or json.dumps(err, ensure_ascii=False))
                        if isinstance(err, dict)
                        else str(err)
                    )
                    raise _error_rpc(name, detail)
                return item.get("result")
        # 某些服务端返回的通知里没有 id，找最后一个有 result/error 的字典兜底
        for item in reversed(items):
            if isinstance(item, dict) and ("result" in item or "error" in item):
                if item.get("error") is not None:
                    err = item.get("error")
                    detail = (
                        str(err.get("message") or json.dumps(err, ensure_ascii=False))
                        if isinstance(err, dict)
                        else str(err)
                    )
                    raise _error_rpc(name, detail)
                return item.get("result")
        return None

    def _rpc(self, method: str, params: dict | None, timeout: float, timeout_label: str) -> Any:
        with self._req_lock:
            req_id = self._allocate_id()
            payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                payload["params"] = params
            data = self._post(payload, timeout, timeout_label)
            if data is None:
                return None
            return self._pick_response(data, req_id, self.name)

    def _notify(self, method: str, params: dict | None = None) -> None:
        with self._req_lock:
            payload: dict = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                payload["params"] = params
            self._post(payload, REQUEST_TIMEOUT, "发通知")

    def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# 连接 / 工具清单缓存（30 分钟过期 + 线程锁）
# ---------------------------------------------------------------------------

_cache_lock = threading.Lock()
_cache: dict[str, dict] = {}
_key_locks_guard = threading.Lock()
_key_locks: dict[str, threading.Lock] = {}
# 测试可注入连接工厂：factory(server) -> 连接对象
_connection_factory: Callable[[dict], _BaseConnection] | None = None


def set_connection_factory(factory: Callable[[dict], _BaseConnection] | None) -> None:
    """测试注入用：替换真正的子进程 / HTTP 连接。"""
    global _connection_factory
    _connection_factory = factory


def _fingerprint(server: dict) -> str:
    try:
        return json.dumps(
            {
                "transport": server.get("transport") or "stdio",
                "command": server.get("command") or "",
                "args": server.get("args") if isinstance(server.get("args"), list) else [],
                "env": server.get("env") if isinstance(server.get("env"), dict) else {},
                "url": server.get("url") or "",
            },
            sort_keys=True,
            ensure_ascii=False,
        )
    except Exception:
        return str(server)


def _cache_key(server: dict) -> str:
    return str(server.get("id") or "") + "|" + _fingerprint(server)


def _server_key_lock(key: str) -> threading.Lock:
    with _key_locks_guard:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


def _make_connection(server: dict) -> _BaseConnection:
    if _connection_factory is not None:
        return _connection_factory(server)
    transport = str(server.get("transport") or "stdio").strip().lower()
    if transport == "http":
        return McpHttpConnection(server)
    if transport == "stdio":
        return McpStdioConnection(server)
    raise _error_start_failed(_label(server), f"不认识的传输方式 {transport}（只支持 stdio 或 http）")


def _close_entry(entry: dict) -> None:
    conn = entry.get("conn")
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def _get_session(server: dict) -> tuple[str, dict]:
    """拿到（必要时新建）缓存里的连接；握手失败关掉并抛中文错误。"""
    key = _cache_key(server)
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if entry is not None:
            if entry.get("expires", 0) > now:
                return key, entry
            _cache.pop(key, None)
            _close_entry(entry)
    lock = _server_key_lock(key)
    with lock:
        now = time.monotonic()
        with _cache_lock:
            entry = _cache.get(key)
            if entry is not None and entry.get("expires", 0) > now:
                return key, entry
            if entry is not None:
                _cache.pop(key, None)
                _close_entry(entry)
        conn = None
        try:
            conn = _make_connection(server)
            conn.handshake()
        except McpError:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            raise
        except Exception as exc:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            raise _error_start_failed(_label(server), str(exc)) from exc
        entry = {
            "conn": conn,
            "tools": None,
            "expires": time.monotonic() + CACHE_TTL_SECONDS,
            "fingerprint": _fingerprint(server),
        }
        with _cache_lock:
            _cache[key] = entry
        return key, entry


def invalidate_server(server_id: str) -> None:
    """服务器配置改/删后清掉它的连接与工具清单缓存。"""
    sid = str(server_id or "")
    with _cache_lock:
        keys = [k for k in _cache if k.startswith(sid + "|")]
        for key in keys:
            _close_entry(_cache.pop(key))
    with _key_locks_guard:
        for key in list(_key_locks):
            if key.startswith(sid + "|"):
                _key_locks.pop(key, None)


def clear_cache() -> None:
    """关闭并清空全部缓存连接（测试或退出时用）。"""
    with _cache_lock:
        for entry in _cache.values():
            _close_entry(entry)
        _cache.clear()
    with _key_locks_guard:
        _key_locks.clear()


atexit.register(clear_cache)


def list_tools(server: dict, *, use_cache: bool = True) -> list[dict]:
    """连接服务器（握手）并拿工具清单；清单随连接缓存 30 分钟。"""
    _key, entry = _get_session(server)
    with _cache_lock:
        cached = entry.get("tools")
    if use_cache and isinstance(cached, list):
        return cached
    conn = entry["conn"]
    try:
        with conn._req_lock:
            tools = conn.list_tools()
    except McpError:
        invalidate_server(str(server.get("id") or ""))
        raise
    except Exception as exc:
        invalidate_server(str(server.get("id") or ""))
        raise McpError(f"MCP 服务器「{_label(server)}」列工具失败：{exc}") from exc
    entry["tools"] = tools
    entry["expires"] = time.monotonic() + CACHE_TTL_SECONDS
    return tools


def call_tool(
    server: dict,
    tool_name: str,
    arguments: dict | None = None,
    *,
    timeout: float | None = None,
) -> str:
    """真正调用某个 MCP 工具，返回文本结果（出错抛中文 McpError）。"""
    _key, entry = _get_session(server)
    conn = entry["conn"]
    try:
        with conn._req_lock:
            if timeout is not None:
                result = conn._rpc(
                    "tools/call",
                    {
                        "name": str(tool_name),
                        "arguments": arguments if isinstance(arguments, dict) else {},
                    },
                    float(timeout),
                    "调工具",
                )
                return extract_tool_result(result)
            return conn.call_tool(tool_name, arguments)
    except McpError as exc:
        # 连接可能已经死了：清掉缓存，下次重新连
        if "进程已退出" in str(exc) or "连接失败" in str(exc):
            invalidate_server(str(server.get("id") or ""))
        raise
    except Exception as exc:
        invalidate_server(str(server.get("id") or ""))
        raise McpError(f"MCP 服务器「{_label(server)}」调用工具 {tool_name} 失败：{exc}") from exc


def extract_tool_result(result: Any) -> str:
    """从 MCP tools/call 的 result 里提取文本（content[].text 拼起来）。"""
    if isinstance(result, dict):
        content = result.get("content")
        parts: list[str] = []
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict):
                    if "text" in item:
                        parts.append(str(item.get("text") or ""))
                    else:
                        try:
                            parts.append(json.dumps(item, ensure_ascii=False))
                        except Exception:
                            parts.append(str(item))
                elif item is not None:
                    parts.append(str(item))
        if parts:
            return "\n".join(parts)
        if "structuredContent" in result:
            try:
                return json.dumps(result.get("structuredContent"), ensure_ascii=False)
            except Exception:
                return str(result.get("structuredContent"))
        try:
            return json.dumps(result, ensure_ascii=False)
        except Exception:
            return str(result)
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, ensure_ascii=False)
    except Exception:
        return str(result)


def truncate_tool_result(text: str, limit: int = TOOL_RESULT_MAX_CHARS) -> tuple[str, bool]:
    """结果超过 2000 字截断，并标上「…已截断」。"""
    value = str(text or "")
    if len(value) <= limit:
        return value, False
    return value[:limit] + TOOL_RESULT_TRUNCATED_SUFFIX, True


def test_server(server: dict) -> dict:
    """试连一个服务器：重新建立连接、握手、列工具；绝不抛异常。"""
    name = _label(server)
    conn = None
    try:
        conn = _make_connection(server)
        conn.handshake()
        tools = conn.list_tools()
        items = [
            {"name": str(t.get("name") or ""), "description": str(t.get("description") or "")}
            for t in tools
        ]
        return {
            "ok": True,
            "tools": items,
            "tool_count": len(items),
            "message": f"连接成功，共有 {len(items)} 个工具",
        }
    except McpError as exc:
        return {"ok": False, "error": str(exc), "message": str(exc), "tools": [], "tool_count": 0}
    except Exception as exc:
        msg = f"MCP 服务器「{name}」连接失败：{exc}"
        return {"ok": False, "error": msg, "message": msg, "tools": [], "tool_count": 0}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 工具名加服务器前缀，生成 OpenAI tools 清单
# ---------------------------------------------------------------------------

def _sanitize_tool_part(value: str, fallback: str = "tool") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "").strip()).strip("_")
    return cleaned or fallback


def tool_prefix(server: dict) -> str:
    return _sanitize_tool_part(str((server or {}).get("name") or ""), "mcp")


def build_tool_definitions(servers: list[dict]) -> tuple[list[dict], dict[str, dict], list[dict]]:
    """把多个 MCP 服务器的工具汇总成 OpenAI tools 格式。

    返回 (tools, mapping, errors)：
    - tools: [{"type":"function","function":{name,description,parameters}}]
    - mapping: 加前缀后的工具名 -> {"server": 服务器, "tool": 原始工具名}
    - errors: 连不上的服务器中文错误（不抛异常）
    """
    tools: list[dict] = []
    mapping: dict[str, dict] = {}
    errors: list[dict] = []
    used_prefixes: set[str] = set()
    for server in servers or []:
        if not isinstance(server, dict):
            continue
        if server.get("enabled") is False:
            continue
        try:
            server_tools = list_tools(server)
        except McpError as exc:
            errors.append({"server": _label(server), "error": str(exc)})
            continue
        except Exception as exc:
            errors.append(
                {
                    "server": _label(server),
                    "error": f"MCP 服务器「{_label(server)}」连接失败：{exc}",
                }
            )
            continue
        base_prefix = tool_prefix(server)
        prefix = base_prefix
        suffix = 2
        while prefix in used_prefixes:
            prefix = f"{base_prefix}_{suffix}"
            suffix += 1
        used_prefixes.add(prefix)
        for tool in server_tools:
            original = str(tool.get("name") or "").strip()
            if not original:
                continue
            clean_tool = _sanitize_tool_part(original, "tool")
            full_name = f"{prefix}__{clean_tool}"[:64]
            if full_name in mapping:
                continue
            description = str(tool.get("description") or "")
            schema = tool.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": full_name,
                        "description": description,
                        "parameters": schema,
                    },
                }
            )
            mapping[full_name] = {"server": server, "tool": original}
    return tools, mapping, errors


class McpClient:
    """面向单个服务器的一次性客户端包装（需要自己管理连接生命周期时用）。"""

    def __init__(self, server: dict):
        self.server = dict(server or {})
        self._conn: _BaseConnection | None = None

    def connect(self) -> "McpClient":
        if self._conn is None:
            conn = _make_connection(self.server)
            try:
                conn.handshake()
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                raise
            self._conn = conn
        return self

    # 兼容常见叫法
    initialize = connect

    def list_tools(self) -> list[dict]:
        if self._conn is None:
            self.connect()
        assert self._conn is not None
        return self._conn.list_tools()

    def call_tool(self, tool_name: str, arguments: dict | None = None) -> str:
        if self._conn is None:
            self.connect()
        assert self._conn is not None
        return self._conn.call_tool(tool_name, arguments)

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def __enter__(self) -> "McpClient":
        return self.connect()

    def __exit__(self, *args) -> bool:
        self.close()
        return False


def public_server(server: dict, *, tool_count: int = 0, error: str = "") -> dict:
    """接口返回的单个 MCP 服务器视图。"""
    item = {
        "id": str(server.get("id") or ""),
        "name": str(server.get("name") or ""),
        "transport": str(server.get("transport") or "stdio"),
        "command": str(server.get("command") or ""),
        "args": server.get("args") if isinstance(server.get("args"), list) else [],
        "env": server.get("env") if isinstance(server.get("env"), dict) else {},
        "url": str(server.get("url") or ""),
        "enabled": bool(server.get("enabled")),
        "created_at": int(server.get("created_at") or 0),
        "plugin_id": str(server.get("plugin_id") or ""),
        "tool_count": int(tool_count),
    }
    if error:
        item["error"] = error
    return item

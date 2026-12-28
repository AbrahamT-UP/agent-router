"""T48 直连模型的 OpenAI 兼容对话与 MCP 工具调用循环（纯标准库）。

要点：
- POST {base_url}/chat/completions，兼容 OpenAI 兼容服务与本机 Ollama；
- 智能体勾选的启用 MCP 服务器工具按 OpenAI tools 格式带给模型，
  工具名加「服务器名__」前缀避免重名；
- 模型回 tool_calls 就真的去调对应 MCP 工具，结果以 role:"tool"（带 tool_call_id）
  塞回对话再请求模型，直到模型给出文字回复；
- 最多 8 轮工具调用防死循环，整轮总超时 180 秒，超限都给中文说明；
- 模型不支持 tools 时上游报错翻译成中文提示「这个模型不支持工具调用，换 qwen3 / llama3.2 这类带 tools 的模型」。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from . import mcp_client

# 最多几轮工具调用（每轮可包含多个 tool_calls）
MAX_TOOL_ROUNDS = 8
# 整轮（模型请求 + 工具调用）总超时（秒）
TOTAL_TIMEOUT_SECONDS = 180.0
# 单次模型请求的超时上限（秒）
MODEL_REQUEST_TIMEOUT = 120.0

UNSUPPORTED_TOOLS_MESSAGE = "这个模型不支持工具调用，换 qwen3 / llama3.2 这类带 tools 的模型"
MAX_ROUNDS_MESSAGE = "MCP 工具调用超过 8 轮，已停止（模型可能陷入了反复调用工具）"
TOTAL_TIMEOUT_MESSAGE = "MCP 工具调用超过 180 秒，已停止"


class DirectModelError(Exception):
    """直连模型调用失败（消息中文）。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = status


def is_local_endpoint(base_url: str) -> bool:
    """本机地址（Ollama 等）默认可以不填 Key。"""
    try:
        parsed = urllib.parse.urlsplit(str(base_url or "").strip())
        host = (parsed.hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def chat_completions_url(base_url: str) -> str:
    """把供应商的 base_url 补成完整的 /chat/completions 地址。"""
    raw = str(base_url or "").strip().rstrip("/")
    if not raw:
        raise DirectModelError("直连模型没有填写接口地址（base_url）")
    if raw.endswith("/chat/completions"):
        return raw
    parsed = urllib.parse.urlsplit(raw)
    if not parsed.scheme or not parsed.netloc:
        raise DirectModelError("模型接口地址不对，要以 http:// 或 https:// 开头")
    path = (parsed.path or "").rstrip("/")
    if path == "":
        return raw + "/v1/chat/completions"
    return raw + "/chat/completions"


def looks_like_tools_unsupported(status: int, body_text: str) -> bool:
    """上游报错是不是因为模型不支持 tools / function calling。"""
    text = str(body_text or "").lower()
    has_tool_word = ("tool" in text) or ("function" in text)
    if not has_tool_word:
        return False
    markers = (
        "not support",
        "does not support",
        "doesn't support",
        "unsupported",
        "not supported",
        "unknown field",
        "unrecognized",
        "unexpected",
        "invalid",
        "not valid",
        "no tools",
        "不支持",
    )
    if any(marker in text for marker in markers):
        return True
    return status in (400, 422)


def _preview(text: Any, limit: int = 300) -> str:
    value = str(text or "").strip().replace("\r", " ")
    if len(value) > limit:
        return value[:limit] + "…"
    return value


def call_chat_completion(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    *,
    timeout: float = MODEL_REQUEST_TIMEOUT,
    request_fn: Callable | None = None,
) -> dict:
    """发一次 OpenAI 兼容 chat/completions 请求，返回解析后的响应字典。"""
    url = chat_completions_url(base_url)
    payload: dict = {
        "model": str(model or "").strip(),
        "messages": messages,
    }
    if tools:
        payload["tools"] = tools
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    key = str(api_key or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    caller = request_fn or urllib.request.urlopen
    try:
        resp = caller(req, timeout=max(0.1, float(timeout)))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        if tools and looks_like_tools_unsupported(int(exc.code), detail):
            raise DirectModelError(UNSUPPORTED_TOOLS_MESSAGE, status=int(exc.code)) from exc
        if exc.code == 401:
            raise DirectModelError("模型接口返回 401：API Key 不对或没权限", status=401) from exc
        if exc.code == 403:
            raise DirectModelError("模型接口返回 403：没有权限访问这个模型", status=403) from exc
        if exc.code == 404:
            raise DirectModelError("模型接口返回 404：地址或模型名不对", status=404) from exc
        if exc.code == 429:
            raise DirectModelError("模型接口返回 429：请求太频繁或额度用完", status=429) from exc
        raise DirectModelError(
            f"模型接口返回 HTTP {exc.code}：{_preview(detail, 200)}", status=int(exc.code)
        ) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            raise DirectModelError("模型调用超时") from exc
        raise DirectModelError(f"连不上模型接口：{reason}") from exc
    except TimeoutError as exc:
        raise DirectModelError("模型调用超时") from exc
    except Exception as exc:
        lowered = str(exc).lower()
        if "timed out" in lowered or "timeout" in lowered:
            raise DirectModelError("模型调用超时") from exc
        raise DirectModelError(f"调用模型失败：{exc}") from exc

    try:
        if hasattr(resp, "__enter__"):
            with resp as opened:
                raw = opened.read()
                status = getattr(opened, "status", 200)
        else:
            raw = resp.read()
            status = getattr(resp, "status", 200)
    except Exception as exc:
        raise DirectModelError(f"读取模型响应失败：{exc}") from exc
    finally:
        try:
            close = getattr(resp, "close", None)
            if callable(close):
                close()
        except Exception:
            pass
    if status and int(status) >= 400:
        detail = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        if tools and looks_like_tools_unsupported(int(status), detail):
            raise DirectModelError(UNSUPPORTED_TOOLS_MESSAGE, status=int(status))
        raise DirectModelError(f"模型接口返回 HTTP {status}：{_preview(detail, 200)}", status=int(status))
    try:
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise DirectModelError("模型返回的不是合法的 JSON") from exc
    if not isinstance(data, dict):
        raise DirectModelError("模型返回的不是合法的 JSON")
    return data


def _normalize_tool_calls(raw_calls: Any) -> list[dict]:
    """把模型返回的 tool_calls 整理成统一格式。"""
    out: list[dict] = []
    if not isinstance(raw_calls, list):
        return out
    for index, item in enumerate(raw_calls):
        if not isinstance(item, dict):
            continue
        func = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = str(func.get("name") or item.get("name") or "").strip()
        if not name:
            continue
        arguments = func.get("arguments", item.get("arguments", {}))
        if isinstance(arguments, str):
            arguments_text = arguments
        else:
            try:
                arguments_text = json.dumps(arguments if arguments is not None else {}, ensure_ascii=False)
            except Exception:
                arguments_text = "{}"
        out.append(
            {
                "id": str(item.get("id") or f"call_{index + 1}"),
                "type": "function",
                "function": {"name": name, "arguments": arguments_text},
            }
        )
    return out


def _parse_arguments(text: str) -> dict:
    if isinstance(text, dict):
        return text
    raw = str(text or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise DirectModelError(f"工具参数不是合法的 JSON：{_preview(raw, 120)}") from exc
    if not isinstance(parsed, dict):
        raise DirectModelError("工具参数应该是 JSON 对象")
    return parsed


def _result_record(
    *,
    server: dict,
    tool_name: str,
    full_name: str,
    arguments: dict,
    duration_ms: int,
    result_text: str,
    error_text: str = "",
) -> dict:
    truncated, was_truncated = mcp_client.truncate_tool_result(result_text)
    flat = " ".join(str(result_text or "").split())
    summary = flat[:120] + ("…" if len(flat) > 120 else "")
    if error_text:
        summary = "出错：" + _preview(error_text, 120)
    return {
        "server": str(server.get("name") or server.get("id") or ""),
        "server_id": str(server.get("id") or ""),
        "tool": tool_name,
        "name": full_name,
        "arguments": arguments,
        "arguments_json": json.dumps(arguments, ensure_ascii=False),
        "duration_ms": int(duration_ms),
        "result": truncated,
        "result_truncated": bool(was_truncated),
        "result_summary": summary,
        "error": error_text,
    }


def _fail(message: str, *, calls: list[dict], tokens_in: int, tokens_out: int, rounds: int) -> dict:
    return {
        "ok": False,
        "content": "",
        "error": message,
        "tool_calls": calls,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "rounds": rounds,
    }


def run_tool_loop(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    servers: list[dict] | None = None,
    *,
    request_fn: Callable | None = None,
    max_rounds: int | None = None,
    total_timeout: float | None = None,
    on_tool_call: Callable[[dict], None] | None = None,
) -> dict:
    """跑完整的一轮对话：带工具清单请求模型 → 需要就调 MCP 工具 → 再请求，直到文字回复。

    返回 {"ok", "content", "error", "tool_calls": [...], "tokens_in", "tokens_out", "rounds", "server_errors"}。
    不会抛异常，失败也把中文原因放进 error。
    """
    rounds_limit = MAX_TOOL_ROUNDS if max_rounds is None else int(max_rounds)
    total_limit = TOTAL_TIMEOUT_SECONDS if total_timeout is None else float(total_timeout)
    started = time.monotonic()
    deadline = started + max(0.05, total_limit)
    timeout_message = (
        TOTAL_TIMEOUT_MESSAGE
        if total_timeout is None or abs(total_limit - 180.0) < 1e-9
        else f"MCP 工具调用超过 {int(total_limit) if float(total_limit).is_integer() else total_limit} 秒，已停止"
    )
    max_rounds_message = (
        MAX_ROUNDS_MESSAGE
        if rounds_limit == MAX_TOOL_ROUNDS
        else f"MCP 工具调用超过 {rounds_limit} 轮，已停止（模型可能陷入了反复调用工具）"
    )
    calls: list[dict] = []
    tokens_in = 0
    tokens_out = 0
    rounds = 0
    conversation = [dict(m) for m in (messages or []) if isinstance(m, dict)]

    try:
        tools, mapping, server_errors = mcp_client.build_tool_definitions(list(servers or []))
    except Exception as exc:
        return _fail(
            f"读取 MCP 工具清单失败：{exc}",
            calls=calls,
            tokens_in=0,
            tokens_out=0,
            rounds=0,
        )

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _fail(
                timeout_message,
                calls=calls,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                rounds=rounds,
            )
        try:
            data = call_chat_completion(
                base_url,
                api_key,
                model,
                conversation,
                tools if tools else None,
                timeout=min(MODEL_REQUEST_TIMEOUT, max(0.1, remaining)),
                request_fn=request_fn,
            )
        except DirectModelError as exc:
            msg = str(exc)
            if "超时" in msg and time.monotonic() >= deadline:
                msg = timeout_message
            return _fail(
                msg,
                calls=calls,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                rounds=rounds,
            )
        except Exception as exc:
            return _fail(
                f"调用模型失败：{exc}",
                calls=calls,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                rounds=rounds,
            )
        if time.monotonic() > deadline:
            return _fail(
                timeout_message,
                calls=calls,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                rounds=rounds,
            )

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        try:
            tokens_in += int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
            tokens_out += int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        except (TypeError, ValueError):
            pass

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return _fail(
                "模型没有返回内容（choices 为空）",
                calls=calls,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                rounds=rounds,
            )
        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        content = message.get("content")
        if isinstance(content, list):
            # 少数服务端把 content 给成分段数组
            content_parts = []
            for part in content:
                if isinstance(part, dict) and part.get("text"):
                    content_parts.append(str(part.get("text")))
                elif isinstance(part, str):
                    content_parts.append(part)
            content = "".join(content_parts)
        content_text = str(content or "").strip()
        raw_tool_calls = message.get("tool_calls")
        if not raw_tool_calls and isinstance(message.get("function_call"), dict):
            raw_tool_calls = [{"id": "", "type": "function", "function": message["function_call"]}]
        tool_calls = _normalize_tool_calls(raw_tool_calls)

        if not tool_calls:
            if not content_text:
                return _fail(
                    "模型没有返回文字内容",
                    calls=calls,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    rounds=rounds,
                )
            return {
                "ok": True,
                "content": content_text,
                "error": "",
                "tool_calls": calls,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "rounds": rounds,
                "server_errors": server_errors,
            }

        # 模型要调工具：先检查轮数上限，再逐个真去调
        if rounds >= rounds_limit:
            return _fail(
                max_rounds_message,
                calls=calls,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                rounds=rounds,
            )
        assistant_message: dict = {
            "role": "assistant",
            "content": content_text or "",
            "tool_calls": [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["function"]["name"],
                        "arguments": call["function"]["arguments"],
                    },
                }
                for call in tool_calls
            ],
        }
        conversation.append(assistant_message)

        for call in tool_calls:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _fail(
                    timeout_message,
                    calls=calls,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    rounds=rounds + 1,
                )
            full_name = call["function"]["name"]
            call_id = call["id"]
            entry = mapping.get(full_name)
            args: dict = {}
            arg_error = ""
            try:
                args = _parse_arguments(call["function"]["arguments"])
            except DirectModelError as exc:
                arg_error = str(exc)
            call_started = time.monotonic()
            result_text = ""
            error_text = ""
            if not entry:
                error_text = f"没找到工具：{full_name}（模型编了一个不存在的工具名）"
            elif arg_error:
                error_text = arg_error
            else:
                server = entry["server"]
                tool_original = entry["tool"]
                try:
                    result_text = mcp_client.call_tool(
                        server,
                        tool_original,
                        args,
                        timeout=max(0.1, remaining),
                    )
                except mcp_client.McpError as exc:
                    error_text = str(exc)
                except Exception as exc:
                    error_text = f"MCP 服务器「{server.get('name') or ''}」调用工具失败：{exc}"
            duration_ms = int((time.monotonic() - call_started) * 1000)
            if error_text:
                tool_content = f"调用工具失败：{error_text}"
                record = _result_record(
                    server=entry["server"] if entry else {"name": full_name.split("__", 1)[0]},
                    tool_name=entry["tool"] if entry else full_name,
                    full_name=full_name,
                    arguments=args,
                    duration_ms=duration_ms,
                    result_text="",
                    error_text=error_text,
                )
                record["result"] = ""
                record["result_summary"] = "出错：" + _preview(error_text, 120)
            else:
                tool_content = result_text
                record = _result_record(
                    server=entry["server"],
                    tool_name=entry["tool"],
                    full_name=full_name,
                    arguments=args,
                    duration_ms=duration_ms,
                    result_text=result_text,
                )
            calls.append(record)
            if on_tool_call is not None:
                try:
                    on_tool_call(record)
                except Exception:
                    pass
            conversation.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": tool_content,
                }
            )
        rounds += 1

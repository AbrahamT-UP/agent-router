"""T7 任务执行器：起命令行智能体（CLI），把 stream-json 事件翻译成中文步骤。

要点：
- 只用标准库；不经过 shell，统一走 runner.run_process（独立进程组、逐行回调）
- Claude Code：用 shutil.which 找完整路径，`-p <任务> --output-format stream-json --verbose`，
  只读模式不给写权限，完全放开才加 --dangerously-skip-permissions
- 其它 CLI：纯文本输出兜底，整段输出当最终答复，不解析步骤也不报错
- 任务/步骤落 SQLite，重启后还能看到；支持停止（整组终止）、超时、重试
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import agents, clis, compress
from . import config as cfgmod
from . import db, direct_model, notifications, providers, remote_hosts, runner, safety, voice, workspace

# 权限模式：对外接受中文或英文，内部统一成这两个值
MODE_READONLY = "readonly"
MODE_FULL = "full"
MODE_LABELS = {MODE_READONLY: "只读", MODE_FULL: "完全放开"}
_MODE_ALIASES = {
    "readonly": MODE_READONLY,
    "read": MODE_READONLY,
    "只读": MODE_READONLY,
    "只读模式": MODE_READONLY,
    "full": MODE_FULL,
    "open": MODE_FULL,
    "放开": MODE_FULL,
    "完全放开": MODE_FULL,
    "完全放开模式": MODE_FULL,
}

# 任务状态用库里的英文值，界面显示中文
STATUS_LABELS = {
    "queued": "排队中",
    "running": "跑着",
    "needs_input": "等待输入",
    "waiting_confirm": "等待确认",
    "done": "完成",
    "failed": "失败",
    "cancelled": "已停止",
    "interrupted": "已中断",
    "timeout": "超时",
}

# 默认超时（秒），配置读取失败时兜底用
DEFAULT_TIMEOUT_SECONDS = 1800.0
# 默认同时跑的任务数上限
DEFAULT_MAX_WORKERS = 3
# 参数要点最多显示多少字、工具输出摘要最多显示多少字
PARAM_LIMIT = 80
SUMMARY_LIMIT = 200
# T35：步骤完整输入/输出入库上限（防止一次写大文件把库撑爆）
STEP_IO_LIMIT = 50000


def _cap_io(text: str, limit: int = STEP_IO_LIMIT) -> str:
    """把步骤完整输入/输出截到上限，超了留中文提示。"""
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[:limit] + "\n…（内容过长，已截断）"

# 工具名 -> 中文动作
TOOL_ACTIONS = {
    "Read": "读文件",
    "Write": "改文件",
    "Edit": "改文件",
    "MultiEdit": "改文件",
    "Bash": "跑命令",
    "Grep": "搜内容",
    "Glob": "找文件",
    "TodoWrite": "列计划",
    "Task": "子任务",
    "WebFetch": "抓网页",
    "WebSearch": "搜索",
}

# 只读模式允许的工具：只给读/查，不给写文件/改文件
READONLY_ALLOWED_TOOLS = "Read,Glob,Grep"

_CLAUDE_NAMES = ("claude", "claude.exe", "claude.cmd", "claude.bat")


class ExecutorError(Exception):
    """执行器相关错误，消息是给用户看的中文。"""


# ---------------------------------------------------------------------------
# 运行中的任务登记表
# ---------------------------------------------------------------------------


@dataclass
class TaskHandle:
    """一个正在跑的任务的句柄；停止时用。"""

    task_id: str
    stop_event: threading.Event = field(default_factory=threading.Event)
    proc: subprocess.Popen | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    thread: threading.Thread | None = None
    # T32：parallel=True 的群聊任务不占普通并发名额，立即起独立线程
    parallel: bool = False


@dataclass
class _PendingTask:
    """排队等空位的任务（还没起线程/子进程）。"""

    db_path: str
    task_id: str
    timeout: object = None
    on_finish: object = None
    parallel: bool = False


_active: dict[str, TaskHandle] = {}
_pending: list[_PendingTask] = []
# T19b：停在「等待确认」的任务（保存 db_path / timeout / on_finish，确认后按原回调续跑）
_paused: dict[str, _PendingTask] = {}
# 同一把可重入锁保护「正在跑」和「排队」两份登记表
_active_lock = threading.RLock()


def _register_handle(handle: TaskHandle) -> None:
    with _active_lock:
        _active[handle.task_id] = handle


def _unregister_handle(handle: TaskHandle) -> None:
    with _active_lock:
        if _active.get(handle.task_id) is handle:
            _active.pop(handle.task_id, None)


def get_handle(task_id: str) -> TaskHandle | None:
    with _active_lock:
        return _active.get(task_id)


def active_task_ids() -> list[str]:
    with _active_lock:
        return list(_active.keys())


def queued_task_ids() -> list[str]:
    """当前排队中的任务 id（先来先跑的顺序）。"""
    with _active_lock:
        return [item.task_id for item in _pending]


def _get_max_workers() -> int:
    """并发上限：环境变量优先，其次配置 tasks.max_workers，默认 3。"""
    env_val = (os.environ.get("AGENT_ROUTER_MAX_WORKERS") or "").strip()
    if env_val:
        try:
            value = int(env_val)
            if value > 0:
                return value
        except ValueError:
            pass
    try:
        cfg = cfgmod.load_config()
        value = int(cfg.get("tasks", {}).get("max_workers", DEFAULT_MAX_WORKERS))
        if value > 0:
            return value
    except Exception:
        pass
    return DEFAULT_MAX_WORKERS


def _dispatch_locked() -> None:
    """在锁里按先来先跑从队列取任务，直到并发上限。调用方须持有 _active_lock。"""
    limit = _get_max_workers()
    # 只统计普通任务占用名额；群聊并行任务不挡普通任务队列
    running = sum(1 for h in _active.values() if not getattr(h, "parallel", False))
    while _pending and running < limit:
        item = _pending.pop(0)
        # 任务可能在建线程前就被标成已停止，跳过
        try:
            conn = _open(item.db_path)
            try:
                task = db.get_task(conn, item.task_id)
            finally:
                conn.close()
            if not task or task.get("status") != "queued":
                continue
        except Exception:
            pass
        handle = TaskHandle(task_id=item.task_id)
        _active[handle.task_id] = handle
        thread = threading.Thread(
            target=_run_task,
            args=(item.db_path, item.task_id, handle, item.timeout, item.on_finish),
            name=f"task-{item.task_id}",
            daemon=True,
        )
        handle.thread = thread
        thread.start()
        running += 1


def _dispatch() -> None:
    with _active_lock:
        _dispatch_locked()


# ---------------------------------------------------------------------------
# 命令与解析
# ---------------------------------------------------------------------------


def normalize_mode(value) -> str:
    """把「只读 / 完全放开」等写法统一成 readonly / full。"""
    if value is None:
        return MODE_READONLY
    key = str(value).strip().lower()
    if not key:
        return MODE_READONLY
    if key in _MODE_ALIASES:
        return _MODE_ALIASES[key]
    raise ValueError(f"不认识的权限模式：{value}（只支持「只读」或「完全放开」）")


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status, status)


def _preview(text, limit: int) -> str:
    """把任意值整理成单行摘要，最多保留 limit 个字。"""
    if text is None:
        return ""
    if not isinstance(text, str):
        try:
            text = json.dumps(text, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(text)
    flat = re.sub(r"\s+", " ", text).strip()
    return flat[:limit]


def resolve_cli(cli: str) -> str:
    """用 shutil.which（带路径时直接找文件）找到可执行文件完整路径。"""
    name = (cli or "").strip() or "claude"
    path = runner.resolve_cli(name)
    if not path:
        raise ExecutorError(
            f"没找到命令行工具「{name}」。请先装好它（可用 agent-router cli install 安装），或检查 PATH。"
        )
    return path


def is_claude_cli(cli: str, resolved_path: str) -> bool:
    """判断是不是 Claude Code（按命令名或脚本名 claude）。"""
    raw = (cli or "").strip().lower()
    if raw in _CLAUDE_NAMES:
        return True
    p = Path(resolved_path)
    name = p.name.lower()
    stem = p.stem.lower()
    return name in _CLAUDE_NAMES or stem in ("claude", "claude-code")


def _executable_prefix(resolved_path: str) -> list[str]:
    """Windows 上 .py 脚本不能直接 CreateProcess，需要借 Python 解释器跑。"""
    if resolved_path.lower().endswith(".py"):
        return [sys.executable, resolved_path]
    return [resolved_path]


# T52：claude CLI 的 MCP 配置键名只用 ASCII，避免中文名不被接受
_MCP_KEY_RE = re.compile(r"[^A-Za-z0-9_-]")


def mcp_server_key(server_id: str) -> str:
    """生成 claude --mcp-config 里用的纯 ASCII 服务器键名：srv_<服务器id>。"""
    raw = str(server_id or "").strip()
    safe = _MCP_KEY_RE.sub("_", raw)
    return "srv_" + (safe or "server")


def split_mcp_tool_name(name: str) -> tuple[str, str] | None:
    """把 mcp__srv_xxx__read_file 拆成 (服务器键, 工具名)；不是 MCP 工具返回 None。"""
    raw = str(name or "")
    if not raw.startswith("mcp__"):
        return None
    rest = raw[len("mcp__"):]
    if "__" in rest:
        server_key, tool_name = rest.split("__", 1)
    else:
        server_key, tool_name = rest, ""
    if not server_key:
        return None
    return server_key, tool_name


def load_agent_mcp_servers(agent: dict, db_path=None) -> list[dict]:
    """按该智能体勾选的 mcp_ids 取启用中的 MCP 服务器（复用 T48 的读取逻辑）。"""
    mcp_ids = agents.parse_mcp_ids((agent or {}).get("mcp_ids"))
    if not mcp_ids:
        return []
    servers: list[dict] = []
    try:
        conn = db.connect(db_path) if db_path else db.connect()
        try:
            for mid in mcp_ids:
                server = db.get_mcp_server(conn, mid)
                if server and server.get("enabled"):
                    servers.append(server)
        finally:
            conn.close()
    except Exception:
        return []
    return servers


def build_mcp_config_payload(servers: list[dict]) -> dict:
    """把 MCP 服务器列表转成 claude --mcp-config 的 JSON 结构。"""
    entries: dict[str, dict] = {}
    for server in servers or []:
        if not isinstance(server, dict):
            continue
        server_id = str(server.get("id") or "").strip()
        if not server_id:
            continue
        key = mcp_server_key(server_id)
        transport = str(server.get("transport") or "stdio").strip().lower()
        if transport in ("http", "streamable-http", "streamable_http", "sse"):
            entries[key] = {"type": "http", "url": str(server.get("url") or "")}
        else:
            args = server.get("args")
            env = server.get("env")
            entries[key] = {
                "command": str(server.get("command") or ""),
                "args": [str(item) for item in args] if isinstance(args, list) else [],
                "env": {
                    str(k): str(v)
                    for k, v in (env.items() if isinstance(env, dict) else [])
                },
            }
    return {"mcpServers": entries}


def write_mcp_config_file(servers: list[dict]) -> str:
    """写一份权限 0600 的临时 MCP 配置 JSON，返回文件路径。"""
    payload = build_mcp_config_payload(servers)
    fd, path = tempfile.mkstemp(prefix="agent-router-mcp-", suffix=".json")
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        cleanup_mcp_config_file(path)
        raise
    return path


def cleanup_mcp_config_file(path: str) -> None:
    """删除临时 MCP 配置文件；不存在或删不掉都不抛错。"""
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def mcp_config_path_from_argv(argv: list[str] | None) -> str:
    """从命令行参数里取出 --mcp-config 的路径，方便跑完清理临时文件。"""
    if not argv:
        return ""
    items = [str(a) for a in argv]
    for idx, arg in enumerate(items):
        if arg == "--mcp-config" and idx + 1 < len(items):
            return items[idx + 1]
        if arg.startswith("--mcp-config="):
            return arg.split("=", 1)[1]
    return ""


def _mcp_safe_task_env(env):
    """T52：任务带 MCP 时保证 npm/npx 用真 shell，别落到 T15 压缩垫片上。

    T15 会把任务环境的 SHELL 指到压缩垫片；垫片要等子进程退出才吐 stdout，
    而 npx 起的 stdio MCP 服务器是长连接（靠管道实时收发），会 30 秒握手超时。
    npm_config_script_shell 让 npm/npx 启动包内命令时绕开 SHELL。
    """
    if not isinstance(env, dict) or os.name == "nt":
        return env
    if env.get("npm_config_script_shell"):
        return env
    shell = str(env.get("SHELL") or "")
    shim_dir = ""
    try:
        shim_dir = str(compress.shim_dir())
    except Exception:
        shim_dir = ""
    if not shell or not shim_dir:
        return env
    try:
        shell_path = os.path.normcase(os.path.abspath(shell))
        shim_path = os.path.normcase(os.path.abspath(shim_dir))
    except OSError:
        return env
    if shell_path != shim_path and not shell_path.startswith(shim_path + os.sep):
        return env
    for candidate in ("/bin/bash", "/bin/zsh", "/bin/sh"):
        if os.path.isfile(candidate):
            env["npm_config_script_shell"] = candidate
            break
    return env


def build_command(
    cli: str,
    prompt: str,
    mode: str = MODE_READONLY,
    *,
    continue_: bool = False,
    mcp_config_path: str = "",
    mcp_servers: list[dict] | None = None,
    mcp_server_keys: list[str] | None = None,
) -> tuple[list[str], bool]:
    """拼出要跑的 argv 和「是否按 stream-json 解析」。

    Claude Code 固定带 stream-json 参数；只读和放开通过权限参数区分。
    continue_=True 时给 Claude Code 加 --continue，接着同一个 CLI 会话跑。
    其它 CLI 只给 `-p <任务>`，当纯文本兜底。
    T30：hermes 一次性调用用 `-z <任务>`。
    T52：勾选了 MCP 服务器时加 --mcp-config <临时配置>；只读模式把
    mcp__srv_<id> 加进 --allowedTools，放开模式不受限。
    """
    normalized = normalize_mode(mode)
    raw_cli = (cli or "").strip()
    if raw_cli.lower() == "hermes" or Path(raw_cli).stem.lower() == "hermes":
        if raw_cli.lower() == "hermes":
            try:
                spec = clis.get_cli("hermes")
            except clis.CliError as exc:
                raise ExecutorError(str(exc)) from exc
            resolved = clis.find_executable(spec)
            if not resolved:
                raise ExecutorError(
                    "没找到命令行工具「hermes」。本机没装 Hermes Agent，请先安装或检查 PATH。"
                )
        else:
            resolved = resolve_cli(raw_cli)
        return _executable_prefix(resolved) + ["-z", prompt], False
    resolved = resolve_cli(cli)
    prefix = _executable_prefix(resolved)
    if is_claude_cli(cli, resolved):
        if mcp_servers and not mcp_config_path:
            mcp_config_path = write_mcp_config_file(mcp_servers)
        server_keys: list[str] = []
        if mcp_servers:
            server_keys = [
                mcp_server_key(str(item.get("id") or ""))
                for item in mcp_servers
                if isinstance(item, dict) and item.get("id")
            ]
        elif mcp_server_keys:
            server_keys = [str(key).strip() for key in mcp_server_keys if str(key).strip()]
        argv = prefix + ["-p", prompt, "--output-format", "stream-json", "--verbose"]
        if normalized == MODE_FULL:
            argv.append("--dangerously-skip-permissions")
        else:
            # 只读：plan 模式 + 只放行读/查工具（以及勾选的 MCP 服务器），不给写权限
            allowed = READONLY_ALLOWED_TOOLS
            mcp_rules = list(dict.fromkeys("mcp__" + key for key in server_keys if key))
            if mcp_rules:
                allowed += "," + ",".join(mcp_rules)
            argv += ["--permission-mode", "plan", "--allowedTools", allowed]
        if mcp_config_path:
            # 不加 --strict-mcp-config，保留用户自己 ~/.claude 里已有的 MCP 配置
            argv += ["--mcp-config", mcp_config_path]
        if continue_:
            argv.append("--continue")
        return argv, True
    # 其它 CLI：纯文本输出兜底
    if continue_:
        return prefix + ["-p", prompt, "--continue"], False
    return prefix + ["-p", prompt], False


def build_agent_command(
    agent: dict,
    prompt: str,
    mode: str = MODE_READONLY,
    *,
    continue_: bool = False,
    db_path=None,
    mcp_config_path: str = "",
    mcp_servers: list[dict] | None = None,
) -> tuple[list[str], bool, bool]:
    """按智能体配置拼命令，返回 (argv, 是否 stream-json, 是否自定义命令从 stdin 读提示词)。

    内置 CLI（claude/qwen/codex/opencode/hermes）沿用 build_command 的逻辑；
    custom 按 shlex 拆 agent.command，提示词从 stdin 写入，stdout 当回复。
    T52：claude 智能体勾选了 MCP 服务器时，生成临时 --mcp-config 文件。
    """
    cli = str((agent or {}).get("cli") or "").strip().lower()
    if cli == agents.CUSTOM_CLI_ID:
        command = str((agent or {}).get("command") or "").strip()
        if not command:
            raise ExecutorError("自定义智能体没有填写命令（command）")
        try:
            argv = shlex.split(command)
        except ValueError as exc:
            raise ExecutorError(f"自定义命令格式不对：{exc}") from exc
        if not argv:
            raise ExecutorError("自定义智能体没有填写命令（command）")
        return argv, False, True
    if not cli:
        raise ExecutorError("智能体没有配置命令行工具（cli）")
    created_config = ""
    if not mcp_config_path and mcp_servers is None:
        try:
            resolved = runner.resolve_cli(cli)
        except Exception:
            resolved = None
        if resolved and is_claude_cli(cli, resolved):
            mcp_servers = load_agent_mcp_servers(agent, db_path)
    if mcp_servers and not mcp_config_path:
        mcp_config_path = write_mcp_config_file(mcp_servers)
        created_config = mcp_config_path
    try:
        argv, is_stream = build_command(
            cli,
            prompt,
            mode,
            continue_=continue_,
            mcp_config_path=mcp_config_path,
            mcp_servers=mcp_servers,
        )
    except Exception:
        if created_config:
            cleanup_mcp_config_file(created_config)
        raise
    return argv, is_stream, False


def _lookup_mcp_server_name(server_key: str, db_path=None) -> str:
    """按服务器键查服务器名字（查不到返回空串）。"""
    key = str(server_key or "").strip()
    if not key:
        return ""
    server_id = key[len("srv_"):] if key.startswith("srv_") else key
    try:
        conn = db.connect(db_path) if db_path else db.connect()
        try:
            server = db.get_mcp_server(conn, server_id)
            if not server and not key.startswith("srv_"):
                server = db.get_mcp_server_by_name(conn, key)
            if server:
                return str(server.get("name") or "")
        finally:
            conn.close()
    except Exception:
        return ""
    return ""


def translate_tool(name: str, tool_input, mcp_names: dict | None = None) -> tuple[str, str]:
    """把一个 tool_use 翻成（中文动作, 参数要点 ≤80 字）。

    T52：mcp__srv_xxx__read_file 这类 MCP 工具显示成「服务器名/工具名」；
    没传服务器名映射时按服务器编号查库，查不到就保持原来的兜底显示。
    """
    raw_name = str(name or "未知工具")
    action = TOOL_ACTIONS.get(raw_name, "调工具")
    data = tool_input if isinstance(tool_input, dict) else {}
    mcp_parts = split_mcp_tool_name(raw_name)
    if mcp_parts is not None:
        server_key, tool_name = mcp_parts
        server_name = ""
        if isinstance(mcp_names, dict):
            server_name = str(mcp_names.get(server_key) or "")
        else:
            server_name = _lookup_mcp_server_name(server_key)
        if server_name and tool_name:
            readable = f"{server_name}/{tool_name}"
            detail = readable
            for key in ("file_path", "path", "command", "pattern", "query", "url", "text", "description", "prompt"):
                if data.get(key):
                    detail = f"{readable} {data[key]}"
                    break
            else:
                if data:
                    try:
                        detail = f"{readable} {json.dumps(data, ensure_ascii=False)}"
                    except (TypeError, ValueError):
                        detail = readable
            return readable, _preview(detail, PARAM_LIMIT)

    if raw_name in ("Read", "Write", "Edit", "MultiEdit"):
        detail = data.get("file_path") or data.get("path") or ""
    elif raw_name == "Bash":
        detail = data.get("command") or ""
    elif raw_name == "Grep":
        pattern = data.get("pattern") or ""
        path = data.get("path") or ""
        detail = f"{pattern} @ {path}" if pattern and path else (pattern or path)
    elif raw_name == "Glob":
        detail = data.get("pattern") or ""
        path = data.get("path") or ""
        if detail and path:
            detail = f"{detail} @ {path}"
    elif raw_name == "TodoWrite":
        todos = data.get("todos")
        if isinstance(todos, list):
            items = []
            for item in todos[:5]:
                if isinstance(item, dict):
                    text = item.get("content") or item.get("activeForm") or ""
                else:
                    text = str(item)
                if text:
                    items.append(str(text))
            detail = f"共 {len(todos)} 项" + ("：" + "；".join(items) if items else "")
        else:
            detail = todos or ""
    elif raw_name == "Task":
        detail = data.get("description") or data.get("prompt") or ""
    elif raw_name == "WebFetch":
        detail = data.get("url") or ""
    elif raw_name == "WebSearch":
        detail = data.get("query") or ""
    else:
        # 不认识的工具：动作统一「调工具」，要点带上工具名和第一个像样的参数
        action = "调工具"
        detail = raw_name
        for key in ("file_path", "path", "command", "pattern", "query", "url", "description", "prompt"):
            if data.get(key):
                detail = f"{raw_name} {data[key]}"
                break
    return action, _preview(detail, PARAM_LIMIT)


def extract_tool_result(content) -> str:
    """把 tool_result 的 content（字符串或内容块数组）压成一段文字。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text" or "text" in item:
                    parts.append(str(item.get("text") or ""))
                else:
                    try:
                        parts.append(json.dumps(item, ensure_ascii=False))
                    except (TypeError, ValueError):
                        parts.append(str(item))
            else:
                parts.append(str(item))
        return " ".join(p for p in parts if p)
    if isinstance(content, dict):
        try:
            return json.dumps(content, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(content)
    return str(content)


def _to_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class StreamParser:
    """逐行解析 Claude Code 的 stream-json，翻译成中文步骤并收集最终结果。

    回调：
      on_step(action, detail, tool, kind) -> step_id（读文件/跑命令/回复 等）
      on_step_update(step_id, status, summary)
    """

    def __init__(self, on_step=None, on_step_update=None, mcp_names=None):
        self.on_step = on_step
        self.on_step_update = on_step_update
        self.mcp_names = mcp_names if isinstance(mcp_names, dict) else None
        # tool_use_id -> step_id
        self.pending_tools: dict[str, int] = {}
        self.assistant_texts: list[str] = []
        self.raw_lines: list[str] = []
        self.saw_event = False
        self.final_result: str | None = None
        self.result_seen = False
        self.is_error = False
        self.cost_usd = 0.0
        self.tokens_in = 0
        self.tokens_out = 0
        self.cached_tokens = 0
        self.num_turns = 0
        self.duration_ms = 0
        self._usage_from_result = False
        self._inflight: set[int] = set()

    # ---- 小工具 ----

    def _add_step(self, action: str, detail: str, tool: str = "", kind: str = "tool", input_text: str = "") -> int | None:
        step_id = None
        if self.on_step:
            try:
                step_id = self.on_step(action, detail, tool, kind, input_text)
            except Exception:
                step_id = None
        if step_id is not None:
            self._inflight.add(int(step_id))
        return step_id

    def _finish_step(self, step_id, status: str, summary: str, output_text: str = "") -> None:
        if step_id is None:
            return
        self._inflight.discard(int(step_id))
        if self.on_step_update:
            try:
                self.on_step_update(int(step_id), status, summary, output_text)
            except Exception:
                pass

    # ---- 单行入口 ----

    def feed(self, line: str) -> bool:
        """吃进一行；是合法 JSON 事件返回 True，否则记到 raw_lines 返回 False。"""
        text = (line or "").strip()
        if not text:
            return False
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            self.raw_lines.append(text)
            return False
        if not isinstance(obj, dict):
            self.raw_lines.append(text)
            return False
        self.saw_event = True
        self._handle_event(obj)
        return True

    def finish_open_steps(self, status: str = "done") -> None:
        """任务结束时，把还在 running 的步骤收尾。"""
        for step_id in list(self._inflight):
            self._finish_step(step_id, status, "")

    # ---- 事件分类 ----

    def _handle_event(self, obj: dict) -> None:
        kind = obj.get("type")
        if kind == "assistant":
            self._handle_assistant(obj)
        elif kind == "user":
            self._handle_user(obj)
        elif kind == "result":
            self._handle_result(obj)
        # system、stream_event 等其它类型忽略即可

    def _handle_assistant(self, obj: dict) -> None:
        message = obj.get("message")
        if not isinstance(message, dict):
            message = obj
        content = message.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list):
            return

        has_tool = any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content)
        # 带工具调用时消息里的文字算「思考」，纯文字消息算「回复」
        text_action = "思考" if has_tool else "回复"

        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text = str(block.get("text") or "").strip()
                if not text:
                    continue
                self.assistant_texts.append(text)
                step_id = self._add_step(text_action, _preview(text, PARAM_LIMIT), "", "text")
                self._finish_step(step_id, "done", _preview(text, SUMMARY_LIMIT), _cap_io(text))
            elif btype == "tool_use":
                name = str(block.get("name") or "")
                tool_input = block.get("input")
                action, detail = translate_tool(name, tool_input, self.mcp_names)
                if isinstance(tool_input, str):
                    input_text = tool_input
                else:
                    try:
                        input_text = json.dumps(tool_input, ensure_ascii=False, indent=2)
                    except (TypeError, ValueError):
                        input_text = str(tool_input or "")
                step_id = self._add_step(action, detail, name, "tool", _cap_io(input_text))
                tool_id = str(block.get("id") or "")
                if tool_id and step_id is not None:
                    self.pending_tools[tool_id] = step_id

    def _handle_user(self, obj: dict) -> None:
        message = obj.get("message")
        if not isinstance(message, dict):
            message = obj
        content = message.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool_id = str(block.get("tool_use_id") or "")
            step_id = self.pending_tools.pop(tool_id, None)
            if step_id is None:
                continue
            full_output = extract_tool_result(block.get("content"))
            summary = _preview(full_output, SUMMARY_LIMIT)
            status = "error" if block.get("is_error") else "done"
            self._finish_step(step_id, status, summary, _cap_io(full_output))

    def _handle_result(self, obj: dict) -> None:
        self.result_seen = True
        if obj.get("is_error"):
            self.is_error = True
        result = obj.get("result")
        if isinstance(result, str):
            self.final_result = result
        elif result is not None:
            self.final_result = str(result)
        self.cost_usd = _to_float(obj.get("total_cost_usd"), self.cost_usd)
        self.num_turns = _to_int(obj.get("num_turns"), self.num_turns)
        self.duration_ms = _to_int(obj.get("duration_ms"), self.duration_ms)
        usage = obj.get("usage")
        if isinstance(usage, dict):
            self._usage_from_result = True
            self.tokens_in = _to_int(usage.get("input_tokens"), self.tokens_in)
            self.tokens_out = _to_int(usage.get("output_tokens"), self.tokens_out)
            cache_read = _to_int(usage.get("cache_read_input_tokens"), 0)
            cache_create = _to_int(usage.get("cache_creation_input_tokens"), 0)
            if cache_read or cache_create:
                self.cached_tokens = cache_read + cache_create
            else:
                self.cached_tokens = _to_int(usage.get("cached_tokens"), self.cached_tokens)

    # ---- 汇总 ----

    def final_answer(self) -> str:
        if self.final_result:
            return self.final_result
        if self.assistant_texts:
            return "\n".join(self.assistant_texts)
        return ""


# ---------------------------------------------------------------------------
# 执行任务
# ---------------------------------------------------------------------------


def _open(db_path):
    return db.connect(db_path)


def _load_timeout(timeout) -> float:
    """超时秒数：调用方指定优先，否则读配置 tasks.timeout_seconds（默认 30 分钟）。"""
    if timeout is not None:
        try:
            value = float(timeout)
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass
    try:
        cfg = cfgmod.load_config()
        value = float(cfg.get("tasks", {}).get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
        if value > 0:
            return value
    except Exception:
        pass
    return DEFAULT_TIMEOUT_SECONDS


def _task_agent(task: dict | None) -> dict | None:
    """按 task.agent_id 找对应智能体；找不到返回 None（走老路径）。"""
    if not isinstance(task, dict):
        return None
    agent_id = str(task.get("agent_id") or "").strip()
    if not agent_id:
        return None
    try:
        cfg = cfgmod.load_config()
        return agents.find_agent(cfg, agent_id)
    except Exception:
        return None


def _agent_provider_info(cfg: dict, agent: dict) -> dict:
    """按智能体的 provider/base_url/model 拼出 runner.build_env 需要的供应商信息。"""
    pcfg = cfg.get("provider") if isinstance(cfg.get("provider"), dict) else {}
    entries = pcfg.get("providers") if isinstance(pcfg.get("providers"), dict) else {}
    pid = str(agent.get("provider_id") or "").strip()
    if pid:
        try:
            pid = providers.canonical_provider_id(pid)
        except Exception:
            pass
    entry = entries.get(pid) if isinstance(entries.get(pid), dict) else {}
    preset = providers.PRESETS.get(pid)
    info = dict(entry)
    if preset is not None:
        info.setdefault("label", preset.name)
        info.setdefault("kind", preset.protocol)
        info.setdefault("base_url", preset.base_url)
        info.setdefault("model", preset.default_model)
    info.setdefault("kind", "anthropic")
    # 智能体自己填的地址/模型覆盖供应商默认值
    base_url = str(agent.get("base_url") or "").strip()
    if base_url:
        info["base_url"] = base_url
    model = str(agent.get("model") or "").strip()
    if model:
        info["model"] = model
    return info


def _agent_api_key(agent: dict, provider_entry: dict | None) -> str:
    """智能体自己的 Key 优先，没有就回退原来按供应商存的 Key（含老配置内联 Key）。"""
    agent_id = str(agent.get("id") or "").strip()
    if agent_id:
        try:
            key = (providers.get_agent_key(agent_id) or "").strip()
        except Exception:
            key = ""
        if key:
            return key
    entry = provider_entry if isinstance(provider_entry, dict) else {}
    inline = (entry.get("api_key") or "").strip()
    if inline:
        return inline
    pid = str(agent.get("provider_id") or "").strip()
    if pid:
        try:
            return (providers.get_api_key(pid) or "").strip()
        except Exception:
            return ""
    return ""


def _task_env(task=None, db_path=None) -> dict | None:
    """默认供应商填了 Key 就按它组装环境变量，否则沿用当前环境（官方登录态）。

    T30：task.agent_id 有对应智能体时，用该智能体的 provider/base_url/model 和
    agent key（没有 agent key 就回退原来按供应商存的 key）；没有 agent 走老路径。
    T15：压缩开启时把垫片目录前置到 PATH、把 SHELL 指到垫片，
    CLI 的 shell 工具输出就会先压短再进模型上下文；垫片出问题不影响任务。
    """
    env: dict | None = None
    task_id = ""
    task_dict: dict | None = None
    try:
        if isinstance(task, dict):
            task_dict = task
            task_id = str(task.get("id") or "")
        elif isinstance(task, str) and task:
            task_id = task
            # 兼容老的 _task_env(task_id, db_path) 调用，能查到任务就按 agent_id 走
            try:
                conn = db.connect(db_path) if db_path else db.connect()
                try:
                    task_dict = db.get_task(conn, task)
                finally:
                    conn.close()
            except Exception:
                task_dict = None
        elif task is None:
            task_id = ""
        cfg = cfgmod.load_config()
        agent = None
        if task_dict is not None:
            agent = _task_agent(task_dict)
        if agent is not None:
            info = _agent_provider_info(cfg, agent)
            pcfg = cfg.get("provider") if isinstance(cfg.get("provider"), dict) else {}
            entries = pcfg.get("providers") if isinstance(pcfg.get("providers"), dict) else {}
            pid = str(agent.get("provider_id") or "").strip()
            provider_entry = entries.get(pid)
            info["api_key"] = _agent_api_key(agent, provider_entry)
            env = runner.build_env(info)
        else:
            provider_id = cfg.get("provider", {}).get("default", "")
            info = cfg.get("provider", {}).get("providers", {}).get(provider_id)
            api_key = ""
            if isinstance(info, dict):
                api_key = (info.get("api_key") or "").strip()
                if not api_key:
                    # 向导把 Key 存在单独的密钥文件里，配置里的 api_key 是空的；这里要兜住，
                    # 不然任务起来时没有 ANTHROPIC_AUTH_TOKEN，claude 只会回「Not logged in」
                    try:
                        api_key = (providers.get_api_key(provider_id) or "").strip()
                    except Exception:
                        api_key = ""
            if isinstance(info, dict) and api_key:
                info = dict(info)
                info["api_key"] = api_key
                env = runner.build_env(info)
    except Exception:
        env = None
    try:
        base = env if env is not None else dict(os.environ)
        return compress.build_shim_env(base, task_id=task_id, db_path=db_path)
    except Exception:
        return env


def _direct_chat_messages(
    db_path,
    task: dict,
    task_meta: dict,
    prompt_text: str,
    protocol: str = "openai",
) -> list[dict]:
    """直连模型对话上下文：带上会话里本次消息之前的最近若干条，再拼本次用户消息。

    Anthropic 协议时额外保留 system 历史消息（之后由 direct_model 抽到顶层 system 字段），
    历史 assistant 只保留纯文字，不做 tool_use 转换（老回复本来就是文字）。
    """
    messages: list[dict] = []
    is_anthropic = str(protocol or "").strip().lower() == "anthropic"
    session_id = str(task.get("session_id") or "")
    current_mid = str(task_meta.get("from_message") or "")
    if session_id:
        try:
            conn = db.connect(db_path)
            try:
                rows = db.list_messages(conn, session_id)
            finally:
                conn.close()
            cut = len(rows)
            if current_mid:
                for index, row in enumerate(rows):
                    if str(row.get("id") or "") == current_mid:
                        cut = index
                        break
            prior = rows[:cut][-20:]
            for row in prior:
                role = str(row.get("role") or "")
                content = str(row.get("content") or "").strip()
                allowed = ("user", "assistant") + (("system",) if is_anthropic else ())
                if role not in allowed or not content:
                    continue
                meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
                if meta.get("placeholder") is True or meta.get("pending") is True:
                    continue
                if is_anthropic and role == "system":
                    # 顶层 system 只需要文字
                    messages.append({"role": "system", "content": content})
                    continue
                messages.append({"role": role, "content": content})
        except Exception:
            messages = []
    messages.append({"role": "user", "content": prompt_text})
    return messages


def _run_direct_model_task(
    db_path,
    task: dict,
    agent: dict,
    prompt_text: str,
) -> dict:
    """T48：直连模型的智能体跑一轮对话（带 MCP 工具调用循环）。失败也返回中文说明。"""
    started = time.monotonic()
    out = {
        "status": "failed",
        "error": "",
        "answer": "",
        "exit_code": 1,
        "duration_ms": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "num_turns": 0,
        "tool_calls": [],
    }
    try:
        cfg = cfgmod.load_config()
        info = _agent_provider_info(cfg, agent)
        pcfg = cfg.get("provider") if isinstance(cfg.get("provider"), dict) else {}
        entries = pcfg.get("providers") if isinstance(pcfg.get("providers"), dict) else {}
        pid = str(agent.get("provider_id") or "").strip()
        provider_entry = entries.get(pid) if isinstance(entries.get(pid), dict) else None
        api_key = _agent_api_key(agent, provider_entry)
        kind = str(info.get("kind") or "openai").strip().lower()
        base_url = str(info.get("base_url") or "").strip()
        model = str(info.get("model") or "").strip()
    except Exception as exc:
        msg = f"读取直连模型配置失败：{exc}"
        out["error"] = msg
        out["answer"] = msg
        out["duration_ms"] = int((time.monotonic() - started) * 1000)
        return out
    if kind not in direct_model.SUPPORTED_PROTOCOLS:
        msg = f"直连模型只支持 OpenAI 兼容或 Anthropic 协议的供应商（当前协议：{kind or '未知'}）"
        out["error"] = msg
        out["answer"] = msg
        out["duration_ms"] = int((time.monotonic() - started) * 1000)
        return out
    if not base_url:
        msg = "直连模型没有填写接口地址（base_url）"
        out["error"] = msg
        out["answer"] = msg
        out["duration_ms"] = int((time.monotonic() - started) * 1000)
        return out
    if not model:
        msg = "直连模型没有填写模型名"
        out["error"] = msg
        out["answer"] = msg
        out["duration_ms"] = int((time.monotonic() - started) * 1000)
        return out
    if not api_key and not direct_model.is_local_endpoint(base_url):
        msg = "直连模型没有配置 API Key"
        out["error"] = msg
        out["answer"] = msg
        out["duration_ms"] = int((time.monotonic() - started) * 1000)
        return out

    # 只带上该智能体勾选且启用的 MCP 服务器
    servers: list[dict] = []
    mcp_ids = agents.parse_mcp_ids(agent.get("mcp_ids"))
    if mcp_ids:
        try:
            conn = db.connect(db_path)
            try:
                for mid in mcp_ids:
                    server = db.get_mcp_server(conn, mid)
                    if server and server.get("enabled"):
                        servers.append(server)
            finally:
                conn.close()
        except Exception:
            servers = []

    task_meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
    messages = _direct_chat_messages(db_path, task, task_meta, prompt_text, kind)

    result = direct_model.run_tool_loop(
        base_url,
        api_key,
        model,
        messages,
        servers,
        protocol=kind,
    )
    out["tool_calls"] = result.get("tool_calls") or []
    out["tokens_in"] = int(result.get("tokens_in") or 0)
    out["tokens_out"] = int(result.get("tokens_out") or 0)
    out["num_turns"] = int(result.get("rounds") or 0)
    out["duration_ms"] = int((time.monotonic() - started) * 1000)
    if result.get("ok"):
        out["status"] = "done"
        out["answer"] = str(result.get("content") or "")
        out["exit_code"] = 0
        out["error"] = ""
    else:
        msg = str(result.get("error") or "直连模型调用失败")
        out["status"] = "failed"
        out["error"] = msg
        out["answer"] = msg
        out["exit_code"] = 1
    return out


def default_base_dir() -> str:
    """没指定任务目录时用的默认目录（配置 dirs.work_dir）。"""
    try:
        cfg = cfgmod.load_config()
        raw = str(cfg.get("dirs", {}).get("work_dir") or "").strip()
        if raw:
            return str(Path(raw).expanduser())
    except Exception:
        pass
    return ""


def resolve_base_dir(workdir: str = "") -> str:
    """把任务的原目录整理好：指定了就展开 ~，没指定用默认工作目录。"""
    raw = (workdir or "").strip()
    if raw:
        return str(Path(raw).expanduser())
    return default_base_dir()


def prepare_task(
    db_path,
    prompt: str,
    *,
    session_id: str | None = None,
    cli: str = "claude",
    mode: str = "readonly",
    title: str = "",
    workdir: str = "",
    meta: dict | None = None,
    model: str = "",
    base_dir: str | None = None,
    remote_host_id: str = "",
    remote_dir: str = "",
    agent_id: str = "",
) -> str:
    """只建任务记录（queued），不启动线程；返回新任务 id。"""
    normalized = normalize_mode(mode)
    effective_cli = (cli or "claude").strip() or "claude"
    task_title = title or _preview(prompt, 40)
    original_dir = resolve_base_dir(base_dir if base_dir is not None else workdir)
    conn = _open(db_path)
    try:
        return db.create_task(
            conn,
            prompt,
            title=task_title,
            session_id=session_id,
            workdir=original_dir,
            base_dir=original_dir,
            cli=effective_cli,
            model=model or "",
            meta=meta or {},
            mode=normalized,
            remote_host_id=remote_host_id,
            remote_dir=remote_dir,
            agent_id=agent_id,
        )
    finally:
        conn.close()


def _make_parser_callbacks(db_path, task_id):
    def on_step(action, detail, tool, kind, input_text=""):
        conn = _open(db_path)
        try:
            return db.add_step(
                conn, task_id, action, detail, kind=kind, tool=tool, status="running",
                input_text=input_text,
            )
        finally:
            conn.close()

    def on_step_update(step_id, status, summary, output_text=""):
        conn = _open(db_path)
        try:
            db.update_step(
                conn, step_id, status=status, summary=summary, output_text=output_text
            )
        finally:
            conn.close()

    return on_step, on_step_update


def _record_task_step(
    db_path,
    task_id: str,
    action: str,
    detail: str = "",
    *,
    status: str = "running",
    tool: str = "remote",
    kind: str = "tool",
) -> int:
    conn = _open(db_path)
    try:
        return db.add_step(
            conn, task_id, action, detail, kind=kind, tool=tool, summary="", status=status
        )
    finally:
        conn.close()


def _finish_task_step(db_path, step_id, status: str, summary: str = "") -> None:
    if not step_id:
        return
    conn = _open(db_path)
    try:
        db.update_step(conn, step_id, status=status, summary=summary[:200])
    finally:
        conn.close()


def launch_task(
    db_path,
    task_id: str,
    *,
    timeout=None,
    on_finish=None,
    parallel: bool = False,
) -> TaskHandle | None:
    """让任务进入调度：有空位就立即起线程，满了就留在排队中（先来先跑）。

    T32：parallel=True 用于群聊多成员任务——不等并发名额、不进队列，立即起独立线程；
    普通任务（parallel=False）仍沿用原来的串行排队语义。
    """
    item = _PendingTask(
        db_path=db_path,
        task_id=task_id,
        timeout=timeout,
        on_finish=on_finish,
        parallel=bool(parallel),
    )
    if parallel:
        handle = TaskHandle(task_id=task_id, parallel=True)
        thread = threading.Thread(
            target=_run_task,
            args=(db_path, task_id, handle, timeout, on_finish),
            name=f"task-{task_id}",
            daemon=True,
        )
        handle.thread = thread
        with _active_lock:
            _active[handle.task_id] = handle
        thread.start()
        return handle
    with _active_lock:
        _pending.append(item)
        _dispatch_locked()
        return _active.get(task_id)


def start_task(
    db_path,
    prompt: str,
    *,
    session_id: str | None = None,
    cli: str = "claude",
    mode: str = "readonly",
    title: str = "",
    workdir: str = "",
    meta: dict | None = None,
    timeout=None,
    on_finish=None,
    base_dir: str | None = None,
    remote_host_id: str = "",
    remote_dir: str = "",
    agent_id: str = "",
) -> str:
    """建任务并交给调度器，返回任务 id。"""
    tid = prepare_task(
        db_path,
        prompt,
        session_id=session_id,
        cli=cli,
        mode=mode,
        title=title,
        workdir=workdir,
        base_dir=base_dir,
        meta=meta,
        remote_host_id=remote_host_id,
        remote_dir=remote_dir,
        agent_id=agent_id,
    )
    launch_task(db_path, tid, timeout=timeout, on_finish=on_finish)
    return tid


def _run_task(db_path, task_id: str, handle: TaskHandle, timeout, on_finish) -> None:
    """任务线程主体：建工作副本、起子进程、解析流、落库、回调。"""
    mcp_config_path = ""
    try:
        conn = _open(db_path)
        try:
            task = db.get_task(conn, task_id)
            if not task:
                return
            # 排队期间被取消/删除的任务不再启动
            if task.get("status") != "queued":
                return
        finally:
            conn.close()

        prompt = task["prompt"]
        cli = task.get("cli") or "claude"
        mode = task.get("mode") or MODE_READONLY
        task_meta = dict(task.get("meta") or {})
        # T30：按任务所属智能体选 CLI（显式传了 cli 的老调用保持原样）
        task_agent = None if task_meta.get("explicit_cli") else _task_agent(task)
        # T48：直连模型的智能体不走命令行，直接调 OpenAI 兼容接口（可带 MCP 工具）
        direct_agent = None
        if task_agent is not None and agents.is_direct_agent(task_agent):
            direct_agent = task_agent
        if task_agent is not None:
            cli = str(task_agent.get("cli") or cli) or cli
        # T19b：高危命令安全阀——命中破坏性写法且开启确认时，停在「等待确认」
        if not task_meta.get("dangerous_confirmed"):
            command_parts = [prompt]
            for key in ("remote_command", "remote_cmd"):
                raw_cmd = task_meta.get(key)
                if isinstance(raw_cmd, str) and raw_cmd.strip():
                    command_parts.append(raw_cmd.strip())
            command_text = "\n".join(p for p in command_parts if p)
            hits: list[dict] = []
            if safety.confirm_enabled():
                hits = safety.find_dangerous_commands(command_text)
            if hits:
                pending = {
                    "command": safety.dangerous_command_text(hits),
                    "hits": hits,
                    "prompt": prompt,
                    "title": safety.DANGER_CONFIRM_TITLE,
                    "hint": safety.DANGER_CONFIRM_HINT,
                    "requested_at": db.now_ms(),
                }
                task_meta["pending_confirm"] = pending
                conn = _open(db_path)
                try:
                    db.update_task(
                        conn,
                        task_id,
                        status="waiting_confirm",
                        error="",
                        meta=task_meta,
                    )
                    db.add_step(
                        conn,
                        task_id,
                        "等待确认高危命令",
                        pending["command"],
                        kind="safety",
                        tool="safety",
                        summary="命中：" + "、".join(
                            dict.fromkeys(str(h.get("label") or "") for h in hits)
                        ),
                        status="waiting",
                    )
                finally:
                    conn.close()
                with _active_lock:
                    _paused[task_id] = _PendingTask(
                        db_path=db_path,
                        task_id=task_id,
                        timeout=timeout,
                        on_finish=on_finish,
                    )
                return
        # T16：确定本次任务的说话档位（任务记录临时覆盖优先，否则全局设置）
        try:
            voice_level = voice.resolve_level(task_meta)
        except Exception:
            voice_level = voice.DEFAULT_LEVEL
        task_meta["voice_level"] = voice_level
        launch_prompt = voice.apply_prompt(prompt, voice_level)
        conn = _open(db_path)
        try:
            db.update_task(
                conn,
                task_id,
                status="running",
                started_at=db.now_ms(),
                error="",
                meta=task_meta,
            )
        finally:
            conn.close()
        continue_session = bool(task_meta.get("continue_session"))
        reuse_workdir = bool(task_meta.get("reuse_workdir"))
        raw_base = (task.get("base_dir") or task.get("workdir") or "").strip()
        base_dir = str(Path(raw_base).expanduser()) if raw_base else ""

        timeout_seconds = _load_timeout(timeout)

        status = "failed"
        error = ""
        answer = ""
        exit_code = None
        duration_ms = 0
        tokens_in = tokens_out = cached_tokens = num_turns = 0
        cost_usd = 0.0

        parser: StreamParser | None = None
        is_stream = False
        workspace_kind = ""
        base_commit = ""
        actual_workdir: str | None = None
        diff_base_dir = base_dir
        run_allowed = True
        direct_done = False
        direct_tool_calls: list[dict] = []
        if direct_agent is not None:
            direct_result = _run_direct_model_task(db_path, task, direct_agent, launch_prompt)
            status = str(direct_result.get("status") or "failed")
            error = str(direct_result.get("error") or "")
            answer = str(direct_result.get("answer") or "")
            exit_code = direct_result.get("exit_code")
            duration_ms = int(direct_result.get("duration_ms") or 0)
            tokens_in = int(direct_result.get("tokens_in") or 0)
            tokens_out = int(direct_result.get("tokens_out") or 0)
            num_turns = int(direct_result.get("num_turns") or 0)
            direct_tool_calls = list(direct_result.get("tool_calls") or [])
            direct_done = True
            run_allowed = False

        # 有原目录就在独立工作副本里跑；目录不存在（例如旧测试没传目录）沿用空 cwd
        # T10 审查跟进：reuse_workdir=True 时直接在原任务的工作副本里续跑，不再新建
        if not direct_done and base_dir and Path(base_dir).is_dir():
            if reuse_workdir:
                workspace_kind = task_meta.get("workspace_kind") or ""
                base_commit = task_meta.get("base_commit") or ""
                actual_workdir = base_dir
                diff_base_dir = str(task_meta.get("diff_base_dir") or base_dir)
                meta = dict(task_meta)
                if workspace_kind:
                    meta["workspace_kind"] = workspace_kind
                if base_commit:
                    meta["base_commit"] = base_commit
                conn = _open(db_path)
                try:
                    db.update_task(
                        conn,
                        task_id,
                        workdir=actual_workdir,
                        base_dir=base_dir,
                        meta=meta,
                    )
                finally:
                    conn.close()
            else:
                try:
                    info = workspace.prepare_workspace(base_dir, task_id)
                except Exception as exc:
                    status = "failed"
                    error = str(exc)
                    run_allowed = False
                else:
                    workspace_kind = info.get("kind") or ""
                    base_commit = info.get("base_commit") or ""
                    actual_workdir = info.get("workdir") or base_dir
                    meta = dict(task_meta)
                    meta["workspace_kind"] = workspace_kind
                    if base_commit:
                        meta["base_commit"] = base_commit
                    conn = _open(db_path)
                    try:
                        db.update_task(
                            conn,
                            task_id,
                            workdir=actual_workdir,
                            base_dir=base_dir,
                            branch=info.get("branch") or task.get("branch") or "",
                            meta=meta,
                        )
                    finally:
                        conn.close()

        # T14b：远程任务：先准备远端主机/目录、用 tar over ssh 上传本地工作副本
        remote_host_id = str(task.get("remote_host_id") or "").strip()
        remote_dir = str(task.get("remote_dir") or "").strip()
        remote_host = None
        remote_uploaded = False
        if run_allowed and (remote_host_id or remote_dir):
            if not remote_host_id or not remote_dir:
                status = "failed"
                error = "远程任务需要同时指定远程主机（remote_host_id）和远端目录（remote_dir）"
                run_allowed = False
            else:
                conn = _open(db_path)
                try:
                    remote_host = db.get_remote_host(conn, remote_host_id)
                finally:
                    conn.close()
                if not remote_host:
                    status = "failed"
                    error = "任务指定的远程主机不存在，可能已被删除"
                    run_allowed = False
                elif not workspace_kind or not actual_workdir:
                    status = "failed"
                    error = "远程任务需要先在本地准备一份工作副本，请检查任务目录是否存在"
                    run_allowed = False
                else:
                    try:
                        remote_dir = remote_hosts.validate_remote_dir(remote_dir)
                    except Exception as exc:
                        status = "failed"
                        error = str(exc)
                        run_allowed = False
                    else:
                        up_step = _record_task_step(
                            db_path,
                            task_id,
                            "上传工作副本到远程主机",
                            f"{remote_host.get('username', '')}@{remote_host.get('address', '')}:{remote_host.get('port', 22)} {remote_dir}",
                        )
                        try:
                            remote_hosts.upload_dir(remote_host, actual_workdir, remote_dir)
                        except Exception as exc:
                            _finish_task_step(db_path, up_step, "error", str(exc))
                            status = "failed"
                            error = f"上传工作副本到远程主机失败：{exc}"
                            run_allowed = False
                        else:
                            remote_uploaded = True
                            _finish_task_step(
                                db_path, up_step, "done", "已用 tar over ssh 上传到远端目录"
                            )

        argv = None
        remote_cmd = ""
        is_custom_cli = False
        if run_allowed:
            if remote_host is not None:
                try:
                    custom_cmd = str(
                        task_meta.get("remote_command") or task_meta.get("remote_cmd") or ""
                    ).strip()
                    if custom_cmd:
                        remote_cmd = custom_cmd
                        is_stream = "stream-json" in custom_cmd
                    else:
                        cli_path = remote_hosts.remote_which(remote_host, cli)
                        if not cli_path:
                            hint = (
                                f"远端主机上没有找到命令行工具「{cli}」。"
                                "请先在远端装好它，或者在任务里填写远程命令（remote_command 字段，"
                                "例如 claude -p ... 或 codex ...）后重试。"
                            )
                            status = "needs_input"
                            error = hint
                            answer = hint
                            run_allowed = False
                            _record_task_step(
                                db_path,
                                task_id,
                                "检查远端命令行工具",
                                hint,
                                status="error",
                            )
                        else:
                            _record_task_step(
                                db_path,
                                task_id,
                                "检查远端命令行工具",
                                f"{cli} -> {cli_path}",
                                status="done",
                            )
                            remote_cmd, is_stream = remote_hosts.build_remote_cli_command(
                                cli,
                                cli_path,
                                launch_prompt,
                                mode,
                                continue_=continue_session,
                            )
                except Exception as exc:
                    status = "failed"
                    error = f"准备远程命令失败：{exc}"
                    run_allowed = False
            else:
                try:
                    if task_agent is not None:
                        argv, is_stream, is_custom_cli = build_agent_command(
                            task_agent,
                            launch_prompt,
                            mode,
                            continue_=continue_session,
                            db_path=db_path,
                        )
                    else:
                        argv, is_stream = build_command(
                            cli, launch_prompt, mode, continue_=continue_session
                        )
                    mcp_config_path = mcp_config_path_from_argv(argv)
                except Exception as exc:
                    status = "failed"
                    error = str(exc)
                    argv = None
                    is_custom_cli = False

        remote_ran = False
        if argv is not None or (run_allowed and remote_host is not None and remote_cmd):
            if is_stream:
                on_step, on_step_update = _make_parser_callbacks(db_path, task_id)
                parser_mcp_names: dict = {}
                if task_agent is not None and not agents.is_direct_agent(task_agent):
                    for server in load_agent_mcp_servers(task_agent, db_path):
                        server_id = str(server.get("id") or "")
                        server_name = str(server.get("name") or "")
                        if server_id and server_name:
                            parser_mcp_names[mcp_server_key(server_id)] = server_name
                parser = StreamParser(
                    on_step=on_step,
                    on_step_update=on_step_update,
                    mcp_names=parser_mcp_names,
                )

            def on_line(line: str) -> None:
                if parser is not None:
                    parser.feed(line)

            res = None
            remote_stderr = ""
            if argv is not None:
                def on_proc(proc: subprocess.Popen) -> None:
                    with handle.lock:
                        handle.proc = proc
                        stopping = handle.stop_event.is_set()
                    if stopping:
                        runner.terminate(proc)

                try:
                    task_env = _task_env(task, db_path)
                    if mcp_config_path:
                        task_env = _mcp_safe_task_env(task_env)
                    run_kwargs = dict(
                        cwd=actual_workdir,
                        env=task_env,
                        timeout=timeout_seconds,
                        on_line=on_line,
                        on_proc=on_proc,
                    )
                    if is_custom_cli:
                        # 自定义命令：提示词从 stdin 写进去，stderr 单独收集做错误尾巴
                        run_kwargs["stdin_text"] = launch_prompt
                        run_kwargs["capture_stderr"] = True
                    res = runner.run_process(argv, **run_kwargs)
                except Exception as exc:
                    status = "failed"
                    error = f"启动或执行失败：{exc}"
            else:
                remote_step = _record_task_step(
                    db_path,
                    task_id,
                    "在远端执行任务",
                    f"{cli} @ {remote_dir}",
                )
                try:
                    rr = remote_hosts.run_in_dir(
                        remote_host,
                        remote_dir,
                        remote_cmd,
                        timeout=timeout_seconds,
                        on_line=on_line,
                    )
                    remote_stderr = rr.stderr or ""
                    output_parts = []
                    if rr.stdout.strip():
                        output_parts.append(rr.stdout.strip())
                    if rr.stderr.strip() and rr.stderr.strip() not in rr.stdout:
                        output_parts.append(rr.stderr.strip())
                    res = runner.RunResult(
                        returncode=rr.returncode,
                        output="\n".join(output_parts),
                        duration_ms=rr.duration_ms,
                        timed_out=rr.timed_out,
                        lines=rr.lines,
                    )
                except Exception as exc:
                    status = "failed"
                    error = f"在远端执行失败：{exc}"
                remote_ran = res is not None
                if res is not None:
                    _finish_task_step(
                        db_path,
                        remote_step,
                        "done" if res.returncode == 0 and not res.timed_out else "error",
                        f"退出码 {res.returncode}" if res.returncode else "远程任务完成",
                    )
                else:
                    _finish_task_step(db_path, remote_step, "error", error)

            # T52：任务已经跑完（成功/失败/超时/异常），马上删除临时 MCP 配置文件
            if mcp_config_path:
                cleanup_mcp_config_file(mcp_config_path)
                mcp_config_path = ""

            if res is None:
                if parser is not None:
                    parser.finish_open_steps("error")
            else:
                exit_code = res.returncode
                duration_ms = res.duration_ms

                if handle.stop_event.is_set():
                    status = "cancelled"
                    error = "任务已停止"
                elif res.timed_out:
                    status = "timeout"
                    shown = int(timeout_seconds) if float(timeout_seconds).is_integer() else timeout_seconds
                    error = f"任务超时（超过 {shown} 秒），已终止"
                elif res.returncode == 0 and not (parser is not None and parser.is_error):
                    status = "done"
                else:
                    status = "failed"
                    if is_custom_cli and getattr(res, "stderr", "").strip():
                        tail = _preview(res.stderr, 300)
                        error = f"命令退出码 {res.returncode}：{tail}"
                    elif parser is not None and parser.is_error:
                        error = _preview(parser.final_answer(), 300) or f"任务执行出错（退出码 {res.returncode}）"
                    elif remote_stderr and (
                        res.returncode == 255 or remote_hosts.looks_like_ssh_error(remote_stderr)
                    ):
                        error = remote_hosts.classify_ssh_error(
                            remote_stderr, res.returncode, res.timed_out
                        )
                    else:
                        tail = _preview(res.output, 300)
                        error = f"命令退出码 {res.returncode}" + (f"：{tail}" if tail else "")

                if parser is not None:
                    if status == "done":
                        parser.finish_open_steps("done")
                    elif status == "cancelled":
                        parser.finish_open_steps("stopped")
                    else:
                        parser.finish_open_steps("error")

                    answer = parser.final_answer()
                    if not answer:
                        answer = "\n".join(parser.raw_lines).strip()
                    if not answer and not parser.saw_event:
                        answer = res.output.strip()
                    tokens_in = parser.tokens_in
                    tokens_out = parser.tokens_out
                    cached_tokens = parser.cached_tokens
                    cost_usd = parser.cost_usd
                    num_turns = parser.num_turns
                    if parser.duration_ms:
                        duration_ms = parser.duration_ms
                else:
                    # 非 stream-json 的 CLI：整段输出当最终答复；
                    # T15：输出很长时按任务日志规则压短（原文入库可回查）
                    answer = res.output.strip()
                    try:
                        answer, _, _ = compress.compress_and_store(
                            db_path,
                            answer,
                            task_id=task_id,
                            kind="auto",
                            enabled_check=True,
                        )
                    except Exception:
                        pass

            # T16：助手回复落库前按说话档位做本地兜底精简（normal / 文言档不动）
            if voice_level != "normal":
                try:
                    answer = voice.fallback_compact(answer, voice_level)
                except Exception:
                    pass

        # T14b：远程命令跑完后把远端目录打包拉回，覆盖本地工作副本（供 T10 收集改动）
        if remote_host is not None and remote_uploaded and actual_workdir and remote_ran:
            dl_step = _record_task_step(
                db_path, task_id, "拉回远端改动", f"从 {remote_dir} 用 tar over ssh 拉回"
            )
            try:
                remote_hosts.download_dir(remote_host, remote_dir, actual_workdir)
            except Exception as exc:
                _finish_task_step(db_path, dl_step, "error", str(exc))
                if status == "done":
                    status = "failed"
                extra = f"拉回远端改动失败：{exc}"
                error = (error + "；" + extra) if error else extra
            else:
                _finish_task_step(
                    db_path, dl_step, "done", "已拉回远端目录并覆盖本地工作副本"
                )

        # T10：跟进任务如果接不上原会话，在结果里明确标注
        review_notice = str(task_meta.get("review_notice") or "").strip()
        if review_notice and review_notice not in (answer or ""):
            if answer:
                answer = answer.rstrip() + "\n\n（提示：" + review_notice + "）"
            else:
                answer = "（提示：" + review_notice + "）"

        # 任务结束后算出改过哪些文件，并收集结构化 diff 存进任务记录
        changed: list[str] = []
        diff_info: dict = {}
        if workspace_kind and actual_workdir:
            try:
                diff_info = workspace.collect_changes(
                    workspace_kind,
                    actual_workdir,
                    diff_base_dir,
                    base_commit,
                )
                changed = [
                    str(f.get("path") or "")
                    for f in (diff_info.get("files") or [])
                    if f.get("path")
                ]
            except Exception:
                diff_info = {}
                changed = []
            if not changed:
                try:
                    changed = workspace.changed_files(
                        workspace_kind,
                        actual_workdir,
                        diff_base_dir,
                        base_commit,
                    )
                except Exception:
                    changed = []

        conn = _open(db_path)
        try:
            # T35：标记本次是否真的拿到模型返回的 usage，避免把「没记录」当成实测 0
            latest = db.get_task(conn, task_id)
            final_meta = dict((latest or {}).get("meta") or {})
            final_meta["usage_recorded"] = bool(
                parser is not None and getattr(parser, "_usage_from_result", False)
            )
            if direct_tool_calls:
                final_meta["mcp_tool_calls"] = direct_tool_calls
            db.update_task(
                conn,
                task_id,
                status=status,
                finished_at=db.now_ms(),
                error=error,
                final_answer=answer,
                exit_code=exit_code,
                duration_ms=duration_ms,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cached_tokens=cached_tokens,
                cost_usd=cost_usd,
                num_turns=num_turns,
                changed_files=changed,
                diff_json=diff_info,
                meta=final_meta,
            )
            final_task = db.get_task(conn, task_id)
        finally:
            conn.close()

        # 状态已经落库，句柄先放掉：下面的通知/自动化回调可能慢（要发网络请求），
        # 别让「停止/重试」在这一刻看到任务还在跑而回 409。
        _unregister_handle(handle)

        # 先把最终答复回填到占位消息（最快，别让界面停在「任务进行中」），
        # 再做通知和自动化——那两步可能发网络请求、慢。
        if on_finish is not None and final_task is not None:
            try:
                on_finish(final_task)
            except Exception:
                pass

        # T14a：任务结束事件（完成/失败等）通知；没配机器人时内部直接跳过
        if final_task is not None:
            try:
                notifications.notify_task_finished(db_path, final_task)
            except Exception:
                pass

        # T18：任务完成 / 失败事件触发自动化规则（放在 on_finish 之后，不拖慢现有消息回填）
        if final_task is not None:
            try:
                from . import automation as _automation

                _automation.on_task_finished_safe(db_path, final_task)
            except Exception:
                pass
    finally:
        if mcp_config_path:
            cleanup_mcp_config_file(mcp_config_path)
            mcp_config_path = ""
        _unregister_handle(handle)
        _dispatch()


def _mark_task_cancelled(db_path, task_id: str) -> dict | None:
    if db_path is None:
        return None
    conn = _open(db_path)
    try:
        task = db.get_task(conn, task_id)
        if task and task.get("status") in ("queued", "running", "waiting_confirm"):
            meta = dict(task.get("meta") or {})
            meta.pop("pending_confirm", None)
            db.update_task(
                conn,
                task_id,
                status="cancelled",
                finished_at=db.now_ms(),
                error="任务已停止",
                meta=meta,
            )
            task = db.get_task(conn, task_id)
        return task
    finally:
        conn.close()


def confirm_task(
    task_id: str,
    db_path=None,
    *,
    on_finish=None,
) -> dict | None:
    """T19b：确认执行停在「等待确认」的高危任务，放回调度器真跑。"""
    with _active_lock:
        item = _paused.pop(task_id, None)
    target_db = db_path if db_path is not None else (item.db_path if item else None)
    if target_db is None:
        return None
    conn = _open(target_db)
    try:
        task = db.get_task(conn, task_id)
        if not task:
            return None
        if task.get("status") != "waiting_confirm":
            raise ExecutorError("任务不在等待确认状态")
        meta = dict(task.get("meta") or {})
        meta.pop("pending_confirm", None)
        meta["dangerous_confirmed"] = True
        meta["dangerous_confirmed_at"] = db.now_ms()
        db.update_task(
            conn,
            task_id,
            status="queued",
            error="",
            meta=meta,
        )
        updated = db.get_task(conn, task_id)
    finally:
        conn.close()
    finalizer = item.on_finish if (item is not None and item.on_finish is not None) else on_finish
    timeout = item.timeout if item is not None else None
    launch_task(target_db, task_id, timeout=timeout, on_finish=finalizer)
    return updated


def reject_task(task_id: str, db_path=None, *, on_finish=None) -> dict | None:
    """T19b：取消停在「等待确认」的高危任务，标为已取消。"""
    with _active_lock:
        item = _paused.pop(task_id, None)
    target_db = db_path if db_path is not None else (item.db_path if item else None)
    if target_db is None:
        return None
    conn = _open(target_db)
    try:
        task = db.get_task(conn, task_id)
        if not task:
            return None
        if task.get("status") != "waiting_confirm":
            raise ExecutorError("任务不在等待确认状态")
        meta = dict(task.get("meta") or {})
        meta.pop("pending_confirm", None)
        meta["dangerous_rejected"] = True
        db.update_task(
            conn,
            task_id,
            status="cancelled",
            finished_at=db.now_ms(),
            error="已取消高危命令",
            meta=meta,
        )
        db.add_step(
            conn,
            task_id,
            "已取消高危命令",
            "",
            kind="safety",
            tool="safety",
            summary="用户点了取消，任务没有执行",
            status="stopped",
        )
        updated = db.get_task(conn, task_id)
    finally:
        conn.close()
    finalizer = item.on_finish if (item is not None and item.on_finish is not None) else on_finish
    if finalizer is not None and updated is not None:
        try:
            finalizer(updated)
        except Exception:
            pass
    return updated


def stop_task(task_id: str, db_path=None, wait: float = 10.0) -> dict | None:
    """停止任务：排队中的直接从队列撤掉；跑着的整组终止子进程。"""
    paused_item = None
    with _active_lock:
        paused_item = _paused.pop(task_id, None)
    if paused_item is not None:
        target_db = db_path if db_path is not None else paused_item.db_path
        final_task = _mark_task_cancelled(target_db, task_id)
        if final_task is not None and paused_item.on_finish is not None:
            try:
                paused_item.on_finish(final_task)
            except Exception:
                pass
        if db_path is None:
            return None
        return final_task

    queued_item = None
    with _active_lock:
        for i, item in enumerate(_pending):
            if item.task_id == task_id:
                queued_item = _pending.pop(i)
                break
    if queued_item is not None:
        target_db = db_path if db_path is not None else queued_item.db_path
        final_task = _mark_task_cancelled(target_db, task_id)
        if final_task is not None and queued_item.on_finish is not None:
            try:
                queued_item.on_finish(final_task)
            except Exception:
                pass
        if db_path is None:
            return None
        return final_task

    handle = get_handle(task_id)
    if handle is not None:
        handle.stop_event.set()
        with handle.lock:
            proc = handle.proc
        if proc is not None:
            try:
                runner.terminate(proc, timeout=5.0)
            except Exception:
                pass
        thread = handle.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=wait)
    if db_path is None:
        return None
    task = _mark_task_cancelled(db_path, task_id) if handle is None else None
    if task is None:
        conn = _open(db_path)
        try:
            task = db.get_task(conn, task_id)
        finally:
            conn.close()
    return task


def retry_task(
    db_path,
    task_id: str,
    *,
    timeout=None,
    on_finish=None,
) -> str | None:
    """用同一个任务文本再跑一次：新建任务 id（保留旧记录），返回新 id。"""
    conn = _open(db_path)
    try:
        old = db.get_task(conn, task_id)
        if not old:
            return None
        meta = dict(old.get("meta") or {})
        meta["retry_of"] = task_id
        # T16：重试按当前全局档位重新解析，不沿用上一次落进任务记录的生效档位
        meta.pop("voice_level", None)
        # T19b：重试要重新走高危命令确认
        for confirm_key in ("dangerous_confirmed", "pending_confirm", "dangerous_rejected"):
            meta.pop(confirm_key, None)
        original_dir = old.get("base_dir") or old.get("workdir") or ""
        new_id = db.create_task(
            conn,
            old.get("prompt") or "",
            title=old.get("title") or "",
            session_id=old.get("session_id"),
            workdir=original_dir,
            base_dir=original_dir,
            cli=old.get("cli") or "claude",
            model=old.get("model") or "",
            meta=meta,
            mode=old.get("mode") or MODE_READONLY,
            remote_host_id=old.get("remote_host_id") or "",
            remote_dir=old.get("remote_dir") or "",
            agent_id=old.get("agent_id") or "",
        )
    finally:
        conn.close()
    launch_task(db_path, new_id, timeout=timeout, on_finish=on_finish)
    return new_id

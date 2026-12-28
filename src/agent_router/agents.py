"""T30 多智能体数据层：agents 列表、每智能体 Key、状态计算与增删改查。

约定：
- 配置放在 config.json 的 agents 列表，第一项作为默认智能体。
- 每个智能体单独的 Key 存在 keys.json 的 "agent:<id>" 下（providers 模块负责）。
- 状态不落库，按 tasks 表里该智能体的活动任务实时算：
  running=正在干活 / no_cli=没装 CLI / no_key=没配 Key / idle=空闲。
- 所有用户可见错误都是中文。
- 只用标准库。
"""

from __future__ import annotations

import colorsys
import json
import re
import secrets
import shlex
import time

from . import clis
from . import config as cfgmod
from . import db
from . import providers
from . import runner
from . import wizard

DEFAULT_AGENT_NAME = "默认智能体"
CUSTOM_CLI_ID = "custom"
CUSTOM_CLI_NAME = "自定义命令"
# T48/T49：直连模型的智能体（不经过命令行，直接调 OpenAI 兼容或 Anthropic 协议接口）
DIRECT_CLI_ID = "direct"
DIRECT_CLI_NAME = "直连模型（OpenAI / Anthropic）"
_DIRECT_CLI_ALIASES = {
    "direct",
    "api",
    "model",
    "openai",
    "ollama",
    "direct_model",
    "直连",
    "直连模型",
}

# 这些任务状态都算「正在干活」（排队、运行、等确认、等补充输入）
ACTIVE_TASK_STATUSES = ("queued", "running", "waiting_confirm", "needs_input")

STATUS_TEXT = {
    "idle": "空闲",
    "running": "正在干活",
    "no_cli": "没装 CLI",
    "no_key": "没配 Key",
}

# 检测单个 CLI 的超时（秒），避免某条命令卡住整个列表
DETECT_TIMEOUT = 2.0

# T46：智能体快捷键
HOTKEY_FORMAT_ERROR = "快捷键要带修饰键，例如 Alt+1 或 Ctrl+Shift+K"
# 规范化顺序固定为 Ctrl、Alt、Shift、Meta（Mac 上 Meta 即 ⌘）
HOTKEY_MODIFIER_ORDER = ("Ctrl", "Alt", "Shift", "Meta")
_HOTKEY_MODIFIER_ALIASES = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "option": "Alt",
    "opt": "Alt",
    "shift": "Shift",
    "meta": "Meta",
    "cmd": "Meta",
    "command": "Meta",
    "⌘": "Meta",
}
_HOTKEY_MAIN_KEY_RE = re.compile(r"^(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))$")

# T45：智能体回复颜色
COLOR_FORMAT_ERROR = "颜色格式不对，请输入像 #ff8a8a 这样的六位十六进制颜色"
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
# 相对亮度（WCAG）：太暗在深色底上看不清，太亮在浅色底上看不清
COLOR_MIN_LUMINANCE = 0.12
COLOR_MAX_LUMINANCE = 0.85
# 亮色主题消息气泡底色（对应 style.css 里亮色的 --panel-2），按最严格的一块底色算对比度
LIGHT_BG_RGB = (0xED, 0xF2, 0xEE)
LIGHT_TEXT_MIN_CONTRAST = 4.5


class AgentError(Exception):
    """智能体管理相关的错误，消息是给用户看的中文。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def new_agent_id() -> str:
    """生成 ag_ + 8 位小写十六进制 id。"""
    return "ag_" + secrets.token_hex(4)


def _provider_map(cfg: dict) -> dict:
    pcfg = cfg.get("provider")
    if not isinstance(pcfg, dict):
        return {}
    entries = pcfg.get("providers")
    return entries if isinstance(entries, dict) else {}


def _default_provider_id(cfg: dict) -> str:
    pcfg = cfg.get("provider")
    raw = ""
    if isinstance(pcfg, dict):
        raw = str(pcfg.get("default") or "").strip()
    pid = providers.canonical_provider_id(raw) if raw else "deepseek"
    if pid not in providers.PRESETS:
        if "deepseek" in providers.PRESETS:
            return "deepseek"
        return next(iter(providers.PRESETS), pid)
    return pid


def _default_cli_id(cfg: dict) -> str:
    """现有 cfg["cli"] 优先，其次向导里选的 CLI；都没有就用 claude。"""
    raw = str(cfg.get("cli") or "").strip().lower()
    if not raw:
        wiz = cfg.get("wizard")
        if isinstance(wiz, dict):
            raw = str(wiz.get("cli") or "").strip().lower()
    if raw in clis.CLI_REGISTRY:
        return raw
    return "claude" if "claude" in clis.CLI_REGISTRY else ""


def _agent_list(cfg: dict) -> list[dict]:
    raw = cfg.get("agents")
    if not isinstance(raw, list):
        return []
    return [a for a in raw if isinstance(a, dict)]


def _provider_model_default(cfg: dict, provider_id: str) -> str:
    entry = _provider_map(cfg).get(provider_id)
    if isinstance(entry, dict) and str(entry.get("model") or "").strip():
        return str(entry.get("model")).strip()
    preset = providers.PRESETS.get(provider_id)
    return preset.default_model if preset else ""


def _ensure_provider_entry(cfg: dict, provider_id: str) -> None:
    """供应商是内置预设但还没写进配置时补一条，免得执行时取不到 kind/base_url。"""
    configured = _provider_map(cfg)
    if provider_id in configured and isinstance(configured.get(provider_id), dict):
        return
    try:
        providers.add_provider(provider_id, cfg)
    except providers.ProviderError:
        # 校验阶段已经确认是预设，这里兜底即可
        pass


# ---------------------------------------------------------------------------
# 迁移：没有 agents 或为空时建一条默认智能体
# ---------------------------------------------------------------------------


def migrate_agents(cfg: dict) -> bool:
    """config 里没有 agents 或为空时补一条默认智能体；改了就返回 True。

    老智能体没有 mcp_ids 字段时补成 '[]'（JSON 数组字符串）。
    """
    raw = cfg.get("agents")
    if isinstance(raw, list) and raw:
        changed = False
        for item in raw:
            if isinstance(item, dict) and "mcp_ids" not in item:
                item["mcp_ids"] = "[]"
                changed = True
        return changed
    provider_id = _default_provider_id(cfg)
    agent = {
        "id": new_agent_id(),
        "name": DEFAULT_AGENT_NAME,
        "cli": _default_cli_id(cfg),
        "command": "",
        "provider_id": provider_id,
        "model": _provider_model_default(cfg, provider_id),
        "base_url": "",
        "work_dir": "",
        "mcp_ids": "[]",
        "created_at": int(time.time()),
    }
    cfg["agents"] = [agent]
    return True


def ensure_agents(cfg: dict, *, save: bool = False) -> list[dict]:
    """确保 cfg 里有 agents 列表；save=True 时顺便落盘。"""
    changed = migrate_agents(cfg)
    if changed and save:
        cfgmod.save_config(cfg)
    return _agent_list(cfg)


def find_agent(cfg: dict, agent_id: str) -> dict | None:
    aid = str(agent_id or "").strip()
    if not aid:
        return None
    for agent in _agent_list(cfg):
        if str(agent.get("id") or "") == aid:
            return agent
    return None


def default_agent(cfg: dict) -> dict | None:
    items = _agent_list(cfg)
    return items[0] if items else None


def default_agent_id(cfg: dict) -> str:
    agent = default_agent(cfg)
    return str(agent.get("id") or "") if agent else ""


# ---------------------------------------------------------------------------
# 校验与增删改
# ---------------------------------------------------------------------------


def _as_str(data: dict, key: str, label: str, *, allow_empty: bool = True, max_len: int = 1000) -> str:
    value = data.get(key, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise AgentError(f"{label}必须是字符串")
    value = value.strip()
    if "\x00" in value:
        raise AgentError(f"{label}不合法")
    if not allow_empty and not value:
        raise AgentError(f"{label}不能为空")
    if len(value) > max_len:
        raise AgentError(f"{label}太长")
    return value


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    return (
        int(value[1:3], 16),
        int(value[3:5], 16),
        int(value[5:7], 16),
    )


def _rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    return "#%02x%02x%02x" % tuple(
        max(0, min(255, int(round(channel * 255)))) for channel in rgb
    )


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    """按 WCAG 公式算相对亮度，用来判断颜色是否太暗或太亮。"""
    channels = []
    for value in rgb:
        c = value / 255.0
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast_ratio(lum_a: float, lum_b: float) -> float:
    high, low = max(lum_a, lum_b), min(lum_a, lum_b)
    return (high + 0.05) / (low + 0.05)


def normalize_agent_color(raw) -> str:
    """校验回复颜色：空值表示恢复默认色，否则必须是看得清的 #rrggbb。"""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise AgentError(COLOR_FORMAT_ERROR)
    value = raw.strip()
    if not value:
        return ""
    if not _COLOR_RE.match(value):
        raise AgentError(COLOR_FORMAT_ERROR)
    value = value.lower()
    lightness = _relative_luminance(_hex_to_rgb(value))
    if lightness < COLOR_MIN_LUMINANCE or lightness > COLOR_MAX_LUMINANCE:
        raise AgentError(COLOR_FORMAT_ERROR)
    return value


def agent_color_light(color: str) -> str:
    """亮色主题用的颜色：浅色底上对比度不够 4.5:1 时，保持色相压暗一档。"""
    if not color:
        return ""
    bg_lum = _relative_luminance(LIGHT_BG_RGB)

    def ratio_for(hex_value: str) -> float:
        return _contrast_ratio(_relative_luminance(_hex_to_rgb(hex_value)), bg_lum)

    if ratio_for(color) >= LIGHT_TEXT_MIN_CONTRAST:
        return color
    r, g, b = (channel / 255.0 for channel in _hex_to_rgb(color))
    hue, lightness, saturation = colorsys.rgb_to_hls(r, g, b)
    low, high = 0.0, lightness
    best = 0.0
    # 二分找能过对比度（留一点余量）的最亮值，尽量保留原色观感
    for _ in range(24):
        mid = (low + high) / 2
        candidate = _rgb_to_hex(colorsys.hls_to_rgb(hue, mid, saturation))
        if ratio_for(candidate) >= LIGHT_TEXT_MIN_CONTRAST + 0.1:
            best = mid
            low = mid
        else:
            high = mid
    result = _rgb_to_hex(colorsys.hls_to_rgb(hue, best, saturation))
    # 四舍五入偶尔会让对比度差一点，兜底再压暗一档
    while ratio_for(result) < LIGHT_TEXT_MIN_CONTRAST and best > 0:
        best = max(0.0, best - 0.005)
        result = _rgb_to_hex(colorsys.hls_to_rgb(hue, best, saturation))
    return result


def _agent_color_pair(agent: dict) -> tuple[str, str]:
    """读取智能体已存的颜色；老数据/异常值当作没设颜色。"""
    raw = agent.get("color")
    if not isinstance(raw, str):
        return "", ""
    try:
        color = normalize_agent_color(raw)
    except AgentError:
        return "", ""
    if not color:
        return "", ""
    return color, agent_color_light(color)


def normalize_agent_hotkey(raw) -> str:
    """T46：校验并规范化智能体快捷键；空值表示没设。

    合法格式：至少一个修饰键（Ctrl / Alt / Shift / Meta）加一个主键
    （A-Z、0-9、F1-F12），修饰键按 Ctrl+Alt+Shift+Meta 顺序、用 + 连接，
    主键大写。不合法统一报中文错误。
    """
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise AgentError(HOTKEY_FORMAT_ERROR)
    value = raw.strip()
    if not value:
        return ""
    parts = [part.strip() for part in value.split("+")]
    if not parts or any(not part for part in parts):
        raise AgentError(HOTKEY_FORMAT_ERROR)
    modifiers: set[str] = set()
    main_key = ""
    for part in parts:
        lower = part.lower()
        if lower in _HOTKEY_MODIFIER_ALIASES:
            modifiers.add(_HOTKEY_MODIFIER_ALIASES[lower])
            continue
        if main_key:
            # 只允许一个主键
            raise AgentError(HOTKEY_FORMAT_ERROR)
        upper = part.upper()
        if not _HOTKEY_MAIN_KEY_RE.match(upper):
            raise AgentError(HOTKEY_FORMAT_ERROR)
        main_key = upper
    if not modifiers or not main_key:
        raise AgentError(HOTKEY_FORMAT_ERROR)
    ordered = [mod for mod in HOTKEY_MODIFIER_ORDER if mod in modifiers]
    ordered.append(main_key)
    return "+".join(ordered)


def _hotkey_identity(hotkey: str) -> str:
    """比较快捷键冲突用：忽略大小写和修饰键顺序（规范化后本已统一）。"""
    return str(hotkey or "").strip().lower()


def _agent_hotkey(agent: dict) -> str:
    """读取智能体已存的快捷键；老数据/异常值当作没设。"""
    raw = agent.get("hotkey")
    if not isinstance(raw, str):
        return ""
    try:
        return normalize_agent_hotkey(raw)
    except AgentError:
        return ""


def _check_hotkey_conflict(cfg: dict, agent_id: str, hotkey: str) -> None:
    """同一工作台里两个智能体不能设同一个快捷键，冲突时中文报出占用者名字。"""
    if not hotkey:
        return
    target = _hotkey_identity(hotkey)
    for other in _agent_list(cfg):
        other_id = str(other.get("id") or "")
        if other_id and other_id == str(agent_id or ""):
            continue
        existing = _agent_hotkey(other)
        if existing and _hotkey_identity(existing) == target:
            name = str(other.get("name") or "").strip() or "未命名智能体"
            raise AgentError(f"这个快捷键已经被「{name}」占用了")


def _normalize_cli(cfg: dict, raw: str, command: str) -> tuple[str, str]:
    cli = str(raw or "").strip().lower()
    if not cli:
        raise AgentError("请选择智能体类型（cli）")
    if cli in _DIRECT_CLI_ALIASES:
        return DIRECT_CLI_ID, ""
    if cli == CUSTOM_CLI_ID:
        if not command:
            raise AgentError("自定义智能体必须填写命令（command）")
        return CUSTOM_CLI_ID, command
    try:
        spec = clis.get_cli(cli)
    except clis.CliError as exc:
        raise AgentError(str(exc)) from exc
    return spec.id, ""


def is_direct_cli(cli: str) -> bool:
    """是不是直连模型的智能体（不跑命令行子进程）。"""
    return str(cli or "").strip().lower() == DIRECT_CLI_ID


def is_direct_agent(agent: dict | None) -> bool:
    if not isinstance(agent, dict):
        return False
    if agent.get("direct") is True:
        return True
    return is_direct_cli(str(agent.get("cli") or ""))


def parse_mcp_ids(raw) -> list[str]:
    """把 agent.mcp_ids（JSON 数组字符串或列表）解析成 id 列表，异常值当空。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return []
    elif isinstance(raw, (list, tuple)):
        parsed = list(raw)
    else:
        return []
    if not isinstance(parsed, list):
        return []
    out: list[str] = []
    for item in parsed:
        if isinstance(item, str) and item.strip() and item.strip() not in out:
            out.append(item.strip())
    return out


def _normalize_mcp_ids(raw) -> list[str]:
    """校验请求里传来的 mcp_ids：数组或 JSON 数组字符串，元素是字符串。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise AgentError("mcp_ids 必须是 JSON 数组") from exc
    elif isinstance(raw, (list, tuple)):
        parsed = list(raw)
    else:
        raise AgentError("mcp_ids 必须是数组")
    if not isinstance(parsed, list):
        raise AgentError("mcp_ids 必须是数组")
    if len(parsed) > 100:
        raise AgentError("MCP 服务器最多勾选 100 个")
    out: list[str] = []
    for item in parsed:
        if not isinstance(item, str):
            raise AgentError("mcp_ids 的每一项必须是字符串")
        mid = item.strip()
        if not mid:
            continue
        if len(mid) > 64 or "\x00" in mid:
            raise AgentError("MCP 服务器编号不合法")
        if mid not in out:
            out.append(mid)
    return out


def _validate_mcp_ids(ids: list[str], db_path=None) -> list[str]:
    """确认每个 id 在 mcp_servers 表里真的存在。"""
    if not ids:
        return []
    conn = None
    try:
        conn = db.connect(db_path) if db_path else db.connect()
        for mid in ids:
            if db.get_mcp_server(conn, mid) is None:
                raise AgentError(f"MCP 服务器不存在：{mid}")
    finally:
        if conn is not None:
            conn.close()
    return ids


def _normalize_provider_id(raw, cfg: dict | None = None) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise AgentError("请选择模型供应商（provider_id）")
    pid = providers.canonical_provider_id(raw)
    configured = _provider_map(cfg or {})
    if pid not in providers.PRESETS and not isinstance(configured.get(pid), dict):
        known = "、".join(providers.PRESETS.keys())
        raise AgentError(f"没有这个供应商：{raw}（内置的有：{known}）")
    return pid


def _set_key_from_data(agent_id: str, data: dict) -> str:
    """从请求体里取 api_key 存成智能体 Key；没传或为空就不动，返回打码文本（可能为空）。"""
    if "api_key" not in data:
        return ""
    value = data.get("api_key")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise AgentError("API Key 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        return ""
    try:
        return providers.set_agent_key(agent_id, cleaned)
    except providers.ProviderError as exc:
        raise AgentError(str(exc)) from exc


def create_agent(cfg: dict, data: dict, *, db_path=None) -> dict:
    """新建智能体，写回 cfg；返回新建的智能体字典。"""
    if not isinstance(data, dict):
        raise AgentError("请求体应该是 JSON 对象")
    ensure_agents(cfg)
    name = _as_str(data, "name", "智能体名字", allow_empty=False, max_len=100)
    command = _as_str(data, "command", "自定义命令", max_len=4000)
    cli, command = _normalize_cli(cfg, data.get("cli", ""), command)
    provider_id = _normalize_provider_id(data.get("provider_id", ""), cfg)
    model = _as_str(data, "model", "模型名", max_len=200)
    base_url = _as_str(data, "base_url", "接口地址", max_len=1000)
    work_dir = _as_str(data, "work_dir", "工作目录", max_len=1000)
    color = normalize_agent_color(data.get("color"))
    hotkey = normalize_agent_hotkey(data.get("hotkey"))
    _check_hotkey_conflict(cfg, "", hotkey)
    mcp_ids: list[str] = []
    if "mcp_ids" in data:
        mcp_ids = _validate_mcp_ids(_normalize_mcp_ids(data.get("mcp_ids")), db_path)
    _ensure_provider_entry(cfg, provider_id)

    existing_ids = {str(a.get("id") or "") for a in _agent_list(cfg)}
    agent_id = new_agent_id()
    while agent_id in existing_ids:
        agent_id = new_agent_id()
    agent = {
        "id": agent_id,
        "name": name,
        "cli": cli,
        "command": command,
        "provider_id": provider_id,
        "model": model,
        "base_url": base_url,
        "work_dir": work_dir,
        "color": color,
        "hotkey": hotkey,
        "mcp_ids": json.dumps(mcp_ids, ensure_ascii=False),
        "created_at": int(time.time()),
    }
    cfg.setdefault("agents", []).append(agent)
    if "api_key" in data:
        _set_key_from_data(agent_id, data)
    cfgmod.save_config(cfg)
    return agent


def update_agent(cfg: dict, agent_id: str, data: dict, *, db_path=None) -> dict:
    """局部更新智能体；api_key 只写密钥文件，返回的 agent 不含明文。"""
    if not isinstance(data, dict):
        raise AgentError("请求体应该是 JSON 对象")
    ensure_agents(cfg)
    agent = find_agent(cfg, agent_id)
    if not agent:
        raise AgentError("智能体不存在", 404)
    # 快捷键先校验再改其它字段，避免失败时改了一半配置
    next_hotkey = None
    if "hotkey" in data:
        next_hotkey = normalize_agent_hotkey(data.get("hotkey"))
        _check_hotkey_conflict(cfg, str(agent.get("id") or ""), next_hotkey)
    next_mcp_ids = None
    if "mcp_ids" in data:
        next_mcp_ids = _validate_mcp_ids(_normalize_mcp_ids(data.get("mcp_ids")), db_path)
    if "name" in data:
        agent["name"] = _as_str(data, "name", "智能体名字", allow_empty=False, max_len=100)
    if "command" in data:
        command = _as_str(data, "command", "自定义命令", max_len=4000)
        if str(agent.get("cli") or "") == CUSTOM_CLI_ID and not command:
            raise AgentError("自定义智能体必须填写命令（command）")
        agent["command"] = command
    if "provider_id" in data:
        pid = _normalize_provider_id(data.get("provider_id"), cfg)
        _ensure_provider_entry(cfg, pid)
        agent["provider_id"] = pid
    if "model" in data:
        agent["model"] = _as_str(data, "model", "模型名", max_len=200)
    if "base_url" in data:
        agent["base_url"] = _as_str(data, "base_url", "接口地址", max_len=1000)
    if "work_dir" in data:
        agent["work_dir"] = _as_str(data, "work_dir", "工作目录", max_len=1000)
    if "color" in data:
        # 传空字符串 = 恢复默认色；不传就不改
        agent["color"] = normalize_agent_color(data.get("color"))
    if next_hotkey is not None:
        # 传空字符串 = 清空快捷键；不传就不改
        agent["hotkey"] = next_hotkey
    if next_mcp_ids is not None:
        # 传空数组 = 取消全部勾选；不传就不改
        agent["mcp_ids"] = json.dumps(next_mcp_ids, ensure_ascii=False)
    if "api_key" in data:
        _set_key_from_data(agent["id"], data)
    cfgmod.save_config(cfg)
    return agent


def delete_agent(cfg: dict, agent_id: str) -> dict:
    """删智能体（连同它的单独 Key）；只剩一个时不让删。"""
    ensure_agents(cfg)
    agents = cfg.get("agents") or []
    idx = None
    for i, item in enumerate(agents):
        if isinstance(item, dict) and str(item.get("id") or "") == str(agent_id or "").strip():
            idx = i
            break
    if idx is None:
        raise AgentError("智能体不存在", 404)
    if len(agents) <= 1:
        raise AgentError("至少保留一个智能体")
    removed = agents.pop(idx)
    try:
        providers.delete_agent_key(str(removed.get("id") or ""))
    except providers.ProviderError:
        pass
    cfgmod.save_config(cfg)
    return {
        "ok": True,
        "deleted_id": str(removed.get("id") or ""),
        "default_id": default_agent_id(cfg),
    }


# ---------------------------------------------------------------------------
# 检测与状态
# ---------------------------------------------------------------------------


def _detect_cli_cached(cli_id: str, cache: dict) -> tuple[bool, str]:
    if cli_id in cache:
        return cache[cli_id]
    try:
        try:
            status = clis.detect_cli(cli_id, timeout=DETECT_TIMEOUT)
        except TypeError:
            # 测试里注入的假检测函数可能不接受 timeout 参数
            status = clis.detect_cli(cli_id)
        result = (bool(getattr(status, "found", False)), str(getattr(status, "version", "") or ""))
    except Exception:
        result = (False, "")
    cache[cli_id] = result
    return result


def _custom_command_found(command: str) -> bool:
    text = str(command or "").strip()
    if not text:
        return False
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = text.split()
    if not parts:
        return False
    return bool(runner.resolve_cli(parts[0]))


def _cli_name(cli: str) -> str:
    if is_direct_cli(cli):
        return DIRECT_CLI_NAME
    if cli == CUSTOM_CLI_ID:
        return CUSTOM_CLI_NAME
    spec = clis.CLI_REGISTRY.get(cli)
    return spec.name if spec else cli


def effective_agent_key(cfg: dict, agent: dict) -> str:
    """智能体自己的 Key 优先；没有就回退到它供应商的 Key。"""
    aid = str(agent.get("id") or "").strip()
    key = ""
    if aid:
        try:
            key = (providers.get_agent_key(aid) or "").strip()
        except providers.ProviderError:
            key = ""
    if key:
        return key
    pid = str(agent.get("provider_id") or "").strip()
    if not pid:
        return ""
    try:
        return (providers.get_api_key(pid) or "").strip()
    except providers.ProviderError:
        return ""


def _running_tasks_by_agent(tasks: list[dict] | None) -> dict[str, str]:
    """从任务列表里找出每个智能体正在干活的第一个 task_id（传进来的列表已按时间倒序）。"""
    out: dict[str, str] = {}
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        aid = str(task.get("agent_id") or "").strip()
        if not aid or aid in out:
            continue
        if str(task.get("status") or "") in ACTIVE_TASK_STATUSES:
            out[aid] = str(task.get("id") or "")
    return out


def agent_public(
    cfg: dict,
    agent: dict,
    *,
    cache: dict | None = None,
    active: dict[str, str] | None = None,
    detail: bool = False,
) -> dict:
    """整理接口返回的单个智能体视图（Key 只回打码）。"""
    cache = {} if cache is None else cache
    active = {} if active is None else active
    cli = str(agent.get("cli") or "")
    cli_name = _cli_name(cli)
    direct = is_direct_agent(agent)
    if direct:
        # 直连模型不依赖本机 CLI，永远算「已就绪」
        found = True
        version = ""
    elif cli == CUSTOM_CLI_ID:
        found = _custom_command_found(str(agent.get("command") or ""))
        version = ""
    else:
        found, version = _detect_cli_cached(cli, cache)
    provider_id = str(agent.get("provider_id") or "")
    try:
        provider_name = providers.provider_display_name(provider_id, cfg)
    except Exception:
        provider_name = provider_id
    key = effective_agent_key(cfg, agent)
    key_ok = bool(key)
    if direct and not key_ok:
        # 本机 Ollama 等本机地址默认不需要 Key
        entry = _provider_map(cfg).get(provider_id)
        preset = providers.PRESETS.get(provider_id)
        base_url = str(
            agent.get("base_url")
            or (entry.get("base_url") if isinstance(entry, dict) else "")
            or (preset.base_url if preset else "")
        ).strip()
        try:
            from . import direct_model

            key_ok = direct_model.is_local_endpoint(base_url)
        except Exception:
            key_ok = False
    has_key = bool(key)
    running_task_id = str(active.get(str(agent.get("id") or "")) or "")
    color, color_light = _agent_color_pair(agent)
    hotkey = _agent_hotkey(agent)
    if running_task_id:
        status = "running"
    elif not found:
        status = "no_cli"
    elif not key_ok:
        status = "no_key"
    else:
        status = "idle"
    item = {
        "id": str(agent.get("id") or ""),
        "name": str(agent.get("name") or ""),
        "cli": cli,
        "cli_name": cli_name,
        "direct": bool(direct),
        "found": bool(found),
        "version": version,
        "provider_id": provider_id,
        "provider_name": provider_name,
        "model": str(agent.get("model") or ""),
        "color": color,
        "color_light": color_light,
        "hotkey": hotkey,
        "mcp_ids": parse_mcp_ids(agent.get("mcp_ids")),
        "has_key": has_key,
        "key_masked": providers.mask_key(key),
        "status": status,
        "status_text": STATUS_TEXT.get(status, status),
        "running_task_id": running_task_id,
    }
    if detail:
        item.update(
            {
                "command": str(agent.get("command") or ""),
                "base_url": str(agent.get("base_url") or ""),
                "work_dir": str(agent.get("work_dir") or ""),
                "created_at": int(agent.get("created_at") or 0),
            }
        )
    return item


def list_agents_public(cfg: dict, tasks: list[dict] | None = None) -> list[dict]:
    agents = ensure_agents(cfg)
    cache: dict = {}
    active = _running_tasks_by_agent(tasks)
    return [agent_public(cfg, a, cache=cache, active=active) for a in agents]


# ---------------------------------------------------------------------------
# 候选列表
# ---------------------------------------------------------------------------


def list_candidates(cfg: dict) -> list[dict]:
    """内置 CLI 候选（4 个原有 + hermes），标出是否已添加成智能体。"""
    agents = ensure_agents(cfg)
    added = {str(a.get("cli") or "") for a in agents}
    cache: dict = {}
    items: list[dict] = []
    for spec in clis.list_clis():
        found, version = _detect_cli_cached(spec.id, cache)
        items.append(
            {
                "cli": spec.id,
                "name": spec.name,
                "found": found,
                "version": version,
                "install_hint": spec.install_hint(),
                "added": spec.id in added,
                "description": spec.description,
            }
        )
    # T48：直连模型的智能体（不依赖命令行，直接调 OpenAI 兼容接口，含本机 Ollama）
    items.append(
        {
            "cli": DIRECT_CLI_ID,
            "name": DIRECT_CLI_NAME,
            "found": True,
            "version": "",
            "install_hint": "",
            "added": DIRECT_CLI_ID in added,
            "description": "不经过命令行，直接调 OpenAI 兼容模型接口（本机 Ollama 也能用）；支持挂 MCP 工具。",
            "direct": True,
        }
    )
    return items


# ---------------------------------------------------------------------------
# 测连通（复用向导的测 Key 逻辑）
# ---------------------------------------------------------------------------


def test_agent(
    cfg: dict,
    agent_id: str,
    *,
    request_fn=None,
    timeout: float = providers.DEFAULT_TEST_TIMEOUT,
) -> dict:
    """用该智能体的 provider/base_url/model/Key 测连通，返回 {ok, message 中文}。"""
    agent = find_agent(cfg, agent_id)
    if not agent:
        raise AgentError("智能体不存在", 404)
    pid = str(agent.get("provider_id") or "").strip()
    preset = providers.PRESETS.get(pid)
    if preset is None:
        return {"ok": False, "message": f"没有这个供应商：{pid}", "provider": pid}
    entry = _provider_map(cfg).get(pid)
    entry = entry if isinstance(entry, dict) else {}
    kind = str(entry.get("kind") or preset.protocol).strip().lower()
    base_url = str(
        agent.get("base_url") or entry.get("base_url") or preset.base_url or ""
    ).strip()
    model = str(
        agent.get("model") or entry.get("model") or preset.default_model or ""
    ).strip()
    key = ""
    try:
        key = providers.get_agent_key(agent["id"])
    except providers.ProviderError:
        key = ""
    if not key:
        try:
            key = providers.get_api_key(pid)
        except providers.ProviderError:
            key = ""

    # 直接复用 /api/wizard/test-key 背后的公共测试函数，避免两套逻辑
    result = wizard.test_provider_key(
        cfg=cfg,
        data={
            "provider": pid,
            "kind": kind,
            "base_url": base_url,
            "model": model,
            "api_key": key,
        },
        request_fn=request_fn,
        timeout=timeout,
    )
    return {
        "ok": bool(result.get("ok")),
        "message": str(result.get("message") or ""),
        "provider": pid,
        "status": result.get("status"),
        "url": result.get("url", ""),
    }

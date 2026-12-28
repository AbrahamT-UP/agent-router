"""T13 供应商管理：内置厂商预设、单独存密钥、测连接。

约定：
- 内置预设只读，放在本文件；用户选中的供应商写进 config.json 的
  provider.providers.<id>（label/kind/base_url/model/api_key），
  当前默认供应商是 provider.default。
- API Key 不进 config.json，单独存数据目录下的 keys.json：
  POSIX 上权限固定收成 0600；Windows 上 chmod 限制有限，后续靠加密补强。
- 日志和命令行显示 Key 一律用 mask_key() 打码（只露前 4 后 4）。
- 加密接口预留：标准库没有 AES，这一版先做到「单独文件 + 权限 + 打码」。
  以后接入系统钥匙串或 AES-GCM 时，只需改 _encrypt_key / _decrypt_key。
- 测连接只用标准库 urllib，超时 10 秒，错误翻译成中文人话；测试不联网。
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from . import config as cfgmod
from . import logs

# 测连接的默认超时（秒）
DEFAULT_TEST_TIMEOUT = 10.0
# 密钥单独存放的文件名（放在数据目录下）
KEYS_FILE_NAME = "keys.json"
# 密钥文件权限：只允许当前用户读写
KEY_FILE_MODE = 0o600

SUPPORTED_PROTOCOLS = ("anthropic", "openai")

logger = logging.getLogger(logs.LOGGER_NAME)


class ProviderError(Exception):
    """供应商管理相关的错误，消息是给用户看的中文。"""


@dataclass(frozen=True)
class ProviderPreset:
    """一个内置供应商预设。"""

    id: str
    name: str                      # 中文名
    protocol: str                  # anthropic 或 openai（OpenAI 兼容）
    base_url: str                  # 接口地址
    models: tuple[str, ...]        # 默认模型列表，第一个为默认模型
    key_env: str                   # 对应的 Key 环境变量名
    console_url: str               # 控制台链接
    notes: str                     # 备注 / 核实说明
    verified: bool = False         # base_url 是否联网核实过（2026-12-27）

    @property
    def kind(self) -> str:
        """和配置里 provider.providers.*.kind 保持同一个叫法。"""
        return self.protocol

    @property
    def default_model(self) -> str:
        return self.models[0] if self.models else ""


# 内置预设。2026-12-27 这台机器上联网核实被环境拦住，所以都如实标 False，
# notes 里写了地址来源和提醒，等能联网时再逐个核实后改 True。
_BUILTIN_PROVIDERS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="deepseek",
        name="DeepSeek（深度求索）",
        protocol="anthropic",
        base_url="https://api.deepseek.com/anthropic",
        models=("deepseek-v4-flash", "deepseek-chat", "deepseek-reasoner"),
        key_env="DEEPSEEK_API_KEY",
        console_url="https://platform.deepseek.com/api_keys",
        notes=(
            "默认走 Anthropic 兼容地址（沿用项目原配置）；"
            "OpenAI 兼容地址为 https://api.deepseek.com/v1。"
            "base_url 未联网核实（2026-12-27），以控制台为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="kimi",
        name="Kimi（月之暗面）",
        protocol="openai",
        base_url="https://api.moonshot.cn/v1",
        models=(
            "kimi-latest",
            "kimi-k2-turbo-preview",
            "moonshot-v1-8k",
            "moonshot-v1-32k",
            "moonshot-v1-128k",
        ),
        key_env="MOONSHOT_API_KEY",
        console_url="https://platform.moonshot.cn/console/api-keys",
        notes=(
            "OpenAI 兼容接口；月之暗面也提供 Anthropic 兼容地址 "
            "https://api.moonshot.cn/anthropic（未核实）。"
            "base_url 未联网核实（2026-12-27），以控制台为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="qwen",
        name="通义千问（DashScope）",
        protocol="openai",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        models=("qwen-max", "qwen-plus", "qwen-turbo", "qwen3-max"),
        key_env="DASHSCOPE_API_KEY",
        console_url="https://bailian.console.aliyun.com/",
        notes=(
            "阿里云百炼 DashScope 的 OpenAI 兼容地址。"
            "base_url 未联网核实（2026-12-27），以控制台为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="zhipu",
        name="智谱 GLM",
        protocol="openai",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        models=("glm-4.5", "glm-4.5-air", "glm-4-plus", "glm-4-flash"),
        key_env="ZHIPU_API_KEY",
        console_url="https://open.bigmodel.cn/usercenter/apikeys",
        notes=(
            "OpenAI 兼容地址 /api/paas/v4；也提供 Anthropic 兼容地址 "
            "https://open.bigmodel.cn/api/anthropic（未核实）。"
            "base_url 未联网核实（2026-12-27），以控制台为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="siliconflow",
        name="硅基流动 SiliconFlow",
        protocol="openai",
        base_url="https://api.siliconflow.cn/v1",
        models=(
            "deepseek-ai/DeepSeek-V3",
            "Qwen/Qwen2.5-72B-Instruct",
            "Qwen/Qwen2.5-7B-Instruct",
        ),
        key_env="SILICONFLOW_API_KEY",
        console_url="https://cloud.siliconflow.cn/account/ak",
        notes=(
            "OpenAI 兼容聚合平台，模型名需要用平台上的完整名字。"
            "base_url 未联网核实（2026-12-27），以控制台为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="doubao",
        name="火山方舟（豆包）",
        protocol="openai",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        models=(
            "doubao-seed-1-6-250615",
            "doubao-1-5-pro-32k-250115",
            "doubao-1-5-lite-32k-250115",
        ),
        key_env="ARK_API_KEY",
        console_url="https://console.volcengine.com/ark",
        notes=(
            "火山引擎方舟 OpenAI 兼容接口；模型名也可以填控制台里的推理接入点 ID。"
            "base_url 未联网核实（2026-12-27），以控制台为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="minimax",
        name="MiniMax",
        protocol="openai",
        base_url="https://api.minimaxi.com/v1",
        models=("MiniMax-M2", "MiniMax-Text-01", "abab6.5s-chat"),
        key_env="MINIMAX_API_KEY",
        console_url="https://platform.minimaxi.com/user-center/basic-information/interface-key",
        notes=(
            "国内站接口地址 api.minimaxi.com；海外站是 api.minimax.io，"
            "旧文档里还有 api.minimax.chat。"
            "base_url 未联网核实（2026-12-27），以控制台为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="openai",
        name="OpenAI",
        protocol="openai",
        base_url="https://api.openai.com/v1",
        models=("gpt-5", "gpt-5-mini", "gpt-4.1", "gpt-4o"),
        key_env="OPENAI_API_KEY",
        console_url="https://platform.openai.com/api-keys",
        notes=(
            "OpenAI 官方接口；国内访问可能需要网络代理。"
            "base_url 未联网核实（2026-12-27），以官方文档为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="anthropic",
        name="Anthropic（Claude）",
        protocol="anthropic",
        base_url="https://api.anthropic.com",
        models=("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"),
        key_env="ANTHROPIC_API_KEY",
        console_url="https://console.anthropic.com/settings/keys",
        notes=(
            "Anthropic 原生 Messages 接口（/v1/messages）；国内访问可能需要网络代理。"
            "base_url 未联网核实（2026-12-27），以官方文档为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="hunyuan",
        name="腾讯混元",
        protocol="openai",
        base_url="https://api.hunyuan.cloud.tencent.com/v1",
        models=("hunyuan-turbos-latest", "hunyuan-large", "hunyuan-lite"),
        key_env="HUNYUAN_API_KEY",
        console_url="https://console.cloud.tencent.com/hunyuan/api-key",
        notes=(
            "腾讯云混元 OpenAI 兼容接口（计划表里提到的混元，一并带上）。"
            "base_url 未联网核实（2026-12-27），以控制台为准。"
        ),
        verified=False,
    ),
    ProviderPreset(
        id="ollama",
        name="本机 Ollama",
        protocol="openai",
        base_url="http://127.0.0.1:11434/v1",
        models=("qwen3", "llama3.2", "llama3.1"),
        key_env="OLLAMA_API_KEY",
        console_url="https://ollama.com",
        notes=(
            "本机 Ollama 的 OpenAI 兼容地址，默认不需要 Key；"
            "带工具调用的模型推荐 qwen3 / llama3.2。"
            "base_url 未联网核实（2026-12-27），以本机 Ollama 实际地址为准。"
        ),
        verified=False,
    ),
)

PRESETS: dict[str, ProviderPreset] = {p.id: p for p in _BUILTIN_PROVIDERS}

# 常见别名，输入时也能认出来
PROVIDER_ALIASES: dict[str, str] = {
    "moonshot": "kimi",
    "dashscope": "qwen",
    "qianwen": "qwen",
    "glm": "zhipu",
    "bigmodel": "zhipu",
    "silicon": "siliconflow",
    "ark": "doubao",
    "volcengine": "doubao",
    "claude": "anthropic",
}


def list_presets() -> dict[str, ProviderPreset]:
    """返回全部内置预设（只读副本）。"""
    return dict(PRESETS)


def _canonical_id(provider_id: str) -> str:
    """把输入整理成小写 id，并展开常见别名。"""
    key = (provider_id or "").strip().lower()
    return PROVIDER_ALIASES.get(key, key)


def canonical_provider_id(provider_id: str) -> str:
    """公开的 id 整理函数（命令行等地方用）。"""
    return _canonical_id(provider_id)


def require_configured(cfg: dict, provider_id: str) -> tuple[str, dict]:
    """确认供应商已经在配置里，返回 (id, 配置项)，否则给出中文指引。"""
    pid = _canonical_id(provider_id)
    providers_map = (cfg.get("provider") or {}).get("providers") or {}
    if pid not in providers_map:
        preset = PRESETS.get(pid)
        if preset:
            raise ProviderError(
                f"供应商 {preset.name}（{pid}）还没添加，"
                f"请先运行：agent-router provider add {pid}"
            )
        raise ProviderError(f"没有这个供应商：{provider_id}")
    entry = providers_map[pid]
    if not isinstance(entry, dict):
        raise ProviderError(f"供应商配置格式不对：provider.providers.{pid}")
    return pid, entry


def get_preset(provider_id: str) -> ProviderPreset:
    key = _canonical_id(provider_id)
    if key not in PRESETS:
        known = "、".join(PRESETS.keys())
        raise ProviderError(f"没有这个供应商：{provider_id}（内置的有：{known}）")
    return PRESETS[key]


def protocol_text(protocol: str) -> str:
    """界面/命令行里显示的协议叫法。"""
    return "Anthropic" if protocol == "anthropic" else "OpenAI 兼容"


# ---------------------------------------------------------------------------
# 密钥单独存放 + 打码
# ---------------------------------------------------------------------------


def keys_path() -> Path:
    """密钥文件路径：数据目录下的 keys.json（和 config.json 分开）。"""
    return cfgmod.app_dir() / KEYS_FILE_NAME


def mask_key(key: str) -> str:
    """只露前 4 后 4，其余打星号；太短的就全遮住，避免把整串露出来。"""
    text = (key or "").strip()
    if not text:
        return "（未设置）"
    if len(text) <= 8:
        return "****"
    return f"{text[:4]}****{text[-4:]}"


def _encrypt_key(raw: str) -> str:
    """密钥加密接口（预留）。

    标准库没有 AES，这一版先直接把 Key 写进单独文件，靠 0600 权限和
    日志/命令行打码保护，不做自研加密。以后接入系统钥匙串（macOS
    Keychain / Windows DPAPI）或 AES-GCM 时，只改这里和 _decrypt_key，
    其它代码不用动；文件里已经带 version 字段方便迁移。
    """
    return raw


def _decrypt_key(stored: str) -> str:
    """密钥解密接口（预留），和 _encrypt_key 成对修改。"""
    return stored


def _load_stored_keys() -> dict[str, str]:
    """读原始密钥映射（未解密），文件不存在就当空的。"""
    path = keys_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProviderError(f"密钥文件读不了：{path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise ProviderError(f"密钥文件格式不对（应该是 JSON 对象）：{path}")
    keys = raw.get("keys", raw)
    if not isinstance(keys, dict):
        raise ProviderError(f"密钥文件格式不对（keys 应该是对象）：{path}")
    return {str(k): str(v) for k, v in keys.items() if isinstance(v, str)}


def _save_stored_keys(keys: dict[str, str]) -> None:
    """原子写入密钥文件，并把权限收紧到只有当前用户能读写。"""
    path = keys_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    payload = json.dumps(
        {"version": 1, "keys": keys},
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(tmp), flags, KEY_FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, path)
    # Windows 上 chmod 不能真正设置 ACL，但也不会报错；这里尽量收紧
    try:
        os.chmod(path, KEY_FILE_MODE)
    except OSError:
        pass


def load_keys() -> dict[str, str]:
    """读全部供应商 Key（已解密）。"""
    return {pid: _decrypt_key(val) for pid, val in _load_stored_keys().items()}


def get_api_key(provider_id: str) -> str:
    """取某个供应商的 Key：先用密钥文件，没有再看对应环境变量。"""
    pid = _canonical_id(provider_id)
    stored = _load_stored_keys()
    if stored.get(pid):
        return _decrypt_key(stored[pid])
    preset = PRESETS.get(pid)
    if preset and preset.key_env:
        env_val = os.environ.get(preset.key_env, "").strip()
        if env_val:
            return env_val
    return ""


# ---------------------------------------------------------------------------
# T30 每个智能体单独的 Key（键名 "agent:" + agent_id，不动原来按供应商存的 Key）
# ---------------------------------------------------------------------------

AGENT_KEY_PREFIX = "agent:"


def _agent_key_name(agent_id: str) -> str:
    aid = str(agent_id or "").strip()
    if not aid:
        raise ProviderError("缺少智能体编号，无法读写 API Key")
    return f"{AGENT_KEY_PREFIX}{aid}"


def get_agent_key(agent_id: str) -> str:
    """取某个智能体单独的 Key；没有就返回空字符串。"""
    aid = str(agent_id or "").strip()
    if not aid:
        return ""
    stored = _load_stored_keys()
    raw = stored.get(_agent_key_name(aid))
    if not raw:
        return ""
    return _decrypt_key(raw)


def set_agent_key(agent_id: str, key: str) -> str:
    """保存某个智能体单独的 API Key（写单独密钥文件），返回打码后的显示文本。"""
    name = _agent_key_name(agent_id)
    cleaned = (key or "").strip()
    if not cleaned:
        raise ProviderError("API Key 不能为空，请重新输入")
    stored = _load_stored_keys()
    stored[name] = _encrypt_key(cleaned)
    _save_stored_keys(stored)
    masked = mask_key(cleaned)
    logger.info("已保存智能体 %s 的 API Key：%s", agent_id, masked)
    return masked


def delete_agent_key(agent_id: str) -> bool:
    """删除某个智能体的 Key（删除智能体时清理用）；没有这个 Key 返回 False。"""
    aid = str(agent_id or "").strip()
    if not aid:
        return False
    stored = _load_stored_keys()
    name = _agent_key_name(aid)
    if name not in stored:
        return False
    stored.pop(name, None)
    _save_stored_keys(stored)
    return True


def set_provider_key(
    provider_id: str,
    key: str,
    cfg: dict | None = None,
) -> str:
    """保存某个供应商的 API Key（写单独文件），返回打码后的显示文本。"""
    pid = _canonical_id(provider_id)
    own_cfg = cfg is None
    if cfg is None:
        cfg = cfgmod.load_config()
    pid, entry = require_configured(cfg, pid)

    cleaned = (key or "").strip()
    if not cleaned:
        raise ProviderError("API Key 不能为空，请重新输入")

    stored = _load_stored_keys()
    stored[pid] = _encrypt_key(cleaned)
    _save_stored_keys(stored)

    # 老配置里如果还留着明文 api_key，顺手清掉，避免两份明文并存
    legacy_cleared = False
    if isinstance(entry, dict) and entry.get("api_key"):
        entry["api_key"] = ""
        legacy_cleared = True
    if own_cfg or legacy_cleared:
        cfgmod.save_config(cfg)

    masked = mask_key(cleaned)
    # 日志只打码，不写原文
    logger.info("已保存供应商 %s 的 API Key：%s", pid, masked)
    return masked


# ---------------------------------------------------------------------------
# 配置里的供应商增删改（增/切默认）
# ---------------------------------------------------------------------------


def provider_display_name(provider_id: str, cfg: dict | None = None) -> str:
    """给用户看的名字：优先用配置里的 label，其次预设中文名，最后 id。"""
    pid = _canonical_id(provider_id)
    if cfg is None:
        try:
            cfg = cfgmod.load_config()
        except cfgmod.ConfigError:
            cfg = {}
    entry = ((cfg.get("provider") or {}).get("providers") or {}).get(pid)
    if isinstance(entry, dict) and entry.get("label"):
        return str(entry["label"])
    preset = PRESETS.get(pid)
    return preset.name if preset else pid


def add_provider(
    provider_id: str,
    cfg: dict | None = None,
) -> tuple[dict, ProviderPreset, bool]:
    """把内置预设加进配置。返回 (配置, 预设, 是否新加)。已存在的不覆盖用户改动。"""
    own_cfg = cfg is None
    if cfg is None:
        cfg = cfgmod.load_config()
    preset = get_preset(provider_id)
    pid = preset.id
    provider_cfg = cfg.setdefault("provider", {})
    providers_map = provider_cfg.setdefault("providers", {})

    if pid in providers_map:
        entry = providers_map[pid]
        if not isinstance(entry, dict):
            entry = {}
            providers_map[pid] = entry
        changed = False
        defaults = {
            "label": preset.name,
            "kind": preset.protocol,
            "base_url": preset.base_url,
            "model": preset.default_model,
            "api_key": "",
        }
        for field_name, field_val in defaults.items():
            if field_name not in entry:
                entry[field_name] = field_val
                changed = True
        if own_cfg or changed:
            cfgmod.save_config(cfg)
        return cfg, preset, False

    providers_map[pid] = {
        "label": preset.name,
        "kind": preset.protocol,
        "base_url": preset.base_url,
        "model": preset.default_model,
        "api_key": "",  # 老字段留空，真正的 Key 在 keys.json
    }
    if own_cfg:
        cfgmod.save_config(cfg)
    logger.info("已添加供应商 %s（%s）", preset.name, pid)
    return cfg, preset, True


def use_provider(
    provider_id: str,
    model: str | None = None,
    cfg: dict | None = None,
) -> tuple[dict, dict]:
    """切换默认供应商，可顺便改默认模型。返回 (配置, 该供应商配置项)。"""
    own_cfg = cfg is None
    if cfg is None:
        cfg = cfgmod.load_config()
    pid = _canonical_id(provider_id)
    provider_cfg = cfg.setdefault("provider", {})
    providers_map = provider_cfg.setdefault("providers", {})
    if pid not in providers_map:
        preset = PRESETS.get(pid)
        if preset:
            raise ProviderError(
                f"供应商 {preset.name}（{pid}）还没添加，"
                f"请先运行：agent-router provider add {pid}"
            )
        raise ProviderError(f"没有这个供应商：{provider_id}")

    entry = providers_map[pid]
    if not isinstance(entry, dict):
        raise ProviderError(f"供应商配置格式不对：provider.providers.{pid}")
    if model is not None and str(model).strip():
        entry["model"] = str(model).strip()
    provider_cfg["default"] = pid
    if own_cfg:
        cfgmod.save_config(cfg)
    logger.info("默认供应商已切换为 %s", pid)
    return cfg, entry


def provider_rows(cfg: dict | None = None) -> list[dict]:
    """整理命令行/界面要显示的供应商列表（已打码，不含明文 Key）。"""
    if cfg is None:
        cfg = cfgmod.load_config()
    pcfg = cfg.get("provider") or {}
    default_id = _canonical_id(str(pcfg.get("default") or ""))
    configured = pcfg.get("providers") or {}

    ordered_ids: list[str] = list(PRESETS.keys())
    for pid in configured:
        if pid not in ordered_ids:
            ordered_ids.append(pid)

    rows: list[dict] = []
    for pid in ordered_ids:
        preset = PRESETS.get(pid)
        entry = configured.get(pid) if isinstance(configured.get(pid), dict) else {}
        is_configured = pid in configured
        key = ""
        try:
            key = get_api_key(pid)
        except ProviderError:
            key = ""
        protocol = str(entry.get("kind") or (preset.protocol if preset else "openai"))
        name = str(entry.get("label") or (preset.name if preset else pid))
        model = str(entry.get("model") or (preset.default_model if preset else ""))
        base_url = str(entry.get("base_url") or (preset.base_url if preset else ""))
        console_url = preset.console_url if preset else ""
        rows.append(
            {
                "id": pid,
                "name": name,
                "protocol": protocol,
                "protocol_text": protocol_text(protocol),
                "configured": is_configured,
                "is_default": pid == default_id,
                "key_masked": mask_key(key),
                "has_key": bool(key),
                "model": model,
                "base_url": base_url,
                "console_url": console_url,
                "verified": preset.verified if preset else False,
                "preset": preset is not None,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# 测连接
# ---------------------------------------------------------------------------


@dataclass
class ProviderTestResult:
    """测连接的结果；message 是中文人话。"""

    ok: bool
    message: str
    status: int | None = None
    url: str = ""


def _fmt_seconds(value: float) -> str:
    return f"{float(value):g}"


def _body_text(body: bytes) -> str:
    try:
        return (body or b"").decode("utf-8", "replace")
    except Exception:
        return ""


def _translate_http_error(status: int, body: bytes, name: str) -> str:
    """把 HTTP 错误码翻译成中文人话。"""
    lower = _body_text(body).lower()
    balance_words = ("insufficient", "balance", "quota", "billing", "余额", "欠费", "额度")
    if status == 401:
        return f"{name} 的 Key 不对或已失效（HTTP 401），请检查 API Key 是否填错或过期"
    if status == 403:
        if any(w in lower for w in balance_words):
            return f"{name} 余额不足或额度用完（HTTP 403），请到控制台充值"
        return f"{name} 没有权限（HTTP 403），请检查 Key 是否正确、账号是否已开通该模型"
    if status == 402:
        return f"{name} 余额不足（HTTP 402），请到控制台充值后再试"
    if status == 429:
        if any(w in lower for w in balance_words):
            return f"{name} 余额不足或额度用完（HTTP 429），请到控制台查看"
        return f"{name} 请求太频繁或额度不足（HTTP 429），请稍后再试"
    if status == 404:
        return "地址不对或接口不存在（HTTP 404），请检查 base_url 有没有写错"
    if status == 405:
        return "地址不对（HTTP 405）：接口不接受这种请求，请检查 base_url"
    if status == 400:
        if "model" in lower:
            return f"{name} 请求被拒绝（HTTP 400），默认模型名可能不对，请检查模型配置"
        return f"{name} 请求被拒绝（HTTP 400），请检查模型名和 base_url"
    if 500 <= status < 600:
        return f"{name} 服务器出错了（HTTP {status}），请稍后再试"
    return f"{name} 返回错误（HTTP {status}），请检查配置后重试"


def _build_test_request(
    provider_id: str,
    entry: dict,
    preset: ProviderPreset | None,
    key: str,
) -> tuple[urllib.request.Request, str, str, str]:
    """按协议拼测连接请求。返回 (请求对象, 地址, 协议, 模型名)。"""
    kind = str(entry.get("kind") or (preset.protocol if preset else "openai")).strip().lower()
    base_url = str(entry.get("base_url") or (preset.base_url if preset else "")).strip()
    model = str(entry.get("model") or (preset.default_model if preset else "")).strip()

    if kind not in SUPPORTED_PROTOCOLS:
        raise ProviderError(f"协议类型不对：{kind}（只支持 anthropic 或 openai 兼容）")
    if not base_url:
        raise ProviderError("地址不对：没有配置 base_url")

    try:
        parsed = urllib.parse.urlsplit(base_url)
    except ValueError as exc:
        raise ProviderError("地址不对：base_url 格式不对") from exc
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ProviderError("地址不对：base_url 要以 http:// 或 https:// 开头并包含主机名")

    clean_base = base_url.rstrip("/")
    user_agent = f"agent-router/{__version__}"
    if kind == "openai":
        # OpenAI 兼容：列模型接口最省 token，也顺便验证 Key
        url = f"{clean_base}/models"
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": user_agent,
        }
        req = urllib.request.Request(url, headers=headers, method="GET")
        return req, url, kind, model

    # Anthropic：发一次最小 messages 调用，max_tokens=1
    if clean_base.endswith("/v1"):
        url = f"{clean_base}/messages"
    else:
        url = f"{clean_base}/v1/messages"
    headers = {
        "x-api-key": key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": user_agent,
    }
    payload = json.dumps(
        {
            "model": model,
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "ping"}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    return req, url, kind, model


def test_provider(
    provider_id: str,
    cfg: dict | None = None,
    timeout: float = DEFAULT_TEST_TIMEOUT,
) -> ProviderTestResult:
    """测某个供应商能不能连通。

    返回 ProviderTestResult，message 是中文结果；成功/失败都不抛网络异常。
    超时默认 10 秒。
    """
    raw_id = (provider_id or "").strip()
    pid = _canonical_id(raw_id)
    if cfg is None:
        cfg = cfgmod.load_config()
    providers_map = (cfg.get("provider") or {}).get("providers") or {}
    if pid not in providers_map and raw_id in providers_map:
        pid = raw_id
    if pid not in providers_map:
        preset = PRESETS.get(pid)
        if preset:
            return ProviderTestResult(
                False,
                f"供应商 {preset.name}（{pid}）还没添加，"
                f"请先运行：agent-router provider add {pid}",
            )
        return ProviderTestResult(False, f"没有这个供应商：{provider_id}")

    entry = providers_map[pid]
    if not isinstance(entry, dict):
        return ProviderTestResult(False, f"供应商配置格式不对：provider.providers.{pid}")
    preset = PRESETS.get(pid)
    name = str(entry.get("label") or (preset.name if preset else pid))

    key = get_api_key(pid)
    if not key:
        return ProviderTestResult(
            False,
            f"还没有设置 {name} 的 API Key，请先运行："
            f"agent-router provider set-key {pid}",
        )

    try:
        timeout_val = max(0.001, float(timeout))
    except (TypeError, ValueError):
        timeout_val = DEFAULT_TEST_TIMEOUT
    if timeout_val == DEFAULT_TEST_TIMEOUT:
        timeout_text = "10"
    else:
        timeout_text = _fmt_seconds(timeout_val)

    try:
        req, url, kind, model = _build_test_request(pid, entry, preset, key)
    except ProviderError as exc:
        return ProviderTestResult(False, str(exc))

    try:
        with urllib.request.urlopen(req, timeout=timeout_val) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            body = resp.read(1_000_000)
        extra = ""
        if kind == "openai":
            try:
                data = json.loads(body.decode("utf-8", "replace"))
                model_list = data.get("data") if isinstance(data, dict) else None
                if isinstance(model_list, list):
                    extra = f"，接口返回 {len(model_list)} 个模型"
            except (ValueError, UnicodeDecodeError):
                pass
        model_part = f"，当前模型 {model}" if model else ""
        message = f"连接成功：{name}（{pid}）可用{model_part}（HTTP {status}{extra}）"
        logger.info("供应商 %s 连接测试成功（HTTP %s）", pid, status)
        return ProviderTestResult(True, message, status=status, url=url)
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read(8192)
        except Exception:
            body = b""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        message = _translate_http_error(status, body, name)
        logger.warning("供应商 %s 连接测试失败：HTTP %s", pid, status)
        return ProviderTestResult(False, message, status=status, url=url)
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
            message = f"连接超时（超过 {timeout_text} 秒），请检查网络或稍后再试"
        elif isinstance(reason, ssl.SSLError):
            message = "网络不通：安全连接失败（SSL 证书或代理有问题）"
        else:
            try:
                host = urllib.parse.urlsplit(url).netloc
            except ValueError:
                host = ""
            where = f" {host}" if host else ""
            message = f"网络不通：连不上{where}，请检查网络、代理或 base_url"
        logger.warning("供应商 %s 连接测试失败：%s", pid, message)
        return ProviderTestResult(False, message, url=url)
    except (TimeoutError, socket.timeout):
        message = f"连接超时（超过 {timeout_text} 秒），请检查网络或稍后再试"
        logger.warning("供应商 %s 连接测试失败：%s", pid, message)
        return ProviderTestResult(False, message, url=url)
    except ssl.SSLError:
        message = "网络不通：安全连接失败（SSL 证书或代理有问题）"
        logger.warning("供应商 %s 连接测试失败：%s", pid, message)
        return ProviderTestResult(False, message, url=url)
    except (http.client.InvalidURL, ValueError):
        message = "地址不对：base_url 格式不对，请检查是否写错"
        return ProviderTestResult(False, message, url=url)
    except OSError:
        message = "网络不通：连接被中断或无法建立连接，请检查网络和 base_url"
        logger.warning("供应商 %s 连接测试失败：%s", pid, message)
        return ProviderTestResult(False, message, url=url)
    except Exception as exc:  # 兜底，保证界面/命令行拿到的是中文
        message = f"连接失败：发生了未知错误（{type(exc).__name__}）"
        logger.warning("供应商 %s 连接测试出错：%s", pid, type(exc).__name__)
        return ProviderTestResult(False, message, url=url)

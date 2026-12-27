"""T29 设置页「智能体与模型」：命令行 AI 与模型供应商的统一管理。

给设置页提供后端能力（全部复用现有积木，不另起一套）：
- 命令行 AI：复用 clis.CLI_REGISTRY / clis.detect_cli 检测本机 CLI，
  默认 CLI 写在 config.json 的顶层 cli 字段。
- 模型供应商：复用 providers.PRESETS / provider_rows / set_provider_key /
  get_api_key，供应商列表 = 全部内置预设 + 配置里额外添加的自定义条目。
- 测连通：复用 wizard.test_provider_key 的测 Key 逻辑（极短请求）。

约定：
- 所有用户可见错误消息都是中文；Key 只走 providers 的单独密钥文件，
  接口返回一律打码，绝不回显明文，也不写日志。
- 配置持久化统一走 config.save_config。
"""

from __future__ import annotations

import logging

from . import clis
from . import config as cfgmod
from . import logs
from . import providers
from . import wizard

logger = logging.getLogger(logs.LOGGER_NAME)


class AgentSettingsError(Exception):
    """智能体与模型设置相关的错误，消息是给用户看的中文。"""


# ---------------------------------------------------------------------------
# 配置读取与小工具
# ---------------------------------------------------------------------------


def _provider_map(cfg: dict) -> dict:
    """取 provider.providers 映射（类型不对时当空字典）。"""
    pcfg = cfg.get("provider")
    if not isinstance(pcfg, dict):
        return {}
    providers_map = pcfg.get("providers")
    return providers_map if isinstance(providers_map, dict) else {}


def _current_cli_id(cfg: dict) -> str:
    """当前默认 CLI：优先顶层 cli 字段，兼容向导第 2 步写下的 wizard.cli。"""
    value = str(cfg.get("cli") or "").strip().lower()
    if value:
        return value
    wiz = cfg.get("wizard")
    if isinstance(wiz, dict):
        return str(wiz.get("cli") or "").strip().lower()
    return ""


def _current_provider_id(cfg: dict) -> str:
    pcfg = cfg.get("provider")
    raw = ""
    if isinstance(pcfg, dict):
        raw = str(pcfg.get("default") or "").strip()
    return providers.canonical_provider_id(raw) if raw else ""


def _cli_status_text(status: clis.CliStatus) -> str:
    """把检测结果整理成界面上一句话（中文）。"""
    if not status.found:
        return "没找到"
    if status.version:
        return f"已找到 {status.version} 版本"
    return "已找到（版本未知）"


def _ensure_known_provider(cfg: dict, raw_id: str) -> str:
    """整理并校验供应商 id；内置预设还没写进配置时顺手补上配置项。"""
    pid = providers.canonical_provider_id(str(raw_id or ""))
    configured = _provider_map(cfg)
    if pid in providers.PRESETS:
        if pid not in configured or not isinstance(configured.get(pid), dict):
            providers.add_provider(pid, cfg)
        return pid
    if pid in configured and isinstance(configured.get(pid), dict):
        return pid
    raise AgentSettingsError(f"没有这个供应商：{raw_id}")


def _provider_name(cfg: dict, pid: str) -> str:
    """供应商显示名：优先配置里的 label，其次预设中文名，最后 id。"""
    entry = _provider_map(cfg).get(pid)
    if isinstance(entry, dict) and entry.get("label"):
        return str(entry["label"])
    preset = providers.PRESETS.get(pid)
    return preset.name if preset else pid


# ---------------------------------------------------------------------------
# GET /api/agent/settings
# ---------------------------------------------------------------------------


def list_cli_items(registry: dict | None = None) -> list[dict]:
    """检测注册表里全部 CLI，返回界面需要的中文状态列表。"""
    items: list[dict] = []
    for spec in clis.list_clis(registry):
        try:
            status = clis.detect_cli(spec.id, registry)
        except clis.CliError:
            raise
        except Exception as exc:
            # 单个 CLI 检测异常不能拖垮整张列表
            status = clis.CliStatus(
                id=spec.id,
                name=spec.name,
                found=False,
                error=str(exc),
                install_hint=spec.install_hint(),
            )
        items.append(
            {
                "id": spec.id,
                "name": spec.name,
                "found": bool(status.found),
                "version": status.version or "",
                "path": status.path or "",
                "status_text": _cli_status_text(status),
                "install_hint": status.install_hint or spec.install_hint(),
            }
        )
    return items


def list_provider_items(cfg: dict) -> list[dict]:
    """内置预设 + 配置里已有的供应商（Key 一律打码）。"""
    rows = providers.provider_rows(cfg)
    items: list[dict] = []
    for row in rows:
        items.append(
            {
                "id": row.get("id", ""),
                "name": row.get("name", ""),
                "base_url": row.get("base_url", ""),
                "model": row.get("model", ""),
                "key_masked": row.get("key_masked", "（未设置）"),
                "has_key": bool(row.get("has_key")),
                "is_default": bool(row.get("is_default")),
            }
        )
    return items


def get_settings(cfg: dict | None = None, registry: dict | None = None) -> dict:
    """返回设置页「智能体与模型」卡片所需的完整状态（不含明文 Key）。"""
    if cfg is None:
        cfg = cfgmod.load_config()
    cli_items = list_cli_items(registry)
    provider_items = list_provider_items(cfg)
    current_cli = _current_cli_id(cfg)
    current_provider = _current_provider_id(cfg)
    return {
        "ok": True,
        "cli": {
            "current": current_cli,
            "items": cli_items,
        },
        "providers": {
            "current": current_provider,
            "items": provider_items,
        },
    }


# ---------------------------------------------------------------------------
# POST /api/agent/cli
# ---------------------------------------------------------------------------


def set_default_cli(
    cli_id: str,
    cfg: dict | None = None,
    registry: dict | None = None,
) -> dict:
    """切换默认命令行 AI；必须在内置注册表里且本机确实找得到。"""
    if cfg is None:
        cfg = cfgmod.load_config()
    raw = str(cli_id or "").strip()
    if not raw:
        raise AgentSettingsError("缺少 CLI 编号 id")
    try:
        spec = clis.get_cli(raw, registry)
    except clis.CliError as exc:
        raise AgentSettingsError(str(exc)) from exc
    status = clis.detect_cli(spec.id, registry)
    if not status.found:
        hint = status.install_hint or spec.install_hint()
        reason = f"（{status.error}）" if status.error else ""
        raise AgentSettingsError(
            f"本机没找到 {spec.name}（{spec.executable}）{reason}，请先安装：{hint}"
        )
    cfg["cli"] = spec.id
    cfgmod.save_config(cfg)
    logger.info("设置页已切换默认 CLI：%s", spec.id)
    result = get_settings(cfg, registry)
    result["message"] = f"默认命令行 AI 已切换为 {spec.name}"
    return result


# ---------------------------------------------------------------------------
# POST /api/agent/provider
# ---------------------------------------------------------------------------


def set_default_provider(provider_id: str, cfg: dict | None = None) -> dict:
    """切换默认模型供应商；必须已经填过 Key。"""
    if cfg is None:
        cfg = cfgmod.load_config()
    pid = _ensure_known_provider(cfg, provider_id)
    name = _provider_name(cfg, pid)
    try:
        key = providers.get_api_key(pid)
    except providers.ProviderError:
        key = ""
    if not key:
        raise AgentSettingsError(
            f"还没填 {name} 的 API Key，请先给这个供应商填 Key 再设为默认"
        )
    provider_cfg = cfg.setdefault("provider", {})
    provider_cfg["default"] = pid
    cfgmod.save_config(cfg)
    logger.info("设置页已切换默认供应商：%s", pid)
    result = get_settings(cfg)
    result["message"] = f"默认模型供应商已切换为 {name}"
    return result


# ---------------------------------------------------------------------------
# POST /api/agent/provider-key
# ---------------------------------------------------------------------------


def save_provider_key(provider_id: str, api_key: str, cfg: dict | None = None) -> dict:
    """保存或覆盖某个供应商的 Key，只返回打码文本。"""
    if cfg is None:
        cfg = cfgmod.load_config()
    if not isinstance(api_key, str):
        raise AgentSettingsError("API Key 必须是字符串")
    pid = _ensure_known_provider(cfg, provider_id)
    try:
        masked = providers.set_provider_key(pid, api_key, cfg)
    except providers.ProviderError as exc:
        raise AgentSettingsError(str(exc)) from exc
    # 新补进配置的预设条目要落盘（Key 本身仍在单独密钥文件里）
    cfgmod.save_config(cfg)
    name = _provider_name(cfg, pid)
    return {
        "ok": True,
        "id": pid,
        "name": name,
        "key_masked": masked,
        "has_key": True,
        "message": f"已保存 {name} 的 Key：{masked}",
    }


# ---------------------------------------------------------------------------
# POST /api/agent/provider-test
# ---------------------------------------------------------------------------


def test_provider(
    provider_id: str,
    cfg: dict | None = None,
    *,
    request_fn=None,
    timeout: float = providers.DEFAULT_TEST_TIMEOUT,
) -> dict:
    """用已保存的 Key 测供应商连通；走现有向导测 Key 逻辑，不抛网络异常。"""
    if cfg is None:
        cfg = cfgmod.load_config()
    pid = _ensure_known_provider(cfg, provider_id)
    name = _provider_name(cfg, pid)
    try:
        key = providers.get_api_key(pid)
    except providers.ProviderError:
        key = ""
    if not key:
        raise AgentSettingsError(f"还没给 {name} 填 Key，请先填 Key 再点「测试」")

    if pid in providers.PRESETS:
        # 复用向导的测 Key 逻辑：openai 兼容查 /models，anthropic 发极短 messages
        result = wizard.test_provider_key(
            cfg=cfg,
            data={"provider": pid},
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

    # 配置里自行添加、不在内置预设里的供应商：走 providers.test_provider
    res = providers.test_provider(pid, cfg=cfg, timeout=timeout)
    return {
        "ok": bool(res.ok),
        "message": res.message,
        "provider": pid,
        "status": res.status,
        "url": res.url,
    }

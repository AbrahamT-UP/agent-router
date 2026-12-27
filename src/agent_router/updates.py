"""T20 升级检查：读配置里的更新地址，拉 latest.json 比较版本号。

更新地址是一个 JSON 文件（比如 GitHub releases 的 latest.json 或自建地址），格式：
  {"version": "0.2.0", "url": "https://...", "notes": "更新说明"}

约定：
- 网络请求只用标准库 urllib，默认超时 5 秒。
- 没配地址、不是合法 JSON、网络失败、版本号不对，都返回中文说明，绝不抛错。
- 版本号从 src/agent_router/__init__.py 的 __version__ 读。
"""

from __future__ import annotations

import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import __version__
from . import config as cfgmod

DEFAULT_TIMEOUT = 5.0
MAX_BODY_BYTES = 1024 * 1024
_VERSION_RE = re.compile(r"^\s*v?(\d+(?:\.\d+)*)(?:[-+._].*)?\s*$", re.IGNORECASE)


def parse_version(text: Any) -> tuple[int, ...]:
    """把 "v1.2.3" / "1.2.3-beta" 转成 (1, 2, 3)；认不出来返回空元组。"""
    if isinstance(text, (int, float)):
        text = str(text)
    if not isinstance(text, str):
        return ()
    match = _VERSION_RE.match(text)
    if not match:
        return ()
    parts = match.group(1).split(".")
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return ()


def compare_versions(a: Any, b: Any) -> int:
    """比较两个版本号：a>b 返回 1，a<b 返回 -1，相等返回 0。"""
    va = parse_version(a)
    vb = parse_version(b)
    if not va and not vb:
        return 0
    if not va:
        return -1
    if not vb:
        return 1
    width = max(len(va), len(vb))
    pa = va + (0,) * (width - len(va))
    pb = vb + (0,) * (width - len(vb))
    if pa > pb:
        return 1
    if pa < pb:
        return -1
    return 0


def is_newer(latest: Any, current: Any) -> bool:
    """latest 是否比 current 新。"""
    return compare_versions(latest, current) > 0


def get_update_url(cfg: dict | None) -> str:
    """从配置里取更新地址（兼容 update.url 和顶层 update_url）。"""
    if not isinstance(cfg, dict):
        return ""
    update_cfg = cfg.get("update")
    if isinstance(update_cfg, dict):
        url = update_cfg.get("url")
        if isinstance(url, str) and url.strip():
            return url.strip()
    legacy = cfg.get("update_url")
    if isinstance(legacy, str) and legacy.strip():
        return legacy.strip()
    return ""


def validate_update_url(url: Any) -> str:
    """校验更新地址；允许空字符串（表示不检查）。不合法抛 ValueError（中文）。"""
    if url is None:
        return ""
    if not isinstance(url, str):
        raise ValueError("更新地址必须是字符串")
    text = url.strip()
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise ValueError("更新地址格式不对") from exc
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("更新地址要以 http:// 或 https:// 开头并包含主机名")
    return text


def set_update_url(cfg: dict, url: Any, *, save: bool = True) -> dict:
    """把更新地址写进配置，返回接口用的结果。"""
    cleaned = validate_update_url(url)
    update_cfg = cfg.get("update")
    if not isinstance(update_cfg, dict):
        update_cfg = {}
        cfg["update"] = update_cfg
    update_cfg["url"] = cleaned
    if save:
        cfgmod.save_config(cfg)
    message = "更新地址已保存" if cleaned else "已清空更新地址"
    return {"ok": True, "url": cleaned, "message": message}


def _default_fetch(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"agent-router/{__version__}",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(MAX_BODY_BYTES)


def _normalize_payload(raw: Any) -> Any:
    """fetch 函数可以返回 dict / bytes / str / 带 read() 的响应对象。"""
    if isinstance(raw, dict):
        return raw
    if hasattr(raw, "read"):
        raw = raw.read(MAX_BODY_BYTES)
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8-sig")
    elif isinstance(raw, str):
        text = raw
    else:
        raise ValueError("返回内容格式不对")
    return json.loads(text)


def _base_result(current: str, update_url: str, **extra) -> dict:
    result = {
        "ok": True,
        "has_update": False,
        "current": current,
        "latest": "",
        "notes": "",
        "url": "",
        "update_url": update_url,
        "message": "",
    }
    result.update(extra)
    return result


def check_update(
    cfg: dict | None = None,
    *,
    current: str | None = None,
    fetch=None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """检查有没有新版本。任何异常都转成中文 message，不往外抛。"""
    current_version = str(current if current is not None else __version__)
    if cfg is None:
        try:
            cfg = cfgmod.load_config()
        except cfgmod.ConfigError as exc:
            return _base_result(
                current_version,
                "",
                message=f"读取配置失败，没法检查更新：{exc}",
            )
    update_url = ""
    try:
        update_url = get_update_url(cfg)
        if not update_url:
            return _base_result(
                current_version,
                "",
                message="还没配置更新地址，可以在「设置 → 关于」里填一个 latest.json 地址",
            )
        validate_update_url(update_url)
    except ValueError as exc:
        return _base_result(current_version, update_url, message=f"更新地址不对：{exc}")
    except Exception as exc:  # 兜底
        return _base_result(
            current_version,
            update_url,
            message=f"检查更新失败：读取配置出错（{type(exc).__name__}）",
        )

    try:
        timeout_val = max(0.001, float(timeout))
    except (TypeError, ValueError):
        timeout_val = DEFAULT_TIMEOUT
    caller = fetch if fetch is not None else _default_fetch
    try:
        raw = caller(update_url, timeout_val)
        payload = _normalize_payload(raw)
    except json.JSONDecodeError:
        return _base_result(current_version, update_url, message="更新地址返回的内容不是合法 JSON")
    except UnicodeDecodeError:
        return _base_result(current_version, update_url, message="更新地址返回的内容不是 UTF-8 文本")
    except urllib.error.HTTPError as exc:
        code = getattr(exc, "code", "?")
        return _base_result(
            current_version,
            update_url,
            message=f"检查更新失败：服务器返回 HTTP {code}，请稍后再试",
        )
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
            message = "检查更新超时，请检查网络后再试"
        elif isinstance(reason, ssl.SSLError):
            message = "网络不通：安全连接失败（SSL 证书或代理有问题）"
        else:
            host = ""
            try:
                host = urllib.parse.urlsplit(update_url).netloc
            except Exception:
                host = ""
            where = f" {host}" if host else ""
            message = f"网络不通：连不上{where}，检查更新失败"
        return _base_result(current_version, update_url, message=message)
    except (TimeoutError, socket.timeout):
        return _base_result(current_version, update_url, message="检查更新超时，请检查网络后再试")
    except ssl.SSLError:
        return _base_result(
            current_version,
            update_url,
            message="网络不通：安全连接失败（SSL 证书或代理有问题）",
        )
    except ValueError as exc:
        text = str(exc)
        if "JSON" in text or "json" in text or "Expecting" in text:
            message = "更新地址返回的内容不是合法 JSON"
        else:
            message = "更新地址返回的内容格式不对"
        return _base_result(current_version, update_url, message=message)
    except OSError:
        return _base_result(current_version, update_url, message="网络不通：检查更新失败，请检查网络和更新地址")
    except Exception as exc:  # 兜底，绝不让接口抛错
        return _base_result(
            current_version,
            update_url,
            message=f"检查更新失败：发生了未知错误（{type(exc).__name__}）",
        )

    if not isinstance(payload, dict):
        return _base_result(current_version, update_url, message="更新地址返回的内容格式不对（应该是 JSON 对象）")
    latest_raw = payload.get("version", payload.get("latest"))
    if not isinstance(latest_raw, (str, int, float)) or not str(latest_raw).strip():
        return _base_result(current_version, update_url, message="更新信息里缺少版本号 version")
    latest = str(latest_raw).strip()
    if not parse_version(latest):
        return _base_result(current_version, update_url, latest=latest, message=f"更新信息里的版本号看不懂：{latest}")
    if not parse_version(current_version):
        current_version_parsed = current_version
        # 当前版本号坏掉时仍按 0.0.0 处理，至少不抛错
        _ = current_version_parsed
    notes_raw = payload.get("notes", payload.get("release_notes", ""))
    notes = str(notes_raw) if notes_raw is not None else ""
    download_url = payload.get("url", payload.get("download_url", ""))
    if not isinstance(download_url, str):
        download_url = ""
    download_url = download_url.strip()

    if is_newer(latest, current_version):
        return _base_result(
            current_version,
            update_url,
            has_update=True,
            latest=latest,
            notes=notes,
            url=download_url,
            message=f"发现新版本 {latest}（当前 {current_version}）",
        )
    return _base_result(
        current_version,
        update_url,
        latest=latest,
        notes=notes,
        url=download_url,
        message=f"已经是最新版本（当前 {current_version}）",
    )

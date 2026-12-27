"""T20 首次向导：四步配置、CLI 检测与密钥连通测试。

四步流程：
  第 1 步 选工作目录：校验目录存在且可写，写进 dirs.work_dir
  第 2 步 选干活工具：检测 claude / codex / opencode / node / python / git，
          至少选一个可用的，或选「稍后配置」
  第 3 步 填模型接口 Key：选供应商（deepseek 默认或自定义 base_url / 模型名），
          保存 Key（走 providers 的单独密钥文件，界面只回显打码）
  第 4 步 完成：显示汇总，调 finish() 写 wizard_done=true

约定：
- 只读检测，不自动安装任何东西；错误消息全部是中文。
- 网络测试默认超时 10 秒；测试可注入 request_fn / which 假函数，绝不真联网。
"""

from __future__ import annotations

import http.client
import json
import os
import secrets
import shutil
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config as cfgmod
from . import providers

# 向导总步数
TOTAL_STEPS = 4

# 第 2 步要检测的工具清单。url 是「去哪装」的官方地址，hint 是中文说明。
CLI_SPECS: tuple[dict, ...] = (
    {
        "id": "claude",
        "name": "Claude Code",
        "command": "claude",
        "commands": ("claude",),
        "hint": "用 npm 全局安装：npm install -g @anthropic-ai/claude-code；装完重开终端再检测。",
        "url": "https://docs.anthropic.com/zh-CN/docs/claude-code/setup",
    },
    {
        "id": "codex",
        "name": "Codex CLI",
        "command": "codex",
        "commands": ("codex",),
        "hint": "用 npm 全局安装：npm install -g @openai/codex；也可以到 GitHub 看官方说明。",
        "url": "https://github.com/openai/codex",
    },
    {
        "id": "opencode",
        "name": "OpenCode",
        "command": "opencode",
        "commands": ("opencode",),
        "hint": "用 npm 全局安装：npm install -g opencode-ai；也可以到官网看安装脚本。",
        "url": "https://opencode.ai/docs/",
    },
    {
        "id": "node",
        "name": "Node.js",
        "command": "node",
        "commands": ("node",),
        "hint": "到官网下载 LTS 安装包（18 及以上）；Windows 也可运行 winget install OpenJS.NodeJS.LTS。",
        "url": "https://nodejs.org/zh-cn/download",
    },
    {
        "id": "python",
        "name": "Python",
        "command": "python",
        "commands": ("python", "python3"),
        "hint": "到官网下载 Python 3.11 及以上版本安装包，安装时记得勾选加入 PATH。",
        "url": "https://www.python.org/downloads/",
    },
    {
        "id": "git",
        "name": "Git",
        "command": "git",
        "commands": ("git",),
        "hint": "到官网下载对应系统的 Git 安装包；macOS 装了 Xcode 命令行工具一般自带。",
        "url": "https://git-scm.com/downloads",
    },
)

# 向导每一步的中文标题和说明（界面和接口状态都会用）
WIZARD_STEPS: tuple[dict, ...] = (
    {
        "step": 1,
        "key": "work_dir",
        "title": "选工作目录",
        "description": "选一个你平时放项目的文件夹。任务默认在这里干活，目录必须已经存在并且可以写入。",
    },
    {
        "step": 2,
        "key": "cli",
        "title": "选干活工具",
        "description": "自动检测本机装了哪些命令行 AI 工具。至少选一个本机已有的，也可以先选「稍后配置」。",
    },
    {
        "step": 3,
        "key": "provider",
        "title": "填模型接口 Key",
        "description": "默认用 DeepSeek，也可以填自定义接口地址和模型名。Key 只保存在本机，界面只显示打码后的样子。",
    },
    {
        "step": 4,
        "key": "finish",
        "title": "完成",
        "description": "检查下面的汇总，点「开始用」就进入工作台。以后想改可以到「设置」里调整。",
    },
)


class WizardError(Exception):
    """首次向导错误，消息是中文。"""


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "是", "对")
    return False


def _wizard_dict(cfg: dict) -> dict:
    wiz = cfg.get("wizard")
    if not isinstance(wiz, dict):
        wiz = {}
        cfg["wizard"] = wiz
    return wiz


def _current_step(cfg: dict) -> int:
    wiz = _wizard_dict(cfg)
    try:
        step = int(wiz.get("step") or 1)
    except (TypeError, ValueError):
        step = 1
    return min(max(step, 1), TOTAL_STEPS)


def _provider_summary(cfg: dict) -> dict:
    pcfg = cfg.get("provider") if isinstance(cfg.get("provider"), dict) else {}
    pid = providers.canonical_provider_id(str(pcfg.get("default") or "deepseek"))
    entries = pcfg.get("providers") if isinstance(pcfg.get("providers"), dict) else {}
    entry = entries.get(pid) if isinstance(entries.get(pid), dict) else {}
    preset = providers.PRESETS.get(pid)
    label = str(entry.get("label") or (preset.name if preset else pid))
    base_url = str(entry.get("base_url") or (preset.base_url if preset else ""))
    model = str(entry.get("model") or (preset.default_model if preset else ""))
    key = ""
    try:
        key = providers.get_api_key(pid)
    except Exception:
        key = ""
    return {
        "provider": pid,
        "provider_label": label,
        "base_url": base_url,
        "model": model,
        "has_key": bool(key),
        "key_masked": providers.mask_key(key) if key else "（未设置）",
    }


def get_state(cfg: dict | None = None) -> dict:
    """返回首次向导当前状态（不含明文 Key）。"""
    if cfg is None:
        cfg = cfgmod.load_config()
    done = bool(cfg.get("wizard_done", False))
    step = _current_step(cfg)
    wiz = _wizard_dict(cfg)
    dirs = cfg.get("dirs") if isinstance(cfg.get("dirs"), dict) else {}
    work_dir = str(dirs.get("work_dir") or "")
    cli = str(wiz.get("cli") or "")
    cli_later = bool(wiz.get("cli_later", False))
    pinfo = _provider_summary(cfg)
    summary = {
        "work_dir": work_dir,
        "cli": cli,
        "cli_later": cli_later,
        "provider": pinfo["provider"],
        "provider_label": pinfo["provider_label"],
        "base_url": pinfo["base_url"],
        "model": pinfo["model"],
        "key_masked": pinfo["key_masked"],
    }
    if done:
        message = "首次向导已完成，可以直接使用"
    else:
        title = WIZARD_STEPS[min(step, TOTAL_STEPS) - 1]["title"]
        message = f"首次向导还没完成（第 {step} 步，共 {TOTAL_STEPS} 步：{title}）"
    return {
        "ok": True,
        "done": done,
        "step": step,
        "total_steps": TOTAL_STEPS,
        "work_dir": work_dir,
        "cli": cli,
        "cli_later": cli_later,
        "provider": pinfo["provider"],
        "provider_label": pinfo["provider_label"],
        "base_url": pinfo["base_url"],
        "model": pinfo["model"],
        "has_key": pinfo["has_key"],
        "key_masked": pinfo["key_masked"],
        "steps": [dict(item) for item in WIZARD_STEPS],
        "summary": summary,
        "message": message,
    }


# ---------------------------------------------------------------------------
# 第 1 步：工作目录
# ---------------------------------------------------------------------------


def validate_work_dir(raw_path, create: bool = False) -> str:
    """校验目录存在且可写，返回整理后的绝对路径；不通过抛 WizardError。"""
    text = str(raw_path or "").strip()
    if not text:
        raise WizardError("请先填写工作目录")
    if "\x00" in text:
        raise WizardError("工作目录包含非法字符")
    path = Path(text).expanduser()
    try:
        path = path.resolve()
    except OSError as exc:
        raise WizardError(f"工作目录路径不对：{text}（{exc}）") from exc
    if create:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WizardError(f"创建目录失败：{path}（{exc}）") from exc
    if not path.exists():
        raise WizardError(f"目录不存在：{path}，请先建一个文件夹或换一个路径")
    if not path.is_dir():
        raise WizardError(f"这不是文件夹：{path}")
    probe = path / f".agent-router-write-test-{os.getpid()}-{secrets.token_hex(4)}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise WizardError(f"目录不可写：{path}（{exc}）") from exc
    return str(path)


def list_dirs(raw_path: str = "") -> dict:
    """给向导的「浏览」按钮列一层子目录（只列当前用户能读到的）。"""
    base = Path(str(raw_path or "").strip() or str(Path.home())).expanduser()
    try:
        base = base.resolve()
    except OSError as exc:
        raise WizardError(f"路径不对：{raw_path}（{exc}）") from exc
    if not base.exists():
        raise WizardError(f"目录不存在：{base}")
    if not base.is_dir():
        raise WizardError(f"这不是文件夹：{base}")
    items: list[dict] = []
    try:
        children = sorted(base.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise WizardError(f"读取目录失败：{base}（{exc}）") from exc
    for child in children:
        if child.name.startswith("."):
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        items.append({"name": child.name, "path": str(child)})
        if len(items) >= 200:
            break
    parent = str(base.parent) if base.parent != base else ""
    return {
        "ok": True,
        "path": str(base),
        "parent": parent,
        "dirs": items,
        "message": f"当前目录：{base}",
    }


# ---------------------------------------------------------------------------
# 第 2 步：检测 CLI
# ---------------------------------------------------------------------------


def detect_clis(which=None) -> dict:
    """检测本机有没有 claude / codex / opencode / node / python / git。

    which 默认用 shutil.which，测试可以注入假函数；只查 PATH，不执行任何命令。
    """
    finder = which if which is not None else shutil.which
    items: list[dict] = []
    found_ids: list[str] = []
    missing_ids: list[str] = []
    for spec in CLI_SPECS:
        found_path = ""
        found_cmd = ""
        for candidate in spec.get("commands") or (spec["command"],):
            try:
                hit = finder(candidate)
            except Exception:
                hit = None
            if hit:
                found_path = str(hit)
                found_cmd = candidate
                break
        found = bool(found_path)
        item = {
            "id": spec["id"],
            "name": spec["name"],
            "command": found_cmd or spec["command"],
            "found": found,
            "installed": found,
            "path": found_path,
            "status_text": "已找到" if found else "没找到",
            "mark": "✓" if found else "✗",
            "hint": "" if found else spec["hint"],
            "url": spec["url"],
            "install_hint": spec["hint"],
            "message": (
                f"已找到 {spec['name']}：{found_path}"
                if found
                else f"没找到 {spec['name']}。{spec['hint']} 下载地址：{spec['url']}"
            ),
        }
        items.append(item)
        if found:
            found_ids.append(spec["id"])
        else:
            missing_ids.append(spec["id"])
    if found_ids:
        message = f"检测完成：找到 {len(found_ids)} 个工具（{'、'.join(found_ids)}）"
    else:
        message = "检测完成：本机一个工具都没找到，可以按提示安装，或先选「稍后配置」"
    return {
        "ok": True,
        "items": items,
        "clis": items,
        "found": found_ids,
        "missing": missing_ids,
        "detected": found_ids,
        "found_count": len(found_ids),
        "message": message,
    }


# ---------------------------------------------------------------------------
# 第 3 步：模型接口 Key 连通测试
# ---------------------------------------------------------------------------


def resolve_provider(cfg: dict, data: dict) -> dict:
    """整理第 3 步/测 Key 的供应商参数（不写配置）。"""
    data = data if isinstance(data, dict) else {}
    raw_pid = str(data.get("provider") or data.get("provider_id") or "").strip()
    if not raw_pid:
        pcfg = cfg.get("provider") if isinstance(cfg.get("provider"), dict) else {}
        raw_pid = str(pcfg.get("default") or "deepseek")
    # 自定义供应商的几种写法都归到 custom
    low = raw_pid.lower()
    if low in ("custom", "自定义", "自定义供应商", "other"):
        pid = "custom"
        preset = None
        default_label = "自定义供应商"
        default_kind = "openai"
        default_base = ""
        default_model = ""
    else:
        pid = providers.canonical_provider_id(raw_pid)
        preset = providers.PRESETS.get(pid)
        if preset is None:
            raise WizardError(f"没有这个供应商：{raw_pid}（可选 deepseek 或 custom）")
        default_label = preset.name
        default_kind = preset.protocol
        default_base = preset.base_url
        default_model = preset.default_model

    entries = {}
    pcfg = cfg.get("provider")
    if isinstance(pcfg, dict) and isinstance(pcfg.get("providers"), dict):
        entries = pcfg["providers"]
    entry = entries.get(pid) if isinstance(entries.get(pid), dict) else {}

    label = str(entry.get("label") or default_label)
    kind = str(data.get("kind") or entry.get("kind") or default_kind).strip().lower()
    base_url = str(data.get("base_url") or entry.get("base_url") or default_base).strip()
    model = str(data.get("model") or entry.get("model") or default_model).strip()
    api_key = str(data.get("api_key") or data.get("key") or "").strip()
    return {
        "pid": pid,
        "preset": preset,
        "label": label,
        "kind": kind,
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "entry": entry,
    }


def _timeout_text(timeout: float) -> str:
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        value = 10.0
    return f"{value:g}"


def _fake_response_read(resp) -> tuple[int | None, bytes]:
    status = getattr(resp, "status", None)
    if status is None:
        getcode = getattr(resp, "getcode", None)
        if callable(getcode):
            status = getcode()
    raw = b""
    reader = getattr(resp, "read", None)
    if callable(reader):
        try:
            data = reader(1_000_000)
        except TypeError:
            data = reader()
        if isinstance(data, str):
            raw = data.encode("utf-8", "replace")
        elif isinstance(data, (bytes, bytearray)):
            raw = bytes(data)
        elif data is not None:
            raw = str(data).encode("utf-8", "replace")
    return status, raw


def test_provider_key(
    cfg: dict | None = None,
    data: dict | None = None,
    *,
    request_fn=None,
    timeout: float = 10.0,
    **kwargs,
) -> dict:
    """真实发一个极小的请求测试模型接口是否连通。

    返回 {ok, message, ...}；所有失败都翻译成中文，不抛异常。
    request_fn 可注入（默认 urllib.request.urlopen），测试用它模拟成功 / 401 / 超时。
    """
    if cfg is None:
        try:
            cfg = cfgmod.load_config()
        except cfgmod.ConfigError:
            cfg = {}
    merged = dict(data or {})
    if kwargs:
        # 也支持直接传 provider=... / api_key=... 这种写法
        for key, value in kwargs.items():
            if value is not None:
                merged[key] = value
    try:
        info = resolve_provider(cfg, merged)
    except WizardError as exc:
        return {"ok": False, "message": str(exc), "status": None, "url": ""}

    pid = info["pid"]
    name = info["label"]
    preset = info["preset"]
    key = info["api_key"]
    if not key:
        try:
            key = providers.get_api_key(pid)
        except Exception:
            key = ""
    if not key:
        return {
            "ok": False,
            "message": f"还没填 {name} 的 API Key，请先输入再点「测试连通」",
            "status": None,
            "url": "",
        }
    if not info["base_url"]:
        return {
            "ok": False,
            "message": "地址不对：请填写模型接口的 base_url（以 http:// 或 https:// 开头）",
            "status": None,
            "url": "",
        }
    if info["kind"] not in providers.SUPPORTED_PROTOCOLS:
        return {
            "ok": False,
            "message": f"协议类型不对：{info['kind']}（只支持 anthropic 或 openai 兼容）",
            "status": None,
            "url": "",
        }
    try:
        timeout_val = max(0.001, float(timeout))
    except (TypeError, ValueError):
        timeout_val = 10.0
    t_text = _timeout_text(timeout_val)
    entry = {
        "kind": info["kind"],
        "base_url": info["base_url"],
        "model": info["model"],
        "label": name,
    }
    try:
        req, url, kind, model = providers._build_test_request(pid, entry, preset, key)
    except providers.ProviderError as exc:
        return {"ok": False, "message": str(exc), "status": None, "url": ""}

    caller = request_fn if request_fn is not None else urllib.request.urlopen
    status = None
    try:
        result = caller(req, timeout=timeout_val)
        if hasattr(result, "__enter__"):
            with result as resp:
                status, body = _fake_response_read(resp)
        else:
            try:
                status, body = _fake_response_read(result)
            finally:
                close = getattr(result, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
        model_name = model or name
        message = f"通了，用的是 {model_name}"
        return {
            "ok": True,
            "message": message,
            "status": status,
            "url": url,
            "provider": pid,
            "provider_label": name,
            "model": model_name,
            "kind": kind,
        }
    except urllib.error.HTTPError as exc:
        status = getattr(exc, "code", None)
        try:
            body = exc.read(8192)
        except Exception:
            body = b""
        finally:
            close = getattr(exc, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        translated = providers._translate_http_error(int(status or 0), body, name)
        if status == 401:
            reason = "key_error"
        elif status in (404, 405):
            reason = "bad_url"
        else:
            reason = "http_error"
        return {
            "ok": False,
            "message": translated,
            "reason": reason,
            "status": status,
            "url": url,
            "provider": pid,
        }
    except urllib.error.URLError as exc:
        reason_obj = exc.reason
        if isinstance(reason_obj, (TimeoutError, socket.timeout)) or "timed out" in str(reason_obj).lower():
            message = f"连接超时（超过 {t_text} 秒），请检查网络或稍后再试"
            reason = "timeout"
        elif isinstance(reason_obj, ssl.SSLError):
            message = "网络不通：安全连接失败（SSL 证书或代理有问题）"
            reason = "network_error"
        else:
            try:
                host = urllib.parse.urlsplit(url).netloc
            except Exception:
                host = ""
            where = f" {host}" if host else ""
            message = f"网络不通：连不上{where}，请检查网络、代理或 base_url"
            reason = "network_error"
        return {
            "ok": False,
            "message": message,
            "reason": reason,
            "status": None,
            "url": url,
            "provider": pid,
        }
    except (TimeoutError, socket.timeout):
        return {
            "ok": False,
            "message": f"连接超时（超过 {t_text} 秒），请检查网络或稍后再试",
            "reason": "timeout",
            "status": None,
            "url": url,
            "provider": pid,
        }
    except ssl.SSLError:
        return {
            "ok": False,
            "message": "网络不通：安全连接失败（SSL 证书或代理有问题）",
            "reason": "network_error",
            "status": None,
            "url": url,
            "provider": pid,
        }
    except (http.client.InvalidURL, ValueError):
        return {
            "ok": False,
            "message": "地址不对：base_url 格式不对，请检查是不是写错了",
            "reason": "bad_url",
            "status": None,
            "url": url,
            "provider": pid,
        }
    except OSError:
        return {
            "ok": False,
            "message": "网络不通：连接被中断或无法建立连接，请检查网络和 base_url",
            "reason": "network_error",
            "status": None,
            "url": url,
            "provider": pid,
        }
    except Exception as exc:  # 兜底，保证界面拿到的是中文
        return {
            "ok": False,
            "message": f"连接失败：发生了未知错误（{type(exc).__name__}）",
            "reason": "unknown",
            "status": None,
            "url": url,
            "provider": pid,
        }


# 兼容更短的名字
test_key = test_provider_key


# ---------------------------------------------------------------------------
# 第 3 步落配置：保存供应商和 Key
# ---------------------------------------------------------------------------


def save_provider_config(cfg: dict, data: dict) -> dict:
    """把第 3 步的供应商选择、base_url、模型名和 Key 写进配置（Key 仍存单独文件）。"""
    info = resolve_provider(cfg, data)
    pid = info["pid"]
    preset = info["preset"]
    kind = info["kind"]
    base_url = info["base_url"]
    model = info["model"]
    if kind not in providers.SUPPORTED_PROTOCOLS:
        raise WizardError(f"协议类型不对：{kind}（只支持 anthropic 或 openai 兼容）")
    if not base_url:
        raise WizardError("地址不对：请填写模型接口的 base_url（以 http:// 或 https:// 开头）")
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WizardError("地址不对：base_url 要以 http:// 或 https:// 开头并包含主机名")
    if pid == "custom" and not model:
        raise WizardError("自定义供应商需要填写模型名")
    if not model:
        model = preset.default_model if preset else ""
    if pid == "custom":
        label = str(data.get("label") or data.get("name") or "自定义供应商").strip() or "自定义供应商"
    else:
        label = str((info.get("entry") or {}).get("label") or (preset.name if preset else pid))

    provider_cfg = cfg.setdefault("provider", {})
    entries = provider_cfg.setdefault("providers", {})
    entry = entries.get(pid)
    if not isinstance(entry, dict):
        entry = {}
        entries[pid] = entry
    entry["label"] = label
    entry["kind"] = kind
    entry["base_url"] = base_url
    entry["model"] = model
    entry.setdefault("api_key", "")
    provider_cfg["default"] = pid

    masked = ""
    key = info["api_key"]
    if key:
        try:
            masked = providers.set_provider_key(pid, key, cfg)
        except providers.ProviderError as exc:
            raise WizardError(str(exc)) from exc
    else:
        try:
            existing = providers.get_api_key(pid)
        except Exception:
            existing = ""
        masked = providers.mask_key(existing) if existing else "（未设置）"

    wiz = _wizard_dict(cfg)
    wiz["provider"] = pid
    cfgmod.save_config(cfg)
    return {
        "provider": pid,
        "provider_label": label,
        "base_url": base_url,
        "model": model,
        "key_masked": masked,
        "has_key": bool(key) or masked not in ("", "（未设置）"),
    }


# ---------------------------------------------------------------------------
# 状态机：step 1→2→3→4→finish
# ---------------------------------------------------------------------------


def save_step(cfg: dict, data: dict, *, which=None, save: bool = True) -> dict:
    """处理 POST /api/wizard/step。校验并保存当前步骤，推进到下一步。"""
    if not isinstance(data, dict):
        raise WizardError("请求体应该是 JSON 对象")
    step_raw = data.get("step")
    if step_raw is None:
        raise WizardError("缺少 step 字段（1~4）")
    try:
        step = int(step_raw)
    except (TypeError, ValueError) as exc:
        raise WizardError("step 应该是 1~4 的数字") from exc
    if step < 1 or step > TOTAL_STEPS:
        raise WizardError("step 只能是 1~4")
    wiz = _wizard_dict(cfg)
    current = _current_step(cfg)
    test_only = bool(data.get("test") or data.get("validate_only") or data.get("validate"))
    if step > current and not bool(cfg.get("wizard_done", False)):
        raise WizardError(f"请先完成第 {current} 步，再进入第 {step} 步")

    message = ""
    if step == 1:
        raw_dir = data.get("work_dir")
        if raw_dir is None:
            raw_dir = data.get("dir", data.get("path", ""))
        resolved = validate_work_dir(raw_dir)
        if not test_only:
            dirs = cfg.setdefault("dirs", {})
            dirs["work_dir"] = resolved
        message = f"工作目录可用且可写：{resolved}"
        if not test_only:
            wiz["step"] = max(current, 2)
            message += "。下一步：选干活工具"
    elif step == 2:
        cli = str(data.get("cli") or data.get("selected_cli") or "").strip().lower()
        selected = data.get("selected_clis")
        if not cli and isinstance(selected, list):
            for item in selected:
                if isinstance(item, str) and item.strip():
                    cli = item.strip().lower()
                    break
        later = _truthy(data.get("later")) or _truthy(data.get("skip")) or _truthy(data.get("cli_later"))
        if not cli or cli in ("later", "skip", "none", "稍后配置", "稍后"):
            later = True
        if not later:
            report = detect_clis(which=which)
            by_id = {item["id"]: item for item in report["items"]}
            if cli not in by_id:
                known = "、".join(by_id.keys())
                raise WizardError(f"没有这个工具：{cli}（可选：{known}，或选「稍后配置」）")
            if not by_id[cli]["found"]:
                raise WizardError(
                    f"{by_id[cli]['name']} 本机没检测到，请先安装（{by_id[cli]['install_hint']}）"
                    f"，或者选「稍后配置」"
                )
            cli_label = by_id[cli]["name"]
        else:
            cli_label = "稍后配置"
        if not test_only:
            wiz["cli"] = "" if later else cli
            wiz["cli_later"] = bool(later)
            wiz["step"] = max(current, 3)
        message = (
            "已选择稍后配置干活工具。下一步：填模型接口 Key"
            if later
            else f"已选择干活工具：{cli_label}。下一步：填模型接口 Key"
        )
    elif step == 3:
        # 先做一次格式校验；结果写进配置和单独密钥文件
        if test_only:
            info = resolve_provider(cfg, data)
            if not info["base_url"]:
                raise WizardError("地址不对：请填写模型接口的 base_url")
            parsed = urllib.parse.urlsplit(info["base_url"])
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise WizardError("地址不对：base_url 要以 http:// 或 https:// 开头并包含主机名")
            saved = save_provider_config_format_only(cfg, data)
            message = f"配置格式没问题：{saved['provider_label']}，模型 {saved['model']}"
        else:
            saved = save_provider_config(cfg, data)
            wiz["step"] = max(current, 4)
            if saved["has_key"]:
                message = (
                    f"已保存 {saved['provider_label']} 配置，Key：{saved['key_masked']}。"
                    "下一步：确认汇总"
                )
            else:
                message = (
                    f"已保存 {saved['provider_label']} 配置，但还没填 API Key。下一步：确认汇总"
                )
    else:  # step == 4
        # 第 4 步只是确认页，真正完成走 finish()
        message = "四步配置已经填好，点「开始用」完成向导"
        if current < 4:
            raise WizardError("前面的步骤还没完成，请按顺序一步步来")

    if save and not test_only:
        cfgmod.save_config(cfg)
    result = get_state(cfg)
    result.update(
        {
            "ok": True,
            "completed_step": step,
            "next_step": result.get("step"),
            "saved": not test_only,
            "done": bool(cfg.get("wizard_done", False)),
            "message": message,
        }
    )
    return result


def save_provider_config_format_only(cfg: dict, data: dict) -> dict:
    """只校验第 3 步输入格式、不落盘，用于「测试输入」按钮。"""
    info = resolve_provider(cfg, data)
    base_url = info["base_url"]
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WizardError("地址不对：base_url 要以 http:// 或 https:// 开头并包含主机名")
    model = info["model"]
    if info["pid"] == "custom" and not model:
        raise WizardError("自定义供应商需要填写模型名")
    if not model:
        model = info["preset"].default_model if info["preset"] else ""
    return {
        "provider": info["pid"],
        "provider_label": info["label"],
        "base_url": base_url,
        "model": model,
        "key_masked": providers.mask_key(info["api_key"])
        if info["api_key"]
        else "（未设置）",
    }


def finish(cfg: dict, *, save: bool = True) -> dict:
    """第 4 步点「开始用」：检查前面的步骤都做完了，写 wizard_done=true。"""
    if not bool(cfg.get("wizard_done", False)):
        current = _current_step(cfg)
        if current < TOTAL_STEPS:
            title = WIZARD_STEPS[current - 1]["title"]
            raise WizardError(f"前面的步骤还没填完：请先完成第 {current} 步（{title}）")
        cfg["wizard_done"] = True
        _wizard_dict(cfg)["step"] = TOTAL_STEPS
        if save:
            cfgmod.save_config(cfg)
    result = get_state(cfg)
    result.update(
        {
            "ok": True,
            "done": True,
            "message": "全部就绪，开始使用吧",
        }
    )
    return result

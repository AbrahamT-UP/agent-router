"""T14a 通知：任务事件（完成/失败/需要人工确认/看起来卡住）发到聊天机器人。

约定：
- 支持企业微信机器人、钉钉机器人、飞书机器人，以及自定义 webhook（名字 + 地址 + 格式）
- 机器人元数据（id、名字、类型、格式）存在 config.json 的 notifications.targets；
  webhook 地址（可能带 access_token / key）单独存在数据目录的
  notification_webhooks.json（POSIX 权限 0600），界面只显示「已配置 / 未配置」
- 发送走可注入 transport（测试注入假的，绝不联网）；默认实现只用标准库 urllib
- 发送失败重试一次（共 2 次），失败原因和尝试次数写进 notifications 表
- 同一任务同一事件只发一次（notification_sent 表去重），不刷屏
- 只用标准库，中文提示/报错
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import config as cfgmod
from . import db

logger = logging.getLogger("agent_router")

WEBHOOKS_FILE_NAME = "notification_webhooks.json"
SECRET_FILE_MODE = 0o600

# 事件
EVENT_DONE = "done"
EVENT_FAILED = "failed"
EVENT_NEEDS_HUMAN = "needs_human"
EVENT_STUCK = "stuck"
EVENT_TEST = "test"

EVENT_LABELS = {
    EVENT_DONE: "任务完成",
    EVENT_FAILED: "任务失败",
    EVENT_NEEDS_HUMAN: "需要人工确认",
    EVENT_STUCK: "看起来卡住",
    EVENT_TEST: "测试通知",
}

# 机器人类型与格式
KIND_WECOM = "wecom"
KIND_DINGTALK = "dingtalk"
KIND_FEISHU = "feishu"
KIND_CUSTOM = "custom"
BUILTIN_KINDS = (KIND_WECOM, KIND_DINGTALK, KIND_FEISHU)
ALL_KINDS = BUILTIN_KINDS + (KIND_CUSTOM,)

KIND_LABELS = {
    KIND_WECOM: "企业微信机器人",
    KIND_DINGTALK: "钉钉机器人",
    KIND_FEISHU: "飞书机器人",
    KIND_CUSTOM: "自定义 webhook",
}

FORMATS = (KIND_WECOM, KIND_DINGTALK, KIND_FEISHU, "text")
FORMAT_LABELS = {
    KIND_WECOM: "企业微信",
    KIND_DINGTALK: "钉钉",
    KIND_FEISHU: "飞书",
    "text": "通用文本",
}

_KIND_ALIASES = {
    "wecom": KIND_WECOM,
    "weixin": KIND_WECOM,
    "wechat": KIND_WECOM,
    "qywx": KIND_WECOM,
    "企业微信": KIND_WECOM,
    "企微": KIND_WECOM,
    "dingtalk": KIND_DINGTALK,
    "ding": KIND_DINGTALK,
    "钉钉": KIND_DINGTALK,
    "feishu": KIND_FEISHU,
    "lark": KIND_FEISHU,
    "飞书": KIND_FEISHU,
    "custom": KIND_CUSTOM,
    "自定义": KIND_CUSTOM,
    "自定义webhook": KIND_CUSTOM,
}

_FORMAT_ALIASES = {
    "wecom": KIND_WECOM,
    "weixin": KIND_WECOM,
    "wechat": KIND_WECOM,
    "企业微信": KIND_WECOM,
    "企微": KIND_WECOM,
    "dingtalk": KIND_DINGTALK,
    "ding": KIND_DINGTALK,
    "钉钉": KIND_DINGTALK,
    "feishu": KIND_FEISHU,
    "lark": KIND_FEISHU,
    "飞书": KIND_FEISHU,
    "text": "text",
    "plain": "text",
    "通用": "text",
    "通用文本": "text",
    "json": "text",
    "custom": "text",
    "generic": "text",
    "simple": "text",
}

DEFAULT_STUCK_SECONDS = 300
DEFAULT_TIMEOUT = 5.0
MAX_ERROR_CHARS = 300
MAX_MESSAGE_CHARS = 500


class NotificationError(Exception):
    """通知配置或发送错误（消息是中文）。"""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# webhook 地址单独存放
# ---------------------------------------------------------------------------


def webhooks_path() -> Path:
    return cfgmod.app_dir() / WEBHOOKS_FILE_NAME


def target_ref(target_id: str) -> str:
    return f"notify:{target_id}"


def _load_stored_webhooks() -> dict[str, str]:
    path = webhooks_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NotificationError(f"通知配置文件读不了：{path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise NotificationError(f"通知配置文件格式不对（应该是 JSON 对象）：{path}")
    items = raw.get("webhooks", raw)
    if not isinstance(items, dict):
        raise NotificationError(f"通知配置文件格式不对（webhooks 应该是对象）：{path}")
    return {str(k): str(v) for k, v in items.items() if isinstance(v, str)}


def _save_stored_webhooks(items: dict[str, str]) -> None:
    path = webhooks_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    payload = json.dumps({"version": 1, "webhooks": items}, ensure_ascii=False, indent=2) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(tmp), flags, SECRET_FILE_MODE)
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
    try:
        os.chmod(path, SECRET_FILE_MODE)
    except OSError:
        pass


def save_webhook(ref: str, url: str) -> None:
    cleaned = validate_webhook_url(url)
    items = _load_stored_webhooks()
    items[ref] = cleaned
    _save_stored_webhooks(items)


def get_webhook(ref: str) -> str:
    if not ref:
        return ""
    try:
        return _load_stored_webhooks().get(ref, "")
    except NotificationError:
        return ""


def delete_webhook(ref: str) -> bool:
    if not ref:
        return False
    items = _load_stored_webhooks()
    if ref not in items:
        return False
    items.pop(ref, None)
    _save_stored_webhooks(items)
    return True


def validate_webhook_url(value) -> str:
    if not isinstance(value, str):
        raise NotificationError("webhook 地址必须是字符串")
    text = value.strip()
    if not text:
        raise NotificationError("webhook 地址不能为空")
    if len(text) > 2000:
        raise NotificationError("webhook 地址太长，请检查是否粘贴错了")
    if any(ch in text for ch in ("\r", "\n", "\x00")) or any(ch.isspace() for ch in text):
        raise NotificationError("webhook 地址不能包含空格或换行")
    from urllib.parse import urlsplit

    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise NotificationError("webhook 地址要以 http:// 或 https:// 开头并包含主机名")
    return text


# ---------------------------------------------------------------------------
# 机器人目标配置（元数据进 config.json，地址进机密文件）
# ---------------------------------------------------------------------------


def normalize_kind(value) -> str:
    if not isinstance(value, str):
        raise NotificationError("机器人类型必须是字符串")
    key = value.strip().lower()
    if key in _KIND_ALIASES:
        return _KIND_ALIASES[key]
    # 中文别名不做 lower 影响，再查一次原串
    if value.strip() in _KIND_ALIASES:
        return _KIND_ALIASES[value.strip()]
    raise NotificationError(f"不认识的通知类型：{value}（支持企业微信、钉钉、飞书或自定义）")


def normalize_format(value) -> str:
    if value is None or value == "":
        return "text"
    if not isinstance(value, str):
        raise NotificationError("消息格式必须是字符串")
    key = value.strip().lower()
    if key in _FORMAT_ALIASES:
        return _FORMAT_ALIASES[key]
    if value.strip() in _FORMAT_ALIASES:
        return _FORMAT_ALIASES[value.strip()]
    raise NotificationError(f"不认识的消息格式：{value}")


def _ensure_notifications_cfg(cfg: dict) -> dict:
    ncfg = cfg.get("notifications")
    if not isinstance(ncfg, dict):
        ncfg = {}
        cfg["notifications"] = ncfg
    if not isinstance(ncfg.get("targets"), list):
        ncfg["targets"] = []
    return ncfg


def _public_target(meta: dict) -> dict:
    tid = str(meta.get("id") or "")
    kind = str(meta.get("kind") or KIND_CUSTOM)
    fmt = str(meta.get("format") or kind)
    ref = target_ref(tid)
    configured = bool(get_webhook(ref))
    name = str(meta.get("name") or "")
    if kind in BUILTIN_KINDS:
        name = name or KIND_LABELS[kind]
    return {
        "id": tid,
        "kind": kind,
        "kind_label": KIND_LABELS.get(kind, kind),
        "name": name,
        "format": fmt,
        "format_label": FORMAT_LABELS.get(fmt, fmt),
        "configured": configured,
        "status": "已配置" if configured else "未配置",
        "builtin": kind in BUILTIN_KINDS,
    }


def list_targets_public(cfg: dict | None = None) -> list[dict]:
    """对外目标列表：内置三种固定在前，后面是自定义。绝不返回 webhook 地址。"""
    cfg = cfg if cfg is not None else cfgmod.load_config()
    ncfg = _ensure_notifications_cfg(cfg)
    stored = {}
    for item in ncfg["targets"]:
        if isinstance(item, dict) and item.get("id"):
            stored[str(item["id"])] = dict(item)
    out: list[dict] = []
    for kind in BUILTIN_KINDS:
        meta = stored.get(kind) or {
            "id": kind,
            "kind": kind,
            "name": KIND_LABELS[kind],
            "format": kind,
        }
        meta = dict(meta)
        meta["id"] = kind
        meta["kind"] = kind
        meta["format"] = kind
        meta["name"] = KIND_LABELS[kind]
        out.append(_public_target(meta))
    for item in ncfg["targets"]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "")
        if kind == KIND_CUSTOM and item.get("id"):
            out.append(_public_target(item))
    return out


def save_target(
    *,
    kind,
    name=None,
    url=None,
    format=None,
    target_id=None,
    clear=False,
    cfg: dict | None = None,
) -> dict:
    """新增/修改通知机器人，返回对外视图（不含 webhook 地址）。"""
    owns_cfg = cfg is None
    cfg = cfg if cfg is not None else cfgmod.load_config()
    ncfg = _ensure_notifications_cfg(cfg)
    try:
        norm_kind = normalize_kind(kind)
    except NotificationError:
        raise
    raw_id = str(target_id or "").strip()
    if raw_id and len(raw_id) > 64:
        raise NotificationError("机器人编号不合法")

    if norm_kind in BUILTIN_KINDS:
        tid = norm_kind
        norm_name = KIND_LABELS[norm_kind]
        norm_format = norm_kind
    else:
        if raw_id:
            existing = next(
                (
                    item
                    for item in ncfg["targets"]
                    if isinstance(item, dict)
                    and str(item.get("id") or "") == raw_id
                    and str(item.get("kind") or "") == KIND_CUSTOM
                ),
                None,
            )
            if existing is None:
                raise NotificationError("自定义通知机器人不存在", status=404)
            tid = raw_id
        else:
            tid = db.new_id("n_")
        norm_format = normalize_format(format if format is not None else "text")
        if name is None:
            name = ""
        if not isinstance(name, str):
            raise NotificationError("机器人名字必须是字符串")
        norm_name = name.strip()
        if not norm_name:
            raise NotificationError("自定义 webhook 的名字不能为空")
        if len(norm_name) > 60:
            raise NotificationError("机器人名字太长")

    if clear:
        delete_webhook(target_ref(tid))
    elif url is not None and str(url).strip() != "":
        cleaned = validate_webhook_url(url)
        save_webhook(target_ref(tid), cleaned)
    elif url is not None and (not isinstance(url, str) or not url.strip()):
        raise NotificationError("webhook 地址不能为空")
    # url 为 None 时只改元数据，不动已存地址

    meta = {
        "id": tid,
        "kind": norm_kind,
        "name": norm_name,
        "format": norm_format,
    }
    replaced = False
    for idx, item in enumerate(ncfg["targets"]):
        if isinstance(item, dict) and str(item.get("id") or "") == tid:
            ncfg["targets"][idx] = meta
            replaced = True
            break
    if not replaced:
        ncfg["targets"].append(meta)
    if owns_cfg:
        cfgmod.save_config(cfg)
    return _public_target(meta)


def delete_target(target_id: str, cfg: dict | None = None) -> bool:
    target_id = str(target_id or "").strip()
    if not target_id:
        raise NotificationError("缺少机器人编号")
    if target_id in BUILTIN_KINDS:
        raise NotificationError("内置机器人不能删除，清除 webhook 地址即可")
    owns_cfg = cfg is None
    cfg = cfg if cfg is not None else cfgmod.load_config()
    ncfg = _ensure_notifications_cfg(cfg)
    found = False
    kept = []
    for item in ncfg["targets"]:
        if isinstance(item, dict) and str(item.get("id") or "") == target_id:
            found = True
        else:
            kept.append(item)
    if not found:
        return False
    ncfg["targets"] = kept
    delete_webhook(target_ref(target_id))
    if owns_cfg:
        cfgmod.save_config(cfg)
    return True


def configured_targets(cfg: dict | None = None) -> list[dict]:
    """已配置地址的通知目标（内部用，含 webhook 地址，不要返回给界面）。"""
    cfg = cfg if cfg is not None else cfgmod.load_config()
    out: list[dict] = []
    for pub in list_targets_public(cfg):
        if not pub.get("configured"):
            continue
        url = get_webhook(target_ref(pub["id"]))
        if not url:
            continue
        out.append({**pub, "url": url})
    return out


def stuck_seconds(cfg: dict | None = None) -> float:
    cfg = cfg if cfg is not None else cfgmod.load_config()
    ncfg = cfg.get("notifications") or {}
    try:
        value = float(ncfg.get("stuck_seconds", DEFAULT_STUCK_SECONDS))
        return value if value > 0 else float(DEFAULT_STUCK_SECONDS)
    except (TypeError, ValueError):
        return float(DEFAULT_STUCK_SECONDS)


# ---------------------------------------------------------------------------
# 发送 transport 与重试
# ---------------------------------------------------------------------------


def build_payload(fmt: str, text: str) -> dict:
    if fmt == KIND_WECOM:
        return {"msgtype": "text", "text": {"content": text}}
    if fmt == KIND_DINGTALK:
        return {"msgtype": "text", "text": {"content": text}}
    if fmt == KIND_FEISHU:
        return {"msg_type": "text", "content": {"text": text}}
    return {"text": text}


# 可选的全局注入 transport（界面服务设置 server.notification_transport 时同步到这里，
# 这样后台执行器完成任务时也走注入的 transport；测试不联网）
_transport_override = None


def set_transport(transport) -> None:
    global _transport_override
    _transport_override = transport


def clear_transport_if(transport) -> None:
    global _transport_override
    if _transport_override is transport:
        _transport_override = None


def current_transport():
    return _transport_override


def default_transport(url: str, data: bytes, headers: dict | None = None, timeout: float = DEFAULT_TIMEOUT):
    """默认发送实现：标准库 urllib。返回 (状态码, 响应文本) 或抛异常。"""
    req = urllib.request.Request(
        url,
        data=data,
        headers=headers or {"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            body = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return int(exc.code), body.decode("utf-8", "replace")
    except (TimeoutError, socket.timeout) as exc:
        raise NotificationError("连接超时，请检查网络或稍后再试") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise NotificationError("连接超时，请检查网络或稍后再试") from exc
        raise NotificationError(f"网络请求失败：{reason}") from exc
    except Exception as exc:
        raise NotificationError(f"网络请求失败（{type(exc).__name__}）") from exc
    return int(status), body.decode("utf-8", "replace")


def _normalize_response(result) -> tuple[int, str]:
    if result is None:
        return 200, ""
    if isinstance(result, bool):
        return (200 if result else 500), ""
    if isinstance(result, int):
        return result, ""
    if isinstance(result, tuple) and len(result) >= 2:
        status, body = result[0], result[1]
        if isinstance(body, bytes):
            body = body.decode("utf-8", "replace")
        return int(status), str(body or "")
    if isinstance(result, dict):
        status = result.get("status", 200)
        body = result.get("body", result.get("text", ""))
        if isinstance(body, bytes):
            body = body.decode("utf-8", "replace")
        return int(status), str(body or "")
    status = getattr(result, "status", 200)
    if hasattr(result, "text") and callable(result.text):
        body = result.text()
    elif hasattr(result, "body"):
        body = result.body
    else:
        body = str(result)
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    return int(status), str(body or "")


def _platform_error(status: int, body: str) -> str:
    if status < 200 or status >= 300:
        detail = re.sub(r"\s+", " ", body or "").strip()[:160]
        return f"HTTP {status}" + (f"：{detail}" if detail else "")
    text = (body or "").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    for key in ("errcode", "code"):
        if key in data and data[key] not in (None, 0, "0"):
            reason = data.get("errmsg") or data.get("msg") or data.get(key)
            return f"平台返回错误（{data[key]}）：{reason}"
    return ""


def _attempt_send(target: dict, message: str, transport, timeout: float) -> tuple[bool, str]:
    url = target["url"]
    fmt = target.get("format") or "text"
    payload = build_payload(fmt, message)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    sender = transport or _transport_override or default_transport
    try:
        result = sender(url, data, headers=headers, timeout=timeout)
    except NotificationError as exc:
        return False, str(exc)
    except Exception as exc:  # 假 transport 或网络异常都记原因
        reason = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
        return False, f"发送异常：{reason}"
    try:
        status, body = _normalize_response(result)
    except Exception as exc:
        return False, f"返回格式不对：{exc}"
    err = _platform_error(status, body)
    if err:
        return False, err
    return True, ""


def send_with_retry(target: dict, message: str, *, transport=None, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """给一个目标发消息，失败自动重试一次（最多 2 次）。"""
    attempts = 0
    last_error = ""
    for attempt in (1, 2):
        attempts = attempt
        ok, err = _attempt_send(target, message, transport, timeout)
        if ok:
            return {"ok": True, "attempts": attempts, "error": ""}
        last_error = (err or "发送失败")[:MAX_ERROR_CHARS]
    return {
        "ok": False,
        "attempts": attempts,
        "error": f"重试 1 次后仍失败：{last_error}"[:MAX_ERROR_CHARS],
    }


# ---------------------------------------------------------------------------
# 事件判定与中文短消息
# ---------------------------------------------------------------------------


def _one_line(text, limit: int = 80) -> str:
    if text is None:
        return ""
    flat = re.sub(r"\s+", " ", str(text)).strip()
    if len(flat) > limit:
        flat = flat[: limit - 1] + "…"
    return flat


def format_duration(ms) -> str:
    try:
        total = int(max(0, int(ms)) // 1000)
    except (TypeError, ValueError):
        total = 0
    if total < 60:
        return f"{total} 秒"
    if total < 3600:
        minutes, seconds = divmod(total, 60)
        return f"{minutes} 分 {seconds} 秒" if seconds else f"{minutes} 分钟"
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    return f"{hours} 小时 {minutes} 分" if minutes else f"{hours} 小时"


def task_duration_ms(task: dict, now_ms: int | None = None) -> int:
    try:
        duration = int(task.get("duration_ms") or 0)
    except (TypeError, ValueError):
        duration = 0
    if duration > 0:
        return duration
    started = task.get("started_at")
    finished = task.get("finished_at")
    try:
        if started and finished:
            return max(0, int(finished) - int(started))
        if started:
            return max(0, (now_ms if now_ms is not None else db.now_ms()) - int(started))
    except (TypeError, ValueError):
        pass
    return 0


def event_for_task(
    task: dict,
    steps: list[dict] | None = None,
    *,
    now_ms: int | None = None,
    stuck_seconds: float | None = None,
) -> str | None:
    """根据任务状态判断要发哪类通知；不需要发返回 None。"""
    status = str(task.get("status") or "")
    if status == "done":
        return EVENT_DONE
    if status in ("failed", "timeout"):
        return EVENT_FAILED
    if status == "needs_input":
        return EVENT_NEEDS_HUMAN
    if status == "cancelled":
        return None
    if status == "interrupted":
        return EVENT_STUCK
    if status == "running":
        threshold_sec = stuck_seconds if stuck_seconds is not None else stuck_seconds_from_config()
        now = now_ms if now_ms is not None else db.now_ms()
        last_ts = 0
        for key in ("started_at", "created_at"):
            try:
                last_ts = max(last_ts, int(task.get(key) or 0))
            except (TypeError, ValueError):
                pass
        for step in steps or []:
            try:
                last_ts = max(last_ts, int(step.get("ts") or 0))
            except (TypeError, ValueError):
                pass
        if last_ts and now - last_ts >= float(threshold_sec) * 1000:
            return EVENT_STUCK
    return None


def stuck_seconds_from_config() -> float:
    try:
        return stuck_seconds()
    except Exception:
        return float(DEFAULT_STUCK_SECONDS)


def build_message(event: str, task: dict, steps: list[dict], now_ms: int | None = None) -> str:
    label = EVENT_LABELS.get(event, event)
    title = _one_line(task.get("title") or task.get("prompt") or "未命名任务", 40)
    step_count = len(steps or [])
    duration = format_duration(task_duration_ms(task, now_ms))
    if event == EVENT_DONE:
        result = _one_line(task.get("final_answer") or "已完成", 80)
        detail = f"结果：{result or '已完成'}"
    elif event == EVENT_FAILED:
        result = _one_line(task.get("error") or task.get("final_answer") or "未知错误", 80)
        detail = f"原因：{result}"
    elif event == EVENT_NEEDS_HUMAN:
        result = _one_line(
            task.get("final_answer") or task.get("error") or "等待你确认后继续", 80
        )
        detail = f"请确认：{result}"
    else:  # stuck
        last = (steps or [None])[-1]
        if isinstance(last, dict):
            raw = last.get("summary") or last.get("action") or last.get("detail") or "很久没有新进展"
            if last.get("action") and last.get("detail"):
                raw = f"{last.get('action')} {last.get('detail')}"
        else:
            raw = task.get("error") or "很久没有新进展"
        detail = f"最后一步：{_one_line(raw, 80)}"
    time_word = "已用时" if event == EVENT_STUCK else "用时"
    return f"【{label}】{title}\n{time_word} {duration} · {step_count} 步\n{detail}"[:MAX_MESSAGE_CHARS]


# ---------------------------------------------------------------------------
# 发送任务事件（去重 + 落库）
# ---------------------------------------------------------------------------


def _record_send(
    db_path,
    *,
    event: str,
    task: dict,
    message: str,
    target: dict,
    result: dict,
    now_ms: int | None = None,
) -> dict:
    conn = db.connect(db_path)
    try:
        db.add_notification_record(
            conn,
            event=event,
            task_id=str(task.get("id") or ""),
            title=_one_line(task.get("title") or task.get("prompt") or "", 40),
            target_id=str(target.get("id") or ""),
            target_name=str(target.get("name") or ""),
            kind=str(target.get("kind") or ""),
            message=message,
            ok=bool(result.get("ok")),
            attempts=int(result.get("attempts") or 0),
            error=str(result.get("error") or ""),
            ts=now_ms,
        )
    finally:
        conn.close()
    return {
        "target_id": str(target.get("id") or ""),
        "target_name": str(target.get("name") or ""),
        "ok": bool(result.get("ok")),
        "attempts": int(result.get("attempts") or 0),
        "error": str(result.get("error") or ""),
    }


def send_task_event(
    db_path,
    task: dict,
    event: str | None = None,
    *,
    transport=None,
    now_ms: int | None = None,
    stuck_seconds: float | None = None,
    cfg: dict | None = None,
) -> dict:
    """给一个任务发某类事件通知；自动去重、落库。返回发送结果摘要。"""
    task_id = str(task.get("id") or "")
    conn = db.connect(db_path)
    try:
        steps = None
        if event is None:
            if str(task.get("status") or "") == "running" and task_id:
                steps = db.list_steps(conn, task_id)
            event = event_for_task(task, steps or [], now_ms=now_ms, stuck_seconds=stuck_seconds)
        if not event:
            return {"sent": False, "reason": "no_event", "event": "", "results": []}
        try:
            cfg = cfg if cfg is not None else cfgmod.load_config()
            targets = configured_targets(cfg)
        except NotificationError:
            return {"sent": False, "reason": "config_error", "event": event, "results": []}
        if not targets:
            return {"sent": False, "reason": "no_targets", "event": event, "results": []}
        # 先看是否已发过，历史任务重复扫描时不用再查步骤
        if task_id and db.has_notification_event(conn, task_id, event):
            return {"sent": False, "reason": "duplicate", "event": event, "results": []}
        if steps is None:
            steps = db.list_steps(conn, task_id) if task_id else []
        claimed = db.claim_notification_event(conn, task_id, event, ts=now_ms)
        if not claimed:
            return {"sent": False, "reason": "duplicate", "event": event, "results": []}
    finally:
        conn.close()

    message = build_message(event, task, steps, now_ms=now_ms)
    results = []
    for target in targets:
        outcome = send_with_retry(target, message, transport=transport)
        results.append(
            _record_send(
                db_path,
                event=event,
                task=task,
                message=message,
                target=target,
                result=outcome,
                now_ms=now_ms,
            )
        )
    return {
        "sent": any(r["ok"] for r in results),
        "attempted": True,
        "event": event,
        "message": message,
        "results": results,
    }


def notify_task_finished(db_path, task: dict, *, transport=None) -> dict:
    """任务结束/需要确认时调用；done/failed/needs_input 会发一条，其余忽略。"""
    event = event_for_task(task)
    if event not in (EVENT_DONE, EVENT_FAILED, EVENT_NEEDS_HUMAN):
        return {"sent": False, "reason": "no_event", "event": "", "results": []}
    try:
        return send_task_event(db_path, task, event, transport=transport)
    except Exception as exc:  # 通知失败绝不影响主流程
        logger.warning("任务通知发送出错：%s", exc)
        return {"sent": False, "reason": "error", "event": event, "results": []}


def notify_task_update(db_path, task: dict, *, transport=None) -> dict:
    """按任务当前状态判定事件并通知（含卡住）。"""
    try:
        return send_task_event(db_path, task, None, transport=transport)
    except Exception as exc:
        logger.warning("任务通知发送出错：%s", exc)
        return {"sent": False, "reason": "error", "event": "", "results": []}


def scan_and_notify(
    db_path,
    *,
    transport=None,
    now_ms: int | None = None,
    stuck_seconds: float | None = None,
    cfg: dict | None = None,
) -> list[dict]:
    """扫描所有任务，把还不该漏的事件各发一次（去重表保证不刷屏）。"""
    conn = db.connect(db_path)
    try:
        tasks = db.list_tasks(conn)
    finally:
        conn.close()
    outcomes: list[dict] = []
    for task in tasks:
        try:
            res = send_task_event(
                db_path,
                task,
                None,
                transport=transport,
                now_ms=now_ms,
                stuck_seconds=stuck_seconds,
                cfg=cfg,
            )
        except Exception:
            continue
        if res.get("event") and res.get("reason") != "no_event":
            outcomes.append(res)
    return outcomes


def send_test_notification(
    *,
    transport=None,
    db_path=None,
    now_ms: int | None = None,
    cfg: dict | None = None,
) -> dict:
    """给所有已配置机器人发一条测试通知。"""
    cfg = cfg if cfg is not None else cfgmod.load_config()
    targets = configured_targets(cfg)
    if not targets:
        raise NotificationError("还没有配置通知机器人，请先填写 webhook 地址并保存")
    now = now_ms if now_ms is not None else db.now_ms()
    stamp = datetime.fromtimestamp(now / 1000).strftime("%Y-%m-%d %H:%M:%S")
    message = (
        "【测试通知】agent router\n"
        "这是一条来自 agent router 的测试通知，收到说明机器人配置成功。\n"
        f"时间：{stamp}"
    )
    path = db_path if db_path is not None else db.default_db_path()
    results = []
    for target in targets:
        outcome = send_with_retry(target, message, transport=transport)
        logged = _record_send(
            path,
            event=EVENT_TEST,
            task={"id": "", "title": "测试通知"},
            message=message,
            target=target,
            result=outcome,
            now_ms=now,
        )
        results.append(logged)
    return {
        "ok": all(r["ok"] for r in results),
        "message": message,
        "results": results,
    }

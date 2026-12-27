"""T18 自动化：定时任务、事件触发、任务模板与智能体记忆文件。

设计要点：
- 只用 Python 标准库，不依赖 croniter 等第三方库。
- 触发规则支持中文写法（「每天 09:30」「每周一 08:00」「每 15 分钟」「每小时」
  「工作日 09:00」）以及标准 5 段 cron（分 时 日 月 周）；解析失败一律抛中文报错。
- 调度器每 15 秒 tick 一次；「现在是几点」可以注入（tick(now=...) 或 clock 对象），
  方便测试。同一分钟只跑一次；服务没开着时错过的点不补跑，只记一条「错过」。
- 任务派发复用现有任务系统（会话、用户消息、占位回复、任务列表、执行器同一条路）。
- 记忆文件：全局一份（数据目录/memory.md），每个项目一份
  （数据目录/projects/<哈希>/memory.md），拼到任务提示词前面时限长 4000 字。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from . import config as cfgmod
from . import db, executor, voice

# 调度器默认每 15 秒 tick 一次
SCHEDULER_TICK_SECONDS = 15.0
# 到点后多久之内仍算「准时触发」（正常 15 秒 tick，留 60 秒余量；超了算错过）
DUE_GRACE_MS = 60_000
# 目录文件变动默认防抖秒数
FILE_DEBOUNCE_SECONDS = 2.0
# 记忆文件注入提示词时的最长字数
MEMORY_MAX_CHARS = 4000

RUN_STATUS_LABELS = {
    "running": "运行中",
    "success": "成功",
    "failed": "失败",
    "missed": "错过",
}
RUN_TRIGGER_LABELS = {
    "schedule": "定时",
    "manual": "手动",
    "file_change": "目录变动",
    "task_done": "任务完成",
    "task_failed": "任务失败",
    "webhook": "Webhook",
    "template": "模板",
}
EVENT_TYPES = ("file_change", "task_done", "task_failed", "webhook")
TRIGGER_TYPES = ("schedule", "event")
VOICE_LEVELS = ("normal", "brief", "terse", "wenyan")


class RuleError(ValueError):
    """触发规则写错了（中文报错）。"""


class AutomationError(ValueError):
    """自动化操作出错（中文报错）。"""


class WebhookError(AutomationError):
    """webhook 接口错误，带 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = int(status)


# ---------------------------------------------------------------------------
# 触发规则解析
# ---------------------------------------------------------------------------

_CRON_FIELD_NAMES = ("分钟", "小时", "日", "月", "星期")
_CRON_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_WEEKDAY_CN = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "日": 0,
    "天": 0,
    "1": 1,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "6": 6,
    "7": 0,
    "0": 0,
}
_MAX_MONTH_DAYS = {1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30,
                   7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}


def _parse_cron_field(
    text: str, lo: int, hi: int, field_idx: int, *, sunday: bool = False
) -> set[int]:
    """解析 cron 单段：支持 *、*/n、a、a-b、a-b/n 和逗号列表。"""
    label = _CRON_FIELD_NAMES[field_idx - 1]
    raw = (text or "").strip()
    if not raw:
        raise RuleError(f"cron 第 {field_idx} 段（{label}）不能为空")
    values: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            raise RuleError(f"cron 第 {field_idx} 段（{label}）写法不对：{raw}（逗号两边不能空）")
        step = 1
        body = part
        if "/" in body:
            body, step_text = body.split("/", 1)
            body = body.strip()
            step_text = step_text.strip()
            if not re.fullmatch(r"\d+", step_text):
                raise RuleError(
                    f"cron 第 {field_idx} 段（{label}）的步长不对：{part}（要像 */5）"
                )
            step = int(step_text)
            if step <= 0:
                raise RuleError(f"cron 第 {field_idx} 段（{label}）的步长必须大于 0：{part}")
        if body == "*":
            start, end = lo, hi
        elif "-" in body:
            pieces = body.split("-", 1)
            if not all(re.fullmatch(r"\d+", p.strip()) for p in pieces):
                raise RuleError(f"cron 第 {field_idx} 段（{label}）范围写法不对：{part}")
            start, end = int(pieces[0].strip()), int(pieces[1].strip())
            if start > end:
                raise RuleError(
                    f"cron 第 {field_idx} 段（{label}）范围起点比终点大：{part}"
                )
        elif re.fullmatch(r"\d+", body):
            start = end = int(body)
        else:
            raise RuleError(
                f"cron 第 {field_idx} 段（{label}）写法不对：{part}"
                "（只能用数字、*、-、/ 和逗号）"
            )
        if start < lo or end > hi:
            hint = "（星期 0 和 7 都表示周日）" if sunday else ""
            raise RuleError(
                f"cron 第 {field_idx} 段（{label}）超出范围：{part}，"
                f"应该在 {lo}–{hi} 之间{hint}"
            )
        for v in range(start, end + 1, step):
            values.add(0 if (sunday and v == 7) else v)
    if not values:
        raise RuleError(f"cron 第 {field_idx} 段（{label}）没有可用的值：{raw}")
    return values


class Rule:
    """解析后的触发规则：定时（每天/每周/工作日/每小时）或间隔（每 N 分钟）。"""

    def __init__(
        self,
        raw: str,
        *,
        kind: str,
        minutes: set[int] | None = None,
        hours: set[int] | None = None,
        days: set[int] | None = None,
        months: set[int] | None = None,
        weekdays: set[int] | None = None,
        interval: int = 0,
    ) -> None:
        self.raw = raw
        self.kind = kind
        self.minutes = minutes or set()
        self.hours = hours or set()
        self.days = days or set()
        self.months = months or set()
        self.weekdays = weekdays or set()
        self.interval = int(interval)
        self.days_wildcard = len(self.days) == 31
        self.weekdays_wildcard = len(self.weekdays) == 7

    @property
    def is_interval(self) -> bool:
        return self.kind == "interval"

    def _day_matches(self, dt: datetime) -> bool:
        dom_ok = dt.day in self.days
        cron_dow = (dt.weekday() + 1) % 7  # Python 周一=0 → cron 周一=1，周日=0
        dow_ok = cron_dow in self.weekdays
        if self.days_wildcard and self.weekdays_wildcard:
            return True
        if self.days_wildcard:
            return dow_ok
        if self.weekdays_wildcard:
            return dom_ok
        # 标准 cron：日和星期都限制时，满足任意一个即可
        return dom_ok or dow_ok

    def matches(self, dt: datetime) -> bool:
        """某个时刻（忽略秒）是否命中规则。"""
        if self.is_interval:
            epoch_min = int(dt.timestamp() // 60)
            return epoch_min % self.interval == 0
        return (
            dt.minute in self.minutes
            and dt.hour in self.hours
            and dt.month in self.months
            and self._day_matches(dt)
        )

    def next_after(self, dt: datetime) -> datetime:
        """严格晚于 dt 的下一次触发时间（本地时间、秒为 0）。"""
        if self.is_interval:
            cur_min = int(dt.timestamp() // 60)
            rem = cur_min % self.interval
            add = self.interval - rem if rem else self.interval
            return datetime.fromtimestamp((cur_min + add) * 60)

        candidate = (dt.replace(second=0, microsecond=0) + timedelta(minutes=1))
        # 按天/小时跳跃，避免无解规则逐分钟空转太久
        steps = 0
        while steps < 200_000:
            steps += 1
            if candidate.month not in self.months:
                if candidate.month == 12:
                    candidate = candidate.replace(
                        year=candidate.year + 1, month=1, day=1,
                        hour=0, minute=0, second=0, microsecond=0,
                    )
                else:
                    candidate = candidate.replace(
                        month=candidate.month + 1, day=1,
                        hour=0, minute=0, second=0, microsecond=0,
                    )
                continue
            if not self._day_matches(candidate):
                candidate = (candidate + timedelta(days=1)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                continue
            if candidate.hour not in self.hours:
                candidate = (candidate + timedelta(hours=1)).replace(
                    minute=0, second=0, microsecond=0
                )
                continue
            if candidate.minute not in self.minutes:
                candidate = (candidate + timedelta(minutes=1)).replace(
                    second=0, microsecond=0
                )
                continue
            return candidate
        raise RuleError(f"规则永远不会触发：{self.raw}")


def _parse_cron(text: str) -> Rule:
    parts = text.split()
    if len(parts) != 5:
        raise RuleError(f"cron 规则要正好 5 段（分 时 日 月 周）：{text}")
    mins = _parse_cron_field(parts[0], 0, 59, 1)
    hours = _parse_cron_field(parts[1], 0, 23, 2)
    days = _parse_cron_field(parts[2], 1, 31, 3)
    months = _parse_cron_field(parts[3], 1, 12, 4)
    weekdays = _parse_cron_field(parts[4], 0, 7, 5, sunday=True)
    rule = Rule(
        text, kind="cron", minutes=mins, hours=hours,
        days=days, months=months, weekdays=weekdays,
    )
    # 常见无解日期（例如 2 月 31 日）提前报错
    if rule.weekdays_wildcard and not any(
        day <= _MAX_MONTH_DAYS[month] for month in months for day in days
    ):
        raise RuleError(f"规则永远不会触发：{text}（没有这个日期）")
    return rule


def _parse_clock(text: str, context: str) -> tuple[int, int]:
    raw = (text or "").strip()
    m = re.fullmatch(r"(\d{1,2})\s*[:：]\s*(\d{1,2})", raw)
    if not m:
        shown = raw if raw else "（空）"
        raise RuleError(f"{context}的时间写法不对：{shown}（要像 09:30）")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not 0 <= hour <= 23:
        raise RuleError(f"{context}的小时不对：{hour}（应该在 0–23 之间）")
    if not 0 <= minute <= 59:
        raise RuleError(f"{context}的分钟不对：{minute}（应该在 0–59 之间）")
    return hour, minute


def _clock_to_cron(hour: int, minute: int, dom: str, dow: str) -> Rule:
    text = f"{minute} {hour} {dom} * {dow}"
    rule = _parse_cron(text)
    rule.raw = text
    return rule


def parse_rule(rule_text) -> Rule:
    """解析中文规则或 5 段 cron；失败抛 RuleError（中文）。"""
    if not isinstance(rule_text, str):
        raise RuleError("触发规则必须是字符串")
    raw = rule_text.strip()
    if not raw:
        raise RuleError("触发规则不能为空")
    norm = re.sub(r"\s+", " ", raw)

    # 中文规则：每天 09:30 / 每周一 08:00 / 工作日 09:00 / 每 15 分钟 / 每小时
    m = re.fullmatch(r"(?:每天|每日)\s*(.*)", norm)
    if m:
        hour, minute = _parse_clock(m.group(1) or "", "每天")
        rule = _clock_to_cron(hour, minute, "*", "*")
        rule.raw = raw
        return rule

    m = re.fullmatch(r"每周\s*([一二三四五六日天0-7])\s*(.*)", norm)
    if m:
        dow = _WEEKDAY_CN.get(m.group(1))
        if dow is None:
            raise RuleError(f"星期写法不对：{m.group(1)}（只支持一到日）")
        hour, minute = _parse_clock(m.group(2) or "", "每周")
        rule = _clock_to_cron(hour, minute, "*", str(dow))
        rule.raw = raw
        return rule

    m = re.fullmatch(r"工作日\s*(.*)", norm)
    if m:
        hour, minute = _parse_clock(m.group(1) or "", "工作日")
        rule = _clock_to_cron(hour, minute, "*", "1-5")
        rule.raw = raw
        return rule

    m = re.fullmatch(r"每\s*(\d+)\s*分钟", norm)
    if m:
        n = int(m.group(1))
        if n <= 0 or n > 1440:
            raise RuleError(f"「每 N 分钟」的 N 要在 1–1440 之间：{raw}")
        return Rule(raw, kind="interval", interval=n)

    if norm == "每小时":
        rule = _parse_cron("0 * * * *")
        rule.raw = raw
        return rule

    # 标准 5 段 cron
    if len(norm.split(" ")) == 5:
        rule = _parse_cron(norm)
        rule.raw = raw
        return rule

    raise RuleError(
        f"看不懂的触发规则：{raw}（支持：每天 09:30、每周一 08:00、"
        "每 15 分钟、每小时、工作日 09:00，或 5 段 cron：分 时 日 月 周）"
    )


def next_runs(rule, after: datetime | None = None, count: int = 5) -> list[datetime]:
    """给规则和起始时间，返回接下来 count 次运行时间（datetime 列表）。"""
    parsed = parse_rule(rule) if isinstance(rule, str) else rule
    cur = after if after is not None else datetime.now()
    if isinstance(cur, (int, float)):
        cur = datetime.fromtimestamp(cur)
    n = max(1, int(count))
    out: list[datetime] = []
    for _ in range(n):
        nxt = parsed.next_after(cur)
        out.append(nxt)
        cur = nxt
    return out


def format_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M")


def format_ts(ts_ms) -> str:
    if not ts_ms:
        return ""
    try:
        return format_dt(datetime.fromtimestamp(int(ts_ms) / 1000.0))
    except (ValueError, OSError, OverflowError):
        return ""


def next_run_ms(rule, after: datetime | None = None) -> int:
    parsed = parse_rule(rule) if isinstance(rule, str) else rule
    cur = after if after is not None else datetime.now()
    return int(parsed.next_after(cur).timestamp() * 1000)


# ---------------------------------------------------------------------------
# 任务记录（automation_jobs）与运行历史（automation_runs）
# ---------------------------------------------------------------------------


def _bool_to_int(value) -> int:
    if isinstance(value, str):
        return 1 if value.strip().lower() in ("1", "true", "yes", "on", "是") else 0
    return 1 if value else 0


def _parse_event_config(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_extensions(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [x.strip() for x in re.split(r"[,，;；\s]+", value) if x.strip()]
    elif isinstance(value, (list, tuple)):
        items = [str(x).strip() for x in value if str(x).strip()]
    else:
        return []
    out = []
    for item in items:
        ext = item.lower()
        if not ext.startswith("."):
            ext = "." + ext
        if ext not in out:
            out.append(ext)
    return out


def _normalize_event_config(config: dict | None) -> dict:
    cfg = dict(config or {})
    if "extensions" in cfg:
        cfg["extensions"] = _normalize_extensions(cfg.get("extensions"))
    if "dir" in cfg and cfg.get("dir") is not None:
        cfg["dir"] = str(cfg.get("dir") or "").strip()
    if "debounce_seconds" in cfg and cfg.get("debounce_seconds") is not None:
        try:
            cfg["debounce_seconds"] = max(0.0, float(cfg.get("debounce_seconds")))
        except (TypeError, ValueError):
            cfg["debounce_seconds"] = FILE_DEBOUNCE_SECONDS
    return cfg


def _parse_job_row(row) -> dict:
    d = dict(row)
    d["enabled"] = bool(d.get("enabled"))
    d["use_memory"] = bool(d.get("use_memory"))
    cfg = _normalize_event_config(_parse_event_config(d.get("event_config")))
    d["event_config"] = cfg
    d["watch_dir"] = str(cfg.get("dir") or d.get("project_dir") or "")
    d["extensions"] = list(cfg.get("extensions") or [])
    try:
        d["debounce_seconds"] = float(cfg.get("debounce_seconds", FILE_DEBOUNCE_SECONDS))
    except (TypeError, ValueError):
        d["debounce_seconds"] = FILE_DEBOUNCE_SECONDS
    return d


def public_job(job: dict) -> dict:
    d = dict(job)
    d["status_label"] = RUN_STATUS_LABELS.get(d.get("last_status") or "", d.get("last_status") or "")
    d["trigger_label"] = RUN_TRIGGER_LABELS.get(
        d.get("event_type") if d.get("trigger_type") == "event" and d.get("event_type")
        else d.get("trigger_type") or "", d.get("trigger_type") or ""
    )
    d["next_run_text"] = format_ts(d.get("next_run_at"))
    d["last_run_text"] = format_ts(d.get("last_run_at"))
    return d


def public_run(run: dict) -> dict:
    d = dict(run)
    d["status_label"] = RUN_STATUS_LABELS.get(
        d.get("status") or "", d.get("status") or ""
    )
    d["trigger_label"] = RUN_TRIGGER_LABELS.get(
        d.get("trigger") or "", d.get("trigger") or ""
    )
    d["started_text"] = format_ts(d.get("started_at"))
    d["finished_text"] = format_ts(d.get("finished_at"))
    return d


def create_job(
    conn,
    *,
    name: str,
    prompt: str,
    project_dir: str = "",
    cli: str = "claude",
    voice_level: str = "normal",
    mode: str = "readonly",
    trigger_type: str = "schedule",
    event_type: str = "",
    rule: str = "",
    event_config: dict | None = None,
    hook_token: str = "",
    use_memory: bool = True,
    enabled: bool = True,
    next_run_at: int | None = None,
    now_dt: datetime | None = None,
    job_id: str | None = None,
) -> str:
    """新建自动化任务，返回 id。"""
    name = str(name or "").strip()
    if not name:
        raise AutomationError("任务名称不能为空")
    prompt = str(prompt or "").strip()
    if not prompt:
        raise AutomationError("提示词不能为空")
    trigger_type = str(trigger_type or "schedule").strip().lower()
    if trigger_type == "webhook":
        trigger_type, event_type = "event", "webhook"
    if trigger_type not in TRIGGER_TYPES:
        raise AutomationError(f"不支持的触发方式：{trigger_type}（只支持 schedule 或 event）")
    event_type = str(event_type or "").strip().lower()
    if trigger_type == "event":
        if event_type not in EVENT_TYPES:
            raise AutomationError(
                f"不支持的事件类型：{event_type or '（空）'}（支持：file_change、task_done、task_failed、webhook）"
            )
    else:
        if not rule:
            raise AutomationError("定时任务需要填写触发规则")
        parse_rule(rule)
        event_type = ""
    try:
        level = voice.normalize_level(voice_level, strict=True)
    except ValueError as exc:
        raise AutomationError(str(exc)) from exc
    try:
        mode_key = executor.normalize_mode(mode)
    except ValueError as exc:
        raise AutomationError(str(exc)) from exc
    cli = str(cli or "claude").strip() or "claude"
    project_dir = str(project_dir or "").strip()
    cfg = _normalize_event_config(event_config)
    if trigger_type == "event" and event_type == "file_change":
        if not (cfg.get("dir") or project_dir):
            raise AutomationError("目录变动触发需要填写监控目录或项目目录")
    token = str(hook_token or "").strip()
    if trigger_type == "event" and event_type == "webhook" and not token:
        token = secrets.token_urlsafe(18)
    now = now_dt if now_dt is not None else datetime.now()
    if next_run_at is None and trigger_type == "schedule":
        next_run_at = next_run_ms(parse_rule(rule), now)
    jid = job_id or db.new_id("job_")
    ts = db.now_ms()
    with conn:
        conn.execute(
            "INSERT INTO automation_jobs"
            "(id, name, project_dir, prompt, cli, voice_level, mode, trigger_type,"
            " event_type, rule, event_config, hook_token, use_memory, enabled,"
            " last_run_at, next_run_at, last_status, last_result, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                jid, name, project_dir, prompt, cli, level, mode_key,
                trigger_type, event_type, str(rule or "").strip(),
                json.dumps(cfg, ensure_ascii=False), token,
                _bool_to_int(use_memory), _bool_to_int(enabled),
                None, next_run_at, "", "", ts, ts,
            ),
        )
    return jid


def get_job(conn, job_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM automation_jobs WHERE id=?", (str(job_id or ""),)
    ).fetchone()
    return _parse_job_row(row) if row else None


def list_jobs(conn, *, enabled_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM automation_jobs"
    if enabled_only:
        sql += " WHERE enabled=1"
    sql += " ORDER BY created_at DESC, rowid DESC"
    return [_parse_job_row(r) for r in conn.execute(sql)]


_JOB_UPDATABLE = {
    "name", "project_dir", "prompt", "cli", "voice_level", "mode",
    "trigger_type", "event_type", "rule", "event_config", "hook_token",
    "use_memory", "enabled", "last_run_at", "next_run_at",
    "last_status", "last_result",
}


def update_job(conn, job_id: str, **fields) -> bool:
    """改任务字段；字段校验为中文报错。"""
    now_dt = fields.pop("now_dt", None)
    bad = set(fields) - _JOB_UPDATABLE
    if bad:
        raise AutomationError(f"自动化任务没有这些字段：{', '.join(sorted(bad))}")
    if not fields:
        return False
    if "name" in fields:
        fields["name"] = str(fields["name"] or "").strip()
        if not fields["name"]:
            raise AutomationError("任务名称不能为空")
    if "prompt" in fields:
        fields["prompt"] = str(fields["prompt"] or "").strip()
        if not fields["prompt"]:
            raise AutomationError("提示词不能为空")
    if "voice_level" in fields:
        try:
            fields["voice_level"] = voice.normalize_level(fields["voice_level"], strict=True)
        except ValueError as exc:
            raise AutomationError(str(exc)) from exc
    if "mode" in fields:
        try:
            fields["mode"] = executor.normalize_mode(fields["mode"])
        except ValueError as exc:
            raise AutomationError(str(exc)) from exc
    if "trigger_type" in fields:
        tt = str(fields["trigger_type"] or "").strip().lower()
        if tt == "webhook":
            fields["trigger_type"] = "event"
            fields.setdefault("event_type", "webhook")
        elif tt not in TRIGGER_TYPES:
            raise AutomationError(f"不支持的触发方式：{tt}")
        else:
            fields["trigger_type"] = tt
    if "event_type" in fields:
        et = str(fields["event_type"] or "").strip().lower()
        if et and et not in EVENT_TYPES:
            raise AutomationError(f"不支持的事件类型：{et}")
        fields["event_type"] = et
    if "rule" in fields:
        fields["rule"] = str(fields["rule"] or "").strip()
        if fields["rule"]:
            parse_rule(fields["rule"])
    if "event_config" in fields:
        fields["event_config"] = json.dumps(
            _normalize_event_config(fields["event_config"]), ensure_ascii=False
        )
    for key in ("enabled", "use_memory"):
        if key in fields:
            fields[key] = _bool_to_int(fields[key])
    # 改了规则时重算下次运行时间（除非调用方明确传了 next_run_at）
    if "rule" in fields and "next_run_at" not in fields:
        existing = get_job(conn, job_id)
        trigger = fields.get("trigger_type") or (existing or {}).get("trigger_type") or "schedule"
        if trigger == "schedule":
            if not fields["rule"]:
                raise AutomationError("定时任务需要填写触发规则")
            now = now_dt if now_dt is not None else datetime.now()
            fields["next_run_at"] = next_run_ms(parse_rule(fields["rule"]), now)
    fields["updated_at"] = db.now_ms()
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        cur = conn.execute(
            f"UPDATE automation_jobs SET {cols} WHERE id=?",
            (*fields.values(), str(job_id or "")),
        )
    return cur.rowcount > 0


def delete_job(conn, job_id: str) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM automation_jobs WHERE id=?", (str(job_id or ""),))
    return cur.rowcount > 0


def toggle_job(conn, job_id: str, enabled: bool, *, now_dt: datetime | None = None) -> dict | None:
    job = get_job(conn, job_id)
    if not job:
        return None
    fields: dict = {"enabled": bool(enabled)}
    if enabled and job["trigger_type"] == "schedule":
        if job.get("rule"):
            now = now_dt if now_dt is not None else datetime.now()
            fields["next_run_at"] = next_run_ms(parse_rule(job["rule"]), now)
    update_job(conn, job_id, **fields)
    return get_job(conn, job_id)


def add_run(
    conn,
    job_id: str,
    *,
    trigger: str = "",
    status: str = "running",
    scheduled_for: int | None = None,
    event_key: str = "",
    task_id: str = "",
    session_id: str = "",
    result: str = "",
    error: str = "",
    started_at: int | None = None,
    finished_at: int | None = None,
    run_id: str | None = None,
) -> str:
    rid = run_id or db.new_id("ar_")
    ts = started_at if started_at is not None else db.now_ms()
    with conn:
        conn.execute(
            "INSERT INTO automation_runs"
            "(id, job_id, task_id, session_id, trigger, status, scheduled_for,"
            " event_key, result, error, started_at, finished_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid, str(job_id or ""), task_id, session_id, trigger, status,
                scheduled_for, event_key, result, error, ts, finished_at,
            ),
        )
    return rid


_RUN_UPDATABLE = {
    "task_id", "session_id", "trigger", "status", "scheduled_for",
    "event_key", "result", "error", "started_at", "finished_at",
}


def update_run(conn, run_id: str, **fields) -> bool:
    bad = set(fields) - _RUN_UPDATABLE
    if bad:
        raise AutomationError(f"运行记录没有这些字段：{', '.join(sorted(bad))}")
    if not fields:
        return False
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        cur = conn.execute(
            f"UPDATE automation_runs SET {cols} WHERE id=?",
            (*fields.values(), str(run_id or "")),
        )
    return cur.rowcount > 0


def get_run(conn, run_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM automation_runs WHERE id=?", (str(run_id or ""),)
    ).fetchone()
    return dict(row) if row else None


def list_runs(conn, job_id: str | None = None, limit: int = 100) -> list[dict]:
    lim = max(1, min(int(limit or 100), 500))
    if job_id:
        rows = conn.execute(
            "SELECT * FROM automation_runs WHERE job_id=?"
            " ORDER BY started_at DESC, rowid DESC LIMIT ?",
            (str(job_id), lim),
        )
    else:
        rows = conn.execute(
            "SELECT * FROM automation_runs ORDER BY started_at DESC, rowid DESC LIMIT ?",
            (lim,),
        )
    return [dict(r) for r in rows]


def has_scheduled_run(conn, job_id: str, scheduled_for: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM automation_runs WHERE job_id=? AND scheduled_for=? LIMIT 1",
        (str(job_id), int(scheduled_for)),
    ).fetchone()
    return row is not None


def has_event_key(conn, job_id: str, event_key: str) -> bool:
    if not event_key:
        return False
    row = conn.execute(
        "SELECT 1 FROM automation_runs WHERE job_id=? AND event_key=? LIMIT 1",
        (str(job_id), str(event_key)),
    ).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# 任务模板（automation_templates）
# ---------------------------------------------------------------------------


def _parse_template_row(row) -> dict:
    d = dict(row)
    d["use_memory"] = bool(d.get("use_memory"))
    d["enabled"] = bool(d.get("enabled"))
    return d


def public_template(tpl: dict) -> dict:
    d = dict(tpl)
    d["voice_level_name"] = voice.level_name(d.get("voice_level"))
    return d


def list_templates(conn, *, enabled_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM automation_templates"
    if enabled_only:
        sql += " WHERE enabled=1"
    sql += " ORDER BY created_at ASC, rowid ASC"
    return [_parse_template_row(r) for r in conn.execute(sql)]


def get_template(conn, template_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM automation_templates WHERE id=?", (str(template_id or ""),)
    ).fetchone()
    return _parse_template_row(row) if row else None


def create_template(
    conn,
    *,
    name: str,
    description: str = "",
    project_dir: str = "",
    prompt: str = "",
    cli: str = "claude",
    voice_level: str = "normal",
    mode: str = "readonly",
    use_memory: bool = True,
    enabled: bool = True,
    template_id: str | None = None,
) -> str:
    name = str(name or "").strip()
    if not name:
        raise AutomationError("模板名称不能为空")
    prompt = str(prompt or "").strip()
    if not prompt:
        raise AutomationError("模板提示词不能为空")
    try:
        level = voice.normalize_level(voice_level, strict=True)
    except ValueError as exc:
        raise AutomationError(str(exc)) from exc
    try:
        mode_key = executor.normalize_mode(mode)
    except ValueError as exc:
        raise AutomationError(str(exc)) from exc
    cli = str(cli or "claude").strip() or "claude"
    tid = template_id or db.new_id("tpl_")
    ts = db.now_ms()
    with conn:
        conn.execute(
            "INSERT INTO automation_templates"
            "(id, name, description, project_dir, prompt, cli, voice_level, mode,"
            " use_memory, enabled, run_count, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                tid, name, str(description or "").strip(), str(project_dir or "").strip(),
                prompt, cli, level, mode_key, _bool_to_int(use_memory),
                _bool_to_int(enabled), 0, ts, ts,
            ),
        )
    return tid


_TEMPLATE_UPDATABLE = {
    "name", "description", "project_dir", "prompt", "cli", "voice_level",
    "mode", "use_memory", "enabled", "run_count",
}


def update_template(conn, template_id: str, **fields) -> bool:
    bad = set(fields) - _TEMPLATE_UPDATABLE
    if bad:
        raise AutomationError(f"模板没有这些字段：{', '.join(sorted(bad))}")
    if not fields:
        return False
    if "name" in fields:
        fields["name"] = str(fields["name"] or "").strip()
        if not fields["name"]:
            raise AutomationError("模板名称不能为空")
    if "prompt" in fields:
        fields["prompt"] = str(fields["prompt"] or "").strip()
        if not fields["prompt"]:
            raise AutomationError("模板提示词不能为空")
    if "voice_level" in fields:
        try:
            fields["voice_level"] = voice.normalize_level(fields["voice_level"], strict=True)
        except ValueError as exc:
            raise AutomationError(str(exc)) from exc
    if "mode" in fields:
        try:
            fields["mode"] = executor.normalize_mode(fields["mode"])
        except ValueError as exc:
            raise AutomationError(str(exc)) from exc
    for key in ("use_memory", "enabled"):
        if key in fields:
            fields[key] = _bool_to_int(fields[key])
    fields["updated_at"] = db.now_ms()
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        cur = conn.execute(
            f"UPDATE automation_templates SET {cols} WHERE id=?",
            (*fields.values(), str(template_id or "")),
        )
    return cur.rowcount > 0


def delete_template(conn, template_id: str) -> bool:
    with conn:
        cur = conn.execute(
            "DELETE FROM automation_templates WHERE id=?", (str(template_id or ""),)
        )
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# 智能体记忆文件：全局 + 每个项目一份
# ---------------------------------------------------------------------------


def _norm_project_dir(project_dir: str) -> str:
    raw = str(project_dir or "").strip()
    if not raw:
        return ""
    return os.path.normcase(os.path.normpath(os.path.abspath(os.path.expanduser(raw))))


def project_hash(project_dir: str) -> str:
    norm = _norm_project_dir(project_dir)
    if not norm:
        raise AutomationError("项目记忆需要先填项目目录")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def memory_file_path(scope: str, project_dir: str = "") -> Path:
    scope = str(scope or "global").strip().lower()
    if scope == "global":
        return cfgmod.app_dir() / "memory.md"
    if scope == "project":
        return cfgmod.app_dir() / "projects" / project_hash(project_dir) / "memory.md"
    raise AutomationError("记忆范围只能是 global（全局）或 project（项目）")


def read_memory_text(scope: str, project_dir: str = "") -> str:
    path = memory_file_path(scope, project_dir)
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def describe_age(updated_at_ms: int | None, now_ms: int | None = None) -> str:
    """把更新时间说成「多久前」。"""
    if not updated_at_ms:
        return "还没保存过"
    now = now_ms if now_ms is not None else db.now_ms()
    diff = max(0, int(now) - int(updated_at_ms))
    if diff < 60_000:
        return "刚刚更新"
    if diff < 3_600_000:
        return f"{diff // 60_000} 分钟前更新"
    if diff < 86_400_000:
        return f"{diff // 3_600_000} 小时前更新"
    return f"{diff // 86_400_000} 天前更新"


def memory_info(scope: str, project_dir: str = "") -> dict:
    path = memory_file_path(scope, project_dir)
    text = ""
    updated_at = 0
    exists = path.is_file()
    if exists:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            updated_at = int(path.stat().st_mtime * 1000)
        except OSError:
            exists = False
            text = ""
            updated_at = 0
    return {
        "scope": str(scope or "global").strip().lower(),
        "project_dir": str(project_dir or "").strip(),
        "text": text,
        "exists": exists,
        "updated_at": updated_at,
        "updated_text": describe_age(updated_at) if exists else "还没保存过",
        "limit": MEMORY_MAX_CHARS,
    }


def save_memory(scope: str, project_dir: str = "", text: str = "") -> dict:
    """保存记忆文件；内容为空就清空（删掉文件）。"""
    path = memory_file_path(scope, project_dir)
    content = "" if text is None else str(text)
    if not content.strip():
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise AutomationError(f"清空记忆文件失败：{exc}") from exc
        return memory_info(scope, project_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        raise AutomationError(f"保存记忆文件失败：{exc}") from exc
    return memory_info(scope, project_dir)


def clear_memory(scope: str, project_dir: str = "") -> dict:
    return save_memory(scope, project_dir, "")


def memory_prompt_block(
    project_dir: str = "", max_chars: int = MEMORY_MAX_CHARS
) -> str:
    """把全局和项目记忆拼成一小段（总正文最多 max_chars 字）；没有记忆返回空串。"""
    global_text = read_memory_text("global").strip()
    project_text = ""
    if str(project_dir or "").strip():
        project_text = read_memory_text("project", project_dir).strip()
    if not global_text and not project_text:
        return ""
    budget = max(0, int(max_chars))
    parts: list[str] = []
    for label, text in (("【长期约定】", global_text), ("【项目记忆】", project_text)):
        if not text or budget <= 0:
            continue
        prefix = label + "\n"
        avail = budget - len(prefix)
        if avail <= 0:
            continue
        chunk = prefix + text[:avail]
        parts.append(chunk)
        budget -= len(chunk)
    if not parts:
        return ""
    return "【项目记忆 / 长期约定】\n" + "\n".join(parts)


def build_task_prompt(
    prompt: str, project_dir: str = "", *, enabled: bool = True, max_chars: int = MEMORY_MAX_CHARS
) -> str:
    """按开关把记忆文件内容拼在任务提示词前面。"""
    text = "" if prompt is None else str(prompt)
    if not enabled:
        return text
    block = memory_prompt_block(project_dir, max_chars=max_chars)
    if not block:
        return text
    return block + "\n\n" + text


# ---------------------------------------------------------------------------
# 任务派发（复用现有任务系统：会话 + 聊天消息 + 任务列表 + 执行器）
# ---------------------------------------------------------------------------


def _dispatch_flow(
    db_path,
    prompt: str,
    *,
    title: str,
    project_dir: str,
    cli: str,
    voice_level: str,
    mode: str,
    meta: dict,
    extra_on_finish=None,
) -> dict:
    """走与网页发消息同一条路：建会话 → 用户消息 → 任务 → 占位回复 → 起 CLI。"""
    from . import web  # 延迟导入，避免与 web 循环依赖

    conn = db.connect(db_path)
    try:
        sid = db.create_session(conn, title)
    finally:
        conn.close()
    result = web.post_chat_message_flow(
        db_path,
        sid,
        prompt,
        cli=cli,
        mode=mode or executor.MODE_READONLY,
        workdir=project_dir or "",
        task_meta=meta,
        extra_on_finish=extra_on_finish,
    )
    return {
        "session_id": sid,
        "task_id": result.get("task_id") or "",
        "assistant_message_id": result.get("assistant_message_id") or "",
    }


def _run_finalizer(db_path, run_id: str, job_id: str):
    def _finish(task: dict) -> None:
        status = "success" if task.get("status") == "done" else "failed"
        answer = (task.get("final_answer") or "").strip()
        error = (task.get("error") or "").strip()
        if status == "success":
            summary = answer or "完成"
        else:
            summary = error or answer or executor.status_label(task.get("status") or "")
        conn = db.connect(db_path)
        try:
            update_run(
                conn,
                run_id,
                status=status,
                finished_at=db.now_ms(),
                result=summary[:4000],
                error=error[:1000] if status == "failed" else "",
            )
            if job_id:
                update_job(
                    conn,
                    job_id,
                    last_status=status,
                    last_result=summary[:500],
                )
        except Exception:
            pass
        finally:
            conn.close()
    return _finish


def run_job(
    db_path,
    job_id: str,
    *,
    trigger: str = "manual",
    scheduled_for: int | None = None,
    event_key: str = "",
) -> dict:
    """立即派发一次（不碰下次定时时间）。返回 {run_id, task_id, session_id, error}。"""
    conn = db.connect(db_path)
    try:
        job = get_job(conn, job_id)
        if not job:
            raise AutomationError("自动化任务不存在")
        started = db.now_ms()
        run_id = add_run(
            conn,
            job_id,
            trigger=trigger,
            status="running",
            scheduled_for=scheduled_for,
            event_key=event_key,
            started_at=started,
        )
        update_job(
            conn,
            job_id,
            last_run_at=started,
            last_status="running",
            last_result="运行中…",
        )
    finally:
        conn.close()

    effective_prompt = build_task_prompt(
        job["prompt"], job.get("project_dir") or "", enabled=job.get("use_memory", True)
    )
    meta = {
        "automation_job_id": job_id,
        "automation_run_id": run_id,
        "voice_level": job.get("voice_level") or "normal",
        "use_memory": bool(job.get("use_memory")),
        "automation_trigger": trigger,
    }
    try:
        info = _dispatch_flow(
            db_path,
            effective_prompt,
            title="自动化 · " + (job.get("name") or "定时任务"),
            project_dir=job.get("project_dir") or "",
            cli=job.get("cli") or "claude",
            voice_level=job.get("voice_level") or "normal",
            mode=job.get("mode") or executor.MODE_READONLY,
            meta=meta,
            extra_on_finish=_run_finalizer(db_path, run_id, job_id),
        )
    except Exception as exc:
        message = str(exc) or "派发任务失败"
        conn = db.connect(db_path)
        try:
            update_run(
                conn,
                run_id,
                status="failed",
                finished_at=db.now_ms(),
                error=message[:1000],
                result=message[:4000],
            )
            update_job(conn, job_id, last_status="failed", last_result=("派发失败：" + message)[:500])
        finally:
            conn.close()
        return {"run_id": run_id, "task_id": "", "session_id": "", "error": message}

    conn = db.connect(db_path)
    try:
        update_run(
            conn,
            run_id,
            task_id=info["task_id"],
            session_id=info["session_id"],
        )
    finally:
        conn.close()
    return {
        "run_id": run_id,
        "task_id": info["task_id"],
        "session_id": info["session_id"],
        "error": "",
    }


def run_template(
    db_path,
    template_id: str,
    *,
    project_dir: str | None = None,
    cli: str | None = None,
    voice_level: str | None = None,
) -> dict:
    """从模板一键起任务，并给模板运行次数 +1。"""
    conn = db.connect(db_path)
    try:
        tpl = get_template(conn, template_id)
        if not tpl:
            raise AutomationError("模板不存在")
        if not tpl.get("enabled"):
            raise AutomationError("模板已停用")
    finally:
        conn.close()
    use_dir = (tpl.get("project_dir") or "") if project_dir is None else str(project_dir or "").strip()
    use_cli = (tpl.get("cli") or "claude") if not cli else str(cli).strip() or "claude"
    level = tpl.get("voice_level") or "normal"
    if voice_level:
        try:
            level = voice.normalize_level(voice_level, strict=True)
        except ValueError as exc:
            raise AutomationError(str(exc)) from exc
    effective_prompt = build_task_prompt(
        tpl["prompt"], use_dir, enabled=tpl.get("use_memory", True)
    )
    meta = {
        "automation_template_id": template_id,
        "voice_level": level,
        "use_memory": bool(tpl.get("use_memory")),
        "automation_trigger": "template",
    }
    try:
        info = _dispatch_flow(
            db_path,
            effective_prompt,
            title="模板 · " + (tpl.get("name") or "任务模板"),
            project_dir=use_dir,
            cli=use_cli,
            voice_level=level,
            mode=tpl.get("mode") or executor.MODE_READONLY,
            meta=meta,
        )
    except Exception as exc:
        raise AutomationError(f"从模板起任务失败：{exc}") from exc
    conn = db.connect(db_path)
    try:
        update_template(conn, template_id, run_count=int(tpl.get("run_count") or 0) + 1)
        updated = get_template(conn, template_id)
    finally:
        conn.close()
    return {
        "template_id": template_id,
        "task_id": info["task_id"],
        "session_id": info["session_id"],
        "run_count": int((updated or {}).get("run_count") or 0),
    }


# ---------------------------------------------------------------------------
# 事件触发：任务完成 / 失败 / webhook
# ---------------------------------------------------------------------------


def on_task_finished(db_path, task: dict | None) -> list[dict]:
    """任务结束时调用：触发匹配的任务完成 / 失败事件规则（可按项目或全局）。"""
    if not isinstance(task, dict):
        return []
    status = task.get("status") or ""
    if status == "done":
        event = "task_done"
    elif status == "failed":
        event = "task_failed"
    else:
        return []
    task_id = task.get("id") or ""
    task_meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
    source_job = str(task_meta.get("automation_job_id") or "")
    task_dirs = set()
    for key in ("base_dir", "workdir"):
        norm = _norm_project_dir(task.get(key) or "")
        if norm:
            task_dirs.add(norm)
    conn = db.connect(db_path)
    try:
        candidates: list[str] = []
        for job in list_jobs(conn, enabled_only=True):
            if job.get("trigger_type") != "event" or job.get("event_type") != event:
                continue
            if source_job and job.get("id") == source_job:
                continue  # 防止自动化任务自己触发自己无限循环
            job_dir = _norm_project_dir(job.get("project_dir") or "")
            if job_dir and job_dir not in task_dirs:
                continue
            if has_event_key(conn, job["id"], f"task:{task_id}:{event}"):
                continue
            candidates.append(job["id"])
    finally:
        conn.close()
    triggered: list[dict] = []
    for job_id in candidates:
        res = run_job(
            db_path, job_id, trigger=event, event_key=f"task:{task_id}:{event}"
        )
        triggered.append({"job_id": job_id, **res})
    return triggered


def trigger_webhook(db_path, job_id: str, token: str | None) -> dict:
    """外部 webhook 触发：错 token 抛 WebhookError(401)。"""
    conn = db.connect(db_path)
    try:
        job = get_job(conn, job_id)
    finally:
        conn.close()
    if not job:
        raise WebhookError("自动化任务不存在", 404)
    if job.get("trigger_type") != "event" or job.get("event_type") != "webhook":
        raise WebhookError("这个自动化任务不是 webhook 触发", 400)
    expected = job.get("hook_token") or ""
    given = "" if token is None else str(token)
    if (
        not expected
        or not given
        or not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))
    ):
        raise WebhookError("webhook 令牌不对", 401)
    if not job.get("enabled"):
        raise WebhookError("自动化任务已停用", 400)
    res = run_job(db_path, job_id, trigger="webhook")
    if res.get("error"):
        raise WebhookError(f"触发失败：{res['error']}", 400)
    return {"ok": True, "job_id": job_id, **res}


# ---------------------------------------------------------------------------
# 调度器：每 15 秒 tick，注入时钟方便测试
# ---------------------------------------------------------------------------


def scan_directory_signature(directory: str, extensions: list[str] | None = None) -> dict:
    """扫描目录下文件（递归）的 mtime/大小快照，用来判断有没有变动。"""
    root = os.path.expanduser(str(directory or ""))
    exts = [e.lower() for e in (extensions or [])]
    snap: dict[str, tuple[int, int]] = {}
    if not root or not os.path.isdir(root):
        return snap
    for base, dirs, files in os.walk(root):
        # 跳过常见的版本库/缓存目录，减少无意义扫描
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "node_modules")]
        for name in files:
            lower = name.lower()
            if exts and not any(lower.endswith(ext) for ext in exts):
                continue
            full = os.path.join(base, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            rel = os.path.relpath(full, root)
            snap[rel] = (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
    return snap


class Scheduler:
    """后台调度器：定时任务 + 目录变动事件。

    - clock：返回当前本地时间的函数（默认 datetime.now），测试可注入。
    - tick(now=...)：手动跑一轮，now 可以是 datetime 或时间戳秒。
    """

    def __init__(
        self,
        db_path=None,
        *,
        clock: Callable[[], datetime] | None = None,
        tick_seconds: float = SCHEDULER_TICK_SECONDS,
    ) -> None:
        self.db_path = db_path
        self.clock = clock or datetime.now
        self.tick_seconds = float(tick_seconds)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._file_state: dict[str, dict] = {}

    def _now(self, now=None) -> datetime:
        if now is None:
            current = self.clock()
        else:
            current = now
        if isinstance(current, (int, float)):
            return datetime.fromtimestamp(current)
        if not isinstance(current, datetime):
            raise AutomationError("时钟必须返回 datetime 或时间戳秒")
        return current

    def start(self) -> None:
        with self._start_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="automation-scheduler", daemon=True
            )
            self._thread.start()

    def _run(self) -> None:
        # 先等一个 tick 周期再跑，避免服务刚起时同步阻塞启动流程
        while not self._stop.wait(self.tick_seconds):
            try:
                self.tick()
            except Exception:
                pass

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def tick(self, now=None) -> list[dict]:
        """跑一轮调度，返回本轮动作列表（测试断言用）。"""
        now_dt = self._now(now)
        now_ms = int(now_dt.timestamp() * 1000)
        actions: list[dict] = []
        conn = db.connect(self.db_path)
        try:
            jobs = list_jobs(conn)
            for job in jobs:
                if not job.get("enabled"):
                    continue
                if job.get("trigger_type") == "schedule":
                    act = self._tick_schedule(conn, job, now_dt, now_ms)
                    if act:
                        actions.append(act)
            for job in jobs:
                if not job.get("enabled"):
                    continue
                if job.get("trigger_type") == "event" and job.get("event_type") == "file_change":
                    act = self._tick_file_job(conn, job, now_dt)
                    if act:
                        actions.append(act)
        finally:
            conn.close()
        return actions

    def _advance_next(self, rule: Rule, now_dt: datetime) -> int:
        nxt = rule.next_after(now_dt)
        return int(nxt.timestamp() * 1000)

    def _tick_schedule(self, conn, job: dict, now_dt: datetime, now_ms: int):
        rule_text = job.get("rule") or ""
        try:
            rule = parse_rule(rule_text)
        except RuleError as exc:
            message = f"触发规则不对：{exc}"
            if job.get("last_status") != "failed" or job.get("last_result") != message:
                update_job(
                    conn, job["id"], last_status="failed",
                    last_result=message[:500], next_run_at=None,
                )
            return None
        next_at = job.get("next_run_at") or 0
        if not next_at:
            update_job(
                conn, job["id"],
                next_run_at=self._advance_next(rule, now_dt),
            )
            return None
        if int(next_at) > now_ms:
            return None

        minute_key = (int(next_at) // 60000) * 60000
        if now_ms - int(next_at) <= DUE_GRACE_MS:
            # 到点：同一分钟只跑一次
            if has_scheduled_run(conn, job["id"], minute_key):
                update_job(conn, job["id"], next_run_at=self._advance_next(rule, now_dt))
                return None
            res = run_job(
                self.db_path, job["id"], trigger="schedule", scheduled_for=minute_key
            )
            update_job(conn, job["id"], next_run_at=self._advance_next(rule, now_dt))
            return {
                "job_id": job["id"],
                "action": "ran",
                "run_id": res.get("run_id") or "",
                "task_id": res.get("task_id") or "",
                "error": res.get("error") or "",
            }

        # 服务没开着错过了：不补跑，只记一条「错过」
        if not has_scheduled_run(conn, job["id"], minute_key):
            planned = format_ts(next_at)
            message = f"错过 {planned} 的计划时间（服务当时没开着，不补跑）"
            started = now_ms
            add_run(
                conn,
                job["id"],
                trigger="schedule",
                status="missed",
                scheduled_for=minute_key,
                result=message,
                started_at=started,
                finished_at=started,
            )
            update_job(
                conn,
                job["id"],
                last_status="missed",
                last_result=message[:500],
            )
        update_job(conn, job["id"], next_run_at=self._advance_next(rule, now_dt))
        return {
            "job_id": job["id"],
            "action": "missed",
            "scheduled_for": next_at,
        }

    def _tick_file_job(self, conn, job: dict, now_dt: datetime):
        cfg = job.get("event_config") or {}
        watch_dir = str(cfg.get("dir") or job.get("project_dir") or "").strip()
        if not watch_dir:
            return None
        root = os.path.expanduser(watch_dir)
        if not os.path.isdir(root):
            return None
        exts = _normalize_extensions(cfg.get("extensions"))
        try:
            debounce = max(0.0, float(cfg.get("debounce_seconds", FILE_DEBOUNCE_SECONDS)))
        except (TypeError, ValueError):
            debounce = FILE_DEBOUNCE_SECONDS
        snap = scan_directory_signature(root, exts)
        now_ts = now_dt.timestamp()
        state = self._file_state.get(job["id"])
        if state is None or state.get("dir") != root:
            # 第一次扫描只建基线，不触发
            self._file_state[job["id"]] = {
                "dir": root,
                "snapshot": snap,
                "pending_since": None,
            }
            return None
        changed = False
        if snap != state.get("snapshot"):
            state["snapshot"] = snap
            state["pending_since"] = now_ts
            changed = True
        pending_since = state.get("pending_since")
        if pending_since is None:
            return None
        if changed and debounce > 0:
            return None
        if now_ts - pending_since < debounce:
            return None
        state["pending_since"] = None
        res = run_job(self.db_path, job["id"], trigger="file_change")
        return {
            "job_id": job["id"],
            "action": "ran",
            "run_id": res.get("run_id") or "",
            "task_id": res.get("task_id") or "",
            "error": res.get("error") or "",
        }


def on_task_finished_safe(db_path, task: dict | None) -> None:
    """执行器回调入口：任何异常都不影响任务收尾。"""
    try:
        on_task_finished(db_path, task)
    except Exception:
        pass

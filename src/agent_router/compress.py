"""T15 省 token 引擎：规则压缩器、原文回查、压缩代理垫片。

设计要点：
- 纯函数 `compress(text, kind="auto")` 返回 (压缩后文本, 元信息 dict)，好测试
- 六类规则：测试输出 / 日志命令输出 / JSON / CSV(TSV) / 长文本 / diff
- 元信息里的 token 是粗估：中文等全角字符 1 字≈1 token，其余字符 4 字≈1 token
- 原文存在 SQLite 的 compress_items 表（单条最大 2MB，最多留最近 5000 条）
- 垫片目录放在数据目录的 shims/ 下：bash/sh/zsh 的 Python 脚本（Windows 另有 .cmd 包装），
  CLI 子进程把 SHELL 和 PATH 指过去，shell 工具的输出就会先压短再进模型上下文
- 总开关（默认开）与按任务关闭都存配置；关掉时垫片直接透传原始输出
- 只用标准库
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

from . import config as cfgmod
from . import db

# 估算口径（写进每条 meta，界面和测试都按这个说明）
TOKEN_NOTE = "估算口径：中文等全角字符 1 字≈1 token，其余字符 4 字≈1 token"

# 长文本默认头尾各留 25%（合计保留一半）
DEFAULT_HEAD_RATIO = 0.25
DEFAULT_TAIL_RATIO = 0.25

# 单条原文最多 2MB（按 UTF-8 字节算），超过截断并注明
MAX_ORIGINAL_BYTES = 2 * 1024 * 1024
TRUNCATED_NOTE = "\n…（原文超过 2MB，已截断）…"

# 发给模型的提示词超过这个长度才压缩，避免把短提示拆坏
MODEL_PROMPT_THRESHOLD = 4000

# 各规则里保留的条数 / 行数
TEST_MAX_FAILURES = 20
JSON_SAMPLE_LIMIT = 2
JSON_SAMPLE_CHARS = 120
JSON_STRING_PREVIEW = 80
CSV_SAMPLE_ROWS = 5
CSV_CELL_LINE_CHARS = 300
LOG_HEAD_LINES = 40
LOG_TAIL_LINES = 20
LOG_LINE_LIMIT = 200
STACK_KEEP = 8

_KINDS = {"tests", "log", "json", "csv", "tsv", "long", "diff"}
_KIND_ALIASES = {
    "test": "tests",
    "tests": "tests",
    "test_output": "tests",
    "unittest": "tests",
    "pytest": "tests",
    "log": "log",
    "logs": "log",
    "command": "log",
    "output": "log",
    "json": "json",
    "csv": "csv",
    "tsv": "tsv",
    "long": "long",
    "text": "long",
    "diff": "diff",
    "patch": "diff",
}

_TEST_RAN_RE = re.compile(r"Ran\s+(\d+)\s+tests?\s+in\s+([0-9.]+)s", re.I)
_UNITTEST_STATUS_RE = re.compile(r"^(OK|FAILED)\b.*$")
_PYTEST_SUMMARY_RE = re.compile(
    r"^=+.*\b(?:passed|failed|errors?|skipped|xfailed|xpassed)\b.*=+$", re.I
)
_NPM_TESTS_RE = re.compile(r"^Tests?:\s+.*$")
_NPM_SUITES_RE = re.compile(r"^Test Suites?:\s+.*$")
_PROGRESS_RE = re.compile(r"(?:\d{1,3}(?:\.\d+)?%|\[[#=>.\-\s]{4,}\])")


# ---------------------------------------------------------------------------
# 元信息与 token 估算
# ---------------------------------------------------------------------------

def estimate_tokens(text: str) -> int:
    """粗估 token：全角/中文 1 字符≈1 token，其余 4 字符≈1 token。"""
    if not text:
        return 0
    total = 0.0
    for ch in text:
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            total += 1.0
        else:
            total += 0.25
    return int(math.ceil(total))


def make_meta(
    original: str,
    compressed: str,
    kind: str,
    *,
    truncated: bool = False,
    extra: dict | None = None,
) -> dict:
    """组装每条压缩结果都带的元信息（数字和实际文本长度严格对得上）。"""
    orig_chars = len(original)
    comp_chars = len(compressed)
    orig_tokens = estimate_tokens(original)
    comp_tokens = estimate_tokens(compressed)
    saved_chars = orig_chars - comp_chars
    saved_tokens = orig_tokens - comp_tokens
    saved_percent = round((saved_chars / orig_chars) * 100.0, 1) if orig_chars else 0.0
    meta = {
        "kind": kind,
        "orig_chars": orig_chars,
        "comp_chars": comp_chars,
        "original_chars": orig_chars,
        "compressed_chars": comp_chars,
        "saved_chars": saved_chars,
        "orig_tokens": orig_tokens,
        "comp_tokens": comp_tokens,
        "original_tokens": orig_tokens,
        "compressed_tokens": comp_tokens,
        "saved_tokens": saved_tokens,
        "saved_percent": saved_percent,
        "changed": compressed != original,
        "truncated": bool(truncated),
        "token_note": TOKEN_NOTE,
    }
    if extra:
        meta.update(extra)
    return meta


# ---------------------------------------------------------------------------
# 类型判断
# ---------------------------------------------------------------------------

def normalize_kind(kind) -> str:
    key = str(kind or "auto").strip().lower()
    if key in ("", "auto", "自动"):
        return "auto"
    if key not in _KIND_ALIASES:
        raise ValueError(f"不认识的压缩类型：{kind}（支持 auto/test/log/json/csv/tsv/long/diff）")
    return _KIND_ALIASES[key]


def _looks_like_diff(text: str) -> bool:
    if re.search(r"^diff --git ", text, re.M):
        return True
    lines = text.splitlines()
    has_minus = any(ln.startswith("--- ") for ln in lines)
    has_plus = any(ln.startswith("+++ ") for ln in lines)
    has_hunk = any(ln.startswith("@@ ") for ln in lines)
    return has_minus and has_plus and has_hunk


def _looks_like_json(text: str) -> bool:
    stripped = text.strip()
    if not stripped or stripped[0] not in "[{":
        return False
    try:
        json.loads(stripped)
    except (ValueError, TypeError):
        return False
    return True


def _looks_like_tests(text: str) -> bool:
    if _TEST_RAN_RE.search(text):
        return True
    for line in text.splitlines():
        s = line.strip()
        if _PYTEST_SUMMARY_RE.match(s):
            return True
        if _NPM_TESTS_RE.match(s) or _NPM_SUITES_RE.match(s):
            if re.search(r"\b(passed|failed|errors?|total)\b", s, re.I):
                return True
        if re.match(r"^(FAIL|ERROR):\s+test_", s):
            return True
        if s.startswith("FAILED ") and " - " in s:
            return True
    return False


def _detect_delimiter(text: str) -> str | None:
    lines = [ln for ln in text.splitlines()[:10] if ln.strip()]
    if len(lines) < 2:
        return None
    for delim in ("\t", ","):
        counts = [ln.count(delim) for ln in lines]
        if counts[0] >= 1 and all(c == counts[0] for c in counts):
            return delim
    return None


def detect_kind(text: str) -> str:
    """自动判断类型：diff / json / 测试输出 / csv / tsv，其余按日志处理。"""
    if not text or not text.strip():
        return "log"
    if _looks_like_diff(text):
        return "diff"
    if _looks_like_json(text):
        return "json"
    if _looks_like_tests(text):
        return "tests"
    delim = _detect_delimiter(text)
    if delim == "\t":
        return "tsv"
    if delim == ",":
        return "csv"
    return "log"


# ---------------------------------------------------------------------------
# ① 测试输出
# ---------------------------------------------------------------------------

def _trim_summary_line(line: str) -> str:
    return re.sub(r"^=+\s*|\s*=+$", "", line.strip()).strip()


def _compress_unittest(text: str) -> str:
    lines = text.splitlines()
    ran_match = _TEST_RAN_RE.search(text)
    ran_line = ran_match.group(0).strip() if ran_match else "Ran 0 tests"
    status_line = ""
    for line in reversed(lines):
        s = line.strip()
        if _UNITTEST_STATUS_RE.match(s) and "Ran" not in s:
            status_line = s
            break
    failures: list[str] = []
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("FAIL: ") or s.startswith("ERROR: "):
            header = s
            assertion = ""
            j = i + 1
            while j < len(lines) and j < i + 80:
                t = lines[j].strip()
                if t.startswith("FAIL: ") or t.startswith("ERROR: ") or t.startswith("Ran "):
                    break
                if re.search(r"(?:AssertionError|Error|Exception)\b", t) and t:
                    assertion = t
                    break
                j += 1
            item = header if not assertion else f"{header} —— {assertion}"
            if item not in failures:
                failures.append(item)
            i = j + 1 if j < len(lines) and j > i else i + 1
        else:
            i += 1
    failed = "failures=" in status_line or "errors=" in status_line or bool(failures)
    if not failed:
        extra = ""
        if status_line and status_line != "OK":
            extra = f"（{status_line}）"
        elif status_line == "OK":
            extra = "（OK）"
        return f"测试通过：{ran_line}{extra}"
    fail_n = 0
    err_n = 0
    m = re.search(r"failures=(\d+)", status_line)
    if m:
        fail_n = int(m.group(1))
    m = re.search(r"errors=(\d+)", status_line)
    if m:
        err_n = int(m.group(1))
    if not fail_n and not err_n:
        fail_n = sum(1 for x in failures if x.startswith("FAIL:"))
        err_n = sum(1 for x in failures if x.startswith("ERROR:"))
    head = f"Ran {ran_match.group(1) if ran_match else '?'} tests：失败 {fail_n}，错误 {err_n}"
    out = [head]
    out.extend(failures[:TEST_MAX_FAILURES])
    if len(failures) > TEST_MAX_FAILURES:
        out.append(f"…其余 {len(failures) - TEST_MAX_FAILURES} 个失败已省略…")
    return "\n".join(out)


def _count_words(line: str) -> dict:
    counts: dict[str, int] = {}
    for num, word in re.findall(r"(\d+)\s+([A-Za-z]+)", line):
        key = word.lower().rstrip("s")
        if key in ("passed", "failed", "error", "skipped", "total", "xfailed", "xpassed"):
            counts[key] = int(num)
    return counts


def _compress_pytest_or_npm(text: str) -> str:
    lines = text.splitlines()
    summary_lines: list[str] = []
    fail_lines: list[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if _PYTEST_SUMMARY_RE.match(s):
            summary_lines.append(s)
        elif _NPM_TESTS_RE.match(s) or _NPM_SUITES_RE.match(s):
            summary_lines.append(s)
        elif s.startswith("FAILED ") or (s.startswith("ERROR ") and " - " in s):
            if s not in fail_lines:
                fail_lines.append(s)
        elif re.match(r"^(?:✕|×|●|◇)\s+\S", s) or (s.startswith("FAIL ") and len(s) > 5):
            if s not in fail_lines:
                fail_lines.append(s)
        elif re.match(r"^E\s{2,}\S", line) or re.match(r"^E\s+\S", line):
            s2 = s[1:].strip() if s.startswith("E") else s
            if s2 and s2 not in fail_lines:
                fail_lines.append(s2)
        elif s.startswith("AssertionError") or s.startswith("assert "):
            if s not in fail_lines:
                fail_lines.append(s)
    counts: dict[str, int] = {}
    for sl in summary_lines:
        for k, v in _count_words(sl).items():
            counts[k] = max(counts.get(k, 0), v)
    failed = counts.get("failed", 0) + counts.get("error", 0)
    if not failed:
        failed = sum(1 for x in fail_lines if x.startswith(("FAILED", "✕", "×", "●", "FAIL ")))
    summary_compact = "；".join(_trim_summary_line(x) for x in summary_lines[:2])
    if failed <= 0:
        if summary_compact:
            return f"测试通过：{summary_compact}"
        return "测试通过（已省略通过明细）"
    head = f"测试失败：{summary_compact}" if summary_compact else f"测试失败（失败 {failed} 个）"
    out = [head]
    seen: list[str] = []
    for item in fail_lines:
        if item not in seen:
            seen.append(item)
    out.extend(seen[:TEST_MAX_FAILURES])
    if len(seen) > TEST_MAX_FAILURES:
        out.append(f"…其余 {len(seen) - TEST_MAX_FAILURES} 条失败已省略…")
    return "\n".join(out)


def _compress_tests(text: str) -> str:
    if _TEST_RAN_RE.search(text) or re.search(r"^(?:FAIL|ERROR):\s+test_", text, re.M):
        return _compress_unittest(text)
    return _compress_pytest_or_npm(text)


# ---------------------------------------------------------------------------
# ② 日志 / 命令输出
# ---------------------------------------------------------------------------

def _is_progress(line: str) -> bool:
    if "\r" in line:
        return True
    return bool(_PROGRESS_RE.search(line))


def _head_tail_lines(block: list[str], keep: int = STACK_KEEP) -> list[str]:
    if len(block) <= keep * 2:
        return block
    omitted = len(block) - keep * 2
    return block[:keep] + [f"…省略 {omitted} 行…"] + block[-keep:]


def _collapse_stacks(lines: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("Traceback (most recent call last):"):
            j = i + 1
            while j < len(lines) and lines[j].strip() != "":
                j += 1
            out.extend(_head_tail_lines(lines[i:j]))
            i = j
            continue
        if re.match(r"^\s+at\s+", lines[i]):
            j = i + 1
            while j < len(lines) and re.match(r"^\s+at\s+", lines[j]):
                j += 1
            out.extend(_head_tail_lines(lines[i:j]))
            i = j
            continue
        out.append(lines[i])
        i += 1
    return out


def _compress_log(text: str) -> str:
    raw_lines = [ln.rstrip("\r") for ln in text.splitlines()]
    if not raw_lines:
        return ""
    lines: list[str] = []
    i = 0
    total = len(raw_lines)
    while i < total:
        line = raw_lines[i]
        if _is_progress(line):
            j = i + 1
            while j < total and _is_progress(raw_lines[j]):
                j += 1
            count = j - i
            if count >= 2:
                first = raw_lines[i].strip()
                last = raw_lines[j - 1].strip()
                if first == last:
                    lines.append(f"{first}（已折叠 {count} 行进度）")
                else:
                    lines.append(f"{first} … {last}（已折叠 {count} 行进度）")
            else:
                lines.append(line)
            i = j
            continue
        j = i + 1
        while j < total and raw_lines[j] == line:
            j += 1
        count = j - i
        if count > 1:
            lines.append(f"{line} ×{count}")
        else:
            lines.append(line)
        i = j

    lines = _collapse_stacks(lines)
    if len(lines) > LOG_LINE_LIMIT:
        omitted = len(lines) - LOG_HEAD_LINES - LOG_TAIL_LINES
        lines = (
            lines[:LOG_HEAD_LINES]
            + [f"…省略 {omitted} 行…"]
            + lines[-LOG_TAIL_LINES:]
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# ③ JSON
# ---------------------------------------------------------------------------

def _short_json_value(value, limit: int = JSON_SAMPLE_CHARS) -> str:
    try:
        raw = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        raw = str(value)
    raw = re.sub(r"\s+", " ", raw)
    if len(raw) > limit:
        return raw[:limit] + "…"
    return raw


def _compress_json(text: str) -> str:
    data = json.loads(text)
    if isinstance(data, list):
        n = len(data)
        lines = [f"共 {n} 条（数组，示例前 {min(JSON_SAMPLE_LIMIT, n)} 条）："]
        for index, item in enumerate(data[:JSON_SAMPLE_LIMIT], start=1):
            lines.append(f"{index}. {_short_json_value(item)}")
        if n > JSON_SAMPLE_LIMIT:
            lines.append(f"…其余 {n - JSON_SAMPLE_LIMIT} 条已省略")
        return "\n".join(lines)
    if isinstance(data, dict):
        n = len(data)
        lines = [f"共 {n} 条（对象，只留键名和值类型）："]
        for key, value in data.items():
            k = str(key)
            if isinstance(value, str):
                preview = value[:JSON_STRING_PREVIEW].replace("\n", " ")
                suffix = "…" if len(value) > JSON_STRING_PREVIEW else ""
                lines.append(
                    f"{k}: str（{len(value)} 字）"
                    f"{json.dumps(preview, ensure_ascii=False)}{suffix}"
                )
            elif isinstance(value, list):
                lines.append(f"{k}: list（共 {len(value)} 条）")
            elif isinstance(value, dict):
                lines.append(f"{k}: dict（共 {len(value)} 条）")
            elif value is None:
                lines.append(f"{k}: null")
            elif isinstance(value, bool):
                lines.append(f"{k}: bool")
            elif isinstance(value, int):
                lines.append(f"{k}: int")
            elif isinstance(value, float):
                lines.append(f"{k}: float")
            else:
                lines.append(f"{k}: {type(value).__name__}")
        return "\n".join(lines)
    return f"共 1 条（{type(data).__name__}）：{_short_json_value(data)}"


# ---------------------------------------------------------------------------
# ④ CSV / TSV
# ---------------------------------------------------------------------------

def _compress_delimited(text: str, delimiter: str) -> str:
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    while rows and not any(cell.strip() for cell in rows[-1]):
        rows.pop()
    if not rows:
        return ""

    def fmt(row: list[str]) -> str:
        line = delimiter.join(row).replace("\r", "")
        if len(line) > CSV_CELL_LINE_CHARS:
            return line[:CSV_CELL_LINE_CHARS] + "…"
        return line

    header = rows[0]
    data_rows = rows[1:]
    lines = [fmt(header)]
    for row in data_rows[:CSV_SAMPLE_ROWS]:
        lines.append(fmt(row))
    if len(data_rows) > CSV_SAMPLE_ROWS:
        lines.append(f"…其余 {len(data_rows) - CSV_SAMPLE_ROWS} 行已省略…")
    lines.append(f"共 {len(data_rows)} 行")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# ⑤ 长文本
# ---------------------------------------------------------------------------

def _clamp_ratio(value, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN
        return default
    return min(0.95, max(0.01, num))


def _compress_long(
    text: str,
    head_ratio: float = DEFAULT_HEAD_RATIO,
    tail_ratio: float | None = None,
) -> str:
    n = len(text)
    if n <= 40:
        return text
    if tail_ratio is None:
        tail_ratio = head_ratio
    head_n = max(1, int(n * _clamp_ratio(head_ratio, DEFAULT_HEAD_RATIO)))
    tail_n = max(1, int(n * _clamp_ratio(tail_ratio, head_n / n)))
    if head_n + tail_n >= n - 8:
        # 配置比例太大，留不下省略空间时各收一点
        head_n = max(1, (n - 8) // 2)
        tail_n = max(1, (n - 8) - head_n)
    omitted = n - head_n - tail_n
    if omitted <= 0:
        return text
    return f"{text[:head_n]}\n…省略 {omitted} 字…\n{text[-tail_n:]}"


# ---------------------------------------------------------------------------
# ⑥ diff
# ---------------------------------------------------------------------------

def _compress_diff(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    cur_header: str | None = None
    added = 0
    deleted = 0
    hunk_count = 0

    def flush() -> None:
        nonlocal cur_header, added, deleted, hunk_count
        if cur_header is None:
            return
        out.append(
            f"…（+{added} -{deleted} 行，共 {hunk_count} 个 hunk，具体改动已折叠）…"
        )
        cur_header = None
        added = 0
        deleted = 0
        hunk_count = 0

    for line in lines:
        if line.startswith("diff --git "):
            flush()
            cur_header = line
            out.append(line)
        elif line.startswith("--- "):
            if cur_header is None:
                cur_header = "文件"
            out.append(line)
        elif line.startswith("+++ "):
            if cur_header is None:
                cur_header = "文件"
            out.append(line)
        elif line.startswith("@@ "):
            if cur_header is None:
                cur_header = "文件"
            hunk_count += 1
            out.append(line)
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            deleted += 1
    flush()
    if not out:
        return text
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------

def compress(
    text,
    kind: str = "auto",
    *,
    head_ratio: float = DEFAULT_HEAD_RATIO,
    tail_ratio: float | None = None,
    cfg: dict | None = None,
) -> tuple[str, dict]:
    """压缩一段文本，返回 (压缩后文本, 元信息)。

    kind: auto / tests / log / json / csv / tsv / long / diff
    cfg: 可传 {"head_ratio": 0.3, "tail_ratio": 0.2} 覆盖长文本比例。
    """
    if text is None:
        original = ""
    elif isinstance(text, str):
        original = text
    else:
        original = str(text)
    conf = cfg if isinstance(cfg, dict) else {}
    head_r = conf.get("head_ratio", head_ratio)
    tail_r = conf.get("tail_ratio", tail_ratio)
    norm = normalize_kind(kind)
    actual = detect_kind(original) if norm == "auto" else norm
    if actual == "tests":
        out = _compress_tests(original)
    elif actual == "log":
        out = _compress_log(original)
    elif actual == "json":
        try:
            out = _compress_json(original)
        except (ValueError, TypeError):
            out = _compress_log(original)
            actual = "log"
    elif actual == "csv":
        out = _compress_delimited(original, ",")
    elif actual == "tsv":
        out = _compress_delimited(original, "\t")
    elif actual == "long":
        out = _compress_long(original, head_r, tail_r)
    elif actual == "diff":
        out = _compress_diff(original)
    else:
        out = original
    return out, make_meta(original, out, actual)


# ---------------------------------------------------------------------------
# 总开关 / 按任务关闭
# ---------------------------------------------------------------------------

def _load_cfg() -> dict:
    try:
        return cfgmod.load_config()
    except Exception:
        return {
            "compress": {"enabled": True, "tasks": {}},
            "features": {"compress": True},
        }


def settings_snapshot(task_id: str = "") -> dict:
    cfg = _load_cfg()
    section = cfg.get("compress") if isinstance(cfg.get("compress"), dict) else {}
    if "enabled" in section:
        enabled = bool(section.get("enabled"))
    else:
        enabled = bool((cfg.get("features") or {}).get("compress", True))
    tasks = section.get("tasks") if isinstance(section.get("tasks"), dict) else {}
    tid = str(task_id or "")
    task_override = tasks.get(tid) if tid else None
    if not enabled:
        effective = False
    elif tid:
        effective = task_override is not False
    else:
        effective = True
    return {
        "enabled": enabled,
        "global_enabled": enabled,
        "task_id": tid,
        "task_setting": task_override,
        "task_disabled": bool(tid and task_override is False),
        "task_enabled": (task_override is not False) if tid else enabled,
        "effective_enabled": effective,
    }


def get_setting(task_id: str = "") -> dict:
    return settings_snapshot(task_id)


def set_setting(enabled: bool, task_id: str | None = None) -> dict:
    """改总开关或按任务开关；返回改后的状态快照。"""
    if not isinstance(enabled, bool):
        raise ValueError("enabled 必须是 true 或 false")
    cfg = _load_cfg()
    section = cfg.get("compress")
    if not isinstance(section, dict):
        section = {}
        cfg["compress"] = section
    if not isinstance(section.get("tasks"), dict):
        section["tasks"] = {}
    if task_id:
        tid = str(task_id).strip()
        if not tid or len(tid) > 128 or "\x00" in tid:
            raise ValueError("task_id 不合法")
        if enabled:
            section["tasks"].pop(tid, None)  # 跟随总开关
        else:
            section["tasks"][tid] = False
    else:
        section["enabled"] = bool(enabled)
        # 旧字段 features.compress 保持同步，兼容读它的地方
        features = cfg.get("features")
        if isinstance(features, dict):
            features["compress"] = bool(enabled)
    cfgmod.save_config(cfg)
    return settings_snapshot(task_id or "")


def is_enabled(task_id: str = "", db_path=None) -> bool:
    """当前任务是否应该压缩：总开关开着且本任务没被关掉。"""
    _ = db_path
    try:
        return bool(settings_snapshot(task_id)["effective_enabled"])
    except Exception:
        return True


# ---------------------------------------------------------------------------
# 原文入库 / 回查 / 统计
# ---------------------------------------------------------------------------

def _save_item(
    task_id: str,
    kind: str,
    original: str,
    compressed: str,
    meta: dict,
    db_path=None,
) -> int | None:
    try:
        path = Path(db_path) if db_path else None
        conn = db.connect(path) if path else db.connect()
        try:
            return db.save_compress_item(
                conn,
                task_id=str(task_id or ""),
                kind=kind,
                original=original,
                compressed=compressed,
                orig_chars=int(meta.get("orig_chars", len(original))),
                comp_chars=int(meta.get("comp_chars", len(compressed))),
                orig_tokens=int(meta.get("orig_tokens", 0)),
                comp_tokens=int(meta.get("comp_tokens", 0)),
            )
        finally:
            conn.close()
    except Exception:
        return None


def compress_and_store(
    conn_or_path,
    text,
    *,
    task_id: str = "",
    kind: str = "auto",
    cfg: dict | None = None,
    head_ratio: float = DEFAULT_HEAD_RATIO,
    tail_ratio: float | None = None,
    force: bool = False,
    enabled_check: bool = True,
) -> tuple[str, dict, int | None]:
    """按设置决定是否压缩并入库；返回 (文本, 元信息, 记录 id)。

    conn_or_path 可以是 sqlite3 连接、数据库路径或 None（默认数据目录）。
    """
    original = text if isinstance(text, str) else ("" if text is None else str(text))
    if enabled_check and not force and not is_enabled(task_id):
        return original, make_meta(original, original, "raw"), None
    out, meta = compress(
        original,
        kind,
        head_ratio=head_ratio,
        tail_ratio=tail_ratio,
        cfg=cfg,
    )
    if out == original:
        return out, meta, None
    if hasattr(conn_or_path, "execute"):
        item_id = db.save_compress_item(
            conn_or_path,
            task_id=str(task_id or ""),
            kind=meta["kind"],
            original=original,
            compressed=out,
            orig_chars=meta["orig_chars"],
            comp_chars=meta["comp_chars"],
            orig_tokens=meta["orig_tokens"],
            comp_tokens=meta["comp_tokens"],
        )
        meta["item_id"] = item_id
        return out, meta, item_id
    item_id = _save_item(
        task_id,
        meta["kind"],
        original,
        out,
        meta,
        db_path=conn_or_path,
    )
    meta["item_id"] = item_id
    return out, meta, item_id


def compress_for_model(
    prompt: str,
    *,
    kind: str = "long",
    task_id: str = "",
    db_path=None,
    cfg: dict | None = None,
    threshold: int = MODEL_PROMPT_THRESHOLD,
) -> str:
    """发给模型的自有提示词（拆任务/审查草稿等）：太长时压短，原文入库。"""
    text = prompt if isinstance(prompt, str) else str(prompt or "")
    if len(text) <= threshold:
        return text
    if not is_enabled(task_id, db_path):
        return text
    try:
        out, meta = compress(text, kind, cfg=cfg)
        if len(out) >= len(text):
            return text
        _save_item(task_id, meta["kind"], text, out, meta, db_path=db_path)
        return out
    except Exception:
        return text


# ---------------------------------------------------------------------------
# 垫片：生成脚本 + 子进程环境
# ---------------------------------------------------------------------------

SHIM_VERSION = "t15-4"


def _is_wsl_stub(path: str) -> bool:
    """Windows 上 WindowsApps\\bash.exe / System32\\bash.exe 是 WSL 的启动器，不是能跑本机命令的 shell。"""
    if os.name != "nt":
        return False
    low = os.path.normcase(str(path))
    return ("\\windowsapps\\bash" in low) or ("\\system32\\bash" in low)


def shim_dir() -> Path:
    return cfgmod.app_dir() / "shims"


def _package_src_parent() -> str:
    return str(Path(__file__).resolve().parents[1])


def _shim_py_source() -> str:
    src = _package_src_parent()
    return (
        "# -*- coding: utf-8 -*-\n"
        "# T15 省 token 引擎垫片：跨平台入口（Windows .cmd 和 POSIX 都调用这里）\n"
        "import sys\n"
        f"sys.path.insert(0, {src!r})\n"
        "from agent_router import compress\n"
        "raise SystemExit(compress.shim_entry())\n"
    )


def _posix_shim_source() -> str:
    src = _package_src_parent()
    return (
        f"#!{sys.executable}\n"
        "# -*- coding: utf-8 -*-\n"
        "# T15 省 token 引擎垫片：python 脚本直接当 bash/sh 用\n"
        "import sys\n"
        f"sys.path.insert(0, {src!r})\n"
        "from agent_router import compress\n"
        "raise SystemExit(compress.shim_entry())\n"
    )


def _win_cmd_source(name: str) -> str:
    py = sys.executable.replace('"', '""')
    return (
        "@echo off\r\n"
        f'set "AR_COMPRESS_SHELL_NAME={name}"\r\n'
        f'"{py}" "%~dp0ar_shim.py" %*\r\n'
        "exit /b %ERRORLEVEL%\r\n"
    )


def _real_shells_path() -> Path:
    return shim_dir() / ".real_shells.json"


def _find_real_shell(name: str, shim: Path) -> str:
    try:
        skip = os.path.normcase(str(shim.resolve()))
    except OSError:
        skip = os.path.normcase(str(shim))
    for part in (os.environ.get("PATH") or "").split(os.pathsep):
        if not part:
            continue
        filename = name + (".exe" if os.name == "nt" else "")
        cand = Path(part) / filename
        try:
            if os.path.normcase(str(cand.parent.resolve())) == skip:
                continue
        except OSError:
            continue
        if cand.is_file() and not _is_wsl_stub(cand):
            return str(cand)
    found = shutil.which(name)
    if found and not _is_wsl_stub(found):
        try:
            if os.path.normcase(str(Path(found).parent.resolve())) != skip:
                return found
        except OSError:
            return found
    return ""


def ensure_shims(force: bool = False) -> dict:
    """在数据目录的 shims/ 下生成垫片；返回目录和各入口路径。"""
    directory = shim_dir()
    directory.mkdir(parents=True, exist_ok=True)
    marker = directory / ".version"
    current = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    need = force or current != f"{SHIM_VERSION}:{sys.executable}"
    real_shells: dict[str, str] = {}
    real_file = _real_shells_path()
    if real_file.exists() and not need:
        try:
            loaded = json.loads(real_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                real_shells = {str(k): str(v) for k, v in loaded.items()}
        except (OSError, ValueError):
            real_shells = {}
    if need:
        for name in ("bash", "sh", "zsh"):
            found = _find_real_shell(name, directory)
            if found:
                real_shells[name] = found
        posix_src = _posix_shim_source()
        for name in ("bash", "sh", "zsh"):
            target = directory / name
            target.write_text(posix_src, encoding="utf-8", newline="\n")
            try:
                os.chmod(target, 0o755)
            except OSError:
                pass
        (directory / "ar_shim.py").write_text(
            _shim_py_source(), encoding="utf-8", newline="\n"
        )
        for name in ("bash", "sh", "zsh"):
            (directory / f"{name}.cmd").write_text(
                _win_cmd_source(name), encoding="utf-8", newline=""
            )
        try:
            real_file.write_text(
                json.dumps(real_shells, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        except OSError:
            pass
        marker.write_text(f"{SHIM_VERSION}:{sys.executable}\n", encoding="utf-8")
    bash_entry = directory / ("bash.cmd" if os.name == "nt" else "bash")
    return {
        "dir": str(directory),
        "bash": str(bash_entry),
        "bash_posix": str(directory / "bash"),
        "bash_cmd": str(directory / "bash.cmd"),
        "sh": str(directory / ("sh.cmd" if os.name == "nt" else "sh")),
        "python_entry": str(directory / "ar_shim.py"),
        "real_shells": real_shells,
    }


def build_shim_env(
    base_env: dict | None = None,
    *,
    task_id: str = "",
    db_path=None,
    kind: str = "auto",
    cfg: dict | None = None,
) -> dict:
    """给 CLI 子进程准备环境：前置垫片到 PATH、改 SHELL、写 AR_COMPRESS_*。

    压缩关闭（总开关或本任务关闭）时原样返回，不报错。
    """
    env = dict(os.environ if base_env is None else base_env)
    try:
        if not is_enabled(task_id, db_path):
            return env
        info = ensure_shims()
        directory = info["dir"]
        path_key = "PATH"
        for key in env:
            if key.lower() == "path":
                path_key = key
                break
        old_path = env.get(path_key) or ""
        parts = [p for p in old_path.split(os.pathsep) if p]
        if not parts or os.path.normcase(parts[0]) != os.path.normcase(directory):
            parts.insert(0, directory)
        env[path_key] = os.pathsep.join(parts)
        env["SHELL"] = info["bash"]
        env["AR_COMPRESS_TASK_ID"] = str(task_id or "")
        env["AR_COMPRESS_KIND"] = str(kind or "auto")
        env["AR_COMPRESS_CFG"] = json.dumps(
            cfg if isinstance(cfg, dict) else {"head_ratio": DEFAULT_HEAD_RATIO},
            ensure_ascii=False,
        )
        if db_path:
            env["AR_COMPRESS_DB"] = str(db_path)
        return env
    except Exception:
        return env


def _strip_shim_from_env(env: dict) -> dict:
    out = dict(env)
    shim = shim_dir()
    try:
        skip = os.path.normcase(str(shim.resolve()))
    except OSError:
        skip = os.path.normcase(str(shim))
    for key in list(out):
        if key.lower() != "path":
            continue
        parts = []
        for part in (out.get(key) or "").split(os.pathsep):
            if not part:
                continue
            try:
                norm = os.path.normcase(str(Path(part).resolve()))
            except OSError:
                norm = os.path.normcase(part)
            if norm != skip:
                parts.append(part)
        out[key] = os.pathsep.join(parts)
    for key in (
        "AR_COMPRESS_TASK_ID",
        "AR_COMPRESS_KIND",
        "AR_COMPRESS_CFG",
        "AR_COMPRESS_DB",
    ):
        out.pop(key, None)
    return out


def _parse_cfg(raw) -> dict:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    text = str(raw).strip()
    if not text:
        return {}
    try:
        if text.startswith("{"):
            data = json.loads(text)
            return data if isinstance(data, dict) else {}
        p = Path(text)
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
    return {}


def _decode_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _compress_stream_output(
    text: str,
    *,
    task_id: str,
    kind: str,
    cfg: dict,
    returncode: int,
    db_path=None,
) -> str:
    if not text:
        return ""
    try:
        out, meta = compress(text, kind, cfg=cfg)
    except Exception:
        return text
    if returncode != 0:
        # 非零退出必须保留报错信息：确保最后一行非空内容还在
        last_line = ""
        for line in reversed(text.splitlines()):
            if line.strip():
                last_line = line.strip()
                break
        if last_line and last_line not in out:
            out = out.rstrip() + "\n" + last_line
    if len(out) >= len(text):
        return text
    comp_meta = make_meta(text, out, meta.get("kind", "log"))
    _save_item(task_id, comp_meta["kind"], text, out, comp_meta, db_path=db_path)
    return out


def _resolve_real_shell(name: str) -> str:
    directory = shim_dir()
    try:
        data = json.loads(_real_shells_path().read_text(encoding="utf-8"))
        path = str(data.get(name) or "") if isinstance(data, dict) else ""
        if path and Path(path).exists():
            return path
    except (OSError, ValueError):
        pass
    found = _find_real_shell(name, directory)
    if found:
        return found
    if os.name == "nt":
        return os.environ.get("COMSPEC") or "cmd.exe"
    for fallback in ("/bin/" + name, "/usr/bin/" + name, "/bin/sh"):
        if Path(fallback).exists():
            return fallback
    return "sh"


def shim_entry(argv: list[str] | None = None) -> int:
    """垫片入口：跑真 shell/命令，压缩 stdout/stderr 后原样吐出，退出码不变。"""
    args = list(sys.argv if argv is None else argv)
    invoked = os.environ.get("AR_COMPRESS_SHELL_NAME") or Path(args[0]).name
    shell_name = invoked.lower().replace(".cmd", "").replace(".bat", "").replace(".exe", "")
    if shell_name not in ("bash", "sh", "zsh"):
        shell_name = "sh"
    shell_args = args[1:]

    real = _resolve_real_shell(shell_name)
    run_argv = [real] + shell_args
    if os.name == "nt" and real.lower().endswith(("cmd.exe", "\\cmd.exe", "/cmd.exe")):
        # 没有真 bash 时退回 cmd /c：带引号的路径要配 /s 再在外层加一对引号，cmd 才认
        if shell_args and shell_args[0] in ("-c", "/c") and len(shell_args) >= 2:
            inner = shell_args[1]
        else:
            inner = subprocess.list2cmdline(shell_args)
        run_argv = f'"{real}" /s /c "{inner}"'

    child_env = _strip_shim_from_env(os.environ)
    child_env["SHELL"] = real

    task_id = os.environ.get("AR_COMPRESS_TASK_ID", "")
    kind = os.environ.get("AR_COMPRESS_KIND") or "auto"
    cfg = _parse_cfg(os.environ.get("AR_COMPRESS_CFG"))
    db_path = os.environ.get("AR_COMPRESS_DB") or None

    # 没有任务号（不是从任务里起来的）就原样透传：压了也存不进原文库，没法回查
    if not task_id or not is_enabled(task_id, db_path):
        proc = subprocess.run(run_argv, env=child_env)
        return proc.returncode

    try:
        proc = subprocess.run(
            run_argv, env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
    except OSError:
        # 找不到真 shell 就让命令自然失败，绝不因垫片额外报错
        return 127
    out_text = _decode_bytes(proc.stdout or b"")
    err_text = _decode_bytes(proc.stderr or b"")
    comp_out = _compress_stream_output(
        out_text,
        task_id=task_id,
        kind=kind,
        cfg=cfg,
        returncode=proc.returncode,
        db_path=db_path,
    )
    comp_err = _compress_stream_output(
        err_text,
        task_id=task_id,
        kind=kind,
        cfg=cfg,
        returncode=proc.returncode,
        db_path=db_path,
    )
    try:
        if comp_out:
            sys.stdout.buffer.write(comp_out.encode("utf-8", errors="replace"))
            sys.stdout.buffer.flush()
    except Exception:
        pass
    try:
        if comp_err:
            sys.stderr.buffer.write(comp_err.encode("utf-8", errors="replace"))
            sys.stderr.buffer.flush()
    except Exception:
        pass
    return proc.returncode

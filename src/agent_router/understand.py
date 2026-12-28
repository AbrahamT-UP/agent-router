"""T23/T24a「看懂它」：纯静态分析 Electron 应用目录 / 网页目录 / 单个 js、html / 网址 / APK。

设计要点：
- 只用 Python 标准库，纯静态：不调用 LLM、不执行目标代码、不导入目标模块；
  只有用户填了 http(s) 网址时才去抓取该页 HTML 和同域脚本（限制大小）。
- APK 文件调用本机外部工具 jadx 反编译导出到私有临时目录，再解析导出结果；
  除调用 jadx 外只用标准库，不运行 APK 本身。
- 每条结论统一结构：{"kind", "title", "detail", "source", "chain"}，
  kind 为 evidence（直接读到的代码证据）/ inferred（按证据推断，写明依据）/
  unknown（没找到出处，不瞎编）。
- 报告存到数据目录 understand/<id>.json，同时保留一份内存缓存。
- 所有报错都是中文 UnderstandError，接口层不会把英文堆栈抛给用户。
"""

from __future__ import annotations

import html
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from . import config as cfgmod
from . import engines as engmod

MAX_SCAN_FILES = 400
MAX_FILE_BYTES = 512 * 1024
MAX_URL_SCRIPTS = 8
MAX_URL_BYTES = 512 * 1024
MAX_LIST_ITEMS = 50
_SNIPPET_LIMIT = 200

_JS_EXTS = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}
_HTML_EXTS = {".html", ".htm"}
_SKIP_DIRS = {
    "node_modules",
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".venv",
    "venv",
    ".cache",
    ".idea",
    ".vscode",
}
_UNSUPPORTED_BIN_EXTS = {".exe", ".msi", ".dmg", ".ipa", ".appimage"}

_HANDLEABLE_EXTS = _JS_EXTS | _HTML_EXTS | {".json"}

# APK：jadx 导出后需要读取的文本文件类型
_MAX_APK_FILES = 12000
_JADX_TIMEOUT = 300
_MAX_APK_URLS = 500
_MAX_APK_URL_ITEMS = 120
_MAX_APK_SENSITIVE_PER_CATEGORY = 40
_MAX_APK_COMPONENTS_PER_TYPE = 80
_MAX_APK_PERMISSION_ITEMS = 200
_MAX_CHAIN_DEPTH = 3
_MAX_APK_CHAINS = 12
_APK_TEXT_EXTS = {
    ".java", ".kt", ".kts", ".xml", ".json", ".properties", ".js",
    ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".html", ".htm", ".txt",
    ".cfg", ".ini", ".yml", ".yaml",
}
_APK_CODE_EXTS = {".java", ".kt", ".kts", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".html", ".htm"}
_APK_JAVA_EXTS = {".java", ".kt", ".kts"}

_STORE_LOCK = threading.Lock()
_REPORT_CACHE: dict[str, dict] = {}


class UnderstandError(Exception):
    """「看懂它」相关错误，消息都是中文。"""


class SourceFile:
    """一个待分析的文本文件（本地文件或抓回来的网页/脚本）。"""

    __slots__ = ("rel", "text", "lines", "path", "url", "is_url", "kind", "truncated")

    def __init__(
        self,
        rel: str,
        text: str,
        *,
        path: Path | None = None,
        url: str | None = None,
        kind: str = "",
        truncated: bool = False,
    ) -> None:
        self.rel = rel
        self.text = text
        self.lines = text.splitlines()
        self.path = path
        self.url = url
        self.is_url = bool(url)
        self.kind = kind
        self.truncated = truncated


# ---------------------------------------------------------------------------
# 数据目录：云端/本地报告读写
# ---------------------------------------------------------------------------


def reports_dir() -> Path:
    return cfgmod.app_dir() / "understand"


def _public_summary(report: dict) -> dict:
    stats = report.get("stats") or {}
    return {
        "id": report.get("id", ""),
        "target": report.get("target", ""),
        "created_at": report.get("created_at", ""),
        "摘要": report.get("summary", ""),
        "summary": report.get("summary", ""),
        "framework": report.get("framework", ""),
        "stats": stats,
    }


def save_report(report: dict) -> None:
    """写文件 + 内存缓存。"""
    rid = str(report.get("id") or "")
    if not rid:
        raise UnderstandError("报告编号为空，无法保存")
    directory = reports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{rid}.json"
    tmp = path.with_suffix(".json.tmp")
    data = json.dumps(report, ensure_ascii=False, indent=2)
    with _STORE_LOCK:
        tmp.write_text(data, encoding="utf-8")
        os.replace(tmp, path)
        _REPORT_CACHE[rid] = report


def load_report(report_id: str) -> dict | None:
    """先查内存，再读文件。"""
    rid = str(report_id or "").strip()
    if not rid or not re.match(r"^[A-Za-z0-9_-]{1,64}$", rid):
        return None
    with _STORE_LOCK:
        cached = _REPORT_CACHE.get(rid)
        if isinstance(cached, dict):
            return cached
    path = reports_dir() / f"{rid}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    with _STORE_LOCK:
        _REPORT_CACHE[rid] = data
    return data


def list_reports() -> list[dict]:
    """列出历史报告（文件 + 内存合并，按创建时间倒序）。"""
    found: dict[str, dict] = {}
    directory = reports_dir()
    if directory.is_dir():
        try:
            paths = sorted(directory.glob("*.json"))
        except OSError:
            paths = []
        for path in paths:
            if not re.match(r"^[A-Za-z0-9_-]{1,64}$", path.stem):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(data, dict):
                rid = str(data.get("id") or path.stem)
                data.setdefault("id", rid)
                found[rid] = data
    with _STORE_LOCK:
        for rid, data in _REPORT_CACHE.items():
            if isinstance(data, dict):
                found[rid] = data
    reports = sorted(
        found.values(),
        key=lambda item: (str(item.get("created_at") or ""), str(item.get("id") or "")),
        reverse=True,
    )
    return [_public_summary(item) for item in reports[:200]]


# ---------------------------------------------------------------------------
# 小工具：文本 / 行号 / 括号配对
# ---------------------------------------------------------------------------


def _line_of(text: str, pos: int) -> int:
    pos = max(0, min(len(text), pos))
    return text.count("\n", 0, pos) + 1


def _snippet_of(file: SourceFile, line: int) -> str:
    if line < 1 or line > len(file.lines):
        return ""
    text = file.lines[line - 1].rstrip("\r\n")
    if len(text) > _SNIPPET_LIMIT:
        return text[:_SNIPPET_LIMIT] + "…"
    return text


def _truncate(text: str, limit: int = 80) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _source_at(file: SourceFile, pos: int) -> dict:
    line = _line_of(file.text, pos)
    snip = _snippet_of(file, line)
    if file.is_url:
        return {"url": file.url or file.rel, "line": line, "snippet": snip}
    return {"file": file.rel, "line": line, "snippet": snip}


def _source_at_line(file: SourceFile, line: int) -> dict:
    line = max(1, line)
    snip = _snippet_of(file, line)
    if file.is_url:
        return {"url": file.url or file.rel, "line": line, "snippet": snip}
    return {"file": file.rel, "line": line, "snippet": snip}


def _skip_ws_comments(text: str, i: int) -> int:
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i + 2)
            i = n if j < 0 else j + 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            break
    return i


def _skip_string(text: str, i: int) -> int:
    """从引号位置跳到字符串结尾之后（模板串按普通字符串处理，够用了）。"""
    quote = text[i]
    n = len(text)
    i += 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        i += 1
    return n


def _match_pair(text: str, open_idx: int) -> int:
    """括号配对，忽略字符串与注释；找不到闭合返回 -1。"""
    if open_idx < 0 or open_idx >= len(text):
        return -1
    pairs = {"(": ")", "{": "}", "[": "]"}
    open_ch = text[open_idx]
    close_ch = pairs.get(open_ch)
    if not close_ch:
        return -1
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"', "`"):
            i = _skip_string(text, i)
            continue
        if text.startswith("//", i):
            j = text.find("\n", i + 2)
            i = n if j < 0 else j + 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _parse_callback_at(text: str, pos: int):
    """解析逗号后面的回调：function(){} / () => {} / () => 表达式 / 函数名引用。

    返回 ("body", start, end) 表示函数体范围（含花括号），
    ("expr", start, end) 表示箭头表达式体，("ref", name, pos) 表示函数名引用；
    解析不了返回 None；括号不配对时返回 ("broken", pos, -1)。
    """
    n = len(text)
    pos = _skip_ws_comments(text, pos)
    if pos >= n:
        return None
    # function (...) { ... }
    m = re.match(r"(?:async\s+)?function\b", text[pos:])
    if m:
        p = text.find("(", pos + m.end())
        if p < 0:
            return None
        close_p = _match_pair(text, p)
        if close_p < 0:
            return ("broken", pos, -1)
        b = _skip_ws_comments(text, close_p + 1)
        if b < n and text[b] == "{":
            e = _match_pair(text, b)
            if e < 0:
                return ("broken", pos, -1)
            return ("body", b, e)
        return None
    # 箭头函数
    m = re.match(r"(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>", text[pos:], re.S)
    if m:
        after = pos + m.end()
        b = _skip_ws_comments(text, after)
        if b < n and text[b] == "{":
            e = _match_pair(text, b)
            if e < 0:
                return ("broken", pos, -1)
            return ("body", b, e)
        # 表达式体：到分号或换行（括号深度为 0 时）
        i = b
        depth = 0
        while i < n:
            ch = text[i]
            if ch in ("'", '"', "`"):
                i = _skip_string(text, i)
                continue
            if ch in "({[":
                depth += 1
            elif ch in ")}]":
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0 and ch in ";\n":
                break
            i += 1
        if i <= b:
            return None
        return ("expr", b, i)
    # 函数名引用
    m = re.match(r"[A-Za-z_$][\w$]*", text[pos:])
    if m:
        name = m.group(0)
        if name in (
            "function",
            "return",
            "new",
            "null",
            "true",
            "false",
            "undefined",
        ):
            return None
        return ("ref", name, pos)
    return None


def _find_function_body(name: str, files: list[SourceFile]):
    """按函数名找函数定义体，返回 (file, start, end) 或 None。"""
    esc = re.escape(name)
    decl_re = re.compile(r"\bfunction\s+" + esc + r"\s*\(")
    assign_re = re.compile(
        r"\b(?:const|let|var)\s+" + esc + r"\s*=\s*(?:async\s+)?"
    )
    for file in files:
        if file.kind != "js":
            continue
        m = decl_re.search(file.text)
        if m:
            parsed = _parse_callback_at(file.text, m.start())
            if parsed and parsed[0] == "body":
                return (file, parsed[1], parsed[2])
        m = assign_re.search(file.text)
        if m:
            parsed = _parse_callback_at(file.text, m.end())
            if parsed and parsed[0] in ("body", "expr"):
                return (file, parsed[1], parsed[2])
    return None


def _first_arg(args: str) -> str:
    """取函数调用的第一个参数（顶层逗号前）。"""
    depth = 0
    i = 0
    n = len(args)
    while i < n:
        ch = args[i]
        if ch in ("'", '"', "`"):
            i = _skip_string(args, i)
            continue
        if ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            return args[:i].strip()
        i += 1
    return args.strip()


def _extract_path_expr(arg: str, file: SourceFile, depth: int = 0) -> tuple[str, str]:
    """从写/读文件的第一个参数里认路径，返回 (可读表达式, 路径标签)。"""
    arg = str(arg or "").strip()
    if not arg:
        return "<动态路径>", "<动态路径>"
    if depth < 2 and re.fullmatch(r"[A-Za-z_$][\w$]*", arg):
        pat = re.compile(
            r"(?:var|let|const)\s+" + re.escape(arg) + r"\s*=\s*([^;\n]+)"
        )
        m = pat.search(file.text)
        if m:
            return _extract_path_expr(m.group(1), file, depth + 1)
    m = re.search(
        r"(?:join|resolve)\s*\(\s*__dirname\s*,\s*(['\"])([^'\"]+)\1",
        arg,
    )
    if m:
        return "__dirname/" + m.group(2), "__dirname/" + m.group(2)
    m = re.search(r"__dirname\s*\+\s*(['\"])([^'\"]+)\1", arg)
    if m:
        return "__dirname/" + m.group(2), "__dirname/" + m.group(2)
    m = re.fullmatch(r"(['\"])([^'\"]+)\1", arg)
    if m:
        return m.group(2), m.group(2)
    literals = re.findall(r"(['\"])([^'\"]+)\1", arg)
    if literals:
        # 像 path.join(app.getPath('userData'), 'notes.txt') 取最后一个字面量当文件名
        label = literals[-1][1]
        return label, label
    if re.search(r"(__dirname|process\.cwd|\$HOME|homedir)", arg):
        return _truncate(arg, 120), _truncate(arg, 120)
    return _truncate(arg, 120), _truncate(arg, 120)


# ---------------------------------------------------------------------------
# 文件读取与目标识别
# ---------------------------------------------------------------------------


def _kind_for_name(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext in _JS_EXTS:
        return "js"
    if ext in _HTML_EXTS:
        return "html"
    if ext == ".json":
        return "json"
    if ext == ".java":
        return "java"
    if ext in (".kt", ".kts"):
        return "kotlin"
    if ext == ".xml":
        return "xml"
    if ext in (".properties", ".txt", ".cfg", ".ini", ".yml", ".yaml"):
        return "text"
    return "other"


def _make_source_file(rel: str, text: str, *, path: Path | None = None,
                      url: str | None = None, truncated: bool = False) -> SourceFile:
    return SourceFile(
        rel, text, path=path, url=url, kind=_kind_for_name(rel), truncated=truncated
    )


def _scan_local_dir(root: Path) -> tuple[list[SourceFile], list[str]]:
    files: list[SourceFile] = []
    notes: list[str] = []
    count = 0
    for current, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        current_path = Path(current)
        for name in sorted(names):
            ext = Path(name).suffix.lower()
            if ext not in _HANDLEABLE_EXTS:
                continue
            if ext == ".json" and name != "package.json":
                continue
            full = current_path / name
            try:
                if not full.is_file():
                    continue
            except OSError:
                continue
            if count >= MAX_SCAN_FILES:
                notes.append(f"文件太多，只扫了前 {MAX_SCAN_FILES} 个")
                return files, notes
            try:
                with full.open("rb") as fh:
                    raw = fh.read(MAX_FILE_BYTES + 1)
            except OSError:
                continue
            truncated = len(raw) > MAX_FILE_BYTES
            if truncated and full.name != "package.json":
                raw = raw[:MAX_FILE_BYTES]
            else:
                raw = raw[:MAX_FILE_BYTES]
            text = raw.decode("utf-8", errors="replace")
            try:
                rel = full.relative_to(root).as_posix()
            except ValueError:
                rel = full.name
            files.append(_make_source_file(rel, text, path=full))
            count += 1
    return files, notes


def _http_get(url: str, max_bytes: int = MAX_URL_BYTES) -> tuple[str, str]:
    if not re.match(r"^https?://", url, re.I):
        raise UnderstandError("只支持 http:// 或 https:// 开头的网址")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "agent-router-understand/0.1",
            "Accept": "text/html,application/xhtml+xml,application/javascript,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read(max_bytes + 1)
            final_url = resp.geturl() or url
            charset = None
            try:
                charset = resp.headers.get_content_charset()
            except Exception:
                charset = None
    except urllib.error.HTTPError as exc:
        raise UnderstandError(f"网址打不开：HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise UnderstandError(f"网址打不开：{_truncate(reason, 120)}") from exc
    except Exception as exc:
        raise UnderstandError(f"网址打不开：{_truncate(exc, 120)}") from exc
    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    try:
        text = raw.decode(charset or "utf-8", errors="replace")
    except LookupError:
        text = raw.decode("utf-8", errors="replace")
    return text, final_url


def _fetch_url_target(target: str) -> tuple[list[SourceFile], list[str]]:
    html_text, final_url = _http_get(target)
    files: list[SourceFile] = [
        _make_source_file("index.html", html_text, url=final_url)
    ]
    notes: list[str] = []
    base = urllib.parse.urlsplit(final_url)
    seen: set[str] = set()
    script_re = re.compile(
        r"<script\b[^>]*\bsrc\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>]+))",
        re.I,
    )
    fetched = 0
    for m in script_re.finditer(html_text):
        src = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if not src or src.startswith("data:"):
            continue
        script_url = urllib.parse.urljoin(final_url, src)
        parts = urllib.parse.urlsplit(script_url)
        if parts.scheme not in ("http", "https") or parts.netloc != base.netloc:
            continue  # 只抓同域脚本
        if script_url in seen:
            continue
        seen.add(script_url)
        if fetched >= MAX_URL_SCRIPTS:
            notes.append(f"同域脚本太多，只抓了前 {MAX_URL_SCRIPTS} 个")
            break
        try:
            js_text, js_final = _http_get(script_url)
        except UnderstandError:
            continue
        fetched += 1
        rel = urllib.parse.urlsplit(js_final).path.rsplit("/", 1)[-1] or f"script{fetched}.js"
        if not rel.endswith((".js", ".mjs", ".cjs")):
            rel += ".js"
        files.append(_make_source_file(rel, js_text, url=js_final))
    return files, notes


def _load_target(target: str) -> tuple[list[SourceFile], str, list[str]]:
    """返回 (文件列表, 目标类型, 提示列表)。"""
    target = str(target or "").strip()
    if not target:
        raise UnderstandError("请填写要分析的文件路径或网址")
    if re.match(r"^https?://", target, re.I):
        files, notes = _fetch_url_target(target)
        return files, "url", notes
    lower = target.lower()
    for ext in _UNSUPPORTED_BIN_EXTS:
        if lower.endswith(ext):
            raise UnderstandError(
                "这一版支持 Electron 目录、网页目录、单个 js/html 文件和 APK；exe 和原生二进制暂不支持"
            )
    path = Path(target).expanduser()
    try:
        exists = path.exists()
    except OSError as exc:
        raise UnderstandError(f"路径读不了：{_truncate(exc, 120)}") from exc
    if not exists:
        raise UnderstandError(f"找不到这个路径：{target}")
    if path.is_file():
        ext = path.suffix.lower()
        if ext in _UNSUPPORTED_BIN_EXTS:
            raise UnderstandError(
                "这一版支持 Electron 目录、网页目录、单个 js/html 文件和 APK；exe 和原生二进制暂不支持"
            )
        if ext not in (_JS_EXTS | _HTML_EXTS):
            raise UnderstandError(
                "这一版只能分析 Electron 目录、网页目录、单个 js/html 文件或 APK 文件"
            )
        try:
            with path.open("rb") as fh:
                raw = fh.read(MAX_FILE_BYTES + 1)
        except OSError as exc:
            raise UnderstandError(f"文件读不了：{target}（{_truncate(exc, 80)}）") from exc
        truncated = len(raw) > MAX_FILE_BYTES
        raw = raw[:MAX_FILE_BYTES]
        text = raw.decode("utf-8", errors="replace")
        file = _make_source_file(path.name, text, path=path)
        notes = ["文件超过 512KB，只分析了前面部分"] if truncated else []
        return [file], "single_file", notes
    if path.is_dir():
        files, notes = _scan_local_dir(path)
        return files, "dir", notes
    raise UnderstandError("这个路径既不是文件也不是文件夹")


# ---------------------------------------------------------------------------
# 静态扫描规则
# ---------------------------------------------------------------------------


_ATTR_RE = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")


def _attrs_of(attr_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _ATTR_RE.finditer(attr_text or ""):
        key = m.group(1).lower()
        val = m.group(2)
        if val is None:
            val = m.group(3)
        if val is None:
            val = m.group(4) or ""
        out[key] = html.unescape(val)
    return out


def _parse_buttons(files: list[SourceFile]) -> list[dict]:
    buttons: list[dict] = []
    button_re = re.compile(r"<button\b([^>]*)>(.*?)</button\s*>", re.I | re.S)
    input_re = re.compile(r"<input\b([^>]*)>", re.I)
    for file in files:
        if file.kind != "html":
            continue
        for m in button_re.finditer(file.text):
            attrs = _attrs_of(m.group(1))
            inner = re.sub(r"<[^>]+>", " ", m.group(2) or "")
            inner = re.sub(r"\s+", " ", html.unescape(inner)).strip()
            label = inner or attrs.get("aria-label") or attrs.get("title") or attrs.get("id") or "按钮"
            buttons.append(
                {
                    "id": attrs.get("id", ""),
                    "label": _truncate(label, 40),
                    "file": file,
                    "line": _line_of(file.text, m.start()),
                    "onclick": attrs.get("onclick", ""),
                }
            )
        for m in input_re.finditer(file.text):
            attrs = _attrs_of(m.group(1))
            input_type = attrs.get("type", "").lower()
            if input_type not in ("button", "submit", "reset") and "onclick" not in attrs:
                continue
            label = attrs.get("value") or attrs.get("aria-label") or attrs.get("id") or "按钮"
            buttons.append(
                {
                    "id": attrs.get("id", ""),
                    "label": _truncate(label, 40),
                    "file": file,
                    "line": _line_of(file.text, m.start()),
                    "onclick": attrs.get("onclick", ""),
                }
            )
    return buttons


def _find_button_for_selector(buttons: list[dict], selector_id: str, var_name: str = "") -> dict | None:
    if selector_id:
        for btn in buttons:
            if btn.get("id") == selector_id:
                return btn
        return None
    if var_name:
        for btn in buttons:
            if btn.get("id") and btn.get("id").lower() == var_name.lower():
                return btn
    return None


def _var_bindings(files: list[SourceFile]) -> list[tuple[SourceFile, str, str]]:
    """找 const btn = document.getElementById('btn') / $('#btn') 这类变量绑定。"""
    pat = re.compile(
        r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:"
        r"(?:document\s*\.\s*)?"
        r"(?:getElementById\s*\(\s*(['\"])([^'\"]+)\2\s*\)|"
        r"querySelector\s*\(\s*(['\"])#([^'\"\s]+)\4\s*\))|"
        r"(?:\$|jQuery)\s*\(\s*(['\"])#([^'\"\s]+)\6\s*\))"
    )
    out: list[tuple[SourceFile, str, str]] = []
    for file in files:
        if file.kind != "js":
            continue
        for m in pat.finditer(file.text):
            var = m.group(1)
            target_id = m.group(3) or m.group(5) or m.group(7) or ""
            if target_id:
                out.append((file, var, target_id))
    return out


def _split_top_level(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """按顶层逗号切分区间（忽略字符串、注释和括号内部）。"""
    segments: list[tuple[int, int]] = []
    seg_start = start
    depth = 0
    i = start
    while i < end:
        ch = text[i]
        if ch in ("'", '"', "`"):
            i = min(_skip_string(text, i), end)
            continue
        if text.startswith("//", i):
            j = text.find("\n", i + 2, end)
            i = end if j < 0 else j + 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2, end)
            i = end if j < 0 else j + 2
            continue
        if ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            segments.append((seg_start, i))
            seg_start = i + 1
        i += 1
    if seg_start < end:
        segments.append((seg_start, end))
    return segments


def _find_bridge_methods(files: list[SourceFile]) -> dict[tuple[str, str], dict]:
    """解析 contextBridge.exposeInMainWorld('api', { fn: (...) => ipcRenderer.send('chan', ...) })。

    建立 (对象名, 方法名) → {channel, ipc_method, file, line, pos} 映射。
    """
    methods: dict[tuple[str, str], dict] = {}
    bridge_re = re.compile(
        r"contextBridge\s*\.\s*exposeInMainWorld\s*\(\s*(['\"])([^'\"]+)\1\s*,"
    )
    ipc_in_value = re.compile(
        r"\bipcRenderer\s*\.\s*(send|sendSync|invoke|sendTo)\s*"
        r"\(\s*(['\"`])([^'\"`]+)\2"
    )
    for file in files:
        if file.kind != "js":
            continue
        for m in bridge_re.finditer(file.text):
            api_name = m.group(2)
            brace = _skip_ws_comments(file.text, m.end())
            if brace >= len(file.text) or file.text[brace] != "{":
                continue
            brace_end = _match_pair(file.text, brace)
            if brace_end < 0:
                continue
            for seg_start, seg_end in _split_top_level(file.text, brace + 1, brace_end):
                lead = _skip_ws_comments(file.text, seg_start)
                if lead >= seg_end:
                    continue
                km = re.match(
                    r"(?:async\s+)?(?:(['\"])([^'\"]+)\1|([A-Za-z_$][\w$]*))\s*",
                    file.text[lead:seg_end],
                )
                if not km:
                    continue
                method_name = km.group(2) or km.group(3) or ""
                if not method_name:
                    continue
                after = lead + km.end()
                next_pos = _skip_ws_comments(file.text, after)
                if next_pos < seg_end and file.text[next_pos] == ":":
                    value_start = next_pos + 1
                elif next_pos < seg_end and file.text[next_pos] == "(":
                    value_start = next_pos  # 方法简写：fn(args) { ... }
                else:
                    continue
                im = ipc_in_value.search(file.text, value_start, seg_end)
                if not im:
                    continue
                key = (api_name, method_name)
                if key in methods:
                    continue
                methods[key] = {
                    "api": api_name,
                    "method": method_name,
                    "channel": im.group(3),
                    "ipc_method": im.group(1),
                    "file": file,
                    "line": _line_of(file.text, im.start()),
                    "pos": im.start(),
                }
    return methods


def _find_bridge_sends(
    file: SourceFile,
    start: int,
    end: int,
    bridge_methods: dict[tuple[str, str], dict],
) -> list[dict]:
    """在渲染进程代码区间里找 window.api.fn(...) / api.fn(...) 调用。"""
    out: list[dict] = []
    if not bridge_methods:
        return out
    region = file.text[start:end]
    for (api_name, method_name), info in bridge_methods.items():
        api_esc = re.escape(api_name)
        method_esc = re.escape(method_name)
        patterns = (
            rf"\bwindow\s*\.\s*{api_esc}\s*\.\s*{method_esc}\s*\(",
            rf"(?<![\w$.]){api_esc}\s*\.\s*{method_esc}\s*\(",
        )
        seen: set[int] = set()
        for pat in patterns:
            for mm in re.finditer(pat, region):
                abs_pos = start + mm.start()
                if abs_pos in seen:
                    continue
                seen.add(abs_pos)
                line = _line_of(file.text, abs_pos)
                out.append(
                    {
                        "bridge": True,
                        "api": api_name,
                        "bridge_method": method_name,
                        "display": f"window.{api_name}.{method_name}",
                        "ipc_method": info["ipc_method"],
                        "channel": info["channel"],
                        "bridge_file": info["file"],
                        "bridge_line": info["line"],
                        "file": file,
                        "line": line,
                        "pos": abs_pos,
                        "snippet": _snippet_of(file, line),
                    }
                )
    out.sort(key=lambda item: item["pos"])
    return out


def _find_sends(
    file: SourceFile,
    start: int,
    end: int,
    bridge_methods: dict[tuple[str, str], dict],
) -> list[dict]:
    """直接 ipcRenderer 调用 + contextBridge 暴露的 window.api.* 调用。"""
    sends: list[dict] = []
    for item in _find_ipc_sends(file, start, end):
        item = dict(item)
        item["bridge"] = False
        sends.append(item)
    sends.extend(_find_bridge_sends(file, start, end, bridge_methods))
    sends.sort(key=lambda item: item.get("pos", 0))
    return sends


def _find_local_calls(file: SourceFile, start: int, end: int) -> list[tuple[str, int]]:
    """找区间里调用的本地函数名（忽略 obj.method(...) 与关键字）。"""
    pat = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(")
    skip = {
        "if", "for", "while", "switch", "catch", "function", "return", "typeof",
        "new", "await", "async", "do", "else", "try", "with", "throw", "var",
        "let", "const", "class", "super", "this", "import", "require",
    }
    out: list[tuple[str, int]] = []
    for m in pat.finditer(file.text, start, end):
        name = m.group(1)
        if name in skip:
            continue
        out.append((name, m.start()))
    return out


def _scan_effects(
    files: list[SourceFile],
    body_file: SourceFile,
    body_start: int,
    body_end: int,
    bridge_methods: dict[tuple[str, str], dict],
    max_depth: int = 3,
) -> dict:
    """扫描一段处理函数体（含它调用到的本地小函数）里的写文件、IPC 发送和本地存储。"""
    writes: list[dict] = []
    sends: list[dict] = []
    storages: list[dict] = []
    seen_effects: set[tuple] = set()
    seen_funcs: set[tuple] = set()

    def visit(file: SourceFile, start: int, end: int, call_path: list[dict], depth: int) -> None:
        for w in _find_writes(file, start, end):
            key = ("w", file.rel, w["line"], w["fn"], w["path"])
            if key in seen_effects:
                continue
            seen_effects.add(key)
            item = dict(w)
            item["call_path"] = list(call_path)
            writes.append(item)
        for s in _find_sends(file, start, end, bridge_methods):
            key = ("s", file.rel, s["line"], s.get("channel"), s.get("display") or s.get("method"))
            if key in seen_effects:
                continue
            seen_effects.add(key)
            item = dict(s)
            item["call_path"] = list(call_path)
            sends.append(item)
        for st in _find_storage(file, start, end):
            key = ("st", file.rel, st["line"], st["method"], st["key"])
            if key in seen_effects:
                continue
            seen_effects.add(key)
            item = dict(st)
            item["call_path"] = list(call_path)
            storages.append(item)
        if depth >= max_depth:
            return
        for name, pos in _find_local_calls(file, start, end):
            resolved = _find_function_body(name, files)
            if not resolved:
                continue
            f_file, f_start, f_end = resolved
            fkey = (name, f_file.rel, f_start)
            if fkey in seen_funcs:
                continue
            seen_funcs.add(fkey)
            call_info = {
                "name": name,
                "file": file,
                "line": _line_of(file.text, pos),
                "def_file": f_file,
                "def_line": _line_of(f_file.text, f_start),
            }
            visit(f_file, f_start, f_end, call_path + [call_info], depth + 1)

    visit(body_file, body_start, body_end, [], 0)
    return {"writes": writes, "sends": sends, "storages": storages}


def _find_writes(file: SourceFile, start: int, end: int) -> list[dict]:
    fn_re = re.compile(
        r"(?:\bfs\s*\.\s*(?:promises\s*\.\s*)?|\b(?:fse|fsPromises)\s*\.\s*)?"
        r"\b(writeFileSync|writeFile|appendFileSync|appendFile|createWriteStream|writeSync)\s*\("
    )
    out: list[dict] = []
    text = file.text
    for m in fn_re.finditer(text, start, end):
        open_paren = m.end() - 1
        close_paren = _match_pair(text, open_paren)
        if close_paren < 0:
            close_paren = end
        args = text[open_paren + 1:close_paren]
        first = _first_arg(args)
        expr, label = _extract_path_expr(first, file)
        fn = m.group(1)
        op = "write" if fn in ("writeFileSync", "writeFile", "writeSync", "createWriteStream") else "append"
        out.append(
            {
                "op": op,
                "fn": fn,
                "path": label,
                "expr": expr,
                "file": file,
                "line": _line_of(text, m.start()),
                "pos": m.start(),
                "snippet": _snippet_of(file, _line_of(text, m.start())),
            }
        )

    def add_store_or_db(pos: int, close_end: int, fn: str, label: str, expr: str) -> None:
        if pos < start or pos >= end:
            return
        if any(item["pos"] == pos and item["fn"] == fn for item in out):
            return
        line = _line_of(text, pos)
        out.append(
            {
                "op": "write",
                "fn": fn,
                "path": label,
                "expr": _truncate(expr, 120),
                "file": file,
                "line": line,
                "pos": pos,
                "snippet": _snippet_of(file, line),
            }
        )

    # electron-store: const store = new Store(...); store.set('key', value)
    store_vars: set[str] = set()
    for m in re.finditer(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*new\s+(?:ElectronStore|Store)\s*\(",
        text,
    ):
        store_vars.add(m.group(1))
    for var in store_vars:
        for m in re.compile(r"\b" + re.escape(var) + r"\s*\.\s*set\s*\(").finditer(text, start, end):
            open_paren = m.end() - 1
            close_paren = _match_pair(text, open_paren)
            if close_paren < 0:
                close_paren = end
            args = text[open_paren + 1:close_paren]
            add_store_or_db(
                m.start(), close_paren, "store.set", "electron-store",
                f"{var}.set({_truncate(args, 80)})",
            )
    for m in re.compile(
        r"\bnew\s+(?:ElectronStore|Store)\s*\([^)]*\)\s*\.\s*set\s*\("
    ).finditer(text, start, end):
        add_store_or_db(
            m.start(), m.end(), "store.set", "electron-store",
            _truncate(m.group(0), 80),
        )

    # better-sqlite3: const db = new Database('app.db'); db.prepare('INSERT ...').run(...) / db.exec(...)
    db_vars: dict[str, str] = {}
    for m in re.finditer(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*new\s+Database\s*\(\s*(?:([`'\"])([^`'\"]+)\2)?",
        text,
    ):
        db_vars[m.group(1)] = m.group(3) or "SQLite 数据库"
    for var, db_label in db_vars.items():
        esc = re.escape(var)
        # db.prepare(...).run(...)
        for m in re.compile(r"\b" + esc + r"\s*\.\s*prepare\s*\(").finditer(text, start, end):
            p = m.end() - 1
            close_p = _match_pair(text, p)
            if close_p < 0:
                continue
            tail = _skip_ws_comments(text, close_p + 1)
            run_m = re.match(r"\.\s*(run|get|all)\s*\(", text[tail:])
            if run_m:
                stmt = text[p + 1:close_p]
                if run_m.group(1) == "run" or re.search(
                    r"\b(INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER)\b", stmt, re.I
                ):
                    add_store_or_db(
                        tail if tail < end else m.start(), close_p, "better-sqlite3.run",
                        db_label, _truncate(text[m.start():tail + len(run_m.group(0))], 80),
                    )
        # db.run(...) / db.exec(...)
        for m in re.compile(r"\b" + esc + r"\s*\.\s*(run|exec)\s*\(").finditer(text, start, end):
            open_paren = m.end() - 1
            close_p = _match_pair(text, open_paren)
            if close_p < 0:
                close_p = end
            add_store_or_db(
                m.start(), close_p, f"better-sqlite3.{m.group(1)}", db_label,
                _truncate(text[m.start():close_p + 1], 80),
            )
    out.sort(key=lambda item: item["pos"])
    return out


def _find_reads(file: SourceFile) -> list[dict]:
    fn_re = re.compile(
        r"(?:\bfs\s*\.\s*(?:promises\s*\.\s*)?|\b(?:fse|fsPromises)\s*\.\s*)?"
        r"\b(readFileSync|readFile|createReadStream)\s*\("
    )
    out: list[dict] = []
    for m in fn_re.finditer(file.text):
        open_paren = m.end() - 1
        close_paren = _match_pair(file.text, open_paren)
        if close_paren < 0:
            close_paren = len(file.text)
        args = file.text[open_paren + 1:close_paren]
        first = _first_arg(args)
        expr, label = _extract_path_expr(first, file)
        out.append(
            {
                "op": "read",
                "fn": m.group(1),
                "path": label,
                "expr": expr,
                "file": file,
                "line": _line_of(file.text, m.start()),
                "pos": m.start(),
            }
        )
    return out


def _find_ipc_sends(file: SourceFile, start: int, end: int) -> list[dict]:
    pat = re.compile(
        r"\bipcRenderer\s*\.\s*(send|sendSync|invoke|sendTo)\s*\(\s*(['\"])([^'\"]+)\2"
    )
    out: list[dict] = []
    for m in pat.finditer(file.text, start, end):
        out.append(
            {
                "method": m.group(1),
                "channel": m.group(3),
                "file": file,
                "line": _line_of(file.text, m.start()),
                "pos": m.start(),
                "snippet": _snippet_of(file, _line_of(file.text, m.start())),
            }
        )
    return out


def _find_ipc_main_all(files: list[SourceFile]) -> tuple[list[dict], list[dict]]:
    """返回 (handlers, broken_notes)。"""
    pat = re.compile(
        r"\bipcMain\s*\.\s*(on|once|handle|handleOnce)\s*\(\s*(['\"])([^'\"]+)\2\s*,"
    )
    handlers: list[dict] = []
    broken: list[dict] = []
    for file in files:
        if file.kind != "js":
            continue
        for m in pat.finditer(file.text):
            channel = m.group(3)
            method = m.group(1)
            line = _line_of(file.text, m.start())
            parsed = _parse_callback_at(file.text, m.end())
            body_file = None
            body_start = body_end = -1
            if parsed:
                if parsed[0] in ("body", "expr"):
                    body_file = file
                    body_start, body_end = parsed[1], parsed[2]
                elif parsed[0] == "ref":
                    resolved = _find_function_body(parsed[1], files)
                    if resolved:
                        body_file, body_start, body_end = resolved
                elif parsed[0] == "broken":
                    broken.append({"file": file, "line": line})
            handlers.append(
                {
                    "channel": channel,
                    "method": method,
                    "file": file,
                    "line": line,
                    "body_file": body_file,
                    "body_start": body_start,
                    "body_end": body_end,
                    "snippet": _snippet_of(file, line),
                }
            )
    return handlers, broken


def _find_storage(file: SourceFile, start: int, end: int) -> list[dict]:
    pat = re.compile(
        r"\blocalStorage\s*\.\s*(setItem|removeItem|clear)\s*\("
        r"(?:\s*(['\"])([^'\"]*)\2)?"
    )
    out: list[dict] = []
    for m in pat.finditer(file.text, start, end):
        out.append(
            {
                "method": m.group(1),
                "key": m.group(3) or "",
                "file": file,
                "line": _line_of(file.text, m.start()),
            }
        )
    return out


def _selector_from_prefix(prefix: str, file: SourceFile,
                          var_bindings: list[tuple[SourceFile, str, str]]) -> tuple[str, str]:
    """从绑定调用前面的接收者文本推断按钮 id / 变量名。"""
    tail = prefix[-400:]
    direct = re.search(
        r"(?:getElementById|querySelector)\s*\(\s*(['\"])(#?)([^'\"]+)\1\s*\)\s*$",
        tail,
    )
    if direct:
        raw_id = direct.group(3).strip()
        if raw_id.startswith("#"):
            raw_id = raw_id[1:]
        if raw_id and not raw_id.startswith("."):
            return raw_id, ""
    jq = re.search(
        r"(?:\$|jQuery)\s*\(\s*(['\"])#([^'\"\s]+)\1\s*\)\s*$",
        tail,
    )
    if jq:
        return jq.group(2).strip(), ""
    var_m = re.search(r"([A-Za-z_$][\w$]*)\s*$", tail)
    if not var_m:
        return "", ""
    var_name = var_m.group(1)
    if var_name in ("document", "window", "body"):
        return "", ""
    found_id = ""
    for bind_file, var, tid in var_bindings:
        if var == var_name and (bind_file is file or not found_id):
            found_id = tid
            if bind_file is file:
                break
    return found_id, var_name


def _find_click_handlers(files: list[SourceFile], buttons: list[dict],
                         var_bindings: list[tuple[SourceFile, str, str]]):
    """找出 click 监听及其回调体，返回 (items, broken_notes)。

    支持 addEventListener('click', ...)、$('#id').click(fn) /
    $('#id').on('click', fn)、el.onclick = fn。
    """
    binding_res = (
        (re.compile(r"\.\s*addEventListener\s*\(\s*(['\"])click\1\s*,", re.I), "click_listener"),
        (re.compile(r"\.\s*on\s*\(\s*(['\"])click\1\s*,", re.I), "jquery_on"),
        (re.compile(r"\.\s*click\s*\(", re.I), "jquery_click"),
        (re.compile(r"\.\s*onclick\s*=\s*", re.I), "onclick_prop"),
    )
    out: list[dict] = []
    broken: list[dict] = []
    for file in files:
        if file.kind != "js":
            continue
        seen_bindings: set[int] = set()
        for click_re, kind in binding_res:
            for m in click_re.finditer(file.text):
                if kind == "jquery_click" and file.text[max(0, m.start() - 10):m.start()].rstrip().endswith("addEventListener("):
                    continue
                key = m.start()
                if key in seen_bindings:
                    continue
                prefix = file.text[max(0, m.start() - 400):m.start()]
                selector_id, var_name = _selector_from_prefix(prefix, file, var_bindings)
                button = _find_button_for_selector(buttons, selector_id, var_name)
                if button is None:
                    continue
                parsed = _parse_callback_at(file.text, m.end())
                if not parsed:
                    continue
                if parsed[0] == "broken":
                    broken.append({"file": file, "line": _line_of(file.text, m.start())})
                    continue
                seen_bindings.add(key)
                body_file = file
                body_start = body_end = -1
                if parsed[0] in ("body", "expr"):
                    body_start, body_end = parsed[1], parsed[2]
                elif parsed[0] == "ref":
                    resolved = _find_function_body(parsed[1], files)
                    if not resolved:
                        out.append(
                            {
                                "file": file,
                                "handler_line": _line_of(file.text, m.start()),
                                "button": button,
                                "body_file": None,
                                "body_start": -1,
                                "body_end": -1,
                                "ref_name": parsed[1],
                                "handler_kind": kind,
                            }
                        )
                        continue
                    body_file, body_start, body_end = resolved
                out.append(
                    {
                        "file": file,
                        "handler_line": _line_of(file.text, m.start()),
                        "button": button,
                        "body_file": body_file,
                        "body_start": body_start,
                        "body_end": body_end,
                        "ref_name": "",
                        "handler_kind": kind,
                    }
                )
    # HTML 内联 onclick="fn()" / onclick="window.api.save(...)"
    for button in buttons:
        code = (button.get("onclick") or "").strip()
        if not code:
            continue
        m_call = re.search(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(", code)
        resolved = _find_function_body(m_call.group(1), files) if m_call else None
        if resolved:
            func_file, f_start, f_end = resolved
            out.append(
                {
                    "file": button["file"],
                    "handler_line": button["line"],
                    "button": button,
                    "body_file": func_file,
                    "body_start": f_start,
                    "body_end": f_end,
                    "ref_name": "",
                    "handler_kind": "inline_onclick",
                    "inline_call": {
                        "name": m_call.group(1),
                        "file": func_file,
                        "line": _line_of(func_file.text, f_start),
                    },
                }
            )
        else:
            out.append(
                {
                    "file": button["file"],
                    "handler_line": button["line"],
                    "button": button,
                    "body_file": None,
                    "body_start": -1,
                    "body_end": -1,
                    "ref_name": "",
                    "handler_kind": "inline_onclick",
                    "inline_code": code,
                }
            )
    return out, broken


def _find_network_urls(files: list[SourceFile]) -> list[dict]:
    pat = re.compile(r"https?://[^\s'\"`<>)\]},;]+", re.I)
    seen: set[str] = set()
    out: list[dict] = []
    for file in files:
        if file.kind not in ("js", "html"):
            continue
        for m in pat.finditer(file.text):
            url = m.group(0).rstrip(".,;:")
            if not url or url in seen:
                continue
            if "www.w3.org/" in url or "schemas." in url:
                continue  # XML 命名空间不是联网地址
            seen.add(url)
            out.append(
                {
                    "url": url,
                    "file": file,
                    "line": _line_of(file.text, m.start()),
                    "source": _source_at(file, m.start()),
                }
            )
            if len(out) >= MAX_LIST_ITEMS:
                return out
    return out


def _find_registry_or_autostart(files: list[SourceFile]) -> list[dict]:
    pat = re.compile(
        r"\b(registry|HKCU|HKLM|reg\s+add|setLoginItemSettings|openAtLogin|"
        r"autoStart|autostart|schtasks|LaunchAgents)\b",
        re.I,
    )
    out: list[dict] = []
    for file in files:
        if file.kind not in ("js", "html"):
            continue
        for m in pat.finditer(file.text):
            line = _line_of(file.text, m.start())
            out.append(
                {
                    "keyword": m.group(0),
                    "file": file,
                    "line": line,
                    "source": _source_at(file, m.start()),
                }
            )
            if len(out) >= 10:
                return out
    return out


def _js_files(files: list[SourceFile]) -> list[SourceFile]:
    return [f for f in files if f.kind == "js"]


# ---------------------------------------------------------------------------
# T24a APK 分析：解析 jadx 导出目录的纯函数（不依赖 jadx，方便单测）
# ---------------------------------------------------------------------------


_ANDROID_NS = "{http://schemas.android.com/apk/res/android}"

# 常见权限的白话解释：键用权限名最后一段（大写下划线）
_PERMISSION_EXPLANATIONS = {
    "CAMERA": "相机（可以拍照、录像）",
    "RECORD_AUDIO": "麦克风（可以录音）",
    "ACCESS_FINE_LOCATION": "精确定位",
    "ACCESS_COARSE_LOCATION": "大致定位",
    "ACCESS_BACKGROUND_LOCATION": "后台定位",
    "ACCESS_MEDIA_LOCATION": "读取照片里的位置信息",
    "READ_CONTACTS": "读取通讯录",
    "WRITE_CONTACTS": "修改通讯录",
    "GET_ACCOUNTS": "读取设备上的账号列表",
    "READ_SMS": "读取短信",
    "SEND_SMS": "发送短信",
    "RECEIVE_SMS": "接收短信",
    "RECEIVE_MMS": "接收彩信",
    "READ_MMS": "读取彩信",
    "READ_EXTERNAL_STORAGE": "读取存储（照片、文件等）",
    "WRITE_EXTERNAL_STORAGE": "写入存储（保存文件）",
    "MANAGE_EXTERNAL_STORAGE": "管理全部文件",
    "READ_MEDIA_IMAGES": "读取图片",
    "READ_MEDIA_VIDEO": "读取视频",
    "READ_MEDIA_AUDIO": "读取音频",
    "READ_PHONE_STATE": "读取电话状态（设备号、通话状态等）",
    "READ_PHONE_NUMBERS": "读取本机电话号码",
    "CALL_PHONE": "直接拨打电话",
    "READ_CALL_LOG": "读取通话记录",
    "WRITE_CALL_LOG": "修改通话记录",
    "READ_CALENDAR": "读取日历",
    "WRITE_CALENDAR": "修改日历",
    "SYSTEM_ALERT_WINDOW": "悬浮窗（显示在其他应用上面）",
    "REQUEST_INSTALL_PACKAGES": "安装应用",
    "INSTALL_SHORTCUT": "创建桌面快捷方式",
    "ACCESS_NETWORK_STATE": "读取网络状态",
    "CHANGE_NETWORK_STATE": "切换网络状态",
    "ACCESS_WIFI_STATE": "读取 Wi-Fi 状态",
    "CHANGE_WIFI_STATE": "开关或修改 Wi-Fi",
    "INTERNET": "访问网络",
    "BLUETOOTH": "使用蓝牙",
    "BLUETOOTH_ADMIN": "管理蓝牙",
    "BLUETOOTH_CONNECT": "连接蓝牙设备",
    "BLUETOOTH_SCAN": "扫描蓝牙设备",
    "VIBRATE": "振动",
    "WAKE_LOCK": "保持屏幕或 CPU 唤醒",
    "FOREGROUND_SERVICE": "运行前台服务",
    "POST_NOTIFICATIONS": "发送通知",
    "QUERY_ALL_PACKAGES": "读取设备上已安装的应用列表",
    "RECEIVE_BOOT_COMPLETED": "开机时自动启动",
    "REQUEST_IGNORE_BATTERY_OPTIMIZATIONS": "忽略电池优化",
    "USE_BIOMETRIC": "指纹/生物识别",
    "USE_FINGERPRINT": "指纹识别",
    "BODY_SENSORS": "身体传感器",
    "ACTIVITY_RECOGNITION": "识别运动状态",
    "NFC": "NFC 近场通信",
    "EXPAND_STATUS_BAR": "展开状态栏",
    "ACCESS_WIFI_MULTICAST_STATE": "使用 Wi-Fi 组播",
    "REORDER_TASKS": "调整任务顺序",
    "KILL_BACKGROUND_PROCESSES": "结束后台进程",
    "WRITE_SETTINGS": "修改系统设置",
    "READ_LOGS": "读取系统日志",
    "DUMP": "读取系统调试信息",
}


def explain_permission(permission: str) -> str:
    """常见权限给中文白话解释；不认识的返回空字符串（调用方原样展示权限名）。"""
    raw = str(permission or "").strip()
    if not raw:
        return ""
    short = raw.rsplit(".", 1)[-1].upper()
    return _PERMISSION_EXPLANATIONS.get(short, "")


def _local_tag(tag: Any) -> str:
    return str(tag or "").rsplit("}", 1)[-1]


def _android_attr(el: Any, name: str) -> str:
    """取 android:xxx 属性，兼容带命名空间和测试里不带前缀的写法。"""
    attrib = getattr(el, "attrib", {}) or {}
    for key in (_ANDROID_NS + name, "android:" + name, name):
        if key in attrib:
            return str(attrib.get(key) or "")
    return ""


def _android_attr_raw(el: Any, name: str) -> str | None:
    attrib = getattr(el, "attrib", {}) or {}
    for key in (_ANDROID_NS + name, "android:" + name, name):
        if key in attrib:
            return str(attrib.get(key) or "")
    return None


def _letter_tag_line(lines: list[str], needle: str, default: int = 1) -> int:
    if not needle:
        return default
    for idx, line in enumerate(lines, 1):
        if needle in line:
            return idx
    return default


def _full_component_name(package: str, raw_name: str) -> str:
    raw = str(raw_name or "").strip()
    if not raw:
        return ""
    if raw.startswith("."):
        return (package + raw) if package else raw
    if "." in raw:
        return raw
    return f"{package}.{raw}" if package else raw


def is_component_exported(
    comp_type: str,
    exported_attr: str | None,
    has_intent_filter: bool,
    target_sdk: Any = None,
) -> bool:
    """按 Android 规则判断组件是否导出（exported=true 时别的 App 可以唤起它）。"""
    raw = str(exported_attr).strip().lower() if exported_attr is not None else ""
    if raw == "true":
        return True
    if raw == "false":
        return False
    ctype = str(comp_type or "").strip().lower()
    if ctype == "provider":
        # Provider 在旧版本（targetSdk <= 16）默认导出，之后默认不导出
        try:
            return int(str(target_sdk).strip()) <= 16 if target_sdk not in (None, "") else False
        except (TypeError, ValueError):
            return False
    # Activity / Service / Receiver：有 intent-filter 默认导出，没有则默认不导出
    return bool(has_intent_filter)


def _parse_attrs_regex(attr_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    pat = re.compile(r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
    for m in pat.finditer(attr_text or ""):
        key = m.group(1)
        val = m.group(2) if m.group(2) is not None else (m.group(3) or "")
        out[key] = html.unescape(val)
    return out


def _attrs_get(attrs: dict[str, str], name: str) -> str:
    for key in (_ANDROID_NS + name, "android:" + name, name):
        if key in attrs:
            return attrs.get(key, "")
    return ""


def _parse_manifest_regex(manifest_text: str) -> dict:
    """XML 解析失败时的兜底：用正则粗略抽出清单信息。"""
    lines = manifest_text.splitlines()
    result: dict[str, Any] = {
        "package": "",
        "version_name": "",
        "version_code": "",
        "min_sdk": "",
        "target_sdk": "",
        "app_name_raw": "",
        "permissions": [],
        "permission_lines": {},
        "components": [],
        "launcher": "",
        "lines": {},
    }
    m = re.search(r"<manifest\b([^>]*)>", manifest_text, re.S)
    if m:
        attrs = _parse_attrs_regex(m.group(1))
        result["package"] = attrs.get("package", "")
        result["version_name"] = _attrs_get(attrs, "versionName")
        result["version_code"] = _attrs_get(attrs, "versionCode")
        result["lines"]["package"] = _letter_tag_line(lines, 'package="')
        result["lines"]["versionName"] = _letter_tag_line(lines, "versionName")
        result["lines"]["versionCode"] = _letter_tag_line(lines, "versionCode")
    m = re.search(r"<uses-sdk\b([^>]*)/?>", manifest_text, re.S)
    if m:
        attrs = _parse_attrs_regex(m.group(1))
        result["min_sdk"] = _attrs_get(attrs, "minSdkVersion")
        result["target_sdk"] = _attrs_get(attrs, "targetSdkVersion")
        result["lines"]["uses-sdk"] = _letter_tag_line(lines, "<uses-sdk")
    m = re.search(r"<application\b([^>]*)>", manifest_text, re.S)
    if m:
        attrs = _parse_attrs_regex(m.group(1))
        result["app_name_raw"] = _attrs_get(attrs, "label")
        result["lines"]["application"] = _letter_tag_line(lines, "<application")
    for pm in re.finditer(r"<uses-permission(?:-sdk-\d+)?\b([^>]*)/?>", manifest_text, re.S):
        attrs = _parse_attrs_regex(pm.group(1))
        name = _attrs_get(attrs, "name")
        if name and name not in result["permissions"]:
            result["permissions"].append(name)
            result["permission_lines"][name] = _letter_tag_line(lines, name)
    target_sdk = result.get("target_sdk")
    for cm in re.finditer(
        r"<(activity-alias|activity|service|receiver|provider)\b([^>]*?)(/>|>(.*?)</\1\s*>)",
        manifest_text,
        re.S,
    ):
        ctype = cm.group(1).lower()
        attrs = _parse_attrs_regex(cm.group(2))
        inner = cm.group(4) or ""
        raw_name = _attrs_get(attrs, "name")
        target = _attrs_get(attrs, "targetActivity")
        has_if = "<intent-filter" in inner
        exported_raw = None
        for key in (_ANDROID_NS + "exported", "android:exported", "exported"):
            if key in attrs:
                exported_raw = attrs.get(key)
                break
        exported = is_component_exported(ctype, exported_raw, has_if, target_sdk)
        full_name = _full_component_name(result["package"], raw_name)
        result["components"].append(
            {
                "type": ctype,
                "name": full_name,
                "raw_name": raw_name,
                "exported": exported,
                "exported_explicit": exported_raw is not None,
                "permission": _attrs_get(attrs, "permission"),
                "has_intent_filter": has_if,
                "line": _letter_tag_line(lines, raw_name) if raw_name else _letter_tag_line(lines, f"<{ctype}"),
            }
        )
        if ctype in ("activity", "activity-alias") and has_if:
            if re.search(r'android:name\s*=\s*"android\.intent\.action\.MAIN"', inner) and re.search(
                r'android:name\s*=\s*"android\.intent\.category\.LAUNCHER"', inner
            ):
                if not result["launcher"]:
                    result["launcher"] = _full_component_name(result["package"], target) if target else full_name
    return result


def parse_apk_manifest(manifest_text: str) -> dict:
    """解析 jadx 导出目录里的 AndroidManifest.xml（纯函数，不依赖 jadx）。

    返回包名、版本、SDK、权限（去重）、组件（含 exported 判定）和启动页。
    """
    text = str(manifest_text or "")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return _parse_manifest_regex(text)

    lines = text.splitlines()
    out: dict[str, Any] = {
        "package": "",
        "version_name": "",
        "version_code": "",
        "min_sdk": "",
        "target_sdk": "",
        "app_name_raw": "",
        "permissions": [],
        "permission_lines": {},
        "components": [],
        "launcher": "",
        "lines": {},
    }
    q_pkg = root.attrib.get("package", "")
    out["package"] = q_pkg
    out["version_name"] = _android_attr(root, "versionName")
    out["version_code"] = _android_attr(root, "versionCode")
    out["lines"]["package"] = _letter_tag_line(lines, 'package="')
    out["lines"]["versionName"] = _letter_tag_line(lines, "versionName")
    out["lines"]["versionCode"] = _letter_tag_line(lines, "versionCode")

    application = None
    for el in root.iter():
        tag = _local_tag(el.tag)
        if tag == "uses-sdk":
            out["min_sdk"] = _android_attr(el, "minSdkVersion")
            out["target_sdk"] = _android_attr(el, "targetSdkVersion")
            out["lines"]["uses-sdk"] = _letter_tag_line(lines, "<uses-sdk")
        elif tag in ("uses-permission", "uses-permission-sdk-23", "uses-permission-sdk-24"):
            name = _android_attr(el, "name")
            if name and name not in out["permissions"]:
                out["permissions"].append(name)
                out["permission_lines"][name] = _letter_tag_line(lines, name)
        elif tag == "application" and application is None:
            application = el
            out["app_name_raw"] = _android_attr(el, "label")
            out["lines"]["application"] = _letter_tag_line(lines, "<application")

    target_sdk = out.get("target_sdk")
    if application is not None:
        for child in list(application):
            ctype = _local_tag(child.tag)
            if ctype not in ("activity", "activity-alias", "service", "receiver", "provider"):
                continue
            raw_name = _android_attr(child, "name")
            target = _android_attr(child, "targetActivity")
            has_if = False
            is_main_launcher = False
            for sub in list(child):
                if _local_tag(sub.tag) != "intent-filter":
                    continue
                has_if = True
                actions = []
                categories = []
                for node in list(sub):
                    ntag = _local_tag(node.tag)
                    if ntag == "action":
                        actions.append(_android_attr(node, "name"))
                    elif ntag == "category":
                        categories.append(_android_attr(node, "name"))
                if (
                    "android.intent.action.MAIN" in actions
                    and "android.intent.category.LAUNCHER" in categories
                ):
                    is_main_launcher = True
            exported_raw = _android_attr_raw(child, "exported")
            exported = is_component_exported(ctype, exported_raw, has_if, target_sdk)
            full_name = _full_component_name(out["package"], raw_name)
            out["components"].append(
                {
                    "type": ctype,
                    "name": full_name,
                    "raw_name": raw_name,
                    "exported": exported,
                    "exported_explicit": exported_raw is not None,
                    "permission": _android_attr(child, "permission"),
                    "has_intent_filter": has_if,
                    "line": _letter_tag_line(lines, raw_name) if raw_name else _letter_tag_line(lines, f"<{ctype}"),
                }
            )
            if ctype in ("activity", "activity-alias") and is_main_launcher and not out["launcher"]:
                out["launcher"] = (
                    _full_component_name(out["package"], target) if target else full_name
                )
    return out


def resolve_apk_app_name(raw_label: str, files: list[SourceFile]) -> str:
    """解析 application 的 android:label，@string/xxx 去 values 里的 strings.xml 找。"""
    raw = str(raw_label or "").strip()
    if not raw:
        return ""
    if not raw.startswith("@"):
        return raw
    if not raw.startswith("@string/"):
        return ""
    key = raw[len("@string/"):].strip()
    if not key:
        return ""
    ordered = sorted(
        files,
        key=lambda f: 0 if ("/values" in f.rel.replace("\\", "/") and f.rel.endswith(".xml")) else 1,
    )
    for file in ordered:
        if not file.rel.lower().endswith(".xml"):
            continue
        try:
            root = ET.fromstring(file.text)
            for el in root.iter():
                if _local_tag(el.tag) == "string" and str(el.attrib.get("name") or "") == key:
                    value = "".join(el.itertext()).strip()
                    if value:
                        return html.unescape(value)
        except ET.ParseError:
            pat = re.compile(
                r"<string\b[^>]*\bname\s*=\s*[\"']" + re.escape(key) + r"[\"'][^>]*>(.*?)</string\s*>",
                re.S,
            )
            m = pat.search(file.text)
            if m:
                value = re.sub(r"<[^>]+>", "", html.unescape(m.group(1))).strip()
                if value:
                    return value
    return ""


def _native_libs_from_entries(entries: list[str]) -> list[str]:
    """从 APK zip 的条目名里找 lib/*.so。"""
    out: set[str] = set()
    for name in entries or []:
        norm = str(name or "").replace("\\", "/").lstrip("/")
        low = norm.lower()
        if low.startswith("lib/") and low.endswith(".so"):
            out.add(norm)
    return sorted(out)


_HARDENING_LIB_KEYWORDS = (
    "libjiagu",
    "libsecshell",
    "libsgmain",
    "libsgsecuritybody",
    "libshell",
    "libdexhelper",
    "libprotect",
    "libtup",
    "libnesec",
    "libmobisec",
    "libbaiduprotect",
    "libddog",
    "libappguard",
    "libexecmain",
    "libdpt",
    "libmmm",
)


def detect_hardening_libs(lib_names: list[str]) -> list[str]:
    """按文件名识别常见加固壳特征库。"""
    hits: list[str] = []
    for lib in lib_names or []:
        base = Path(str(lib)).name.lower()
        if any(key in base for key in _HARDENING_LIB_KEYWORDS):
            hits.append(str(lib))
    return sorted(set(hits))


def _read_apk_zip_info(apk_path: Path) -> tuple[list[str], list[str]]:
    try:
        with zipfile.ZipFile(apk_path) as zf:
            names = zf.namelist()
    except Exception:
        return [], []
    native = _native_libs_from_entries(names)
    return native, detect_hardening_libs(native)


# 第三方库：按包名前缀识别（匹配路径里的 / 和代码里的 . 都先统一成点号）
_THIRD_PARTY_LIBS: list[tuple[str, str, tuple[str, ...]]] = [
    ("firebase", "Firebase（谷歌推送/统计）", ("com.google.firebase",)),
    ("gms", "Google Play 服务", ("com.google.android.gms",)),
    ("wechat", "微信 SDK", ("com.tencent.mm.opensdk", "com.tencent.mm.sdk", "com.tencent.mm")),
    ("alipay", "支付宝 SDK", ("com.alipay",)),
    ("umeng", "友盟统计", ("com.umeng",)),
    ("bugly", "腾讯 Bugly（崩溃上报）", ("com.tencent.bugly",)),
    ("okhttp", "OkHttp（网络库）", ("okhttp3", "com.squareup.okhttp")),
    ("okio", "Okio（IO 库）", ("okio",)),
    ("retrofit", "Retrofit（网络库）", ("retrofit2", "retrofit")),
    ("glide", "Glide（图片加载）", ("com.bumptech.glide",)),
    ("react_native", "React Native", ("com.facebook.react",)),
    ("flutter", "Flutter", ("io.flutter",)),
    ("uniapp", "uni-app（DCloud）", ("io.dcloud",)),
    ("cordova", "Cordova", ("org.apache.cordova",)),
    ("gson", "Gson（JSON 解析）", ("com.google.gson",)),
    ("fastjson", "Fastjson（JSON 解析）", ("com.alibaba.fastjson",)),
    ("eventbus", "EventBus（事件总线）", ("org.greenrobot.eventbus",)),
    ("rxjava", "RxJava（异步库）", ("io.reactivex",)),
    ("apache_http", "Apache HttpClient", ("org.apache.http",)),
    ("x5", "腾讯 X5 浏览器内核", ("com.tencent.smtt",)),
    ("tinker", "腾讯 Tinker（热更新）", ("com.tencent.tinker",)),
    ("amap", "高德地图", ("com.amap.api",)),
    ("baidu_map", "百度地图/定位", ("com.baidu.mapapi", "com.baidu.location")),
    ("tencent_map", "腾讯地图", ("com.tencent.map",)),
    ("jpush", "极光推送", ("cn.jpush", "cn.jiguang")),
    ("getui", "个推推送", ("com.igexin",)),
    ("hms", "华为 HMS", ("com.huawei.hms",)),
    ("xiaomi_push", "小米推送", ("com.xiaomi.mipush",)),
    ("weex", "Weex", ("com.taobao.weex",)),
]

_THIRD_PARTY_PREFIX_OWNER: dict[str, tuple[str, str]] = {}
for _lib_id, _lib_name, _prefixes in _THIRD_PARTY_LIBS:
    for _prefix in _prefixes:
        _THIRD_PARTY_PREFIX_OWNER[_prefix.lower()] = (_lib_id, _lib_name)

_THIRD_PARTY_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    + "|".join(
        re.escape(p)
        for p in sorted(_THIRD_PARTY_PREFIX_OWNER, key=len, reverse=True)
    )
    + r")(?![A-Za-z0-9_])",
    re.I,
)


def detect_apk_third_party_libs(files: list[SourceFile]) -> list[dict]:
    """按包名前缀识别第三方库，返回 [{id, name, prefix, file, line}]。"""
    found: dict[str, dict] = {}
    for file in files:
        rel_dotted = "." + file.rel.replace("\\", "/").replace("/", ".") + "."
        for matched_text, is_rel in ((rel_dotted, True), (file.text, False)):
            pos = 0
            while True:
                m = _THIRD_PARTY_PATTERN.search(matched_text, pos)
                if not m:
                    break
                prefix = m.group(0).lower()
                owner = _THIRD_PARTY_PREFIX_OWNER.get(prefix)
                if owner and owner[0] not in found:
                    lib_id, lib_name = owner
                    line = 1 if is_rel else _line_of(file.text, m.start())
                    found[lib_id] = {
                        "id": lib_id,
                        "name": lib_name,
                        "prefix": prefix,
                        "file": file,
                        "line": line,
                    }
                pos = m.end()
        if len(found) == len(_THIRD_PARTY_LIBS):
            break
    return [found[lib_id] for lib_id, _name, _prefixes in _THIRD_PARTY_LIBS if lib_id in found]


# 兼容更短的函数名，方便单测直接调用
detect_third_party_libs = detect_apk_third_party_libs


_APK_URL_RE = re.compile(r"https?://[^\s'\"`<>)\]},;\\]+", re.I)
_APK_IPV4_RE = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?![\d.])")


def _is_noise_url(url: str) -> bool:
    low = url.lower()
    return (
        "www.w3.org/" in low
        or "schemas." in low
        or "java.sun.com/" in low
        or "xml.org/" in low
        or "xmlpull.org/" in low
    )


def _valid_ipv4(text: str) -> bool:
    parts = text.split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not part.isdigit():
            return False
        if int(part) > 255:
            return False
    return True


def extract_apk_urls(files: list[SourceFile]) -> list[dict]:
    """从 jadx 导出的源码和资源里扫 http(s) 网址与 IPv4，去重后按首次出现顺序返回。"""
    seen: set[str] = set()
    out: list[dict] = []
    for file in files:
        url_spans: list[tuple[int, int]] = []
        for m in _APK_URL_RE.finditer(file.text):
            raw = m.group(0)
            url = raw.rstrip(".,;:")
            url_spans.append((m.start(), m.start() + len(raw)))
            if not url or _is_noise_url(url) or url in seen:
                continue
            seen.add(url)
            out.append(
                {
                    "url": url,
                    "kind": "url",
                    "file": file,
                    "line": _line_of(file.text, m.start()),
                    "source": _source_at(file, m.start()),
                }
            )
            if len(out) >= _MAX_APK_URLS:
                return out
        for m in _APK_IPV4_RE.finditer(file.text):
            ip = m.group(1)
            if any(start <= m.start() < end for start, end in url_spans):
                continue
            if not _valid_ipv4(ip) or ip in seen:
                continue
            seen.add(ip)
            out.append(
                {
                    "url": ip,
                    "kind": "ip",
                    "file": file,
                    "line": _line_of(file.text, m.start()),
                    "source": _source_at(file, m.start()),
                }
            )
            if len(out) >= _MAX_APK_URLS:
                return out
    return out


_SENSITIVE_ACTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "WebView 加载 / JS 桥",
        re.compile(
            r"\b(?:addJavascriptInterface|loadUrl|loadDataWithBaseURL|evaluateJavascript|postWebMessage)\s*\("
        ),
    ),
    (
        "读取设备标识",
        re.compile(
            r"\b(?:getDeviceId|getImei|getMeid|getSubscriberId|getSimSerialNumber|"
            r"getMacAddress|getHardwareAddress|getSerial|ANDROID_ID|getAdvertisingIdInfo)\b"
        ),
    ),
    (
        "读写文件",
        re.compile(
            r"\b(?:FileInputStream|FileOutputStream|FileReader|FileWriter|RandomAccessFile|"
            r"openFileOutput|openFileInput|createNewFile)\b|"
            r"\bFiles\s*\.\s*(?:read|write|lines|newBufferedReader|newBufferedWriter)\b|"
            r"\b(?:readBytes|writeBytes)\s*\("
        ),
    ),
    (
        "SharedPreferences",
        re.compile(r"\b(?:getSharedPreferences|getPreferences|getDefaultSharedPreferences)\b"),
    ),
    (
        "数据库",
        re.compile(
            r"\b(?:SQLiteOpenHelper|SQLiteDatabase|openOrCreateDatabase|execSQL|rawQuery|"
            r"getWritableDatabase|getReadableDatabase)\b|"
            r"\bRoom\s*\.\s*databaseBuilder\b"
        ),
    ),
    (
        "加解密",
        re.compile(
            r"\b(?:Cipher\s*\.\s*getInstance|MessageDigest\s*\.\s*getInstance|SecretKeySpec|"
            r"KeyGenerator\s*\.\s*getInstance|Mac\s*\.\s*getInstance|"
            r"KeyPairGenerator\s*\.\s*getInstance|IvParameterSpec|PBEKeySpec|"
            r"X509EncodedKeySpec)\b"
        ),
    ),
    (
        "反射",
        re.compile(
            r"\b(?:Class\s*\.\s*forName|getDeclaredMethod|getMethod|getDeclaredField|"
            r"getDeclaredConstructor|getConstructor)\b|\.invoke\s*\(|\.newInstance\s*\("
        ),
    ),
]

_APK_SENSITIVE_ANY = re.compile(
    "|".join("(?:" + p.pattern + ")" for _c, p in _SENSITIVE_ACTION_PATTERNS)
)


def scan_apk_sensitive_actions(files: list[SourceFile]) -> list[dict]:
    """扫描源码里的敏感动作，返回 [{category, file, line, code, source}]。"""
    out: list[dict] = []
    for file in files:
        ext = Path(file.rel).suffix.lower()
        if ext not in _APK_CODE_EXTS and file.kind not in ("java", "kotlin", "js", "html"):
            continue
        for idx, line in enumerate(file.lines, 1):
            if not _APK_SENSITIVE_ANY.search(line):
                continue
            for category, pattern in _SENSITIVE_ACTION_PATTERNS:
                if not pattern.search(line):
                    continue
                code = line.strip()
                if len(code) > _SNIPPET_LIMIT:
                    code = code[:_SNIPPET_LIMIT] + "…"
                out.append(
                    {
                        "category": category,
                        "file": file,
                        "line": idx,
                        "code": code,
                        "source": _source_at_line(file, idx),
                    }
                )
    return out


# ---------------------------------------------------------------------------
# APK 调用链：从启动页 Activity#onCreate 沿项目内方法调用追到敏感/WebView 落点
# ---------------------------------------------------------------------------


_JAVA_METHOD_RE = re.compile(
    r"(?m)^[ \t]*"
    r"(?:@[\w.]+(?:\([^)]*\))?[ \t]+)*"
    r"(?:(?:public|protected|private|static|final|synchronized|abstract|native|default|strictfp)[ \t]+)*"
    r"(?:<[^>\n]+>[ \t]+)?"
    r"([A-Za-z_$][\w$<>\[\],.? \t]*?)[ \t]+"
    r"([A-Za-z_$][\w$]*)[ \t]*"
    r"\([^;{}]*\)[ \t]*(?:throws[^{]+)?\{"
)

_JAVA_CALL_RE = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)[ \t]*\(")
_JAVA_CONTROL_WORDS = {
    "if", "for", "while", "switch", "catch", "return", "new", "else", "do",
    "try", "throw", "case", "super", "this", "synchronized", "assert",
    "instanceof", "class", "interface", "enum",
}


def _is_java_source(file: SourceFile) -> bool:
    return Path(file.rel).suffix.lower() in _APK_JAVA_EXTS


def _extract_java_methods(file: SourceFile) -> list[dict]:
    text = file.text
    methods: list[dict] = []
    for m in _JAVA_METHOD_RE.finditer(text):
        ret_type = m.group(1).strip()
        name = m.group(2)
        if name in _JAVA_CONTROL_WORDS or ret_type in _JAVA_CONTROL_WORDS:
            continue
        brace = m.end() - 1
        if brace < 0 or brace >= len(text) or text[brace] != "{":
            continue
        end = _match_pair(text, brace)
        if end < 0:
            continue
        methods.append(
            {
                "name": name,
                "file": file,
                "start": brace,
                "end": end,
                "line": _line_of(text, m.start()),
            }
        )
    return methods


def _find_java_class_file(files: list[SourceFile], full_name: str) -> SourceFile | None:
    target = str(full_name or "").strip().replace(".", "/")
    if not target:
        return None
    for file in files:
        if not _is_java_source(file):
            continue
        rel = file.rel.replace("\\", "/")
        for ext in (".java", ".kt"):
            if rel.endswith("/" + target + ext) or rel == target + ext:
                return file
    return None


def _sink_label_for_match(category: str, matched: str) -> str:
    low = matched.lower()
    if "loadurl" in low:
        return "WebView.loadUrl"
    if "addjavascriptinterface" in low:
        return "WebView.addJavascriptInterface"
    if "evaluatejavascript" in low:
        return "WebView.evaluateJavascript"
    if "loaddatawithbaseurl" in low:
        return "WebView.loadDataWithBaseURL"
    if "postwebmessage" in low:
        return "WebView.postWebMessage"
    if "getdeviceid" in low or "imei" in low or "android_id" in low:
        return "读取设备标识（" + matched + "）"
    if "getsharedpreferences" in low or "getpreferences" in low:
        return "SharedPreferences（" + matched + "）"
    if "cipher" in low or "messagedigest" in low or "secretkeyspec" in low:
        return "加解密（" + matched + "）"
    if "class.forname" in low or "invoke" in low or "getmethod" in low:
        return "反射（" + matched + "）"
    return f"{category}（{matched}）"


def find_apk_call_chains(files: list[SourceFile], manifest_info: dict) -> list[dict]:
    """从启动页 Activity#onCreate 出发追项目内方法调用，最多 3 层，只返回有源码证据的链。"""
    launcher = str((manifest_info or {}).get("launcher") or "").strip()
    if not launcher:
        return []
    launcher_file = _find_java_class_file(files, launcher)
    if launcher_file is None:
        return []
    launcher_methods = _extract_java_methods(launcher_file)
    initial = next((m for m in launcher_methods if m["name"] == "onCreate"), None)
    if initial is None:
        return []

    # 全局方法索引：同名方法唯一时才跨类追踪，避免乱连
    all_methods: dict[str, list[tuple[SourceFile, dict]]] = {}
    for file in files:
        if not _is_java_source(file):
            continue
        for method in _extract_java_methods(file):
            all_methods.setdefault(method["name"], []).append((file, method))

    chains: list[dict] = []
    visited: set[tuple[str, int]] = set()

    def find_sinks(file: SourceFile, method: dict) -> list[dict]:
        body = file.text[method["start"]:method["end"] + 1]
        found: list[dict] = []
        seen_lines: set[tuple[str, int]] = set()
        for category, pattern in _SENSITIVE_ACTION_PATTERNS:
            for m in pattern.finditer(body):
                abs_pos = method["start"] + m.start()
                line = _line_of(file.text, abs_pos)
                key = (category, line)
                if key in seen_lines:
                    continue
                seen_lines.add(key)
                found.append(
                    {
                        "category": category,
                        "matched": m.group(0).strip().rstrip("("),
                        "file": file,
                        "line": line,
                    }
                )
        found.sort(key=lambda x: x["line"])
        return found

    def walk(file: SourceFile, method: dict, steps: list[str], depth: int) -> None:
        if len(chains) >= _MAX_APK_CHAINS:
            return
        for sink in find_sinks(file, method):
            if len(chains) >= _MAX_APK_CHAINS:
                return
            label = _sink_label_for_match(sink["category"], sink["matched"])
            chain_steps = list(steps) + [
                f"调到了 {label}（{file.rel}:{sink['line']}）"
            ]
            title = (
                f"调用链：{Path(launcher_file.rel).stem}#onCreate → {label}"
                f"（{file.rel}:{sink['line']}）"
            )
            detail = (
                "【证据】从启动页 "
                + " → ".join(chain_steps)
                + f"。这条链只追到第 {depth} 层以内的项目内直接调用；"
                "混淆、反射或 native 代码里的后续调用静态分析追不到。"
            )
            chains.append(
                {
                    "title": title,
                    "detail": detail,
                    "source": _source_at_line(file, sink["line"]),
                    "chain": chain_steps,
                    "category": sink["category"],
                }
            )
        if depth >= _MAX_CHAIN_DEPTH or len(chains) >= _MAX_APK_CHAINS:
            return
        body = file.text[method["start"]:method["end"] + 1]
        same_file_methods: dict[str, dict] = {}
        methods_here = launcher_methods if file is launcher_file else _extract_java_methods(file)
        for m in methods_here:
            same_file_methods.setdefault(m["name"], m)
        calls_seen: set[tuple[str, int]] = set()
        for m in _JAVA_CALL_RE.finditer(body):
            name = m.group(1)
            if name in _JAVA_CONTROL_WORDS:
                continue
            abs_pos = method["start"] + m.start()
            prefix = file.text[max(0, abs_pos - 12):abs_pos]
            if re.search(r"\bnew\s+$", prefix) or re.search(r"\bsuper\s*\.\s*$", prefix):
                continue
            line = _line_of(file.text, abs_pos)
            if (name, line) in calls_seen:
                continue
            calls_seen.add((name, line))
            target_file: SourceFile | None = None
            target_method: dict | None = None
            if name in same_file_methods:
                target_file = file
                target_method = same_file_methods[name]
            else:
                hits = all_methods.get(name) or []
                if len(hits) == 1:
                    target_file, target_method = hits[0]
            if target_file is None or target_method is None:
                continue
            key = (target_file.rel, target_method["start"])
            if key in visited:
                continue
            if len(chains) >= _MAX_APK_CHAINS:
                return
            visited.add(key)
            call_step = f"调用了 {name}()（{file.rel}:{line}）"
            walk(target_file, target_method, list(steps) + [call_step], depth + 1)
            visited.discard(key)

    visited.add((launcher_file.rel, initial["start"]))
    start_step = (
        f"启动页 {Path(launcher_file.rel).stem}#onCreate"
        f"（{launcher_file.rel}:{initial['line']}）"
    )
    walk(launcher_file, initial, [start_step], 0)
    return chains


# ---------------------------------------------------------------------------
# APK 目标识别、jadx 导出
# ---------------------------------------------------------------------------


def _resolve_apk_target(target: str) -> Path | None:
    """target 以 .apk 结尾（支持 file:// 前缀）时返回本地路径，否则返回 None。"""
    raw = str(target or "").strip()
    if not raw:
        return None
    path_text = raw
    if re.match(r"^file://", raw, re.I):
        parsed = urllib.parse.urlparse(raw)
        decoded = urllib.parse.unquote(parsed.path)
        if parsed.netloc and parsed.netloc.lower() not in ("", "localhost"):
            path_text = f"//{parsed.netloc}{decoded}"
        else:
            path_text = decoded
        if re.match(r"^/[A-Za-z]:", path_text):
            path_text = path_text[1:]
    if not path_text.lower().endswith(".apk"):
        return None
    return Path(path_text).expanduser()


def _find_jadx() -> str:
    info = engmod.engine_info("jadx")
    if info.get("found") and info.get("path"):
        return str(info["path"])
    raise UnderstandError(engmod.missing_message("jadx"))


def _run_jadx_export(apk_path: Path, jadx_exe: str, out_dir: Path) -> None:
    """调用本机 jadx 把 APK 导出到 out_dir；失败给中文说明，不外抛英文报错。"""
    cmd = [str(jadx_exe), "-d", str(out_dir), "--show-bad-code", str(apk_path)]
    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_JADX_TIMEOUT,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise UnderstandError(
            f"用 jadx 导出 APK 超时（超过 {_JADX_TIMEOUT} 秒），文件可能太大或 jadx 卡住了。"
        ) from exc
    except FileNotFoundError as exc:
        raise UnderstandError("找不到 jadx 程序，请先安装 jadx（APK 反编译工具）后再试。") from exc
    except Exception as exc:
        raise UnderstandError(
            "调用 jadx 导出 APK 时出错，请确认 jadx 和 Java 运行环境已经正确安装。"
        ) from exc
    code = getattr(result, "returncode", 0)
    if code not in (0, None):
        # jadx 遇到个别坏类会返回非 0，但只要已经导出文件就继续做静态分析
        try:
            has_output = bool(any(out_dir.iterdir()))
        except OSError:
            has_output = False
        if not has_output:
            raise UnderstandError(
                f"用 jadx 导出 APK 失败（退出码 {code}），可能是 APK 损坏、加密或不是合法 APK。"
            )
        return int(code)
    return 0


def _load_jadx_export(export_dir: Path) -> tuple[list[SourceFile], list[str]]:
    files: list[SourceFile] = []
    notes: list[str] = []
    candidates: list[tuple[int, str, Path]] = []
    count = 0
    for current, dirs, names in os.walk(export_dir):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        current_path = Path(current)
        for name in sorted(names):
            ext = Path(name).suffix.lower()
            if ext not in _APK_TEXT_EXTS:
                continue
            full = current_path / name
            try:
                if not full.is_file():
                    continue
                rel = full.relative_to(export_dir).as_posix()
            except (OSError, ValueError):
                rel = name
            # 优先读源码（java/kt），再读资源，避免文件太多时把源码截掉
            priority = 0 if ext in _APK_JAVA_EXTS else (1 if ext in _APK_CODE_EXTS else 2)
            candidates.append((priority, rel, full))
    candidates.sort(key=lambda item: (item[0], item[1]))
    for _priority, rel, full in candidates:
        if count >= _MAX_APK_FILES:
            notes.append(f"jadx 导出的文件太多，只分析了前 {_MAX_APK_FILES} 个")
            break
        try:
            with full.open("rb") as fh:
                raw = fh.read(MAX_FILE_BYTES + 1)
        except OSError:
            continue
        truncated = len(raw) > MAX_FILE_BYTES
        raw = raw[:MAX_FILE_BYTES]
        text = raw.decode("utf-8", errors="replace")
        files.append(_make_source_file(rel, text, path=full, truncated=truncated))
        count += 1
    return files, notes


def _find_manifest_file(files: list[SourceFile]) -> SourceFile | None:
    for file in files:
        if file.rel.lower() == "resources/androidmanifest.xml":
            return file
    for file in files:
        if file.rel.lower().endswith("androidmanifest.xml"):
            return file
    return None


def _format_bytes(size: int) -> str:
    try:
        n = int(size)
    except (TypeError, ValueError):
        n = 0
    if n < 1024:
        return f"{n} 字节"
    value = float(n)
    for unit in ("KB", "MB", "GB"):
        value /= 1024.0
        if value < 1024.0 or unit == "GB":
            return f"{value:.1f} {unit}（{n:,} 字节）"
    return f"{n:,} 字节"


def _analyze_apk(target_text: str, apk_path: Path) -> dict:
    # 按要求先找 jadx，缺了直接给中文提示 + 安装命令
    jadx_exe = _find_jadx()

    try:
        exists = apk_path.exists()
    except OSError as exc:
        raise UnderstandError(f"路径读不了：{_truncate(exc, 120)}") from exc
    if not exists:
        raise UnderstandError(f"找不到这个路径：{target_text}")
    if not apk_path.is_file():
        raise UnderstandError("这个路径不是 APK 文件")

    try:
        file_size = apk_path.stat().st_size
    except OSError:
        file_size = 0
    native_libs, hardening_libs = _read_apk_zip_info(apk_path)

    with tempfile.TemporaryDirectory(prefix="agent_router_apk_") as tmp:
        try:
            os.chmod(tmp, 0o700)
        except OSError:
            pass
        export_dir = Path(tmp)
        jadx_code = _run_jadx_export(apk_path, jadx_exe, export_dir) or 0
        files, notes = _load_jadx_export(export_dir)
        if jadx_code:
            notes.append(
                f"jadx 导出过程中报告了部分错误（退出码 {jadx_code}），个别类可能没反编译出来，分析结果可能不完整"
            )

    if not files:
        raise UnderstandError(
            "jadx 没有导出任何可分析的文件，可能这不是有效的 APK，或导出过程失败。"
        )
    manifest_file = _find_manifest_file(files)
    if manifest_file is None:
        raise UnderstandError(
            "jadx 导出完成，但没找到 AndroidManifest.xml，无法读取包名和组件信息；可能这不是标准 APK。"
        )
    manifest = parse_apk_manifest(manifest_file.text)
    app_name = resolve_apk_app_name(manifest.get("app_name_raw", ""), files)
    permissions = list(manifest.get("permissions") or [])
    components = list(manifest.get("components") or [])
    libs = detect_apk_third_party_libs(files)
    urls = extract_apk_urls(files)
    sensitive = scan_apk_sensitive_actions(files)
    chain_results = find_apk_call_chains(files, manifest)

    items: list[dict] = []
    seen_keys: set[tuple] = set()

    def add_item(kind: str, title: str, detail: str,
                 source: dict | None = None, chain: list[str] | None = None) -> None:
        key = (
            kind,
            title,
            (source or {}).get("file") or (source or {}).get("url"),
            (source or {}).get("line"),
        )
        if key in seen_keys:
            return
        seen_keys.add(key)
        entry: dict[str, Any] = {
            "kind": kind,
            "title": title,
            "detail": detail,
            "source": source,
        }
        if chain:
            entry["chain"] = chain
        items.append(entry)

    filename = apk_path.name
    pkg = str(manifest.get("package") or "").strip()
    version_name = str(manifest.get("version_name") or "").strip()
    version_code = str(manifest.get("version_code") or "").strip()
    min_sdk = str(manifest.get("min_sdk") or "").strip()
    target_sdk = str(manifest.get("target_sdk") or "").strip()
    manifest_lines = manifest.get("lines") or {}

    def mline(key: str, fallback_needle: str = "") -> int:
        line = manifest_lines.get(key)
        if isinstance(line, int) and line > 0:
            return line
        if fallback_needle:
            return _letter_tag_line(manifest_file.lines, fallback_needle)
        return 1

    def msource(key: str, fallback_needle: str = "") -> dict:
        return _source_at_line(manifest_file, mline(key, fallback_needle))

    # ---------- 概览 ----------
    add_item(
        "evidence",
        f"APK 文件：{filename}",
        f"【证据】分析的是 APK 文件 {filename}，大小 {_format_bytes(file_size)}；"
        "先用 jadx 反编译导出，再对导出结果做静态分析（只读，不运行 APK）。",
        _source_at_line(manifest_file, 1),
    )
    add_item(
        "evidence",
        f"包名：{pkg or '未识别'}",
        f"【证据】AndroidManifest.xml 第 {mline('package', 'package=')} 行的 package 字段是 {pkg or '空的'}。",
        msource("package", "package="),
    )
    if app_name:
        add_item(
            "evidence",
            f"应用名：{app_name}",
            f"【证据】AndroidManifest.xml 的 application 标签声明了应用名（解析后是「{app_name}」）。",
            msource("application", "<application"),
        )
    add_item(
        "evidence",
        f"版本名：{version_name or '未识别'}",
        f"【证据】AndroidManifest.xml 第 {mline('versionName', 'versionName')} 行记录的版本名是 {version_name or '空的'}。",
        msource("versionName", "versionName"),
    )
    add_item(
        "evidence",
        f"版本号：{version_code or '未识别'}",
        f"【证据】AndroidManifest.xml 第 {mline('versionCode', 'versionCode')} 行记录的版本号是 {version_code or '空的'}。",
        msource("versionCode", "versionCode"),
    )
    add_item(
        "evidence",
        f"minSdk：{min_sdk or '未识别'}",
        f"【证据】AndroidManifest.xml 的 uses-sdk 标签写着 minSdkVersion={min_sdk or '空'}。",
        msource("uses-sdk", "<uses-sdk"),
    )
    add_item(
        "evidence",
        f"targetSdk：{target_sdk or '未识别'}",
        f"【证据】AndroidManifest.xml 的 uses-sdk 标签写着 targetSdkVersion={target_sdk or '空'}。",
        msource("uses-sdk", "<uses-sdk"),
    )
    add_item(
        "evidence",
        f"文件大小：{_format_bytes(file_size)}",
        f"【证据】APK 文件 {filename} 在磁盘上的大小是 {_format_bytes(file_size)}。",
        None,
    )
    comp_counts = {
        ctype: sum(1 for c in components if c.get("type") == ctype)
        for ctype in ("activity", "activity-alias", "service", "receiver", "provider")
    }
    comp_brief = (
        f"Activity {comp_counts['activity'] + comp_counts['activity-alias']}、"
        f"Service {comp_counts['service']}、Receiver {comp_counts['receiver']}、Provider {comp_counts['provider']}"
    )
    add_item(
        "evidence",
        f"权限数：{len(permissions)} 条",
        f"【证据】AndroidManifest.xml 里共声明了 {len(permissions)} 条 uses-permission（已去重），下面会逐条列出。",
        msource("package", "package="),
    )
    add_item(
        "evidence",
        f"组件数：{len(components)} 个（{comp_brief}）",
        f"【证据】AndroidManifest.xml 的 application 下共声明了 {len(components)} 个组件：{comp_brief}。",
        msource("application", "<application"),
    )
    if native_libs:
        native_detail = (
            f"【证据】从 APK 压缩包的 lib/ 目录里找到 {len(native_libs)} 个 .so native 库："
            + "、".join(native_libs[:20])
            + (" 等。" if len(native_libs) > 20 else "。")
        )
        add_item(
            "evidence",
            f"Native 库：有（{len(native_libs)} 个 .so）",
            native_detail,
            None,
        )
    else:
        add_item(
            "evidence",
            "Native 库：没有发现 lib/*.so",
            "【证据】检查 APK 压缩包里的 lib/ 目录，没有发现 .so 文件；如果代码用了系统 WebView 或纯 Java，这很常见。",
            None,
        )
    if hardening_libs:
        add_item(
            "inferred",
            f"加固特征：像加固壳（命中 {len(hardening_libs)} 个特征库）",
            "【推断】APK 的 native 库里出现了常见加固壳特征："
            + "、".join(hardening_libs[:10])
            + "。据此推断它可能使用了加固/加壳工具，真实业务代码可能藏在壳里，"
            "静态分析能看到的可能不完整。",
            None,
        )
    else:
        add_item(
            "evidence",
            "加固特征：没有发现常见加固壳特征",
            "【证据】检查 lib/*.so 文件名，没有命中 libjiagu、libsecshell、libsgmain 等常见加固壳特征；"
            "但这不能完全排除使用了不常见的加固方案。",
            None,
        )

    # ---------- 权限 ----------
    shown_permissions = permissions[:_MAX_APK_PERMISSION_ITEMS]
    for perm in shown_permissions:
        desc = explain_permission(perm)
        line = int((manifest.get("permission_lines") or {}).get(perm) or _letter_tag_line(manifest_file.lines, perm))
        if desc:
            add_item(
                "evidence",
                f"权限：{perm}（{desc}）",
                f"【证据】AndroidManifest.xml 第 {line} 行声明了权限 {perm}，中文白话说明：{desc}。",
                _source_at_line(manifest_file, line),
            )
        else:
            add_item(
                "evidence",
                f"权限：{perm}",
                f"【证据】AndroidManifest.xml 第 {line} 行声明了权限 {perm}；"
                "这个权限不在内置常见权限表里，原样列出权限名。",
                _source_at_line(manifest_file, line),
            )
    if len(permissions) > len(shown_permissions):
        add_item(
            "evidence",
            f"权限还有 {len(permissions) - len(shown_permissions)} 条未逐条列出",
            "权限条目太多，报告只逐条列了前面一部分；完整列表可以看 AndroidManifest.xml。",
            None,
        )

    # ---------- 组件 ----------
    comp_labels = {
        "activity": "Activity",
        "activity-alias": "Activity",
        "service": "Service",
        "receiver": "Receiver",
        "provider": "Provider",
    }
    for ctype in ("activity", "activity-alias", "service", "receiver", "provider"):
        comps = [c for c in components if c.get("type") == ctype]
        label = comp_labels[ctype]
        for comp in comps[:_MAX_APK_COMPONENTS_PER_TYPE]:
            name = str(comp.get("name") or comp.get("raw_name") or "").strip()
            line = int(comp.get("line") or 1)
            exported = bool(comp.get("exported"))
            if ctype == "activity-alias":
                title = f"Activity（别名）：{name}（{'已导出 exported' if exported else '未导出'}）"
            else:
                title = f"{label}：{name}（{'已导出 exported' if exported else '未导出'}）"
            detail = f"【证据】AndroidManifest.xml 第 {line} 行声明了 {label} {name}。"
            if exported:
                detail += " 这个组件是导出的（exported），别的 App 可以唤起它"
                if comp.get("exported_explicit"):
                    detail += "（清单里显式写了 android:exported=\"true\"）"
                else:
                    detail += "（没有显式写 exported，按有 intent-filter 默认导出判定）"
            if comp.get("permission"):
                detail += f"；它声明了访问权限 {comp.get('permission')}。"
            else:
                detail += "。"
            if comp.get("has_intent_filter"):
                detail += " 它带有 intent-filter，可能被隐式 Intent 唤起。"
            add_item("evidence", title, detail, _source_at_line(manifest_file, line))
        if len(comps) > _MAX_APK_COMPONENTS_PER_TYPE:
            add_item(
                "evidence",
                f"{label} 还有 {len(comps) - _MAX_APK_COMPONENTS_PER_TYPE} 个组件未逐条列出",
                "组件数量太多，报告只逐条列了前面一部分；完整列表可以看 AndroidManifest.xml。",
                None,
            )

    # ---------- 第三方库 ----------
    for lib in libs:
        lib_file: SourceFile = lib["file"]
        lib_line = int(lib.get("line") or 1)
        add_item(
            "evidence",
            f"第三方库：{lib['name']}",
            f"【证据】在 jadx 导出目录的 {lib_file.rel} 第 {lib_line} 行发现包名前缀特征 {lib['prefix']}，"
            f"判断这个 APK 用到了 {lib['name']}。",
            _source_at_line(lib_file, lib_line),
        )

    # ---------- 网址 / IP ----------
    network_list: list[dict] = []
    for item in urls:
        network_list.append(
            {
                "url": item["url"],
                "file": item["file"].rel,
                "line": item["line"],
                "kind": item.get("kind", "url"),
            }
        )
    for item in urls[:_MAX_APK_URL_ITEMS]:
        kind_label = "IP 地址" if item.get("kind") == "ip" else "网址"
        add_item(
            "evidence",
            f"{kind_label}：{item['url']}",
            f"【证据】{item['file'].rel} 第 {item['line']} 行出现{kind_label} {item['url']}"
            "（从源码和资源里扫描并按首次出现去重）。",
            item["source"],
        )
    if len(urls) > _MAX_APK_URL_ITEMS:
        add_item(
            "evidence",
            f"网址/IP 共 {len(urls)} 条，逐条列出了前 {_MAX_APK_URL_ITEMS} 条",
            "扫描去重后得到的网址和 IP 较多，剩下的记录在报告的联网地址列表里。",
            None,
        )
    if not urls:
        add_item(
            "unknown",
            "接口地址：没扫到 http(s) 网址或 IP",
            "【未知】在 jadx 导出的源码和资源里没有扫到网址字面量或 IPv4 地址；"
            "域名可能是拼接出来或加密后存放在 native 库里的，静态分析看不到。",
            None,
        )

    # ---------- 敏感动作 ----------
    sensitive_by_cat: dict[str, list[dict]] = {}
    for finding in sensitive:
        sensitive_by_cat.setdefault(finding["category"], []).append(finding)
    if sensitive:
        breakdown = "、".join(
            f"{category} {len(sensitive_by_cat.get(category) or [])} 处"
            for category, _pat in _SENSITIVE_ACTION_PATTERNS
            if sensitive_by_cat.get(category)
        )
        add_item(
            "evidence",
            f"敏感动作：共 {len(sensitive)} 处",
            f"【证据】在源码里按规则扫描到 {len(sensitive)} 处敏感动作：{breakdown}。下面按类别逐处列出文件:行号和那一行代码。",
            None,
        )
    for category, _pattern in _SENSITIVE_ACTION_PATTERNS:
        entries = sensitive_by_cat.get(category) or []
        if not entries:
            continue
        for finding in entries[:_MAX_APK_SENSITIVE_PER_CATEGORY]:
            f_file: SourceFile = finding["file"]
            add_item(
                "evidence",
                f"{category}：{f_file.rel}:{finding['line']}",
                f"【证据】{f_file.rel} 第 {finding['line']} 行出现「{category}」相关调用：{finding['code']}",
                finding["source"],
            )
        if len(entries) > _MAX_APK_SENSITIVE_PER_CATEGORY:
            add_item(
                "evidence",
                f"{category}还有 {len(entries) - _MAX_APK_SENSITIVE_PER_CATEGORY} 处未逐条列出",
                f"这一类敏感动作共 {len(entries)} 处，报告只逐条列了前 {_MAX_APK_SENSITIVE_PER_CATEGORY} 处；"
                "其余请结合导出源码自行确认。",
                None,
            )

    # ---------- 调用链 ----------
    chains_out: list[dict] = []
    for found_chain in chain_results:
        add_item(
            "evidence",
            found_chain["title"],
            found_chain["detail"],
            found_chain["source"],
            found_chain["chain"],
        )
        chains_out.append(
            {
                "title": found_chain["title"],
                "detail": found_chain["detail"],
                "source": found_chain["source"],
                "chain": found_chain["chain"],
            }
        )
    if not chains_out:
        launcher = str(manifest.get("launcher") or "").strip()
        if launcher:
            detail = (
                f"【未知】尝试从启动页 {launcher} 的 onCreate 出发，按项目内方法调用最多追 "
                f"{_MAX_CHAIN_DEPTH} 层，没有追到 WebView.loadUrl 等明显敏感落点；"
                "可能被混淆、通过反射动态调用，或在 native 代码里，静态分析没找到证据，不能说明它一定没有。"
            )
        else:
            detail = (
                "【未知】AndroidManifest.xml 里没找到 MAIN/LAUNCHER 启动页，无法从启动页追调用链；"
                "可能是动态注册的组件或清单被改过，静态分析无法确认。"
            )
        add_item("unknown", "启动页调用链：没追到明显落点", detail, None)

    # ---------- 未知项 ----------
    add_item(
        "unknown",
        "未知项：混淆过的名字",
        "【未知】如果 APK 做过名称混淆，反编译出来的类名、方法名、变量名可能是 a、b、c 这类短名字，"
        "按名字判断用途和追调用链都会受限；静态分析只能按代码结构推断，不能保证看懂原意。",
        None,
    )
    if hardening_libs:
        shell_detail = (
            "【未知】已发现加固特征 "
            + "、".join(hardening_libs[:10])
            + "，壳里的真实业务代码可能被加密或藏在 native 库；jadx 只能看到壳暴露出来的部分，"
            "壳里的加解密逻辑静态分析看不到。"
        )
    else:
        shell_detail = (
            "【未知】没有发现常见加固壳特征，但如果使用了不常见的加固方案，"
            "壳里的真实业务代码仍可能被加密隐藏，静态分析看不全。"
        )
    add_item("unknown", "未知项：加壳保护的代码", shell_detail, None)
    if native_libs:
        native_unknown = (
            "【未知】APK 含 native 库（"
            + "、".join(Path(lib).name for lib in native_libs[:10])
            + (" 等" if len(native_libs) > 10 else "")
            + "），.so 里的加密、通信或校验逻辑不在 jadx 导出范围内，"
            "需要用 IDA/Ghidra 等工具单独分析；这里无法下结论。"
        )
    else:
        native_unknown = (
            "【未知】没有在 lib/ 下发现 .so native 库；如果以后有 native 代码，"
            "那部分加密逻辑同样不在 jadx 导出范围内，静态分析看不到。"
        )
    add_item("unknown", "未知项：native 库里的加密逻辑", native_unknown, None)
    truncated_files = [f for f in files if f.truncated]
    if truncated_files:
        add_item(
            "unknown",
            f"有 {len(truncated_files)} 个导出文件超过 512KB，只分析了前面部分",
            "单个文件上限 512KB，被截断文件后面的代码没有扫描，可能漏掉网址、敏感动作或调用链。"
            "例如：" + "、".join(f.rel for f in truncated_files[:5]),
            None,
        )

    # ---------- 汇总统计 ----------
    stats = {"evidence": 0, "inferred": 0, "unknown": 0}
    for item in items:
        kind = item.get("kind")
        if kind in stats:
            stats[kind] += 1

    summary = (
        f"这是一个 Android APK 应用（文件：{filename}），包名 {pkg or '未识别'}，"
        f"版本 {version_name or '未识别'}（版本号 {version_code or '未识别'}），"
        f"应用名 {app_name or '未识别'}，minSdk {min_sdk or '未识别'}、targetSdk {target_sdk or '未识别'}。"
        f"共 {len(permissions)} 条权限、{len(components)} 个组件，"
        f"扫到 {len(urls)} 个网址/IP，{len(sensitive)} 处敏感动作，"
        f"识别出 {len(libs)} 个第三方库，调用链 {len(chains_out)} 条，"
        f"未知项 {stats['unknown']} 条。用 jadx 反编译导出后做静态分析（只读，不运行 APK）。"
    )
    if notes:
        summary += " " + "；".join(notes) + "。"

    report: dict[str, Any] = {
        "ok": True,
        "id": "un_" + secrets.token_hex(6),
        "title": f"Android APK：{filename}",
        "target": target_text,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "target_kind": "apk",
        "framework": "Android APK",
        "summary": summary,
        "stats": stats,
        "items": items,
        "pages": [],
        "ipc_channels": [],
        "local_paths": [],
        "network_urls": network_list,
        "dependencies": [lib["name"] for lib in libs],
        "preloads": [],
        "chains": chains_out,
        "files_scanned": len(files),
        "limits": {
            "max_files": _MAX_APK_FILES,
            "max_file_bytes": MAX_FILE_BYTES,
            "max_urls": _MAX_APK_URLS,
        },
        "notes": notes,
        "read_only": True,
    }
    save_report(report)
    return report


# ---------------------------------------------------------------------------
# 主分析流程
# ---------------------------------------------------------------------------


def analyze(target: str) -> dict:
    """分析一个目标，返回报告 dict，并落盘到数据目录 understand/<id>.json。"""
    target_text = str(target or "").strip()
    apk_path = _resolve_apk_target(target_text)
    if apk_path is not None:
        return _analyze_apk(target_text, apk_path)
    files, loaded_kind, notes = _load_target(target_text)
    js_files = _js_files(files)
    html_files = [f for f in files if f.kind == "html"]
    pkg_file = next((f for f in files if f.rel == "package.json"), None)

    items: list[dict] = []
    seen_keys: set[tuple] = set()

    def add_item(kind: str, title: str, detail: str,
                 source: dict | None = None, chain: list[str] | None = None) -> None:
        key = (kind, title, (source or {}).get("file") or (source or {}).get("url"),
               (source or {}).get("line"))
        if key in seen_keys:
            return
        seen_keys.add(key)
        entry: dict[str, Any] = {
            "kind": kind,
            "title": title,
            "detail": detail,
            "source": source,
        }
        if chain:
            entry["chain"] = chain
        items.append(entry)

    # ---------- package.json / 框架判断 ----------
    pkg: dict = {}
    pkg_text = ""
    dependencies: list[str] = []
    electron_declared = False
    package_name = ""
    main_entry = ""
    if pkg_file is not None:
        pkg_text = pkg_file.text
        try:
            parsed_pkg = json.loads(pkg_text)
            if isinstance(parsed_pkg, dict):
                pkg = parsed_pkg
        except json.JSONDecodeError:
            add_item(
                "unknown",
                "package.json 读不了：内容不是合法 JSON",
                "静态分析无法解析 package.json，项目名称、入口和依赖列表只能留空。",
                _source_at_line(pkg_file, 1),
            )
        if pkg:
            package_name = str(pkg.get("name") or "")
            main_entry = str(pkg.get("main") or "")
            for section in ("dependencies", "devDependencies", "optionalDependencies"):
                block = pkg.get(section)
                if not isinstance(block, dict):
                    continue
                if "electron" in block or "electron-builder" in block or "electron-prebuilt" in block:
                    electron_declared = True
                for dep_name, dep_ver in block.items():
                    dependencies.append(f"{dep_name}@{dep_ver if isinstance(dep_ver, str) else '?'}")
            # 找 package.json 里 name/main/electron 所在行作为出处
            source_line = 1
            for idx, line in enumerate(pkg_file.lines, 1):
                if '"name"' in line or '"main"' in line or '"electron"' in line:
                    source_line = idx
                    break
            dep_text = "、".join(dependencies[:30]) if dependencies else "没列依赖"
            detail = (
                f"package.json 名称：{package_name or '未填'}；入口 main：{main_entry or '未填'}；"
                f"依赖：{dep_text}。"
            )
            add_item(
                "evidence",
                "项目信息：来自 package.json",
                detail,
                _source_at_line(pkg_file, source_line),
            )

    electron_code_locations: list[tuple[SourceFile, int, str]] = []
    electron_code_re = re.compile(
        r"""(?:require\s*\(\s*['"]electron['"]\s*\)|from\s+['"]electron['"]|"""
        r"""\bipcMain\b|\bipcRenderer\b|\bBrowserWindow\b|\bcontextBridge\b|app\.whenReady)"""
    )
    for file in js_files:
        m = electron_code_re.search(file.text)
        if m:
            electron_code_locations.append(
                (file, _line_of(file.text, m.start()), m.group(0))
            )

    has_main_entry = bool(main_entry) and any(f.rel == main_entry for f in files)
    if pkg_file is not None and main_entry and not has_main_entry:
        add_item(
            "unknown",
            f"package.json 写的入口 {main_entry} 没找到",
            "按 package.json 的 main 字段去找主进程入口，但扫描列表里没有这个文件，所以主进程分析可能不完整。",
            _source_at_line(pkg_file, 1),
        )

    is_electron = bool(electron_declared or electron_code_locations)
    if electron_declared and pkg_file is not None:
        line_no = 1
        for idx, line in enumerate(pkg_file.lines, 1):
            if "electron" in line:
                line_no = idx
                break
        add_item(
            "evidence",
            "框架：Electron 应用",
            "package.json 的依赖里声明了 electron，所以判断这是 Electron 应用（主进程 + 预加载 + 渲染页面）。",
            _source_at_line(pkg_file, line_no),
        )
    elif electron_code_locations:
        loc_file, loc_line, loc_token = electron_code_locations[0]
        add_item(
            "inferred",
            "框架：Electron 应用（推断）",
            f"没有在 package.json 里看到 electron 依赖，但代码里出现了 {loc_token} 等 Electron API，"
            "据此推断这是 Electron 应用；推理依据是源码里的 Electron 调用。",
            _source_at_line(loc_file, loc_line),
        )
    elif html_files:
        first_html = html_files[0]
        add_item(
            "inferred",
            "这是一个网页（推断）",
            "目录里找到了 HTML/JS 文件，但没有 package.json 或 Electron 入口配置；"
            "据此推断这是普通网页目录/网页文件，推理依据是 HTML 页面和脚本文件的存在。",
            _source_at_line(first_html, 1),
        )

    if is_electron:
        framework = "Electron 应用"
    elif html_files:
        framework = "网页"
    elif js_files:
        framework = "JavaScript 脚本"
    else:
        framework = "未知类型"

    # 主进程入口证据
    if main_entry:
        main_file = next((f for f in files if f.rel == main_entry), None)
        if main_file is not None:
            line_no = 1
            for idx, line in enumerate(main_file.lines, 1):
                if re.search(r"ipcMain|BrowserWindow|createWindow|app\.whenReady", line):
                    line_no = idx
                    break
            add_item(
                "evidence",
                f"主进程入口：{main_entry}",
                f"package.json 的 main 字段指向 {main_entry}，分析时以它作为主进程入口文件。",
                _source_at_line(main_file, line_no),
            )

    # ---------- 页面 ----------
    pages: list[dict] = []
    for file in html_files:
        title = ""
        m_title = re.search(r"<title[^>]*>(.*?)</title>", file.text, re.I | re.S)
        if m_title:
            title = _truncate(re.sub(r"\s+", " ", html.unescape(m_title.group(1))), 60)
        first_line = 1
        for idx, line in enumerate(file.lines, 1):
            if line.strip():
                first_line = idx
                break
        page_info: dict[str, Any] = {
            "file": file.rel,
            "title": title,
            "line": first_line,
        }
        if file.is_url:
            page_info["url"] = file.url
        pages.append(page_info)
    for page in pages[:MAX_LIST_ITEMS]:
        source = (
            {"url": page["url"], "line": page["line"], "snippet": ""}
            if page.get("url")
            else {"file": page["file"], "line": page["line"], "snippet": ""}
        )
        file_obj = next((f for f in html_files if f.rel == page["file"]), None)
        if file_obj is not None:
            source = _source_at_line(file_obj, page["line"])
        page_title = f"（标题：{page['title']}）" if page.get("title") else ""
        add_item(
            "evidence",
            f"页面：{page['file']}",
            f"找到 HTML 页面 {page['file']}{page_title}。",
            source,
        )

    # ---------- 预加载脚本 / contextBridge ----------
    preloads: list[dict] = []
    preload_ref_re = re.compile(
        r"preload\s*:\s*(?:path\s*\.\s*)?(?:join|resolve)\s*\(\s*__dirname\s*,\s*"
        r"(['\"])([^'\"]+)\1|preload\s*:\s*(['\"])([^'\"]+)\3"
    )
    for file in js_files:
        for m in preload_ref_re.finditer(file.text):
            pname = m.group(2) or m.group(4) or ""
            if not pname:
                continue
            if any(p["file"] == pname for p in preloads):
                continue
            preloads.append(
                {
                    "file": pname,
                    "from": file.rel,
                    "line": _line_of(file.text, m.start()),
                }
            )
    for file in js_files:
        if "preload" in file.rel.lower() and not any(p["file"] == file.rel for p in preloads):
            preloads.append({"file": file.rel, "from": "", "line": 1})
    for item in preloads[:MAX_LIST_ITEMS]:
        file_obj = next((f for f in files if f.rel == item["file"]), None)
        if file_obj is not None:
            source = _source_at_line(file_obj, max(1, int(item.get("line") or 1)))
        else:
            from_file = next((f for f in files if f.rel == item["from"]), None)
            source = _source_at_line(from_file, item["line"]) if from_file else None
        add_item(
            "evidence",
            f"预加载脚本：{item['file']}",
            (
                f"{item['from']} 第 {item['line']} 行引用了预加载脚本 {item['file']}。"
                if item.get("from")
                else f"扫描到疑似预加载脚本 {item['file']}。"
            ),
            source,
        )

    bridge_re = re.compile(
        r"contextBridge\s*\.\s*exposeInMainWorld\s*\(\s*(['\"])([^'\"]+)\1"
    )
    for file in js_files:
        m = bridge_re.search(file.text)
        if m:
            api_name = m.group(2)
            add_item(
                "evidence",
                f"preload 通过 contextBridge 暴露了 window.{api_name}",
                f"预加载脚本调用 contextBridge.exposeInMainWorld('{api_name}', ...)，把一组接口暴露给渲染页面。",
                _source_at(file, m.start()),
            )

    # ---------- 按钮 ----------
    buttons = _parse_buttons(files)

    # ---------- 本地文件读写（全部位置） ----------
    write_locations: list[dict] = []
    read_locations: list[dict] = []
    for file in js_files:
        writes = _find_writes(file, 0, len(file.text))
        reads = _find_reads(file)
        write_locations.extend(writes)
        read_locations.extend(reads)
    for loc in write_locations[:MAX_LIST_ITEMS]:
        action = "追加写" if loc["op"] == "append" else "写"
        add_item(
            "evidence",
            f"{action}本地文件：{loc['path']}",
            f"{loc['file'].rel} 第 {loc['line']} 行调用 {loc['fn']}，写入路径 {loc['path']}（表达式：{loc['expr']}）。",
            _source_at_line(loc["file"], loc["line"]),
        )
    for loc in read_locations[:MAX_LIST_ITEMS]:
        add_item(
            "evidence",
            f"读本地文件：{loc['path']}",
            f"{loc['file'].rel} 第 {loc['line']} 行调用 {loc['fn']}，读取路径 {loc['path']}（表达式：{loc['expr']}）。",
            _source_at_line(loc["file"], loc["line"]),
        )

    # ---------- IPC 通道 ----------
    ipc_sends: list[dict] = []
    for file in js_files:
        ipc_sends.extend(_find_ipc_sends(file, 0, len(file.text)))
    ipc_handlers, ipc_broken = _find_ipc_main_all(files)
    channels_map: dict[str, dict] = {}
    for send in ipc_sends:
        ch = channels_map.setdefault(send["channel"], {"senders": [], "receivers": []})
        if not any(s["file"].rel == send["file"].rel and s["line"] == send["line"] for s in ch["senders"]):
            ch["senders"].append(send)
    for handler in ipc_handlers:
        ch = channels_map.setdefault(handler["channel"], {"senders": [], "receivers": []})
        if not any(r["file"].rel == handler["file"].rel and r["line"] == handler["line"] for r in ch["receivers"]):
            ch["receivers"].append(handler)
    ipc_channels: list[dict] = []
    for channel, info in channels_map.items():
        senders = info["senders"]
        receivers = info["receivers"]
        channel_item: dict[str, Any] = {"channel": channel}
        if senders:
            s = senders[0]
            channel_item["sender"] = {"file": s["file"].rel, "line": s["line"], "method": s["method"]}
            if s["file"].is_url:
                channel_item["sender"]["url"] = s["file"].url
        if receivers:
            r = receivers[0]
            channel_item["receiver"] = {"file": r["file"].rel, "line": r["line"], "method": r["method"]}
            if r["file"].is_url:
                channel_item["receiver"]["url"] = r["file"].url
        ipc_channels.append(channel_item)
        if senders:
            s = senders[0]
            detail = f"渲染进程在 {s['file'].rel} 第 {s['line']} 行调用 ipcRenderer.{s['method']}('{channel}')"
            if receivers:
                r = receivers[0]
                detail += f"；主进程在 {r['file'].rel} 第 {r['line']} 行用 ipcMain.{r['method']}('{channel}') 接收。"
            else:
                detail += "；但没找到主进程 ipcMain 接收代码（可能由别处或动态代码处理）。"
            add_item(
                "evidence" if receivers else "unknown",
                f"IPC 通道：{channel}",
                detail,
                _source_at_line(s["file"], s["line"]),
            )
        elif receivers:
            r = receivers[0]
            add_item(
                "evidence",
                f"IPC 通道：{channel}",
                f"主进程在 {r['file'].rel} 第 {r['line']} 行用 ipcMain.{r['method']}('{channel}') 监听，但渲染进程里没找到发送调用。",
                _source_at_line(r["file"], r["line"]),
            )

    # ---------- 联网地址 ----------
    network_urls = _find_network_urls(files)
    network_list: list[dict] = []
    for item in network_urls[:MAX_LIST_ITEMS]:
        network_list.append({"url": item["url"], "file": item["file"].rel, "line": item["line"]})
        add_item(
            "evidence",
            f"联网地址：{item['url']}",
            f"{item['file'].rel} 第 {item['line']} 行出现网址字面量 {item['url']}（只确认代码里写了这个地址）。",
            item["source"],
        )

    # ---------- 按钮 → 函数 → 写文件 的调用链 ----------
    var_bindings = _var_bindings(files)
    bridge_methods = _find_bridge_methods(files)
    click_handlers, click_broken = _find_click_handlers(files, buttons, var_bindings)
    chains: list[dict] = []
    main_effects_cache: dict[tuple, dict] = {}

    def _main_effects(handler: dict) -> dict:
        if handler.get("body_file") is None:
            return {"writes": [], "sends": [], "storages": []}
        key = (
            handler["body_file"].rel,
            handler.get("body_start", -1),
            handler.get("body_end", -1),
        )
        cached = main_effects_cache.get(key)
        if cached is None:
            cached = _scan_effects(
                files,
                handler["body_file"],
                handler["body_start"],
                handler["body_end"],
                bridge_methods,
                max_depth=2,
            )
            main_effects_cache[key] = cached
        return cached

    def _call_steps(call_path: list[dict]) -> list[str]:
        return [
            f"调用 {c['name']}()（{c['file'].rel}:{c['line']}）"
            for c in (call_path or [])
        ]

    def _new_button_step(button: dict) -> str:
        bid = button.get("id") or ""
        label = button.get("label") or bid or "按钮"
        if bid:
            return f"点 #{bid}（{button['file'].rel}:{button['line']}）"
        return f"点按钮「{label}」（{button['file'].rel}:{button['line']}）"

    def _write_label(w: dict) -> str:
        if str(w.get("fn") or "").startswith("better-sqlite3"):
            return f"{w['path']}（better-sqlite3）"
        return str(w["path"])

    def _send_steps(send: dict, chan: str) -> list[str]:
        steps = _call_steps(send.get("call_path") or [])
        if send.get("bridge"):
            steps.append(
                f"window.{send['api']}.{send['bridge_method']}（{send['file'].rel}:{send['line']}）"
            )
            bf = send.get("bridge_file")
            if bf is not None:
                steps.append(f"通道 {chan}（{bf.rel}:{send.get('bridge_line')}）")
        else:
            steps.append(
                f"ipcRenderer.{send['method']}('{chan}')（{send['file'].rel}:{send['line']}）"
            )
        return steps

    for handler in click_handlers:
        button = handler["button"]
        btn_label = button.get("label") or button.get("id") or "按钮"
        btn_rel = button["file"].rel
        btn_line = button["line"]
        btn_step = f"点按钮「{btn_label}」（{btn_rel} 第 {btn_line} 行）"
        new_btn_step = _new_button_step(button)
        button_source = _source_at_line(button["file"], btn_line)
        handler_file = handler["file"]
        handler_line = handler["handler_line"]
        body_file: SourceFile | None = handler.get("body_file")
        if body_file is None:
            inline_code = handler.get("inline_code") or ""
            if inline_code:
                temp_file = SourceFile(
                    button["file"].rel, inline_code, kind="js", url=button["file"].url
                )
                effects = _scan_effects(files, temp_file, 0, len(inline_code), bridge_methods)
                for bucket in ("writes", "sends", "storages"):
                    for item in effects[bucket]:
                        item["file"] = button["file"]
                        item["line"] = btn_line
                        item["pos"] = 0
                        item["call_path"] = []
                body_file = temp_file
            else:
                ref = handler.get("ref_name") or "处理函数"
                add_item(
                    "inferred",
                    f"点按钮「{btn_label}」会调用 {ref}()（推断）",
                    f"{handler['file'].rel} 第 {handler_line} 行给按钮「{btn_label}」绑定了 click，"
                    f"但没找到 {ref}() 的函数定义，无法确认它后面做了什么；推理依据只有绑定这一处代码。",
                    _source_at_line(handler["file"], handler_line),
                )
                continue
        else:
            effects = _scan_effects(
                files,
                body_file,
                handler["body_start"],
                handler["body_end"],
                bridge_methods,
            )

        writes = effects["writes"]
        sends = effects["sends"]
        storages = effects["storages"]
        lead_steps: list[str] = []
        inline_call = handler.get("inline_call")
        if inline_call:
            lead_steps.append(
                f"调用 {inline_call['name']}()（{inline_call['file'].rel}:{inline_call['line']}）"
            )

        # ① 渲染进程直接写文件
        for w in writes:
            w_file = w.get("file") or body_file
            w_line = w["line"]
            # 旧格式（兼容原有“第 N 行”报告）
            if inline_call:
                legacy_chain = [
                    f"点按钮「{btn_label}」（{btn_rel} 第 {btn_line} 行 onclick）",
                    f"调用 {inline_call['name']}()（{inline_call['file'].rel} 第 {inline_call['line']} 行，{inline_call['file'].rel}:{inline_call['line']}）",
                    f"写文件 {w['path']}：{w_file.rel} 第 {w_line} 行调用 {w['fn']}({_truncate(w['expr'], 60)})（{w_file.rel}:{w_line}）",
                ]
            else:
                legacy_chain = [
                    btn_step,
                    f"调用 {body_file.rel} 第 {handler_line} 行的 click 处理函数",
                    f"写文件 {w['path']}：{w_file.rel} 第 {w_line} 行调用 {w['fn']}({_truncate(w['expr'], 60)})（{w_file.rel}:{w_line}）",
                ]
            title = f"点按钮「{btn_label}」→ 调用 {w['fn']} → 写 {w['path']}（{w_file.rel} 第 {w_line} 行）"
            detail = (
                f"从 {btn_rel} 第 {btn_line} 行的按钮「{btn_label}」出发，"
                f"{body_file.rel} 第 {handler_line} 行绑定 click，"
                f"同一文件第 {w_line} 行调用 {w['fn']} 写文件 {w['path']}。"
            )
            src_legacy = _source_at_line(w_file, w_line)
            chains.append({"title": title, "detail": detail, "source": src_legacy, "chain": legacy_chain})
            add_item("evidence", title, detail, src_legacy, legacy_chain)
            # 新格式（file:line，source 用触发按钮那一行）
            write_label = _write_label(w)
            new_chain = [new_btn_step] + lead_steps + _call_steps(w.get("call_path") or [])
            new_chain.append(f"写 {write_label}（{w_file.rel}:{w_line}）")
            new_title = f"{new_btn_step} → 调用 {w['fn']} → 写 {write_label}（{w_file.rel}:{w_line}）"
            new_detail = (
                f"从 {btn_rel}:{btn_line} 的按钮「{btn_label}」出发，"
                f"{w_file.rel}:{w_line} 调用 {w['fn']} 写文件 {write_label}。"
            )
            chains.append({"title": new_title, "detail": new_detail, "source": button_source, "chain": new_chain})
            add_item("evidence", new_title, new_detail, button_source, new_chain)

        # ② 渲染进程通过 IPC 发给主进程，再看主进程处理体
        for send in sends:
            chan = send["channel"]
            send_file = send.get("file") or body_file
            send_line = send["line"]
            matched = [h for h in ipc_handlers if h["channel"] == chan]
            if not matched:
                new_chain = [new_btn_step] + lead_steps + _send_steps(send, chan)
                send_name = send.get("display") or f"ipcRenderer.{send['method']}('{chan}')"
                title = f"{new_btn_step} → {send_name}（没找到主进程接收）"
                detail = (
                    f"按钮「{btn_label}」的 click 处理函数在 {send_file.rel}:{send_line} 发 IPC 消息 '{chan}'，"
                    "但没有找到主进程 ipcMain 对应处理代码，后续落点未知。"
                )
                add_item("inferred", title, detail, button_source, new_chain)
                continue
            for h in matched:
                h_file: SourceFile = h["file"]
                h_line = h["line"]
                h_effects = _main_effects(h)
                h_writes = h_effects["writes"]
                if not h_writes:
                    new_chain = [new_btn_step] + lead_steps + _send_steps(send, chan)
                    new_chain.append(f"主进程 ipcMain.{h['method']}('{chan}')（{h_file.rel}:{h_line}）")
                    title = f"{new_btn_step} → 通道 {chan} → 主进程接收（没看到写文件）"
                    detail = (
                        f"按钮「{btn_label}」触发 {send_file.rel}:{send_line} 的 IPC 消息 '{chan}'，"
                        f"主进程 {h_file.rel}:{h_line} 用 ipcMain.{h['method']}('{chan}') 接收，但处理体里没找到写文件调用。"
                    )
                    add_item("inferred", title, detail, button_source, new_chain)
                    if not send.get("bridge"):
                        legacy_chain = [
                            btn_step,
                            f"调用 ipcRenderer.{send['method']}('{chan}')（{send_file.rel} 第 {send_line} 行）",
                            f"主进程 {h_file.rel} 第 {h_line} 行 监听 ipcMain.{h['method']}('{chan}')",
                        ]
                        legacy_title = (
                            f"点按钮「{btn_label}」→ 调用 ipcRenderer.{send['method']}('{chan}') "
                            "→ 主进程接收（没看到写文件）"
                        )
                        add_item(
                            "inferred", legacy_title,
                            f"{send_file.rel} 第 {send_line} 行发 IPC，主进程 {h_file.rel} 第 {h_line} 行接收，但没看到写文件。",
                            _source_at_line(h_file, h_line), legacy_chain,
                        )
                    continue
                for w in h_writes:
                    w_file = w.get("file") or h_file
                    w_line = w["line"]
                    main_steps: list[str] = []
                    if h_file.rel != w_file.rel or h_line != w_line:
                        main_steps.append(
                            f"主进程 ipcMain.{h['method']}('{chan}')（{h_file.rel}:{h_line}）"
                        )
                    main_steps.extend(_call_steps(w.get("call_path") or []))
                    write_label = _write_label(w)
                    new_chain = (
                        [new_btn_step]
                        + lead_steps
                        + _send_steps(send, chan)
                        + main_steps
                        + [f"写 {write_label}（{w_file.rel}:{w_line}）"]
                    )
                    new_title = (
                        f"{new_btn_step} → 通道 {chan} → 写 {write_label}（{w_file.rel}:{w_line}）"
                    )
                    new_detail = (
                        f"从 {btn_rel}:{btn_line} 的按钮「{btn_label}」出发："
                        + "；".join(new_chain)
                        + "。"
                    )
                    chains.append({"title": new_title, "detail": new_detail, "source": button_source, "chain": new_chain})
                    add_item("evidence", new_title, new_detail, button_source, new_chain)

                    if send.get("bridge"):
                        continue
                    # 旧格式（直接 ipcRenderer.send/invoke，兼容原有测试）
                    legacy_chain = [
                        btn_step,
                        *[
                            f"调用 {c['name']}()（{c['file'].rel} 第 {c['line']} 行，{c['file'].rel}:{c['line']}）"
                            for c in (send.get("call_path") or [])
                        ],
                        f"调用 ipcRenderer.{send['method']}('{chan}')（{send_file.rel} 第 {send_line} 行，{send_file.rel}:{send_line}）",
                        f"主进程 {h_file.rel} 第 {h_line} 行 监听 ipcMain.{h['method']}('{chan}')（{h_file.rel}:{h_line}）",
                        f"写文件 {w['path']}：{w_file.rel} 第 {w_line} 行调用 {w['fn']}({_truncate(w['expr'], 60)})（{w_file.rel}:{w_line}）",
                    ]
                    legacy_title = (
                        f"点按钮「{btn_label}」→ 调用 ipcRenderer.{send['method']}('{chan}') "
                        f"→ 写 {w['path']}（{w_file.rel} 第 {w_line} 行）"
                    )
                    legacy_detail = (
                        f"从 {btn_rel} 第 {btn_line} 行的按钮「{btn_label}」出发："
                        f"{handler_file.rel} 第 {handler_line} 行监听 click，"
                        f"{send_file.rel} 第 {send_line} 行调用 ipcRenderer.{send['method']}('{chan}')，"
                        f"主进程 {h_file.rel} 第 {h_line} 行用 ipcMain.{h['method']}('{chan}') 接收，"
                        f"{w_file.rel} 第 {w_line} 行调用 {w['fn']} 写文件 {w['path']}。"
                    )
                    src_legacy = _source_at_line(w_file, w_line)
                    chains.append({"title": legacy_title, "detail": legacy_detail, "source": src_legacy, "chain": legacy_chain})
                    add_item("evidence", legacy_title, legacy_detail, src_legacy, legacy_chain)

        # ③ localStorage 等浏览器存储
        for st in storages:
            st_file = st.get("file") or body_file
            chain = [
                btn_step,
                f"调用 {body_file.rel} 第 {handler_line} 行的 click 处理函数",
                f"调用 localStorage.{st['method']}('{st['key']}')（{st_file.rel} 第 {st['line']} 行）",
            ]
            title = f"点按钮「{btn_label}」→ 调用 localStorage.{st['method']} → {st['key'] or '本地存储'}"
            detail = (
                f"按钮「{btn_label}」的 click 处理函数在 {st_file.rel} 第 {st['line']} 行"
                f"操作浏览器本地存储 localStorage.{st['method']}('{st['key']}')。"
            )
            add_item("evidence", title, detail, _source_at_line(st_file, st["line"]), chain)

    # 语法/括号不配对的中文提示
    broken_locations = click_broken + ipc_broken
    if broken_locations:
        first = broken_locations[0]
        add_item(
            "unknown",
            f"{first['file'].rel} 可能有语法问题：括号不配对",
            (
                f"{first['file'].rel} 第 {first['line']} 行附近的回调函数括号没有配平，"
                "可能这段 JS 不完整；分析时跳过了这部分，但没有崩溃。"
            ),
            _source_at_line(first["file"], first["line"]),
        )

    # 超过大小被截断的文件提示
    for file in files:
        if len(file.text) >= MAX_FILE_BYTES:
            add_item(
                "unknown",
                f"{file.rel} 超过 512KB，只分析了前面部分",
                "单文件上限 512KB，后面的代码没有扫描，可能漏掉结论。",
                _source_at_line(file, 1),
            )

    # ---------- 注册表 / 自启动 ----------
    reg_hits = _find_registry_or_autostart(files)
    if reg_hits:
        for hit in reg_hits[:10]:
            add_item(
                "evidence",
                f"自启动/注册表相关代码：{hit['keyword']}",
                f"{hit['file'].rel} 第 {hit['line']} 行出现 {hit['keyword']} 关键字，可能涉及注册表或开机自启。",
                hit["source"],
            )
    else:
        add_item(
            "unknown",
            "有没有写注册表或设置开机自启：没找到证据",
            "扫描了所有脚本里的 registry / HKCU / HKLM / setLoginItemSettings / autostart 等关键字，"
            "没有找到出处；这不代表程序一定不写注册表，只是静态分析没看到。",
            None,
        )

    # ---------- 联网 ----------
    if not network_list:
        add_item(
            "unknown",
            "有没有联网发送数据：没找到证据",
            "脚本和页面里没有找到 http/https 网址字面量，也没有看到明显的联网地址；"
            "拼接域名或加密后的地址静态分析看不出来，所以只能写未知项。",
            None,
        )

    # ---------- 汇总统计 ----------
    stats = {"evidence": 0, "inferred": 0, "unknown": 0}
    for item in items:
        kind = item.get("kind")
        if kind in stats:
            stats[kind] += 1

    local_paths: list[dict] = []
    for loc in (write_locations + read_locations)[:MAX_LIST_ITEMS * 2]:
        entry: dict[str, Any] = {
            "op": loc["op"],
            "path": loc["path"],
            "expr": loc["expr"],
            "fn": loc["fn"],
            "file": loc["file"].rel,
            "line": loc["line"],
        }
        if loc["file"].is_url:
            entry["url"] = loc["file"].url
        local_paths.append(entry)

    display_target = target_text
    if loaded_kind == "single_file":
        kind_label = "单个文件"
    elif loaded_kind == "url":
        kind_label = "网址"
    elif is_electron:
        kind_label = "Electron 应用目录"
    else:
        kind_label = "网页目录"

    summary = (
        f"这是一个{framework}（{kind_label}），共扫了 {len(files)} 个文件，"
        f"找到 {len(pages)} 个页面、{len(channels_map)} 个 IPC 通道、"
        f"{len(write_locations)} 处写文件和 {len(read_locations)} 处读文件，"
        f"关键调用链 {len(chains)} 条。"
    )
    if notes:
        summary += " " + "；".join(notes) + "。"

    report: dict[str, Any] = {
        "ok": True,
        "id": "un_" + secrets.token_hex(6),
        "target": display_target,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "target_kind": (
            "url" if loaded_kind == "url"
            else "single_file" if loaded_kind == "single_file"
            else "electron" if is_electron
            else "web_dir"
        ),
        "framework": framework,
        "summary": summary,
        "stats": stats,
        "items": items,
        "pages": pages,
        "ipc_channels": ipc_channels,
        "local_paths": local_paths,
        "network_urls": network_list,
        "dependencies": dependencies,
        "preloads": [p["file"] for p in preloads],
        "chains": chains,
        "files_scanned": len(files),
        "limits": {
            "max_files": MAX_SCAN_FILES,
            "max_file_bytes": MAX_FILE_BYTES,
        },
        "notes": notes,
        "read_only": True,
    }
    save_report(report)
    return report

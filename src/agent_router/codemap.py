"""T17 代码地图：扫描项目目录，产出符号/调用关系图、离线网页与中文报告。

依赖口径：项目坚持纯标准库、能离线用，所以 tree-sitter 只能当可选依赖。
  - 装了 tree_sitter + tree_sitter_language_pack（或 tree_sitter_languages）：
    优先用它精确解析，直接从语法树抽出来的关系标 EXTRACTED；
  - 没装或解析失败：退回内置的正则解析器，覆盖 Python / JavaScript /
    TypeScript / Go / Java / C / C++ / Rust / Shell / HTML / CSS 等常见语言，
    猜出来的关系标 INFERRED；
  - 同名多处有歧义的调用标 AMBIGUOUS。
任何情况下都不会因为缺少 tree-sitter 报错退出。

产物写到数据目录 projects/<项目路径哈希>/ 下：
  graph.json  图数据（节点 + 边 + 摘要）
  graph.html  单文件离线网页（深色、可点、可搜、纯 JS 无外链）
  report.md   中文统计报告
  cache.json  增量缓存（每个文件的 mtime + size + sha1 与解析结果）
"""

from __future__ import annotations

import bisect
import functools
import hashlib
import html
import json
import os
import re
import sys
import time
from pathlib import Path

from . import config as cfgmod

# ---------------------------------------------------------------------------
# 常量与语言表
# ---------------------------------------------------------------------------

SCHEMA_VERSION = 1
SMALL_PROJECT_THRESHOLD = 15
SMALL_PROJECT_HINT = "项目不大，不必开图，直接看代码更快"
MAX_FILE_BYTES = 2 * 1024 * 1024

# 这些目录不扫：版本库、依赖、缓存、构建产物、编辑器目录等
SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    "coverage",
    "target",
    "out",
    "vendor",
    "Pods",
    "bower_components",
    "venv",
    ".venv",
    ".idea",
    ".vscode",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".next",
    ".nuxt",
    "graphify-out",
}

# 内置正则解析器至少支持这十来种语言
CORE_EXT_LANG = {
    ".py": "python",
    ".pyw": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".rs": "rust",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
}

# 装了 tree-sitter 时可以多覆盖的语言（约四十种）
EXTRA_EXT_LANG = {
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".scala": "scala",
    ".lua": "lua",
    ".dart": "dart",
    ".ex": "elixir",
    ".exs": "elixir",
    ".hs": "haskell",
    ".ml": "ocaml",
    ".mli": "ocaml",
    ".clj": "clojure",
    ".cljs": "clojure",
    ".r": "r",
    ".jl": "julia",
    ".zig": "zig",
    ".sql": "sql",
    ".vue": "vue",
    ".svelte": "svelte",
    ".groovy": "groovy",
    ".pl": "perl",
    ".erl": "erlang",
    ".fs": "fsharp",
    ".vb": "vbnet",
    ".m": "objc",
    ".mm": "objc",
    ".nim": "nim",
    ".v": "verilog",
}

REGEX_LANGS = {
    "python",
    "javascript",
    "typescript",
    "go",
    "java",
    "c",
    "cpp",
    "rust",
    "shell",
    "html",
    "css",
}

# tree-sitter 语言名（区别不大，单独列出来防止以后改名）
TS_LANG_MAP = {
    "python": "python",
    "javascript": "javascript",
    "typescript": "typescript",
    "go": "go",
    "java": "java",
    "c": "c",
    "cpp": "cpp",
    "rust": "rust",
    "shell": "bash",
    "html": "html",
    "css": "css",
    "ruby": "ruby",
    "php": "php",
    "csharp": "c_sharp",
    "kotlin": "kotlin",
    "swift": "swift",
    "scala": "scala",
    "lua": "lua",
    "dart": "dart",
    "elixir": "elixir",
    "haskell": "haskell",
    "ocaml": "ocaml",
    "clojure": "clojure",
    "r": "r",
    "julia": "julia",
    "zig": "zig",
    "sql": "sql",
    "vue": "vue",
    "svelte": "svelte",
    "groovy": "groovy",
    "perl": "perl",
    "erlang": "erlang",
    "fsharp": "fsharp",
    "vbnet": "vbnet",
    "objc": "objc",
    "nim": "nim",
    "verilog": "verilog",
}

# 各个语言调用点里要排除的关键字/控制流词
COMMON_CALL_EXCLUDE = {
    "if",
    "elif",
    "else",
    "for",
    "while",
    "switch",
    "case",
    "catch",
    "return",
    "function",
    "class",
    "def",
    "new",
    "typeof",
    "instanceof",
    "delete",
    "void",
    "throw",
    "do",
    "try",
    "finally",
    "with",
    "yield",
    "await",
    "async",
    "import",
    "export",
    "super",
    "this",
    "and",
    "or",
    "not",
    "in",
    "is",
    "lambda",
    "assert",
    "del",
    "global",
    "nonlocal",
    "from",
    "as",
    "pass",
    "raise",
    "except",
    "print",
    "sizeof",
    "_Alignof",
    "alignof",
    "decltype",
    "static_cast",
    "dynamic_cast",
    "reinterpret_cast",
    "const_cast",
    "typename",
    "template",
    "operator",
    "namespace",
    "using",
    "typedef",
    "struct",
    "union",
    "enum",
    "fn",
    "let",
    "mut",
    "impl",
    "trait",
    "pub",
    "use",
    "crate",
    "mod",
    "match",
    "loop",
    "where",
    "unsafe",
    "move",
    "ref",
    "static",
    "const",
    "int",
    "char",
    "float",
    "double",
    "long",
    "short",
    "signed",
    "unsigned",
    "auto",
    "bool",
    "boolean",
    "byte",
    "public",
    "private",
    "protected",
    "final",
    "abstract",
    "synchronized",
    "native",
    "transient",
    "volatile",
    "strictfp",
    "override",
    "extends",
    "implements",
    "interface",
    "package",
    "throws",
    "record",
    "when",
    "object",
    "format",
    "vec",
    "println",
    "assert",
    "panic",
    "macro_rules",
    "ifdef",
    "ifndef",
    "define",
    "include",
    "endif",
}

KIND_CN = {
    "function": "函数",
    "class": "类",
    "file": "文件",
    "module": "模块",
}

EDGE_KIND_CN = {
    "calls": "调用",
    "imports": "导入",
    "defines": "定义",
    "extends": "继承",
}

LABEL_CN = {
    "EXTRACTED": "直接解析",
    "INFERRED": "推断",
    "AMBIGUOUS": "有歧义",
}


class CodemapError(Exception):
    """代码地图出错时抛这个，消息一律中文。"""


class CodemapResult(dict):
    """对外查询结果：本质是字典，同时支持用 in 直接查文本/文件:行号。

    这样模块调用方既可以 res["matches"] 取结构化数据，
    也可以直接 assert "app.py:7" in res 或 str(res) 看中文说明。
    """

    def __str__(self) -> str:
        for key in ("text", "message"):
            val = self.get(key)
            if isinstance(val, str) and val:
                return val
        return dict.__str__(self)

    def __contains__(self, item) -> bool:
        if dict.__contains__(self, item):
            return True
        if not isinstance(item, str):
            return False
        for key in ("text", "message", "message_full"):
            val = self.get(key)
            if isinstance(val, str) and item in val:
                return True
        for key in ("matches", "results", "path"):
            vals = self.get(key)
            if isinstance(vals, list):
                for m in vals:
                    if not isinstance(m, dict):
                        continue
                    for mk in ("location", "file", "name", "qualname", "target_location", "id"):
                        v = m.get(mk)
                        if isinstance(v, str) and item in v:
                            return True
        try:
            return item in json.dumps(self, ensure_ascii=False)
        except Exception:
            return False


def _wrap_result(func):
    """把公开函数的返回字典包成 CodemapResult（兼容字符串包含判断）。"""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        res = func(*args, **kwargs)
        if isinstance(res, CodemapResult):
            return res
        if isinstance(res, dict):
            return CodemapResult(res)
        return res

    return wrapper


# ---------------------------------------------------------------------------
# tree-sitter 可选加载
# ---------------------------------------------------------------------------

_TS_CACHE = {"tried": False, "get_parser": None, "source": ""}
_TS_PARSER_CACHE: dict[str, object] = {}


def _treesitter_disabled() -> bool:
    """环境变量可以强制走正则解析器（测试和排障用）。"""
    mode = os.environ.get("AGENT_ROUTER_CODEMAP_PARSER", "").strip().lower()
    if mode in ("regex", "off", "0", "none", "false", "no"):
        return True
    flag = os.environ.get("AGENT_ROUTER_CODEMAP_NO_TREESITTER", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    return False


def _load_treesitter():
    """尝试导入 tree-sitter；没装返回 (None, 'regex')，绝不抛异常。"""
    if _treesitter_disabled():
        return None, "regex"
    if not _TS_CACHE["tried"]:
        get_parser = None
        source = ""
        try:
            import tree_sitter  # noqa: F401

            try:
                from tree_sitter_language_pack import get_parser as _gp  # type: ignore

                get_parser = _gp
                source = "tree_sitter_language_pack"
            except Exception:
                try:
                    from tree_sitter_languages import get_parser as _gp  # type: ignore

                    get_parser = _gp
                    source = "tree_sitter_languages"
                except Exception:
                    get_parser = None
                    source = ""
        except Exception:
            get_parser = None
            source = ""
        _TS_CACHE.update(tried=True, get_parser=get_parser, source=source)
    if _TS_CACHE["get_parser"] is None:
        return None, "regex"
    return _TS_CACHE["get_parser"], _TS_CACHE["source"]


def treesitter_available() -> bool:
    """当前环境能不能用 tree-sitter（注意会受环境变量影响）。"""
    get_parser, _source = _load_treesitter()
    return get_parser is not None


def _get_ts_parser(lang: str, rel: str = ""):
    """按内部语言名拿 tree-sitter 解析器；拿不到返回 None。"""
    get_parser, _source = _load_treesitter()
    if get_parser is None:
        return None
    ts_lang = TS_LANG_MAP.get(lang, lang)
    if lang == "typescript" and rel.lower().endswith(".tsx"):
        ts_lang = "tsx"
    if ts_lang in _TS_PARSER_CACHE:
        return _TS_PARSER_CACHE[ts_lang]
    try:
        parser = get_parser(ts_lang)
    except Exception:
        parser = None
    _TS_PARSER_CACHE[ts_lang] = parser
    return parser


# ---------------------------------------------------------------------------
# 通用小工具：屏蔽注释/字符串、行号映射、括号匹配
# ---------------------------------------------------------------------------


def _skip_string(text: str, i: int, quote: str, allow_newline: bool) -> int:
    """从引号位置跳到字符串结束位置（返回下一个待处理下标）。"""
    n = len(text)
    j = i + 1
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == quote:
            return j + 1
        if c == "\n" and not allow_newline:
            return j
        j += 1
    return n


def _mask_code(text: str, lang: str) -> str:
    """把注释和字符串内容替换成空格，长度与换行保持不变。

    这样正则匹配、括号配对就不会被注释/字符串里的假代码干扰。
    """
    n = len(text)
    out = list(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    hash_lang = lang in ("python", "shell", "ruby", "perl")
    if hash_lang:
        i = 0
        while i < n:
            c = text[i]
            if c == "#":
                j = text.find("\n", i)
                j = n if j < 0 else j
                blank(i, j)
                i = j
                continue
            if lang == "python" and text[i : i + 3] in ('"""', "'''"):
                q = text[i : i + 3]
                j = text.find(q, i + 3)
                j = n if j < 0 else j + 3
                blank(i, j)
                i = j
                continue
            if c in ('"', "'"):
                j = _skip_string(text, i, c, allow_newline=False)
                blank(i, j)
                i = j
                continue
            i += 1
    else:
        i = 0
        while i < n:
            c = text[i]
            if c == "/" and i + 1 < n and text[i + 1] == "/":
                j = text.find("\n", i)
                j = n if j < 0 else j
                blank(i, j)
                i = j
                continue
            if c == "/" and i + 1 < n and text[i + 1] == "*":
                j = text.find("*/", i + 2)
                j = n if j < 0 else j + 2
                blank(i, j)
                i = j
                continue
            if c in ('"', "'", "`"):
                if c == "'" and lang == "rust":
                    # Rust 的生命周期写法 'a 不是字符字面量，别误吞后面代码
                    j = text.find("'", i + 1, min(n, i + 12))
                    nl = text.find("\n", i + 1)
                    if j < 0 or (nl >= 0 and nl < j):
                        i += 1
                        continue
                allow_nl = c == "`" or lang == "go"
                j = _skip_string(text, i, c, allow_newline=allow_nl)
                blank(i, j)
                i = j
                continue
            i += 1
    return "".join(out)


def _line_starts(text: str) -> list[int]:
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts


def _line_of(starts: list[int], pos: int) -> int:
    """字符偏移转 1 起始行号。"""
    return bisect.bisect_right(starts, pos)


def _line_end_offset(text: str, starts: list[int], line: int) -> int:
    """某一行的结束偏移（不含换行）。"""
    if line < 1:
        return 0
    if line < len(starts):
        end = starts[line] - 1
        return max(end, starts[line - 1])
    return len(text)


def _find_matching_brace(masked: str, open_pos: int) -> int:
    depth = 0
    for i in range(open_pos, len(masked)):
        ch = masked[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return max(len(masked) - 1, 0)


def _find_matching_paren(masked: str, open_pos: int) -> int | None:
    depth = 0
    n = len(masked)
    for i in range(open_pos, n):
        ch = masked[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        elif ch == "\n" and depth > 10:
            # 异常情况保护，正常参数列表不会深成这样
            continue
    return None


def _find_body_open(masked: str, pos: int) -> int | None:
    """从 pos 往后找函数/类体的 '{'；先遇到 ';' 说明只是声明，返回 None。"""
    n = len(masked)
    i = pos
    while i < n:
        ch = masked[i]
        if ch == "{":
            return i
        if ch == ";":
            return None
        # 遇到文件结束自然退出
        i += 1
    return None


def _last_ident(text: str) -> str:
    """取字符串里最后一个标识符，例如 pkg.Base<T> -> Base。"""
    text = re.sub(r"<.*?>", "", text or "")
    text = re.sub(r"\[[^\]]*\]", "", text)
    ids = re.findall(r"[A-Za-z_$][\w$]*", text)
    return ids[-1] if ids else ""


def _split_bases(text: str) -> list[str]:
    """把继承列表拆成基类名列表。"""
    out: list[str] = []
    depth = 0
    buf = []
    for ch in text or "":
        if ch in "(<[":
            depth += 1
        elif ch in ")>]":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            name = _last_ident("".join(buf))
            if name and name not in COMMON_CALL_EXCLUDE:
                out.append(name)
            buf = []
            continue
        buf.append(ch)
    name = _last_ident("".join(buf))
    if name and name not in COMMON_CALL_EXCLUDE:
        out.append(name)
    return out


def _caller_by_offset(defs: list[dict], offset: int) -> int | None:
    """找包含该偏移的最内层定义（范围最小的那个）。"""
    best = None
    best_span = None
    for i, d in enumerate(defs):
        start = d.get("_start")
        end = d.get("_end")
        if start is None or end is None:
            continue
        if start <= offset <= end:
            span = end - start
            if best_span is None or span < best_span:
                best = i
                best_span = span
    return best


def _caller_by_line(defs: list[dict], line: int) -> int | None:
    """找包含该行的最内层定义（兼容没有偏移的简版解析）。"""
    best = None
    best_span = None
    for i, d in enumerate(defs):
        if d["start_line"] <= line <= d["end_line"]:
            span = d["end_line"] - d["start_line"]
            if best_span is None or span < best_span:
                best = i
                best_span = span
    return best


def _finalize_defs(defs: list[dict], assign_parents: bool) -> None:
    """补父级关系、限定名，并去掉内部偏移字段。"""
    if assign_parents:
        # 按范围包含关系找最内层父定义
        for i, d in enumerate(defs):
            if d.get("parent") is not None:
                continue
            start = d.get("_start")
            end = d.get("_end")
            if start is None or end is None:
                continue
            best = None
            best_span = None
            for j, other in enumerate(defs):
                if j == i:
                    continue
                os_ = other.get("_start")
                oe = other.get("_end")
                if os_ is None or oe is None:
                    continue
                if os_ < start and oe >= end:
                    span = oe - os_
                    if best_span is None or span < best_span:
                        best = j
                        best_span = span
            d["parent"] = best

    cache: dict[int, str] = {}

    def qual(i: int, depth: int = 0) -> str:
        if i in cache:
            return cache[i]
        d = defs[i]
        p = d.get("parent")
        if p is None or p == i or p < 0 or p >= len(defs) or depth > 50:
            name = d["name"]
        else:
            name = qual(p, depth + 1) + "." + d["name"]
        cache[i] = name
        return name

    for i, d in enumerate(defs):
        d["qualname"] = qual(i)
        if d.get("parent") is not None and not (0 <= d["parent"] < len(defs)):
            d["parent"] = None
        d.pop("_start", None)
        d.pop("_end", None)


# ---------------------------------------------------------------------------
# 正则解析器：语言各自实现
# ---------------------------------------------------------------------------


def _parse_python(text: str, masked: str, starts: list[int]) -> dict:
    raw_lines = text.splitlines()
    mlines = masked.splitlines()
    defs: list[dict] = []
    stack: list[dict] = []
    name_offsets: set[int] = set()
    class_header_spans: list[tuple[int, int]] = []
    last_nonblank = 0

    for lineno in range(1, len(mlines) + 1):
        line = mlines[lineno - 1]
        if not line.strip():
            continue
        exp = line.expandtabs(4)
        indent = len(exp) - len(exp.lstrip(" "))
        while stack and indent <= stack[-1]["indent"]:
            idx = stack.pop()["idx"]
            defs[idx]["end_line"] = last_nonblank or lineno - 1
        stripped = line.lstrip()
        line_start_off = starts[lineno - 1] if lineno - 1 < len(starts) else 0

        mc = re.match(r"class\s+([A-Za-z_]\w*)", stripped)
        md = re.match(r"(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(", stripped)
        if mc:
            name = mc.group(1)
            name_off = line_start_off + line.find(name, len(line) - len(stripped) + mc.start(1))
            name_offsets.add(name_off)
            bases: list[str] = []
            rest = stripped[mc.end() :]
            if rest.lstrip().startswith("("):
                p0 = rest.find("(")
                p1 = rest.find(")", p0)
                if p1 > 0:
                    bases = _split_bases(rest[p0 + 1 : p1])
            parent = stack[-1]["idx"] if stack else None
            idx = len(defs)
            header_end = starts[lineno] if lineno < len(starts) else len(masked)
            class_header_spans.append((line_start_off, header_end))
            defs.append(
                {
                    "name": name,
                    "kind": "class",
                    "start_line": lineno,
                    "end_line": lineno,
                    "parent": parent,
                    "bases": bases,
                    "_start": line_start_off,
                    "_end": header_end,
                }
            )
            stack.append({"idx": idx, "indent": indent})
        elif md:
            name = md.group(1)
            name_col = line.find(name, len(line) - len(stripped) + md.start(1))
            name_off = line_start_off + name_col
            name_offsets.add(name_off)
            parent = stack[-1]["idx"] if stack else None
            idx = len(defs)
            header_end = starts[lineno] if lineno < len(starts) else len(masked)
            defs.append(
                {
                    "name": name,
                    "kind": "function",
                    "start_line": lineno,
                    "end_line": lineno,
                    "parent": parent,
                    "bases": [],
                    "_start": line_start_off,
                    "_end": header_end,
                }
            )
            stack.append({"idx": idx, "indent": indent})
        last_nonblank = lineno

    while stack:
        idx = stack.pop()["idx"]
        defs[idx]["end_line"] = last_nonblank or defs[idx]["start_line"]

    # 用真实结束行修正偏移范围
    for d in defs:
        d["_start"] = starts[d["start_line"] - 1] if d["start_line"] - 1 < len(starts) else 0
        d["_end"] = _line_end_offset(masked, starts, d["end_line"]) + 1

    _finalize_defs(defs, assign_parents=False)

    imports = _parse_python_imports(text)
    calls: list[dict] = []
    for m in re.finditer(r"(?<![\w])([A-Za-z_]\w*)\s*\(", masked):
        name = m.group(1)
        if name in COMMON_CALL_EXCLUDE:
            continue
        off = m.start(1)
        if off in name_offsets:
            continue
        if any(a <= off < b for a, b in class_header_spans):
            continue
        line = _line_of(starts, off)
        caller = _caller_by_line(defs, line)
        calls.append({"name": name, "line": line, "caller": caller})
    return {"defs": defs, "imports": imports, "calls": calls}


def _parse_python_imports(text: str) -> list[dict]:
    imports: list[dict] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"\s*from\s+([.\w]*)\s+import\s+(.*)", line)
        if m:
            mod = m.group(1)
            rest = m.group(2)
            j = i
            while rest.count("(") > rest.count(")") and j + 1 < len(lines):
                j += 1
                rest += " " + lines[j]
            rest = re.sub(r"#.*$", "", rest)
            rest = rest.strip().strip("()")
            parts = mod.lstrip(".")
            level = len(mod) - len(parts)
            names: list[dict] = []
            for item in rest.split(","):
                item = item.strip()
                if not item or item == "*":
                    continue
                mm = re.match(r"([A-Za-z_]\w*)\s+as\s+([A-Za-z_]\w*)", item)
                if mm:
                    names.append({"name": mm.group(1), "alias": mm.group(2)})
                else:
                    mm2 = re.match(r"([A-Za-z_]\w*)", item)
                    if mm2:
                        names.append({"name": mm2.group(1), "alias": mm2.group(1)})
            imports.append(
                {
                    "module": parts,
                    "level": level,
                    "line": i + 1,
                    "names": names,
                    "_kind": "from",
                }
            )
            i = j + 1
            continue
        m = re.match(r"\s*import\s+(.*)", line)
        if m:
            rest = re.sub(r"#.*$", "", m.group(1)).strip()
            for item in rest.split(","):
                item = item.strip()
                if not item:
                    continue
                mm = re.match(r"([\w.]+)(?:\s+as\s+([A-Za-z_]\w*))?", item)
                if mm:
                    module = mm.group(1)
                    alias = mm.group(2) or module.split(".")[-1]
                    imports.append(
                        {
                            "module": module,
                            "level": 0,
                            "line": i + 1,
                            "names": [{"name": None, "alias": alias}],
                            "_kind": "import",
                        }
                    )
            i += 1
            continue
        i += 1
    return imports


def _parse_js_bindings(clause: str) -> list[dict]:
    names: list[dict] = []
    clause = (clause or "").strip()
    if not clause:
        return names
    mns = re.search(r"\*\s+as\s+([A-Za-z_$][\w$]*)", clause)
    if mns:
        names.append({"name": "*", "alias": mns.group(1)})
    mb = re.search(r"\{([^}]*)\}", clause)
    before = clause[: mb.start()] if mb else clause
    for part in re.split(r",", before):
        p = part.strip()
        if not p or p.startswith("*"):
            continue
        p = re.sub(r"^type\s+", "", p)
        mm = re.match(r"([A-Za-z_$][\w$]*)(?:\s+as\s+([A-Za-z_$][\w$]*))?", p)
        if mm:
            if mm.group(2):
                names.append({"name": mm.group(1), "alias": mm.group(2)})
            else:
                names.append({"name": "default", "alias": mm.group(1)})
    if mb:
        for item in mb.group(1).split(","):
            item = item.strip()
            if not item:
                continue
            item = re.sub(r"^type\s+", "", item)
            mm = re.match(r"([A-Za-z_$][\w$]*)\s+as\s+([A-Za-z_$][\w$]*)", item)
            if mm:
                names.append({"name": mm.group(1), "alias": mm.group(2)})
            else:
                mm2 = re.match(r"([A-Za-z_$][\w$]*)", item)
                if mm2:
                    names.append({"name": mm2.group(1), "alias": mm2.group(1)})
    return names


def _parse_js_imports(text: str, masked: str, starts: list[int]) -> list[dict]:
    imports: list[dict] = []
    seen: set[tuple] = set()

    def code_at(pos: int, word: str) -> bool:
        return masked[pos : pos + len(word)] == word

    # import ... from "..."
    pat = re.compile(r"\bimport\s+(?:type\s+)?([^;'\"`]*?)\s+from\s*['\"]([^'\"]+)['\"]", re.S)
    for m in pat.finditer(text):
        if not code_at(m.start(), "import"):
            continue
        clause, source = m.group(1), m.group(2)
        line = _line_of(starts, m.start())
        key = (source, line, "import")
        if key in seen:
            continue
        seen.add(key)
        imports.append(
            {
                "module": source,
                "level": 0,
                "line": line,
                "names": _parse_js_bindings(clause),
                "_kind": "js",
            }
        )

    # import "./side-effect.css"
    pat2 = re.compile(r"\bimport\s*['\"]([^'\"]+)['\"]")
    for m in pat2.finditer(text):
        if not code_at(m.start(), "import"):
            continue
        source = m.group(1)
        line = _line_of(starts, m.start())
        key = (source, line, "import")
        if key in seen:
            continue
        seen.add(key)
        imports.append(
            {"module": source, "level": 0, "line": line, "names": [], "_kind": "js"}
        )

    # export ... from "..."
    pat3 = re.compile(r"\bexport\s+[^;'\"`]*?\s+from\s*['\"]([^'\"]+)['\"]", re.S)
    for m in pat3.finditer(text):
        if not code_at(m.start(), "export"):
            continue
        source = m.group(1)
        line = _line_of(starts, m.start())
        clause = text[m.start() + 6 : m.start() + m.group(0).rfind("from")]
        key = (source, line, "export")
        if key in seen:
            continue
        seen.add(key)
        imports.append(
            {
                "module": source,
                "level": 0,
                "line": line,
                "names": _parse_js_bindings(clause),
                "_kind": "js",
            }
        )

    # require("...")
    pat4 = re.compile(r"\brequire\s*\(\s*['\"]([^'\"]+)['\"]\s*\)")
    for m in pat4.finditer(text):
        if not code_at(m.start(), "require"):
            continue
        source = m.group(1)
        line = _line_of(starts, m.start())
        names: list[dict] = []
        line_start = starts[line - 1] if line - 1 < len(starts) else 0
        before = text[line_start : m.start()]
        ma = re.search(r"(?:const|let|var)\s+([^=;\n]+?)\s*=\s*$", before)
        if ma:
            lhs = ma.group(1).strip()
            if lhs.startswith("{"):
                for item in lhs.strip("{} ").split(","):
                    item = item.strip()
                    if not item:
                        continue
                    mm = re.match(r"([A-Za-z_$][\w$]*)(?:\s*:\s*([A-Za-z_$][\w$]*))?", item)
                    if mm:
                        names.append(
                            {
                                "name": mm.group(1),
                                "alias": mm.group(2) or mm.group(1),
                            }
                        )
            elif re.fullmatch(r"[A-Za-z_$][\w$]*", lhs):
                names.append({"name": "default", "alias": lhs})
        key = (source, line, "require")
        if key in seen:
            continue
        seen.add(key)
        imports.append(
            {"module": source, "level": 0, "line": line, "names": names, "_kind": "js"}
        )
    return imports


def _parse_js(text: str, masked: str, starts: list[int], lang: str) -> dict:
    defs: list[dict] = []
    header_spans: list[tuple[int, int]] = []
    class_ranges: list[tuple[int, int]] = []

    def add_def(name: str, kind: str, start_off: int, end_off: int, bases=None) -> int:
        idx = len(defs)
        defs.append(
            {
                "name": name,
                "kind": kind,
                "start_line": _line_of(starts, start_off),
                "end_line": _line_of(starts, max(start_off, end_off)),
                "parent": None,
                "bases": bases or [],
                "_start": start_off,
                "_end": end_off,
            }
        )
        return idx

    # 类
    for m in re.finditer(
        r"(?<![\w$])class\s+([A-Za-z_$][\w$]*)(?:\s+extends\s+([A-Za-z_$][\w$.]*))?",
        masked,
    ):
        name = m.group(1)
        base = m.group(2)
        body = _find_body_open(masked, m.end())
        if body is None:
            continue
        close = _find_matching_brace(masked, body)
        add_def(name, "class", m.start(), close, [_last_ident(base)] if base else [])
        header_spans.append((m.start(), body + 1))
        class_ranges.append((body + 1, close))

    # function 声明
    for m in re.finditer(r"(?<![\w$])function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(", masked):
        name = m.group(1)
        open_paren = m.end() - 1
        close_paren = _find_matching_paren(masked, open_paren)
        if close_paren is None:
            continue
        body = _find_body_open(masked, close_paren + 1)
        if body is None:
            continue
        close = _find_matching_brace(masked, body)
        add_def(name, "function", m.start(), close)
        header_spans.append((m.start(), body + 1))

    # const foo = (...) => / function 表达式
    arrow_pat = re.compile(
        r"(?<![\w$])(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=;\n]+)?=\s*"
        r"(?:async\s+)?(?:function\b[^(]*\([^)]*\)\s*(?::[^={\n]+)?|(?:\([^;=\n]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=>\n]+)?=>)"
    )
    for m in arrow_pat.finditer(masked):
        name = m.group(1)
        after = m.end()
        n = len(masked)
        while after < n and masked[after] in " \t\r\n":
            after += 1
        if after < n and masked[after] == "{":
            close = _find_matching_brace(masked, after)
            add_def(name, "function", m.start(), close)
            header_spans.append((m.start(), after + 1))
        else:
            # 表达式体箭头函数：范围到分号/行尾
            semi = masked.find(";", m.end())
            nl = masked.find("\n", m.end())
            end_off = n
            if semi >= 0 and (nl < 0 or semi < nl):
                end_off = semi
            elif nl >= 0:
                end_off = nl
            add_def(name, "function", m.start(), end_off)
            header_spans.append((m.start(), m.end()))

    # 类里的方法定义
    method_pat = re.compile(
        r"(?:^|[\n;{}])[ \t]*"
        r"(?:(?:public|private|protected|static|async|readonly|override|abstract|get|set)\s+)*"
        r"([A-Za-z_$][\w$]*)\s*(?:<[^>\n]*>)?\s*\("
    )
    for body_start, body_end in class_ranges:
        body_text = masked[body_start:body_end]
        # 计算体里每个位置之前的括号深度，方便只取类体最外层方法
        depth_prefix = [0] * (len(body_text) + 1)
        depth = 0
        for k, ch in enumerate(body_text):
            depth_prefix[k] = depth
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth = max(0, depth - 1)
        depth_prefix[len(body_text)] = depth
        for m in method_pat.finditer(body_text):
            name = m.group(1)
            if name in COMMON_CALL_EXCLUDE:
                continue
            name_rel = m.start(1)
            if depth_prefix[name_rel] != 0:
                continue
            abs_name = body_start + name_rel
            open_paren_rel = m.end() - 1
            abs_open = body_start + open_paren_rel
            close_paren = _find_matching_paren(masked, abs_open)
            if close_paren is None:
                continue
            # 跳过 TS 返回类型，找到方法体 '{'
            i = close_paren + 1
            while i < len(masked) and masked[i] in " \t\r\n":
                i += 1
            if i < len(masked) and masked[i] == ":":
                # 跳过返回类型直到 '{' 或 ';'
                while i < len(masked) and masked[i] not in "{;":
                    i += 1
            if i >= len(masked) or masked[i] != "{":
                continue
            close = _find_matching_brace(masked, i)
            start_off = body_start + m.start(1)
            # 行首修饰符也算在同一行，起始位置往行首退一点用于行号
            line_start = starts[_line_of(starts, start_off) - 1] if starts else 0
            add_def(name, "function", line_start, close)
            header_spans.append((start_off, i + 1))

    _finalize_defs(defs, assign_parents=True)

    imports = _parse_js_imports(text, masked, starts)
    calls: list[dict] = []
    for m in re.finditer(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(", masked):
        name = m.group(1)
        if name in COMMON_CALL_EXCLUDE:
            continue
        off = m.start(1)
        if any(a <= off < b for a, b in header_spans):
            continue
        line = _line_of(starts, off)
        caller = _caller_by_line(defs, line)
        calls.append({"name": name, "line": line, "caller": caller})
    return {"defs": defs, "imports": imports, "calls": calls}


def _generic_brace_calls(
    masked: str,
    starts: list[int],
    defs: list[dict],
    header_spans: list[tuple[int, int]],
    extra_exclude: set[str] | None = None,
) -> list[dict]:
    exclude = COMMON_CALL_EXCLUDE | (extra_exclude or set())
    calls: list[dict] = []
    for m in re.finditer(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(", masked):
        name = m.group(1)
        if name in exclude:
            continue
        off = m.start(1)
        if any(a <= off < b for a, b in header_spans):
            continue
        line = _line_of(starts, off)
        line_start = starts[line - 1] if line - 1 < len(starts) else 0
        if masked[line_start:off].lstrip().startswith("#"):
            continue
        caller = _caller_by_line(defs, line)
        calls.append({"name": name, "line": line, "caller": caller})
    return calls


def _parse_go(text: str, masked: str, starts: list[int]) -> dict:
    defs: list[dict] = []
    header_spans: list[tuple[int, int]] = []

    for m in re.finditer(r"(?<![\w])type\s+([A-Za-z_]\w*)\s+(struct|interface)\b", masked):
        name = m.group(1)
        body = _find_body_open(masked, m.end())
        if body is None:
            continue
        close = _find_matching_brace(masked, body)
        defs.append(
            {
                "name": name,
                "kind": "class",
                "start_line": _line_of(starts, m.start()),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": [],
                "_start": m.start(),
                "_end": close,
            }
        )
        header_spans.append((m.start(), body + 1))

    for m in re.finditer(
        r"(?<![\w])func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\(", masked
    ):
        name = m.group(1)
        open_paren = m.end() - 1
        close_paren = _find_matching_paren(masked, open_paren)
        if close_paren is None:
            continue
        body = _find_body_open(masked, close_paren + 1)
        if body is None:
            continue
        close = _find_matching_brace(masked, body)
        defs.append(
            {
                "name": name,
                "kind": "function",
                "start_line": _line_of(starts, m.start()),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": [],
                "_start": m.start(),
                "_end": close,
            }
        )
        header_spans.append((m.start(), body + 1))

    _finalize_defs(defs, assign_parents=True)
    imports: list[dict] = []
    # import ( ... ) 分组
    for m in re.finditer(r"(?<![\w])import\s*\(([^)]*)\)", masked):
        block_start = m.start(1)
        block = text[m.start(1) : m.end(1)]
        for mm in re.finditer(r"(?:([A-Za-z_]\w*|\.|_)\s+)?[\"']([^\"']+)[\"']", block):
            alias = mm.group(1) or ""
            module = mm.group(2)
            line = _line_of(starts, block_start + mm.start())
            imports.append(
                {
                    "module": module,
                    "level": 0,
                    "line": line,
                    "names": [{"name": "*", "alias": alias or module.split("/")[-1]}],
                    "_kind": "go",
                }
            )
    # 单行 import "fmt"
    for m in re.finditer(r"(?<![\w])import\s+(?:([A-Za-z_]\w*|\.|_)\s+)?[\"']([^\"']+)[\"']", text):
        if masked[m.start() : m.start() + 6] != "import":
            continue
        alias = m.group(1) or ""
        module = m.group(2)
        line = _line_of(starts, m.start())
        imports.append(
            {
                "module": module,
                "level": 0,
                "line": line,
                "names": [{"name": "*", "alias": alias or module.split("/")[-1]}],
                "_kind": "go",
            }
        )
    # 去重
    uniq = []
    seen = set()
    for imp in imports:
        key = (imp["module"], imp["line"])
        if key not in seen:
            seen.add(key)
            uniq.append(imp)
    calls = _generic_brace_calls(masked, starts, defs, header_spans)
    return {"defs": defs, "imports": uniq, "calls": calls}


def _parse_java(text: str, masked: str, starts: list[int]) -> dict:
    defs: list[dict] = []
    header_spans: list[tuple[int, int]] = []
    class_names: set[str] = set()

    type_pat = re.compile(
        r"(?<![\w])(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)"
        r"(?:\s+extends\s+([A-Za-z_$][\w$.,\s]*?))?(?:\s+implements\s+[^{]+)?(?=\s*\{|\s+extends|\s+implements)"
    )
    for m in re.finditer(r"(?<![\w])(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)", masked):
        name = m.group(1)
        # 头部文本到 '{' 为止，用来抽 extends
        brace = _find_body_open(masked, m.end())
        if brace is None:
            continue
        header_text = masked[m.end() : min(brace, m.end() + 300)]
        bases: list[str] = []
        me = re.search(r"\bextends\s+([\w$.<>,\s]+?)(?:\bimplements\b|$)", header_text)
        if me:
            bases = _split_bases(me.group(1))
        close = _find_matching_brace(masked, brace)
        defs.append(
            {
                "name": name,
                "kind": "class",
                "start_line": _line_of(starts, m.start()),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": bases,
                "_start": m.start(),
                "_end": close,
            }
        )
        header_spans.append((m.start(), brace + 1))
        class_names.add(name)
    del type_pat

    method_pat = re.compile(
        r"(?m)^[ \t]*(?:(?:public|private|protected|static|final|abstract|synchronized|native|default|strictfp)\s+)*"
        r"(?:<[^>\n]+>\s*)?"
        r"(?:[A-Za-z_$][\w$<>\[\].,?\s]*?)\s+"
        r"([A-Za-z_$][\w$]*)\s*\([^;{}]*\)\s*"
        r"(?:throws\s+[\w.,\s]+)?\{"
    )
    for m in method_pat.finditer(masked):
        name = m.group(1)
        if name in COMMON_CALL_EXCLUDE:
            continue
        brace = m.end() - 1
        close = _find_matching_brace(masked, brace)
        start_off = m.start(1)
        defs.append(
            {
                "name": name,
                "kind": "function",
                "start_line": _line_of(starts, start_off),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": [],
                "_start": start_off,
                "_end": close,
            }
        )
        header_spans.append((m.start(), brace + 1))

    # 构造函数
    ctor_pat = re.compile(
        r"(?m)^[ \t]*(?:(?:public|private|protected)\s+)?"
        r"([A-Z][A-Za-z0-9_$]*)\s*\([^;{}]*\)\s*"
        r"(?:throws\s+[\w.,\s]+)?\{"
    )
    for m in ctor_pat.finditer(masked):
        name = m.group(1)
        if name not in class_names:
            continue
        brace = m.end() - 1
        if any(d["name"] == name and d["start_line"] == _line_of(starts, m.start(1)) for d in defs):
            continue
        close = _find_matching_brace(masked, brace)
        defs.append(
            {
                "name": name,
                "kind": "function",
                "start_line": _line_of(starts, m.start(1)),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": [],
                "_start": m.start(1),
                "_end": close,
            }
        )
        header_spans.append((m.start(), brace + 1))

    _finalize_defs(defs, assign_parents=True)
    imports: list[dict] = []
    for i, line in enumerate(text.splitlines(), start=1):
        m = re.match(r"\s*import\s+(?:static\s+)?([\w.*]+)\s*;", line)
        if m:
            imports.append(
                {
                    "module": m.group(1),
                    "level": 0,
                    "line": i,
                    "names": [],
                    "_kind": "java",
                }
            )
    calls = _generic_brace_calls(masked, starts, defs, header_spans)
    return {"defs": defs, "imports": imports, "calls": calls}


def _parse_c_like(text: str, masked: str, starts: list[int], lang: str) -> dict:
    defs: list[dict] = []
    header_spans: list[tuple[int, int]] = []
    class_names: set[str] = set()

    # 类/结构体
    for m in re.finditer(
        r"(?<![\w])(?:class|struct|union|enum)\s+([A-Za-z_]\w*)(?:\s+final)?",
        masked,
    ):
        name = m.group(1)
        body = _find_body_open(masked, m.end())
        if body is None:
            continue
        header_text = masked[m.end() : min(body, m.end() + 300)]
        bases: list[str] = []
        if lang == "cpp" and ":" in header_text:
            bases = _split_bases(header_text.split(":", 1)[1])
        close = _find_matching_brace(masked, body)
        defs.append(
            {
                "name": name,
                "kind": "class",
                "start_line": _line_of(starts, m.start()),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": bases,
                "_start": m.start(),
                "_end": close,
            }
        )
        header_spans.append((m.start(), body + 1))
        class_names.add(name)

    func_pat = re.compile(
        r"(?m)^[ \t]*(?:(?:static|inline|extern|virtual|explicit|constexpr|friend|const|"
        r"unsigned|signed|struct|enum|class|typename|__inline|__forceinline)\s+)*"
        r"(?:[A-Za-z_][\w:*&<>,\[\]]+?[ \t]+)"
        r"([A-Za-z_][\w:]*)\s*\([^;{}]*\)\s*"
        r"(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?(?:final\s*)?\{"
    )
    for m in func_pat.finditer(masked):
        raw_name = m.group(1)
        name = raw_name.split("::")[-1]
        if name in COMMON_CALL_EXCLUDE or raw_name in COMMON_CALL_EXCLUDE:
            continue
        line_start_text = masked[m.start() : m.end(1)].lstrip()
        if line_start_text.startswith("#") or line_start_text.split(" ", 1)[0] in (
            "if",
            "for",
            "while",
            "switch",
            "return",
        ):
            continue
        brace = m.end() - 1
        close = _find_matching_brace(masked, brace)
        start_off = m.start(1) + m.group(1).rfind(name)
        defs.append(
            {
                "name": name,
                "kind": "function",
                "start_line": _line_of(starts, start_off),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": [],
                "_start": start_off,
                "_end": close,
            }
        )
        header_spans.append((m.start(), brace + 1))

    # 类里的构造函数（如 Foo(int x) {）
    if lang == "cpp" and class_names:
        ctor_pat = re.compile(
            r"(?m)^[ \t]*(?:(?:explicit|inline|constexpr)\s+)*([A-Za-z_]\w*)\s*\([^;{}]*\)\s*"
            r"(?::[^{;]+)?\{"
        )
        for m in ctor_pat.finditer(masked):
            name = m.group(1)
            if name not in class_names:
                continue
            if any(d["name"] == name and d["start_line"] == _line_of(starts, m.start(1)) for d in defs):
                continue
            brace = m.end() - 1
            close = _find_matching_brace(masked, brace)
            defs.append(
                {
                    "name": name,
                    "kind": "function",
                    "start_line": _line_of(starts, m.start(1)),
                    "end_line": _line_of(starts, close),
                    "parent": None,
                    "bases": [],
                    "_start": m.start(1),
                    "_end": close,
                }
            )
            header_spans.append((m.start(), brace + 1))

    _finalize_defs(defs, assign_parents=True)
    imports: list[dict] = []
    for i, line in enumerate(text.splitlines(), start=1):
        m = re.match(r"\s*#\s*include\s*([<\"])([^>\"]+)[>\"]", line)
        if m:
            imports.append(
                {
                    "module": m.group(2),
                    "level": 0,
                    "line": i,
                    "names": [],
                    "_kind": "quote" if m.group(1) == '"' else "angle",
                }
            )
    calls = _generic_brace_calls(masked, starts, defs, header_spans)
    return {"defs": defs, "imports": imports, "calls": calls}


def _parse_rust(text: str, masked: str, starts: list[int]) -> dict:
    defs: list[dict] = []
    header_spans: list[tuple[int, int]] = []

    for m in re.finditer(
        r"(?<![\w])(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_]\w*)",
        masked,
    ):
        name = m.group(1)
        body = _find_body_open(masked, m.end())
        if body is None:
            # 单元结构体 struct Foo; 也当成类
            semi = masked.find(";", m.end())
            nl = masked.find("\n", m.end())
            end = semi if semi >= 0 else (nl if nl >= 0 else m.end())
            defs.append(
                {
                    "name": name,
                    "kind": "class",
                    "start_line": _line_of(starts, m.start()),
                    "end_line": _line_of(starts, end),
                    "parent": None,
                    "bases": [],
                    "_start": m.start(),
                    "_end": end,
                }
            )
            continue
        close = _find_matching_brace(masked, body)
        bases: list[str] = []
        if "trait" in masked[m.start() : m.start() + 30]:
            mb = re.search(r":\s*([^{]+)", masked[m.end() : min(body, m.end() + 200)])
            if mb:
                bases = _split_bases(mb.group(1))
        defs.append(
            {
                "name": name,
                "kind": "class",
                "start_line": _line_of(starts, m.start()),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": bases,
                "_start": m.start(),
                "_end": close,
            }
        )
        header_spans.append((m.start(), body + 1))

    for m in re.finditer(
        r"(?<![\w])(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:const\s+)?"
        r"(?:extern\s+\"[^\"]*\"\s+)?fn\s+([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\(",
        masked,
    ):
        name = m.group(1)
        open_paren = m.end() - 1
        close_paren = _find_matching_paren(masked, open_paren)
        if close_paren is None:
            continue
        i = close_paren + 1
        while i < len(masked) and masked[i] not in "{;":
            i += 1
        if i >= len(masked) or masked[i] != "{":
            continue
        close = _find_matching_brace(masked, i)
        defs.append(
            {
                "name": name,
                "kind": "function",
                "start_line": _line_of(starts, m.start()),
                "end_line": _line_of(starts, close),
                "parent": None,
                "bases": [],
                "_start": m.start(),
                "_end": close,
            }
        )
        header_spans.append((m.start(), i + 1))

    _finalize_defs(defs, assign_parents=True)
    imports: list[dict] = []
    for m in re.finditer(r"(?<![\w])use\s+([^;]+);", masked):
        module = re.sub(r"\s+", " ", m.group(1).strip())
        module = module.split("::")[0] if module.startswith("crate::") else module
        line = _line_of(starts, m.start())
        imports.append(
            {"module": module, "level": 0, "line": line, "names": [], "_kind": "use"}
        )
    for m in re.finditer(r"(?m)^\s*(?:pub\s+)?mod\s+([A-Za-z_]\w*)\s*;", masked):
        imports.append(
            {
                "module": m.group(1),
                "level": 0,
                "line": _line_of(starts, m.start(1)),
                "names": [],
                "_kind": "rustmod",
            }
        )
    calls = _generic_brace_calls(masked, starts, defs, header_spans)
    return {"defs": defs, "imports": imports, "calls": calls}


def _parse_shell(text: str, masked: str, starts: list[int]) -> dict:
    defs: list[dict] = []
    header_spans: list[tuple[int, int]] = []

    patterns = [
        re.compile(r"(?m)^[ \t]*function\s+([A-Za-z_][\w-]*)\s*(?:\(\s*\))?\s*\{?"),
        re.compile(r"(?m)^[ \t]*([A-Za-z_][\w-]*)\s*\(\s*\)\s*\{?"),
    ]
    seen_lines: set[int] = set()
    for pat in patterns:
        for m in pat.finditer(masked):
            name = m.group(1)
            line = _line_of(starts, m.start(1))
            if line in seen_lines or name in COMMON_CALL_EXCLUDE:
                continue
            # 跳过 if ... 之类的语法
            if name in ("if", "for", "while", "until", "case", "function", "then", "do"):
                continue
            line_start = starts[line - 1]
            before = masked[line_start : m.start(1)].strip()
            if before and not before.startswith("function"):
                # 第二类模式前面只能是行首/function，第一类由正则限定
                if not re.fullmatch(r"function", before):
                    continue
            # 函数体大括号通常就在同一行（可能已被正则的可选 \{? 吃掉）
            line_end = _line_end_offset(masked, starts, line)
            brace = masked.find("{", m.start(), line_end + 1)
            if brace >= 0:
                close = _find_matching_brace(masked, brace)
                end_off = close
                body_open = brace + 1
            else:
                # 没有大括号的简写函数体：范围到行尾
                end_off = line_end
                body_open = m.end()
            defs.append(
                {
                    "name": name,
                    "kind": "function",
                    "start_line": line,
                    "end_line": _line_of(starts, end_off),
                    "parent": None,
                    "bases": [],
                    "_start": m.start(1),
                    "_end": end_off,
                }
            )
            header_spans.append((m.start(), body_open))
            seen_lines.add(line)

    _finalize_defs(defs, assign_parents=True)
    imports: list[dict] = []
    for i, line in enumerate(text.splitlines(), start=1):
        m = re.match(r"\s*(?:source|\.)\s+([^\s;|&]+)", line)
        if m:
            imports.append(
                {"module": m.group(1), "level": 0, "line": i, "names": [], "_kind": "source"}
            )
    # Shell 调用点：行首命令词和管道后的命令词
    calls: list[dict] = []
    shell_kw = {
        "if",
        "then",
        "else",
        "elif",
        "fi",
        "for",
        "in",
        "do",
        "done",
        "while",
        "until",
        "case",
        "esac",
        "function",
        "return",
        "exit",
        "export",
        "local",
        "readonly",
        "set",
        "unset",
        "source",
        "echo",
        "printf",
        "cd",
        "test",
        "[",
        "[[",
        "true",
        "false",
    }
    for idx_line, line in enumerate(masked.splitlines(), start=1):
        line_start = starts[idx_line - 1]
        pos = 0
        first = True
        while pos <= len(line):
            if first:
                pat = r"^[ \t]*([A-Za-z_][\w-]*)\b"
            else:
                pat = r"[|;&]\s*([A-Za-z_][\w-]*)\b"
            m = re.search(pat, line[pos:])
            if not m:
                break
            first = False
            name = m.group(1)
            abs_off = line_start + pos + m.start(1)
            pos = pos + m.end()
            if name in shell_kw:
                continue
            if any(a <= abs_off < b for a, b in header_spans):
                continue
            caller = _caller_by_line(defs, idx_line)
            calls.append({"name": name, "line": idx_line, "caller": caller})
    return {"defs": defs, "imports": imports, "calls": calls}


def _parse_html(text: str, masked: str, starts: list[int]) -> dict:
    defs: list[dict] = []
    imports: list[dict] = []
    calls: list[dict] = []

    # script src / link href 当导入
    for m in re.finditer(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", text, re.I):
        imports.append(
            {
                "module": m.group(1),
                "level": 0,
                "line": _line_of(starts, m.start()),
                "names": [],
                "_kind": "html",
            }
        )
    for m in re.finditer(
        r"<link\b[^>]*\bhref\s*=\s*[\"']([^\"']+\.css[^\"']*)[\"']", text, re.I
    ):
        imports.append(
            {
                "module": m.group(1),
                "level": 0,
                "line": _line_of(starts, m.start()),
                "names": [],
                "_kind": "html",
            }
        )

    # 内联 <script> 里的 JS 定义/导入/调用，行号平移到 HTML 里
    for m in re.finditer(r"<script\b([^>]*)>([\s\S]*?)</script>", text, re.I):
        attrs, body = m.group(1), m.group(2)
        if re.search(r"\bsrc\s*=", attrs, re.I) or not body.strip():
            continue
        if re.search(r"\btype\s*=\s*[\"'](?!text/javascript|module|application/javascript)", attrs, re.I):
            continue
        body_start = m.start(2)
        base_line = _line_of(starts, body_start)
        sub_masked = _mask_code(body, "javascript")
        sub_starts = _line_starts(body)
        sub = _parse_js(body, sub_masked, sub_starts, "javascript")
        def_base = len(defs)
        for d in sub["defs"]:
            nd = dict(d)
            nd["start_line"] = d["start_line"] + base_line - 1
            nd["end_line"] = d["end_line"] + base_line - 1
            nd["parent"] = (d["parent"] + def_base) if d.get("parent") is not None else None
            nd["_start"] = body_start + (sub_starts[d["start_line"] - 1] if d["start_line"] - 1 < len(sub_starts) else 0)
            nd["_end"] = body_start + (sub_starts[d["end_line"] - 1] if d["end_line"] - 1 < len(sub_starts) else 0) + 1
            defs.append(nd)
        for imp in sub["imports"]:
            ni = dict(imp)
            ni["line"] = imp["line"] + base_line - 1
            imports.append(ni)
        for c in sub["calls"]:
            nc = dict(c)
            nc["line"] = c["line"] + base_line - 1
            nc["caller"] = (c["caller"] + def_base) if c.get("caller") is not None else None
            calls.append(nc)
    if defs:
        _finalize_defs(defs, assign_parents=False)
    return {"defs": defs, "imports": imports, "calls": calls}


def _parse_css(text: str, masked: str, starts: list[int]) -> dict:
    defs: list[dict] = []
    imports: list[dict] = []
    seen: set[str] = set()

    for m in re.finditer(r"\.([A-Za-z_-][\w-]*)\s*(?=[,{])", masked):
        name = m.group(1)
        if name in seen:
            continue
        seen.add(name)
        line = _line_of(starts, m.start(1))
        brace = masked.find("{", m.end())
        close_line = line
        if brace >= 0:
            close = _find_matching_brace(masked, brace)
            close_line = _line_of(starts, close)
        defs.append(
            {
                "name": name,
                "kind": "class",
                "start_line": line,
                "end_line": close_line,
                "parent": None,
                "bases": [],
                "_start": m.start(1),
                "_end": _line_end_offset(masked, starts, close_line),
            }
        )
    _finalize_defs(defs, assign_parents=False)

    for m in re.finditer(
        r"@import\s+(?:url\(\s*)?[\"']?([^\"')\s;]+)[\"']?\s*\)?\s*;", text
    ):
        imports.append(
            {
                "module": m.group(1),
                "level": 0,
                "line": _line_of(starts, m.start()),
                "names": [],
                "_kind": "css",
            }
        )
    return {"defs": defs, "imports": imports, "calls": []}


def _parse_regex(text: str, lang: str, rel: str = "") -> dict:
    """内置正则解析器入口：解析一个文件，返回定义/导入/调用。"""
    masked = _mask_code(text, lang)
    starts = _line_starts(text)
    if lang == "python":
        result = _parse_python(text, masked, starts)
    elif lang in ("javascript", "typescript"):
        result = _parse_js(text, masked, starts, lang)
    elif lang == "go":
        result = _parse_go(text, masked, starts)
    elif lang == "java":
        result = _parse_java(text, masked, starts)
    elif lang in ("c", "cpp"):
        result = _parse_c_like(text, masked, starts, lang)
    elif lang == "rust":
        result = _parse_rust(text, masked, starts)
    elif lang == "shell":
        result = _parse_shell(text, masked, starts)
    elif lang == "html":
        result = _parse_html(text, masked, starts)
    elif lang == "css":
        result = _parse_css(text, masked, starts)
    else:
        result = {"defs": [], "imports": [], "calls": []}
    result["parser"] = "regex"
    return result


# ---------------------------------------------------------------------------
# tree-sitter 解析器（可选；产出与正则解析器相同的结构）
# ---------------------------------------------------------------------------

TS_CLASS_TYPES = {
    "class_definition",
    "class_declaration",
    "class_specifier",
    "struct_specifier",
    "struct_item",
    "union_specifier",
    "enum_specifier",
    "enum_declaration",
    "enum_item",
    "interface_declaration",
    "trait_item",
    "record_declaration",
    "object_declaration",
    "interface_body",
}

TS_FUNCTION_TYPES = {
    "function_definition",
    "function_declaration",
    "method_definition",
    "method_declaration",
    "constructor_declaration",
    "function_item",
    "generator_function_declaration",
    "subroutine_declaration",
    "function_signature",
    "method",
}

TS_CALL_TYPES = {
    "call",
    "call_expression",
    "method_invocation",
    "object_creation_expression",
    "new_expression",
    "function_call",
    "macro_invocation",
}

TS_IMPORT_TYPES = {
    "import_statement",
    "import_from_statement",
    "import_declaration",
    "import_spec",
    "preproc_include",
    "use_declaration",
    "import_directive",
}


def _ts_text(node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _ts_node_name(node, source: bytes, lang: str) -> str:
    for field in ("name", "function", "declarator"):
        try:
            child = node.child_by_field_name(field)
        except Exception:
            child = None
        if child is None:
            continue
        if field == "name":
            txt = _ts_text(child, source).strip()
            mm = re.search(r"([A-Za-z_$][\w$]*)\s*$", txt)
            if mm:
                return mm.group(1)
    # 递归找 declarator 里的标识符
    try:
        decl = node.child_by_field_name("declarator")
    except Exception:
        decl = None
    cur = decl
    guard = 0
    while cur is not None and guard < 8:
        guard += 1
        txt = _ts_text(cur, source).strip()
        if re.fullmatch(r"[A-Za-z_$][\w$:]*", txt):
            return txt.split(":")[-1]
        try:
            nxt = cur.child_by_field_name("declarator")
        except Exception:
            nxt = None
        if nxt is None:
            ids = [
                c
                for c in getattr(cur, "named_children", [])
                if c.type in ("identifier", "field_identifier", "property_identifier", "type_identifier")
            ]
            if ids:
                return _ts_text(ids[0], source).split(":")[-1]
            cur = None
        else:
            cur = nxt
    # 兜底：节点开头文本里第一个标识符（C 系函数常见）
    txt = _ts_text(node, source)[:200]
    if lang in ("c", "cpp"):
        mm = re.search(r"([A-Za-z_]\w*)\s*\(", txt)
        if mm:
            return mm.group(1)
    if lang in ("ruby", "php", "lua", "elixir"):
        mm = re.search(r"(?:def|function|fn)\s+([A-Za-z_]\w*)", txt)
        if mm:
            return mm.group(1)
    mm = re.search(r"([A-Za-z_$][\w$]*)\s*[(<]", txt)
    return mm.group(1) if mm else ""


def _ts_bases(node, source: bytes, lang: str, name: str) -> list[str]:
    header = _ts_text(node, source)[:500]
    if lang == "python":
        mh = re.search(r"class\s+" + re.escape(name) + r"\s*\(([^)]*)\)", header)
        return _split_bases(mh.group(1)) if mh else []
    if lang in ("javascript", "typescript"):
        mh = re.search(r"\bextends\s+([A-Za-z_$][\w$.]*)", header)
        return [_last_ident(mh.group(1))] if mh else []
    if lang == "java":
        mh = re.search(r"\bextends\s+([\w$.<>,\s]+?)(?:\bimplements\b|\{)", header)
        return _split_bases(mh.group(1)) if mh else []
    if lang in ("c", "cpp"):
        mh = re.search(r"(?:class|struct)\s+" + re.escape(name) + r"[^:{]*:\s*([^{]+)", header)
        return _split_bases(mh.group(1)) if mh else []
    if lang == "rust":
        mh = re.search(r"trait\s+" + re.escape(name) + r"[^:{]*:\s*([^{]+)", header)
        return _split_bases(mh.group(1)) if mh else []
    return []


def _ts_imports_from_text(snippet: str, lang: str, line_offset: int) -> list[dict]:
    """把 tree-sitter 抓到的导入语句文本交给对应语言的导入解析逻辑。"""
    out: list[dict] = []
    if lang == "python":
        out = _parse_python_imports(snippet)
    elif lang in ("javascript", "typescript") or lang in ("tsx", "vue", "svelte"):
        masked = _mask_code(snippet, "javascript")
        out = _parse_js_imports(snippet, masked, _line_starts(snippet))
    elif lang == "go":
        for m in re.finditer(r"(?:([A-Za-z_]\w*|\.|_)\s+)?[\"']([^\"']+)[\"']", snippet):
            out.append(
                {
                    "module": m.group(2),
                    "level": 0,
                    "line": _line_of(_line_starts(snippet), m.start()),
                    "names": [{"name": "*", "alias": m.group(1) or m.group(2).split("/")[-1]}],
                    "_kind": "go",
                }
            )
    elif lang == "java":
        m = re.search(r"import\s+(?:static\s+)?([\w.*]+)", snippet)
        if m:
            out.append({"module": m.group(1), "level": 0, "line": 1, "names": [], "_kind": "java"})
    elif lang in ("c", "cpp"):
        m = re.search(r"#\s*include\s*([<\"])([^>\"]+)[>\"]", snippet)
        if m:
            out.append(
                {
                    "module": m.group(2),
                    "level": 0,
                    "line": 1,
                    "names": [],
                    "_kind": "quote" if m.group(1) == '"' else "angle",
                }
            )
    elif lang == "rust":
        m = re.search(r"use\s+([^;]+);", snippet)
        if m:
            out.append({"module": m.group(1).strip(), "level": 0, "line": 1, "names": [], "_kind": "use"})
        m2 = re.search(r"\bmod\s+([A-Za-z_]\w*)\s*;", snippet)
        if m2:
            out.append({"module": m2.group(1), "level": 0, "line": 1, "names": [], "_kind": "rustmod"})
    for imp in out:
        imp["line"] = int(imp.get("line", 1)) + line_offset
    return out


def _parse_treesitter(text: str, lang: str, rel: str) -> dict | None:
    """用 tree-sitter 解析；不可用/失败返回 None，交回正则解析器。"""
    # HTML / CSS 用内置解析器更稳（AST 节点差异大，而且这两种语言结构简单）
    if lang in ("html", "css"):
        return None
    parser = _get_ts_parser(lang, rel)
    if parser is None:
        return None
    source = text.encode("utf-8", "replace")
    try:
        tree = parser.parse(source)
    except Exception:
        return None
    if tree is None or getattr(tree, "root_node", None) is None:
        return None
    root = tree.root_node
    if getattr(root, "type", "") == "ERROR" and getattr(root, "child_count", 0) == 0:
        return None

    defs: list[dict] = []
    raw_calls: list[dict] = []
    imports: list[dict] = []
    ts_lang = TS_LANG_MAP.get(lang, lang)

    stack = [root]
    seen_nodes: set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen_nodes:
            continue
        seen_nodes.add(id(node))
        ntype = node.type

        # 跳过匿名节点，只遍历命名节点和根
        try:
            children = list(node.named_children)
        except Exception:
            children = []
        for c in reversed(children):
            stack.append(c)

        if ntype in TS_CLASS_TYPES:
            name = _ts_node_name(node, source, lang)
            if name:
                kind = "class"
                defs.append(
                    {
                        "name": name,
                        "kind": kind,
                        "start_line": node.start_point[0] + 1,
                        "end_line": node.end_point[0] + 1,
                        "parent": None,
                        "bases": _ts_bases(node, source, lang, name),
                        "_start": node.start_byte,
                        "_end": node.end_byte,
                    }
                )
            continue

        if ntype == "variable_declarator" and lang in ("javascript", "typescript"):
            try:
                value = node.child_by_field_name("value")
            except Exception:
                value = None
            if value is not None and value.type in (
                "arrow_function",
                "function_expression",
                "function",
                "generator_function",
            ):
                name_node = None
                try:
                    name_node = node.child_by_field_name("name")
                except Exception:
                    name_node = None
                name = _ts_text(name_node, source).strip() if name_node is not None else ""
                if re.fullmatch(r"[A-Za-z_$][\w$]*", name):
                    defs.append(
                        {
                            "name": name,
                            "kind": "function",
                            "start_line": node.start_point[0] + 1,
                            "end_line": node.end_point[0] + 1,
                            "parent": None,
                            "bases": [],
                            "_start": node.start_byte,
                            "_end": node.end_byte,
                        }
                    )
            continue

        if ntype in TS_FUNCTION_TYPES:
            # 跳过匿名回调的箭头函数/函数表达式，避免节点爆炸
            if ntype in ("arrow_function", "function_expression", "generator_function"):
                continue
            name = _ts_node_name(node, source, lang)
            if name:
                defs.append(
                    {
                        "name": name,
                        "kind": "function",
                        "start_line": node.start_point[0] + 1,
                        "end_line": node.end_point[0] + 1,
                        "parent": None,
                        "bases": [],
                        "_start": node.start_byte,
                        "_end": node.end_byte,
                    }
                )
            continue

        if ntype in TS_CALL_TYPES or (
            ntype in ("command", "command_call") and lang == "shell"
        ):
            callee = None
            for field in ("function", "name", "constructor", "type", "command"):
                try:
                    c = node.child_by_field_name(field)
                except Exception:
                    c = None
                if c is not None:
                    callee = c
                    break
            if callee is None:
                for c in children:
                    if c.type not in (
                        "argument_list",
                        "arguments",
                        "block",
                        "type_arguments",
                        "type_parameter_list",
                    ):
                        callee = c
                        break
            if callee is not None:
                txt = _ts_text(callee, source).strip()
                ids = re.findall(r"[A-Za-z_$][\w$]*", txt)
                if ids:
                    name = ids[-1]
                    if name not in COMMON_CALL_EXCLUDE:
                        raw_calls.append(
                            {
                                "name": name,
                                "line": node.start_point[0] + 1,
                                "_pos": node.start_byte,
                            }
                        )
            continue

        if ntype in TS_IMPORT_TYPES or "import" in ntype:
            # 导出语句只有当带 source 字段时才算导入
            snippet = _ts_text(node, source)
            start_line = node.start_point[0] + 1
            parsed = []
            if ntype == "import_spec":
                parsed = _ts_imports_from_text("import " + snippet, lang, 0)
                if parsed:
                    parsed[0]["line"] = start_line
            elif ntype == "import_statement" and lang in ("javascript", "typescript"):
                # 没有 from 的副作用导入也支持
                parsed = _ts_imports_from_text(snippet, lang, start_line - 1)
            elif ntype == "export_statement" and ntype not in TS_IMPORT_TYPES:
                try:
                    src_field = node.child_by_field_name("source")
                except Exception:
                    src_field = None
                if src_field is not None:
                    parsed = _ts_imports_from_text(snippet, lang, start_line - 1)
            elif ntype in ("import_statement", "import_from_statement") and lang == "python":
                parsed = _ts_imports_from_text(snippet, lang, start_line - 1)
            elif ntype in TS_IMPORT_TYPES:
                parsed = _ts_imports_from_text(snippet, lang, start_line - 1)
            imports.extend(parsed)

    # 也处理带 source 的 export_statement（上面类型集合里没列，需要单独扫）
    if lang in ("javascript", "typescript"):
        stack2 = [root]
        while stack2:
            node = stack2.pop()
            try:
                children = list(node.named_children)
            except Exception:
                children = []
            for c in children:
                stack2.append(c)
            if node.type == "export_statement":
                try:
                    src_field = node.child_by_field_name("source")
                except Exception:
                    src_field = None
                if src_field is not None:
                    snippet = _ts_text(node, source)
                    start_line = node.start_point[0] + 1
                    # 借用 js 导入解析：把 export 改写成 import 便于统一处理
                    fake = re.sub(r"^\s*export\s+", "import ", snippet, count=1)
                    parsed = _ts_imports_from_text(fake, lang, start_line - 1)
                    imports.extend(parsed)

    if not defs and not imports and not raw_calls and getattr(root, "type", "") == "ERROR":
        return None

    _finalize_defs(defs, assign_parents=True)
    calls: list[dict] = []
    for c in raw_calls:
        calls.append(
            {
                "name": c["name"],
                "line": c["line"],
                "caller": _caller_by_line(defs, c["line"]),
            }
        )

    # 去重（tree-sitter 可能因为节点嵌套重复抓到导入）
    uniq: list[dict] = []
    seen_imp: set[tuple] = set()
    for imp in imports:
        key = (imp.get("module"), imp.get("line"), imp.get("_kind"))
        if key in seen_imp:
            continue
        seen_imp.add(key)
        uniq.append(imp)
    result = {"defs": defs, "imports": uniq, "calls": calls, "parser": "tree-sitter"}
    del ts_lang
    return result


# ---------------------------------------------------------------------------
# 文件扫描与缓存
# ---------------------------------------------------------------------------


def _hash_project(project_dir: Path) -> str:
    raw = str(project_dir.resolve()).encode("utf-8", "replace")
    return hashlib.sha1(raw).hexdigest()[:16]


def projects_root() -> Path:
    """所有项目地图的存放根目录：数据目录/projects/。"""
    root = cfgmod.app_dir() / "projects"
    root.mkdir(parents=True, exist_ok=True)
    return root


def map_data_dir(project_dir: str | Path) -> Path:
    p = Path(project_dir).expanduser().resolve()
    d = projects_root() / _hash_project(p)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _supported_lang(lang: str, rel: str) -> bool:
    if lang in REGEX_LANGS:
        return True
    if not treesitter_available():
        return False
    return _get_ts_parser(lang, rel) is not None


def _scan_project(project_dir: Path) -> list[tuple[str, Path, str]]:
    """扫项目里有支持的源码文件，返回 [(相对路径, 绝对路径, 语言)]，按路径排序。"""
    out: list[tuple[str, Path, str]] = []
    base = project_dir.resolve()
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(
            d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
        )
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            lower = fname.lower()
            if lower.endswith(".min.js") or lower.endswith(".min.css"):
                continue
            ext = os.path.splitext(fname)[1].lower()
            lang = CORE_EXT_LANG.get(ext)
            if lang is None:
                if not treesitter_available():
                    continue
                lang = EXTRA_EXT_LANG.get(ext)
                if lang is None:
                    continue
            full = Path(root) / fname
            try:
                st = full.stat()
            except OSError:
                continue
            if not full.is_file() or st.st_size > MAX_FILE_BYTES:
                continue
            rel = full.relative_to(base).as_posix()
            if not _supported_lang(lang, rel):
                continue
            out.append((rel, full, lang))
    out.sort(key=lambda x: x[0])
    return out


def _read_cache(cache_path: Path) -> dict:
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": SCHEMA_VERSION, "parser_mode": "", "files": {}}
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        return {"version": SCHEMA_VERSION, "parser_mode": "", "files": {}}
    return data


def _sha1_bytes(raw: bytes) -> str:
    return hashlib.sha1(raw).hexdigest()


def _parse_one_file(text: str, lang: str, rel: str) -> dict:
    """单文件解析：先试 tree-sitter，失败/不可用退回正则。"""
    try:
        parsed = _parse_treesitter(text, lang, rel)
    except Exception:
        parsed = None
    if parsed is not None:
        return parsed
    try:
        return _parse_regex(text, lang, rel)
    except Exception:
        # 极端情况下某个文件解析崩了也不能拖垮整张图
        return {"defs": [], "imports": [], "calls": [], "parser": "regex"}


def _emit(progress, percent: int, message: str, stage: str = "", **extra) -> None:
    if progress is None:
        return
    event = {"percent": max(0, min(100, int(percent))), "message": message, "stage": stage}
    event.update(extra)
    try:
        progress(event)
    except Exception:
        # 进度回调失败不影响构建
        pass


# ---------------------------------------------------------------------------
# 图构建：缓存条目 -> 节点/边
# ---------------------------------------------------------------------------


def _node_location(node: dict) -> str:
    file = node.get("file") or ""
    if node.get("kind") == "module" or not file:
        return f"外部模块 {node.get('name', '')}"
    return f"{file}:{node.get('start_line', 0)}"


def _build_graph_from_cache(
    project_dir: Path,
    cache_files: dict,
    parser_mode: str,
    built_at: str,
) -> dict:
    """把所有文件的解析结果组装成节点和边，并做跨文件解析。"""
    nodes: list[dict] = []
    edges: list[dict] = []
    file_nodes: dict[str, str] = {}
    file_info: dict[str, dict] = {}
    # 每个文件：defs 列表（缓存里的 def dict），对应节点 id 列表
    def_node_ids: dict[str, list[str]] = {}
    # 全局按名字索引定义：(name -> list[(file, def_index, node_id)])
    by_name: dict[str, list[tuple[str, int, str]]] = {}
    class_by_name: dict[str, list[tuple[str, int, str]]] = {}
    nodes_by_id: dict[str, dict] = {}

    def add_node(node: dict) -> str:
        nodes.append(node)
        nodes_by_id[node["id"]] = node
        return node["id"]

    # 第一遍：文件节点 + 定义节点 + defines 边
    for rel in sorted(cache_files.keys()):
        entry = cache_files[rel]
        lang = entry.get("lang", "")
        line_count = int(entry.get("line_count") or 0)
        fid = f"file:{rel}"
        file_nodes[rel] = fid
        file_info[rel] = entry
        add_node(
            {
                "id": fid,
                "kind": "file",
                "name": rel,
                "file": rel,
                "start_line": 1,
                "end_line": max(line_count, 1),
                "lang": lang,
            }
        )
        extracted = entry.get("parser") == "tree-sitter"
        defs = entry.get("defs") or []
        ids_for_file: list[str] = []
        for i, d in enumerate(defs):
            kind = d.get("kind", "function")
            qual = d.get("qualname") or d.get("name", "")
            nid = f"{kind}:{rel}:{qual}:{d.get('start_line', 0)}"
            # 防止极少数情况下同文件重复 id
            if nid in nodes_by_id:
                nid = nid + f":{i}"
            node = {
                "id": nid,
                "kind": kind,
                "name": d.get("name", ""),
                "file": rel,
                "start_line": int(d.get("start_line") or 0),
                "end_line": int(d.get("end_line") or d.get("start_line") or 0),
                "lang": lang,
                "qualname": qual,
            }
            parent = d.get("parent")
            if parent is not None and 0 <= parent < len(ids_for_file):
                node["parent"] = ids_for_file[parent]
            add_node(node)
            ids_for_file.append(nid)
            by_name.setdefault(d.get("name", ""), []).append((rel, i, nid))
            if kind == "class":
                class_by_name.setdefault(d.get("name", ""), []).append((rel, i, nid))
        def_node_ids[rel] = ids_for_file
        # defines 边
        for i, d in enumerate(defs):
            nid = ids_for_file[i]
            parent = d.get("parent")
            if parent is not None and 0 <= parent < len(ids_for_file):
                src = ids_for_file[parent]
            else:
                src = fid
            label = "EXTRACTED" if extracted else "INFERRED"
            edges.append(
                {
                    "from": src,
                    "to": nid,
                    "kind": "defines",
                    "file": rel,
                    "line": int(d.get("start_line") or 0),
                    "label": label,
                }
            )

    # 模块节点缓存
    module_ids: dict[str, str] = {}

    def get_module_node(module_name: str) -> str:
        key = module_name or "（未知模块）"
        if key in module_ids:
            return module_ids[key]
        mid = f"module:{key}"
        if mid in nodes_by_id:
            module_ids[key] = mid
            return mid
        add_node(
            {
                "id": mid,
                "kind": "module",
                "name": key,
                "file": "",
                "start_line": 0,
                "end_line": 0,
                "lang": "",
            }
        )
        module_ids[key] = mid
        return mid

    # 路径解析用的辅助表
    rel_set = set(cache_files.keys())

    def resolve_python(rel: str, module: str, level: int) -> str | None:
        parts = [p for p in (module or "").split(".") if p]
        if level > 0:
            base_dir = Path(rel).parent
            for _ in range(level - 1):
                base_dir = base_dir.parent
            prefix = [] if str(base_dir) in ("", ".") else list(base_dir.parts)
            cand_parts = prefix + parts
            candidates = []
            if cand_parts:
                candidates.append("/".join(cand_parts) + ".py")
                candidates.append("/".join(cand_parts) + "/__init__.py")
            else:
                candidates.append("__init__.py")
        else:
            candidates = []
            if parts:
                candidates.append("/".join(parts) + ".py")
                candidates.append("/".join(parts) + "/__init__.py")
                # 平铺脚本：相对当前文件目录也能找到
                base = Path(rel).parent
                prefix = "" if str(base) in ("", ".") else base.as_posix() + "/"
                candidates.append(prefix + "/".join(parts) + ".py")
                candidates.append(prefix + "/".join(parts) + "/__init__.py")
        for cand in candidates:
            norm = os.path.normpath(cand).replace("\\", "/")
            if norm.startswith("./"):
                norm = norm[2:]
            if norm in rel_set:
                return norm
        return None

    def resolve_relative(rel: str, source: str, exts: list[str]) -> str | None:
        if not source or not (source.startswith(".") or source.startswith("/")):
            return None
        if source.startswith("/"):
            base = ""
            raw = source.lstrip("/")
        else:
            parent = Path(rel).parent
            prefix = "" if str(parent) in ("", ".") else parent.as_posix()
            raw = os.path.normpath(os.path.join(prefix, source)).replace("\\", "/")
            if raw.startswith("../"):
                return None
            base = raw
            if raw in rel_set:
                return raw
            for ext in exts:
                if raw + ext in rel_set:
                    return raw + ext
            for ext in exts:
                cand = raw.rstrip("/") + "/index" + ext
                if cand in rel_set:
                    return cand
            return None
        if base in rel_set:
            return base
        for ext in exts:
            if base + ext in rel_set:
                return base + ext
        return None

    # 第二遍：解析导入边，记录每个文件的本地导入与名字绑定
    imported_files: dict[str, set[str]] = {rel: set() for rel in cache_files}
    bindings: dict[str, list[dict]] = {rel: [] for rel in cache_files}

    for rel in sorted(cache_files.keys()):
        entry = cache_files[rel]
        fid = file_nodes[rel]
        lang = entry.get("lang", "")
        extracted = entry.get("parser") == "tree-sitter"
        label = "EXTRACTED" if extracted else "INFERRED"
        for imp in entry.get("imports") or []:
            module = imp.get("module") or ""
            level = int(imp.get("level") or 0)
            kind = imp.get("_kind") or lang
            target_rel: str | None = None
            display_module = module

            if lang == "python":
                target_rel = resolve_python(rel, module, level)
            elif lang in ("javascript", "typescript"):
                target_rel = resolve_relative(
                    rel, module, [".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"]
                )
            elif lang in ("html", "css"):
                target_rel = resolve_relative(rel, module, [".js", ".css", ".mjs"])
            elif lang == "shell":
                target_rel = resolve_relative(rel, module, [".sh", ".bash"])
                if target_rel is None:
                    parent = Path(rel).parent
                    cand = os.path.normpath(
                        os.path.join("" if str(parent) in ("", ".") else parent.as_posix(), module)
                    ).replace("\\", "/")
                    if cand in rel_set:
                        target_rel = cand
            elif lang in ("c", "cpp"):
                if kind == "quote":
                    parent = Path(rel).parent
                    for cand in (
                        os.path.normpath(
                            os.path.join("" if str(parent) in ("", ".") else parent.as_posix(), module)
                        ).replace("\\", "/"),
                        module.lstrip("./"),
                    ):
                        if cand in rel_set:
                            target_rel = cand
                            break
            elif lang == "rust" and kind == "rustmod":
                parent = Path(rel).parent
                base = "" if str(parent) in ("", ".") else parent.as_posix() + "/"
                for cand in (base + module + ".rs", base + module + "/mod.rs"):
                    if cand in rel_set:
                        target_rel = cand
                        break
            elif lang == "go":
                # Go 本地包：按目录找同名包里的 .go 文件（只取一个代表文件当目标）
                parent = Path(rel).parent
                base = "" if str(parent) in ("", ".") else parent.as_posix() + "/"
                for cand in (base + module + ".go", module + ".go"):
                    if cand in rel_set:
                        target_rel = cand
                        break

            if target_rel:
                edges.append(
                    {
                        "from": fid,
                        "to": file_nodes[target_rel],
                        "kind": "imports",
                        "file": rel,
                        "line": int(imp.get("line") or 0),
                        "label": label,
                    }
                )
                imported_files[rel].add(target_rel)
                for nm in imp.get("names") or []:
                    alias = nm.get("alias") or nm.get("name") or ""
                    original = nm.get("name")
                    if alias:
                        bindings[rel].append(
                            {
                                "alias": alias,
                                "name": None if original in (None, "*", "default") else original,
                                "file": target_rel,
                            }
                        )
            else:
                if lang == "python" and not module and level > 0:
                    # from . import utils 这种：把导入的名字当子模块解析
                    parent = Path(rel).parent
                    prefix = [] if str(parent) in ("", ".") else list(parent.parts)
                    for _ in range(level - 1):
                        if prefix:
                            prefix.pop()
                    for nm in imp.get("names") or []:
                        sub = nm.get("name") or ""
                        if not sub:
                            continue
                        parts = prefix + [sub]
                        cand = "/".join(parts) + ".py"
                        if cand not in rel_set:
                            cand = "/".join(parts) + "/__init__.py"
                        if cand in rel_set:
                            edges.append(
                                {
                                    "from": fid,
                                    "to": file_nodes[cand],
                                    "kind": "imports",
                                    "file": rel,
                                    "line": int(imp.get("line") or 0),
                                    "label": label,
                                }
                            )
                            imported_files[rel].add(cand)
                            bindings[rel].append(
                                {
                                    "alias": nm.get("alias") or sub,
                                    "name": None,
                                    "file": cand,
                                }
                            )
                        else:
                            mid = get_module_node(sub)
                            edges.append(
                                {
                                    "from": fid,
                                    "to": mid,
                                    "kind": "imports",
                                    "file": rel,
                                    "line": int(imp.get("line") or 0),
                                    "label": label,
                                }
                            )
                    continue
                display_module = module
                if not display_module:
                    continue
                mid = get_module_node(display_module)
                edges.append(
                    {
                        "from": fid,
                        "to": mid,
                        "kind": "imports",
                        "file": rel,
                        "line": int(imp.get("line") or 0),
                        "label": label,
                    }
                )

    # 第三遍：解析 calls 边
    def resolve_call(rel: str, caller_idx: int | None, name: str):
        """返回 (目标节点 id 或 None, 是否歧义)。"""
        # 1) 显式导入绑定（from x import f as g / { f as g }）
        for b in bindings.get(rel, []):
            if b["alias"] == name:
                target_file = b["file"]
                wanted = b["name"] or name
                cands = [
                    (r, i, nid)
                    for (r, i, nid) in by_name.get(wanted, [])
                    if r == target_file
                ]
                if len(cands) == 1:
                    return cands[0][2], False
                if len(cands) > 1:
                    return cands[0][2], True
                if b["name"] is None:
                    # default / namespace / 无原名：目标文件里同名定义
                    cands2 = [
                        (r, i, nid)
                        for (r, i, nid) in by_name.get(name, [])
                        if r == target_file
                    ]
                    if len(cands2) == 1:
                        return cands2[0][2], False
                    if len(cands2) > 1:
                        return cands2[0][2], True
                # 名字对不上也把目标文件里的第一个同名/相似定义当候选
                continue

        same = by_name.get(name, [])
        same_file = [c for c in same if c[0] == rel]
        if same_file:
            if len(same_file) == 1:
                # 如果是方法且调用者在同类的另一个方法里，仍然唯一；同名多处再判断
                return same_file[0][2], False
            # 优先调用者所在类里的同名方法
            entry = file_info[rel]
            defs = entry.get("defs") or []
            caller_parent = None
            if caller_idx is not None and 0 <= caller_idx < len(defs):
                caller_parent = defs[caller_idx].get("parent")
            if caller_parent is not None:
                preferred = [c for c in same_file if c[1] == caller_parent]
                if len(preferred) == 1:
                    return preferred[0][2], False
            # 不同类里的同名方法且无法从调用点确定接收者类型 -> 有歧义
            return same_file[0][2], True

        # 2) 导入的本地文件里的同名定义
        imp_cands = [
            c for c in same if c[0] in imported_files.get(rel, set())
        ]
        if len(imp_cands) == 1:
            return imp_cands[0][2], False
        if len(imp_cands) > 1:
            return imp_cands[0][2], True

        # 3) 全项目唯一同名定义
        if len(same) == 1:
            return same[0][2], False
        if len(same) > 1:
            # 同语言优先，仍不唯一就标歧义
            lang = file_info[rel].get("lang", "")
            same_lang = [c for c in same if file_info.get(c[0], {}).get("lang") == lang]
            pool = same_lang or same
            if len(pool) == 1:
                return pool[0][2], False
            return pool[0][2], True
        return None, False

    for rel in sorted(cache_files.keys()):
        entry = cache_files[rel]
        defs = entry.get("defs") or []
        ids_for_file = def_node_ids[rel]
        extracted = entry.get("parser") == "tree-sitter"
        for call in entry.get("calls") or []:
            name = call.get("name") or ""
            if not name or name in COMMON_CALL_EXCLUDE:
                continue
            caller_idx = call.get("caller")
            if caller_idx is not None and 0 <= caller_idx < len(ids_for_file):
                src = ids_for_file[caller_idx]
            else:
                src = file_nodes[rel]
            target, ambiguous = resolve_call(rel, caller_idx, name)
            if target is None:
                continue
            if ambiguous:
                label = "AMBIGUOUS"
            else:
                label = "EXTRACTED" if extracted else "INFERRED"
            edges.append(
                {
                    "from": src,
                    "to": target,
                    "kind": "calls",
                    "file": rel,
                    "line": int(call.get("line") or 0),
                    "label": label,
                }
            )

    # 第四遍：解析 extends 边
    for rel in sorted(cache_files.keys()):
        entry = cache_files[rel]
        defs = entry.get("defs") or []
        ids_for_file = def_node_ids[rel]
        extracted = entry.get("parser") == "tree-sitter"
        for i, d in enumerate(defs):
            if d.get("kind") != "class":
                continue
            src = ids_for_file[i]
            for base in d.get("bases") or []:
                if not base:
                    continue
                cands = class_by_name.get(base, [])
                if not cands:
                    continue
                # 优先同文件 / 已导入文件
                chosen = None
                ambiguous = False
                same_file = [c for c in cands if c[0] == rel]
                imp_file = [c for c in cands if c[0] in imported_files.get(rel, set())]
                if len(same_file) == 1:
                    chosen = same_file[0]
                elif len(imp_file) == 1:
                    chosen = imp_file[0]
                elif len(cands) == 1:
                    chosen = cands[0]
                else:
                    chosen = (same_file or imp_file or cands)[0]
                    ambiguous = True
                if chosen is None:
                    continue
                label = "AMBIGUOUS" if ambiguous else ("EXTRACTED" if extracted else "INFERRED")
                edges.append(
                    {
                        "from": src,
                        "to": chosen[2],
                        "kind": "extends",
                        "file": rel,
                        "line": int(d.get("start_line") or 0),
                        "label": label,
                    }
                )

    # 去重：同一条边（from,to,kind,file,line）只留一条，歧义优先保留 AMBIGUOUS
    dedup: dict[tuple, dict] = {}
    for e in edges:
        key = (e["from"], e["to"], e["kind"], e["file"], e["line"])
        old = dedup.get(key)
        if old is None:
            dedup[key] = e
        elif old.get("label") != "AMBIGUOUS" and e.get("label") == "AMBIGUOUS":
            dedup[key] = e
    edges = list(dedup.values())
    edges.sort(key=lambda e: (e["kind"], e["file"], e["line"], e["from"], e["to"]))

    # 统计
    file_count = len(cache_files)
    function_count = sum(1 for n in nodes if n["kind"] == "function")
    class_count = sum(1 for n in nodes if n["kind"] == "class")
    total_lines = sum(int(e.get("line_count") or 0) for e in cache_files.values())
    hint = SMALL_PROJECT_HINT if file_count < SMALL_PROJECT_THRESHOLD else ""
    summary = {
        "files": file_count,
        "functions": function_count,
        "classes": class_count,
        "nodes": len(nodes),
        "edges": len(edges),
        "lines": total_lines,
    }
    return {
        "version": SCHEMA_VERSION,
        "project_dir": str(project_dir.resolve()),
        "project_name": project_dir.resolve().name,
        "built_at": built_at,
        "generator": "agent-router-codemap",
        "parser": parser_mode,
        "treesitter": parser_mode == "tree-sitter",
        "small_project": file_count < SMALL_PROJECT_THRESHOLD,
        "hint": hint,
        "summary": summary,
        "nodes": nodes,
        "edges": edges,
    }


# ---------------------------------------------------------------------------
# 报告与离线网页
# ---------------------------------------------------------------------------


def _find_sccs(node_ids: list[str], edges: list[tuple[str, str]]) -> list[list[str]]:
    """Tarjan 强连通分量，用来找循环依赖。"""
    adj: dict[str, list[str]] = {n: [] for n in node_ids}
    self_loops: set[str] = set()
    for a, b in edges:
        if a == b:
            self_loops.add(a)
        elif a in adj and b in adj:
            adj[a].append(b)
    index = 0
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strong(v: str) -> None:
        nonlocal index
        indices[v] = index
        low[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in adj.get(v, []):
            if w not in indices:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], indices[w])
        if low[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1 or comp[0] in self_loops:
                sccs.append(sorted(comp))

    for n in node_ids:
        if n not in indices:
            strong(n)
    for c in sccs:
        c.sort()
    sccs.sort()
    return sccs


def _render_report(graph: dict) -> str:
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    summary = graph.get("summary") or {}
    nodes_by_id = {n["id"]: n for n in nodes}
    lines: list[str] = []
    lines.append(f"# 项目代码地图报告：{graph.get('project_name', '')}")
    lines.append("")
    lines.append(f"- 项目目录：{graph.get('project_dir', '')}")
    lines.append(f"- 生成时间：{graph.get('built_at', '')}")
    parser_desc = "tree-sitter 精确解析" if graph.get("treesitter") else "内置正则解析器"
    lines.append(f"- 解析方式：{parser_desc}")
    lines.append("")
    lines.append("## 概览")
    lines.append("")
    lines.append(f"- 文件数：{summary.get('files', 0)}")
    lines.append(f"- 函数数：{summary.get('functions', 0)}")
    lines.append(f"- 类数：{summary.get('classes', 0)}")
    lines.append(f"- 节点数：{summary.get('nodes', len(nodes))}")
    lines.append(f"- 边数：{summary.get('edges', len(edges))}")
    lines.append(f"- 代码总行数：{summary.get('lines', 0)}")
    if graph.get("hint"):
        lines.append("")
        lines.append(f"> {graph['hint']}")
    lines.append("")

    # 证据等级统计
    label_counts: dict[str, int] = {}
    for e in edges:
        label_counts[e.get("label", "")] = label_counts.get(e.get("label", ""), 0) + 1
    lines.append("## 证据等级")
    lines.append("")
    for label in ("EXTRACTED", "INFERRED", "AMBIGUOUS"):
        cnt = label_counts.get(label, 0)
        lines.append(f"- {label}（{LABEL_CN.get(label, label)}）：{cnt} 条")
    lines.append("")

    # 最大的 10 个文件
    file_nodes = [n for n in nodes if n.get("kind") == "file"]
    file_nodes.sort(key=lambda n: (int(n.get("end_line") or 0), n.get("name", "")), reverse=True)
    lines.append("## 最大的 10 个文件")
    lines.append("")
    if file_nodes:
        for n in file_nodes[:10]:
            lines.append(f"- `{n.get('name', '')}`：{int(n.get('end_line') or 0)} 行")
    else:
        lines.append("- （没有扫描到源码文件）")
    lines.append("")

    # 被调用最多的 10 个函数
    incoming: dict[str, int] = {}
    for e in edges:
        if e.get("kind") != "calls":
            continue
        target = nodes_by_id.get(e.get("to"))
        if not target or target.get("kind") != "function":
            continue
        incoming[e["to"]] = incoming.get(e["to"], 0) + 1
    top_called = sorted(
        incoming.items(),
        key=lambda kv: (-kv[1], nodes_by_id.get(kv[0], {}).get("name", "")),
    )[:10]
    lines.append("## 被调用最多的 10 个函数")
    lines.append("")
    if top_called:
        for nid, cnt in top_called:
            n = nodes_by_id.get(nid, {})
            loc = _node_location(n)
            name = n.get("qualname") or n.get("name") or nid
            lines.append(f"- `{name}`（{loc}）：被调用 {cnt} 次")
    else:
        lines.append("- （暂无函数调用记录）")
    lines.append("")

    # 循环依赖
    lines.append("## 循环依赖")
    lines.append("")
    file_edges = []
    for e in edges:
        if e.get("kind") != "imports":
            continue
        a = nodes_by_id.get(e.get("from"))
        b = nodes_by_id.get(e.get("to"))
        if a and b and a.get("kind") == "file" and b.get("kind") == "file":
            file_edges.append((e["from"], e["to"]))
    file_sccs = _find_sccs([n["id"] for n in file_nodes], file_edges)
    if file_sccs:
        lines.append("文件导入循环：")
        lines.append("")
        for comp in file_sccs:
            names = [nodes_by_id[i].get("name", i) for i in comp if i in nodes_by_id]
            lines.append("- " + " ↔ ".join(f"`{nm}`" for nm in names))
        lines.append("")
    else:
        lines.append("- 没有发现文件之间的循环导入。")
        lines.append("")

    fn_ids = [n["id"] for n in nodes if n.get("kind") == "function"]
    fn_edges = [
        (e["from"], e["to"])
        for e in edges
        if e.get("kind") == "calls"
        and e.get("from") in set(fn_ids)
        and e.get("to") in set(fn_ids)
    ]
    fn_sccs = _find_sccs(fn_ids, fn_edges)
    if fn_sccs:
        lines.append("函数互相调用循环：")
        lines.append("")
        for comp in fn_sccs:
            labels = []
            for i in comp:
                n = nodes_by_id.get(i, {})
                nm = n.get("qualname") or n.get("name") or i
                labels.append(f"`{nm}`（{_node_location(n)}）")
            lines.append("- " + " ↔ ".join(labels))
        lines.append("")
    else:
        lines.append("- 没有发现函数之间的循环调用。")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _render_html(graph: dict, report_text: str = "") -> str:
    """生成单文件离线网页：深色、canvas 画图、滚轮缩放拖动、点节点看详情、可搜。"""
    data = {
        "nodes": graph.get("nodes") or [],
        "edges": graph.get("edges") or [],
        "summary": graph.get("summary") or {},
        "project_name": graph.get("project_name", ""),
        "project_dir": graph.get("project_dir", ""),
        "built_at": graph.get("built_at", ""),
        "hint": graph.get("hint", ""),
        "treesitter": bool(graph.get("treesitter")),
        "small_project": bool(graph.get("small_project")),
    }
    safe_json = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )
    title = html.escape(graph.get("project_name") or "代码地图")
    report_safe = html.escape(report_text or "")
    # 注意：这个 HTML 里不引用任何外部地址，所有脚本样式都内联
    template = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>代码地图 · __TITLE__</title>
<style>
:root{
  color-scheme:dark;
  --bg:#070908;--panel:#121716;--line:#222c28;--text:#d7e0da;--muted:#7b8d84;
  --green:#7ff0ab;--yellow:#ffd23f;--blue:#6fb3ff;--purple:#c792ea;--red:#ff8a8a;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --sans:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--text);font-family:var(--sans);font-size:13px;overflow:hidden}
#app{height:100%;display:flex;flex-direction:column}
header{
  display:flex;align-items:center;gap:12px;flex-wrap:wrap;
  padding:10px 14px;border-bottom:1px solid var(--line);background:var(--panel);
}
header h1{font-size:14px;margin:0;font-weight:600;color:#e9f3ed;white-space:nowrap}
.meta{font-size:11px;color:var(--muted);display:flex;gap:10px;flex-wrap:wrap}
#hint{
  font-size:11px;color:#ffd98a;border:1px solid rgba(255,210,63,.3);
  background:rgba(255,210,63,.08);border-radius:8px;padding:4px 9px;
}
.search{margin-left:auto;display:flex;align-items:center;gap:6px}
.search input{
  width:220px;height:30px;border:1px solid #293631;border-radius:8px;
  background:#0b0f0e;color:var(--text);padding:0 10px;outline:none;font-family:var(--sans);
}
.search input:focus{border-color:rgba(127,240,171,.5)}
.legend{display:flex;gap:10px;flex-wrap:wrap;font-size:11px;color:#a9bbb1;padding:7px 14px;border-bottom:1px solid var(--line);background:#0c1110}
.legend span{display:inline-flex;align-items:center;gap:5px}
.dot{width:9px;height:9px;border-radius:50%;display:inline-block}
.main{flex:1;min-height:0;display:grid;grid-template-columns:minmax(0,1fr) 320px}
.canvas-wrap{position:relative;min-width:0;min-height:0;overflow:hidden;background:
  radial-gradient(circle at 1px 1px,#18211e 1px,transparent 0) 0 0/24px 24px, #090c0b;}
canvas{display:block;width:100%;height:100%;cursor:grab}
canvas.dragging{cursor:grabbing}
.tip{position:absolute;left:12px;bottom:10px;font-size:11px;color:#6f8279;pointer-events:none}
aside{
  border-left:1px solid var(--line);background:var(--panel);
  overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:9px;min-height:0;
}
aside h2{font-size:12px;margin:0;color:#bfd0c6}
.detail-empty{color:var(--muted);font-size:12px;line-height:1.7}
.detail-title{font-size:14px;font-weight:600;color:#e9f3ed;word-break:break-word}
.detail-loc{font-family:var(--mono);font-size:11.5px;color:var(--green);word-break:break-all}
.detail-row{font-size:11.5px;color:#aebfb5;line-height:1.65;word-break:break-word}
.detail-row b{color:#dce9e1;font-weight:600}
.detail-list{margin:3px 0 0;padding-left:16px;color:#aebfb5;font-size:11.5px;line-height:1.6}
.detail-list li{word-break:break-word}
.badge{
  display:inline-block;font-size:10px;padding:1px 6px;border-radius:99px;
  border:1px solid #2b3731;color:#b9c8c0;margin-left:4px;
}
.badge.EXTRACTED{color:var(--green);border-color:rgba(127,240,171,.35)}
.badge.INFERRED{color:var(--yellow);border-color:rgba(255,210,63,.35)}
.badge.AMBIGUOUS{color:var(--red);border-color:rgba(255,138,138,.4)}
.report-box{margin-top:auto;font-size:11px;color:#87998f}
.report-box summary{cursor:pointer;color:#9fe6bb}
.report-box pre{white-space:pre-wrap;font-family:var(--mono);font-size:10.5px;line-height:1.55;color:#b9c8c0;max-height:240px;overflow:auto;border:1px solid var(--line);border-radius:8px;padding:8px;background:#0b0f0e}
@media (max-width:820px){
  .main{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr) 42%}
  aside{border-left:0;border-top:1px solid var(--line)}
  .search{margin-left:0;width:100%}
  .search input{width:100%}
}
</style>
</head>
<body>
<div id="app">
  <header>
    <h1>代码地图 · __TITLE__</h1>
    <div class="meta" id="meta"></div>
    <div id="hint" hidden></div>
    <div class="search">
      <input id="searchInput" type="search" placeholder="搜索符号或文件名，回车高亮" aria-label="搜索符号或文件名" autocomplete="off">
    </div>
  </header>
  <div class="legend">
    <span><i class="dot" style="background:var(--green)"></i>函数</span>
    <span><i class="dot" style="background:var(--yellow)"></i>类</span>
    <span><i class="dot" style="background:var(--blue)"></i>文件</span>
    <span><i class="dot" style="background:var(--purple)"></i>模块</span>
    <span>证据等级：EXTRACTED 直接解析 / INFERRED 正则推断 / AMBIGUOUS 有歧义</span>
  </div>
  <div class="main">
    <div class="canvas-wrap">
      <canvas id="canvas"></canvas>
      <div class="tip">滚轮缩放 · 按住拖动 · 点节点看详情</div>
    </div>
    <aside>
      <h2>节点详情</h2>
      <div id="detailBody" class="detail-empty">点击画布上的节点，这里会显示文件行号、被谁调用、调用了谁和证据等级。</div>
      <details class="report-box">
        <summary>查看 report.md 报告</summary>
        <pre id="reportPre"></pre>
      </details>
    </aside>
  </div>
</div>
<script>
const GRAPH = __DATA__;
const REPORT_TEXT = document.getElementById("reportPre");
REPORT_TEXT.textContent = __REPORT__;
(function () {
  "use strict";
  var KIND_COLORS = {
    function: "#7ff0ab",
    class: "#ffd23f",
    file: "#6fb3ff",
    module: "#c792ea"
  };
  var KIND_CN = { function: "函数", class: "类", file: "文件", module: "模块" };
  var EDGE_CN = { calls: "调用", imports: "导入", defines: "定义", extends: "继承" };
  var nodes = Array.isArray(GRAPH.nodes) ? GRAPH.nodes : [];
  var edges = Array.isArray(GRAPH.edges) ? GRAPH.edges : [];
  var nodeById = {};
  nodes.forEach(function (n) { nodeById[n.id] = n; });

  var meta = document.getElementById("meta");
  var summary = GRAPH.summary || {};
  meta.textContent = "文件 " + (summary.files || 0) + " · 函数 " + (summary.functions || 0) +
    " · 节点 " + (summary.nodes || nodes.length) + " · 边 " + (summary.edges || edges.length) +
    " · 生成于 " + (GRAPH.built_at || "");
  if (GRAPH.hint) {
    var hintEl = document.getElementById("hint");
    hintEl.textContent = GRAPH.hint;
    hintEl.hidden = false;
  }

  // 按文件分簇的确定性布局：几百个节点也能立刻画出来
  var fileGroups = {};
  nodes.forEach(function (n) {
    var key = n.kind === "file" ? "__files__" : (n.file || ("__other_" + n.kind));
    if (!fileGroups[key]) { fileGroups[key] = []; }
    fileGroups[key].push(n);
  });
  var groupKeys = Object.keys(fileGroups).sort();
  var groupCols = Math.max(1, Math.ceil(Math.sqrt(groupKeys.length)));
  var CELL = 230;
  groupKeys.forEach(function (key, gi) {
    var gx = (gi % groupCols) * CELL;
    var gy = Math.floor(gi / groupCols) * CELL;
    var list = fileGroups[key];
    var radius = Math.max(22, Math.min(78, 14 * Math.sqrt(list.length)));
    list.forEach(function (n, i) {
      var angle = (i / Math.max(1, list.length)) * Math.PI * 2;
      var r = list.length === 1 ? 0 : radius;
      n._x = gx + Math.cos(angle) * r;
      n._y = gy + Math.sin(angle) * r;
    });
  });

  var degree = {};
  edges.forEach(function (e) {
    degree[e.from] = (degree[e.from] || 0) + 1;
    degree[e.to] = (degree[e.to] || 0) + 1;
  });
  nodes.forEach(function (n) {
    var base = n.kind === "file" ? 8 : (n.kind === "class" ? 8 : 6);
    n._r = Math.min(15, base + Math.sqrt(degree[n.id] || 0) * 1.3);
  });

  var canvas = document.getElementById("canvas");
  var ctx = canvas.getContext("2d");
  var wrap = canvas.parentElement;
  var view = { scale: 1, tx: 60, ty: 60 };
  var selectedId = null;
  var matchIds = {};
  var hoverId = null;
  var dragging = false;
  var dragMoved = false;
  var lastX = 0;
  var lastY = 0;
  var dpr = window.devicePixelRatio || 1;

  function resize() {
    var w = wrap.clientWidth || 800;
    var h = wrap.clientHeight || 600;
    dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    draw();
  }

  function toScreen(x, y) {
    return [x * view.scale + view.tx, y * view.scale + view.ty];
  }
  function toWorld(sx, sy) {
    return [(sx - view.tx) / view.scale, (sy - view.ty) / view.scale];
  }

  function drawArrow(x1, y1, x2, y2, color, width) {
    var dx = x2 - x1;
    var dy = y2 - y1;
    var len = Math.sqrt(dx * dx + dy * dy) || 1;
    var ux = dx / len;
    var uy = dy / len;
    var size = Math.min(10, Math.max(5, width * 3.2));
    var ax = x2 - ux * size * 1.8;
    var ay = y2 - uy * size * 1.8;
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(ax, ay);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - ux * size - uy * size * 0.5, y2 - uy * size + ux * size * 0.5);
    ctx.lineTo(x2 - ux * size + uy * size * 0.5, y2 - uy * size - ux * size * 0.5);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
  }

  function draw() {
    var w = canvas.width / dpr;
    var h = canvas.height / dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    // 边（有方向：画箭头）
    edges.forEach(function (e) {
      var a = nodeById[e.from];
      var b = nodeById[e.to];
      if (!a || !b) { return; }
      var p1 = toScreen(a._x, a._y);
      var p2 = toScreen(b._x, b._y);
      var dx = p2[0] - p1[0];
      var dy = p2[1] - p1[1];
      var len = Math.sqrt(dx * dx + dy * dy) || 1;
      var pad = (b._r || 6) * view.scale;
      var x1 = p1[0] + (dx / len) * (a._r || 6) * view.scale;
      var y1 = p1[1] + (dy / len) * (a._r || 6) * view.scale;
      var x2 = p2[0] - (dx / len) * pad;
      var y2 = p2[1] - (dy / len) * pad;
      var hi = selectedId && (e.from === selectedId || e.to === selectedId);
      var col = e.kind === "calls" ? "rgba(127,240,171," : (e.kind === "imports" ? "rgba(111,179,255," : "rgba(160,175,168,");
      var alpha = hi ? "0.85)" : (selectedId ? "0.13)" : "0.34)");
      drawArrow(x1, y1, x2, y2, col + alpha, hi ? 1.8 : 0.9);
    });

    // 节点
    nodes.forEach(function (n) {
      var p = toScreen(n._x, n._y);
      var r = Math.max(3, (n._r || 6) * view.scale);
      if (p[0] < -r || p[1] < -r || p[0] > w + r || p[1] > h + r) { return; }
      var color = KIND_COLORS[n.kind] || "#9aa8a0";
      if (matchIds[n.id]) {
        ctx.beginPath();
        ctx.arc(p[0], p[1], r + 5, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(255,210,63,0.28)";
        ctx.fill();
        ctx.strokeStyle = "#ffd23f";
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      if (n.id === selectedId) {
        ctx.beginPath();
        ctx.arc(p[0], p[1], r + 5, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(127,240,171,0.22)";
        ctx.fill();
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.arc(p[0], p[1], r, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      if (n.kind === "file") {
        ctx.strokeStyle = "#d9efff";
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      var showLabel = view.scale >= 0.85 || n.id === selectedId || matchIds[n.id] || n.id === hoverId || n.kind === "file";
      if (showLabel && view.scale >= 0.45) {
        ctx.font = (n.kind === "file" ? "11px " : "11px ") + "sans-serif";
        ctx.fillStyle = n.id === selectedId ? "#ffffff" : "#cfdcd4";
        var label = n.qualname || n.name || "";
        if (label.length > 26) { label = label.slice(0, 25) + "…"; }
        ctx.fillText(label, p[0] + r + 4, p[1] + 4);
      }
    });
  }

  function hitTest(sx, sy) {
    var w = toWorld(sx, sy);
    var best = null;
    var bestDist = Infinity;
    nodes.forEach(function (n) {
      var dx = n._x - w[0];
      var dy = n._y - w[1];
      var d = dx * dx + dy * dy;
      var r = (n._r || 6) + 8 / view.scale;
      if (d <= r * r && d < bestDist) {
        best = n;
        bestDist = d;
      }
    });
    return best;
  }

  function locationOf(n) {
    if (!n || n.kind === "module" || !n.file) { return "外部模块 " + (n ? n.name : ""); }
    return n.file + ":" + (n.start_line || 0);
  }

  function renderDetail(n) {
    var box = document.getElementById("detailBody");
    box.textContent = "";
    if (!n) {
      box.className = "detail-empty";
      box.textContent = "点击画布上的节点，这里会显示文件行号、被谁调用、调用了谁和证据等级。";
      return;
    }
    box.className = "";
    function add(tag, cls, text) {
      var el = document.createElement(tag);
      if (cls) { el.className = cls; }
      el.textContent = text;
      box.appendChild(el);
      return el;
    }
    add("div", "detail-title", (n.qualname || n.name || n.id));
    add("div", "detail-row", "类型：" + (KIND_CN[n.kind] || n.kind) + "（" + n.kind + "）");
    var loc = add("div", "detail-loc", locationOf(n) + (n.end_line ? "（第 " + n.start_line + "–" + n.end_line + " 行）" : ""));
    if (n.lang) { add("div", "detail-row", "语言：" + n.lang); }

    var callers = [];
    var callees = [];
    var incomingLabels = {};
    var outgoingLabels = {};
    edges.forEach(function (e) {
      if (e.kind === "calls" && e.to === n.id) {
        var src = nodeById[e.from];
        if (src) { callers.push({ node: src, edge: e }); incomingLabels[e.label] = true; }
      }
      if (e.kind === "calls" && e.from === n.id) {
        var dst = nodeById[e.to];
        if (dst) { callees.push({ node: dst, edge: e }); outgoingLabels[e.label] = true; }
      }
    });
    add("div", "detail-row", "被谁调用（" + callers.length + "）：");
    if (callers.length) {
      var ul1 = add("ul", "detail-list", "");
      callers.slice(0, 40).forEach(function (it) {
        var li = document.createElement("li");
        li.textContent = (it.node.qualname || it.node.name) + "（" + locationOf(it.node) + " · 第 " + it.edge.line + " 行）";
        var badge = document.createElement("span");
        badge.className = "badge " + it.edge.label;
        badge.textContent = it.edge.label;
        li.appendChild(badge);
        ul1.appendChild(li);
      });
      if (callers.length > 40) { add("div", "detail-row", "……还有 " + (callers.length - 40) + " 个调用方"); }
    } else {
      add("div", "detail-row", "（暂无）");
    }
    add("div", "detail-row", "调用了谁（" + callees.length + "）：");
    if (callees.length) {
      var ul2 = add("ul", "detail-list", "");
      callees.slice(0, 40).forEach(function (it) {
        var li = document.createElement("li");
        li.textContent = (it.node.qualname || it.node.name) + "（" + locationOf(it.node) + " · 第 " + it.edge.line + " 行）";
        var badge = document.createElement("span");
        badge.className = "badge " + it.edge.label;
        badge.textContent = it.edge.label;
        li.appendChild(badge);
        ul2.appendChild(li);
      });
      if (callees.length > 40) { add("div", "detail-row", "……还有 " + (callees.length - 40) + " 个被调用方"); }
    } else {
      add("div", "detail-row", "（暂无）");
    }
    var other = edges.filter(function (e) {
      return (e.from === n.id || e.to === n.id) && e.kind !== "calls";
    });
    if (other.length) {
      add("div", "detail-row", "其他关系（" + other.length + "）：");
      var ul3 = add("ul", "detail-list", "");
      other.slice(0, 30).forEach(function (e) {
        var peer = nodeById[e.from === n.id ? e.to : e.from];
        var dir = e.from === n.id ? "→" : "←";
        var li = document.createElement("li");
        li.textContent = EDGE_CN[e.kind] + " " + dir + " " + (peer ? (peer.qualname || peer.name) : e.to) + "（第 " + e.line + " 行）";
        var badge = document.createElement("span");
        badge.className = "badge " + e.label;
        badge.textContent = e.label;
        li.appendChild(badge);
        ul3.appendChild(li);
      });
    }
    var labels = {};
    Object.keys(incomingLabels).forEach(function (k) { labels[k] = true; });
    Object.keys(outgoingLabels).forEach(function (k) { labels[k] = true; });
    if (Object.keys(labels).length) {
      add("div", "detail-row", "证据等级：" + Object.keys(labels).join(" / "));
    }
    void loc;
  }

  function selectNode(n, center) {
    selectedId = n ? n.id : null;
    renderDetail(n);
    if (n && center) {
      var w = wrap.clientWidth || 800;
      var h = wrap.clientHeight || 600;
      view.tx = w / 2 - n._x * view.scale;
      view.ty = h / 2 - n._y * view.scale;
    }
    draw();
  }

  canvas.addEventListener("wheel", function (event) {
    event.preventDefault();
    var rect = canvas.getBoundingClientRect();
    var sx = event.clientX - rect.left;
    var sy = event.clientY - rect.top;
    var before = toWorld(sx, sy);
    var factor = event.deltaY < 0 ? 1.12 : 0.89;
    view.scale = Math.max(0.15, Math.min(4.5, view.scale * factor));
    view.tx = sx - before[0] * view.scale;
    view.ty = sy - before[1] * view.scale;
    draw();
  }, { passive: false });

  canvas.addEventListener("mousedown", function (event) {
    dragging = true;
    dragMoved = false;
    lastX = event.clientX;
    lastY = event.clientY;
    canvas.classList.add("dragging");
  });
  window.addEventListener("mousemove", function (event) {
    if (!dragging) {
      var rect = canvas.getBoundingClientRect();
      var ox = event.clientX - rect.left;
      var oy = event.clientY - rect.top;
      if (ox >= 0 && oy >= 0 && ox <= rect.width && oy <= rect.height) {
        var h = hitTest(ox, oy);
        var hid = h ? h.id : null;
        if (hid !== hoverId) { hoverId = hid; draw(); }
      }
      return;
    }
    var dx = event.clientX - lastX;
    var dy = event.clientY - lastY;
    if (Math.abs(dx) + Math.abs(dy) > 2) { dragMoved = true; }
    view.tx += dx;
    view.ty += dy;
    lastX = event.clientX;
    lastY = event.clientY;
    draw();
  });
  window.addEventListener("mouseup", function (event) {
    if (!dragging) { return; }
    dragging = false;
    canvas.classList.remove("dragging");
    if (!dragMoved) {
      var rect = canvas.getBoundingClientRect();
      var n = hitTest(event.clientX - rect.left, event.clientY - rect.top);
      selectNode(n, false);
    }
  });

  var searchInput = document.getElementById("searchInput");
  function runSearch() {
    var q = searchInput.value.trim().toLowerCase();
    matchIds = {};
    if (!q) { draw(); return; }
    var first = null;
    nodes.forEach(function (n) {
      var hay = [n.name, n.qualname, n.file, n.id, n.kind].filter(Boolean).join(" ").toLowerCase();
      if (hay.indexOf(q) !== -1) {
        matchIds[n.id] = true;
        if (!first) { first = n; }
      }
    });
    var count = Object.keys(matchIds).length;
    if (first) { selectNode(first, true); }
    else { draw(); }
    searchInput.title = "找到 " + count + " 个匹配";
  }
  searchInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter") { event.preventDefault(); runSearch(); }
  });
  searchInput.addEventListener("input", function () {
    var q = searchInput.value.trim();
    if (!q) { matchIds = {}; draw(); }
  });

  window.addEventListener("resize", resize);
  resize();
  if (nodes.length) {
    searchInput.placeholder = "搜索 " + nodes.length + " 个节点，回车高亮";
  }
})();
</script>
</body>
</html>
"""
    template = template.replace("__TITLE__", title)
    template = template.replace("__DATA__", safe_json)
    template = template.replace("__REPORT__", json.dumps(report_text or "", ensure_ascii=False).replace("</", "<\\/"))
    return template


# ---------------------------------------------------------------------------
# 对外：构建入口（增量）
# ---------------------------------------------------------------------------


@_wrap_result
def build_map(project_dir: str | Path, force: bool = False, progress=None) -> dict:
    """构建/增量更新代码地图，写出 graph.json / graph.html / report.md。

    返回结果里包含「重解析 N 个、复用 M 个」以及节点/边数量。
    """
    started = time.monotonic()
    if not project_dir:
        raise CodemapError("请填写项目目录。")
    project = Path(str(project_dir)).expanduser()
    if not project.exists():
        raise CodemapError(f"项目目录不存在：{project}")
    if not project.is_dir():
        raise CodemapError(f"这不是一个目录：{project}")
    project = project.resolve()

    _emit(progress, 3, f"正在扫描项目目录：{project}", stage="scan")
    files = _scan_project(project)
    total = len(files)
    _emit(
        progress,
        8,
        f"扫描到 {total} 个源码文件，开始解析…" if total else "没有扫描到支持的源码文件。",
        stage="scan",
        total=total,
    )

    data_dir = map_data_dir(project)
    cache_path = data_dir / "cache.json"
    graph_path = data_dir / "graph.json"
    html_path = data_dir / "graph.html"
    report_path = data_dir / "report.md"

    get_parser, _source = _load_treesitter()
    parser_mode = "tree-sitter" if get_parser is not None else "regex"

    old_cache = {"version": SCHEMA_VERSION, "parser_mode": "", "files": {}}
    if not force:
        old_cache = _read_cache(cache_path)
    old_files = old_cache.get("files") if isinstance(old_cache.get("files"), dict) else {}
    mode_changed = (
        force
        or old_cache.get("parser_mode") != parser_mode
        or old_cache.get("version") != SCHEMA_VERSION
    )
    if mode_changed:
        old_files = {}

    new_files: dict[str, dict] = {}
    parsed_count = 0
    reused_count = 0

    for idx, (rel, full, lang) in enumerate(files, start=1):
        percent = 10 + int((idx - 1) / max(total, 1) * 70)
        cached = old_files.get(rel) if isinstance(old_files, dict) else None
        reuse = False
        raw: bytes | None = None
        try:
            st = full.stat()
        except OSError:
            continue
        if (
            cached
            and not mode_changed
            and int(cached.get("size", -1)) == st.st_size
            and int(cached.get("mtime_ns", -1)) == st.st_mtime_ns
            and cached.get("parser") in ("tree-sitter", "regex")
        ):
            # mtime 和大小都没变，直接复用，不读文件
            entry = dict(cached)
            entry["lang"] = lang
            new_files[rel] = entry
            reused_count += 1
            reuse = True
        else:
            try:
                raw = full.read_bytes()
            except OSError as exc:
                _emit(progress, percent, f"读不了文件 {rel}：{exc}", stage="parse")
                continue
            sha1 = _sha1_bytes(raw)
            if (
                cached
                and not mode_changed
                and cached.get("sha1") == sha1
                and cached.get("parser") in ("tree-sitter", "regex")
            ):
                # 内容没变（只是 mtime 动了）：复用解析结果，只更新元数据
                entry = dict(cached)
                entry["mtime_ns"] = st.st_mtime_ns
                entry["size"] = st.st_size
                entry["lang"] = lang
                new_files[rel] = entry
                reused_count += 1
                reuse = True
            else:
                _emit(
                    progress,
                    percent,
                    f"正在解析 {idx}/{total}：{rel}",
                    stage="parse",
                    current=idx,
                    total=total,
                    file=rel,
                )
                text = raw.decode("utf-8", "replace")
                parsed = _parse_one_file(text, lang, rel)
                parsed["parser"] = parsed.get("parser", "regex")
                entry = {
                    "rel": rel,
                    "lang": lang,
                    "mtime_ns": st.st_mtime_ns,
                    "size": st.st_size,
                    "sha1": sha1,
                    "line_count": len(text.splitlines()),
                    "parser": parsed.get("parser", "regex"),
                    "defs": parsed.get("defs") or [],
                    "imports": parsed.get("imports") or [],
                    "calls": parsed.get("calls") or [],
                }
                new_files[rel] = entry
                parsed_count += 1
        if not reuse:
            pass
        del raw

    # 删掉的文件不会进 new_files，图里自然就没有了
    removed = [rel for rel in old_files.keys() if rel not in new_files] if old_files else []

    _emit(progress, 84, "正在整理节点和关系…", stage="graph")
    built_at = time.strftime("%Y-%m-%d %H:%M:%S")
    graph = _build_graph_from_cache(project, new_files, parser_mode, built_at)
    graph["build"] = {
        "parsed": parsed_count,
        "reused": reused_count,
        "removed": len(removed),
        "duration_ms": int((time.monotonic() - started) * 1000),
    }

    _emit(progress, 92, "正在生成报告和离线网页…", stage="write")
    report_text = _render_report(graph)
    html_text = _render_html(graph, report_text)

    data_dir.mkdir(parents=True, exist_ok=True)
    cache_payload = {
        "version": SCHEMA_VERSION,
        "parser_mode": parser_mode,
        "files": new_files,
    }

    def atomic_write(path: Path, content: str) -> None:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)

    atomic_write(
        graph_path,
        json.dumps(graph, ensure_ascii=False, indent=2) + "\n",
    )
    atomic_write(html_path, html_text)
    atomic_write(report_path, report_text)
    atomic_write(
        cache_path,
        json.dumps(cache_payload, ensure_ascii=False, separators=(",", ":")) + "\n",
    )

    elapsed_ms = int((time.monotonic() - started) * 1000)
    summary = graph["summary"]
    hint = graph.get("hint", "")
    message = f"重解析 {parsed_count} 个、复用 {reused_count} 个"
    result = {
        "ok": True,
        "map_id": _hash_project(project),
        "dir": str(project),
        "project_dir": str(project),
        "project_name": project.name,
        "parsed": parsed_count,
        "reused": reused_count,
        "parsed_files": parsed_count,
        "reused_files": reused_count,
        "removed": len(removed),
        "files": summary["files"],
        "functions": summary["functions"],
        "classes": summary["classes"],
        "nodes": summary["nodes"],
        "edges": summary["edges"],
        "lines": summary["lines"],
        "parser": parser_mode,
        "treesitter": parser_mode == "tree-sitter",
        "small_project": graph["small_project"],
        "hint": hint,
        "built_at": built_at,
        "elapsed_ms": elapsed_ms,
        "duration_ms": elapsed_ms,
        "output_dir": str(data_dir),
        "data_dir": str(data_dir),
        "graph_json": str(graph_path),
        "graph_html": str(html_path),
        "report_md": str(report_path),
        "message": message,
        "summary": summary,
    }
    if hint:
        result["message_full"] = f"{message}；{hint}"
    _emit(
        progress,
        100,
        "地图生成完成：" + message,
        stage="done",
        result=result,
        map_id=result["map_id"],
    )
    return result


# ---------------------------------------------------------------------------
# 读取与查询
# ---------------------------------------------------------------------------


def load_graph(project_dir: str | Path | None = None, map_id: str | None = None) -> dict | None:
    """读已生成的地图；找不到返回 None。"""
    if map_id:
        mid = str(map_id).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mid):
            return None
        path = projects_root() / mid / "graph.json"
    elif project_dir:
        p = Path(str(project_dir)).expanduser().resolve()
        path = projects_root() / _hash_project(p) / "graph.json"
    else:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        return None
    return data


def list_maps() -> list[dict]:
    """列出已经生成过的地图，按生成时间倒序。"""
    root = projects_root()
    out: list[dict] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []
    for d in children:
        if not d.is_dir():
            continue
        gp = d / "graph.json"
        if not gp.is_file():
            continue
        try:
            graph = json.loads(gp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(graph, dict):
            continue
        summary = graph.get("summary") or {}
        out.append(
            {
                "id": d.name,
                "map_id": d.name,
                "dir": graph.get("project_dir", ""),
                "project_dir": graph.get("project_dir", ""),
                "project_name": graph.get("project_name", ""),
                "built_at": graph.get("built_at", ""),
                "files": summary.get("files", 0),
                "functions": summary.get("functions", 0),
                "classes": summary.get("classes", 0),
                "nodes": summary.get("nodes", len(graph.get("nodes") or [])),
                "edges": summary.get("edges", len(graph.get("edges") or [])),
                "small_project": bool(graph.get("small_project", False)),
                "hint": graph.get("hint", ""),
                "parser": graph.get("parser", "regex"),
                "treesitter": bool(graph.get("treesitter", False)),
            }
        )
    out.sort(key=lambda x: x.get("built_at", ""), reverse=True)
    return out


def _resolve_graph(
    project_dir: str | Path | None = None,
    graph: dict | None = None,
    map_id: str | None = None,
) -> dict:
    if graph is not None:
        return graph
    loaded = load_graph(project_dir=project_dir, map_id=map_id)
    if loaded is not None:
        return loaded
    if project_dir:
        # 还没建过图时顺手建一次，方便命令行直接查
        p = Path(str(project_dir)).expanduser()
        if p.is_dir():
            build_map(p)
            loaded = load_graph(project_dir=p)
            if loaded is not None:
                return loaded
        raise CodemapError(f"还没有为这个项目生成地图：{p}")
    raise CodemapError("还没有生成过代码地图，请先生成地图。")


def _edge_list_for_node(graph: dict, node_id: str) -> tuple[list[dict], list[dict]]:
    nodes = {n["id"]: n for n in (graph.get("nodes") or [])}
    incoming_calls: list[dict] = []
    outgoing_calls: list[dict] = []
    for e in graph.get("edges") or []:
        if e.get("kind") != "calls":
            continue
        if e.get("to") == node_id:
            src = nodes.get(e.get("from"))
            if src:
                incoming_calls.append(
                    {
                        "id": src["id"],
                        "name": src.get("name", ""),
                        "qualname": src.get("qualname") or src.get("name", ""),
                        "kind": KIND_CN.get(src.get("kind"), src.get("kind")),
                        "kind_raw": src.get("kind"),
                        "file": src.get("file", ""),
                        "line": e.get("line", 0),
                        "location": f"{src.get('file', '')}:{e.get('line', 0)}",
                        "evidence": e.get("label", ""),
                        "edge_kind": e.get("kind"),
                    }
                )
        if e.get("from") == node_id:
            dst = nodes.get(e.get("to"))
            if dst:
                outgoing_calls.append(
                    {
                        "id": dst["id"],
                        "name": dst.get("name", ""),
                        "qualname": dst.get("qualname") or dst.get("name", ""),
                        "kind": KIND_CN.get(dst.get("kind"), dst.get("kind")),
                        "kind_raw": dst.get("kind"),
                        "file": dst.get("file", ""),
                        "line": e.get("line", 0),
                        "target_location": _node_location(dst),
                        "location": f"{dst.get('file', '')}:{dst.get('start_line', 0)}",
                        "evidence": e.get("label", ""),
                        "edge_kind": e.get("kind"),
                    }
                )
    return incoming_calls, outgoing_calls


def _node_summary(graph: dict, node: dict) -> dict:
    callers, callees = _edge_list_for_node(graph, node["id"])
    evidence = sorted({x["evidence"] for x in callers + callees if x.get("evidence")})
    return {
        "id": node["id"],
        "name": node.get("name", ""),
        "qualname": node.get("qualname") or node.get("name", ""),
        "kind": KIND_CN.get(node.get("kind"), node.get("kind")),
        "kind_raw": node.get("kind"),
        "file": node.get("file", ""),
        "start_line": node.get("start_line", 0),
        "end_line": node.get("end_line", 0),
        "line": node.get("start_line", 0),
        "lang": node.get("lang", ""),
        "location": _node_location(node),
        "callers": callers,
        "callees": callees,
        "evidence": evidence,
    }


def _match_nodes(graph: dict, symbol: str) -> list[dict]:
    query = (symbol or "").strip()
    if not query:
        return []
    nodes = graph.get("nodes") or []
    q_lower = query.lower()
    exact: list[dict] = []
    partial: list[dict] = []
    for n in nodes:
        name = n.get("name") or ""
        qual = n.get("qualname") or ""
        fid = n.get("id") or ""
        if name == query or qual == query or fid == query:
            exact.append(n)
            continue
        if (
            q_lower in name.lower()
            or q_lower in qual.lower()
            or q_lower in (n.get("file") or "").lower()
            or q_lower in fid.lower()
        ):
            partial.append(n)
    # 精确匹配里函数/类优先于文件/模块
    rank = {"function": 0, "class": 1, "file": 2, "module": 3}
    exact.sort(key=lambda n: (rank.get(n.get("kind"), 9), n.get("file", ""), n.get("start_line", 0)))
    partial.sort(
        key=lambda n: (
            rank.get(n.get("kind"), 9),
            len(n.get("name") or ""),
            n.get("file", ""),
            n.get("start_line", 0),
        )
    )
    return exact + partial


@_wrap_result
def query(
    symbol: str,
    project_dir: str | Path | None = None,
    graph: dict | None = None,
    map_id: str | None = None,
) -> dict:
    """按名字/文件搜符号，返回中文结果（带 文件:行号）。"""
    sym = (symbol or "").strip()
    if not sym:
        return {
            "ok": False,
            "found": False,
            "query": "",
            "message": "请提供要查的符号名。",
            "matches": [],
            "results": [],
        }
    try:
        g = _resolve_graph(project_dir=project_dir, graph=graph, map_id=map_id)
    except CodemapError as exc:
        return {
            "ok": False,
            "found": False,
            "query": sym,
            "message": str(exc),
            "matches": [],
            "results": [],
        }
    matched = _match_nodes(g, sym)
    summaries = [_node_summary(g, n) for n in matched]
    if summaries:
        message = f"找到 {len(summaries)} 个和「{sym}」有关的符号。"
        for s in summaries[:5]:
            message += f"\n- [{s['kind']}] {s['qualname'] or s['name']}（{s['location']}）"
        ok = True
    else:
        message = f"没找到叫「{sym}」的符号，检查一下拼写，或者换个关键词。"
        ok = False
    return {
        "ok": True,
        "found": bool(summaries),
        "query": sym,
        "message": message,
        "matches": summaries,
        "results": summaries,
        "map_id": g.get("map_id") or "",
    }


@_wrap_result
def explain(
    symbol: str,
    project_dir: str | Path | None = None,
    graph: dict | None = None,
    map_id: str | None = None,
) -> dict:
    """解释一个符号：是什么、定义在哪、被谁调用、调用了谁。"""
    sym = (symbol or "").strip()
    if not sym:
        return {"ok": False, "found": False, "query": "", "message": "请提供要解释的符号名。"}
    try:
        g = _resolve_graph(project_dir=project_dir, graph=graph, map_id=map_id)
    except CodemapError as exc:
        return {"ok": False, "found": False, "query": sym, "message": str(exc)}
    matched = _match_nodes(g, sym)
    if not matched:
        msg = f"没找到叫「{sym}」的符号，检查一下拼写，或者先生成/更新地图。"
        return {"ok": False, "found": False, "query": sym, "message": msg, "text": msg}
    # 优先选精确匹配的函数/类
    node = matched[0]
    info = _node_summary(g, node)
    loc = info["location"]
    kind_cn = info["kind"]
    name = info["qualname"] or info["name"]
    lines = [f"{name} 是一个{kind_cn}，定义在 {loc}。"]
    if info["file"]:
        lines.append(
            f"文件：{info['file']}，第 {info['start_line']}–{info['end_line']} 行，语言 {info['lang'] or '未知'}。"
        )
    else:
        lines.append(f"它是一个外部{kind_cn}，没有对应的本地文件。")

    def fmt_items(items: list[dict], is_caller: bool) -> str:
        if not items:
            return "无"
        parts = []
        seen = set()
        for it in items:
            label = it.get("qualname") or it.get("name") or ""
            if is_caller:
                where = it.get("location") or it.get("file", "")
            else:
                where = it.get("target_location") or it.get("location") or ""
            key = (label, where, it.get("evidence"))
            if key in seen:
                continue
            seen.add(key)
            ev = it.get("evidence") or ""
            parts.append(f"{label}（{where}）[{ev}]" if ev else f"{label}（{where}）")
        return "、".join(parts)

    caller_text = fmt_items(info["callers"], True)
    callee_text = fmt_items(info["callees"], False)
    lines.append(f"被谁调用：{caller_text}")
    lines.append(f"调用了谁：{callee_text}")
    ev_set = sorted({x.get("evidence", "") for x in info["callers"] + info["callees"] if x.get("evidence")})
    lines.append("证据等级：" + ("、".join(ev_set) if ev_set else "（暂无调用关系）"))
    if len(matched) > 1:
        others = [
            f"{m.get('qualname') or m.get('name')}（{m.get('location')}）" for m in matched[1:6]
        ]
        lines.append("另外还匹配到：" + "、".join(others))
    text = "\n".join(lines)
    return {
        "ok": True,
        "found": True,
        "query": sym,
        "name": info["name"],
        "qualname": info["qualname"],
        "kind": info["kind"],
        "kind_raw": info["kind_raw"],
        "file": info["file"],
        "start_line": info["start_line"],
        "end_line": info["end_line"],
        "line": info["start_line"],
        "location": loc,
        "lang": info["lang"],
        "callers": info["callers"],
        "callees": info["callees"],
        "evidence": ev_set,
        "text": text,
        "message": text,
    }


@_wrap_result
def path(
    a: str,
    b: str,
    project_dir: str | Path | None = None,
    graph: dict | None = None,
    map_id: str | None = None,
) -> dict:
    """找从符号 a 到符号 b 的调用/引用路径（最短路径）。"""
    from_sym = (a or "").strip()
    to_sym = (b or "").strip()
    if not from_sym or not to_sym:
        return {
            "ok": False,
            "found": False,
            "message": "请提供起点和终点符号名，例如 path(main, helper)。",
            "path": [],
            "steps": [],
        }
    try:
        g = _resolve_graph(project_dir=project_dir, graph=graph, map_id=map_id)
    except CodemapError as exc:
        return {"ok": False, "found": False, "message": str(exc), "path": [], "steps": []}
    nodes = {n["id"]: n for n in (g.get("nodes") or [])}
    start_nodes = _match_nodes(g, from_sym)
    end_nodes = _match_nodes(g, to_sym)
    if not start_nodes:
        msg = f"没找到起点符号「{from_sym}」。"
        return {"ok": False, "found": False, "message": msg, "text": msg, "path": [], "steps": []}
    if not end_nodes:
        msg = f"没找到终点符号「{to_sym}」。"
        return {"ok": False, "found": False, "message": msg, "text": msg, "path": [], "steps": []}
    # 起点/终点可能有多个同名（比如不同文件的同名函数），用精确优先的排序，取前若干
    starts = [n["id"] for n in start_nodes[:8]]
    ends = {n["id"] for n in end_nodes[:16]}
    for s in starts:
        if s in ends:
            n = nodes.get(s, {})
            loc = _node_location(n)
            msg = f"「{from_sym}」和「{to_sym}」指向同一个符号：{n.get('qualname') or n.get('name')}（{loc}）。"
            return {
                "ok": True,
                "found": True,
                "from": from_sym,
                "to": to_sym,
                "path": [_node_brief(n)],
                "steps": [],
                "nodes": [s],
                "text": msg,
                "message": msg,
            }
    # 邻接表：优先调用边，其次导入、定义、继承
    kind_rank = {"calls": 0, "imports": 1, "defines": 2, "extends": 3}
    adj: dict[str, list[tuple[str, dict]]] = {nid: [] for nid in nodes}
    for e in g.get("edges") or []:
        f, t = e.get("from"), e.get("to")
        if f in adj and t in adj:
            adj[f].append((t, e))
    for nid in adj:
        adj[nid].sort(key=lambda item: kind_rank.get(item[1].get("kind"), 9))
    from collections import deque

    parent: dict[str, tuple[str, dict] | None] = {s: None for s in starts}
    queue = deque(starts)
    found_id = None
    while queue:
        cur = queue.popleft()
        if cur in ends:
            found_id = cur
            break
        for nxt, edge in adj.get(cur, []):
            if nxt in parent:
                continue
            parent[nxt] = (cur, edge)
            queue.append(nxt)
    if found_id is None:
        msg = f"没找到从「{from_sym}」到「{to_sym}」的路径（调用或引用不通）。"
        return {
            "ok": False,
            "found": False,
            "from": from_sym,
            "to": to_sym,
            "message": msg,
            "text": msg,
            "path": [],
            "steps": [],
        }
    # 回溯路径
    chain_ids: list[str] = []
    chain_edges: list[dict] = []
    cur = found_id
    while cur is not None:
        chain_ids.append(cur)
        item = parent.get(cur)
        if item is None:
            break
        prev, edge = item
        chain_edges.append(edge)
        cur = prev
    chain_ids.reverse()
    chain_edges.reverse()
    path_nodes = [_node_brief(nodes.get(nid, {"id": nid, "name": nid})) for nid in chain_ids]
    steps = []
    for e in chain_edges:
        steps.append(
            {
                "from": e.get("from"),
                "to": e.get("to"),
                "kind": EDGE_KIND_CN.get(e.get("kind"), e.get("kind")),
                "kind_raw": e.get("kind"),
                "file": e.get("file", ""),
                "line": e.get("line", 0),
                "location": f"{e.get('file', '')}:{e.get('line', 0)}",
                "label": e.get("label", ""),
            }
        )
    parts = []
    for i, pn in enumerate(path_nodes):
        seg = f"{pn['qualname'] or pn['name']}（{pn['location']}）"
        if i < len(steps):
            st = steps[i]
            seg += f" --{st['kind']}--> "
        parts.append(seg)
    text = f"从「{from_sym}」到「{to_sym}」的路径：\n" + "".join(parts)
    return {
        "ok": True,
        "found": True,
        "from": from_sym,
        "to": to_sym,
        "path": path_nodes,
        "steps": steps,
        "nodes": chain_ids,
        "edge_count": len(steps),
        "text": text,
        "message": text,
    }


def _node_brief(node: dict) -> dict:
    return {
        "id": node.get("id", ""),
        "name": node.get("name", ""),
        "qualname": node.get("qualname") or node.get("name", ""),
        "kind": KIND_CN.get(node.get("kind"), node.get("kind")),
        "kind_raw": node.get("kind"),
        "file": node.get("file", ""),
        "line": node.get("start_line", 0),
        "location": _node_location(node),
        "lang": node.get("lang", ""),
    }


@_wrap_result
def search(
    q: str,
    project_dir: str | Path | None = None,
    graph: dict | None = None,
    map_id: str | None = None,
) -> dict:
    """在节点名字/限定名/文件路径里做不区分大小写的搜索。"""
    keyword = (q or "").strip()
    if not keyword:
        return {"ok": False, "found": False, "query": "", "message": "请输入要搜索的符号或文件名。", "matches": []}
    try:
        g = _resolve_graph(project_dir=project_dir, graph=graph, map_id=map_id)
    except CodemapError as exc:
        return {"ok": False, "found": False, "query": keyword, "message": str(exc), "matches": []}
    kw = keyword.lower()
    matches = []
    for n in g.get("nodes") or []:
        hay_parts = [n.get("name") or "", n.get("qualname") or "", n.get("file") or "", n.get("id") or ""]
        if any(kw in p.lower() for p in hay_parts):
            matches.append(_node_brief(n))
    matches.sort(
        key=lambda n: (
            {"function": 0, "class": 1, "file": 2, "module": 3}.get(n.get("kind_raw"), 9),
            n.get("file", ""),
            n.get("line", 0),
        )
    )
    matches = matches[:200]
    if matches:
        message = f"找到 {len(matches)} 个匹配「{keyword}」的结果。"
        for m in matches[:5]:
            message += f"\n- [{m['kind']}] {m['qualname'] or m['name']}（{m['location']}）"
    else:
        message = f"没有找到匹配「{keyword}」的符号或文件。"
    return {
        "ok": True,
        "found": bool(matches),
        "query": keyword,
        "message": message,
        "matches": matches,
        "results": matches,
    }


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------


def _cli_usage() -> str:
    return (
        "用法：python -m agent_router.codemap <命令> [参数] --dir <项目目录>\n"
        "\n"
        "命令：\n"
        "  build                 生成/更新代码地图（可加 --force 全量重解析）\n"
        "  query <符号>          搜索函数/类/文件，输出文件:行号\n"
        "  explain <符号>        解释这个符号：定义位置、被谁调用、调用了谁\n"
        "  path <起点> <终点>    找从起点到终点的调用/引用路径\n"
        "  search <关键词>       搜索符号名或文件名\n"
        "\n"
        "选项：\n"
        "  --dir <目录>          项目目录，默认当前目录\n"
        "  --map <地图编号>      直接查已经建好的某张地图\n"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(_cli_usage())
        return 0
    cmd = args.pop(0)
    project_dir: str | None = None
    map_id: str | None = None
    force = False
    rest: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--dir", "-d") and i + 1 < len(args):
            project_dir = args[i + 1]
            i += 2
            continue
        if a.startswith("--dir="):
            project_dir = a.split("=", 1)[1]
            i += 1
            continue
        if a in ("--map", "-m") and i + 1 < len(args):
            map_id = args[i + 1]
            i += 2
            continue
        if a.startswith("--map="):
            map_id = a.split("=", 1)[1]
            i += 1
            continue
        if a in ("--force", "-f"):
            force = True
            i += 1
            continue
        rest.append(a)
        i += 1
    project = project_dir or os.getcwd()

    try:
        if cmd == "build":
            result = build_map(project, force=force)
            print(f"项目：{result['project_dir']}")
            print(
                f"地图已生成：重解析 {result['parsed']} 个、复用 {result['reused']} 个"
                f"（耗时 {result['elapsed_ms']} 毫秒）"
            )
            print(
                f"节点 {result['nodes']} 个，边 {result['edges']} 个；"
                f"文件 {result['files']} 个，函数 {result['functions']} 个，类 {result['classes']} 个。"
            )
            print(f"解析方式：{'tree-sitter 精确解析' if result['treesitter'] else '内置正则解析器'}")
            if result.get("hint"):
                print(f"提示：{result['hint']}")
            print(f"产物目录：{result['output_dir']}")
            print(f"  graph.json：{result['graph_json']}")
            print(f"  graph.html：{result['graph_html']}")
            print(f"  report.md ：{result['report_md']}")
            return 0

        if cmd == "query":
            if not rest:
                print("请提供要查的符号名，例如：python -m agent_router.codemap query main --dir 项目")
                return 2
            res = query(rest[0], project_dir=project if not map_id else None, map_id=map_id)
            print(res.get("message", ""))
            for m in res.get("matches") or []:
                print(
                    f"- [{m['kind']}] {m['qualname'] or m['name']}  {m['location']}"
                )
                for cl in m.get("callers") or []:
                    print(f"    被调用：{cl['qualname'] or cl['name']}（{cl['location']}）[{cl['evidence']}]")
                for cl in m.get("callees") or []:
                    print(f"    调用了：{cl['qualname'] or cl['name']}（{cl.get('target_location') or cl['location']}）[{cl['evidence']}]")
            return 0 if res.get("found") else 1

        if cmd == "explain":
            if not rest:
                print("请提供要解释的符号名，例如：python -m agent_router.codemap explain main --dir 项目")
                return 2
            res = explain(rest[0], project_dir=project if not map_id else None, map_id=map_id)
            print(res.get("text") or res.get("message", ""))
            return 0 if res.get("found") else 1

        if cmd == "path":
            if len(rest) < 2:
                print("请提供起点和终点两个符号名，例如：python -m agent_router.codemap path main helper --dir 项目")
                return 2
            res = path(rest[0], rest[1], project_dir=project if not map_id else None, map_id=map_id)
            print(res.get("text") or res.get("message", ""))
            return 0 if res.get("found") else 1

        if cmd == "search":
            if not rest:
                print("请提供要搜索的关键词。")
                return 2
            res = search(rest[0], project_dir=project if not map_id else None, map_id=map_id)
            print(res.get("message", ""))
            for m in res.get("matches") or []:
                print(f"- [{m['kind']}] {m['qualname'] or m['name']}  {m['location']}")
            return 0 if res.get("found") else 1

        print(f"不认识的命令：{cmd}\n")
        print(_cli_usage())
        return 2
    except CodemapError as exc:
        print(f"出错了：{exc}")
        return 1
    except Exception as exc:  # 兜底：命令行给中文报错，不甩堆栈
        print(f"出错了：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

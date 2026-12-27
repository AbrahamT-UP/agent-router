"""T19a 文件树、安全读文件、预览与 Markdown 渲染。

- 只允许读白名单目录里的文件：当前会话项目目录 / 配置 dirs.work_dir 与
  dirs.allowed_dirs / 用户主目录下的常用目录（资料、Downloads 等）
- 路径里的 .. 穿越、白名单外路径、指向外部的符号链接一律拒绝（中文报错）
- 纯标准库；Markdown 渲染器会先把 HTML 全部转义，再生成有限的几种标签
"""

from __future__ import annotations

import html
import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import quote

# 文件树里跳过的目录
IGNORED_DIRS = {".git", "node_modules", "__pycache__", "dist", "build", ".venv"}

# 用户主目录下的白名单目录（存在与否都先记着，按路径判断）
HOME_WHITELIST_DIRS = (
    "资料",
    "Downloads",
    "下载",
    "Documents",
    "文档",
    "Desktop",
    "桌面",
    "Pictures",
    "图片",
)

# 文本预览最多读 200KB
MAX_TEXT_BYTES = 200 * 1024

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"}
MARKDOWN_EXTS = {".md", ".markdown", ".mdown", ".mkd"}
PDF_EXTS = {".pdf"}
TEXT_EXTS = {
    ".txt", ".text", ".log", ".py", ".pyi", ".js", ".mjs", ".cjs", ".jsx",
    ".ts", ".tsx", ".json", ".jsonc", ".css", ".scss", ".less", ".html",
    ".htm", ".xml", ".svg", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".sh", ".bash", ".zsh", ".fish", ".bat", ".cmd", ".ps1", ".c", ".h",
    ".cc", ".cpp", ".cxx", ".hpp", ".java", ".go", ".rs", ".rb", ".php",
    ".swift", ".kt", ".kts", ".scala", ".sql", ".csv", ".tsv", ".vue",
    ".svelte", ".gradle", ".properties", ".env", ".gitignore", ".dockerfile",
    ".makefile", ".tex", ".rst", ".lua", ".pl", ".r", ".dart",
}
TEXT_NAMES = {
    "dockerfile", "makefile", "readme", "license", "changelog", "gemfile",
    "rakefile", "procfile", ".gitignore", ".env", ".editorconfig",
}

# raw 接口的 Content-Type 覆盖（其余交给 mimetypes）
_MIME_OVERRIDE = {
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".svg": "text/plain; charset=utf-8",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
}


class FileAccessError(Exception):
    """文件接口错误：带 HTTP 状态码和给用户看的中文消息。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# 白名单与安全路径
# ---------------------------------------------------------------------------


def _safe_home(home: str | Path | None = None) -> Path:
    if home is not None:
        return Path(home).expanduser()
    return Path.home()


def allowed_roots(
    config: dict | None = None,
    project_dirs=(),
    home: str | Path | None = None,
) -> list[Path]:
    """汇总允许访问的根目录（已 resolve 并去重）。

    - project_dirs：当前会话任务记录里的项目目录
    - config：dirs.work_dir 与 dirs.allowed_dirs
    - 主目录下的常用目录白名单
    """
    raw: list[str | Path] = []
    cfg = config if isinstance(config, dict) else {}
    dirs = cfg.get("dirs") if isinstance(cfg.get("dirs"), dict) else {}
    if dirs.get("work_dir"):
        raw.append(str(dirs["work_dir"]))
    extra = dirs.get("allowed_dirs") or []
    if isinstance(extra, (list, tuple)):
        raw.extend(extra)
    # 也认顶层 allowed_dirs，方便手工配置
    top_extra = cfg.get("allowed_dirs") or []
    if isinstance(top_extra, (list, tuple)):
        raw.extend(top_extra)
    for item in project_dirs or ():
        if isinstance(item, (str, Path)) and str(item).strip():
            raw.append(str(item))
    home_path = _safe_home(home)
    for name in HOME_WHITELIST_DIRS:
        raw.append(home_path / name)

    roots: list[Path] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item).strip()
        if not text:
            continue
        try:
            p = Path(text).expanduser()
            resolved = p.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        key = str(resolved).lower() if os.name == "nt" else str(resolved)
        if key in seen:
            continue
        seen.add(key)
        roots.append(resolved)
    return roots


def _has_parent_segment(raw: str) -> bool:
    normalized = raw.replace("\\", "/")
    return any(part == ".." for part in normalized.split("/"))


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def resolve_safe_path(
    raw_path: str,
    roots: list[Path],
    *,
    home: str | Path | None = None,
    config: dict | None = None,
    project_dirs=(),
) -> Path:
    """校验路径在白名单根目录里，返回 resolve 后的绝对路径。

    拒绝：空路径、空字节、相对路径、.. 穿越、白名单外、符号链接指到外面。
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise FileAccessError(400, "缺少文件路径")
    text = raw_path.strip()
    if "\x00" in text:
        raise FileAccessError(403, "路径不合法，已拒绝访问")
    if _has_parent_segment(text):
        raise FileAccessError(403, "路径不允许包含 .. 穿越")
    try:
        p = Path(text).expanduser()
    except (OSError, ValueError):
        raise FileAccessError(400, "文件路径不合法")
    if not p.is_absolute():
        raise FileAccessError(400, "文件路径必须是绝对路径")
    if roots is None:
        roots = allowed_roots(config=config, project_dirs=project_dirs, home=home)
    try:
        resolved = p.resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        raise FileAccessError(403, "路径无法解析，已拒绝访问")
    # 先看解析后的真实路径在不在白名单里（符号链接指到外面会在这里被拦下）
    ok = False
    for root in roots:
        try:
            r = root.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if _within(resolved, r):
            ok = True
            break
    if not ok:
        raise FileAccessError(403, "这个路径不在允许访问的目录里")
    # 再看原始路径本身：显式检查符号链接是否跳到外面
    try:
        if p.is_symlink():
            target = p.resolve(strict=False)
            if not any(_within(target, r.resolve()) for r in roots):
                raise FileAccessError(403, "符号链接指向了允许目录之外，已拒绝访问")
    except OSError:
        pass
    return resolved


# ---------------------------------------------------------------------------
# 文件类型与排序
# ---------------------------------------------------------------------------


def _ext(name: str) -> str:
    return Path(name).suffix.lower()


def preview_kind(filename: str) -> str:
    """按扩展名判断预览类型：text / image / markdown / pdf / other。"""
    name = str(filename or "")
    ext = _ext(name)
    lower = Path(name).name.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in MARKDOWN_EXTS:
        return "markdown"
    if ext in PDF_EXTS:
        return "pdf"
    if ext in TEXT_EXTS or lower in TEXT_NAMES:
        return "text"
    return "other"


def is_previewable(name: str) -> bool:
    return preview_kind(name) != "other"


def _sort_key(entry: dict) -> tuple:
    # 目录在前；名字按拼音/字典序（GB18030 里汉字一级字库按拼音排）
    name = entry.get("name") or ""
    try:
        encoded = name.casefold().encode("gb18030", errors="replace")
    except Exception:
        encoded = name.casefold().encode("utf-8", errors="replace")
    kind_rank = 0 if entry.get("type") == "dir" else 1
    return (kind_rank, encoded)


def list_directory(
    raw_dir: str,
    roots: list[Path] | None = None,
    *,
    home: str | Path | None = None,
    config: dict | None = None,
    project_dirs=(),
) -> dict:
    """列一层目录；跳过忽略目录，目录在前再按名字排序。"""
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise FileAccessError(400, "缺少目录参数 dir")
    target = resolve_safe_path(
        raw_dir, roots or [], home=home, config=config, project_dirs=project_dirs
    )
    if not target.exists():
        raise FileAccessError(404, "目录不存在")
    if not target.is_dir():
        raise FileAccessError(400, "这个路径不是目录")
    root_list = roots if roots is not None else allowed_roots(
        config=config, project_dirs=project_dirs, home=home
    )
    entries: list[dict] = []
    try:
        children = list(target.iterdir())
    except OSError as exc:
        raise FileAccessError(500, f"读取目录失败：{exc}")
    for child in children:
        name = child.name
        try:
            if child.is_dir():
                if name in IGNORED_DIRS:
                    continue
                resolved_child = child.resolve(strict=False)
                # 指向白名单外的符号链接目录不显示
                if not any(_within(resolved_child, r.resolve()) for r in root_list):
                    continue
                stat = child.stat()
                entries.append(
                    {
                        "name": name,
                        "type": "dir",
                        "path": str(resolved_child),
                        "size": 0,
                        "mtime": int(stat.st_mtime),
                        "previewable": False,
                    }
                )
            elif child.is_file():
                resolved_child = child.resolve(strict=False)
                if not any(_within(resolved_child, r.resolve()) for r in root_list):
                    continue
                stat = child.stat()
                entries.append(
                    {
                        "name": name,
                        "type": "file",
                        "path": str(resolved_child),
                        "size": int(stat.st_size),
                        "mtime": int(stat.st_mtime),
                        "previewable": is_previewable(name),
                    }
                )
        except OSError:
            continue
    entries.sort(key=_sort_key)
    return {
        "ok": True,
        "dir": str(target),
        "count": len(entries),
        "entries": entries,
        "message": f"共 {len(entries)} 项",
    }


# ---------------------------------------------------------------------------
# 预览与原始文件
# ---------------------------------------------------------------------------


def numbered_lines(text: str) -> list[dict]:
    """把文本拆成带行号的结构，给前端只读预览用。"""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    lines = text.splitlines()
    if not lines and text == "":
        return []
    return [{"no": idx + 1, "text": line} for idx, line in enumerate(lines)]


def preview_file(
    raw_path: str,
    roots: list[Path] | None = None,
    *,
    home: str | Path | None = None,
    config: dict | None = None,
    project_dirs=(),
) -> dict:
    """按类型返回预览数据；文本类最多读 200KB 并标明截断。"""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise FileAccessError(400, "缺少文件路径参数 path")
    target = resolve_safe_path(
        raw_path, roots or [], home=home, config=config, project_dirs=project_dirs
    )
    if not target.exists():
        raise FileAccessError(404, "文件不存在")
    if target.is_dir():
        raise FileAccessError(400, "这是一个目录，不能预览")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise FileAccessError(500, f"读取文件信息失败：{exc}")
    name = target.name
    kind = preview_kind(name)
    raw_url = "/api/files/raw?path=" + quote(str(target), safe="")
    base = {"ok": True, "kind": kind, "name": name, "path": str(target), "size": int(size)}

    if kind in ("image", "pdf"):
        return {**base, "url": raw_url, "truncated": False}
    if kind == "other":
        return {**base, "truncated": False}

    try:
        with target.open("rb") as fh:
            data = fh.read(MAX_TEXT_BYTES + 1)
    except OSError as exc:
        raise FileAccessError(500, f"读取文件失败：{exc}")
    truncated = len(data) > MAX_TEXT_BYTES
    if truncated:
        data = data[:MAX_TEXT_BYTES]
    content = data.decode("utf-8", errors="replace")
    if kind == "markdown":
        return {
            **base,
            "content": content,
            "html": render_markdown(content),
            "truncated": truncated,
        }
    return {
        **base,
        "content": content,
        "lines": numbered_lines(content),
        "truncated": truncated,
    }


def raw_content_type(filename: str) -> str:
    ext = _ext(filename)
    if ext in _MIME_OVERRIDE:
        return _MIME_OVERRIDE[ext]
    guessed, _encoding = mimetypes.guess_type(str(filename))
    if not guessed:
        return "application/octet-stream"
    if guessed.startswith("text/"):
        return guessed + "; charset=utf-8"
    return guessed


def inline_content_disposition(filename: str) -> str:
    """inline 下载头；中文文件名用 RFC 5987 的 filename* 保证不乱码。"""
    name = str(filename or "file")
    fallback = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name)
    fallback = fallback.strip() or "file"
    encoded = quote(name, safe="")
    return f"inline; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def read_raw(
    raw_path: str,
    roots: list[Path] | None = None,
    *,
    home: str | Path | None = None,
    config: dict | None = None,
    project_dirs=(),
) -> dict:
    """原样读二进制，返回 bytes 和响应头信息。"""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise FileAccessError(400, "缺少文件路径参数 path")
    target = resolve_safe_path(
        raw_path, roots or [], home=home, config=config, project_dirs=project_dirs
    )
    if not target.exists():
        raise FileAccessError(404, "文件不存在")
    if target.is_dir():
        raise FileAccessError(400, "这是一个目录，不能读取")
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise FileAccessError(500, f"读取文件失败：{exc}")
    return {
        "ok": True,
        "path": str(target),
        "name": target.name,
        "data": data,
        "size": len(data),
        "content_type": raw_content_type(target.name),
        "content_disposition": inline_content_disposition(target.name),
    }


# ---------------------------------------------------------------------------
# Markdown 渲染（先转义再生成有限标签，防 XSS）
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"\x00TOK(\d+)\x00")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(((?:[^()\s]|\([^()]*\))+)\)")
_SAFE_SCHEMES = ("http://", "https://", "mailto:")


def _safe_href(url: str) -> str | None:
    text = html.unescape(url).strip()
    low = text.lower()
    if low.startswith(_SAFE_SCHEMES):
        return text
    if text.startswith("/") or text.startswith("#") or text.startswith("./") or text.startswith("../"):
        return text
    return None


def _render_inline(raw: str) -> str:
    """行内渲染：先整体转义，再处理行内代码、链接、粗体、斜体。"""
    text = html.escape(raw.replace("\x00", ""), quote=True)
    tokens: list[str] = []

    def _stash(fragment: str) -> str:
        idx = len(tokens)
        tokens.append(fragment)
        return f"\x00TOK{idx}\x00"

    def _stash_code(match: re.Match) -> str:
        return _stash("<code>" + match.group(1) + "</code>")

    text = re.sub(r"`([^`]+)`", _stash_code, text)

    def _link(match: re.Match) -> str:
        label = match.group(1)
        href_raw = match.group(2)
        href = _safe_href(href_raw)
        label = _emphasis(label)
        if href is None:
            return _stash(label)
        href_attr = html.escape(href, quote=True)
        return _stash(
            f'<a href="{href_attr}" target="_blank" rel="noopener">'
            f"{label}</a>"
        )

    text = _LINK_RE.sub(_link, text)
    # 只对正文做粗体/斜体，生成的标签和属性不进正则
    text = _emphasis(text)

    def _restore(match: re.Match) -> str:
        idx = int(match.group(1))
        return tokens[idx] if 0 <= idx < len(tokens) else ""

    prev = None
    while prev != text:
        prev = text
        text = _TOKEN_RE.sub(_restore, text)
    return text


def _emphasis(text: str) -> str:
    # 粗体优先，再斜体；都在已转义文本上做
    text = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"__([^_\n]+)__", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"(?<![A-Za-z0-9_])_([^_\n]+)_(?![A-Za-z0-9_])", r"<em>\1</em>", text)
    return text


_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")


def _split_table_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _is_table_start(lines: list[str], idx: int) -> bool:
    if idx + 1 >= len(lines):
        return False
    head = lines[idx]
    sep = lines[idx + 1]
    if "|" not in head:
        return False
    return bool(_TABLE_SEP_RE.match(sep))


def render_markdown(text: str) -> str:
    """安全的 Markdown 渲染器：标题、列表、粗斜体、行内代码、代码块、链接、表格、引用、分隔线。"""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)

    def is_block_start(idx: int) -> bool:
        line = lines[idx]
        stripped = line.strip()
        if not stripped:
            return True
        if stripped.startswith("```") or stripped.startswith("~~~"):
            return True
        if re.match(r"^#{1,6}\s+", stripped):
            return True
        if re.match(r"^\s*>\s?", line):
            return True
        if re.match(r"^\s*[-*+]\s+", line) or re.match(r"^\s*\d+[.)]\s+", line):
            return True
        if re.match(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$", line):
            return True
        if _is_table_start(lines, idx):
            return True
        return False

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # 围栏代码块
        fence_match = re.match(r"^\s*(```+|~~~+)\s*([\w+-]*)\s*$", line)
        if fence_match:
            fence = fence_match.group(1)
            lang = fence_match.group(2) or ""
            i += 1
            code_lines: list[str] = []
            while i < n:
                if lines[i].strip().startswith(fence[:3]):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            lang_attr = html.escape(lang, quote=True)
            code_html = html.escape("\n".join(code_lines), quote=True)
            out.append(
                f'<pre class="md-code" data-lang="{lang_attr}"><code>{code_html}</code></pre>'
            )
            continue

        # 标题
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            level = len(heading.group(1))
            out.append(f"<h{level}>{_render_inline(heading.group(2).strip())}</h{level}>")
            i += 1
            continue

        # 分隔线
        if re.match(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$", line):
            out.append("<hr>")
            i += 1
            continue

        # 引用（支持连续多行）
        if re.match(r"^\s*>\s?", line):
            quote_lines: list[str] = []
            while i < n and re.match(r"^\s*>\s?", lines[i]):
                quote_lines.append(re.sub(r"^\s*>\s?", "", lines[i], count=1))
                i += 1
            inner = render_markdown("\n".join(quote_lines))
            out.append(f"<blockquote>{inner}</blockquote>")
            continue

        # 表格
        if _is_table_start(lines, i):
            header = _split_table_row(lines[i])
            i += 2  # 跳过表头和分隔行
            body_rows: list[list[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                body_rows.append(_split_table_row(lines[i]))
                i += 1
            thead = "".join(f"<th>{_render_inline(c)}</th>" for c in header)
            rows_html = []
            for row in body_rows:
                cells = row + [""] * max(0, len(header) - len(row))
                tds = "".join(f"<td>{_render_inline(c)}</td>" for c in cells[: len(header)])
                rows_html.append(f"<tr>{tds}</tr>")
            tbody = "".join(rows_html)
            out.append(f"<table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>")
            continue

        # 无序列表
        if re.match(r"^\s*[-*+]\s+", line):
            items: list[str] = []
            while i < n and re.match(r"^\s*[-*+]\s+", lines[i]):
                item = re.sub(r"^\s*[-*+]\s+", "", lines[i], count=1)
                items.append(f"<li>{_render_inline(item)}</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue

        # 有序列表
        if re.match(r"^\s*\d+[.)]\s+", line):
            items = []
            while i < n and re.match(r"^\s*\d+[.)]\s+", lines[i]):
                item = re.sub(r"^\s*\d+[.)]\s+", "", lines[i], count=1)
                items.append(f"<li>{_render_inline(item)}</li>")
                i += 1
            out.append("<ol>" + "".join(items) + "</ol>")
            continue

        # 普通段落：收集到下一个空行或块级语法
        para: list[str] = [line.strip()]
        i += 1
        while i < n and lines[i].strip() and not is_block_start(i):
            para.append(lines[i].strip())
            i += 1
        out.append("<p>" + "<br>".join(_render_inline(p) for p in para) + "</p>")

    return "\n".join(out)


# ---------------------------------------------------------------------------
# 设计模式注入脚本（前端从 /api/files/design-script 取，注入到同源 iframe）
# ---------------------------------------------------------------------------

DESIGN_FLAG = "__agentRouterDesignMode"
DESIGN_OVERLAY_ID = "__ar-design-overlay"

DESIGN_MODE_SCRIPT = r"""
(function () {
  if (window.__agentRouterDesignMode) { return false; }
  if (document.getElementById("__ar-design-overlay")) { return false; }
  window.__agentRouterDesignMode = true;

  var overlay = document.createElement("div");
  overlay.id = "__ar-design-overlay";
  overlay.style.cssText = [
    "position:fixed", "pointer-events:none", "z-index:2147483646",
    "border:2px solid #7ff0ab", "background:rgba(127,240,171,0.12)",
    "box-sizing:border-box", "border-radius:2px", "display:none",
    "transition:all 0.04s linear"
  ].join(";");
  var label = document.createElement("div");
  label.id = "__ar-design-label";
  label.style.cssText = [
    "position:fixed", "pointer-events:none", "z-index:2147483647",
    "background:#0c0e0d", "color:#7ff0ab", "border:1px solid #7ff0ab",
    "font:11px/1.4 ui-monospace,Menlo,Consolas,monospace",
    "padding:2px 6px", "border-radius:4px", "white-space:nowrap",
    "display:none", "max-width:90vw", "overflow:hidden", "text-overflow:ellipsis"
  ].join(";");

  function mount() {
    var host = document.body || document.documentElement;
    if (host) {
      host.appendChild(overlay);
      host.appendChild(label);
    }
  }
  if (document.body) { mount(); } else { document.addEventListener("DOMContentLoaded", mount); }

  var selected = null;

  function describe(el) {
    if (!el || el.nodeType !== 1) { return ""; }
    var tag = el.tagName.toLowerCase();
    var id = el.id ? "#" + el.id : "";
    var cls = "";
    if (typeof el.className === "string" && el.className.trim()) {
      cls = "." + el.className.trim().split(/\s+/).join(".");
    }
    return tag + id + cls;
  }

  function placeHighlight(el) {
    if (!el || !el.getBoundingClientRect) { return; }
    var rect = el.getBoundingClientRect();
    overlay.style.display = "block";
    overlay.style.left = rect.left + "px";
    overlay.style.top = rect.top + "px";
    overlay.style.width = Math.max(0, rect.width) + "px";
    overlay.style.height = Math.max(0, rect.height) + "px";
    label.style.display = "block";
    label.textContent = describe(el) + " " + Math.round(rect.width) + "×" + Math.round(rect.height);
    var top = rect.top - 24;
    if (top < 2) { top = rect.bottom + 4; }
    label.style.left = Math.max(2, rect.left) + "px";
    label.style.top = top + "px";
  }

  function isOurs(el) {
    return el === overlay || el === label ||
      (el.closest && el.closest("#__ar-design-overlay,#__ar-design-label"));
  }

  function onMove(event) {
    var el = event.target;
    if (!el || isOurs(el)) { return; }
    placeHighlight(el);
  }

  function pickStyles(el) {
    var cs = window.getComputedStyle(el);
    return {
      "color": cs.color,
      "background-color": cs.backgroundColor,
      "font-family": cs.fontFamily,
      "font-size": cs.fontSize,
      "font-weight": cs.fontWeight,
      "line-height": cs.lineHeight,
      "width": cs.width,
      "height": cs.height,
      "padding": cs.padding,
      "margin": cs.margin,
      "display": cs.display,
      "position": cs.position,
      "border": cs.border,
      "border-radius": cs.borderRadius,
      "box-shadow": cs.boxShadow,
      "text-align": cs.textAlign,
      "opacity": cs.opacity,
      "overflow": cs.overflow,
      "z-index": cs.zIndex
    };
  }

  function onClick(event) {
    event.preventDefault();
    event.stopPropagation();
    if (event.stopImmediatePropagation) { event.stopImmediatePropagation(); }
    var el = event.target;
    if (!el || isOurs(el)) { return; }
    selected = el;
    placeHighlight(el);
    var htmlText = el.outerHTML || "";
    var truncated = htmlText.length > 4000;
    if (truncated) {
      htmlText = htmlText.slice(0, 4000) + "\n…（已截断）";
    }
    var rect = el.getBoundingClientRect();
    var payload = {
      type: "agent-router-design-select",
      url: location.href,
      selector: describe(el),
      tag: el.tagName.toLowerCase(),
      id: el.id || "",
      className: typeof el.className === "string" ? el.className : "",
      width: Math.round(rect.width),
      height: Math.round(rect.height),
      outerHTML: htmlText,
      outerHTMLTruncated: truncated,
      styles: pickStyles(el)
    };
    try {
      window.parent.postMessage(payload, "*");
    } catch (err) {}
  }

  function cleanup() {
    document.removeEventListener("mousemove", onMove, true);
    document.removeEventListener("click", onClick, true);
    document.removeEventListener("keydown", onKey, true);
    window.removeEventListener("scroll", onScroll, true);
    if (overlay && overlay.parentNode) { overlay.parentNode.removeChild(overlay); }
    if (label && label.parentNode) { label.parentNode.removeChild(label); }
    window.__agentRouterDesignMode = false;
    try { delete window.__agentRouterDesignCleanup; } catch (err) {}
    overlay = null;
    label = null;
    selected = null;
    try {
      window.parent.postMessage({ type: "agent-router-design-exit" }, "*");
    } catch (err) {}
  }
  window.__agentRouterDesignCleanup = cleanup;

  function onKey(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      cleanup();
    }
  }

  function onScroll() {
    if (selected && selected.isConnected) { placeHighlight(selected); }
  }

  document.addEventListener("mousemove", onMove, true);
  document.addEventListener("click", onClick, true);
  document.addEventListener("keydown", onKey, true);
  window.addEventListener("scroll", onScroll, true);
  return true;
})();
""".strip() + "\n"


def build_design_injection(injected: bool) -> str:
    """设计模式注入脚本：已经注入过就返回空字符串，保证只注入一次。"""
    if injected:
        return ""
    return DESIGN_MODE_SCRIPT


def design_mode_script() -> str:
    return DESIGN_MODE_SCRIPT

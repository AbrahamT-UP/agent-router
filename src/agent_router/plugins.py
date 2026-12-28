"""T51 插件库：插件包校验、安装 / 卸载 / 启用停用，以及插件源索引拉取。

只做机制，不内置任何插件。插件包是一个目录或 zip，根目录（或唯一顶层目录）里放
manifest.json；支持三种类型：
  - mcp    ：MCP 服务器（stdio / http），安装时自动往 mcp_servers 表写一条记录；
  - prompt ：提示词包（若干 name + content 条目）；
  - tool   ：小工具（Python 标准库入口脚本）。

所有对用户可见的错误都是中文 PluginError；安装只走用户明确给的地址或本地路径。
"""

from __future__ import annotations

import io
import json
import re
import shutil
import socket
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

from . import __version__, db, mcp_client

MANIFEST_NAME = "manifest.json"
PLUGIN_TYPES = ("mcp", "prompt", "tool")
TYPE_LABELS = {"mcp": "MCP 服务器", "prompt": "提示词包", "tool": "小工具"}

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")

# 安全上限：防止恶意 zip 把磁盘写满或一次拉太大的文件
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_FILES = 2000
HTTP_TIMEOUT = 15.0


class PluginError(Exception):
    """插件操作失败（消息是给用户看的中文）。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# ---------- 清单校验 ----------

def _require_str(raw: dict, field: str, label: str, *, max_len: int = 4000) -> str:
    value = raw.get(field)
    if not isinstance(value, str) or not value.strip():
        raise PluginError(f"插件清单缺少必填项：{label}（{field}）")
    text = value.strip()
    if "\x00" in text or len(text) > max_len:
        raise PluginError(f"插件清单的{label}（{field}）不合法：太长或包含非法字符")
    return text


def _optional_str(raw: dict, field: str, label: str, *, max_len: int = 4000) -> str:
    value = raw.get(field)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PluginError(f"插件清单的{label}（{field}）必须是字符串")
    text = value.strip()
    if "\x00" in text or len(text) > max_len:
        raise PluginError(f"插件清单的{label}（{field}）不合法：太长或包含非法字符")
    return text


def _safe_rel_path(value: str, label: str) -> str:
    """校验包内相对路径：不许绝对路径、盘符、反斜杠跳出或 ..。返回统一用 / 的路径。"""
    text = str(value or "").strip().replace("\\", "/")
    if not text or "\x00" in text:
        raise PluginError(f"{label}不能为空")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or text.startswith("//"):
        raise PluginError(f"{label}不能是绝对路径：{value}")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise PluginError(f"{label}不能包含 .. 或跳出插件目录：{value}")
    return "/".join(parts)


def validate_manifest(raw) -> dict:
    """校验 manifest.json 内容，返回规范化后的清单字典；不合格抛中文 PluginError。"""
    if not isinstance(raw, dict):
        raise PluginError("插件清单格式不对：manifest.json 应该是 JSON 对象")

    pid = _require_str(raw, "id", "插件 id", max_len=64)
    if not ID_RE.match(pid):
        raise PluginError(
            "插件 id 格式不对：只能包含字母、数字、点、下划线和连字符，"
            "以字母或数字开头，最长 64 个字符，不能含路径分隔符"
        )
    name = _require_str(raw, "name", "插件名称", max_len=100)
    version = _require_str(raw, "version", "版本号", max_len=64)
    if not VERSION_RE.match(version):
        raise PluginError(
            f"版本号格式不对：{version}（应为 主版本.次版本.修订号，例如 1.0.0）"
        )
    raw_type = raw.get("type")
    if not isinstance(raw_type, str) or not raw_type.strip():
        raise PluginError("插件清单缺少必填项：插件类型（type）")
    ptype = raw_type.strip().lower()
    if ptype not in PLUGIN_TYPES:
        raise PluginError(
            f"不认识的插件类型：{raw_type}（只支持 mcp / prompt / tool）"
        )

    description = _optional_str(raw, "description", "说明", max_len=2000)
    author = _optional_str(raw, "author", "作者", max_len=200)
    homepage = _optional_str(raw, "homepage", "主页地址", max_len=1000)

    raw_perms = raw.get("permissions", [])
    if raw_perms is None:
        raw_perms = []
    if not isinstance(raw_perms, list):
        raise PluginError('权限（permissions）应该是字符串数组，例如 ["联网", "读文件"]')
    permissions: list[str] = []
    for item in raw_perms:
        if not isinstance(item, str) or not item.strip():
            raise PluginError("权限（permissions）里的每一项都必须是非空字符串")
        text = item.strip()
        if len(text) > 100 or "\x00" in text:
            raise PluginError("权限（permissions）里的某一项不合法")
        permissions.append(text)

    out: dict = {
        "id": pid,
        "name": name,
        "version": version,
        "description": description,
        "type": ptype,
        "author": author,
        "homepage": homepage,
        "permissions": permissions,
    }

    if ptype == "mcp":
        raw_transport = raw.get("transport", "stdio")
        if not isinstance(raw_transport, str):
            raise PluginError("MCP 插件的 transport 必须是字符串（stdio 或 http）")
        transport = raw_transport.strip().lower() or "stdio"
        if transport not in ("stdio", "http"):
            raise PluginError("MCP 插件的 transport 只能是 stdio 或 http")
        command = _optional_str(raw, "command", "启动命令 command", max_len=4000)
        raw_args = raw.get("args", [])
        if raw_args is None:
            raw_args = []
        if not isinstance(raw_args, list):
            raise PluginError("MCP 插件的 args 必须是数组")
        args: list[str] = []
        for item in raw_args:
            if isinstance(item, (dict, list)) or item is None:
                raise PluginError("MCP 插件的 args 每一项都必须是字符串或数字")
            text = str(item)
            if "\x00" in text:
                raise PluginError("MCP 插件的 args 包含非法字符")
            args.append(text)
        raw_env = raw.get("env", {})
        if raw_env is None:
            raw_env = {}
        if not isinstance(raw_env, dict):
            raise PluginError("MCP 插件的 env 必须是 JSON 对象")
        env: dict[str, str] = {}
        for key, value in raw_env.items():
            k = str(key or "").strip()
            if not k or "\x00" in k or "=" in k:
                raise PluginError("MCP 插件的 env 里有不合法的环境变量名")
            text = "" if value is None else str(value)
            if "\x00" in text:
                raise PluginError("MCP 插件的 env 里有不合法的环境变量值")
            env[k] = text
        url = _optional_str(raw, "url", "地址 url", max_len=2000)
        if transport == "stdio" and not command:
            raise PluginError("MCP 插件（stdio）必须填写 command")
        if transport == "http":
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise PluginError(
                    "MCP 插件（http）的 url 要以 http:// 或 https:// 开头并包含主机名"
                )
        out.update(
            {
                "transport": transport,
                "command": command,
                "args": args,
                "env": env,
                "url": url,
            }
        )
    elif ptype == "prompt":
        prompts = raw.get("prompts")
        if prompts is None and isinstance(raw.get("templates"), list):
            prompts = raw.get("templates")
        if not isinstance(prompts, list) or not prompts:
            raise PluginError("提示词包插件至少要有一个提示词条目（prompts）")
        if len(prompts) > 500:
            raise PluginError("提示词包里的条目太多了（最多 500 条）")
        normalized_prompts: list[dict] = []
        for idx, item in enumerate(prompts, 1):
            if not isinstance(item, dict):
                raise PluginError(f"提示词包第 {idx} 条格式不对：应该是包含 name 和 content 的对象")
            pname = item.get("name")
            content = item.get("content")
            if not isinstance(pname, str) or not pname.strip():
                raise PluginError(f"提示词包第 {idx} 条缺少名称（name）")
            if not isinstance(content, str) or not content.strip():
                raise PluginError(f"提示词包第 {idx} 条缺少内容（content）")
            if "\x00" in pname or "\x00" in content:
                raise PluginError(f"提示词包第 {idx} 条包含非法字符")
            normalized_prompts.append(
                {"name": pname.strip()[:200], "content": content}
            )
        out["prompts"] = normalized_prompts
    else:  # tool
        raw_entry = raw.get("entry")
        if not isinstance(raw_entry, str) or not raw_entry.strip():
            raise PluginError("小工具插件必须填写入口脚本（entry）")
        entry = _safe_rel_path(raw_entry, "入口脚本（entry）")
        if not entry.lower().endswith(".py"):
            raise PluginError("小工具插件的入口脚本必须是 .py 文件（只用 Python 标准库）")
        out["entry"] = entry
        out["inputs"] = raw.get("inputs", [])
        out["outputs"] = raw.get("outputs", "")
        if not isinstance(out["inputs"], (list, dict, str)):
            raise PluginError("小工具插件的 inputs 说明格式不对")
        if not isinstance(out["outputs"], (list, dict, str)):
            raise PluginError("小工具插件的 outputs 说明格式不对")

    return out


# ---------- 下载、解压与来源解析 ----------

def _download_bytes(url: str) -> bytes:
    req = urllib.request.Request(
        url, headers={"User-Agent": f"agent-router/{__version__}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            length = resp.headers.get("Content-Length")
            if length:
                try:
                    if int(length) > MAX_DOWNLOAD_BYTES:
                        raise PluginError("文件太大了（超过 50MB 上限），已取消下载")
                except ValueError:
                    pass
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise PluginError("文件太大了（超过 50MB 上限），已取消下载")
                chunks.append(chunk)
            return b"".join(chunks)
    except PluginError:
        raise
    except urllib.error.HTTPError as exc:
        raise PluginError(
            f"下载失败：服务器返回 {exc.code}（{url}），请检查地址是否正确"
        ) from exc
    except urllib.error.URLError as exc:
        raise PluginError(
            f"下载失败：连不上这个地址（{url}）。可能是没联网，或地址被墙 / 访问不了"
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise PluginError(f"下载超时：{url}（可能是没联网或网络太慢）") from exc
    except ValueError as exc:
        raise PluginError(f"地址格式不对：{url}") from exc
    except OSError as exc:
        raise PluginError(f"下载失败：{url}（网络错误）") from exc


def _check_zip_name(info: zipfile.ZipInfo) -> list[str]:
    name = info.filename
    if "\x00" in name:
        raise PluginError("插件包里有非法文件名（包含空字节）")
    norm = name.replace("\\", "/")
    if norm.startswith("/") or norm.startswith("//") or re.match(r"^[A-Za-z]:", norm):
        raise PluginError(f"插件包里有不合法的路径（绝对路径）：{name}")
    parts = [part for part in norm.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise PluginError(
            f"插件包里有不合法的路径（试图用 .. 跳出安装目录）：{name}"
        )
    mode = (info.external_attr >> 16) & 0xFFFF
    if stat.S_ISLNK(mode):
        raise PluginError(f"插件包里不能包含符号链接：{name}")
    return parts


def _extract_zip(zf: zipfile.ZipFile, dest: Path) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_ARCHIVE_FILES:
        raise PluginError(f"插件包里的文件太多了（最多 {MAX_ARCHIVE_FILES} 个）")
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    total = 0
    for info in infos:
        parts = _check_zip_name(info)
        if info.flag_bits & 0x1:
            raise PluginError(f"插件包不能加密：{info.filename}")
        if not parts or info.is_dir():
            continue
        total += int(info.file_size or 0)
        if total > MAX_ARCHIVE_BYTES:
            raise PluginError("插件包解压后太大了（超过 100MB 上限）")
        target = dest.joinpath(*parts)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            resolved = target.resolve()
            resolved.relative_to(dest_resolved)
        except (OSError, ValueError) as exc:
            raise PluginError(f"插件包里有不合法的路径：{info.filename}") from exc
        try:
            with zf.open(info) as src, open(target, "wb") as out:
                copied = 0
                while True:
                    chunk = src.read(64 * 1024)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > MAX_ARCHIVE_BYTES:
                        raise PluginError("插件包解压后太大了（超过 100MB 上限）")
                    out.write(chunk)
        except PluginError:
            raise
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            raise PluginError(f"解压插件包失败：{info.filename}（文件损坏或格式不对）") from exc


def _locate_root(pkg: Path) -> Path:
    if (pkg / MANIFEST_NAME).is_file():
        return pkg
    entries = [
        p for p in pkg.iterdir()
        if p.name not in ("__MACOSX", ".DS_Store")
    ]
    if len(entries) == 1 and entries[0].is_dir() and (entries[0] / MANIFEST_NAME).is_file():
        return entries[0]
    raise PluginError("插件包里找不到 manifest.json（应放在 zip 根目录或唯一顶层目录里）")


def _stage_manifest_bytes(data: bytes, pkg: Path, source_label: str) -> Path:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PluginError(f"插件清单不是 UTF-8 文本：{source_label}") from exc
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        raise PluginError("下载到的内容既不是 .zip 插件包，也不是合法的 JSON 插件清单") from exc
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / MANIFEST_NAME).write_text(text, encoding="utf-8")
    return pkg


def _stage_data(data: bytes, tmp: Path, source_label: str) -> Path:
    pkg = tmp / "pkg"
    if zipfile.is_zipfile(io.BytesIO(data)):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                _extract_zip(zf, pkg)
        except zipfile.BadZipFile as exc:
            raise PluginError("插件包不是合法的 zip 文件") from exc
        return _locate_root(pkg)
    if data.lstrip()[:1] in (b"{", b"\xef"):  # UTF-8 BOM 或 JSON 对象
        return _stage_manifest_bytes(data, pkg, source_label)
    # 再试一次直接按 JSON 解析，给出更明确的提示
    try:
        json.loads(data.decode("utf-8-sig"))
    except Exception:
        raise PluginError("下载到的内容既不是 .zip 插件包，也不是合法的 JSON 插件清单")
    return _stage_manifest_bytes(data, pkg, source_label)


def _check_no_symlinks(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_symlink():
            raise PluginError(f"插件目录里不能包含符号链接：{path.name}")


def normalize_index(url: str, raw) -> list[dict]:
    """把插件源索引 JSON 整理成插件条目列表。"""
    items_raw = raw.get("plugins") if isinstance(raw, dict) else raw
    if items_raw is None and isinstance(raw, dict):
        items_raw = raw.get("items")
    if not isinstance(items_raw, list):
        raise PluginError('插件源索引格式不对：应该是插件数组，或 {"plugins": [...]}')
    out: list[dict] = []
    base = url
    for idx, item in enumerate(items_raw, 1):
        if not isinstance(item, dict):
            raise PluginError(f"插件源索引第 {idx} 项格式不对：应该是 JSON 对象")
        pid = item.get("id")
        if not isinstance(pid, str) or not pid.strip():
            raise PluginError(f"插件源索引第 {idx} 项缺少插件 id")
        pid = pid.strip()
        if not ID_RE.match(pid):
            raise PluginError(f"插件源索引第 {idx} 项的插件 id 格式不对：{pid}")
        name = item.get("name")
        name = name.strip() if isinstance(name, str) and name.strip() else pid
        version = item.get("version")
        version = version.strip() if isinstance(version, str) else ""
        ptype = item.get("type")
        ptype = ptype.strip().lower() if isinstance(ptype, str) else ""
        ref = item.get("url") or item.get("source") or item.get("package") or ""
        ref = ref.strip() if isinstance(ref, str) else ""
        resolved_ref = ""
        if ref:
            parsed_ref = urllib.parse.urlsplit(ref)
            if parsed_ref.scheme in ("http", "https"):
                resolved_ref = ref
            else:
                resolved_ref = urllib.parse.urljoin(base, ref)
        perms = item.get("permissions")
        if not isinstance(perms, list):
            perms = []
        out.append(
            {
                "id": pid,
                "name": name,
                "version": version,
                "description": item.get("description") if isinstance(item.get("description"), str) else "",
                "type": ptype,
                "type_label": TYPE_LABELS.get(ptype, ptype or "插件"),
                "author": item.get("author") if isinstance(item.get("author"), str) else "",
                "homepage": item.get("homepage") if isinstance(item.get("homepage"), str) else "",
                "permissions": [str(p) for p in perms if str(p).strip()],
                "url": resolved_ref,
            }
        )
    return out


def fetch_source_index(url: str) -> list[dict]:
    clean = str(url or "").strip()
    parsed = urllib.parse.urlsplit(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PluginError("插件源地址要以 http:// 或 https:// 开头并包含主机名")
    data = _download_bytes(clean)
    try:
        raw = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PluginError(f"插件源返回的不是合法的 JSON：{clean}") from exc
    return normalize_index(clean, raw)


def _resolve_plugin_id(conn, plugin_id: str) -> str:
    """在已添加的插件源索引里按 id 找插件包地址。"""
    sources = db.list_plugin_sources(conn)
    if not sources:
        raise PluginError(
            "还没有添加插件源，没法按插件 id 安装；请直接填插件地址或本地插件包路径，或先添加插件源。"
        )
    errors: list[str] = []
    for source in sources:
        try:
            items = fetch_source_index(source["url"])
        except PluginError as exc:
            errors.append(f"{source['url']}：{exc}")
            continue
        for item in items:
            if item.get("id") == plugin_id and item.get("url"):
                return str(item["url"])
    detail = ("；部分插件源拉取失败：" + "；".join(errors)) if errors else ""
    raise PluginError(f"没有在任何插件源里找到插件 id：{plugin_id}{detail}")


def _prepare_package(source: str, tmp: Path, conn=None, *, _depth: int = 0) -> tuple[Path, str]:
    """把来源变成临时目录里的插件包目录，返回 (插件根目录, 来源说明)。"""
    text = str(source or "").strip()
    if not text:
        raise PluginError("请填写插件地址、本地插件包路径，或插件源里的插件 id")
    if "\x00" in text or len(text) > 4000:
        raise PluginError("插件来源不合法（太长或包含非法字符）")
    low = text.lower()
    if low.startswith("http://") or low.startswith("https://"):
        data = _download_bytes(text)
        return _stage_data(data, tmp, text), text
    if "://" in text or low.startswith(("file:", "ftp:")):
        raise PluginError("只支持 http:// / https:// 地址、本地目录或 zip 路径")

    local = Path(text).expanduser()
    if local.exists():
        display = str(local.resolve())
        if local.is_dir():
            dest = tmp / "pkg"
            try:
                shutil.copytree(local, dest, symlinks=True)
            except OSError as exc:
                raise PluginError(f"读取本地插件目录失败：{exc}") from exc
            _check_no_symlinks(dest)
            return _locate_root(dest), display
        if local.is_file():
            try:
                data = local.read_bytes()
            except OSError as exc:
                raise PluginError(f"读取本地插件文件失败：{exc}") from exc
            return _stage_data(data, tmp, display), display
        raise PluginError(f"本地路径既不是文件也不是目录：{text}")

    if ID_RE.match(text):
        if conn is None or _depth > 0:
            raise PluginError(f"找不到本地插件路径或插件包：{text}")
        target = _resolve_plugin_id(conn, text)
        return _prepare_package(target, tmp, conn, _depth=_depth + 1)
    raise PluginError(f"找不到本地插件目录或 zip 插件包：{text}")


def _load_manifest(root: Path) -> dict:
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise PluginError("插件包里找不到 manifest.json")
    try:
        raw_text = manifest_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginError("读不了插件清单 manifest.json（应该是 UTF-8 文本）") from exc
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise PluginError(f"插件清单 manifest.json 不是合法的 JSON（第 {exc.lineno} 行）") from exc
    manifest = validate_manifest(raw)
    if manifest["type"] == "tool":
        entry_path = root.joinpath(*manifest["entry"].split("/"))
        try:
            resolved = entry_path.resolve()
            resolved.relative_to(root.resolve())
        except (OSError, ValueError) as exc:
            raise PluginError("小工具插件的入口脚本路径不合法（试图跳出插件目录）") from exc
        if not resolved.is_file():
            raise PluginError(f"小工具插件缺少入口脚本：{manifest['entry']}")
    return manifest


# ---------- 对外视图 ----------

def public_plugin(row: dict | None) -> dict | None:
    if not row:
        return None
    manifest = row.get("manifest") if isinstance(row.get("manifest"), dict) else {}
    ptype = str(row.get("type") or manifest.get("type") or "")
    item = {
        "id": str(row.get("id") or manifest.get("id") or ""),
        "name": str(row.get("name") or manifest.get("name") or row.get("id") or ""),
        "version": str(row.get("version") or manifest.get("version") or ""),
        "type": ptype,
        "type_label": TYPE_LABELS.get(ptype, ptype),
        "description": str(row.get("description") or manifest.get("description") or ""),
        "author": str(manifest.get("author") or ""),
        "homepage": str(manifest.get("homepage") or ""),
        "permissions": list(manifest.get("permissions") or []),
        "enabled": bool(row.get("enabled", True)),
        "source": str(row.get("source") or ""),
        "mcp_server_id": str(row.get("mcp_server_id") or ""),
        "installed_at": int(row.get("installed_at") or 0),
    }
    for key in ("transport", "command", "args", "env", "url", "prompts", "entry", "inputs", "outputs"):
        if key in manifest:
            item[key] = manifest[key]
    return item


def list_plugins(conn) -> list[dict]:
    return [public_plugin(r) for r in db.list_plugins(conn)]


def inspect_source(conn, source: str) -> dict:
    """只读取并校验插件清单，不安装；给界面确认框用。"""
    with tempfile.TemporaryDirectory(prefix="ar_plugin_inspect_") as td:
        root, display = _prepare_package(source, Path(td), conn)
        manifest = _load_manifest(root)
    installed = db.get_plugin(conn, manifest["id"]) is not None
    preview = public_plugin(
        {
            "id": manifest["id"],
            "name": manifest["name"],
            "version": manifest["version"],
            "type": manifest["type"],
            "description": manifest["description"],
            "source": display,
            "manifest": manifest,
            "enabled": True,
            "mcp_server_id": "",
            "installed_at": 0,
        }
    )
    preview["source"] = display
    preview["installed"] = installed
    return preview


def _replace_plugin_dir_token(value, plugin_dir: Path):
    if isinstance(value, str):
        return value.replace("{plugin_dir}", str(plugin_dir)).replace(
            "{plugin_dir_posix}", plugin_dir.as_posix()
        )
    if isinstance(value, list):
        return [_replace_plugin_dir_token(v, plugin_dir) for v in value]
    if isinstance(value, dict):
        return {k: _replace_plugin_dir_token(v, plugin_dir) for k, v in value.items()}
    return value


def _unique_mcp_name(conn, manifest: dict) -> str:
    base = manifest["name"][:80]
    if db.get_mcp_server_by_name(conn, base) is None:
        return base
    alt = f"{base}（插件 {manifest['id']}）"
    if db.get_mcp_server_by_name(conn, alt) is None:
        return alt[:100]
    return f"{base}（插件 {manifest['id']} {uuid.uuid4().hex[:4]}）"[:100]


def install_plugin(conn, source: str, plugins_dir: Path | str) -> dict:
    """安装插件：校验清单、解压 / 复制到 plugins/<id>/、写 DB，MCP 类同步写 mcp_servers。"""
    root_dir = Path(plugins_dir).expanduser().resolve()
    root_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ar_plugin_install_") as td:
        pkg_root, display = _prepare_package(source, Path(td), conn)
        manifest = _load_manifest(pkg_root)
        pid = manifest["id"]
        if db.get_plugin(conn, pid) is not None:
            raise PluginError(
                f"插件已经安装过了：{manifest['name']}（id：{pid}），如需重装请先卸载。",
                status=409,
            )
        final_dir = root_dir / pid
        if final_dir.exists():
            # 目录在、DB 没记录：多半是上次残留，清掉再装
            try:
                shutil.rmtree(final_dir)
            except OSError as exc:
                raise PluginError(f"清理旧的插件目录失败：{exc}") from exc
        staging = root_dir / f".tmp-{pid}-{uuid.uuid4().hex[:8]}"
        try:
            shutil.copytree(pkg_root, staging, symlinks=True)
        except OSError as exc:
            raise PluginError(f"复制插件文件失败：{exc}") from exc
        try:
            staging.replace(final_dir)
        except OSError as exc:
            shutil.rmtree(staging, ignore_errors=True)
            raise PluginError(f"保存插件目录失败：{exc}") from exc

    mcp_server_id = ""
    try:
        if manifest["type"] == "mcp":
            server_name = _unique_mcp_name(conn, manifest)
            cmd = _replace_plugin_dir_token(manifest.get("command", ""), final_dir)
            args = _replace_plugin_dir_token(manifest.get("args", []), final_dir)
            env = _replace_plugin_dir_token(manifest.get("env", {}), final_dir)
            url = _replace_plugin_dir_token(manifest.get("url", ""), final_dir)
            mcp_server_id = db.create_mcp_server(
                conn,
                server_name,
                transport=manifest.get("transport", "stdio"),
                command=cmd,
                args=args,
                env=env,
                url=url,
                enabled=True,
                plugin_id=pid,
            )
        db.create_plugin(
            conn,
            pid,
            manifest["name"],
            manifest["version"],
            manifest["type"],
            manifest["description"],
            display,
            manifest,
            enabled=True,
            mcp_server_id=mcp_server_id,
        )
    except Exception as exc:
        # 回滚已写入的 MCP 服务器和目录
        if mcp_server_id:
            try:
                db.delete_mcp_server(conn, mcp_server_id)
            except Exception:
                pass
            mcp_client.invalidate_server(mcp_server_id)
        shutil.rmtree(final_dir, ignore_errors=True)
        if isinstance(exc, (PluginError, ValueError)):
            raise PluginError(str(exc)) from exc
        raise PluginError(f"保存插件记录失败：{type(exc).__name__}") from exc

    if mcp_server_id:
        mcp_client.invalidate_server(mcp_server_id)
    row = db.get_plugin(conn, pid)
    return public_plugin(row)


def set_plugin_enabled(conn, plugin_id: str, enabled: bool) -> dict | None:
    row = db.get_plugin(conn, plugin_id)
    if row is None:
        return None
    db.update_plugin_enabled(conn, plugin_id, enabled)
    linked = str(row.get("mcp_server_id") or "")
    if linked and db.get_mcp_server(conn, linked) is not None:
        db.update_mcp_server(conn, linked, enabled=enabled)
        mcp_client.invalidate_server(linked)
    return public_plugin(db.get_plugin(conn, plugin_id))


def uninstall_plugin(conn, plugin_id: str, plugins_dir: Path | str) -> bool:
    row = db.get_plugin(conn, plugin_id)
    if row is None:
        return False
    linked_ids: set[str] = set()
    if row.get("mcp_server_id"):
        linked_ids.add(str(row["mcp_server_id"]))
    for server in db.list_mcp_servers(conn):
        if str(server.get("plugin_id") or "") == plugin_id:
            linked_ids.add(str(server.get("id") or ""))
    for sid in linked_ids:
        if sid:
            db.delete_mcp_server(conn, sid)
            mcp_client.invalidate_server(sid)
    db.delete_plugin(conn, plugin_id)

    root_dir = (Path(plugins_dir)).resolve()
    target = (root_dir / plugin_id).resolve()
    try:
        target.relative_to(root_dir)
    except ValueError:
        return True
    if target == root_dir:
        return True
    if target.exists():
        try:
            shutil.rmtree(target)
        except OSError:
            pass
    return True


# ---------- 插件源 ----------

def source_catalog(conn, *, fetch: bool = True) -> dict:
    """返回已添加的插件源和（尽力拉取的）插件列表；拉不到给中文 error，不抛英文栈。"""
    sources = db.list_plugin_sources(conn)
    out_sources: list[dict] = []
    flat: list[dict] = []
    for source in sources:
        entry = {
            "id": source["id"],
            "url": source["url"],
            "created_at": source["created_at"],
            "plugins": [],
            "error": "",
        }
        if fetch:
            try:
                items = fetch_source_index(source["url"])
            except PluginError as exc:
                entry["error"] = "插件源拉取失败：" + exc.message
                items = []
            except Exception:
                entry["error"] = "插件源拉取失败：网络错误或返回内容不对"
                items = []
            entry["plugins"] = items
            for item in items:
                row = dict(item)
                row["source_id"] = source["id"]
                row["source_url"] = source["url"]
                flat.append(row)
        out_sources.append(entry)
    return {"sources": out_sources, "items": flat}


def add_source(conn, url: str) -> dict:
    clean = str(url or "").strip()
    if not clean:
        raise PluginError("请填写插件源地址（一个 JSON 索引 URL）")
    if len(clean) > 2000 or "\x00" in clean:
        raise PluginError("插件源地址不合法（太长或包含非法字符）")
    parsed = urllib.parse.urlsplit(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PluginError("插件源地址要以 http:// 或 https:// 开头并包含主机名")
    try:
        sid = db.create_plugin_source(conn, clean)
    except ValueError as exc:
        raise PluginError(str(exc)) from exc
    return db.get_plugin_source(conn, sid) or {"id": sid, "url": clean, "created_at": 0}


def delete_source(conn, source_id: str) -> bool:
    return db.delete_plugin_source(conn, source_id)

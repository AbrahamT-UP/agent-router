"""T5/T6 网页界面服务：用标准库 ThreadingHTTPServer 提供公开版界面与会话接口。

界面路由：
  GET /            返回 web/index.html
  GET /api/health  返回 {"ok": true, "version": ...}
  其他路径        从 src/agent_router/web/ 目录读静态文件（已防路径穿越）

T6 会话接口（全部 JSON，只监听本机 127.0.0.1）：
  GET    /api/sessions                       会话列表
  POST   /api/sessions                       新建会话
  PATCH  /api/sessions/<id>                  改名
  DELETE /api/sessions/<id>                  删除会话（连消息一起删）
  GET    /api/sessions/<id>/messages         取消息
  POST   /api/sessions/<id>/messages         发消息（存用户消息 + 占位回复）
  POST   /api/sessions/<id>/attachments      上传附件（base64 JSON，单文件上限 20MB）
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import __version__
from . import config as cfgmod
from . import db

WEB_DIR = Path(__file__).resolve().parent / "web"
HEALTH_PATH = "/api/health"

# 普通 JSON 请求体上限 1MB；附件接口按 base64 膨胀单独放宽
MAX_JSON_BODY = 1 * 1024 * 1024
# 单个附件原始字节上限：20MB
ATTACHMENT_MAX_BYTES = 20 * 1024 * 1024
# 超过这个大小的请求体不读直接拒绝，防止恶意超大 Content-Length 占满内存
MAX_DRAIN_BYTES = 64 * 1024 * 1024

# T9 接入真实模型前的占位回复
PLACEHOLDER_REPLY = "（占位回复：真正的 AI 自动回复将在后续版本接入模型后生成。）"

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SESSION_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})$")
_MESSAGES_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/messages$")
_ATTACHMENTS_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/attachments$")
_BAD_FILENAME_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"|?*]')

_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_logger = logging.getLogger(__name__)


def _content_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in _MIME_TYPES:
        return _MIME_TYPES[suffix]
    guessed, _encoding = mimetypes.guess_type(path.name)
    if not guessed:
        return "application/octet-stream"
    if guessed.startswith("text/"):
        return guessed + "; charset=utf-8"
    return guessed


def clean_attachment_name(name: str) -> str:
    """清洗附件文件名：拒绝路径穿越，替换非法字符，限制长度。"""
    if not isinstance(name, str):
        raise ValueError("文件名不合法")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("文件名不能为空")
    # 路径穿越最核心的防线：任何路径分隔符、单独的 . / .. 都直接拒绝
    if "/" in cleaned or "\\" in cleaned:
        raise ValueError("文件名不能包含路径分隔符")
    if cleaned in (".", ".."):
        raise ValueError("文件名不合法")
    cleaned = _BAD_FILENAME_CHARS.sub("_", cleaned).strip().rstrip(" .")
    if not cleaned or cleaned in (".", ".."):
        raise ValueError("文件名不合法")
    if len(cleaned) > 120:
        # 超长时尽量保留扩展名
        head, dot, ext = cleaned.rpartition(".")
        if dot and 0 < len(ext) <= 16:
            cleaned = head[: 120 - len(ext) - 1] + "." + ext
        else:
            cleaned = cleaned[:120]
    return cleaned


class UIRequestHandler(BaseHTTPRequestHandler):
    """处理界面静态资源、健康检查与会话接口。"""

    server_version = "AgentRouter/" + __version__

    # ---------- HTTP 方法分发 ----------

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._handle(send_body=True)

    def do_HEAD(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._handle(send_body=False)

    def do_POST(self) -> None:  # noqa: N802
        self._handle_mutation("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle_mutation("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle_mutation("DELETE")

    def _handle(self, send_body: bool) -> None:
        path = urlsplit(self.path).path

        if path == HEALTH_PATH:
            self._send_json({"ok": True, "version": __version__}, send_body=send_body)
            return

        if path.startswith("/api/"):
            if not self._host_allowed():
                self._api_error(403, "只允许本机访问", send_body=send_body)
                return
            if not send_body:
                self._api_error(405, "不支持 HEAD", send_body=send_body)
                return
            self._handle_api_get(path)
            return

        if not path.startswith("/"):
            self._send_text(400, "请求路径不合法", send_body=send_body)
            return

        rel = "index.html" if path == "/" else path[1:]
        self._serve_static(rel, send_body=send_body)

    def _host_allowed(self) -> bool:
        """防 DNS 重绑定：Host 头必须是本机地址。"""
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return False
        if host.startswith("["):
            hostname = host[1:].split("]", 1)[0]
        else:
            hostname = host.split(":", 1)[0]
        return hostname in ("127.0.0.1", "localhost")

    # ---------- 静态文件 ----------

    def _serve_static(self, rel: str, send_body: bool) -> None:
        try:
            decoded = unquote(rel, errors="strict")
        except UnicodeDecodeError:
            self._send_text(400, "路径编码不合法", send_body=send_body)
            return

        # 明确拒绝空字节、反斜杠、盘符冒号和 . / .. 路径段
        if "\x00" in decoded or "\\" in decoded or ":" in decoded:
            self._send_text(403, "禁止访问", send_body=send_body)
            return
        if any(part in ("..", ".") for part in decoded.split("/")):
            self._send_text(403, "禁止访问", send_body=send_body)
            return

        root = Path(self.server.web_root).resolve()  # type: ignore[attr-defined]
        candidate = (root / decoded).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            self._send_text(403, "禁止访问", send_body=send_body)
            return

        if candidate == root or not candidate.is_file():
            self._send_text(404, "页面不存在", send_body=send_body)
            return

        try:
            content = candidate.read_bytes()
        except OSError:
            self._send_text(404, "页面不存在", send_body=send_body)
            return

        self._send_bytes(
            200,
            _content_type(candidate),
            content,
            send_body=send_body,
            cache_control="no-cache",
        )

    # ---------- 会话接口 ----------

    def _connect(self):
        path = getattr(self.server, "db_path", None)
        conn = db.connect(path) if path else db.connect()
        return conn

    def _attachments_root(self) -> Path:
        configured = getattr(self.server, "attachments_dir", None)
        root = Path(configured) if configured else (cfgmod.app_dir() / "attachments")
        root.mkdir(parents=True, exist_ok=True)
        return root.resolve()

    def _attachment_body_limit(self) -> int:
        # JSON 里附件以 base64 传，大小约为原始字节的 4/3；额外留 64KB 给文件名等字段
        max_raw = int(getattr(self.server, "max_attachment_bytes", ATTACHMENT_MAX_BYTES))
        return (max_raw * 4 + 2) // 3 + 64 * 1024

    def _json_body_limit(self) -> int:
        return int(getattr(self.server, "max_json_body", MAX_JSON_BODY))

    def _handle_api_get(self, path: str) -> None:
        if path == "/api/sessions":
            conn = self._connect()
            try:
                sessions = db.list_sessions(conn)
            finally:
                conn.close()
            self._send_json({"sessions": sessions})
            return

        m = _MESSAGES_PATH_RE.match(path)
        if m:
            sid = m.group(1)
            conn = self._connect()
            try:
                session = db.get_session(conn, sid)
                if not session:
                    self._api_error(404, "会话不存在")
                    return
                messages = db.list_messages(conn, sid)
            finally:
                conn.close()
            self._send_json({"session": session, "messages": messages})
            return

        self._api_error(404, "接口不存在")

    def _handle_mutation(self, method: str) -> None:
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            self._api_error(404, "接口不存在")
            return
        if not self._host_allowed():
            self._api_error(403, "只允许本机访问")
            return

        if method == "POST" and path == "/api/sessions":
            self._create_session()
            return

        m = _MESSAGES_PATH_RE.match(path)
        if m and method == "POST":
            self._post_message(m.group(1))
            return

        m = _ATTACHMENTS_PATH_RE.match(path)
        if m and method == "POST":
            self._upload_attachment(m.group(1))
            return

        m = _SESSION_PATH_RE.match(path)
        if m:
            if method == "PATCH":
                self._rename_session(m.group(1))
                return
            if method == "DELETE":
                self._delete_session(m.group(1))
                return

        self._api_error(404, "接口不存在")

    def _create_session(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        title = data.get("title", "")
        if title is None:
            title = ""
        if not isinstance(title, str):
            self._api_error(400, "会话名必须是字符串")
            return
        title = title.strip()
        if len(title) > 200:
            self._api_error(400, "会话名太长")
            return

        conn = self._connect()
        try:
            sid = db.create_session(conn, title)
            session = db.get_session(conn, sid)
        finally:
            conn.close()
        self._send_json({"session": session}, status=201)

    def _rename_session(self, sid: str) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        title = data.get("title")
        if not isinstance(title, str):
            self._api_error(400, "会话名必须是字符串")
            return
        title = title.strip()
        if not title:
            self._api_error(400, "会话名不能为空")
            return
        if len(title) > 200:
            self._api_error(400, "会话名太长")
            return

        conn = self._connect()
        try:
            if not db.rename_session(conn, sid, title):
                self._api_error(404, "会话不存在")
                return
            session = db.get_session(conn, sid)
        finally:
            conn.close()
        self._send_json({"session": session})

    def _delete_session(self, sid: str) -> None:
        conn = self._connect()
        try:
            if not db.delete_session(conn, sid, hard=True):
                self._api_error(404, "会话不存在")
                return
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _post_message(self, sid: str) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return

        content = data.get("content", "")
        if content is None:
            content = ""
        if not isinstance(content, str):
            self._api_error(400, "消息内容必须是字符串")
            return
        content = content.strip()

        raw_atts = data.get("attachments", [])
        if raw_atts is None:
            raw_atts = []
        if not isinstance(raw_atts, list):
            self._api_error(400, "附件字段必须是数组")
            return
        if len(raw_atts) > 20:
            self._api_error(400, "一条消息最多 20 个附件")
            return
        attachments: list[dict] = []
        for item in raw_atts:
            if not isinstance(item, dict):
                self._api_error(400, "附件信息格式不对")
                return
            att_id = item.get("id", "")
            att_name = item.get("name", "")
            if not isinstance(att_id, str) or not isinstance(att_name, str):
                self._api_error(400, "附件信息格式不对")
                return
            try:
                safe_name = clean_attachment_name(att_name)
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                self._api_error(400, "附件信息格式不对")
                return
            attachments.append(
                {
                    "id": att_id[:64],
                    "name": safe_name,
                    "size": max(0, size),
                    "mime": str(item.get("mime") or ""),
                }
            )

        if not content and not attachments:
            self._api_error(400, "消息内容不能为空")
            return

        conn = self._connect()
        try:
            session = db.get_session(conn, sid)
            if not session:
                self._api_error(404, "会话不存在")
                return
            is_first = db.count_messages(conn, sid) == 0
            user_mid = db.add_message(conn, sid, "user", content, attachments=attachments)
            # 会话名跟着首条消息自动起：取首条消息前 20 字
            if is_first and not session["title"].strip():
                source = content if content else attachments[0]["name"]
                auto_title = " ".join(source.split())[:20].strip()
                if auto_title:
                    db.rename_session(conn, sid, auto_title)
            assistant_mid = db.add_message(
                conn, sid, "assistant", PLACEHOLDER_REPLY, meta={"placeholder": True}
            )
            new_ids = {user_mid, assistant_mid}
            messages = [m for m in db.list_messages(conn, sid) if m["id"] in new_ids]
            session = db.get_session(conn, sid)
        finally:
            conn.close()
        self._send_json({"messages": messages, "session": session}, status=201)

    def _upload_attachment(self, sid: str) -> None:
        conn = self._connect()
        try:
            if not db.get_session(conn, sid):
                # 先读掉请求体再回 404，避免客户端还在写数据时被断开
                body = self._read_body(self._attachment_body_limit())
                if body is None:
                    return
                self._api_error(404, "会话不存在")
                return
        finally:
            conn.close()

        data = self._read_json(self._attachment_body_limit())
        if data is None:
            return
        name = data.get("name", "")
        raw_b64 = data.get("data", "")
        if not isinstance(name, str) or not isinstance(raw_b64, str):
            self._api_error(400, "附件格式不对")
            return
        try:
            safe_name = clean_attachment_name(name)
        except ValueError as exc:
            self._api_error(400, str(exc))
            return

        # 兼容 data URL 前缀（前端用 FileReader.readAsDataURL 时会带上）
        if raw_b64.startswith("data:"):
            comma = raw_b64.find(",")
            if comma != -1:
                raw_b64 = raw_b64[comma + 1 :]
        raw_b64 = "".join(raw_b64.split())
        try:
            raw = base64.b64decode(raw_b64, validate=True)
        except (binascii.Error, ValueError):
            self._api_error(400, "附件内容不是合法的 base64")
            return

        max_raw = int(getattr(self.server, "max_attachment_bytes", ATTACHMENT_MAX_BYTES))
        if len(raw) > max_raw:
            self._api_error(413, "单个附件超过 20MB 上限")
            return

        att_id = db.new_id("a_")
        root = self._attachments_root()
        stored_name = f"{att_id}_{safe_name}"
        target = (root / stored_name).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            # 双保险：清洗后仍必须落在 attachments 目录内
            self._api_error(400, "文件名不合法")
            return
        try:
            with open(target, "xb") as fh:
                fh.write(raw)
        except OSError:
            self._api_error(500, "附件保存失败")
            return

        guessed, _encoding = mimetypes.guess_type(safe_name)
        attachment = {
            "id": att_id,
            "name": safe_name,
            "size": len(raw),
            "mime": guessed or "application/octet-stream",
            "created_at": db.now_ms(),
        }
        self._send_json({"attachment": attachment}, status=201)

    # ---------- 请求体读取与大小限制 ----------

    def _read_body(self, limit: int) -> bytes | None:
        if self.headers.get("Transfer-Encoding"):
            self._api_error(400, "不支持分块传输")
            return None
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self._api_error(411, "缺少 Content-Length")
            return None
        try:
            length = int(length_header)
        except (TypeError, ValueError):
            self._api_error(400, "Content-Length 不合法")
            return None
        if length < 0:
            self._api_error(400, "Content-Length 不合法")
            return None
        if length > MAX_DRAIN_BYTES:
            self.close_connection = True
            self._api_error(413, "请求体太大")
            return None
        if length > limit:
            # 把还在路上的数据读掉再回 413，客户端不会因写一半被断连而报错
            self._drain(length)
            self._api_error(413, "请求体超过大小上限")
            return None
        raw = self._read_exact(length)
        if raw is None:
            self._api_error(400, "请求体不完整")
            return None
        return raw

    def _read_exact(self, length: int) -> bytes | None:
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _drain(self, length: int) -> None:
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return
            remaining -= len(chunk)

    def _read_json(self, limit: int, allow_empty: bool = False) -> dict | None:
        length_header = self.headers.get("Content-Length")
        if allow_empty and (length_header is None or length_header.strip() == "0"):
            return {}
        body = self._read_body(limit)
        if body is None:
            return None
        if not body.strip():
            if allow_empty:
                return {}
            self._api_error(400, "请求体不能为空")
            return None
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._api_error(400, "JSON 格式不对")
            return None
        if not isinstance(data, dict):
            self._api_error(400, "请求体应该是 JSON 对象")
            return None
        return data

    # ---------- 响应 ----------

    def _api_error(self, status: int, message: str, send_body: bool = True) -> None:
        self._send_json({"error": message}, status=status, send_body=send_body)

    def _send_json(self, data: dict, status: int = 200, send_body: bool = True) -> None:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(
            status,
            "application/json; charset=utf-8",
            raw,
            send_body=send_body,
            cache_control="no-store",
        )

    def _send_text(self, status: int, message: str, send_body: bool = True) -> None:
        raw = (message + "\n").encode("utf-8")
        self._send_bytes(
            status,
            "text/plain; charset=utf-8",
            raw,
            send_body=send_body,
            cache_control="no-store",
        )

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        send_body: bool,
        cache_control: str,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if send_body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # 默认会每条请求往 stderr 打印一行；这里交给 logging，默认不刷屏
        _logger.debug("%s - %s", self.address_string(), format % args)


class UIServer(ThreadingHTTPServer):
    """自带界面静态目录和会话数据目录的 ThreadingHTTPServer。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler] = UIRequestHandler,
        web_root: Path | str = WEB_DIR,
        db_path: Path | str | None = None,
        attachments_dir: Path | str | None = None,
    ) -> None:
        root = Path(web_root)
        if not root.is_dir():
            raise OSError(f"界面文件目录不存在：{root}")
        self.web_root = root.resolve()
        self.db_path = Path(db_path) if db_path else None
        self.attachments_dir = Path(attachments_dir) if attachments_dir else None
        self.max_json_body = MAX_JSON_BODY
        self.max_attachment_bytes = ATTACHMENT_MAX_BYTES
        super().__init__(server_address, handler_cls)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8790,
    web_root: Path | str | None = None,
    db_path: Path | str | None = None,
    attachments_dir: Path | str | None = None,
) -> UIServer:
    """创建界面服务；port 传 0 时由系统随机分配端口（测试用）。"""
    # 安全要求：只监听本机回环地址
    if host != "127.0.0.1":
        raise ValueError(f"界面服务只允许监听 127.0.0.1，不能绑定：{host}")
    root = WEB_DIR if web_root is None else web_root
    return UIServer(
        (host, int(port)),
        UIRequestHandler,
        root,
        db_path=db_path,
        attachments_dir=attachments_dir,
    )

"""T5 网页界面服务：用标准库 ThreadingHTTPServer 提供公开版界面。

路由很少：
  GET /            返回 web/index.html
  GET /api/health  返回 {"ok": true, "version": ...}
  其他路径        从 src/agent_router/web/ 目录读静态文件（已防路径穿越）
"""

from __future__ import annotations

import json
import logging
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import __version__

WEB_DIR = Path(__file__).resolve().parent / "web"
HEALTH_PATH = "/api/health"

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


class UIRequestHandler(BaseHTTPRequestHandler):
    """处理界面静态资源与健康检查。"""

    server_version = "AgentRouter/" + __version__

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._handle(send_body=True)

    def do_HEAD(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._handle(send_body=False)

    def _handle(self, send_body: bool) -> None:
        path = urlsplit(self.path).path

        if path == HEALTH_PATH:
            self._send_json({"ok": True, "version": __version__}, send_body=send_body)
            return

        if not path.startswith("/"):
            self._send_text(400, "请求路径不合法", send_body=send_body)
            return

        rel = "index.html" if path == "/" else path[1:]
        self._serve_static(rel, send_body=send_body)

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
    """自带界面静态目录的 ThreadingHTTPServer。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler] = UIRequestHandler,
        web_root: Path | str = WEB_DIR,
    ) -> None:
        root = Path(web_root)
        if not root.is_dir():
            raise OSError(f"界面文件目录不存在：{root}")
        self.web_root = root.resolve()
        super().__init__(server_address, handler_cls)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8790,
    web_root: Path | str | None = None,
) -> UIServer:
    """创建界面服务；port 传 0 时由系统随机分配端口（测试用）。"""
    root = WEB_DIR if web_root is None else web_root
    return UIServer((host, int(port)), UIRequestHandler, root)

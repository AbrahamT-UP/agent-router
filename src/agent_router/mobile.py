"""T14a 手机接入：独立端口的迷你手机入口（默认关闭，线程级启停）。

设计要点：
- 主服务继续只听 127.0.0.1；手机入口另起一个 ThreadingHTTPServer，绑 0.0.0.0:8788（可配）
- 手机入口只有 /m（手机页，内联 CSS/JS）和 /api/m/*（手机专用接口），其他路径一律 404
- /api/m/* 除配对接口外必须带有效设备令牌，否则一律 401（中文）
- 配对码 6 位数字、5 分钟有效、用一次就废；配对成功令牌存 SQLite mobile_devices 表
- 手机页可看正在跑的任务、步数、最后一步（每秒轮询）、最近 10 条消息、回话、停止任务
- 手机回话写到会话里（role=user，meta 标明来自手机），复用现有起任务/回复流程
- 只用标准库，中文提示
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from . import config as cfgmod
from . import db, executor, qrcode_svg, voice

WEB_M_PATH = Path(__file__).resolve().parent / "web" / "m.html"
DEFAULT_MOBILE_PORT = 8788
PAIRING_TTL_MS = 5 * 60 * 1000  # 5 分钟
MAX_JSON_BODY = 256 * 1024
MAX_MESSAGE_CHARS = 10000

_logger = logging.getLogger(__name__)

_TASK_STOP_RE = re.compile(r"^/api/m/tasks/([A-Za-z0-9_-]{1,64})/stop$")


class MobileError(Exception):
    """手机接入相关错误（消息是中文）。"""


# ---------------------------------------------------------------------------
# 配对码
# ---------------------------------------------------------------------------


class PairingStore:
    """6 位数字配对码：5 分钟有效、一次有效；可注入时钟和生成函数方便测试。"""

    def __init__(self, ttl_ms: int = PAIRING_TTL_MS, code_fn=None, now_fn=None):
        self.ttl_ms = int(ttl_ms)
        self._code_fn = code_fn or (lambda: f"{secrets.randbelow(1000000):06d}")
        self._now_fn = now_fn or db.now_ms
        self._code = ""
        self._expires_at = 0
        self._lock = threading.Lock()

    def generate(self) -> str:
        code = str(self._code_fn())
        if not re.fullmatch(r"\d{6}", code):
            code = f"{secrets.randbelow(1000000):06d}"
        now = int(self._now_fn())
        with self._lock:
            self._code = code
            self._expires_at = now + self.ttl_ms
        return code

    def current(self) -> dict | None:
        now = int(self._now_fn())
        with self._lock:
            if not self._code:
                return None
            if now >= self._expires_at:
                self._code = ""
                self._expires_at = 0
                return None
            return {
                "code": self._code,
                "expires_at": self._expires_at,
                "ttl_seconds": self.ttl_ms // 1000,
            }

    def verify(self, code) -> bool:
        """校验配对码；对了就立刻作废（用一次就废），过期/错误/已用都返回 False。"""
        if not isinstance(code, str):
            return False
        candidate = code.strip()
        now = int(self._now_fn())
        with self._lock:
            if not self._code:
                return False
            if now >= self._expires_at:
                self._code = ""
                self._expires_at = 0
                return False
            if len(candidate) == len(self._code) and secrets.compare_digest(
                candidate, self._code
            ):
                self._code = ""
                self._expires_at = 0
                return True
            return False

    # 兼容别名
    validate = verify

    def clear(self) -> None:
        with self._lock:
            self._code = ""
            self._expires_at = 0


# ---------------------------------------------------------------------------
# 局域网地址
# ---------------------------------------------------------------------------


def lan_ipv4_addresses() -> list[str]:
    """取本机非回环 IPv4 地址（多网卡返回多个），纯标准库。"""
    env = (os.environ.get("AGENT_ROUTER_LAN_IPS") or "").strip()
    if env:
        out: list[str] = []
        for part in re.split(r"[,;\s]+", env):
            ip = part.strip()
            if ip and not ip.startswith("127.") and ip != "0.0.0.0" and "." in ip:
                if ip not in out:
                    out.append(ip)
        return out

    found: list[str] = []

    def add(ip) -> None:
        text = str(ip or "").strip()
        if not text or "." not in text or ":" in text:
            return
        if text.startswith("127.") or text == "0.0.0.0":
            return
        if text not in found:
            found.append(text)

    # 通过一次 UDP connect 探测默认路由出口地址（UDP connect 不发包）
    for target in (("8.8.8.8", 80), ("10.255.255.255", 1), ("172.16.0.1", 1)):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.2)
            sock.connect(target)
            add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    # 主机名解析 / 网卡名解析兜底
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            add(ip)
    except OSError:
        pass
    names = []
    try:
        names.append(socket.gethostname())
    except OSError:
        pass
    try:
        fqdn = socket.getfqdn()
        if fqdn:
            names.append(fqdn)
    except OSError:
        pass
    for name in names:
        try:
            for info in socket.getaddrinfo(name, None, socket.AF_INET):
                add(info[4][0])
        except OSError:
            continue
    return found


# ---------------------------------------------------------------------------
# 手机页数据
# ---------------------------------------------------------------------------


_ACTIVE_STATUSES = ("running", "queued", "needs_input")


def _public_device(row: dict) -> dict:
    return {
        "id": row.get("id") or "",
        "device_name": row.get("device_name") or "手机",
        "paired_at": row.get("paired_at") or 0,
        "last_seen": row.get("last_seen") or 0,
    }


def _elapsed_ms(task: dict, now: int) -> int:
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
            return max(0, now - int(started))
    except (TypeError, ValueError):
        pass
    return 0


def build_mobile_status(db_path, session_id: str | None = None) -> dict:
    """手机页轮询用：正在跑的任务（步数/最后一步）、选中会话最近 10 条消息。"""
    conn = db.connect(db_path)
    try:
        now = db.now_ms()
        all_tasks = db.list_tasks(conn)
        active: list[dict] = []
        for task in all_tasks:
            if task.get("status") not in _ACTIVE_STATUSES:
                continue
            steps = db.list_steps(conn, task["id"])
            last = steps[-1] if steps else None
            last_step = None
            if last:
                last_step = {
                    "action": last.get("action") or "",
                    "detail": last.get("detail") or "",
                    "summary": last.get("summary") or "",
                    "status": last.get("status") or "",
                    "ts": last.get("ts") or 0,
                }
            active.append(
                {
                    "id": task.get("id") or "",
                    "title": task.get("title") or task.get("prompt") or "未命名任务",
                    "status": task.get("status") or "",
                    "status_label": executor.status_label(task.get("status") or ""),
                    "session_id": task.get("session_id") or "",
                    "step_count": len(steps),
                    "last_step": last_step,
                    "elapsed_ms": _elapsed_ms(task, now),
                    "created_at": task.get("created_at") or 0,
                }
            )
        # 运行中的排前面
        active.sort(
            key=lambda t: (0 if t["status"] == "running" else 1, -(t["created_at"] or 0))
        )

        sessions = db.list_sessions(conn)
        session = None
        if session_id:
            found = db.get_session(conn, session_id)
            if found:
                session = found
        if session is None and active:
            for task in active:
                sid = task.get("session_id")
                if sid:
                    found = db.get_session(conn, sid)
                    if found:
                        session = found
                        break
        if session is None and sessions:
            session = db.get_session(conn, sessions[0]["id"])
        messages: list[dict] = []
        if session:
            messages = db.list_messages(conn, session["id"])[-10:]
            session = {
                "id": session["id"],
                "title": session.get("title") or "新会话",
                "updated_at": session.get("updated_at") or 0,
            }
        try:
            voice_level = voice.get_level()
        except Exception:
            voice_level = voice.DEFAULT_LEVEL
        voice_name = voice.level_name(voice_level)
        return {
            "ok": True,
            "tasks": active,
            "session": session,
            "messages": messages,
            "server_time": now,
            # T16：手机页读全局说话档位
            "voice_level": voice_level,
            "voice_name": voice_name,
            "voice": {
                "level": voice_level,
                "name": voice_name,
                "levels": voice.levels_info(),
            },
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 手机入口 HTTP 服务
# ---------------------------------------------------------------------------


class MobileRequestHandler(BaseHTTPRequestHandler):
    server_version = "AgentRouterMobile/" + __version__

    # ---------- 基础工具 ----------

    def _db_path(self):
        return Path(self.server.db_path)

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, data: dict) -> None:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", raw)

    def _error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _read_json(self) -> dict | None:
        if self.headers.get("Transfer-Encoding"):
            self._error(400, "不支持分块传输")
            return None
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self._error(411, "缺少 Content-Length")
            return None
        try:
            length = int(length_header)
        except (TypeError, ValueError):
            self._error(400, "Content-Length 不合法")
            return None
        if length < 0 or length > MAX_JSON_BODY:
            self._error(413 if length > MAX_JSON_BODY else 400, "请求体太大或长度不合法")
            return None
        raw = b""
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                self._error(400, "请求体不完整")
                return None
            raw += chunk
            remaining -= len(chunk)
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._error(400, "请求体不是合法的 JSON")
            return None
        if not isinstance(data, dict):
            self._error(400, "请求体应该是 JSON 对象")
            return None
        return data

    def _read_body_and_discard(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return
        if 0 < length <= MAX_JSON_BODY:
            remaining = length
            try:
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65536))
                    if not chunk:
                        return
                    remaining -= len(chunk)
            except OSError:
                return

    def _token(self) -> str:
        header = (self.headers.get("X-Mobile-Token") or "").strip()
        if header:
            return header
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        cookie_header = (self.headers.get("Cookie") or "").strip()
        if cookie_header:
            for part in cookie_header.split(";"):
                name, sep, value = part.strip().partition("=")
                if sep and name in ("token", "mobile_token", "agent_router_mobile"):
                    value = value.strip().strip('"')
                    if value:
                        return value
        query = parse_qs(urlsplit(self.path).query)
        return ((query.get("token") or [""])[0] or "").strip()

    def _authenticate(self) -> dict | None:
        """校验设备令牌；失败已经回了 401，返回 None。"""
        token = self._token()
        if not token:
            self._error(401, "缺少设备令牌，请先在手机上输入配对码完成配对")
            return None
        conn = db.connect(self._db_path())
        try:
            device = db.get_mobile_device_by_token(conn, token)
            if not device:
                self._error(401, "设备令牌无效或已被撤销，请重新配对")
                return None
            db.touch_mobile_device(conn, device["id"])
        finally:
            conn.close()
        return device

    # ---------- HTTP 方法 ----------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/m":
            self._serve_mobile_page()
            return
        if path == "/api/m/status":
            device = self._authenticate()
            if device is None:
                return
            query = parse_qs(parsed.query)
            sid = ((query.get("session_id") or [""])[0] or "").strip() or None
            if sid and (len(sid) > 64 or "\x00" in sid):
                self._error(400, "会话编号不合法")
                return
            try:
                payload = build_mobile_status(self._db_path(), sid)
            except Exception as exc:
                _logger.warning("手机页读取状态失败：%s", exc)
                self._error(500, "读取状态失败")
                return
            try:
                from . import notifications as notifmod

                notifmod.scan_and_notify(self._db_path())
            except Exception:
                pass
            payload["device"] = _public_device(device)
            self._send_json(200, payload)
            return
        self._error(404, "页面或接口不存在")

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path in ("/api/m/pair", "/api/m/pairing"):
            self._pair()
            return
        if path == "/api/m/message":
            device = self._authenticate()
            if device is None:
                self._read_body_and_discard()
                return
            self._post_message(device)
            return
        m = _TASK_STOP_RE.match(path)
        if m:
            device = self._authenticate()
            if device is None:
                self._read_body_and_discard()
                return
            self._stop_task(m.group(1))
            return
        self._error(404, "页面或接口不存在")

    def do_HEAD(self) -> None:  # noqa: N802
        self._error(404, "页面或接口不存在")

    def do_PUT(self) -> None:  # noqa: N802
        self._error(404, "页面或接口不存在")

    def do_DELETE(self) -> None:  # noqa: N802
        self._error(404, "页面或接口不存在")

    # ---------- 路由实现 ----------

    def _serve_mobile_page(self) -> None:
        try:
            html = WEB_M_PATH.read_bytes()
        except OSError:
            self._error(500, "手机页文件不存在")
            return
        self._send_bytes(200, "text/html; charset=utf-8", html)

    def _pair(self) -> None:
        data = self._read_json()
        if data is None:
            return
        code = data.get("code")
        if not isinstance(code, str) or not code.strip():
            self._error(400, "请输入 6 位配对码")
            return
        manager: MobileManager = self.server.manager  # type: ignore[attr-defined]
        if not manager.pairing.verify(code.strip()):
            self._error(400, "配对码不对、已过期或已经用过，请在电脑上重新生成配对码")
            return
        raw_name = data.get("device_name")
        if isinstance(raw_name, str) and raw_name.strip():
            name = re.sub(r"[\x00-\x1f\x7f]", "", raw_name).strip()[:60]
        else:
            ua = re.sub(r"[\x00-\x1f\x7f]", "", self.headers.get("User-Agent") or "").strip()
            name = ua[:60]
        if not name:
            name = "手机"
        conn = db.connect(self._db_path())
        try:
            device = db.create_mobile_device(conn, name)
        finally:
            conn.close()
        _logger.info("手机已配对：%s（%s）", name, device["id"])
        self._send_json(
            201,
            {
                "ok": True,
                "token": device["token"],
                "device": _public_device(device),
            },
        )

    def _post_message(self, device: dict) -> None:
        data = self._read_json()
        if data is None:
            return
        content = data.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            self._error(400, "消息内容必须是字符串")
            return
        content = content.strip()
        if not content:
            self._error(400, "消息内容不能为空")
            return
        if len(content) > MAX_MESSAGE_CHARS:
            self._error(400, "消息内容太长")
            return
        session_id = data.get("session_id")
        if session_id is not None:
            if not isinstance(session_id, str):
                self._error(400, "会话编号必须是字符串")
                return
            session_id = session_id.strip() or None
            if session_id and (len(session_id) > 64 or "\x00" in session_id):
                self._error(400, "会话编号不合法")
                return

        db_path = self._db_path()
        conn = db.connect(db_path)
        try:
            if session_id:
                if not db.get_session(conn, session_id):
                    self._error(404, "会话不存在")
                    return
            else:
                # 没指定会话：优先当前任务所在会话，否则最近会话，再没有就新建
                status = build_mobile_status(db_path)
                if status.get("session"):
                    session_id = status["session"]["id"]
                else:
                    session_id = db.create_session(conn, "")
        finally:
            conn.close()

        # 复用桌面聊天同一套流程：写消息 + 建任务 + 占位回复 + 后台起 CLI
        from . import web as webmod

        user_meta = {
            "from": "mobile",
            "source": "mobile",
            "who": "主人",
            "device_id": device.get("id") or "",
            "device_name": device.get("device_name") or "手机",
        }
        try:
            result = webmod.post_chat_message_flow(
                db_path,
                session_id,
                content,
                user_meta=user_meta,
            )
        except webmod.ChatFlowError as exc:
            self._error(exc.status, str(exc))
            return
        except Exception as exc:
            _logger.warning("手机回话失败：%s", exc)
            self._error(500, "发送失败，请稍后再试")
            return
        self._send_json(
            201,
            {
                "ok": True,
                "session": result["session"],
                "task": webmod.task_public(result["task"]),
                "messages": result["messages"],
            },
        )

    def _stop_task(self, task_id: str) -> None:
        db_path = self._db_path()
        conn = db.connect(db_path)
        try:
            task = db.get_task(conn, task_id)
        finally:
            conn.close()
        if not task:
            self._error(404, "任务不存在")
            return
        handle = executor.get_handle(task_id)
        if handle is None and task.get("status") not in ("queued", "running", "needs_input"):
            self._error(409, "任务已经结束，不用停止")
            return
        updated = executor.stop_task(task_id, db_path=db_path)
        if not updated:
            updated = task
        from . import web as webmod

        self._send_json(200, {"ok": True, "task": webmod.task_public(updated)})

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        _logger.debug("手机入口 %s - %s", self.address_string(), format % args)


class MobileHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, *, manager: "MobileManager", db_path):
        self.manager = manager
        self.db_path = Path(db_path)
        super().__init__(server_address, handler_cls)


# ---------------------------------------------------------------------------
# 线程级启停管理器（挂在主界面服务上）
# ---------------------------------------------------------------------------


class MobileManager:
    """管理手机入口的启停、配对码、局域网地址、已配对设备。"""

    def __init__(
        self,
        db_path=None,
        *,
        port: int | None = None,
        addresses_fn=None,
        binding_host: str = "0.0.0.0",
    ):
        self.db_path = Path(db_path) if db_path else None
        self._port_override = port
        self.addresses_fn = addresses_fn or lan_ipv4_addresses
        self.binding_host = binding_host
        self.pairing = PairingStore()
        self._server: MobileHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int | None = None
        self._lock = threading.RLock()

    def _db_path(self) -> Path:
        return self.db_path if self.db_path else db.default_db_path()

    def is_running(self) -> bool:
        with self._lock:
            return self._server is not None

    @property
    def enabled(self) -> bool:
        return self.is_running()

    def _desired_port(self, port: int | None = None) -> int:
        if port is not None:
            return int(port)
        if self._port_override is not None:
            return int(self._port_override)
        try:
            cfg = cfgmod.load_config()
            return int((cfg.get("mobile") or {}).get("port", DEFAULT_MOBILE_PORT))
        except Exception:
            return DEFAULT_MOBILE_PORT

    def start(self, port: int | None = None) -> dict:
        """启动手机入口（已有则直接返回状态），并生成新的 6 位配对码。"""
        with self._lock:
            if self._server is not None:
                return self.status()
            desired = self._desired_port(port)
            if not (0 <= desired <= 65535):
                raise MobileError(f"手机入口端口不对：{desired}（应该在 0~65535 之间）")
            candidates = [desired] if desired == 0 else [
                p for p in range(desired, min(65535, desired + 20) + 1)
            ]
            last_exc: Exception | None = None
            server = None
            chosen = None
            for candidate in candidates:
                try:
                    server = MobileHTTPServer(
                        (self.binding_host, candidate),
                        MobileRequestHandler,
                        manager=self,
                        db_path=self._db_path(),
                    )
                    chosen = server.server_address[1]
                    break
                except OSError as exc:
                    last_exc = exc
                    continue
            if server is None:
                raise MobileError(
                    f"手机入口启动失败（端口 {desired} 被占用或不可用）：{last_exc}"
                )
            self._server = server
            self.port = int(chosen)
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                name="mobile-http",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            self.pairing.generate()
            _logger.info("手机入口已开启，端口 %s", self.port)
            return self.status()

    def stop(self) -> dict:
        """关闭手机入口（线程级停止，不重启主进程），并清掉当前配对码。"""
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self.port = None
            self.pairing.clear()
        had_server = server is not None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
            _logger.info("手机入口已关闭")
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        if not had_server:
            # 本来就没开：不碰数据库（避免测试/关闭主服务时误建默认库）
            return {
                "ok": True,
                "enabled": False,
                "port": None,
                "addresses": [],
                "urls": [],
                "url": "",
                "pairing_code": "",
                "expires_at": 0,
                "ttl_seconds": self.pairing.ttl_ms // 1000,
                "pairing_expired": False,
                "qr_svg": "",
                "devices": [],
            }
        return self.status()

    def regenerate_pairing_code(self) -> dict:
        with self._lock:
            if self._server is None:
                raise MobileError("手机入口还没开启，请先点「允许手机接入」")
            self.pairing.generate()
        return self.status()

    def lan_addresses(self) -> list[str]:
        try:
            raw = self.addresses_fn() or []
        except Exception:
            raw = []
        out: list[str] = []
        for item in raw:
            ip = str(item or "").strip()
            if not ip or ip.startswith("127.") or ip == "0.0.0.0" or ":" in ip:
                continue
            if ip not in out:
                out.append(ip)
        if not out:
            out = ["127.0.0.1"]
        return out

    def public_devices(self) -> list[dict]:
        conn = db.connect(self._db_path())
        try:
            return [_public_device(r) for r in db.list_mobile_devices(conn)]
        finally:
            conn.close()

    def revoke_device(self, device_id: str) -> bool:
        conn = db.connect(self._db_path())
        try:
            return db.delete_mobile_device(conn, device_id)
        finally:
            conn.close()

    def status(self) -> dict:
        with self._lock:
            enabled = self._server is not None
            port = self.port
            pairing = self.pairing.current() if enabled else None
        addresses = self.lan_addresses() if enabled and port else []
        urls = [f"http://{ip}:{port}/m?pair=1" for ip in addresses] if enabled and port else []
        qr_svg = ""
        if urls:
            try:
                qr_svg, _ver = qrcode_svg.make_svg(urls[0])
            except Exception:
                qr_svg = ""
        devices = self.public_devices()
        return {
            "ok": True,
            "enabled": enabled,
            "port": port,
            "addresses": addresses,
            "urls": urls,
            "url": urls[0] if urls else "",
            "pairing_code": pairing["code"] if pairing else "",
            "expires_at": pairing["expires_at"] if pairing else 0,
            "ttl_seconds": self.pairing.ttl_ms // 1000,
            "pairing_expired": bool(enabled and pairing is None),
            "qr_svg": qr_svg,
            "devices": devices,
        }

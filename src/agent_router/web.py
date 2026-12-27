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

T7 任务执行接口：
  POST   /api/sessions/<id>/messages         发消息并真的起任务（cli 默认 claude，mode 默认只读）
  GET    /api/tasks                          任务总览（可 ?status= 过滤，含冲突提示）
  GET    /api/tasks/<id>                     任务状态、步骤与用量
  GET    /api/sessions/<id>/tasks            会话的任务列表
  POST   /api/tasks/<id>/stop                停止任务（排队的撤出队列，跑着的整组终止）
  POST   /api/tasks/<id>/retry               用同一任务文本重试（新任务 id）

T9 协调者接口：
  POST   /api/coordinator/run                一句话拆任务并派活（体 {"text","dir"}）
  GET    /api/coordinator?id=<group_id>      查进度、子任务与总结

T10 diff 审查接口：
  GET    /api/review?id=<task_id>            取任务的 files、diff、notes、commit_draft、followups
  POST   /api/review/note                    新建批注
  PATCH  /api/review/note?id=<note_id>       改批注（也接受 PUT）
  DELETE /api/review/note?id=<note_id>       删批注
  POST   /api/review/send                    把批注发回原 CLI 会话（或新开会话）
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
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from . import config as cfgmod
from . import coordinator, db, executor, review

WEB_DIR = Path(__file__).resolve().parent / "web"
HEALTH_PATH = "/api/health"

# 普通 JSON 请求体上限 1MB；附件接口按 base64 膨胀单独放宽
MAX_JSON_BODY = 1 * 1024 * 1024
# 单个附件原始字节上限：20MB
ATTACHMENT_MAX_BYTES = 20 * 1024 * 1024
# 超过这个大小的请求体不读直接拒绝，防止恶意超大 Content-Length 占满内存
MAX_DRAIN_BYTES = 64 * 1024 * 1024

# T9 接入真实模型前的占位回复（旧接口兼容保留）
PLACEHOLDER_REPLY = "（占位回复：真正的 AI 自动回复将在后续版本接入模型后生成。）"
# T7：任务运行期间会话里的临时 assistant 消息；任务结束后回填最终答复
TASK_PENDING_TEXT = "（任务进行中，完成后这里会显示最终答复。）"

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SESSION_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})$")
_MESSAGES_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/messages$")
_ATTACHMENTS_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/attachments$")
_SESSION_TASKS_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/tasks$")
_TASK_PATH_RE = re.compile(r"^/api/tasks/([A-Za-z0-9_-]{1,64})$")
_TASK_ACTION_PATH_RE = re.compile(r"^/api/tasks/([A-Za-z0-9_-]{1,64})/(stop|retry)$")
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


def short_task_id(task_id: str) -> str:
    """界面提示用的任务短 id。"""
    return (task_id or "")[:8]


def _changed_list(task: dict) -> list[str]:
    raw = task.get("changed_files")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (TypeError, ValueError):
            raw = []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = str(item or "").strip().replace("\\", "/")
        if text and text not in out:
            out.append(text)
    return out


def task_public(task: dict, session_title: str | None = None) -> dict:
    """给前端/接口用的任务视图：补上中文状态、模式文字、用时和冲突信息。"""
    d = dict(task)
    # 结构化 diff 只走 /api/review 返回，总览/任务详情里不重复塞大字段
    d.pop("diff_json", None)
    d.pop("diff_info", None)
    status = d.get("status") or ""
    d["status_label"] = executor.status_label(status)
    mode = d.get("mode") or executor.MODE_READONLY
    d["mode_label"] = executor.MODE_LABELS.get(mode, mode)
    d["short_id"] = short_task_id(d.get("id") or "")
    d["changed_files"] = _changed_list(d)

    tokens_in = int(d.get("tokens_in") or 0)
    tokens_out = int(d.get("tokens_out") or 0)
    d["tokens_total"] = tokens_in + tokens_out

    duration_ms = int(d.get("duration_ms") or 0)
    started = d.get("started_at")
    finished = d.get("finished_at")
    if duration_ms > 0:
        elapsed = duration_ms
    elif status == "running" and started:
        elapsed = max(0, db.now_ms() - int(started))
    elif started and finished:
        elapsed = max(0, int(finished) - int(started))
    else:
        elapsed = 0
    d["elapsed_ms"] = elapsed
    if session_title is not None:
        d["session_title"] = session_title
        d["session_name"] = session_title
    return d


# 已停止/已中断的任务不参与同文件冲突提示
_CONFLICT_IGNORED_STATUSES = {"cancelled", "interrupted"}


def annotate_conflicts(tasks: list[dict]) -> None:
    """总览里标出：两个未停止的任务改到同一相对路径。"""
    by_file: dict[str, list[dict]] = {}
    for task in tasks:
        if task.get("status") in _CONFLICT_IGNORED_STATUSES:
            continue
        for rel in _changed_list(task):
            by_file.setdefault(rel, []).append(task)

    conflicts: dict[str, list[dict]] = {t.get("id") or "": [] for t in tasks}
    for rel, owners in by_file.items():
        if len(owners) < 2:
            continue
        for task in owners:
            tid = task.get("id") or ""
            for other in owners:
                oid = other.get("id") or ""
                if oid == tid:
                    continue
                sid = short_task_id(oid)
                item = {
                    "task_id": oid,
                    "short_id": sid,
                    "file": rel,
                    "message": f"与任务 {sid} 冲突：{rel}",
                }
                bucket = conflicts.setdefault(tid, [])
                if item not in bucket:
                    bucket.append(item)
    for task in tasks:
        items = conflicts.get(task.get("id") or "", [])
        items.sort(key=lambda x: (x["file"], x["task_id"]))
        task["conflicts"] = items
        task["conflict_text"] = "；".join(x["message"] for x in items)


def _overview_tasks(conn, status_filter: str | None = None) -> list[dict]:
    """所有任务（带会话名、用时、token、冲突提示），可按状态过滤。"""
    all_tasks = db.list_tasks(conn)
    titles: dict[str, str] = {}
    for row in conn.execute("SELECT id, title FROM sessions"):
        titles[row["id"]] = row["title"] or ""
    public = [
        task_public(t, session_title=titles.get(t.get("session_id") or "", ""))
        for t in all_tasks
    ]
    annotate_conflicts(public)
    if status_filter:
        public = [t for t in public if t.get("status") == status_filter]
    return public


def _task_finished_text(task: dict) -> str:
    """任务结束后要写进会话的 assistant 正文。"""
    answer = (task.get("final_answer") or "").strip()
    if answer:
        return answer
    status = task.get("status") or ""
    error = (task.get("error") or "").strip()
    if status == "cancelled":
        return "任务已停止。"
    if status == "timeout":
        return "任务超时，已终止。" + (f"（{error}）" if error else "")
    if status == "failed":
        return "任务失败：" + (error or "未知错误")
    return "（任务没有返回答复）"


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

    def do_PUT(self) -> None:  # noqa: N802
        self._handle_mutation("PUT")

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

    def _db_path(self):
        path = getattr(self.server, "db_path", None)
        return Path(path) if path else db.default_db_path()

    def _connect(self):
        path = getattr(self.server, "db_path", None)
        conn = db.connect(path) if path else db.connect()
        return conn

    def _message_finalizer(self, message_id: str):
        """生成 on_finish 回调：任务结束时把最终答复回填到占位消息。"""
        def _finish(task: dict) -> None:
            if not message_id:
                return
            content = _task_finished_text(task)
            meta = {
                "task_id": task.get("id", ""),
                "status": task.get("status", ""),
                "pending": False,
                "cost_usd": task.get("cost_usd", 0),
                "num_turns": task.get("num_turns", 0),
            }
            conn = db.connect(self._db_path())
            try:
                db.update_message(
                    conn,
                    message_id,
                    content=content,
                    tokens_in=int(task.get("tokens_in") or 0),
                    tokens_out=int(task.get("tokens_out") or 0),
                    meta=meta,
                )
            finally:
                conn.close()
        return _finish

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

        if path == "/api/tasks":
            query = parse_qs(urlsplit(self.path).query)
            status_filter = ((query.get("status") or [""])[0] or "").strip() or None
            conn = self._connect()
            try:
                tasks = _overview_tasks(conn, status_filter=status_filter)
            finally:
                conn.close()
            self._send_json({"tasks": tasks})
            return

        if path == "/api/coordinator":
            query = parse_qs(urlsplit(self.path).query)
            group_id = ((query.get("id") or [""])[0] or "").strip()
            if not group_id:
                self._api_error(400, "缺少 id 参数")
                return
            if len(group_id) > 64 or "\x00" in group_id:
                self._api_error(400, "id 不合法")
                return
            group = coordinator.get_group(self._db_path(), group_id)
            if not group:
                self._api_error(404, "协调者任务不存在")
                return
            self._send_json(
                {
                    "ok": True,
                    "status": group["status_label"],
                    "tasks": group["tasks"],
                    "summary": group["summary"],
                }
            )
            return

        if path == "/api/review":
            query = parse_qs(urlsplit(self.path).query)
            tid = ((query.get("id") or [""])[0] or "").strip()
            if not tid:
                self._api_error(400, "缺少 id 参数")
                return
            if len(tid) > 64 or "\x00" in tid:
                self._api_error(400, "id 不合法")
                return
            model_fn = getattr(self.server, "review_model_fn", None)
            data = review.get_review(self._db_path(), tid, model_fn=model_fn)
            if data is None:
                self._api_error(404, "任务不存在")
                return
            self._send_json(
                {
                    "ok": True,
                    "task": task_public(data["task"]),
                    "kind": data["kind"],
                    "files": data["files"],
                    "diff": data["diff"],
                    "truncated": data["truncated"],
                    "diff_note": data["diff_note"],
                    "notes": data["notes"],
                    "commit_draft": data["commit_draft"],
                    "commit_draft_source": data["commit_draft_source"],
                    "followups": [task_public(t) for t in data["followups"]],
                }
            )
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

        m = _SESSION_TASKS_PATH_RE.match(path)
        if m:
            sid = m.group(1)
            conn = self._connect()
            try:
                if not db.get_session(conn, sid):
                    self._api_error(404, "会话不存在")
                    return
                tasks = [task_public(t) for t in db.list_tasks(conn, session_id=sid)]
            finally:
                conn.close()
            self._send_json({"tasks": tasks})
            return

        m = _TASK_PATH_RE.match(path)
        if m:
            tid = m.group(1)
            conn = self._connect()
            try:
                if not db.get_task(conn, tid):
                    self._api_error(404, "任务不存在")
                    return
                steps = db.list_steps(conn, tid)
                overview = _overview_tasks(conn)
                current = next((t for t in overview if t.get("id") == tid), None)
            finally:
                conn.close()
            self._send_json({"task": current or {}, "steps": steps})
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

        if method == "POST" and path == "/api/coordinator/run":
            self._run_coordinator()
            return

        if method == "POST" and path == "/api/review/note":
            self._create_review_note()
            return

        if path == "/api/review/note":
            if method in ("PATCH", "PUT"):
                self._update_review_note()
                return
            if method == "DELETE":
                self._delete_review_note()
                return

        if method == "POST" and path == "/api/review/send":
            self._send_review_notes()
            return

        m = _MESSAGES_PATH_RE.match(path)
        if m and method == "POST":
            self._post_message(m.group(1))
            return

        m = _ATTACHMENTS_PATH_RE.match(path)
        if m and method == "POST":
            self._upload_attachment(m.group(1))
            return

        m = _TASK_ACTION_PATH_RE.match(path)
        if m and method == "POST":
            tid, action = m.group(1), m.group(2)
            if action == "stop":
                self._stop_task(tid)
            else:
                self._retry_task(tid)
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

    def _run_coordinator(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        text = data.get("text")
        if not isinstance(text, str):
            self._api_error(400, "原话必须是字符串")
            return
        text = text.strip()
        if not text:
            self._api_error(400, "原话不能为空")
            return
        if len(text) > 10000:
            self._api_error(400, "原话太长")
            return
        dir_value = data.get("dir", "")
        if dir_value is None:
            dir_value = ""
        if not isinstance(dir_value, str):
            self._api_error(400, "目录必须是字符串")
            return
        dir_value = dir_value.strip()
        if len(dir_value) > 1000 or "\x00" in dir_value:
            self._api_error(400, "目录不合法")
            return

        # 测试可注入假模型 / 指定假 CLI；默认走真实模型和 claude
        model_fn = getattr(self.server, "coordinator_model_fn", None)
        cli = getattr(self.server, "coordinator_cli", None) or "claude"
        mode = getattr(self.server, "coordinator_mode", None) or "readonly"
        group_id = coordinator.start_run(
            text,
            dir_value,
            db_path=self._db_path(),
            cli=cli,
            mode=mode,
            model_fn=model_fn,
        )
        self._send_json({"ok": True, "group_id": group_id})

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

        # T7：cli 默认 claude，mode 默认只读（也接受「只读 / 完全放开」中文写法）
        cli = data.get("cli", "claude")
        if cli is None:
            cli = "claude"
        if not isinstance(cli, str):
            self._api_error(400, "cli 必须是字符串")
            return
        cli = cli.strip() or "claude"
        if len(cli) > 200 or "\x00" in cli:
            self._api_error(400, "cli 不合法")
            return
        try:
            mode = executor.normalize_mode(data.get("mode", "readonly"))
        except ValueError as exc:
            self._api_error(400, str(exc))
            return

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

        # T8：可选指定任务原目录；没给就用配置里的默认工作目录
        raw_workdir = data.get("workdir", data.get("base_dir", ""))
        if raw_workdir is None:
            raw_workdir = ""
        if not isinstance(raw_workdir, str):
            self._api_error(400, "工作目录必须是字符串")
            return
        raw_workdir = raw_workdir.strip()
        if len(raw_workdir) > 1000 or "\x00" in raw_workdir:
            self._api_error(400, "工作目录不合法")
            return
        base_dir = executor.resolve_base_dir(raw_workdir)

        prompt = content
        if not prompt and attachments:
            prompt = "请处理附件：" + "、".join(a["name"] for a in attachments)

        db_path = self._db_path()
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
            tid = db.create_task(
                conn,
                prompt,
                title=" ".join(prompt.split())[:40],
                session_id=sid,
                workdir=base_dir,
                base_dir=base_dir,
                cli=cli,
                meta={"from_message": user_mid},
                mode=mode,
            )
            assistant_mid = db.add_message(
                conn,
                sid,
                "assistant",
                TASK_PENDING_TEXT,
                meta={"placeholder": True, "pending": True, "task_id": tid},
            )
            db.update_task(conn, tid, assistant_message_id=assistant_mid)
            new_ids = {user_mid, assistant_mid}
            messages = [m for m in db.list_messages(conn, sid) if m["id"] in new_ids]
            session = db.get_session(conn, sid)
            task = db.get_task(conn, tid)
        finally:
            conn.close()

        # 后台线程真的把任务跑起来；完成后把最终答复回填到这条 assistant 消息
        executor.launch_task(
            db_path,
            tid,
            on_finish=self._message_finalizer(assistant_mid),
        )
        self._send_json(
            {"messages": messages, "session": session, "task": task_public(task)},
            status=201,
        )

    def _stop_task(self, tid: str) -> None:
        conn = self._connect()
        try:
            task = db.get_task(conn, tid)
        finally:
            conn.close()
        if not task:
            self._api_error(404, "任务不存在")
            return
        handle = executor.get_handle(tid)
        if handle is None and task.get("status") not in ("queued", "running"):
            self._api_error(409, "任务已经结束，不用停止")
            return
        updated = executor.stop_task(tid, db_path=self._db_path())
        if not updated:
            updated = task
        self._send_json({"ok": True, "task": task_public(updated)})

    def _retry_task(self, tid: str) -> None:
        conn = self._connect()
        try:
            old = db.get_task(conn, tid)
            if not old:
                self._api_error(404, "任务不存在")
                return
            if executor.get_handle(tid) is not None or tid in executor.queued_task_ids():
                self._api_error(409, "任务还在运行或排队，先停止再重试")
                return
            meta = dict(old.get("meta") or {})
            meta["retry_of"] = tid
            original_dir = old.get("base_dir") or old.get("workdir") or ""
            new_tid = db.create_task(
                conn,
                old.get("prompt") or "",
                title=old.get("title") or "",
                session_id=old.get("session_id"),
                workdir=original_dir,
                base_dir=original_dir,
                cli=old.get("cli") or "claude",
                model=old.get("model") or "",
                meta=meta,
                mode=old.get("mode") or executor.MODE_READONLY,
            )
            assistant_mid = ""
            sid = old.get("session_id")
            if sid and db.get_session(conn, sid):
                assistant_mid = db.add_message(
                    conn,
                    sid,
                    "assistant",
                    TASK_PENDING_TEXT,
                    meta={"placeholder": True, "pending": True, "task_id": new_tid},
                )
                db.update_task(conn, new_tid, assistant_message_id=assistant_mid)
            new_task = db.get_task(conn, new_tid)
        finally:
            conn.close()
        executor.launch_task(
            self._db_path(),
            new_tid,
            on_finish=self._message_finalizer(assistant_mid),
        )
        self._send_json({"task": task_public(new_task)}, status=201)

    # ---------- T10 diff 审查接口 ----------

    def _review_query_id(self) -> str | None:
        query = parse_qs(urlsplit(self.path).query)
        raw = ((query.get("id") or [""])[0] or "").strip()
        if not raw:
            self._api_error(400, "缺少 id 参数")
            return None
        if len(raw) > 64 or "\x00" in raw:
            self._api_error(400, "id 不合法")
            return None
        return raw

    def _create_review_note(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        task_id = data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            self._api_error(400, "缺少任务编号 task_id")
            return
        task_id = task_id.strip()
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return
        conn = self._connect()
        try:
            if not db.get_task(conn, task_id):
                self._api_error(404, "任务不存在")
                return
            try:
                fields = review.validate_note_fields(
                    file=data.get("file"),
                    line=data.get("line"),
                    side=data.get("side", "new"),
                    text=data.get("text"),
                    require_all=True,
                )
            except review.ReviewError as exc:
                self._api_error(400, str(exc))
                return
            nid = db.add_review_note(
                conn,
                task_id,
                fields["file"],
                fields["line"],
                fields["side"],
                fields["text"],
            )
            note = db.get_review_note(conn, nid)
        finally:
            conn.close()
        self._send_json({"ok": True, "note": review.note_public(note)}, status=201)

    def _update_review_note(self) -> None:
        note_id = self._review_query_id()
        if note_id is None:
            return
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        if not any(k in data for k in ("file", "line", "side", "text")):
            self._api_error(400, "没有要修改的批注字段")
            return
        conn = self._connect()
        try:
            existing = db.get_review_note(conn, note_id)
            if not existing:
                self._api_error(404, "批注不存在")
                return
            try:
                fields = review.validate_note_fields(
                    file=data.get("file") if "file" in data else None,
                    line=data.get("line") if "line" in data else None,
                    side=data.get("side") if "side" in data else None,
                    text=data.get("text") if "text" in data else None,
                    require_all=False,
                )
            except review.ReviewError as exc:
                self._api_error(400, str(exc))
                return
            db.update_review_note(conn, note_id, **fields)
            note = db.get_review_note(conn, note_id)
        finally:
            conn.close()
        self._send_json({"ok": True, "note": review.note_public(note)})

    def _delete_review_note(self) -> None:
        note_id = self._review_query_id()
        if note_id is None:
            return
        conn = self._connect()
        try:
            if not db.get_review_note(conn, note_id):
                self._api_error(404, "批注不存在")
                return
            db.delete_review_note(conn, note_id)
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _send_review_notes(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        task_id = data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            self._api_error(400, "缺少任务编号 task_id")
            return
        task_id = task_id.strip()
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return
        note_ids = data.get("note_ids")
        if note_ids is not None:
            if not isinstance(note_ids, list):
                self._api_error(400, "note_ids 必须是数组")
                return
            for nid in note_ids:
                if not isinstance(nid, str) or not nid.strip():
                    self._api_error(400, "批注编号必须是字符串")
                    return
        conn = self._connect()
        try:
            if not db.get_task(conn, task_id):
                self._api_error(404, "任务不存在")
                return
        finally:
            conn.close()
        try:
            result = review.send_review(
                self._db_path(),
                task_id,
                note_ids=note_ids,
            )
        except review.ReviewError as exc:
            message = str(exc)
            self._api_error(404 if message == "任务不存在" else 400, message)
            return
        self._send_json(
            {
                "ok": True,
                "task": task_public(result["task"]),
                "task_id": result["task_id"],
                "resumed": result["resumed"],
                "notice": result["notice"],
                "note_ids": result["note_ids"],
            },
            status=201,
        )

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

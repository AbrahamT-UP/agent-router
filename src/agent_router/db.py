"""SQLite 数据层：任务、消息、用量、原文回查、地图缓存。

- 数据库文件默认在 配置目录/agent-router.db（可用环境变量 AGENT_ROUTER_HOME 改）
- 建表走版本迁移（PRAGMA user_version），旧库升级不丢数据
- 只用标准库 sqlite3
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import config as cfgmod

# 同一进程里多条连接同时升级数据库时，只让一条先跑（可重入：connect() 里套着 init_db()）
_INIT_LOCK = threading.RLock()

TASK_STATUSES = (
    "queued", "running", "needs_input", "waiting_confirm", "done", "failed",
    "cancelled", "interrupted", "timeout",
)

MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS sessions (
            id          TEXT PRIMARY KEY,
            title       TEXT NOT NULL DEFAULT '',
            created_at  INTEGER NOT NULL,
            updated_at  INTEGER NOT NULL,
            deleted_at  INTEGER
        );

        CREATE TABLE IF NOT EXISTS messages (
            id          TEXT PRIMARY KEY,
            session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            role        TEXT NOT NULL,
            content     TEXT NOT NULL DEFAULT '',
            created_at  INTEGER NOT NULL,
            tokens_in   INTEGER NOT NULL DEFAULT 0,
            tokens_out  INTEGER NOT NULL DEFAULT 0,
            meta        TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at);

        CREATE TABLE IF NOT EXISTS tasks (
            id          TEXT PRIMARY KEY,
            session_id  TEXT REFERENCES sessions(id) ON DELETE SET NULL,
            title       TEXT NOT NULL DEFAULT '',
            prompt      TEXT NOT NULL DEFAULT '',
            status      TEXT NOT NULL DEFAULT 'queued',
            workdir     TEXT NOT NULL DEFAULT '',
            branch      TEXT NOT NULL DEFAULT '',
            cli         TEXT NOT NULL DEFAULT '',
            model       TEXT NOT NULL DEFAULT '',
            created_at  INTEGER NOT NULL,
            started_at  INTEGER,
            finished_at INTEGER,
            error       TEXT NOT NULL DEFAULT '',
            meta        TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(session_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);

        CREATE TABLE IF NOT EXISTS task_events (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id     TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            ts          INTEGER NOT NULL,
            kind        TEXT NOT NULL,
            data        TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_events_task ON task_events(task_id, id);

        CREATE TABLE IF NOT EXISTS usage (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id       TEXT REFERENCES tasks(id) ON DELETE SET NULL,
            ts            INTEGER NOT NULL,
            model         TEXT NOT NULL DEFAULT '',
            tokens_in     INTEGER NOT NULL DEFAULT 0,
            tokens_out    INTEGER NOT NULL DEFAULT 0,
            cached_tokens INTEGER NOT NULL DEFAULT 0,
            cost_fen      REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_usage_task ON usage(task_id);

        CREATE TABLE IF NOT EXISTS blobs (
            handle      TEXT PRIMARY KEY,
            task_id     TEXT REFERENCES tasks(id) ON DELETE SET NULL,
            created_at  INTEGER NOT NULL,
            label       TEXT NOT NULL DEFAULT '',
            orig_bytes  INTEGER NOT NULL DEFAULT 0,
            comp_bytes  INTEGER NOT NULL DEFAULT 0,
            orig_tokens INTEGER NOT NULL DEFAULT 0,
            comp_tokens INTEGER NOT NULL DEFAULT 0,
            content     TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS code_maps (
            project     TEXT PRIMARY KEY,
            built_at    INTEGER NOT NULL,
            file_hash   TEXT NOT NULL DEFAULT '',
            graph_json  TEXT NOT NULL DEFAULT '{}'
        );
        """,
    ),
    (
        2,
        """
        -- T6：消息增加附件字段（JSON 数组，记录上传附件的 id、文件名、大小等）
        ALTER TABLE messages ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]';
        """,
    ),
    (
        3,
        """
        -- T7：任务执行器需要的字段与步骤表
        ALTER TABLE tasks ADD COLUMN mode TEXT NOT NULL DEFAULT 'readonly';
        ALTER TABLE tasks ADD COLUMN final_answer TEXT NOT NULL DEFAULT '';
        ALTER TABLE tasks ADD COLUMN exit_code INTEGER;
        ALTER TABLE tasks ADD COLUMN duration_ms INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE tasks ADD COLUMN tokens_in INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE tasks ADD COLUMN tokens_out INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE tasks ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE tasks ADD COLUMN cost_usd REAL NOT NULL DEFAULT 0;
        ALTER TABLE tasks ADD COLUMN num_turns INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE tasks ADD COLUMN assistant_message_id TEXT NOT NULL DEFAULT '';

        CREATE TABLE IF NOT EXISTS steps (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id     TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            idx         INTEGER NOT NULL DEFAULT 0,
            kind        TEXT NOT NULL DEFAULT 'tool',
            tool        TEXT NOT NULL DEFAULT '',
            action      TEXT NOT NULL DEFAULT '',
            detail      TEXT NOT NULL DEFAULT '',
            summary     TEXT NOT NULL DEFAULT '',
            status      TEXT NOT NULL DEFAULT 'running',
            ts          INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_steps_task ON steps(task_id, idx, id);
        """,
    ),
    (
        4,
        """
        -- T8：多任务并行：原目录、改动文件列表（工作副本路径仍存 workdir）
        ALTER TABLE tasks ADD COLUMN base_dir TEXT NOT NULL DEFAULT '';
        ALTER TABLE tasks ADD COLUMN changed_files TEXT NOT NULL DEFAULT '[]';
        """,
    ),
    (
        5,
        """
        -- T9：协调者记录（一句话拆任务 → 多个子任务 → 汇总）
        CREATE TABLE IF NOT EXISTS coordinator_runs (
            group_id    TEXT PRIMARY KEY,
            text        TEXT NOT NULL DEFAULT '',
            task_ids    TEXT NOT NULL DEFAULT '[]',
            summary     TEXT NOT NULL DEFAULT '',
            created_at  INTEGER NOT NULL,
            status      TEXT NOT NULL DEFAULT 'running',
            used_model  INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_coordinator_created ON coordinator_runs(created_at);
        """,
    ),
    (
        6,
        """
        -- T10：diff 审查：任务类型/父子关系/结构化改动 + 行内批注表
        ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'task';
        ALTER TABLE tasks ADD COLUMN parent_id TEXT NOT NULL DEFAULT '';
        ALTER TABLE tasks ADD COLUMN diff_json TEXT NOT NULL DEFAULT '{}';

        CREATE TABLE IF NOT EXISTS review_notes (
            id          TEXT PRIMARY KEY,
            task_id     TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            file        TEXT NOT NULL DEFAULT '',
            line        INTEGER NOT NULL DEFAULT 0,
            side        TEXT NOT NULL DEFAULT 'new',
            text        TEXT NOT NULL DEFAULT '',
            created     INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_review_notes_task ON review_notes(task_id, created);
        """,
    ),
    (
        7,
        """
        -- T11 Git 集成：远程仓库配置（访问令牌只存 token_ref，真正的令牌在单独机密文件里）
        CREATE TABLE IF NOT EXISTS git_remotes (
            id             TEXT PRIMARY KEY,
            platform       TEXT NOT NULL DEFAULT '',
            base_url       TEXT NOT NULL DEFAULT '',
            owner          TEXT NOT NULL DEFAULT '',
            repo           TEXT NOT NULL DEFAULT '',
            token_ref      TEXT NOT NULL DEFAULT '',
            default_branch TEXT NOT NULL DEFAULT '',
            created_at     INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_git_remotes_created ON git_remotes(created_at);
        """,
    ),
    (
        8,
        """
        -- T14a 手机接入：已配对设备（令牌、设备名、配对时间、最后在线）
        CREATE TABLE IF NOT EXISTS mobile_devices (
            id          TEXT PRIMARY KEY,
            token       TEXT NOT NULL UNIQUE,
            device_name TEXT NOT NULL DEFAULT '',
            paired_at   INTEGER NOT NULL,
            last_seen   INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_mobile_devices_token ON mobile_devices(token);

        -- T14a 通知发送记录（含失败原因）与去重表（同一任务同一事件只发一次）
        CREATE TABLE IF NOT EXISTS notifications (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            ts          INTEGER NOT NULL,
            event       TEXT NOT NULL DEFAULT '',
            task_id     TEXT NOT NULL DEFAULT '',
            title       TEXT NOT NULL DEFAULT '',
            target_id   TEXT NOT NULL DEFAULT '',
            target_name TEXT NOT NULL DEFAULT '',
            kind        TEXT NOT NULL DEFAULT '',
            message     TEXT NOT NULL DEFAULT '',
            ok          INTEGER NOT NULL DEFAULT 0,
            attempts    INTEGER NOT NULL DEFAULT 0,
            error       TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_notifications_ts ON notifications(ts);

        CREATE TABLE IF NOT EXISTS notification_sent (
            task_id    TEXT NOT NULL,
            event      TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (task_id, event)
        );
        """,
    ),
    (
        9,
        """
        -- T14b SSH 与云主机：远程主机记录（密码/私钥只存机密文件，这里只存引用）、
        -- 远程命令运行记录，以及任务上的远程主机/远端目录字段
        ALTER TABLE tasks ADD COLUMN remote_host_id TEXT NOT NULL DEFAULT '';
        ALTER TABLE tasks ADD COLUMN remote_dir TEXT NOT NULL DEFAULT '';

        CREATE TABLE IF NOT EXISTS remote_hosts (
            id             TEXT PRIMARY KEY,
            name           TEXT NOT NULL DEFAULT '',
            address        TEXT NOT NULL DEFAULT '',
            port           INTEGER NOT NULL DEFAULT 22,
            username       TEXT NOT NULL DEFAULT '',
            auth_type      TEXT NOT NULL DEFAULT 'key',
            key_path       TEXT NOT NULL DEFAULT '',
            credential_ref TEXT NOT NULL DEFAULT '',
            note           TEXT NOT NULL DEFAULT '',
            created_at     INTEGER NOT NULL,
            updated_at     INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_remote_hosts_created ON remote_hosts(created_at);

        CREATE TABLE IF NOT EXISTS remote_runs (
            id          TEXT PRIMARY KEY,
            host_id     TEXT NOT NULL DEFAULT '',
            kind        TEXT NOT NULL DEFAULT 'run',
            remote_dir  TEXT NOT NULL DEFAULT '',
            cmd         TEXT NOT NULL DEFAULT '',
            status      TEXT NOT NULL DEFAULT 'done',
            steps_json  TEXT NOT NULL DEFAULT '[]',
            output      TEXT NOT NULL DEFAULT '',
            created_at  INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_remote_runs_created ON remote_runs(created_at);
        """,
    ),
    (
        10,
        """
        -- T15 省 token 引擎：压过的原文回查（单条原文最多 2MB，表里最多留最近 5000 条）
        CREATE TABLE IF NOT EXISTS compress_items (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id     TEXT NOT NULL DEFAULT '',
            kind        TEXT NOT NULL DEFAULT '',
            original    TEXT NOT NULL DEFAULT '',
            compressed  TEXT NOT NULL DEFAULT '',
            orig_chars  INTEGER NOT NULL DEFAULT 0,
            comp_chars  INTEGER NOT NULL DEFAULT 0,
            orig_tokens INTEGER NOT NULL DEFAULT 0,
            comp_tokens INTEGER NOT NULL DEFAULT 0,
            truncated   INTEGER NOT NULL DEFAULT 0,
            created_at  INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_compress_items_task ON compress_items(task_id, id);
        CREATE INDEX IF NOT EXISTS idx_compress_items_created ON compress_items(created_at);
        """,
    ),
    (
        11,
        """
        -- T18 自动化：定时/事件任务、运行历史、任务模板
        CREATE TABLE IF NOT EXISTS automation_jobs (
            id            TEXT PRIMARY KEY,
            name          TEXT NOT NULL DEFAULT '',
            project_dir   TEXT NOT NULL DEFAULT '',
            prompt        TEXT NOT NULL DEFAULT '',
            cli           TEXT NOT NULL DEFAULT 'claude',
            voice_level   TEXT NOT NULL DEFAULT 'normal',
            mode          TEXT NOT NULL DEFAULT 'readonly',
            trigger_type  TEXT NOT NULL DEFAULT 'schedule',
            event_type    TEXT NOT NULL DEFAULT '',
            rule          TEXT NOT NULL DEFAULT '',
            event_config  TEXT NOT NULL DEFAULT '{}',
            hook_token    TEXT NOT NULL DEFAULT '',
            use_memory    INTEGER NOT NULL DEFAULT 1,
            enabled       INTEGER NOT NULL DEFAULT 1,
            last_run_at   INTEGER,
            next_run_at   INTEGER,
            last_status   TEXT NOT NULL DEFAULT '',
            last_result   TEXT NOT NULL DEFAULT '',
            created_at    INTEGER NOT NULL,
            updated_at    INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_automation_jobs_enabled ON automation_jobs(enabled, trigger_type);

        CREATE TABLE IF NOT EXISTS automation_runs (
            id             TEXT PRIMARY KEY,
            job_id         TEXT NOT NULL REFERENCES automation_jobs(id) ON DELETE CASCADE,
            task_id        TEXT NOT NULL DEFAULT '',
            session_id     TEXT NOT NULL DEFAULT '',
            trigger        TEXT NOT NULL DEFAULT '',
            status         TEXT NOT NULL DEFAULT 'running',
            scheduled_for  INTEGER,
            event_key      TEXT NOT NULL DEFAULT '',
            result         TEXT NOT NULL DEFAULT '',
            error          TEXT NOT NULL DEFAULT '',
            started_at     INTEGER NOT NULL,
            finished_at    INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_automation_runs_job ON automation_runs(job_id, started_at DESC);
        CREATE INDEX IF NOT EXISTS idx_automation_runs_started ON automation_runs(started_at DESC);

        CREATE TABLE IF NOT EXISTS automation_templates (
            id           TEXT PRIMARY KEY,
            name         TEXT NOT NULL DEFAULT '',
            description  TEXT NOT NULL DEFAULT '',
            project_dir  TEXT NOT NULL DEFAULT '',
            prompt       TEXT NOT NULL DEFAULT '',
            cli          TEXT NOT NULL DEFAULT 'claude',
            voice_level  TEXT NOT NULL DEFAULT 'normal',
            mode         TEXT NOT NULL DEFAULT 'readonly',
            use_memory   INTEGER NOT NULL DEFAULT 1,
            enabled      INTEGER NOT NULL DEFAULT 1,
            run_count    INTEGER NOT NULL DEFAULT 0,
            created_at   INTEGER NOT NULL,
            updated_at   INTEGER NOT NULL
        );

        -- 预置 3 个中文模板（只在迁移时种一次，删掉后不会再自动加回来）
        INSERT OR IGNORE INTO automation_templates
            (id, name, description, project_dir, prompt, cli, voice_level, mode, use_memory, enabled, run_count, created_at, updated_at)
        VALUES
            ('tpl_todo', '逐步检查待办',
             '逐项检查项目里的待办事项，列出未完成项和下一步',
             '', '请逐步检查这个项目里的待办事项：先列出所有 TODO、FIXME 和未完成清单，再逐项说明当前状态和建议的下一步。',
             'claude', 'normal', 'readonly', 1, 1, 0, 0, 0),
            ('tpl_tests', '跑一遍测试并总结失败',
             '跑一遍项目测试，把失败用例和报错原因逐条总结出来',
             '', '请跑一遍项目的测试，把失败的用例和报错原因逐条总结出来，并给出修复建议。',
             'claude', 'normal', 'readonly', 1, 1, 0, 0, 0),
            ('tpl_changes', '整理今天改动说明',
             '整理今天的改动，按文件归类写中文说明',
             '', '请整理今天这个项目里的改动，按文件归类，用中文写一份简明的改动说明。',
             'claude', 'normal', 'readonly', 1, 1, 0, 0, 0);
        """,
    ),
    (
        12,
        """
        -- T30 多智能体：任务记录所属智能体 id（空表示老路径/未指定）
        ALTER TABLE tasks ADD COLUMN agent_id TEXT NOT NULL DEFAULT '';
        """,
    ),
    (
        13,
        """
        -- T32 群聊：会话类型（single/group）与群成员智能体 id 列表（JSON 数组）
        ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'single';
        ALTER TABLE sessions ADD COLUMN members TEXT NOT NULL DEFAULT '[]';
        """,
    ),
    (
        14,
        """
        -- T44 任务标注：任务总览里给每条任务写的简短备注（空字符串表示没标注）
        ALTER TABLE tasks ADD COLUMN note TEXT NOT NULL DEFAULT '';
        """,
    ),
    (
        15,
        """
        -- T48 MCP 服务器：stdio 子进程或 Streamable HTTP，args 存 JSON 数组，env 存 JSON 对象
        CREATE TABLE IF NOT EXISTS mcp_servers (
            id          TEXT PRIMARY KEY,
            name        TEXT NOT NULL UNIQUE,
            transport   TEXT NOT NULL DEFAULT 'stdio',
            command     TEXT NOT NULL DEFAULT '',
            args        TEXT NOT NULL DEFAULT '[]',
            env         TEXT NOT NULL DEFAULT '{}',
            url         TEXT NOT NULL DEFAULT '',
            enabled     INTEGER NOT NULL DEFAULT 1,
            created_at  INTEGER NOT NULL
        );
        """,
    ),
    (
        16,
        """
        -- T51 插件库：已安装插件、用户添加的插件源；MCP 服务器记下来源插件
        CREATE TABLE IF NOT EXISTS plugins (
            id             TEXT PRIMARY KEY,
            name           TEXT NOT NULL,
            version        TEXT NOT NULL,
            type           TEXT NOT NULL,
            description    TEXT NOT NULL DEFAULT '',
            source         TEXT NOT NULL DEFAULT '',
            manifest       TEXT NOT NULL DEFAULT '{}',
            enabled        INTEGER NOT NULL DEFAULT 1,
            mcp_server_id  TEXT NOT NULL DEFAULT '',
            installed_at   INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS plugin_sources (
            id          TEXT PRIMARY KEY,
            url         TEXT NOT NULL UNIQUE,
            created_at  INTEGER NOT NULL
        );
        ALTER TABLE mcp_servers ADD COLUMN plugin_id TEXT NOT NULL DEFAULT '';
        """,
    ),
]

# T15：压缩原文限制
COMPRESS_MAX_BYTES = 2 * 1024 * 1024
COMPRESS_MAX_ITEMS = 5000
COMPRESS_TRUNCATED_NOTE = "\n…（原文超过 2MB，已截断）…"


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:12]


def default_db_path() -> Path:
    return cfgmod.app_dir() / "agent-router.db"


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """打开数据库（不存在就建），每连接统一设置。"""
    p = Path(db_path) if db_path else default_db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # 设 WAL 也要拿写锁：别的线程正在升级库时这里会立刻报「database is locked」，
    # 所以跟升级放在同一把锁里，并且设不上也不致命（库已经是最新态时 WAL 早设过了）。
    with _INIT_LOCK:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass
        init_db(conn)
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def init_db(conn: sqlite3.Connection) -> None:
    """把库升到最新版本（可重复调用、多线程/多进程同时调用也安全）。"""
    with _INIT_LOCK:
        for ver, sql in MIGRATIONS:
            if ver <= schema_version(conn):
                continue
            # 用 BEGIN IMMEDIATE 抢写锁：别的线程/进程先升完的话，我们这里再读一次版本号就跳过，
            # 否则会两条连接同时 ADD COLUMN，报「duplicate column name」。
            script = "BEGIN IMMEDIATE;\n" + sql + f"\nPRAGMA user_version = {ver};\nCOMMIT;"
            try:
                conn.executescript(script)
            except sqlite3.OperationalError:
                try:
                    conn.rollback()
                except Exception:
                    pass
                if schema_version(conn) >= ver:
                    continue
                raise
        # T35：步骤完整输入/输出放附属表（按需自动补建，不改 user_version，老库升级也兼容）
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS step_io ("
                " step_id INTEGER PRIMARY KEY REFERENCES steps(id) ON DELETE CASCADE,"
                " input_text TEXT NOT NULL DEFAULT '',"
                " output_text TEXT NOT NULL DEFAULT ''"
                ")"
            )
            conn.commit()
        except sqlite3.OperationalError:
            try:
                conn.rollback()
            except Exception:
                pass


# ---------- 会话与消息 ----------

def _parse_session_row(row) -> dict:
    """把会话行整理成接口格式：members 解析成 list，kind 兜底 single。"""
    d = dict(row)
    raw_members = d.get("members")
    if isinstance(raw_members, str):
        try:
            members = json.loads(raw_members or "[]")
        except (TypeError, ValueError):
            members = []
    elif isinstance(raw_members, list):
        members = raw_members
    else:
        members = []
    d["members"] = [str(x) for x in members] if isinstance(members, list) else []
    kind = str(d.get("kind") or "single").strip() or "single"
    d["kind"] = kind
    return d


def create_session(
    conn: sqlite3.Connection,
    title: str = "",
    kind: str = "single",
    members: list[str] | None = None,
) -> str:
    sid = new_id("s_")
    ts = now_ms()
    group_kind = str(kind or "single").strip() or "single"
    member_list = [str(x) for x in (members or [])] if group_kind == "group" else []
    with conn:
        conn.execute(
            "INSERT INTO sessions(id, title, kind, members, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (
                sid,
                title,
                group_kind,
                json.dumps(member_list, ensure_ascii=False),
                ts,
                ts,
            ),
        )
    return sid


def get_session(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """取一个未删除的会话（带 kind 与 members 列表）。"""
    r = conn.execute(
        "SELECT id, title, kind, members, created_at, updated_at"
        " FROM sessions WHERE id=? AND deleted_at IS NULL",
        (session_id,),
    ).fetchone()
    return _parse_session_row(r) if r else None


def rename_session(conn: sqlite3.Connection, session_id: str, title: str) -> bool:
    """改会话名；返回是否真的改到了（会话不存在或已删除时为 False）。"""
    with conn:
        cur = conn.execute(
            "UPDATE sessions SET title=?, updated_at=? WHERE id=? AND deleted_at IS NULL",
            (title, now_ms(), session_id),
        )
    return cur.rowcount > 0


def delete_session(conn: sqlite3.Connection, session_id: str, hard: bool = False) -> bool:
    """默认软删除（兼容旧逻辑）；hard=True 时连消息一起彻底删掉。"""
    with conn:
        if hard:
            conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            cur = conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            return cur.rowcount > 0
        cur = conn.execute(
            "UPDATE sessions SET deleted_at=? WHERE id=? AND deleted_at IS NULL",
            (now_ms(), session_id),
        )
    return cur.rowcount > 0


def list_sessions(conn: sqlite3.Connection, include_deleted: bool = False) -> list[dict]:
    sql = (
        "SELECT id, title, kind, members, created_at, updated_at,"
        " (SELECT COUNT(*) FROM messages m WHERE m.session_id = sessions.id) AS message_count,"
        " (SELECT m.content FROM messages m WHERE m.session_id = sessions.id"
        "  ORDER BY m.created_at DESC, m.rowid DESC LIMIT 1) AS preview"
        " FROM sessions"
    )
    if not include_deleted:
        sql += " WHERE deleted_at IS NULL"
    sql += " ORDER BY updated_at DESC, created_at DESC"
    out = []
    for r in conn.execute(sql):
        d = _parse_session_row(r)
        if d.get("preview") is None:
            d["preview"] = ""
        out.append(d)
    return out


def count_messages(conn: sqlite3.Connection, session_id: str) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id=?", (session_id,)
        ).fetchone()[0]
    )


def add_message(
    conn: sqlite3.Connection,
    session_id: str,
    role: str,
    content: str,
    tokens_in: int = 0,
    tokens_out: int = 0,
    meta: dict | None = None,
    attachments: list[dict] | None = None,
) -> str:
    if role not in ("user", "assistant"):
        raise ValueError(f"消息角色不对：{role}")
    mid = new_id("m_")
    ts = now_ms()
    with conn:
        conn.execute(
            "INSERT INTO messages(id, session_id, role, content, created_at, tokens_in, tokens_out, meta, attachments)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (
                mid, session_id, role, content, ts, tokens_in, tokens_out,
                json.dumps(meta or {}, ensure_ascii=False),
                json.dumps(attachments or [], ensure_ascii=False),
            ),
        )
        conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (ts, session_id))
    return mid


def update_message(
    conn: sqlite3.Connection,
    message_id: str,
    *,
    content: str | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    meta: dict | None = None,
) -> bool:
    """更新一条消息（T7：任务完成后回填占位答复）。"""
    fields: dict = {}
    if content is not None:
        fields["content"] = content
    if tokens_in is not None:
        fields["tokens_in"] = int(tokens_in)
    if tokens_out is not None:
        fields["tokens_out"] = int(tokens_out)
    if meta is not None:
        fields["meta"] = json.dumps(meta, ensure_ascii=False)
    if not fields:
        return False
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        cur = conn.execute(f"UPDATE messages SET {cols} WHERE id=?", (*fields.values(), message_id))
    return cur.rowcount > 0


def list_messages(conn: sqlite3.Connection, session_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, role, content, attachments, created_at, tokens_in, tokens_out, meta FROM messages"
        " WHERE session_id=? ORDER BY created_at, rowid",
        (session_id,),
    )
    out = []
    for r in rows:
        d = dict(r)
        d["meta"] = json.loads(d["meta"] or "{}")
        try:
            atts = json.loads(d.get("attachments") or "[]")
        except (TypeError, ValueError):
            atts = []
        d["attachments"] = atts if isinstance(atts, list) else []
        out.append(d)
    return out


# ---------- 任务 ----------

def create_task(
    conn: sqlite3.Connection,
    prompt: str,
    title: str = "",
    session_id: str | None = None,
    workdir: str = "",
    cli: str = "",
    model: str = "",
    branch: str = "",
    meta: dict | None = None,
    mode: str = "readonly",
    base_dir: str | None = None,
    kind: str = "task",
    parent_id: str = "",
    remote_host_id: str = "",
    remote_dir: str = "",
    agent_id: str = "",
) -> str:
    tid = new_id("t_")
    ts = now_ms()
    # base_dir 存用户原目录；没单独给就沿用 workdir（兼容老调用）
    original_dir = workdir if base_dir is None else base_dir
    with conn:
        conn.execute(
            "INSERT INTO tasks(id, session_id, title, prompt, status, workdir, branch, cli, model, mode, created_at, meta, base_dir, changed_files, kind, parent_id, remote_host_id, remote_dir, agent_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                tid, session_id, title, prompt, "queued", workdir, branch, cli, model, mode,
                ts, json.dumps(meta or {}, ensure_ascii=False), original_dir, "[]",
                kind or "task", parent_id or "", remote_host_id or "", remote_dir or "",
                agent_id or "",
            ),
        )
    return tid


def update_task(conn: sqlite3.Connection, task_id: str, **fields) -> None:
    """改任务字段；只允许已知列，状态必须是允许的几种。"""
    allowed = {
        "title", "status", "workdir", "branch", "cli", "model",
        "started_at", "finished_at", "error", "meta", "session_id",
        "mode", "final_answer", "exit_code", "duration_ms",
        "tokens_in", "tokens_out", "cached_tokens", "cost_usd", "num_turns",
        "assistant_message_id", "base_dir", "changed_files",
        "kind", "parent_id", "diff_json",
        "remote_host_id", "remote_dir", "agent_id", "note",
    }
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"任务没有这些字段：{', '.join(sorted(bad))}")
    if "status" in fields and fields["status"] not in TASK_STATUSES:
        raise ValueError(f"状态不对：{fields['status']}")
    if "meta" in fields and not isinstance(fields["meta"], str):
        fields["meta"] = json.dumps(fields["meta"], ensure_ascii=False)
    if "changed_files" in fields and not isinstance(fields["changed_files"], str):
        fields["changed_files"] = json.dumps(
            list(fields["changed_files"] or []), ensure_ascii=False
        )
    if "diff_json" in fields and not isinstance(fields["diff_json"], str):
        fields["diff_json"] = json.dumps(
            dict(fields["diff_json"] or {}), ensure_ascii=False
        )
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        conn.execute(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))


def _parse_task_row(row) -> dict:
    d = dict(row)
    d["meta"] = json.loads(d["meta"] or "{}")
    raw_files = d.get("changed_files")
    if isinstance(raw_files, str):
        try:
            files = json.loads(raw_files or "[]")
        except (TypeError, ValueError):
            files = []
        d["changed_files"] = files if isinstance(files, list) else []
    elif raw_files is None:
        d["changed_files"] = []
    raw_diff = d.get("diff_json")
    if isinstance(raw_diff, str):
        try:
            parsed = json.loads(raw_diff or "{}")
        except (TypeError, ValueError):
            parsed = {}
        d["diff_info"] = parsed if isinstance(parsed, dict) else {}
    elif not isinstance(raw_diff, dict):
        d["diff_info"] = {}
    if d.get("kind") is None:
        d["kind"] = "task"
    if d.get("parent_id") is None:
        d["parent_id"] = ""
    if d.get("remote_host_id") is None:
        d["remote_host_id"] = ""
    if d.get("remote_dir") is None:
        d["remote_dir"] = ""
    if d.get("agent_id") is None:
        d["agent_id"] = ""
    if d.get("note") is None:
        d["note"] = ""
    return d


def delete_task(conn: sqlite3.Connection, task_id: str) -> bool:
    """删除任务记录，并把步骤、事件、批注等附属记录一起清掉。

    注意：只删数据库里的记录，不删工作区目录和用户文件（T44）。
    """
    with conn:
        row = conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return False
        # step_io 外键会跟着 steps 级联删，但这里显式清理，避免旧库没开外键时留孤儿行
        conn.execute(
            "DELETE FROM step_io WHERE step_id IN (SELECT id FROM steps WHERE task_id=?)",
            (task_id,),
        )
        conn.execute("DELETE FROM steps WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM task_events WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM review_notes WHERE task_id=?", (task_id,))
        # compress_items / notification_sent 的 task_id 没有外键约束，也要一起清理
        conn.execute("DELETE FROM compress_items WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM notification_sent WHERE task_id=?", (task_id,))
        cur = conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        return cur.rowcount > 0


def get_task(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        return None
    return _parse_task_row(row)


def list_tasks(conn: sqlite3.Connection, session_id: str | None = None, status: str | None = None) -> list[dict]:
    sql = "SELECT * FROM tasks"
    where, args = [], []
    if session_id:
        where.append("session_id=?")
        args.append(session_id)
    if status:
        where.append("status=?")
        args.append(status)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC"
    return [_parse_task_row(r) for r in conn.execute(sql, args)]


def add_task_event(conn: sqlite3.Connection, task_id: str, kind: str, data: dict | None = None) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO task_events(task_id, ts, kind, data) VALUES(?,?,?,?)",
            (task_id, now_ms(), kind, json.dumps(data or {}, ensure_ascii=False)),
        )
    return cur.lastrowid


def list_task_events(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, ts, kind, data FROM task_events WHERE task_id=? ORDER BY id", (task_id,)
    )
    return [{**dict(r), "data": json.loads(r["data"] or "{}")} for r in rows]


# ---------- 任务步骤（T7 执行器） ----------

def add_step(
    conn: sqlite3.Connection,
    task_id: str,
    action: str,
    detail: str = "",
    *,
    kind: str = "tool",
    tool: str = "",
    summary: str = "",
    status: str = "running",
    input_text: str = "",
    output_text: str = "",
) -> int:
    """给任务加一条步骤，返回自增编号。"""
    ts = now_ms()
    with conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(idx), -1) + 1 AS n FROM steps WHERE task_id=?",
            (task_id,),
        ).fetchone()
        idx = int(row["n"])
        cur = conn.execute(
            "INSERT INTO steps(task_id, idx, kind, tool, action, detail, summary, status, ts)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (task_id, idx, kind, tool, action, detail, summary, status, ts),
        )
        step_id = int(cur.lastrowid)
        if input_text or output_text:
            conn.execute(
                "INSERT INTO step_io(step_id, input_text, output_text) VALUES(?,?,?)"
                " ON CONFLICT(step_id) DO UPDATE SET"
                " input_text=excluded.input_text, output_text=excluded.output_text",
                (step_id, input_text, output_text),
            )
    return step_id


def update_step(
    conn: sqlite3.Connection,
    step_id: int,
    *,
    status: str | None = None,
    summary: str | None = None,
    input_text: str | None = None,
    output_text: str | None = None,
) -> None:
    fields: dict = {}
    if status is not None:
        fields["status"] = status
    if summary is not None:
        fields["summary"] = summary
    if not fields and input_text is None and output_text is None:
        return
    with conn:
        if fields:
            cols = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE steps SET {cols} WHERE id=?", (*fields.values(), step_id))
        if input_text is not None or output_text is not None:
            conn.execute(
                "INSERT INTO step_io(step_id, input_text, output_text) VALUES(?,?,?)"
                " ON CONFLICT(step_id) DO UPDATE SET"
                " input_text=CASE WHEN ? THEN excluded.input_text ELSE step_io.input_text END,"
                " output_text=CASE WHEN ? THEN excluded.output_text ELSE step_io.output_text END",
                (
                    step_id,
                    input_text or "",
                    output_text or "",
                    1 if input_text is not None else 0,
                    1 if output_text is not None else 0,
                ),
            )


def list_steps(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, task_id, idx, kind, tool, action, detail, summary, status, ts,"
        " COALESCE((SELECT io.input_text FROM step_io io WHERE io.step_id = steps.id), '') AS input_text,"
        " COALESCE((SELECT io.output_text FROM step_io io WHERE io.step_id = steps.id), '') AS output_text"
        " FROM steps WHERE task_id=? ORDER BY idx, id",
        (task_id,),
    )
    return [dict(r) for r in rows]


# ---------- 用量 ----------

def add_usage(
    conn: sqlite3.Connection,
    task_id: str | None,
    model: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cached_tokens: int = 0,
    cost_fen: float = 0,
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO usage(task_id, ts, model, tokens_in, tokens_out, cached_tokens, cost_fen)"
            " VALUES(?,?,?,?,?,?,?)",
            (task_id, now_ms(), model, tokens_in, tokens_out, cached_tokens, cost_fen),
        )


def usage_summary(conn: sqlite3.Connection, task_id: str | None = None) -> dict:
    sql = "SELECT COALESCE(SUM(tokens_in),0) ti, COALESCE(SUM(tokens_out),0) to_, COALESCE(SUM(cached_tokens),0) ct, COALESCE(SUM(cost_fen),0) cf FROM usage"
    args: tuple = ()
    if task_id:
        sql += " WHERE task_id=?"
        args = (task_id,)
    r = conn.execute(sql, args).fetchone()
    return {"tokens_in": r["ti"], "tokens_out": r["to_"], "cached_tokens": r["ct"], "cost_fen": r["cf"]}


# ---------- T35 会话详细信息统计 ----------

def _json_dict(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        val = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return val if isinstance(val, dict) else {}


def session_stats(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """汇总一个会话的长度、token、对话数量、工具调用和代码改动。

    拿不到实测数据的指标返回 None（不把缺数据编成 0）。
    """
    session = get_session(conn, session_id)
    if not session:
        return None
    is_group = session.get("kind") == "group"

    # 对话长度：全部消息数、用户轮数、正文总字数
    msg_row = conn.execute(
        "SELECT COUNT(*) AS n,"
        " COALESCE(SUM(CASE WHEN role='user' THEN 1 ELSE 0 END),0) AS rounds,"
        " COALESCE(SUM(LENGTH(COALESCE(content,''))),0) AS chars,"
        " COALESCE(SUM(tokens_in),0) AS ti,"
        " COALESCE(SUM(tokens_out),0) AS to_"
        " FROM messages WHERE session_id=?",
        (session_id,),
    ).fetchone()
    length = {
        "messages": int(msg_row["n"] or 0),
        "rounds": int(msg_row["rounds"] or 0),
        "chars": int(msg_row["chars"] or 0),
    }

    # 本会话的任务（token、diff_json、agent_id 都在任务上）
    task_rows = list(
        conn.execute(
            "SELECT id, agent_id, tokens_in, tokens_out, cached_tokens, meta, diff_json"
            " FROM tasks WHERE session_id=? ORDER BY created_at, rowid",
            (session_id,),
        )
    )
    # token 用量：有实测 usage 才汇总，否则整项为 None
    ti = to = ct = 0
    has_usage = False
    for r in task_rows:
        t_in = int(r["tokens_in"] or 0)
        t_out = int(r["tokens_out"] or 0)
        t_cache = int(r["cached_tokens"] or 0)
        ti += t_in
        to += t_out
        ct += t_cache
        meta = _json_dict(r["meta"])
        if meta.get("usage_recorded") is True or t_in or t_out or t_cache:
            has_usage = True
    if not task_rows:
        # 老会话没有任务记录时，只能用消息上的 token 字段兜底
        m_ti = int(msg_row["ti"] or 0)
        m_to = int(msg_row["to_"] or 0)
        if m_ti or m_to:
            has_usage = True
            ti, to, ct = m_ti, m_to, 0
    tokens = (
        {"input": ti, "output": to, "cache": ct, "total": ti + to + ct}
        if has_usage
        else {"input": None, "output": None, "cache": None, "total": None}
    )

    # 对话数量：全部未删会话数；单聊再算同智能体会话数（群聊为 null）
    all_sessions = int(
        conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE deleted_at IS NULL"
        ).fetchone()[0]
    )
    agent_sessions = None
    if not is_group:
        agent_id = ""
        for r in reversed(task_rows):
            aid = str(r["agent_id"] or "").strip()
            if aid:
                agent_id = aid
                break
        if agent_id:
            agent_sessions = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT t.session_id) FROM tasks t"
                    " JOIN sessions s ON s.id = t.session_id"
                    " WHERE s.deleted_at IS NULL AND s.kind='single'"
                    " AND t.agent_id = ? AND t.session_id IS NOT NULL",
                    (agent_id,),
                ).fetchone()[0]
            )
    conversations = {"all_sessions": all_sessions, "agent_sessions": agent_sessions}

    # 工具调用明细：各任务步骤的工具名（文字步骤不算工具）
    tool_counts: dict[str, int] = {}
    if task_rows:
        step_rows = conn.execute(
            "SELECT st.tool AS tool, st.kind AS kind FROM steps st"
            " JOIN tasks t ON t.id = st.task_id"
            " WHERE t.session_id=?",
            (session_id,),
        ).fetchall()
        for r in step_rows:
            tool = str(r["tool"] or "").strip()
            kind = str(r["kind"] or "").strip()
            if not tool:
                if kind == "text":
                    continue
                tool = "步骤"
            tool_counts[tool] = tool_counts.get(tool, 0) + 1
    tools = [
        {"name": name, "count": count}
        for name, count in sorted(tool_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    total_calls = sum(tool_counts.values())

    # 代码改动：从任务的 diff_json 累计新增/删除行数与涉及文件数
    added = removed = 0
    changed_paths: set[str] = set()
    has_diff_data = False
    for r in task_rows:
        info = _json_dict(r["diff_json"])
        files = info.get("files")
        if not isinstance(files, list):
            continue
        has_diff_data = True
        for i, f in enumerate(files):
            if not isinstance(f, dict):
                continue
            try:
                added += int(f.get("added") or 0)
            except (TypeError, ValueError):
                pass
            try:
                removed += int(f.get("deleted") or f.get("removed") or 0)
            except (TypeError, ValueError):
                pass
            path = str(f.get("path") or "").strip()
            changed_paths.add(path or f"#{i}")
    code = (
        {"added": added, "removed": removed, "files": len(changed_paths)}
        if has_diff_data
        else {"added": None, "removed": None, "files": None}
    )

    return {
        "ok": True,
        "session_id": session_id,
        "length": length,
        "tokens": tokens,
        "conversations": conversations,
        "tools": tools,
        "total_calls": total_calls,
        "code": code,
    }


# ---------- 原文回查（J 省 token 引擎用） ----------

def save_blob(
    conn: sqlite3.Connection,
    content: str,
    label: str = "",
    task_id: str | None = None,
    orig_tokens: int = 0,
    comp_tokens: int = 0,
    comp_bytes: int = 0,
) -> str:
    handle = new_id("ccr_")
    with conn:
        conn.execute(
            "INSERT INTO blobs(handle, task_id, created_at, label, orig_bytes, comp_bytes, orig_tokens, comp_tokens, content)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (handle, task_id, now_ms(), label, len(content.encode("utf-8")), comp_bytes,
             orig_tokens, comp_tokens, content),
        )
    return handle


def get_blob(conn: sqlite3.Connection, handle: str) -> str | None:
    r = conn.execute("SELECT content FROM blobs WHERE handle=?", (handle,)).fetchone()
    return r["content"] if r else None


def blob_stats(conn: sqlite3.Connection, task_id: str | None = None) -> dict:
    sql = "SELECT COUNT(*) n, COALESCE(SUM(orig_tokens),0) ot, COALESCE(SUM(comp_tokens),0) ct FROM blobs"
    args: tuple = ()
    if task_id:
        sql += " WHERE task_id=?"
        args = (task_id,)
    r = conn.execute(sql, args).fetchone()
    return {"blobs": r["n"], "orig_tokens": r["ot"], "comp_tokens": r["ct"]}


# ---------- 代码地图缓存（K 用） ----------

def save_code_map(conn: sqlite3.Connection, project: str, file_hash: str, graph: dict) -> None:
    with conn:
        conn.execute(
            "INSERT INTO code_maps(project, built_at, file_hash, graph_json) VALUES(?,?,?,?)"
            " ON CONFLICT(project) DO UPDATE SET built_at=excluded.built_at, file_hash=excluded.file_hash, graph_json=excluded.graph_json",
            (project, now_ms(), file_hash, json.dumps(graph, ensure_ascii=False)),
        )


def get_code_map(conn: sqlite3.Connection, project: str) -> dict | None:
    r = conn.execute("SELECT * FROM code_maps WHERE project=?", (project,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["graph"] = json.loads(d.pop("graph_json") or "{}")
    return d


# ---------- 协调者记录（T9） ----------

def create_coordinator(
    conn: sqlite3.Connection,
    text: str,
    *,
    status: str = "running",
    task_ids: list[str] | None = None,
    summary: str = "",
    used_model: bool = False,
) -> str:
    """新建一条协调者记录，返回 group_id。"""
    gid = new_id("g_")
    with conn:
        conn.execute(
            "INSERT INTO coordinator_runs(group_id, text, task_ids, summary, created_at, status, used_model)"
            " VALUES(?,?,?,?,?,?,?)",
            (
                gid,
                text,
                json.dumps(list(task_ids or []), ensure_ascii=False),
                summary,
                now_ms(),
                status,
                1 if used_model else 0,
            ),
        )
    return gid


def _parse_coordinator_row(row) -> dict:
    d = dict(row)
    try:
        ids = json.loads(d.get("task_ids") or "[]")
    except (TypeError, ValueError):
        ids = []
    d["task_ids"] = [str(x) for x in ids] if isinstance(ids, list) else []
    d["used_model"] = bool(d.get("used_model"))
    return d


def get_coordinator(conn: sqlite3.Connection, group_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM coordinator_runs WHERE group_id=?", (group_id,)
    ).fetchone()
    return _parse_coordinator_row(row) if row else None


def update_coordinator(conn: sqlite3.Connection, group_id: str, **fields) -> bool:
    """改协调者记录；只允许已知列。"""
    allowed = {"text", "task_ids", "summary", "status", "used_model"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"协调者记录没有这些字段：{', '.join(sorted(bad))}")
    if "task_ids" in fields and not isinstance(fields["task_ids"], str):
        fields["task_ids"] = json.dumps(list(fields["task_ids"] or []), ensure_ascii=False)
    if "used_model" in fields:
        fields["used_model"] = 1 if fields["used_model"] else 0
    if not fields:
        return False
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        cur = conn.execute(
            f"UPDATE coordinator_runs SET {cols} WHERE group_id=?",
            (*fields.values(), group_id),
        )
    return cur.rowcount > 0


# ---------- 行内批注（T10） ----------

def add_review_note(
    conn: sqlite3.Connection,
    task_id: str,
    file: str,
    line: int,
    side: str,
    text: str,
) -> str:
    """给任务某文件的某一行加一条批注，返回批注 id。"""
    nid = new_id("n_")
    with conn:
        conn.execute(
            "INSERT INTO review_notes(id, task_id, file, line, side, text, created)"
            " VALUES(?,?,?,?,?,?,?)",
            (nid, task_id, file, int(line), side, text, now_ms()),
        )
    return nid


def get_review_note(conn: sqlite3.Connection, note_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, task_id, file, line, side, text, created FROM review_notes WHERE id=?",
        (note_id,),
    ).fetchone()
    return dict(row) if row else None


def update_review_note(
    conn: sqlite3.Connection,
    note_id: str,
    *,
    file: str | None = None,
    line: int | None = None,
    side: str | None = None,
    text: str | None = None,
) -> bool:
    """改一条批注（只改传进来的字段），返回是否改到了。"""
    fields: dict = {}
    if file is not None:
        fields["file"] = file
    if line is not None:
        fields["line"] = int(line)
    if side is not None:
        fields["side"] = side
    if text is not None:
        fields["text"] = text
    if not fields:
        return False
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        cur = conn.execute(
            f"UPDATE review_notes SET {cols} WHERE id=?", (*fields.values(), note_id)
        )
    return cur.rowcount > 0


def delete_review_note(conn: sqlite3.Connection, note_id: str) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM review_notes WHERE id=?", (note_id,))
    return cur.rowcount > 0


def list_review_notes(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, task_id, file, line, side, text, created FROM review_notes"
        " WHERE task_id=? ORDER BY created, rowid",
        (task_id,),
    )
    return [dict(r) for r in rows]


def list_followups(conn: sqlite3.Connection, parent_id: str) -> list[dict]:
    """查某个任务的批注跟进任务（parent_id 指向它），新的在前。"""
    rows = conn.execute(
        "SELECT * FROM tasks WHERE parent_id=? ORDER BY created_at DESC, rowid DESC",
        (parent_id,),
    )
    return [_parse_task_row(r) for r in rows]


# ---------- Git 远程仓库（T11） ----------

def create_git_remote(
    conn: sqlite3.Connection,
    platform: str,
    base_url: str,
    owner: str,
    repo: str,
    *,
    token_ref: str = "",
    default_branch: str = "",
    remote_id: str | None = None,
) -> str:
    """新增一个 Git 远程仓库配置，返回 id（令牌本体绝不进这里）。"""
    rid = remote_id or new_id("r_")
    with conn:
        conn.execute(
            "INSERT INTO git_remotes(id, platform, base_url, owner, repo, token_ref, default_branch, created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (
                rid,
                platform,
                base_url,
                owner,
                repo,
                token_ref,
                default_branch,
                now_ms(),
            ),
        )
    return rid


def get_git_remote(conn: sqlite3.Connection, remote_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM git_remotes WHERE id=?", (remote_id,)).fetchone()
    return dict(row) if row else None


def list_git_remotes(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM git_remotes ORDER BY created_at DESC, rowid DESC"
    )
    return [dict(r) for r in rows]


def update_git_remote(conn: sqlite3.Connection, remote_id: str, **fields) -> bool:
    """修改 Git 远程仓库配置；只允许已知列，返回是否改到了。"""
    allowed = {"platform", "base_url", "owner", "repo", "token_ref", "default_branch"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"Git 远程仓库没有这些字段：{', '.join(sorted(bad))}")
    if not fields:
        return False
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        cur = conn.execute(
            f"UPDATE git_remotes SET {cols} WHERE id=?",
            (*fields.values(), remote_id),
        )
    return cur.rowcount > 0


def delete_git_remote(conn: sqlite3.Connection, remote_id: str) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM git_remotes WHERE id=?", (remote_id,))
    return cur.rowcount > 0


# ---------- 手机接入设备（T14a） ----------

def create_mobile_device(
    conn: sqlite3.Connection,
    device_name: str = "",
    *,
    device_id: str | None = None,
    token: str | None = None,
    paired_at: int | None = None,
) -> dict:
    """新增一台已配对手机，返回含 token 的设备字典（token 只在配对时返回）。"""
    did = device_id or new_id("d_")
    tok = token or secrets.token_urlsafe(32)
    ts = paired_at if paired_at is not None else now_ms()
    with conn:
        conn.execute(
            "INSERT INTO mobile_devices(id, token, device_name, paired_at, last_seen)"
            " VALUES(?,?,?,?,?)",
            (did, tok, (device_name or "").strip()[:80], ts, ts),
        )
    return {
        "id": did,
        "token": tok,
        "device_name": (device_name or "").strip()[:80],
        "paired_at": ts,
        "last_seen": ts,
    }


def get_mobile_device(conn: sqlite3.Connection, device_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM mobile_devices WHERE id=?", (device_id,)).fetchone()
    return dict(row) if row else None


def get_mobile_device_by_token(conn: sqlite3.Connection, token: str) -> dict | None:
    if not token:
        return None
    row = conn.execute("SELECT * FROM mobile_devices WHERE token=?", (token,)).fetchone()
    return dict(row) if row else None


def list_mobile_devices(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM mobile_devices ORDER BY paired_at DESC, rowid DESC"
    )
    return [dict(r) for r in rows]


def touch_mobile_device(conn: sqlite3.Connection, device_id: str, ts: int | None = None) -> bool:
    with conn:
        cur = conn.execute(
            "UPDATE mobile_devices SET last_seen=? WHERE id=?",
            (ts if ts is not None else now_ms(), device_id),
        )
    return cur.rowcount > 0


def delete_mobile_device(conn: sqlite3.Connection, device_id: str) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM mobile_devices WHERE id=?", (device_id,))
    return cur.rowcount > 0


def delete_mobile_device_by_token(conn: sqlite3.Connection, token: str) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM mobile_devices WHERE token=?", (token,))
    return cur.rowcount > 0


# ---------- 通知记录（T14a） ----------

def add_notification_record(
    conn: sqlite3.Connection,
    *,
    event: str,
    task_id: str = "",
    title: str = "",
    target_id: str = "",
    target_name: str = "",
    kind: str = "",
    message: str = "",
    ok: bool = False,
    attempts: int = 0,
    error: str = "",
    ts: int | None = None,
) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO notifications(ts, event, task_id, title, target_id, target_name,"
            " kind, message, ok, attempts, error) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                ts if ts is not None else now_ms(),
                event,
                task_id,
                title,
                target_id,
                target_name,
                kind,
                message,
                1 if ok else 0,
                int(attempts),
                error,
            ),
        )
    return int(cur.lastrowid)


def list_notification_records(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    """最近的通知发送记录（新的在前）。"""
    lim = max(1, min(int(limit), 200))
    rows = conn.execute(
        "SELECT id, ts, event, task_id, title, target_id, target_name, kind, message,"
        " ok, attempts, error FROM notifications ORDER BY ts DESC, id DESC LIMIT ?",
        (lim,),
    )
    out = []
    for r in rows:
        d = dict(r)
        d["ok"] = bool(d.get("ok"))
        out.append(d)
    return out


def claim_notification_event(
    conn: sqlite3.Connection, task_id: str, event: str, ts: int | None = None
) -> bool:
    """认领「某任务某事件」的发送资格；已认领过返回 False（防重复通知）。"""
    if not task_id or not event:
        return True
    try:
        with conn:
            conn.execute(
                "INSERT INTO notification_sent(task_id, event, created_at) VALUES(?,?,?)",
                (task_id, event, ts if ts is not None else now_ms()),
            )
    except sqlite3.IntegrityError:
        return False
    return True


def has_notification_event(conn: sqlite3.Connection, task_id: str, event: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM notification_sent WHERE task_id=? AND event=?", (task_id, event)
    ).fetchone()
    return row is not None


# ---------- 远程主机（T14b） ----------

def create_remote_host(
    conn: sqlite3.Connection,
    name: str,
    address: str,
    *,
    port: int = 22,
    username: str = "root",
    auth_type: str = "key",
    key_path: str = "",
    credential_ref: str = "",
    note: str = "",
    host_id: str | None = None,
) -> str:
    """新增一台远程主机（密码/私钥本体绝不进这里，只存 credential_ref）。"""
    hid = host_id or new_id("h_")
    ts = now_ms()
    with conn:
        conn.execute(
            "INSERT INTO remote_hosts(id, name, address, port, username, auth_type,"
            " key_path, credential_ref, note, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                hid,
                name,
                address,
                int(port),
                username,
                auth_type,
                key_path,
                credential_ref,
                note,
                ts,
                ts,
            ),
        )
    return hid


def get_remote_host(conn: sqlite3.Connection, host_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM remote_hosts WHERE id=?", (host_id,)).fetchone()
    return dict(row) if row else None


def list_remote_hosts(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM remote_hosts ORDER BY created_at DESC, rowid DESC"
    )
    return [dict(r) for r in rows]


def update_remote_host(conn: sqlite3.Connection, host_id: str, **fields) -> bool:
    """修改远程主机记录；只允许已知列，返回是否改到了。"""
    allowed = {
        "name", "address", "port", "username", "auth_type",
        "key_path", "credential_ref", "note", "updated_at",
    }
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"远程主机没有这些字段：{', '.join(sorted(bad))}")
    if "port" in fields:
        fields["port"] = int(fields["port"])
    fields.setdefault("updated_at", now_ms())
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        cur = conn.execute(
            f"UPDATE remote_hosts SET {cols} WHERE id=?", (*fields.values(), host_id)
        )
    return cur.rowcount > 0


def delete_remote_host(conn: sqlite3.Connection, host_id: str) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM remote_hosts WHERE id=?", (host_id,))
    return cur.rowcount > 0


# ---------- 远程命令运行记录（T14b） ----------

def create_remote_run(
    conn: sqlite3.Connection,
    host_id: str,
    *,
    kind: str = "run",
    remote_dir: str = "",
    cmd: str = "",
    status: str = "done",
    steps: list[dict] | None = None,
    output: str = "",
    run_id: str | None = None,
) -> str:
    rid = run_id or new_id("rr_")
    with conn:
        conn.execute(
            "INSERT INTO remote_runs(id, host_id, kind, remote_dir, cmd, status,"
            " steps_json, output, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                rid,
                host_id,
                kind,
                remote_dir,
                cmd,
                status,
                json.dumps(list(steps or []), ensure_ascii=False),
                output,
                now_ms(),
            ),
        )
    return rid


def _parse_remote_run_row(row) -> dict:
    d = dict(row)
    try:
        steps = json.loads(d.get("steps_json") or "[]")
    except (TypeError, ValueError):
        steps = []
    d["steps"] = steps if isinstance(steps, list) else []
    d.pop("steps_json", None)
    return d


def get_remote_run(conn: sqlite3.Connection, run_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM remote_runs WHERE id=?", (run_id,)).fetchone()
    return _parse_remote_run_row(row) if row else None


def list_remote_runs(
    conn: sqlite3.Connection, host_id: str | None = None, limit: int = 20
) -> list[dict]:
    lim = max(1, min(int(limit), 200))
    if host_id:
        rows = conn.execute(
            "SELECT * FROM remote_runs WHERE host_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (host_id, lim),
        )
    else:
        rows = conn.execute(
            "SELECT * FROM remote_runs ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (lim,),
        )
    return [_parse_remote_run_row(r) for r in rows]


# ---------- T15 省 token 引擎：原文回查与统计 ----------

def _truncate_compress_original(original: str) -> tuple[str, bool]:
    """超过 2MB 的原文按 UTF-8 字节截断并注明；返回 (存库文本, 是否截断)。"""
    if original is None:
        return "", False
    raw = original.encode("utf-8", errors="replace")
    if len(raw) <= COMPRESS_MAX_BYTES:
        return original, False
    note = COMPRESS_TRUNCATED_NOTE
    budget = max(0, COMPRESS_MAX_BYTES - len(note.encode("utf-8")))
    kept = raw[:budget].decode("utf-8", errors="ignore")
    return kept + note, True


def save_compress_item(
    conn: sqlite3.Connection,
    task_id: str = "",
    kind: str = "",
    original: str = "",
    compressed: str = "",
    orig_chars: int | None = None,
    comp_chars: int | None = None,
    orig_tokens: int = 0,
    comp_tokens: int = 0,
) -> int:
    """存一条压缩原文；超出限制会自动截断，并只保留最近 5000 条。"""
    original_text = "" if original is None else str(original)
    compressed_text = "" if compressed is None else str(compressed)
    stored, truncated = _truncate_compress_original(original_text)
    oc = len(original_text) if orig_chars is None else int(orig_chars)
    cc = len(compressed_text) if comp_chars is None else int(comp_chars)
    ts = now_ms()
    with conn:
        cur = conn.execute(
            "INSERT INTO compress_items"
            "(task_id, kind, original, compressed, orig_chars, comp_chars,"
            " orig_tokens, comp_tokens, truncated, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                str(task_id or ""),
                str(kind or ""),
                stored,
                compressed_text,
                oc,
                cc,
                int(orig_tokens or 0),
                int(comp_tokens or 0),
                1 if truncated else 0,
                ts,
            ),
        )
        item_id = int(cur.lastrowid)
        count = int(conn.execute("SELECT COUNT(*) FROM compress_items").fetchone()[0])
        if count > COMPRESS_MAX_ITEMS:
            row = conn.execute(
                "SELECT id FROM compress_items ORDER BY id DESC LIMIT 1 OFFSET ?",
                (COMPRESS_MAX_ITEMS - 1,),
            ).fetchone()
            if row is not None:
                conn.execute("DELETE FROM compress_items WHERE id < ?", (int(row["id"]),))
    return item_id


def _compress_item_public(row, include_text: bool = False) -> dict:
    d = dict(row)
    d["truncated"] = bool(d.get("truncated"))
    if not include_text:
        d.pop("original", None)
        d.pop("compressed", None)
    return d


def get_compress_item(conn: sqlite3.Connection, item_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM compress_items WHERE id=?", (int(item_id),)
    ).fetchone()
    return _compress_item_public(row, include_text=True) if row else None


def list_compress_items(
    conn: sqlite3.Connection,
    task_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """按时间倒序列压缩记录（默认不带大段原文）。"""
    lim = max(1, min(int(limit), 500))
    off = max(0, int(offset))
    if task_id:
        rows = conn.execute(
            "SELECT id, task_id, kind, orig_chars, comp_chars, orig_tokens,"
            " comp_tokens, truncated, created_at"
            " FROM compress_items WHERE task_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
            (task_id, lim, off),
        )
    else:
        rows = conn.execute(
            "SELECT id, task_id, kind, orig_chars, comp_chars, orig_tokens,"
            " comp_tokens, truncated, created_at"
            " FROM compress_items ORDER BY id DESC LIMIT ? OFFSET ?",
            (lim, off),
        )
    return [_compress_item_public(r) for r in rows]


def compress_stats(conn: sqlite3.Connection, task_id: str | None = None) -> dict:
    """某任务（或全部）省了多少：次数、原始→压缩字符数、省百分比、估算 token。"""
    sql = (
        "SELECT COUNT(*) n, COALESCE(SUM(orig_chars),0) oc,"
        " COALESCE(SUM(comp_chars),0) cc, COALESCE(SUM(orig_tokens),0) ot,"
        " COALESCE(SUM(comp_tokens),0) ct FROM compress_items"
    )
    args: tuple = ()
    if task_id:
        sql += " WHERE task_id=?"
        args = (task_id,)
    r = conn.execute(sql, args).fetchone()
    count = int(r["n"])
    orig_chars = int(r["oc"])
    comp_chars = int(r["cc"])
    orig_tokens = int(r["ot"])
    comp_tokens = int(r["ct"])
    saved_chars = orig_chars - comp_chars
    saved_tokens = orig_tokens - comp_tokens
    saved_percent = round(saved_chars / orig_chars * 100.0, 1) if orig_chars else 0.0
    return {
        "task_id": task_id or "",
        "count": count,
        "orig_chars": orig_chars,
        "comp_chars": comp_chars,
        "saved_chars": saved_chars,
        "orig_tokens": orig_tokens,
        "comp_tokens": comp_tokens,
        "saved_tokens": saved_tokens,
        "saved_percent": saved_percent,
    }


# ---------- T48 MCP 服务器 ----------

def _parse_mcp_json(raw, fallback):
    if raw is None:
        return fallback
    if isinstance(raw, (list, dict)):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw or "null")
        except (TypeError, ValueError):
            return fallback
        if isinstance(parsed, type(fallback)):
            return parsed
    return fallback


def _mcp_server_public(row) -> dict:
    """把 mcp_servers 行整理成接口格式：enabled 转布尔，args/env 解析成 Python 对象。"""
    d = dict(row)
    d["enabled"] = bool(d.get("enabled"))
    d["args"] = _parse_mcp_json(d.get("args"), [])
    d["env"] = _parse_mcp_json(d.get("env"), {})
    d["created_at"] = int(d.get("created_at") or 0)
    d["plugin_id"] = str(d.get("plugin_id") or "")
    return d


def create_mcp_server(
    conn: sqlite3.Connection,
    name: str,
    transport: str = "stdio",
    command: str = "",
    args: list | None = None,
    env: dict | None = None,
    url: str = "",
    enabled: bool = True,
    server_id: str = "",
    plugin_id: str = "",
) -> str:
    """新建一条 MCP 服务器记录，返回 id。名字重复抛 ValueError（中文）。"""
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("MCP 服务器名字不能为空")
    existing = conn.execute(
        "SELECT id FROM mcp_servers WHERE name=?", (clean_name,)
    ).fetchone()
    if existing is not None:
        raise ValueError(f"MCP 服务器名字已经存在：{clean_name}")
    sid = str(server_id or "").strip() or new_id("mcp_")
    args_list = args if isinstance(args, list) else []
    env_dict = env if isinstance(env, dict) else {}
    with conn:
        conn.execute(
            "INSERT INTO mcp_servers(id, name, transport, command, args, env, url, enabled, created_at, plugin_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                sid,
                clean_name,
                str(transport or "stdio").strip() or "stdio",
                str(command or ""),
                json.dumps(args_list, ensure_ascii=False),
                json.dumps(env_dict, ensure_ascii=False),
                str(url or ""),
                1 if enabled else 0,
                now_ms(),
                str(plugin_id or ""),
            ),
        )
    return sid


def get_mcp_server(conn: sqlite3.Connection, server_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, name, transport, command, args, env, url, enabled, created_at, plugin_id"
        " FROM mcp_servers WHERE id=?",
        (str(server_id or ""),),
    ).fetchone()
    return _mcp_server_public(row) if row else None


def get_mcp_server_by_name(conn: sqlite3.Connection, name: str) -> dict | None:
    row = conn.execute(
        "SELECT id, name, transport, command, args, env, url, enabled, created_at, plugin_id"
        " FROM mcp_servers WHERE name=?",
        (str(name or ""),),
    ).fetchone()
    return _mcp_server_public(row) if row else None


def list_mcp_servers(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, transport, command, args, env, url, enabled, created_at, plugin_id"
        " FROM mcp_servers ORDER BY created_at, rowid"
    ).fetchall()
    return [_mcp_server_public(r) for r in rows]


def update_mcp_server(conn: sqlite3.Connection, server_id: str, **fields) -> bool:
    """局部更新 MCP 服务器；支持 name/transport/command/args/env/url/enabled。"""
    current = get_mcp_server(conn, server_id)
    if current is None:
        return False
    allowed = ("name", "transport", "command", "args", "env", "url", "enabled")
    clean: dict = {}
    for key in allowed:
        if key not in fields:
            continue
        value = fields[key]
        if key == "name":
            value = str(value or "").strip()
            if not value:
                raise ValueError("MCP 服务器名字不能为空")
            other = conn.execute(
                "SELECT id FROM mcp_servers WHERE name=? AND id<>?",
                (value, str(server_id)),
            ).fetchone()
            if other is not None:
                raise ValueError(f"MCP 服务器名字已经存在：{value}")
        elif key == "args":
            if not isinstance(value, list):
                raise ValueError("参数必须是 JSON 数组")
            value = json.dumps(value, ensure_ascii=False)
        elif key == "env":
            if not isinstance(value, dict):
                raise ValueError("环境变量必须是 JSON 对象")
            value = json.dumps(value, ensure_ascii=False)
        elif key == "enabled":
            value = 1 if value else 0
        elif key == "transport":
            value = str(value or "").strip()
        else:
            value = str(value or "")
        clean[key] = value
    if not clean:
        return True
    cols = ", ".join(f"{k}=?" for k in clean)
    with conn:
        cur = conn.execute(
            f"UPDATE mcp_servers SET {cols} WHERE id=?",
            (*clean.values(), str(server_id)),
        )
    return cur.rowcount > 0


def delete_mcp_server(conn: sqlite3.Connection, server_id: str) -> bool:
    with conn:
        cur = conn.execute(
            "DELETE FROM mcp_servers WHERE id=?", (str(server_id),)
        )
    return cur.rowcount > 0


# ---------- T51 插件库 ----------

def _plugin_public(row) -> dict:
    """把 plugins 行整理成接口格式：enabled 转布尔，manifest 解析成字典。"""
    d = dict(row)
    d["enabled"] = bool(d.get("enabled"))
    d["installed_at"] = int(d.get("installed_at") or 0)
    manifest = _parse_mcp_json(d.get("manifest"), {})
    d["manifest"] = manifest if isinstance(manifest, dict) else {}
    return d


def create_plugin(
    conn: sqlite3.Connection,
    plugin_id: str,
    name: str,
    version: str,
    plugin_type: str,
    description: str,
    source: str,
    manifest: dict,
    enabled: bool = True,
    mcp_server_id: str = "",
) -> str:
    """写入一条已安装插件记录。id 重复抛 ValueError（中文）。"""
    pid = str(plugin_id or "").strip()
    if not pid:
        raise ValueError("插件 id 不能为空")
    existing = conn.execute("SELECT id FROM plugins WHERE id=?", (pid,)).fetchone()
    if existing is not None:
        raise ValueError(f"插件已经安装：{pid}")
    with conn:
        conn.execute(
            "INSERT INTO plugins(id, name, version, type, description, source, manifest, enabled, mcp_server_id, installed_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                pid,
                str(name or pid),
                str(version or ""),
                str(plugin_type or ""),
                str(description or ""),
                str(source or ""),
                json.dumps(manifest if isinstance(manifest, dict) else {}, ensure_ascii=False),
                1 if enabled else 0,
                str(mcp_server_id or ""),
                now_ms(),
            ),
        )
    return pid


def get_plugin(conn: sqlite3.Connection, plugin_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, name, version, type, description, source, manifest, enabled, mcp_server_id, installed_at"
        " FROM plugins WHERE id=?",
        (str(plugin_id or ""),),
    ).fetchone()
    return _plugin_public(row) if row else None


def list_plugins(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, version, type, description, source, manifest, enabled, mcp_server_id, installed_at"
        " FROM plugins ORDER BY installed_at, rowid"
    ).fetchall()
    return [_plugin_public(r) for r in rows]


def update_plugin_enabled(conn: sqlite3.Connection, plugin_id: str, enabled: bool) -> bool:
    with conn:
        cur = conn.execute(
            "UPDATE plugins SET enabled=? WHERE id=?",
            (1 if enabled else 0, str(plugin_id or "")),
        )
    return cur.rowcount > 0


def delete_plugin(conn: sqlite3.Connection, plugin_id: str) -> bool:
    with conn:
        cur = conn.execute(
            "DELETE FROM plugins WHERE id=?", (str(plugin_id or ""),)
        )
    return cur.rowcount > 0


def create_plugin_source(conn: sqlite3.Connection, url: str, source_id: str = "") -> str:
    """添加插件源，返回 id；地址重复抛 ValueError（中文）。"""
    clean = str(url or "").strip()
    if not clean:
        raise ValueError("插件源地址不能为空")
    existing = conn.execute(
        "SELECT id FROM plugin_sources WHERE url=?", (clean,)
    ).fetchone()
    if existing is not None:
        raise ValueError("这个插件源已经添加过了")
    sid = str(source_id or "").strip() or new_id("psrc_")
    with conn:
        conn.execute(
            "INSERT INTO plugin_sources(id, url, created_at) VALUES(?,?,?)",
            (sid, clean, now_ms()),
        )
    return sid


def list_plugin_sources(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, url, created_at FROM plugin_sources ORDER BY created_at, rowid"
    ).fetchall()
    return [
        {"id": str(r["id"]), "url": str(r["url"]), "created_at": int(r["created_at"] or 0)}
        for r in rows
    ]


def get_plugin_source(conn: sqlite3.Connection, source_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, url, created_at FROM plugin_sources WHERE id=?",
        (str(source_id or ""),),
    ).fetchone()
    if not row:
        return None
    return {"id": str(row["id"]), "url": str(row["url"]), "created_at": int(row["created_at"] or 0)}


def delete_plugin_source(conn: sqlite3.Connection, source_id: str) -> bool:
    with conn:
        cur = conn.execute(
            "DELETE FROM plugin_sources WHERE id=?", (str(source_id or ""),)
        )
    return cur.rowcount > 0

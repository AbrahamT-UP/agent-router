"""T10 diff 审查：批注、把批注发回原 CLI 会话、提交信息草稿。

- 批注存 review_notes 表；结构化改动从任务记录的 diff_json（diff_info）读
- 发回批注：原任务有 session_id 就用 --continue 在原工作副本里续跑；
  没有 session_id 就新开一次 CLI，把「原任务说明 + 批注」一起发过去并标注
- 提交信息草稿：优先走 T9 的模型通道（中文 Conventional Commits，≤3 行），
  模型不可用就本地按任务标题和改动文件拼；绝不自动 git commit
- 只用标准库，不联网测试可注入 model_fn
"""

from __future__ import annotations

import re

from . import coordinator, db, executor

# 批注所在侧：库里存 new / old，界面显示「新 / 旧」
SIDE_LABELS = {"new": "新", "old": "旧"}
_SIDE_ALIASES = {
    "new": "new",
    "新": "new",
    "新行": "new",
    "added": "new",
    "old": "old",
    "旧": "old",
    "旧行": "old",
    "原": "old",
    "deleted": "old",
}
# 拿不到原会话时的提示文字
NEW_SESSION_NOTICE = "原会话接不上，已新开会话"

FILE_MAX_CHARS = 1000
TEXT_MAX_CHARS = 10000
LINE_MAX = 10_000_000


class ReviewError(Exception):
    """审查相关错误，消息是给用户看的中文。"""


def normalize_side(value) -> str:
    """把 new / old / 新 / 旧 都统一成 new 或 old，非法值抛中文错误。"""
    if value is None:
        return "new"
    key = str(value).strip().lower()
    if not key:
        return "new"
    if key in _SIDE_ALIASES:
        return _SIDE_ALIASES[key]
    raise ReviewError(f"批注所在侧不对：{value}（只支持 new/新 或 old/旧）")


def note_public(note: dict) -> dict:
    """给前端/接口用的批注视图：补上中文侧标签。"""
    d = dict(note)
    side = normalize_side(d.get("side"))
    d["side"] = side
    d["side_label"] = SIDE_LABELS.get(side, side)
    return d


def validate_note_fields(
    *,
    file=None,
    line=None,
    side=None,
    text=None,
    require_all: bool = True,
) -> dict:
    """校验批注字段，返回规范化后的字典（只包含传进来的字段）。"""
    out: dict = {}
    if require_all or file is not None:
        if not isinstance(file, str):
            raise ReviewError("文件路径必须是字符串")
        cleaned_file = file.strip().replace("\\", "/")
        if not cleaned_file:
            raise ReviewError("文件路径不能为空")
        if len(cleaned_file) > FILE_MAX_CHARS or "\x00" in cleaned_file:
            raise ReviewError("文件路径不合法")
        out["file"] = cleaned_file
    if require_all or line is not None:
        if isinstance(line, bool):
            raise ReviewError("行号必须是正整数")
        try:
            line_no = int(line)
        except (TypeError, ValueError):
            raise ReviewError("行号必须是正整数") from None
        if line_no < 1 or line_no > LINE_MAX:
            raise ReviewError("行号必须是正整数")
        out["line"] = line_no
    if require_all or side is not None:
        out["side"] = normalize_side(side)
    if require_all or text is not None:
        if not isinstance(text, str):
            raise ReviewError("批注内容必须是字符串")
        cleaned_text = text.strip()
        if not cleaned_text:
            raise ReviewError("批注内容不能为空")
        if len(cleaned_text) > TEXT_MAX_CHARS:
            raise ReviewError(f"批注内容太长（最多 {TEXT_MAX_CHARS} 字）")
        out["text"] = cleaned_text
    return out


# ---------------------------------------------------------------------------
# 把批注整理成中文意见
# ---------------------------------------------------------------------------


def format_notes(notes: list[dict]) -> str:
    """把批注列表整理成一段中文修改意见（含文件+行号+侧+意见）。"""
    if not notes:
        raise ReviewError("没有可发送的批注")
    lines = [f"请根据下面的审查批注继续修改代码（共 {len(notes)} 条）："]
    for index, note in enumerate(notes, start=1):
        side = normalize_side(note.get("side"))
        side_label = SIDE_LABELS.get(side, side)
        file_name = str(note.get("file") or "")
        line_no = note.get("line") or 0
        text = str(note.get("text") or "").strip()
        lines.append(f"{index}. 文件 {file_name} 第 {line_no} 行（{side_label}行）：{text}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 发回批注：续跑原会话 / 新开会话
# ---------------------------------------------------------------------------


def send_review(
    db_path,
    task_id: str,
    note_ids: list[str] | None = None,
    *,
    cli: str | None = None,
    mode: str | None = None,
    timeout=None,
    on_finish=None,
) -> dict:
    """把任务的批注发回 CLI 跑一个新任务（kind=review, parent_id=原任务）。

    返回 {task_id, task, resumed, notice, prompt}；并发/排队复用 executor.launch_task。
    """
    db_path = db_path if db_path is not None else db.default_db_path()
    conn = db.connect(db_path)
    try:
        old = db.get_task(conn, task_id)
        if not old:
            raise ReviewError("任务不存在")
        all_notes = db.list_review_notes(conn, task_id)
        if note_ids is None:
            selected = all_notes
        else:
            if not isinstance(note_ids, list):
                raise ReviewError("note_ids 必须是数组")
            if not note_ids:
                raise ReviewError("没有选中要发送的批注")
            by_id = {n["id"]: n for n in all_notes}
            selected = []
            for nid in note_ids:
                if not isinstance(nid, str):
                    raise ReviewError("批注编号必须是字符串")
                note = by_id.get(nid)
                if note is None:
                    raise ReviewError(f"批注不存在或不属于该任务：{nid}")
                if note not in selected:
                    selected.append(note)
        if not selected:
            raise ReviewError("还没有批注，先添加批注再发送")

        notes_text = format_notes(selected)
        session_id = (old.get("session_id") or "").strip()
        resumed = bool(session_id)
        notice = ""
        if resumed:
            prompt = notes_text
        else:
            old_prompt = (old.get("prompt") or "").strip()
            prompt = (
                "原任务说明：\n"
                + old_prompt
                + "\n\n审查批注：\n"
                + notes_text
            )
            notice = NEW_SESSION_NOTICE

        old_meta = dict(old.get("meta") or {})
        old_workdir = (old.get("workdir") or old.get("base_dir") or "").strip()
        meta = {
            "review_of": task_id,
            "review_note_ids": [n["id"] for n in selected],
            "continue_session": resumed,
            "reuse_workdir": True,
            "workspace_kind": old_meta.get("workspace_kind") or "",
            "base_commit": old_meta.get("base_commit") or "",
            "diff_base_dir": old_meta.get("diff_base_dir") or old.get("base_dir") or old_workdir,
        }
        if notice:
            meta["review_notice"] = notice

        review_cli = (cli or old.get("cli") or "claude").strip() or "claude"
        review_mode = executor.normalize_mode(mode if mode is not None else executor.MODE_FULL)
        base_title = (old.get("title") or old.get("prompt") or "任务").strip()
        title = ("批注修改：" + re.sub(r"\s+", " ", base_title))[:40]
        new_id = db.create_task(
            conn,
            prompt,
            title=title,
            session_id=old.get("session_id"),
            workdir=old_workdir,
            base_dir=old_workdir,
            cli=review_cli,
            model=old.get("model") or "",
            meta=meta,
            mode=review_mode,
            kind="review",
            parent_id=task_id,
        )
        new_task = db.get_task(conn, new_id)
    finally:
        conn.close()

    executor.launch_task(db_path, new_id, timeout=timeout, on_finish=on_finish)
    return {
        "task_id": new_id,
        "task": new_task,
        "resumed": resumed,
        "notice": notice,
        "prompt": prompt,
        "note_ids": [n["id"] for n in selected],
    }


# ---------------------------------------------------------------------------
# 提交信息草稿（只给草稿，不执行 git commit）
# ---------------------------------------------------------------------------


def _preview_line(text: str, limit: int) -> str:
    flat = re.sub(r"\s+", " ", str(text or "")).strip()
    return flat[:limit]


def local_commit_draft(task: dict, diff_info: dict) -> str:
    """模型不可用时本地拼提交信息草稿：标题用任务标题，要点按改动文件列。"""
    title = _preview_line(
        task.get("title") or task.get("prompt") or "更新代码", 50
    ) or "更新代码"
    if not re.search(r"[一-鿿]", title):
        # 标题里完全没有中文时补一句中文，保证草稿是中文
        title = "更新：" + title
    lines = [f"feat: {title}"]
    files = diff_info.get("files") or []
    if not files:
        lines.append("- 本次没有检测到文件改动")
        return "\n".join(lines[:3])
    bullets: list[str] = []
    for item in files[:2]:
        path = str(item.get("path") or "")
        action = "新增" if item.get("is_new") else "修改"
        if item.get("is_deleted"):
            action = "删除"
        added = int(item.get("added") or 0)
        deleted = int(item.get("deleted") or 0)
        bullets.append(f"- {action} {path}（+{added} -{deleted}）")
    if len(files) > 2:
        rest = "、".join(str(f.get("path") or "") for f in files[2:5])
        if len(files) > 5:
            rest += " 等"
        bullets.append(f"- 另外还改了 {len(files) - 2} 个文件：{rest}")
    lines.extend(bullets)
    return "\n".join(lines[:3])


def _clean_model_draft(reply: str) -> str:
    """清理模型回复：去掉代码块围栏，最多留 3 行非空文字。"""
    text = str(reply or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines)
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[:3]).strip()


def build_commit_draft(task: dict, diff_info: dict, *, model_fn=None) -> tuple[str, str]:
    """返回（提交信息草稿, 来源 "model" / "local"）。"""
    files = diff_info.get("files") or []
    file_lines = []
    for item in files[:30]:
        path = str(item.get("path") or "")
        flag = "新增" if item.get("is_new") else ("删除" if item.get("is_deleted") else "修改")
        file_lines.append(
            f"- {flag} {path}（+{int(item.get('added') or 0)} -{int(item.get('deleted') or 0)}）"
        )
    diff_text = str(diff_info.get("diff") or "")[:8000]
    prompt = (
        "请根据下面的任务和代码改动，写一条中文提交信息草稿（Conventional Commits 风格，"
        "最多 3 行：第一行是标题，后面最多 2 行要点，每行以 - 开头）。"
        "只回复提交信息本身，不要解释，不要代码块。\n\n"
        "任务标题：" + str(task.get("title") or "") + "\n"
        "任务说明：" + str(task.get("prompt") or "")[:1000] + "\n"
        "改动文件：\n" + ("\n".join(file_lines) or "- 无") + "\n"
        "diff 节选：\n" + (diff_text or "（无）")
    )
    try:
        reply = coordinator._ask_model(
            prompt, model_fn, task_id=str(task.get("id") or ""), kind="long"
        )
    except Exception:
        return local_commit_draft(task, diff_info), "local"
    cleaned = _clean_model_draft(reply)
    if not cleaned:
        return local_commit_draft(task, diff_info), "local"
    return cleaned, "model"


# ---------------------------------------------------------------------------
# 汇总审查页数据
# ---------------------------------------------------------------------------


def get_review(db_path, task_id: str, *, model_fn=None) -> dict | None:
    """取一个任务的完整审查数据：files/diff/notes/commit_draft/followups。"""
    db_path = db_path if db_path is not None else db.default_db_path()
    conn = db.connect(db_path)
    try:
        task = db.get_task(conn, task_id)
        if not task:
            return None
        notes = [note_public(n) for n in db.list_review_notes(conn, task_id)]
        followups = db.list_followups(conn, task_id)
    finally:
        conn.close()
    diff_info = task.get("diff_info") or {}
    if not isinstance(diff_info, dict):
        diff_info = {}
    draft, source = build_commit_draft(task, diff_info, model_fn=model_fn)
    return {
        "task": task,
        "kind": diff_info.get("kind") or "",
        "files": diff_info.get("files") or [],
        "diff": diff_info.get("diff") or "",
        "truncated": bool(diff_info.get("truncated")),
        "diff_note": diff_info.get("note") or "",
        "notes": notes,
        "commit_draft": draft,
        "commit_draft_source": source,
        "followups": followups,
    }

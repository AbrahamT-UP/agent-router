"""T9 协调者：一句话拆成 2–3 个子任务 → 派多个 CLI 并行跑 → 汇总结果。

- 调模型复用现有供应商配置（config.py 里 provider.providers.<id>，默认 deepseek）
- 走 Anthropic 兼容 messages 接口：POST {base_url}/v1/messages，超时 10 秒
- 没配密钥、联网失败、超时都不报错退出，退化为本地规则拆分并标明「没用模型，按本地规则拆的」
- 子任务复用 T7/T8 的任务入库、排队与并发执行（db.py / executor.py / workspace.py）
- 只用标准库
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import compress
from . import config as cfgmod
from . import db, executor

# 调模型默认超时（秒）
MODEL_TIMEOUT_SECONDS = 10.0
# 本地规则拆分兜底提示
LOCAL_RULE_NOTE = "没用模型，按本地规则拆的"
# 任务结束状态（不再等待）
TERMINAL_STATUSES = {
    "done", "failed", "cancelled", "interrupted", "timeout", "needs_input",
}
# 协调者记录状态（库里存英文，接口/界面显示中文）
COORD_STATUS_LABELS = {
    "running": "进行中",
    "done": "完成",
}
# 汇总最多几行
SUMMARY_MAX_LINES = 5
# 子任务标题最多几个字
TITLE_MAX_CHARS = 10

_SPLIT_PROMPT = (
    "请把下面这句话拆成 2 到 3 个互不重叠的子任务，每个子任务交给一个命令行编程助手去独立完成。\n"
    "只回复一个 JSON 数组，不要任何解释或 Markdown 代码块。每项格式：\n"
    '{"title": "10 字内中文短标题", "goal": "给干活 CLI 的任务书，说清做什么和怎么算做完", "dir": "可选目录"}\n'
    "原话："
)


class ModelError(Exception):
    """模型调用失败（消息是中文，调用方统一兜底处理）。"""


# ---------------------------------------------------------------------------
# 调模型
# ---------------------------------------------------------------------------


def _provider_settings(cfg: dict) -> tuple[str, dict, str]:
    """从配置里取（供应商 id、配置项、密钥）。没配密钥返回空串。"""
    provider_cfg = cfg.get("provider") or {}
    pid = str(provider_cfg.get("default") or "deepseek").strip() or "deepseek"
    providers = provider_cfg.get("providers") or {}
    info = providers.get(pid)
    if not isinstance(info, dict):
        raise ModelError(f"没找到供应商配置：provider.providers.{pid}")
    api_key = str(info.get("api_key") or "").strip()
    if not api_key:
        # 兼容密钥单独存放在 keys.json / 环境变量的情况
        try:
            from . import providers as provmod

            api_key = str(provmod.get_api_key(pid) or "").strip()
        except Exception:
            api_key = ""
    return pid, info, api_key


def call_model(prompt: str, *, timeout: float = MODEL_TIMEOUT_SECONDS) -> str:
    """调用 Anthropic 兼容 messages 接口，返回 content[0].text。

    不联网测试请注入 model_fn；这里的异常由上层捕获并兜底。
    """
    try:
        cfg = cfgmod.load_config()
    except Exception as exc:
        raise ModelError(f"配置读不了：{exc}") from exc
    _pid, info, api_key = _provider_settings(cfg)
    if not api_key:
        raise ModelError("没配模型密钥")

    base_url = str(
        info.get("base_url") or "https://api.deepseek.com/anthropic"
    ).strip().rstrip("/")
    model = str(info.get("model") or "deepseek-v4-flash").strip() or "deepseek-v4-flash"
    url = base_url + "/v1/messages"
    payload = {
        "model": model,
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": prompt}],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except Exception as exc:
        raise ModelError(f"模型调用失败：{exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelError("模型返回的不是合法 JSON") from exc
    content = data.get("content") if isinstance(data, dict) else None
    if isinstance(content, list) and content and isinstance(content[0], dict):
        text = content[0].get("text")
        if isinstance(text, str) and text.strip():
            return text
    raise ModelError("模型返回里没有文字内容")


def _ask_model(prompt: str, model_fn=None, *, task_id: str = "", kind: str = "long") -> str:
    """统一入口：注入的假实现优先；没有内容就当失败。

    T15：发给模型的长提示词（拆任务原话、审查草稿等）先压短，原文可回查。
    """
    send_prompt = prompt
    try:
        send_prompt = compress.compress_for_model(
            prompt, kind=kind, task_id=task_id
        )
    except Exception:
        send_prompt = prompt
    try:
        text = model_fn(send_prompt) if model_fn is not None else call_model(send_prompt)
    except ModelError:
        raise
    except Exception as exc:
        raise ModelError(f"模型调用异常：{exc}") from exc
    if not isinstance(text, str) or not text.strip():
        raise ModelError("模型没有返回内容")
    return text


# ---------------------------------------------------------------------------
# 拆任务
# ---------------------------------------------------------------------------


def _short_title(text: str, limit: int = TITLE_MAX_CHARS) -> str:
    flat = re.sub(r"\s+", " ", str(text or "")).strip(" ，,。.!！?？：:；;、")
    if not flat:
        return "任务"
    return flat[:limit]


def _extract_json_array(text: str):
    """从回复文本里找出第一个合法的 [...] JSON 数组；找不到返回 None。"""
    if not isinstance(text, str):
        return None
    decoder = json.JSONDecoder()
    for index, ch in enumerate(text):
        if ch != "[":
            continue
        try:
            obj, _end = decoder.raw_decode(text, index)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, list):
            return obj
    return None


def _parse_split_reply(reply: str) -> list[dict] | None:
    """把模型回复解析成 2–3 个合法子任务；格式不对返回 None。"""
    arr = _extract_json_array(reply)
    if not isinstance(arr, list):
        return None
    specs: list[dict] = []
    for item in arr:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        goal = item.get("goal")
        title = title.strip() if isinstance(title, str) else ""
        goal = goal.strip() if isinstance(goal, str) else ""
        if not title and not goal:
            continue
        if not goal:
            goal = title
        if not title:
            title = _short_title(goal)
        spec = {
            "title": _short_title(title) or _short_title(goal),
            "goal": goal,
            "dir": "",
        }
        raw_dir = item.get("dir")
        if isinstance(raw_dir, str) and raw_dir.strip():
            spec["dir"] = raw_dir.strip()
        specs.append(spec)
    if len(specs) < 2:
        return None
    return specs[:3]


def local_split(text: str) -> list[dict]:
    """本地规则拆分：按「和 / 然后 / 再 / ；」分句，至少拆出 2 条。"""
    raw = str(text or "").strip()
    pieces = re.split(r"然后|和|再|；|;", raw)
    clauses = []
    for piece in pieces:
        cleaned = piece.strip(" \t\r\n，,。.!！?？：:、")
        if cleaned:
            clauses.append(cleaned)
    if len(clauses) < 2:
        return [
            {"title": "任务甲", "goal": raw or "任务甲", "dir": ""},
            {"title": "任务乙", "goal": ("检查并完善：" + raw) if raw else "任务乙", "dir": ""},
        ]
    specs: list[dict] = []
    for clause in clauses[:3]:
        specs.append({
            "title": _short_title(clause),
            "goal": clause,
            "dir": "",
        })
    # 去重后若不足 2 条（例如重复分句），仍按兜底补足
    if len(specs) < 2:
        return [
            {"title": "任务甲", "goal": raw or "任务甲", "dir": ""},
            {"title": "任务乙", "goal": ("检查并完善：" + raw) if raw else "任务乙", "dir": ""},
        ]
    return specs


def split_tasks(text: str, model_fn=None) -> tuple[list[dict], bool]:
    """拆任务，返回（子任务列表, 是否用了模型）。

    模型只回 JSON 数组；解析失败重试 1 次；再失败退化为本地规则。
    """
    prompt = _SPLIT_PROMPT + text
    for _attempt in range(2):
        try:
            reply = _ask_model(prompt, model_fn)
        except Exception:
            # 没密钥 / 联网失败 / 超时：不重试，直接本地兜底
            return local_split(text), False
        specs = _parse_split_reply(reply)
        if specs:
            return specs, True
    return local_split(text), False


# ---------------------------------------------------------------------------
# 创建子任务、等待、收集结论
# ---------------------------------------------------------------------------


def _resolve_sub_dir(base_dir: str, raw_dir: str) -> str:
    value = (raw_dir or "").strip()
    if not value:
        return base_dir
    p = Path(value).expanduser()
    if p.is_absolute():
        return str(p)
    if base_dir:
        return str(Path(base_dir) / p)
    return str(p)


def _create_subtasks(
    db_path,
    group_id: str,
    specs: list[dict],
    *,
    base_dir: str,
    cli: str,
    mode: str,
    session_id: str | None,
    origin_text: str,
) -> list[str]:
    mode = executor.normalize_mode(mode)
    conn = db.connect(db_path)
    ids: list[str] = []
    try:
        for spec in specs:
            sub_dir = _resolve_sub_dir(base_dir, spec.get("dir") or "")
            tid = db.create_task(
                conn,
                spec["goal"],
                title=spec["title"],
                session_id=session_id,
                workdir=sub_dir,
                base_dir=sub_dir,
                cli=cli,
                meta={
                    "group_id": group_id,
                    "coordinator": True,
                    "origin_text": origin_text,
                },
                mode=mode,
            )
            ids.append(tid)
    finally:
        conn.close()
    for tid in ids:
        executor.launch_task(db_path, tid)
    return ids


def _wait_for_tasks(db_path, task_ids: list[str], timeout: float | None) -> list[dict]:
    """等所有子任务结束（完成/失败/停止/超时都算结束），返回任务记录。"""
    deadline = (time.monotonic() + timeout) if timeout and timeout > 0 else None
    tasks: list[dict] = []
    while True:
        conn = db.connect(db_path)
        try:
            tasks = []
            all_terminal = True
            for tid in task_ids:
                task = db.get_task(conn, tid)
                if task is None:
                    continue
                tasks.append(task)
                if task.get("status") not in TERMINAL_STATUSES:
                    all_terminal = False
        finally:
            conn.close()
        if all_terminal or (deadline is not None and time.monotonic() >= deadline):
            return tasks
        time.sleep(0.05)


def _task_conclusion(task: dict) -> dict:
    """收集一个子任务的结论：最后结果消息、改动文件、步数、耗时、token。"""
    status = task.get("status") or ""
    answer = (task.get("final_answer") or "").strip()
    if not answer:
        error = (task.get("error") or "").strip()
        if status == "cancelled":
            answer = "任务已停止"
        elif status == "failed":
            answer = "任务失败：" + (error or "未知错误")
        else:
            answer = error or executor.status_label(status)
    answer = re.sub(r"\s+", " ", answer).strip()
    changed = task.get("changed_files") or []
    if not isinstance(changed, list):
        changed = []
    tokens_in = int(task.get("tokens_in") or 0)
    tokens_out = int(task.get("tokens_out") or 0)
    return {
        "id": task.get("id") or "",
        "title": task.get("title") or "",
        "status": status,
        "status_label": executor.status_label(status),
        "conclusion": answer,
        "changed_files": [str(x) for x in changed],
        "num_turns": int(task.get("num_turns") or 0),
        "duration_ms": int(task.get("duration_ms") or 0),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_in + tokens_out,
    }


def _limit_lines(text: str, max_lines: int) -> str:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return "\n".join(lines[:max_lines])


def _fallback_summary(results: list[dict], note: str | None) -> str:
    """模型汇总失败时，把每个子任务的结论拼起来。"""
    lines: list[str] = []
    if note:
        lines.append(f"（{note}）")
    for index, item in enumerate(results, start=1):
        files = "、".join(item["changed_files"]) if item["changed_files"] else "无"
        seconds = item["duration_ms"] / 1000.0
        line = (
            f"{index}. 「{item['title']}」{item['status_label']}：{item['conclusion']}；"
            f"改动文件：{files}；步数 {item['num_turns']}；"
            f"耗时 {seconds:.1f} 秒；token {item['tokens_total']}"
        )
        lines.append(line)
    return "\n".join(lines[:SUMMARY_MAX_LINES])


def _build_summary(
    origin_text: str,
    results: list[dict],
    *,
    model_fn=None,
    split_fallback: bool,
) -> str:
    """调模型写 5 行以内中文总结；失败就拼每个子任务的结论。"""
    lines = [
        f"原话：{origin_text}",
        "各子任务结论：",
    ]
    for index, item in enumerate(results, start=1):
        files = "、".join(item["changed_files"]) if item["changed_files"] else "无"
        lines.append(
            f"{index}. 「{item['title']}」{item['status_label']}：{item['conclusion']}；"
            f"改动文件：{files}；步数 {item['num_turns']}；"
            f"耗时 {item['duration_ms'] / 1000.0:.1f} 秒；token {item['tokens_total']}"
        )
    prompt = (
        "下面是一组子任务的执行结果。请用中文写一段 5 行以内的总结，"
        "说清哪件成了、哪件没成、改了哪些文件、下一步干什么。不要加标题。\n\n"
        + "\n".join(lines)
    )
    note = LOCAL_RULE_NOTE if split_fallback else None
    try:
        reply = _ask_model(prompt, model_fn)
    except Exception:
        return _fallback_summary(results, note)
    summary = _limit_lines(reply, SUMMARY_MAX_LINES)
    if not summary:
        return _fallback_summary(results, note)
    if note and note not in summary:
        existing = [ln for ln in summary.splitlines() if ln.strip()]
        if len(existing) >= SUMMARY_MAX_LINES:
            existing = existing[: SUMMARY_MAX_LINES - 1]
        summary = "\n".join([f"（{note}）"] + existing)
    return summary


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


def _public_tasks(tasks: list[dict]) -> list[dict]:
    return [
        {
            "id": t.get("id") or "",
            "title": t.get("title") or "",
            "status": t.get("status") or "",
        }
        for t in tasks
    ]


def _execute(
    group_id: str,
    text: str,
    *,
    db_path,
    dir: str = "",
    cli: str = "claude",
    mode: str = "readonly",
    model_fn=None,
    session_id: str | None = None,
    wait_timeout: float | None = 1800.0,
) -> dict:
    """完整跑一轮协调：拆分 → 派活 → 等结束 → 汇总 → 落库。"""
    base_dir = executor.resolve_base_dir(dir)
    specs, used_model = split_tasks(text, model_fn)
    split_fallback = not used_model

    task_ids = _create_subtasks(
        db_path,
        group_id,
        specs,
        base_dir=base_dir,
        cli=cli,
        mode=mode,
        session_id=session_id,
        origin_text=text,
    )
    conn = db.connect(db_path)
    try:
        db.update_coordinator(conn, group_id, task_ids=task_ids, used_model=used_model)
    finally:
        conn.close()

    tasks = _wait_for_tasks(db_path, task_ids, wait_timeout)
    results = [_task_conclusion(t) for t in tasks]
    summary = _build_summary(
        text, results, model_fn=model_fn, split_fallback=split_fallback
    )
    conn = db.connect(db_path)
    try:
        db.update_coordinator(
            conn,
            group_id,
            summary=summary,
            status="done",
            used_model=used_model,
        )
    finally:
        conn.close()
    return {
        "group_id": group_id,
        "tasks": _public_tasks(tasks),
        "summary": summary,
        "used_model": bool(used_model),
    }


def run(
    text: str,
    dir: str = "",
    *,
    db_path=None,
    cli: str = "claude",
    mode: str = "readonly",
    model_fn=None,
    session_id: str | None = None,
    wait_timeout: float | None = 1800.0,
) -> dict:
    """同步跑完一轮协调，返回 {group_id, tasks:[{id,title,status}], summary, used_model}。"""
    db_path = db_path if db_path is not None else db.default_db_path()
    conn = db.connect(db_path)
    try:
        group_id = db.create_coordinator(conn, text, status="running")
    finally:
        conn.close()
    return _execute(
        group_id,
        text,
        db_path=db_path,
        dir=dir,
        cli=cli,
        mode=mode,
        model_fn=model_fn,
        session_id=session_id,
        wait_timeout=wait_timeout,
    )


def start_run(
    text: str,
    dir: str = "",
    *,
    db_path=None,
    cli: str = "claude",
    mode: str = "readonly",
    model_fn=None,
    session_id: str | None = None,
    wait_timeout: float | None = 1800.0,
) -> str:
    """异步启动协调：立即建记录并返回 group_id，拆分/派活/汇总在后台线程跑。"""
    db_path = db_path if db_path is not None else db.default_db_path()
    conn = db.connect(db_path)
    try:
        group_id = db.create_coordinator(conn, text, status="running")
    finally:
        conn.close()
    thread = threading.Thread(
        target=_execute,
        args=(group_id, text),
        kwargs={
            "db_path": db_path,
            "dir": dir,
            "cli": cli,
            "mode": mode,
            "model_fn": model_fn,
            "session_id": session_id,
            "wait_timeout": wait_timeout,
        },
        name=f"coordinator-{group_id}",
        daemon=True,
    )
    thread.start()
    return group_id


def get_group(db_path, group_id: str) -> dict | None:
    """取一条协调者记录，附带各子任务的当前状态。"""
    conn = db.connect(db_path)
    try:
        record = db.get_coordinator(conn, group_id)
        if not record:
            return None
        tasks = []
        for tid in record.get("task_ids") or []:
            task = db.get_task(conn, tid)
            if task:
                tasks.append(task)
    finally:
        conn.close()
    status = record.get("status") or "running"
    return {
        "group_id": record["group_id"],
        "text": record.get("text") or "",
        "task_ids": record.get("task_ids") or [],
        "status": status,
        "status_label": COORD_STATUS_LABELS.get(status, status),
        "summary": record.get("summary") or "",
        "used_model": bool(record.get("used_model")),
        "created_at": record.get("created_at") or 0,
        "tasks": _public_tasks(tasks),
    }

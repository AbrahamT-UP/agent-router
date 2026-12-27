"""T32 群聊后端：@名字解析与群聊提示词拼装。

约定：
- 群聊成员是 agents 列表里的智能体 id；按智能体「当前」名字匹配 @（改名后立即生效）
- @ 解析允许 @ 与名字之间有一个空格，名字中间带空格也能整体匹配
- 按名字长度从长到短匹配并占用已匹配区间，避免「Claude」抢了「Claude Code」
- 一个都没命中时默认全员都要回话
- 只用标准库，所有给用户/模型的文本都是中文
"""

from __future__ import annotations

import re

# 群聊历史带进提示词的最大条数
HISTORY_LIMIT = 20


def find_mentions(content: str, member_agents: list[dict]) -> list[dict]:
    """找出 content 里被 @ 到的群成员；按首次出现顺序返回，去重。

    member_agents 是智能体字典列表（至少要有 id 和当前 name）。
    @ 了不在群里的名字不会命中；没有 @ 或只 @ 了群外的人时返回空列表。
    """
    text = str(content or "")
    if not text:
        return []
    # 先整理候选（名字非空、按 id 去重），再按名字长度从长到短匹配
    candidates: list[tuple[str, dict]] = []
    seen_ids: set[str] = set()
    for agent in member_agents or []:
        if not isinstance(agent, dict):
            continue
        aid = str(agent.get("id") or "").strip()
        name = str(agent.get("name") or "").strip()
        if not aid or not name or aid in seen_ids:
            continue
        seen_ids.add(aid)
        candidates.append((name, agent))
    candidates.sort(key=lambda item: len(item[0]), reverse=True)

    claimed: list[tuple[int, int]] = []
    hits: list[tuple[int, dict]] = []
    for name, agent in candidates:
        # @ 后面允许恰好一个空格（也兼容没有空格）
        pattern = re.compile("@" + r" ?" + re.escape(name))
        for match in pattern.finditer(text):
            start, end = match.span()
            if any(not (end <= cs or start >= ce) for cs, ce in claimed):
                # 被更长的名字先占了，比如 @Claude Code 里的 @Claude
                continue
            claimed.append((start, end))
            hits.append((start, agent))

    hits.sort(key=lambda item: item[0])
    out: list[dict] = []
    seen_hit: set[str] = set()
    for _, agent in hits:
        aid = str(agent.get("id") or "").strip()
        if aid in seen_hit:
            continue
        seen_hit.add(aid)
        out.append(agent)
    return out


def resolve_targets(content: str, member_agents: list[dict]) -> list[dict]:
    """决定本次要回话的成员：命中了 @ 的按命中；一个都没命中就全员。"""
    members = [a for a in (member_agents or []) if isinstance(a, dict)]
    mentioned = find_mentions(content, members)
    if mentioned:
        return mentioned
    return members


def format_history(messages: list[dict], limit: int = HISTORY_LIMIT) -> list[str]:
    """把最近消息整理成「名字：内容」行；用户消息写「我」。"""
    lines: list[str] = []
    rows = list(messages or [])[-limit:] if limit > 0 else list(messages or [])
    for msg in rows:
        if not isinstance(msg, dict):
            continue
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        role = str(msg.get("role") or "")
        if role == "user":
            speaker = "我"
        else:
            meta = msg.get("meta") if isinstance(msg.get("meta"), dict) else {}
            speaker = str(meta.get("agent_name") or "").strip() or "助手"
        lines.append(f"{speaker}：{content}")
    return lines


def build_group_prompt(
    agent_name: str,
    member_names: list[str],
    history_messages: list[dict],
    content: str,
) -> str:
    """拼群聊任务提示词：说明头 + 成员名单 + 最近历史 + 本次消息。"""
    name = str(agent_name or "").strip() or "智能体"
    roster = "、".join(str(n).strip() for n in member_names if str(n).strip()) or name
    history_lines = format_history(history_messages)
    history_text = "\n".join(history_lines) if history_lines else "（暂无历史消息）"
    current = str(content or "").strip()
    return (
        f"这是群聊（多智能体群聊）：一个会话里有多个智能体，大家各自独立思考、并行回话。\n"
        f"你现在扮演「{name}」，只回本次内容，别替别人说话（别替其他成员说话），也不要冒充其他成员发言。\n"
        f"群成员名单：{roster}\n"
        f"\n"
        f"【最近聊天记录】\n"
        f"{history_text}\n"
        f"\n"
        f"【本次新消息】\n"
        f"{current}\n"
    )

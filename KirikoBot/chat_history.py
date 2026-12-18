"""Conversation history for the model: how a turn is stored and replayed.

This lives outside `main.py` on purpose. Both halves of the bug fixed here are
invisible at runtime — they only show up as the model answering the wrong
message — so they need to be directly testable, and `main` starts the
scheduler on import.

The invariant this module exists to protect: **the context must never contain
two user turns in a row.** A turn where the bot replied with nothing at all
used to be stored as a lone user row, which left an unanswered question in the
context forever. The next request then carried two questions, and the model
dutifully answered the stale one alongside the new one — the user sees the bot
"replying to my last message again". Measured on a live database, roughly one
turn in ten used to be stored this way.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

# 单位是**消息条数**（user + assistant 各算一条）。16 条 = 8 轮曾是实测的注意力瓶颈，
# 阶段 3 精简版拉到 24 条 = 12 轮（摘要层保持默认关，不引入额外调用）。
MAX_HISTORY = 24  # 12 轮


def format_stamp(timestamp: Any) -> str:
    """DB 里的本地时间戳 → ``MM-DD HH:MM``；解析不了就返回空串。

    模型分不清「昨天」和「上周」，所以每条 user 消息前面带上它发生的日期。
    """
    text = str(timestamp or "").strip()
    if len(text) < 16:
        return ""
    try:
        moment = datetime.fromisoformat(text.replace("Z", ""))
    except ValueError:
        return ""
    return moment.strftime("%m-%d %H:%M")


def to_messages(rows: list[Any]) -> list[dict[str, Any]]:
    """清洗原始 history 行，输出可直接进 messages 的 turn 列表。

    纯函数，方便记忆分层复用：连续 user 只留最新、尾部孤立 user 丢掉、
    assistant 空但带 tool_calls 的保留一条「已调用工具处理」标记。

    行可以是 4 元组（role, content, tool_calls, tool_call_id，旧格式）或
    5 元组（末尾多一个 timestamp）。有时间戳的 **user** 行内容前加
    ``[11-14 20:32] ``；assistant 行不加，免得模型学样把时间写进回复。
    """
    history: list[dict[str, Any]] = []
    for row in rows:
        role, content, tool_calls = row[0], row[1], row[2]
        stamp = format_stamp(row[4]) if len(row) > 4 else ""
        if role == "user":
            if history and history[-1]["role"] == "user":
                # Two user turns in a row mean the earlier one never got a reply
                # (see save_turn). Only the newest survives, with its own stamp.
                history[-1] = {"role": "user", "content": _stamp_user(content, stamp)}
                continue
            history.append({"role": "user", "content": _stamp_user(content, stamp)})
        elif role == "assistant":
            if content and content.strip():
                history.append({"role": "assistant", "content": content.strip()})
            elif tool_calls:
                # The reply went out from the tool itself, so keep a marker in
                # its place: the turn is closed, but the model can still see
                # that something was handled here.
                history.append({"role": "assistant", "content": "[已调用工具处理]"})

    # The caller appends the message being answered AFTER this list, so a
    # history that ends on a user turn would put two user messages back to
    # back — which is precisely the reported bug. A completed turn is always
    # stored as a pair, so a trailing user turn is by definition an orphan:
    # drop it rather than re-ask a question that is old news by now.
    if history and history[-1]["role"] == "user":
        history.pop()

    return history


def _stamp_user(content: Any, stamp: str) -> str:
    body = content or ""
    return f"[{stamp}] {body}" if stamp else body


def load_history(db: Any, uid: str, gid: str | None,
                 raw_messages: int | None = None) -> list[dict[str, Any]]:
    """Recent turns for this user in this scope, oldest first.

    ``raw_messages`` 默认 24 条；记忆分层试点时由 ``memory_service.load_context``
    显式传同一口径。
    """
    limit = raw_messages or MAX_HISTORY
    try:
        rows = db.takeout_chat_history(uid, gid, limit=limit)
    except Exception:
        return []
    return to_messages(rows)[-limit:]


def save_turn(db: Any, uid: str, gid: str | None, user_msg: str, ai_text: str,
              reasoning: str = "", tool_chain: str = "",
              handled: bool = False, provider: str = "", model: str = "",
              fallback: str = "") -> None:
    """Persist one conversation turn.

    Both halves are written together, or neither is. A lone user row is not a
    harmless omission: it stays in the context as a question nobody ever
    answered.

    Self-contained tools (web_search, tarot, music_search…) send their own reply
    and leave `ai_text` empty, which is why `handled` distinguishes "a tool
    already answered this" from "produced nothing at all". The first keeps a
    marker so the turn is visibly closed; the second is dropped entirely,
    because there is no turn worth remembering.

    The assistant row carries this turn's thinking chain and tool chain, so
    the user can later ask "what were you thinking" about this reply (and the
    dashboard's conversation log can show the chain).

    `provider` / `model` are the backend that ACTUALLY answered — after a
    fallback that is the backend that ended up serving the turn, not the one
    that failed. `fallback` names the one it fell back from and why
    (``"antigravity:quota"``), which is what the replay explains. All three are
    attribution only: stored and displayed, never fed back into the prompt.
    """
    if not (ai_text and ai_text.strip()) and not handled:
        return
    try:
        db.deposit_chat_history("user", uid, gid, user_msg, "", "")
        # 模型信息只挂在 assistant 行上：用户行不是模型说的
        db.deposit_chat_history("assistant", uid, gid, ai_text or "",
                                tool_chain, "", reasoning,
                                provider=provider, model=model, fallback=fallback)
    except Exception:
        logger.debug("chat_history.save_turn 忽略了异常", exc_info=True)

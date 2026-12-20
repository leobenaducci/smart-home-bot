"""household: forget one message, or one whole conversation, on request.

The portal deletes a message from the history a person reads; this is the
other half, the session the model reads back on every later turn. Without it a
deleted message is gone from the screen and still quotable by Alfred, which is
the opposite of what deleting it meant.

A message is **removed**, not blanked: deleting it means it is gone, not
that a marker says something was there. What a provider insists on is kept by
taking its dependants with it -- an assistant message that announced tool calls
goes with the `tool` results answering them, since a result whose call is gone
is a 400 on the next turn. Two messages of one role side by side are left as
they are: the OpenAI-shaped providers a private turn reaches take them.

A conversation is deleted outright, children included (``state.delete``).

Matching is by text, like the fork: the portal and the session hold the same
words but no shared id. A user message in the session may carry context the
portal added around it, so the needle is looked for *inside* the message, and
the last match wins.
"""

from __future__ import annotations

from typing import Any, Callable

from loguru import logger

class RedactError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _needle(text: str) -> str:
    return " ".join(str(text or "").split())[:400]


def _without(messages: list[dict[str, Any]], i: int) -> list[dict[str, Any]]:
    """*messages* less message *i* and the tool results that answered it."""
    calls = {str(tc.get("id")) for tc in (messages[i].get("tool_calls") or [])
             if isinstance(tc, dict) and tc.get("id")}
    return [m for j, m in enumerate(messages)
            if j != i and not (m.get("role") == "tool"
                               and str(m.get("tool_call_id")) in calls)]


async def redact_message(sessions: Any, key: str, anchor: str, role: str,
                         message_text: Callable[[dict[str, Any]], str]) -> dict[str, Any]:
    """Remove the last *role* message in *key* whose text contains *anchor*."""
    needle = _needle(anchor)
    if not needle:
        raise RedactError(400, "nothing to match the message by")
    source = await sessions.state.read(key)
    if source is None or not source.messages:
        # Nothing to forget: the session never had it, or it is already gone.
        return {"ok": True, "removed": 0}
    draft = await sessions.state.get(key)
    hit = None
    for i in range(len(draft.messages) - 1, -1, -1):
        msg = draft.messages[i]
        if msg.get("role") != role:
            continue
        if needle in " ".join(message_text(msg).split()):
            hit = i
            break
    if hit is None:
        return {"ok": True, "removed": 0}
    before = len(draft.messages)
    draft.messages = _without(list(draft.messages), hit)
    # What was summarised stays summarised: the index only moves back by what
    # left the summarised part, so nothing unsummarised is skipped.
    if hit < draft.last_consolidated:
        draft.last_consolidated = max(0, draft.last_consolidated - (before - len(draft.messages)))
    await sessions.state.finish_turn(draft)
    removed = before - len(draft.messages)
    logger.info("api: removed {} message(s) from a session on request", removed)
    return {"ok": True, "removed": removed}


async def delete_conversation(sessions: Any, key: str) -> dict[str, Any]:
    deleted = await sessions.state.delete(key)
    logger.info("api: deleted a session on request ({})", "found" if deleted else "absent")
    return {"ok": True, "deleted": bool(deleted)}


__all__ = ["RedactError", "delete_conversation", "redact_message"]

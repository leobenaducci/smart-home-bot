"""household: memory and context the fork added around each turn (D2).

Three pieces, each on an upstream seam rather than inside upstream's
ContextBuilder:

- **standing context** (``household/standing_context.py``): a persona HomeCore
  re-sends every turn inside a marked region. The model reads it every turn;
  the session keeps none of it. Upstream persists the user message verbatim
  and replays runtime-context blocks with it, so the region is cut from the
  message before upstream persists it and the text rides the **system
  prompt** for that turn instead (system prompts are rebuilt, never stored).
  A turn that brings none (a finished background task, a cron turn) reuses
  the last copy remembered on the session, as the fork did.
- **Recent History**: this session's not-yet-dreamt history summaries, after
  the standing context. Entries match on upstream's ``session_key`` or the
  fork's older ``session`` tag.
- **contextBlockLimit**: the most conversation history (tokens, system
  prompt excluded) a turn may carry; older messages are dropped at a legal
  boundary, a quarter of the limit at a time. Upstream removed the setting in
  favour of ContextGovernor and compaction; ``null`` (the default) leaves
  upstream's behaviour alone.

**What was sent stays as it was sent.** Claude ties each thinking block to all
that came before it (system, tools, earlier messages) and refuses it once any
of that changes, so a running conversation only grows at its end. Four things
here broke that until 2026-12-26: a chat an event had opened got its persona in
the system prompt with the person's first message; the plan note and Recent
History were put in a message and gone from it the next turn; and the limit
dropped one more old message every turn. Hence ``Standing`` (a block that
changes mid-chat goes with that turn's message and stays there), the note kept
with its message, Recent History in the system prompt, and the limit in steps.
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass
from typing import Any

from loguru import logger

from nanobot.household import standing_context

STANDING_KEY = "household_standing_context"  # the newest block this chat was sent
PINNED_KEY = "household_standing_pinned"  # the one its system prompt carries
UPDATE_SOURCE = "household_standing_update"
NOTE_SOURCE = "household_turn_note"
MAX_RECENT_HISTORY = 50
MAX_HISTORY_CHARS = 32_000

TURN_STANDING: contextvars.ContextVar[str] = contextvars.ContextVar("household_standing", default="")
TURN_RECENT: contextvars.ContextVar[str] = contextvars.ContextVar("household_recent", default="")

# A turn driven by somebody else's WhatsApp message: the prompt is built without
# the owner's memory, profile and family. The frame tells Alfred not to share
# them (the household's first rule there); this way he does not have them.
TURN_STRANGER: contextvars.ContextVar[bool] = contextvars.ContextVar("household_turn_stranger", default=False)


@dataclass(frozen=True)
class Standing:
    """Where this turn's standing context goes."""

    system: str = ""  # in the system prompt
    update: str = ""  # with this turn's message, and kept there


_UPDATE_HEAD = "[Standing instructions for this conversation from here on, set by the house]"


def _update_text(text: str) -> str:
    return f"{_UPDATE_HEAD}\n{text.strip()}"


def _last_update(messages: list[dict[str, Any]]) -> str:
    """The newest message in *messages* that carries a standing update, or ""."""
    for message in reversed(messages):
        content = message.get("content")
        if isinstance(content, list):
            content = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
        if message.get("role") == "user" and isinstance(content, str) and _UPDATE_HEAD in content:
            return content
    return ""


def take_standing(session: Any, content: Any, limit: int | None = None) -> tuple[Any, Standing]:
    """(content to persist and route, where the standing context goes).

    A chat keeps the block its system prompt began with; a different one goes
    with the message that brought it. With nothing to replay (a new chat, or
    one just compacted) the newest block is the one it begins with."""
    before = newest = session.metadata.get(STANDING_KEY, "") or ""
    if isinstance(content, str) and (block := standing_context.extract(content)):
        newest = block
        content = standing_context.for_history(content)
    replayed = _within(session.get_text_history(), limit)
    pinned = session.metadata.get(PINNED_KEY)
    if not any(m.get("role") == "assistant" for m in replayed):
        pinned = newest
    elif pinned is None:  # a chat from before blocks were pinned
        pinned = before
    if session.metadata.get(STANDING_KEY, "") != newest:
        session.metadata[STANDING_KEY] = newest
    if (newest or pinned) and session.metadata.get(PINNED_KEY) != pinned:
        session.metadata[PINNED_KEY] = pinned
    want = standing_context.for_prompt(newest)
    last = _last_update(replayed)
    in_force = _update_text(want) in last if last else newest == pinned
    return content, Standing(standing_context.for_prompt(pinned), "" if in_force else _update_text(want))


def recent_history(memory: Any, session_key: str | None) -> str:
    if memory is None or not session_key:
        return ""
    try:
        entries = memory.read_unprocessed_history(since_cursor=memory.get_last_dream_cursor())
    except Exception:
        logger.debug("recent history unavailable", exc_info=True)
        return ""
    own = [e for e in entries if (e.get("session_key") or e.get("session")) == session_key]
    if not own:
        return ""
    from nanobot.utils.helpers import truncate_text

    text = "\n".join(f"- [{e.get('timestamp', '')}] {e.get('content', '')}"
                     for e in own[-MAX_RECENT_HISTORY:])
    return "# Recent History\n\n" + truncate_text(text, MAX_HISTORY_CHARS)


def limit_history(history: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    kept = _within(history, limit)
    if kept is not history:
        logger.info("contextBlockLimit {}: history {} -> {} messages", limit, len(history), len(kept))
    return kept


def _within(history: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    if not limit or not history:
        return history
    from nanobot.utils.helpers import estimate_message_tokens, find_legal_message_start

    # The cut moves in steps, measured from the front of the history: dropping
    # one more message each turn changed what every later one was said after.
    sizes = [estimate_message_tokens(m) for m in history]
    over = sum(sizes) - limit
    if over <= 0:
        return history
    step = max(1, limit // 4)
    drop, start = -(-over // step) * step, 0
    while start < len(history) and drop > 0:
        drop -= sizes[start]
        start += 1
    if start == 0:
        return history
    kept = history[start:]
    return kept[find_legal_message_start(kept):]


def install(loop: Any) -> None:
    """Wrap the loop's ContextBuilder so the per-turn extras reach the prompt."""
    context = loop.context
    build_system_prompt = context.build_system_prompt
    build_current_message = context.build_current_message

    def system_prompt(*args: Any, **kwargs: Any) -> str:
        if TURN_STRANGER.get():
            kwargs["include_memory"] = False
        prompt = build_system_prompt(*args, **kwargs)
        standing = TURN_STANDING.get()
        return f"{prompt}\n\n{standing}" if standing else prompt

    def current_message(current: str, **kwargs: Any) -> dict[str, Any]:
        message = build_current_message(current, **kwargs)
        recent = TURN_RECENT.get()
        if recent and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                message["content"] = f"{recent}\n\n{content}"
            elif isinstance(content, list):
                message["content"] = [{"type": "text", "text": recent}, *content]
        return message

    context.build_system_prompt = system_prompt
    context.build_current_message = current_message


__all__ = ["NOTE_SOURCE", "PINNED_KEY", "STANDING_KEY", "Standing", "TURN_RECENT", "TURN_STANDING", "TURN_STRANGER",
           "UPDATE_SOURCE", "install", "limit_history", "recent_history", "take_standing"]

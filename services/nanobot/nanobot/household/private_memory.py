"""household: the Private chat's own memory (docs/private-space.md).

Since 2026-12-15 a private conversation is kept, not forgotten: what the
household asked for is "nothing leaves the house", not "nothing is written".
So a private conversation is a durable session and has a memory of its own,
beside the ordinary one and never mixed into it. Its key is
``private:c:<keyed hash of login, day and conversation>``: the session key is
in debug logs, and a private turn's log carries no login and no date.

- **where**: ``<data>/private-memory/`` -- next to the sessions, *outside* the
  workspace. Dream reads the workspace and any hosted turn's file tools can,
  so ``workspace/memory/private`` would have been readable by exactly the
  models this is kept from. The directory name is also a private-data signal
  (``household.private``): a tool call that names it outside a private turn is
  refused, and so is one naming the session store.
- **what**: ``memory/MEMORY.md``, the facts a private turn was asked to keep
  (``private_memory`` tool, offered only in a private turn), and
  ``memory/history.jsonl``, the summaries nanobot writes when a private
  session is compacted. A ``ConsolidatorRouter`` sends a private session's
  compaction here; the shared journal never sees it, so neither Dream nor an
  ordinary turn's "Recent History" can.
- **who reads it**: a private turn, which gets it in front of its message
  together with the ordinary memory it already reads. Nothing here flows back.
- **who writes it**: only a private turn, on the private (local) runtime --
  compaction runs on the turn's runtime, and ``runtime_for_session`` answers a
  private key with the private runtime or not at all.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from loguru import logger

from nanobot.agent.tools.base import Tool, tool_parameters
from nanobot.agent.tools.schema import StringSchema, tool_parameters_schema

DIR_NAME = "private-memory"
SESSION_PREFIX = "private:"
DURABLE_PREFIX = "private:c:"
MAX_ENTRY_CHARS = 500
MAX_MEMORY_CHARS = 8000
MAX_RECENT = 8
MAX_RECENT_CHARS = 4000
_SEGMENT = re.compile(r"[^A-Za-z0-9_-]")

_lock = threading.Lock()
_stores: dict[str, Any] = {}


def is_private_key(key: Any) -> bool:
    return str(key or "").startswith(SESSION_PREFIX)


def durable_key(chat_id: Any) -> str | None:
    """The kept key for a portal chat_id (``homeweb:<login>:<day>:private[:<conv>]``),
    or None when the request names no conversation -- that turn stays a
    throwaway. Opaque: keyed with this install's own secret, so the log line
    that names the session cannot be turned back into a login and a day."""
    parts = str(chat_id or "").split(":")
    if len(parts) < 4 or parts[0] != "homeweb" or parts[3] != "private":
        return None
    login, day = _SEGMENT.sub("", parts[1]), _SEGMENT.sub("", parts[2])
    conv = _SEGMENT.sub("", parts[4]) if len(parts) > 4 else ""
    if not login or not day:
        return None
    digest = hmac.new(_key(), f"{login}:{day}:{conv or '0'}".encode(), hashlib.sha256)
    return DURABLE_PREFIX + digest.hexdigest()[:32]


def is_durable(key: Any) -> bool:
    return str(key or "").startswith(DURABLE_PREFIX)


def _key() -> bytes:
    path = root() / ".key"
    with _lock:
        try:
            data = path.read_bytes()
            if len(data) >= 32:
                return data
        except OSError:
            pass
        data = secrets.token_bytes(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return data


def root() -> Path:
    override = os.environ.get("NANOBOT_PRIVATE_MEMORY_DIR", "").strip()
    if override:
        path = Path(override)
    else:
        from nanobot.config.paths import get_data_dir

        path = get_data_dir() / DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _check_outside(path: Path, workspace: Path | None) -> None:
    if workspace is None:
        return
    try:
        path.resolve().relative_to(Path(workspace).resolve())
    except ValueError:
        return
    raise RuntimeError(f"the private memory must not live in the workspace: {path}")


def store(workspace: Path | None = None) -> Any:
    """The private MemoryStore (one per directory)."""
    from nanobot.agent.memory import MemoryStore

    path = root()
    _check_outside(path, workspace)
    with _lock:
        found = _stores.get(str(path))
        if found is None:
            found = _stores[str(path)] = MemoryStore(path)
        return found


# -- what a private turn reads ------------------------------------------------

def prompt_block() -> str:
    """The private memory, as a private turn is shown it. '' when empty."""
    try:
        st = store()
        facts = (st.read_memory() or "").strip()
        entries = st.read_unprocessed_history(since_cursor=0)[-MAX_RECENT:]
    except Exception:  # noqa: BLE001 -- a turn goes on without it
        logger.debug("private memory unavailable", exc_info=True)
        return ""
    parts = []
    if facts:
        parts.append(facts[-MAX_MEMORY_CHARS:])
    if entries:
        text = "\n".join(f"- [{e.get('timestamp', '')}] {e.get('content', '')}" for e in entries)
        parts.append("Earlier private conversations, summarised:\n" + text[-MAX_RECENT_CHARS:])
    if not parts:
        return ""
    return ("# Private memory\n\n"
            "What this person keeps in the Private chat. Only models in this house read it; "
            "it is in addition to what you remember from ordinary chats, and none of it is "
            "ever repeated outside the Private chat. To keep or drop something, use the "
            "private_memory tool.\n\n" + "\n\n".join(parts))


# -- what a private turn writes ----------------------------------------------

def _facts(st: Any) -> list[str]:
    return [ln for ln in (st.read_memory() or "").splitlines() if ln.strip()]


def remember(text: str) -> str:
    text = " ".join(str(text or "").split())[:MAX_ENTRY_CHARS]
    if not text:
        return "Error: nothing to remember."
    st = store()
    with _lock:
        lines = _facts(st)
        if any(text.lower() in ln.lower() for ln in lines):
            return "Already remembered."
        lines.append(f"- {text} ({time.strftime('%Y-%m-%d')})")
        while lines and sum(len(ln) + 1 for ln in lines) > MAX_MEMORY_CHARS:
            lines.pop(0)  # the oldest goes first
        st.write_memory("\n".join(lines) + "\n")
    return "Remembered, in the private memory only."


def forget(text: str) -> str:
    needle = " ".join(str(text or "").split()).lower()
    if not needle:
        return "Error: say what to forget."
    st = store()
    with _lock:
        lines = _facts(st)
        kept = [ln for ln in lines if needle not in ln.lower()]
        gone = len(lines) - len(kept)
        if gone:
            st.write_memory("\n".join(kept) + ("\n" if kept else ""))
    return f"Forgot {gone} entr{'y' if gone == 1 else 'ies'}." if gone else "Nothing matched."


def listing() -> str:
    lines = _facts(store())
    return "\n".join(lines) if lines else "The private memory is empty."


@tool_parameters(
    tool_parameters_schema(
        action=StringSchema("remember: keep a fact for later private chats. forget: drop the "
                            "entries that contain the text. list: what is kept.",
                            enum=["remember", "forget", "list"]),
        text=StringSchema("For remember: the fact, in one sentence. For forget: words from "
                          "the entry to drop.", nullable=True),
        required=["action"],
    )
)
class PrivateMemoryTool(Tool):
    """The Private chat's memory. Offered in a private turn and nowhere else."""

    @property
    def name(self) -> str:
        return "private_memory"

    @property
    def description(self) -> str:
        return ("The Private chat's own memory, kept on this machine and read only in private "
                "chats. Use remember when the person asks you to remember something here, or "
                "says something they will clearly want next time; forget when they ask you to "
                "drop it. Never write private things anywhere else.")

    async def execute(self, action: str = "", text: str | None = None, **_: Any) -> str:
        from nanobot.household.private import in_private_chat

        if not in_private_chat():
            return "Error: the private memory is only used in the Private chat."
        if action == "remember":
            return remember(text or "")
        if action == "forget":
            return forget(text or "")
        if action == "list":
            return listing()
        return "Error: action must be remember, forget or list."


# -- keeping a private session's compaction out of the shared journal ---------

class ConsolidatorRouter:
    """The loop's consolidator, choosing by session key: a private session's
    summaries (and the raw fallback dump) go to the private store, everything
    else to the shared one. Everything not routed is the shared consolidator's
    (``store`` included, so ``/dream-log`` still reads the ordinary memory)."""

    def __init__(self, shared: Any, loop: Any) -> None:
        self._shared = shared
        self._loop = loop
        self._private: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._shared, name)

    def private(self) -> Any:
        if self._private is None:
            from nanobot.agent.context import PersistedPromptContextResolver
            from nanobot.agent.memory import Consolidator

            loop = self._loop
            self._private = Consolidator(
                store=store(getattr(loop, "workspace", None)),
                sessions=loop.sessions,
                build_messages=loop._build_compaction_messages,
                get_tool_definitions=loop.tools.get_definitions,
                resolve_prompt_context=PersistedPromptContextResolver(
                    workspace_scopes=loop.workspace_scopes),
            )
        return self._private

    def _for(self, key: Any) -> Any:
        return self.private() if is_private_key(key) else self._shared

    def summarize_transcript(self, *args: Any, session_key: Any = None, **kwargs: Any) -> Any:
        return self._for(session_key).summarize_transcript(*args, session_key=session_key, **kwargs)

    def summarize_provider_compaction(self, *args: Any, session_key: Any = None, **kwargs: Any) -> Any:
        return self._for(session_key).summarize_provider_compaction(
            *args, session_key=session_key, **kwargs)

    def archive_session(self, session: Any, *args: Any, **kwargs: Any) -> Any:
        return self._for(getattr(session, "key", None)).archive_session(session, *args, **kwargs)

    def compact_idle_session(self, session_key: Any, *args: Any, **kwargs: Any) -> Any:
        return self._for(session_key).compact_idle_session(session_key, *args, **kwargs)

    def estimate_session_prompt_tokens(self, session: Any, *args: Any, **kwargs: Any) -> Any:
        return self._for(getattr(session, "key", None)).estimate_session_prompt_tokens(
            session, *args, **kwargs)


# Idle compaction (``idleCompactAfterMinutes``) is what feeds the ordinary
# memory: a quiet conversation is summarised into the journal and Dream folds
# it into MEMORY.md. Two kinds of session are left out of it:
# - a private one: it would start the private local model unasked, on a card
#   other work has priority on; it is compacted in its own turns instead;
# - one untouched for longer than this: turning the feature on would otherwise
#   summarise months of old chats in one burst, against the spend limits.
IDLE_MAX_AGE_S = float(os.environ.get("NANOBOT_IDLE_COMPACT_MAX_AGE_S", str(2 * 86400)))


def _idle_resolver(resolve_runtime: Any) -> Any:
    async def resolve(session: Any) -> Any:
        if is_private_key(getattr(session, "key", None)):
            raise ValueError("a private session is not compacted while idle")
        updated = getattr(session, "updated_at", None)
        if updated is not None:
            from datetime import datetime

            try:
                age = (datetime.now() - updated).total_seconds()
            except TypeError:
                age = 0.0
            if age > IDLE_MAX_AGE_S:
                raise ValueError("too old to summarise now")
        return await resolve_runtime(session)
    return resolve


def install(loop: Any) -> None:
    """Route the loop's consolidation by session key, everywhere it is held,
    and keep private and stale sessions out of idle compaction."""
    router = ConsolidatorRouter(loop.consolidator, loop)
    loop.consolidator = router
    for holder in (getattr(loop, "auto_compact", None), getattr(loop, "subagents", None)):
        if holder is not None and hasattr(holder, "consolidator"):
            holder.consolidator = router
    auto = getattr(loop, "auto_compact", None)
    if auto is not None:
        check = auto.check_expired

        async def check_expired(schedule_background: Any, resolve_runtime: Any,
                                *args: Any, **kwargs: Any) -> Any:
            return await check(schedule_background, _idle_resolver(resolve_runtime), *args, **kwargs)

        auto.check_expired = check_expired

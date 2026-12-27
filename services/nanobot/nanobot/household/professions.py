"""household: a profession keeps its model past the chat turn (2026-12-27).

``modelProfiles`` gives the Architect or the Doctor a model of its own, but
only the turn that named the profession ran on it. Work it sent to the
background ran on the everyday sub-agent model, and so did the turn that told
the person the result: an Architect chat whose first turn was cut finished on
the smallest model in the house, twice.

So the conversation remembers its profession (``PROFILE_KEY`` in the session's
metadata) and three places ask for it: starting a sub-agent, the turn that
reports a sub-agent's result, and the rule that says which models are already
strong. Private, notifications and events are roles, not professions, and keep
the rules they have.
"""

from __future__ import annotations

import contextvars
from typing import Any

from nanobot.household.runtime import RUNTIME

PROFILE_KEY = "household_profile"
NOT_PROFESSIONS = frozenset({"private", "notifications", "events"})

# What the API request said about this turn: a profession's name, "" for a turn
# with none, None when no request is behind it (a cron job, a result).
TURN_PROFILE: contextvars.ContextVar[str | None] = contextvars.ContextVar("household_turn_profile", default=None)

# session key -> (profession, its standing text): what a turn still running, or
# one that was cut, has not saved. The session's metadata outlives a restart.
_LIVE: dict[str, tuple[str, str]] = {}

PERSONA_HEAD = "\n\n---\n\nThe profession you are doing this as. Its rules hold for this task:\n"


def _known(profile: Any, config: Any = None) -> str | None:
    cfg = config or RUNTIME.config
    if cfg is None or not isinstance(profile, str) or not profile or profile in NOT_PROFESSIONS:
        return None
    return profile if profile in cfg.agents.defaults.model_profiles else None


def keep(session_key: str | None, profile: str, standing: str = "") -> None:
    if not session_key:
        return
    before = _LIVE.pop(session_key, ("", ""))
    _LIVE[session_key] = (profile, standing or before[1])
    while len(_LIVE) > 256:
        _LIVE.pop(next(iter(_LIVE)))


def remember(session: Any, session_key: str | None = None) -> None:
    """The conversation keeps the profession this turn was asked in."""
    from nanobot.household.context_extras import STANDING_KEY

    said = TURN_PROFILE.get()
    if said is None or session is None:
        return
    if known := _known(said):
        keep(session_key, known, session.metadata.get(STANDING_KEY) or "")
        if session.metadata.get(PROFILE_KEY) != known:
            session.metadata[PROFILE_KEY] = known
    else:
        _LIVE.pop(session_key or "", None)
        session.metadata.pop(PROFILE_KEY, None)


def _session(loop: Any, session_key: str | None) -> Any:
    sessions = getattr(loop, "sessions", None)
    if not session_key or not hasattr(sessions, "get_existing"):
        return None
    return sessions.get_existing(session_key)


def of(loop: Any, session_key: str | None, profile: str | None = None) -> str | None:
    """The profession of a conversation: the one named, else the one it kept."""
    if known := _known(profile) or _known(_LIVE.get(session_key or "", ("", ""))[0]):
        return known
    session = _session(loop, session_key)
    return _known(session.metadata.get(PROFILE_KEY)) if session is not None else None


def runtime(loop: Any, session_key: str | None, profile: str | None = None) -> Any:
    """The profession's own model and effort, or None outside one."""
    known = of(loop, session_key, profile)
    if known is None:
        return None
    from nanobot.household.routing import resolve_runtime

    return resolve_runtime(loop, profile=known, session_key=session_key)


def with_persona(loop: Any, session_key: str | None, task: str) -> str:
    """The task with the profession's rules after it. A sub-agent starts with
    nothing but its task: an architect's one did not know that a plan is drawn
    by the program and that the person has to see what was made."""
    from nanobot.household import standing_context
    from nanobot.household.context_extras import STANDING_KEY

    standing = _LIVE.get(session_key or "", ("", ""))[1]
    if not standing and (session := _session(loop, session_key)) is not None:
        standing = session.metadata.get(STANDING_KEY) or ""
    persona = standing_context.for_prompt(standing).strip()
    if not persona or persona[:200] in task:
        return task
    return f"{task}{PERSONA_HEAD}{persona}"


def models(config: Any = None) -> set[str]:
    """The professions' models, save the ones everyday work runs on anyway."""
    cfg = config or RUNTIME.config
    if cfg is None:
        return set()
    d = cfg.agents.defaults
    return ({m for name, m in d.model_profiles.items() if m and name not in NOT_PROFESSIONS}
            - {d.model, d.subagent_model,
               *(d.model_profiles.get(name) for name in NOT_PROFESSIONS)})

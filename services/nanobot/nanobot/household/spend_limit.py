"""household: a person's own messages wait once their month's spend passes the
hard limit, until an admin approves (2026-12-06).

HomeCore keeps the money: it records every turn's cost, warns at the soft
limit, and answers ``GET /chat/budget`` for the caller -- a member's assistant
with its proxy token, the house assistant with its service token. Before a
person's message runs, the assistant asks; ``blocked`` comes with the sentence
to show instead of an answer. Only a person's own messages wait: scheduled
tasks, reminders, the heartbeat and the portal's events keep running (the
household's choice). Asking fails open -- a portal that is down must not take
the assistant with it -- and the answer is kept for a short while, so a
conversation is one question per half minute, not one per message.
"""
from __future__ import annotations

import os
import time
from typing import Any

import httpx
from loguru import logger

CACHE_S = 30.0
_TIMEOUT_S = 3.0
_cache: dict[str, tuple[float, str | None]] = {}


def _endpoint() -> tuple[str, dict[str, str]] | None:
    base = (os.environ.get("HOMECORE_URL") or "").rstrip("/")
    if not base:
        return None
    user = os.environ.get("HOMECORE_USER_ID", "")
    token = os.environ.get("HOMECORE_PROXY_TOKEN", "")
    if user and token:
        return base, {"X-Proxy-Secret": token, "X-Proxy-User": user}
    service = os.environ.get("HOMECORE_SERVICE_TOKEN", "")
    if service:
        return base, {"X-Service-Token": service}
    return None


def is_persons_message(msg: Any, session_key: str | None, *, inline: bool = False) -> bool:
    """A message somebody wrote or said -- not a scheduled job, the heartbeat,
    a sub-agent's report or one of the portal's own events (`ev-*`)."""
    key = session_key or ""
    if inline or getattr(msg, "sender_id", "") in ("cron", "subagent", "system"):
        return False
    if getattr(msg, "channel", "") in ("system", "cron", "heartbeat"):
        return False
    if key.startswith(("cron:", "heartbeat", "subagent:", "ev-")) or ":ev-" in key:
        return False
    return True


async def blocked_message(now: float | None = None) -> str | None:
    """The sentence to show instead of answering, or None to answer."""
    ep = _endpoint()
    if ep is None:
        return None
    base, headers = ep
    now = time.monotonic() if now is None else now
    hit = _cache.get(base)
    if hit and now - hit[0] < CACHE_S:
        return hit[1]
    message: str | None = None
    try:
        # verify=False: HomeCore's own certificate on the home network, as
        # every other call to it from here.
        async with httpx.AsyncClient(verify=False, timeout=_TIMEOUT_S) as client:
            r = await client.get(f"{base}/chat/budget", headers=headers)
        if r.status_code == 200:
            body = r.json()
            if body.get("state") == "blocked":
                message = str(body.get("message") or "").strip() or "Monthly limit reached."
    except Exception as exc:  # noqa: BLE001 -- fail open
        logger.debug("spend limit: could not ask HomeCore ({}); answering", exc)
        return None
    _cache[base] = (now, message)
    return message


def forget() -> None:
    _cache.clear()

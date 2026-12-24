"""household: tell the portal when a hosted provider stops answering, and when
it is back (2026-12-24: an account ran out of credit at 02:27 and nobody knew
until the morning).

Every assistant reports what it sees to HomeCore's ``/chat/provider-status``;
the portal keeps one row per provider and decides what reaches the admins --
once when an account is out of credit or a provider has been down for some
minutes, once when it is back (``_provider_status`` in home-core's app.py). So
nothing here counts, and six containers saying the same thing is fine.

Called from the rescue chain (``household.outages``) with the provider that
answered or failed. Only hosted ones: a model server of the house's own is
switched off on purpose half the time. A "down" one is asked again every
``RECHECK_S`` -- a plain GET of its model list, which costs nothing and needs
no key -- because the chain stops calling a dead model for up to an hour, and
silence would otherwise read as "still down" or as "fine". Credit has no free
question; the next real call after its window answers that.

Fire and forget, and never raises: reporting an outage must not add to it.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
from loguru import logger

RECHECK_S = 300.0
# The same news again, at most this often.
EVERY_S = 60.0
_TIMEOUT_S = 10.0

_sent: dict[str, tuple[str, float]] = {}    # provider -> (state, monotonic)
_rechecks: dict[str, asyncio.Task] = {}
_inflight: set[asyncio.Task] = set()


def _hosted(provider: Any) -> str:
    """The provider's name when it is somebody else's server, else ''."""
    from nanobot.household.private import is_local_provider

    name = str(getattr(provider, "provider_name", "") or "")
    return "" if is_local_provider(name) or getattr(provider, "_is_local", False) else name


def answered(provider: Any) -> None:
    if name := _hosted(provider):
        _report(name, "ok", EVERY_S)


def failed(provider: Any, kind: str) -> None:
    """*kind*: ``credit`` (the account is empty) or ``down``."""
    if not (name := _hosted(provider)):
        return
    _report(name, kind, EVERY_S)
    if kind == "down" and (url := _models_url(provider)):
        running = _rechecks.get(name)
        if running is None or running.done():
            headers = {k: v for k, v in (getattr(provider, "_default_headers", None) or {}).items()
                       if k.lower() == "x-opencode-session"}
            if task := _spawn(_recheck(name, url, headers)):
                _rechecks[name] = task


def _models_url(provider: Any) -> str:
    base = str(getattr(provider, "api_base", None) or getattr(provider, "_effective_base", None) or "")
    if not base and getattr(provider, "provider_name", "") == "anthropic":
        base = "https://api.anthropic.com/v1"
    return f"{base.rstrip('/')}/models" if base.startswith("http") else ""


async def _recheck(name: str, url: str, headers: dict[str, str]) -> None:
    unreachable = False
    while True:
        await asyncio.sleep(RECHECK_S)
        if _sent.get(name, ("", 0.0))[0] != "down":
            return                              # it answered, or it is the credit now
        if not await _reachable(url, headers):
            unreachable = True
            _report(name, "down", 0)
        elif unreachable:
            _report(name, "ok", 0)
            return
        else:
            return      # the provider is up: one model is not, which its window covers


async def _reachable(url: str, headers: dict[str, str]) -> bool:
    """Something answers there. A 401 will do: no key is sent."""
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
            return (await client.get(url, headers=headers)).status_code < 500
    except Exception:  # noqa: BLE001 -- refused, unresolved, too slow
        return False


def _report(name: str, state: str, every_s: float) -> None:
    last = _sent.get(name)
    now = time.monotonic()
    if last and last[0] == state and now - last[1] < every_s:
        return
    _sent[name] = (state, now)
    _spawn(_post({"provider": name, "state": state}))


def _spawn(coro: Any) -> asyncio.Task | None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:                        # no loop: nothing to report from
        coro.close()
        return None
    _inflight.add(task)
    task.add_done_callback(_inflight.discard)
    return task


async def _post(payload: dict[str, str]) -> None:
    from nanobot.household.spend_limit import _endpoint

    if (ep := _endpoint()) is None:
        return
    base, headers = ep
    try:
        # verify=False: HomeCore's own certificate on the home network, as
        # every other call to it from here.
        async with httpx.AsyncClient(verify=False, timeout=_TIMEOUT_S) as client:
            await client.post(f"{base}/chat/provider-status", json=payload, headers=headers)
    except Exception as exc:  # noqa: BLE001
        logger.debug("provider status not reported: {}", exc)


__all__ = ["answered", "failed"]

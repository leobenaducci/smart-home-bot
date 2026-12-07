"""household: past the month's hard limit a person's own messages wait (2026-12-06)."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from nanobot.household import spend_limit, usage_report


def _msg(channel="websocket", sender="999000111"):
    return SimpleNamespace(channel=channel, sender_id=sender)


def test_only_a_persons_own_message_waits():
    yes = spend_limit.is_persons_message
    assert yes(_msg(), "websocket:homeweb:999000111:2026-12-06:1796")
    assert yes(_msg("whatsapp"), "whatsapp:56911111111")
    assert yes(_msg("voice"), "voice:kitchen")
    assert yes(_msg(), "websocket:homeweb:999000111:2026-12-06:dsg:1796")      # a profession
    assert not yes(_msg(sender="cron"), "websocket:homeweb:999000111:2026-12-06")
    assert not yes(_msg(), "cron:abc123")
    assert not yes(_msg(), "heartbeat")
    assert not yes(_msg(), "websocket:homeweb:999000111:2026-12-06:ev-notif")  # the portal's events
    assert not yes(_msg("system", "subagent"), "websocket:homeweb:999000111:2026-12-06")
    assert not yes(_msg(), "websocket:homeweb:999000111:2026-12-06", inline=True)  # morning brief


class _Client:
    seen: list = []
    answer: dict | Exception = {}

    def __init__(self, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None):
        _Client.seen.append((url, headers))
        if isinstance(_Client.answer, Exception):
            raise _Client.answer
        return SimpleNamespace(status_code=200, json=lambda: _Client.answer)


@pytest.fixture
def portal(monkeypatch):
    spend_limit.forget()
    _Client.seen = []
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    monkeypatch.setenv("HOMECORE_URL", "https://portal.home:21001")
    monkeypatch.setenv("HOMECORE_USER_ID", "999000111")
    monkeypatch.setenv("HOMECORE_PROXY_TOKEN", "t")
    monkeypatch.delenv("HOMECORE_SERVICE_TOKEN", raising=False)
    return _Client


@pytest.mark.asyncio
async def test_blocked_shows_the_portals_sentence(portal):
    portal.answer = {"state": "blocked", "message": "Llegaste al límite."}
    assert await spend_limit.blocked_message(now=0) == "Llegaste al límite."
    assert portal.seen[0][0].endswith("/chat/budget")
    assert portal.seen[0][1]["X-Proxy-User"] == "999000111"


@pytest.mark.asyncio
async def test_warned_or_ok_answers(portal):
    for state in ("ok", "warned", "off"):
        spend_limit.forget()
        portal.answer = {"state": state}
        assert await spend_limit.blocked_message(now=0) is None


@pytest.mark.asyncio
async def test_asked_once_per_half_minute(portal):
    portal.answer = {"state": "blocked", "message": "x"}
    await spend_limit.blocked_message(now=0)
    portal.answer = {"state": "ok"}
    assert await spend_limit.blocked_message(now=10) == "x"
    assert await spend_limit.blocked_message(now=31) is None
    assert len(portal.seen) == 2


@pytest.mark.asyncio
async def test_a_portal_that_is_down_lets_the_assistant_answer(portal):
    portal.answer = httpx.ConnectError("down")
    assert await spend_limit.blocked_message(now=0) is None


@pytest.mark.asyncio
async def test_the_house_asks_with_its_service_token(portal, monkeypatch):
    monkeypatch.delenv("HOMECORE_USER_ID")
    monkeypatch.delenv("HOMECORE_PROXY_TOKEN")
    monkeypatch.setenv("HOMECORE_SERVICE_TOKEN", "svc")
    portal.answer = {"state": "ok"}
    await spend_limit.blocked_message(now=0)
    assert portal.seen[0][1] == {"X-Service-Token": "svc"}


@pytest.mark.asyncio
async def test_the_house_reports_its_spend_with_its_service_token(monkeypatch):
    posted = []

    class _Post(_Client):
        async def post(self, url, json=None, headers=None):
            posted.append(headers)
            return SimpleNamespace(status_code=200, text="")

    monkeypatch.setattr(httpx, "AsyncClient", _Post)
    monkeypatch.setenv("HOMECORE_URL", "https://portal.home:21001")
    monkeypatch.delenv("HOMECORE_USER_ID", raising=False)
    monkeypatch.delenv("HOMECORE_PROXY_TOKEN", raising=False)
    monkeypatch.setenv("HOMECORE_SERVICE_TOKEN", "svc")
    await usage_report._post({"model": "m"})
    assert posted == [{"X-Service-Token": "svc"}]

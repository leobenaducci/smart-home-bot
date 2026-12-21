"""Somebody other than the owner, on WhatsApp, is answered by the local model.

Household decision (2026-12-19): the only way off the Private profile's model
on WhatsApp is the owner, from his own account, saying "alfred". Everyone
else's turn (``whatsapp:``) runs on ``private.runtime`` -- local, no chain --
and so does compacting their session; the owner's (``whatsapp-own:``) is
routed as usual.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from agent.conftest import make_provider

from nanobot.agent.loop import AgentLoop, TurnKind
from nanobot.bus.queue import MessageBus
from nanobot.household import loop as hloop
from nanobot.household import private
from nanobot.household.loop import HouseholdAgentLoop


def _loop(tmp_path):
    provider = make_provider(default_model="m")
    provider.provider_name = "custom"
    return HouseholdAgentLoop(bus=MessageBus(), provider=provider,
                              workspace=tmp_path / "ws", model="m", context_window_tokens=128_000)


def _ctx(session_key):
    return SimpleNamespace(
        attributes={}, runtime=None, kind=TurnKind.USER, session_key=session_key,
        msg=SimpleNamespace(content="alfred, ¿qué hora es?", media=[], chat_id="1@lid", channel="whatsapp"),
        require_session=lambda: (_ for _ in ()).throw(AssertionError("routed")))


@pytest.fixture
def built(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    local = object()
    monkeypatch.setattr(private, "runtime", lambda _loop, config=None: local)
    monkeypatch.setattr(hloop.RUNTIME, "config", SimpleNamespace(
        agents=SimpleNamespace(defaults=SimpleNamespace(vision_model=""))), raising=False)

    async def base_build(self, ctx):
        return None

    monkeypatch.setattr(AgentLoop, "_build_turn", base_build)
    return loop, local


@pytest.mark.asyncio
async def test_someone_else_on_whatsapp_gets_the_local_model(built):
    loop, local = built
    ctx = _ctx("whatsapp:5491100000000")
    await loop._household_build_turn(ctx)
    assert ctx.runtime is local


@pytest.mark.asyncio
async def test_the_owner_is_routed_as_usual(built, monkeypatch):
    loop, local = built
    routed = []

    async def route_turn(*a, **kw):
        routed.append(kw.get("session_key"))
        return None, None

    monkeypatch.setattr(hloop.turn_router, "route_turn", route_turn)
    ctx = _ctx("whatsapp-own:5491100000000")
    ctx.require_session = lambda: SimpleNamespace(metadata={}, messages=[])
    await loop._household_build_turn(ctx)
    assert ctx.runtime is not local and routed == ["whatsapp-own:5491100000000"]


@pytest.mark.asyncio
async def test_no_local_model_means_no_answer_not_a_hosted_one(built, monkeypatch):
    loop, _ = built

    def unavailable(_loop, config=None):
        raise private.PrivateUnavailable("no local model")

    monkeypatch.setattr(private, "runtime", unavailable)
    ctx = _ctx("whatsapp:5491100000000")
    with pytest.raises(private.PrivateUnavailable):
        await loop._household_build_turn(ctx)
    assert ctx.runtime is None


@pytest.mark.asyncio
async def test_their_session_is_compacted_on_the_local_model_too(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    local = object()
    monkeypatch.setattr(private, "runtime", lambda _loop, config=None: local)
    assert await loop.runtime_for_session(SimpleNamespace(key="whatsapp:5491100000000", metadata={})) is local


# Email (2026-12-21): somebody's mailbox is read on the local model only, from
# anybody -- there is no owner's way off it as there is on WhatsApp.

@pytest.mark.asyncio
async def test_an_email_gets_the_local_model(built):
    loop, local = built
    ctx = _ctx("email:juana@example.com")
    await loop._household_build_turn(ctx)
    assert ctx.runtime is local


@pytest.mark.asyncio
async def test_an_email_is_not_answered_by_a_hosted_model_when_the_local_one_is_down(built, monkeypatch):
    loop, _ = built

    def unavailable(_loop, config=None):
        raise private.PrivateUnavailable("no local model")

    monkeypatch.setattr(private, "runtime", unavailable)
    ctx = _ctx("email:juana@example.com")
    with pytest.raises(private.PrivateUnavailable):
        await loop._household_build_turn(ctx)
    assert ctx.runtime is None


@pytest.mark.asyncio
async def test_an_email_session_is_compacted_on_the_local_model(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    local = object()
    monkeypatch.setattr(private, "runtime", lambda _loop, config=None: local)
    assert await loop.runtime_for_session(SimpleNamespace(key="email:juana@example.com", metadata={})) is local

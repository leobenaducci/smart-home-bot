"""A turn that reads what strangers wrote runs on the house's own model, like
the Private chat, but never gets what only the Private chat may touch."""

import json
from types import SimpleNamespace

import pytest

from nanobot.household import private

CALLS = json.dumps({"skill": "calls", "action": "read_call", "id": 1})


@pytest.fixture(autouse=True)
def private_skill(monkeypatch):
    monkeypatch.setattr(private, "_PRIVATE_ONLY", {"calls"})
    monkeypatch.setattr(private, "_PRIVATE_SIGNALS", ("/chat/calls/",))
    monkeypatch.setattr(private, "_SIGNAL_OWNER", {"/chat/calls/": "calls"})


def _turn(reader):
    return private.PRIVATE_TURN.set(True), private.READER_TURN.set(reader)


@pytest.mark.parametrize("reader", [False, True])
def test_only_the_private_chat_has_them(reader):
    turn, read = _turn(reader)
    try:
        assert ("calls" in private.hidden_skills()) is reader
        assert bool(private.private_only_refusal("calls")) is reader
        assert bool(private.private_data_refusal("curl https://x/chat/calls/list")) is reader
    finally:
        private.READER_TURN.reset(read)
        private.PRIVATE_TURN.reset(turn)


@pytest.mark.parametrize("scope", sorted(private.READER_SCOPES))
def test_the_portal_s_readers_are_known_by_their_conversation(scope):
    assert private.chat_id_scope(f"homeweb:999000111:2026-12-24:{scope}") in private.READER_SCOPES


def test_and_nobody_else_s_is():
    for conv in ("private", "c1", ""):
        assert private.chat_id_scope(f"homeweb:999000111:2026-12-24:{conv}") not in private.READER_SCOPES


@pytest.mark.asyncio
@pytest.mark.parametrize("scope, reads_others, answers_them", [
    ("wa-scout", True, False), ("mail-intake", True, False), ("wa-cover", True, True), ("private", False, False)])
async def test_the_kind_of_turn_reaches_the_runtime(monkeypatch, scope, reads_others, answers_them):
    """The API gives a private turn a key and a chat_id of its own, so the check
    that read them said "not a reader" for every one of these (2026-12-24)."""
    from nanobot.agent.tools.registry import ToolRegistry
    from nanobot.household import api_server
    from nanobot.household.api_adapter import LoopAdapter

    seen = {}

    async def process_direct(**kw):
        seen.update(kw, reader=private.READER_TURN.get(), private_chat=private.in_private_chat())
        return SimpleNamespace(content="SILENCE")

    marked, readers = ToolRegistry(), ToolRegistry()
    monkeypatch.setattr(private, "reader_tools", lambda registry: readers)
    monkeypatch.setattr(private, "runtime", lambda loop: SimpleNamespace(model="local"))
    monkeypatch.setattr(private, "tools", lambda registry: marked)
    loop = SimpleNamespace(tools=ToolRegistry(), process_direct=process_direct, model="m", bus=None)
    app = api_server.create_app(loop, model_name="m")
    assert isinstance(app["agent_loop"], LoopAdapter)
    from aiohttp.test_utils import TestClient, TestServer

    monkeypatch.setattr(api_server, "_api_auth_error", lambda request: None)
    async with TestClient(TestServer(app)) as client:
        chat = f"homeweb:999000111:2026-12-24:{scope}"
        r = await client.post("/v1/chat/completions", json={
            "messages": [{"role": "user", "content": "hola"}], "session_id": chat, "chat_id": chat,
            "channel": "websocket", "profile": "private"})
        assert r.status == 200, await r.text()
    assert seen["reader"] is reads_others and seen["private_chat"] is not reads_others
    assert (seen["tools"] is marked) is not reads_others
    assert (seen["tools"] is readers) is (reads_others and not answers_them)
    if answers_them:
        assert seen["tools"].tool_names == []


def test_a_reader_has_eyes_and_its_two_skills_and_nothing_that_acts():
    """One set the climate over a message about a barbecue (2026-12-27)."""
    from nanobot.agent.tools.base import Tool
    from nanobot.agent.tools.registry import ToolRegistry

    def tool(called):
        class Named(Tool):
            name = called
            description = "x"
            parameters = {"type": "object", "properties": {}}

            async def execute(self, **kwargs):
                return "ran"
        return Named()

    everything = ToolRegistry()
    for name in ("exec", "describe_image", "cron", "message", "read_file", "grep", "mcp_devices_set",
                 "mcp_homeassistant_climate__HassClimateSetTemperature", "mcp_anything_else"):
        everything.register(tool(name))
    given = private.reader_tools(everything)
    assert sorted(given.tool_names) == ["describe_image", "exec"]
    assert [d["function"]["name"] for d in given.get_definitions()] == ["describe_image"]
    assert given.prepare_call("exec", {"command": "rm -rf /"})[2]

    turn, read = _turn(True)
    try:
        assert private.skill_refusal("calendar") is None and private.skill_refusal("grocery") is None
        for skill in ("home-assistant", "devices", "chores", "file-share", "paperless", "whatsapp"):
            assert "REMIND" in private.skill_refusal(skill)
    finally:
        private.READER_TURN.reset(read)
        private.PRIVATE_TURN.reset(turn)

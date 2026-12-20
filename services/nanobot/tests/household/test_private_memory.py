"""The Private chat's own memory (household.private_memory, docs/private-space.md).

Both memories in a private turn, the private one nowhere else: kept outside the
workspace, written only by a private turn, a private session's compaction in
its own journal, compacted on the private runtime or not at all, and no tool
in an ordinary turn reaching it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from agent.conftest import make_provider

from nanobot.bus.queue import MessageBus
from nanobot.household import private, private_memory
from nanobot.household.loop import HouseholdAgentLoop

KEY = "private:c:0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def memdir(tmp_path, monkeypatch):
    d = tmp_path / "data" / "private-memory"
    monkeypatch.setenv("NANOBOT_PRIVATE_MEMORY_DIR", str(d))
    return d


@pytest.fixture
def in_private():
    token = private.PRIVATE_TURN.set(True)
    yield
    private.PRIVATE_TURN.reset(token)


def _loop(tmp_path):
    provider = make_provider(default_model="m")
    provider.provider_name = "custom"
    return HouseholdAgentLoop(bus=MessageBus(), provider=provider,
                              workspace=tmp_path / "ws", model="m", context_window_tokens=128_000)


# -- the tool -----------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_tool_remembers_lists_and_forgets(in_private, memdir):
    tool = private_memory.PrivateMemoryTool()
    assert "Remembered" in await tool.execute(action="remember", text="Tomi's  bank is Banco Uno")
    assert "Already" in await tool.execute(action="remember", text="tomi's bank is banco uno")
    await tool.execute(action="remember", text="Mora pays the rent on the 5th")
    listed = await tool.execute(action="list")
    assert "Banco Uno" in listed and "rent" in listed
    assert (memdir / "memory" / "MEMORY.md").exists()
    assert "Forgot 1 entry" in await tool.execute(action="forget", text="banco uno")
    assert "Banco Uno" not in await tool.execute(action="list")
    assert "Nothing matched" in await tool.execute(action="forget", text="nothing like it")


@pytest.mark.asyncio
async def test_the_tool_refuses_outside_a_private_turn(memdir):
    out = await private_memory.PrivateMemoryTool().execute(action="remember", text="x")
    assert out.startswith("Error") and not (memdir / "memory" / "MEMORY.md").exists()


def test_the_memory_is_held_to_its_size(in_private):
    for i in range(60):
        private_memory.remember(f"fact {i} " + "x" * 300)
    text = private_memory.store().read_memory()
    assert len(text) <= private_memory.MAX_MEMORY_CHARS + 200
    assert "fact 59" in text and "fact 0 " not in text  # the oldest went first


def test_it_is_offered_in_a_private_turn_only(tmp_path):
    loop = _loop(tmp_path)
    assert not loop.tools.has("private_memory")
    assert private.tools(loop.tools).has("private_memory")


# -- where it lives -----------------------------------------------------------

def test_it_never_lives_in_the_workspace(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    monkeypatch.setenv("NANOBOT_PRIVATE_MEMORY_DIR", str(ws / "memory" / "private"))
    with pytest.raises(RuntimeError, match="workspace"):
        private_memory.store(ws)


def test_ordinary_tools_are_refused_its_files_and_the_session_store():
    for args in ({"path": "/home/nanobot/.nanobot/private-memory/memory/MEMORY.md"},
                 {"command": "sqlite3 ~/.nanobot/sessions/x/sessions.sqlite3 .dump"}):
        assert private.private_data_refusal(json.dumps(args))
    private.note_private_only(SimpleNamespace(list_skills=lambda **_: []))  # a rebuild keeps them
    assert private.private_data_refusal("cat private-memory/memory/history.jsonl")
    token = private.PRIVATE_TURN.set(True)
    try:
        assert private.private_data_refusal("cat private-memory/memory/MEMORY.md") is None
    finally:
        private.PRIVATE_TURN.reset(token)


# -- what a private turn reads ------------------------------------------------

def test_the_prompt_block_has_facts_and_summaries(in_private):
    assert private_memory.prompt_block() == ""
    private_memory.remember("Pili's allowance is 2000 a month")
    private_memory.store().append_history("Talked about the car loan", session_key=KEY)
    block = private_memory.prompt_block()
    assert block.startswith("# Private memory")
    assert "allowance" in block and "car loan" in block


@pytest.mark.asyncio
async def test_a_private_turn_reads_both_memories_and_an_ordinary_one_only_its_own(tmp_path):
    loop = _loop(tmp_path)
    loop.context.memory.write_memory("Ordinary: Nico likes tea.\n")
    token = private.PRIVATE_TURN.set(True)
    try:
        private_memory.remember("Private: the savings are in Banco Dos")
    finally:
        private.PRIVATE_TURN.reset(token)

    seen: list[str] = []

    async def chat(**kw):
        from nanobot.providers.base import LLMResponse

        seen.append(json.dumps(kw.get("messages"), default=str))
        return LLMResponse(content="ok", tool_calls=[])

    loop.provider.chat_with_retry = loop.provider.chat_stream_with_retry = chat
    from nanobot.session.manager import SessionPolicy

    token = private.PRIVATE_TURN.set(True)
    try:
        await loop.process_direct("where are the savings?", session_key=KEY, channel="api",
                                  chat_id="private", runtime=loop.llm_runtime(),
                                  _session_policy=SessionPolicy(persist=True, log_content=False))
    finally:
        private.PRIVATE_TURN.reset(token)
    assert "Banco Dos" in seen[-1] and "Nico likes tea" in seen[-1]

    await loop.process_direct("hello", session_key="api:homeweb:999000111:2026-12-08",
                              channel="api", chat_id="homeweb:999000111:2026-12-08")
    assert "Banco Dos" not in seen[-1] and "Nico likes tea" in seen[-1]


# -- compaction ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_private_sessions_compaction_goes_to_the_private_journal(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    router = loop.consolidator
    assert isinstance(router, private_memory.ConsolidatorRouter)
    assert loop.auto_compact.consolidator is router
    calls: list[tuple[str, str]] = []

    def spy(which):
        async def summarize(*a, session_key=None, **kw):
            calls.append((which, session_key))
        return summarize

    monkeypatch.setattr(router._shared, "summarize_transcript", spy("shared"))
    monkeypatch.setattr(router.private(), "summarize_transcript", spy("private"))
    await router.summarize_transcript([], None, runtime=None, session_key=KEY)
    await router.summarize_transcript([], None, runtime=None, session_key="api:x")
    assert calls == [("private", KEY), ("shared", "api:x")]
    assert router.private().store.memory_dir != loop.context.memory.memory_dir
    assert router.store is loop.context.memory  # /dream-log still reads the ordinary one


@pytest.mark.asyncio
async def test_a_private_session_is_never_compacted_on_the_default_model(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    session = SimpleNamespace(key=KEY, metadata={})

    def unavailable(_loop, config=None):
        raise private.PrivateUnavailable("no local model")

    monkeypatch.setattr(private, "runtime", unavailable)
    with pytest.raises(ValueError, match="private session"):
        await loop.runtime_for_session(session)
    sentinel = object()
    monkeypatch.setattr(private, "runtime", lambda _loop, config=None: sentinel)
    assert await loop.runtime_for_session(session) is sentinel


# -- idle compaction, which feeds the ordinary memory ---------------------------

@pytest.mark.asyncio
async def test_idle_compaction_leaves_private_and_stale_sessions_alone(tmp_path):
    from datetime import datetime, timedelta

    loop = _loop(tmp_path)
    asked: list[str] = []

    async def resolve(session):
        asked.append(session.key)
        return "rt"

    resolve_idle = private_memory._idle_resolver(resolve)
    fresh = SimpleNamespace(key="api:homeweb:999000111:2026-12-15", updated_at=datetime.now())
    assert await resolve_idle(fresh) == "rt"
    for session in (SimpleNamespace(key=KEY, updated_at=datetime.now()),
                    SimpleNamespace(key="api:homeweb:999000111:2026-08-01",
                                    updated_at=datetime.now() - timedelta(days=30))):
        with pytest.raises(ValueError):
            await resolve_idle(session)
    assert asked == [fresh.key]
    # And the loop's own idle scan goes through it.
    seen = []

    async def fake_check(schedule, resolve_runtime, *a, **kw):
        seen.append(resolve_runtime)

    loop.auto_compact.check_expired = fake_check
    private_memory.install(loop)
    await loop.auto_compact.check_expired(None, resolve)
    with pytest.raises(ValueError):
        await seen[0](SimpleNamespace(key=KEY, updated_at=datetime.now()))

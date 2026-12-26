"""household D2: standing context, Recent History, contextBlockLimit (through process_direct)."""

from __future__ import annotations

import pytest
from agent.conftest import make_provider

from nanobot.bus.queue import MessageBus
from nanobot.config.schema import Config
from nanobot.household import standing_context
from nanobot.household.context_extras import STANDING_KEY, limit_history, take_standing
from nanobot.household.loop import HouseholdAgentLoop
from nanobot.household.runtime import RUNTIME
from nanobot.providers.base import LLMResponse

@pytest.fixture(autouse=True)
def _sizes_do_not_depend_on_the_tokenizer(monkeypatch):
    """The tokenizer loads in the background, and sizes change when it is in."""
    monkeypatch.setattr("nanobot.utils.helpers.estimate_message_tokens",
                        lambda m: len(str(m.get("content"))) // 2 + 4)


KEY = "websocket:homeweb:999000111:space-garden:2026-11-17"


def _loop(tmp_path):
    provider = make_provider(default_model="cheap")
    provider.provider_name = "custom"
    sent: list[list[dict]] = []

    async def chat(**kw):
        sent.append(kw["messages"])
        return LLMResponse(content="ok")

    provider.chat_with_retry = provider.chat_stream_with_retry = provider.chat = chat
    loop = HouseholdAgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path,
                              model="cheap", context_window_tokens=128_000)
    return loop, sent


def _text(message):
    content = message["content"]
    return content if isinstance(content, str) else " ".join(b.get("text", "") for b in content)


PERSONA = "You are the garden helper for Mora. Answer like a gardener."


@pytest.mark.asyncio
async def test_standing_context_reaches_every_turn_but_is_never_stored(tmp_path):
    loop, sent = _loop(tmp_path)
    for word in ("roses?", "tulips?"):
        await loop.process_direct(standing_context.wrap(PERSONA) + "\nWhat about " + word,
                                  session_key=KEY, channel="websocket", chat_id=KEY.split(":", 1)[1])
    for messages in sent:
        assert PERSONA in messages[0]["content"]  # system prompt, every turn
        assert all(PERSONA not in _text(m) for m in messages[1:])
    session = await loop.sessions.state.read(KEY)
    stored = [m for m in session.messages if m["role"] == "user"]
    assert len(stored) == 2 and all(PERSONA not in _text(m) and "[[[" not in _text(m) for m in stored)
    assert "What about tulips?" in _text(stored[-1])
    assert PERSONA in session.metadata[STANDING_KEY]


@pytest.mark.asyncio
async def test_a_turn_without_one_reuses_the_remembered_copy(tmp_path):
    loop, sent = _loop(tmp_path)
    await loop.process_direct(standing_context.wrap(PERSONA) + "\nhello", session_key=KEY,
                              channel="websocket", chat_id=KEY.split(":", 1)[1])
    await loop.process_direct("and now?", session_key=KEY, channel="websocket", chat_id=KEY.split(":", 1)[1])
    assert PERSONA in sent[-1][0]["content"]


@pytest.mark.asyncio
async def test_recent_history_is_this_sessions_own_and_not_persisted(tmp_path):
    loop, sent = _loop(tmp_path)
    memory = loop.context.memory
    memory.append_history("Tomi asked to water the ferns on Fridays.", session_key=KEY)
    memory.append_history("Paula booked the dentist.", session_key="whatsapp:5491100000000")
    await _say(loop, "remind me what we said")
    system = sent[-1][0]["content"]
    assert "# Recent History" in system and "ferns" in system and "dentist" not in system
    # not in the message: gone from it next turn, it changed what was already sent
    assert "Recent History" not in _text(sent[-1][-1])
    session = await loop.sessions.state.read(KEY)
    assert all("Recent History" not in _text(m) for m in session.messages)


async def _say(loop, text):
    await loop.process_direct(text, session_key=KEY, channel="websocket", chat_id=KEY.split(":", 1)[1])


def _only_grew(sent):
    """Each request starts with all of the one before it (Claude refuses its
    own thinking otherwise)."""
    for before, after in zip(sent, sent[1:], strict=False):
        for i, message in enumerate(before):
            assert (after[i]["role"], after[i]["content"]) == (message["role"], message["content"]), i


OTHER = "You are the kitchen helper for Mora. Answer like a cook."


@pytest.mark.asyncio
async def test_a_running_chat_only_grows_at_its_end(tmp_path, monkeypatch):
    from nanobot.household import loop as household_loop

    loop, sent = _loop(tmp_path)
    build = HouseholdAgentLoop._household_build_turn

    async def planned(self, ctx):
        if "several" in str(ctx.msg.content):
            ctx.attributes[household_loop.NOTE_ATTR] = "Mode: first the plan."
        await build(self, ctx)

    monkeypatch.setattr(HouseholdAgentLoop, "_household_build_turn", planned)
    loop.context.memory.append_history("Tomi asked to water the ferns.", session_key=KEY)
    await _say(loop, "[An event] good morning")                    # opened by an event: no block
    await _say(loop, standing_context.wrap(PERSONA) + "\nroses?")  # the person writes: one arrives
    await _say(loop, standing_context.wrap(PERSONA) + "\ndo several things")
    await _say(loop, standing_context.wrap(PERSONA) + "\nand tulips?")
    await _say(loop, standing_context.wrap(OTHER) + "\nsoup?")
    await _say(loop, "[An event] dinner time")
    await _say(loop, standing_context.wrap(PERSONA) + "\nback to the roses")
    _only_grew(sent)

    said = [_text(m) for m in sent[-1] if m["role"] == "user"]
    assert [PERSONA in t for t in said] == [False, True, False, False, False, False, True]
    assert [OTHER in t for t in said] == [False, False, False, False, True, False, False]
    assert ["first the plan" in t for t in said] == [False, False, True, False, False, False, False]
    # what the person reads back has none of it
    from nanobot.runtime_context import public_history_messages

    session = await loop.sessions.state.read(KEY)
    public = " ".join(_text(m) for m in public_history_messages(session.messages))
    assert "roses?" in public and PERSONA not in public and "first the plan" not in public


@pytest.mark.asyncio
async def test_a_compacted_chat_begins_with_the_newest_block(tmp_path):
    loop, sent = _loop(tmp_path)
    await _say(loop, "[An event] good morning")
    await _say(loop, standing_context.wrap(PERSONA) + "\nroses?")
    assert PERSONA not in sent[-1][0]["content"]
    session = await loop.sessions.state.read(KEY)
    session.last_archived = len(session.messages)
    _, standing = take_standing(session, "and now?")
    assert PERSONA in standing.system and not standing.update


@pytest.mark.asyncio
async def test_a_summary_is_asked_for_without_the_old_thinking(tmp_path):
    from nanobot.providers.base import GenerationSettings

    loop, sent = _loop(tmp_path)
    loop.provider.generation = GenerationSettings()
    await _say(loop, "roses?")
    session = await loop.sessions.state.read(KEY)
    session.messages[-1]["thinking_blocks"] = [{"type": "thinking", "thinking": "", "signature": "s1"}]
    runtime = await loop.runtime_for_session(session)
    await loop.consolidator.archive_session(session, archive_end=len(session.messages), runtime=runtime)
    assert "roses?" in str(sent[-1]) and len(sent) == 2
    assert "s1" not in str(sent[-1]) and "s1" in str(session.messages)


def test_a_chat_from_before_blocks_were_pinned_keeps_its_system_prompt():
    from nanobot.session.manager import Session

    session = Session(key=KEY, metadata={STANDING_KEY: standing_context.wrap(PERSONA)})
    session.add_message("user", "roses?")
    session.add_message("assistant", "Yes.")
    assert take_standing(session, "more?")[1].system.strip() == PERSONA
    _, standing = take_standing(session, standing_context.wrap(OTHER) + "\nsoup?")
    assert standing.system.strip() == PERSONA and OTHER in standing.update


def test_an_update_the_limit_dropped_is_said_again():
    from nanobot.session.manager import Session

    session = Session(key=KEY)
    session.add_message("user", "[An event] good morning")
    session.add_message("assistant", "Hello.")
    _, standing = take_standing(session, standing_context.wrap(PERSONA) + "\nroses?")
    session.add_message("user", "roses?\n\n" + standing.update)
    session.add_message("assistant", "Yes.")
    assert not take_standing(session, "more?", 4000)[1].update
    for i in range(40):
        session.add_message("user", f"question {i} " + "word " * 100)
        session.add_message("assistant", f"answer {i} " + "word " * 100)
    assert PERSONA in take_standing(session, "more?", 4000)[1].update


def test_the_limit_cuts_in_steps_not_every_turn():
    history, fronts = [], []
    for i in range(120):
        history += [{"role": "user", "content": f"question {i} " + "word " * 40},
                    {"role": "assistant", "content": f"answer {i} " + "word " * 40}]
        kept = limit_history(history, 12000)
        assert kept[-1] is history[-1]
        fronts.append(kept[0]["content"][:14])
    moves = sum(a != b for a, b in zip(fronts, fronts[1:], strict=False))
    assert 3 < moves < 20                       # it was one a turn


def test_context_block_limit_keeps_the_newest_history():
    history = []
    for i in range(40):
        history += [{"role": "user", "content": f"question {i} " + "x" * 400},
                    {"role": "assistant", "content": f"answer {i} " + "y" * 400}]
    kept = limit_history(history, 1000)
    assert kept and kept[-1] is history[-1] and kept[0]["role"] == "user" and len(kept) < 20
    assert limit_history(history, None) is history


@pytest.mark.asyncio
async def test_context_block_limit_applies_to_the_turn(tmp_path):
    loop, sent = _loop(tmp_path)
    RUNTIME.config = Config.model_validate({"agents": {"defaults": {
        "model": "cheap", "provider": "custom", "contextBlockLimit": 600}}})
    for i in range(8):
        await loop.process_direct(f"message {i} " + "z" * 600, session_key="telegram:tomi",
                                  channel="telegram", chat_id="tomi")
    from nanobot.utils import helpers

    history = sent[-1][1:-1]                    # between the system prompt and this turn's message
    assert 0 < len(history) < 14 and sum(map(helpers.estimate_message_tokens, history)) <= 600


@pytest.mark.asyncio
async def test_every_turn_tells_the_model_the_time_and_who_is_answering(tmp_path):
    import datetime

    loop, sent = _loop(tmp_path)
    await loop.process_direct("what do I have today?", session_key=KEY, channel="websocket",
                              chat_id=KEY.split(":", 1)[1])
    user = _text(sent[-1][-1])
    assert "Current Time: " + datetime.date.today().isoformat() in user
    assert "Model: cheap" in user
    # Upstream keeps each turn's runtime context with that message and replays
    # it unchanged (prompt-cache stability), so an earlier message keeps the
    # time it was sent at; the newest message carries the current one.
    assert user.count("Current Time: ") == 1


def test_the_time_line_is_the_forks():
    import datetime as dt
    from zoneinfo import ZoneInfo

    from nanobot.household.turn_facts import current_time_str

    now = dt.datetime(2026, 11, 22, 10, 5, tzinfo=ZoneInfo("America/Santiago"))
    assert current_time_str("America/Santiago", now) == \
        "2026-11-22 10:05 (Sunday) (America/Santiago, UTC-03:00)"

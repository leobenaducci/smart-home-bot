"""Deleting a message from the chat deletes it from what the model reads.

The portal removes a message from the history a person sees; this is the other
half -- the session the next turn is built from. A message gone from the screen
and still quotable by Alfred is the failure this exists for, so every test here
reads the session back from the store, not from the object it edited.

What has to hold:

- the message is **gone**, not replaced by a marker;
- an assistant message that made tool calls takes its results with it -- a
  result whose call is gone is a 400 on the next turn;
- the last match wins, and a message that is not there changes nothing;
- a conversation is deleted outright.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from nanobot.household.api_server import _message_text
from nanobot.household.session_redact import delete_conversation, redact_message
from nanobot.session.manager import Session, SessionManager

KEY = "private:c:0123456789abcdef0123456789abcdef"


def seeded(tmp_path: Path) -> SessionManager:
    mgr = SessionManager(tmp_path)
    s = Session(key=KEY)
    for role, text in [
        ("user", "la clave del wifi es tortuga-azul-42"),
        ("assistant", "anotada."),
        ("user", "¿qué hay para cenar?"),
        ("assistant", "tallarines."),
        ("user", "la clave del wifi es tortuga-azul-42"),
        ("assistant", "ya la tenía."),
    ]:
        s.add_message(role, text)
    mgr.save(s)
    return mgr


def texts(mgr: SessionManager) -> list[str]:
    s = asyncio.run(mgr.state.read(KEY))
    return [_message_text(m) for m in (s.messages if s else [])]


def run(coro):
    return asyncio.run(coro)


def test_a_deleted_message_is_gone_not_marked(tmp_path):
    mgr = seeded(tmp_path)

    async def go():
        return await redact_message(mgr, KEY, "tallarines.", "assistant", _message_text)

    assert run(go())["removed"] == 1
    left = texts(SessionManager(tmp_path))          # a fresh reader: what is on disk
    assert "tallarines." not in left
    assert not any("deleted" in t for t in left)
    assert len(left) == 5


def test_the_last_match_is_the_one_removed(tmp_path):
    mgr = seeded(tmp_path)

    async def go():
        return await redact_message(mgr, KEY, "tortuga-azul-42", "user", _message_text)

    run(go())
    left = texts(SessionManager(tmp_path))
    assert left.count("la clave del wifi es tortuga-azul-42") == 1
    assert left[-1] == "ya la tenía."
    assert left[0] == "la clave del wifi es tortuga-azul-42"


def test_a_message_the_session_never_had_changes_nothing(tmp_path):
    mgr = seeded(tmp_path)

    async def go():
        return await redact_message(mgr, KEY, "nunca dije esto", "user", _message_text)

    assert run(go())["removed"] == 0
    assert len(texts(SessionManager(tmp_path))) == 6


def test_the_wrong_role_does_not_match(tmp_path):
    mgr = seeded(tmp_path)

    async def go():
        return await redact_message(mgr, KEY, "tallarines.", "user", _message_text)

    assert run(go())["removed"] == 0


def test_tool_results_leave_with_the_call_that_asked_for_them(tmp_path):
    mgr = SessionManager(tmp_path)
    s = Session(key=KEY)
    s.add_message("user", "¿a qué hora llega Mora?")
    s.messages.append({"role": "assistant", "content": "lo busco en el calendario",
                       "tool_calls": [{"id": "c1", "type": "function",
                                       "function": {"name": "calendar", "arguments": "{}"}}]})
    s.messages.append({"role": "tool", "tool_call_id": "c1", "content": "Mora 18:40"})
    s.add_message("assistant", "a las 18:40.")
    mgr.save(s)

    async def go():
        return await redact_message(mgr, KEY, "lo busco en el calendario", "assistant",
                                    _message_text)

    assert run(go())["removed"] == 2
    got = asyncio.run(SessionManager(tmp_path).state.read(KEY)).messages
    assert [m["role"] for m in got] == ["user", "assistant"]
    assert not any(m.get("tool_call_id") == "c1" for m in got)


def test_a_conversation_is_deleted_outright(tmp_path):
    mgr = seeded(tmp_path)

    async def go():
        return await delete_conversation(mgr, KEY)

    assert run(go())["deleted"] is True
    assert asyncio.run(SessionManager(tmp_path).state.read(KEY)) is None

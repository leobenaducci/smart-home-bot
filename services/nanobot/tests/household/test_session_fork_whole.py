"""A project copied whole: the copy remembers what the original does.

``whole`` has no anchor to look for -- the words on the screen may be long gone
from the session -- and what was summarised stays summarised, so the copy is not
sent a conversation the original no longer sends.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from nanobot.household.api_server import _message_text
from nanobot.household.session_fork import ForkError, fork_session
from nanobot.session.manager import Session, SessionManager

SOURCE, TARGET = "websocket:homeweb:999000111:2026-12-01:arq:1", "websocket:homeweb:999000111:2026-12-27:arq:2"


def seeded(tmp_path: Path, summary: bool = False) -> SessionManager:
    mgr = SessionManager(tmp_path)
    s = Session(key=SOURCE)
    for role, text in [("user", "un brazo"), ("assistant", "listo"), ("user", "más grande"), ("assistant", "ya")]:
        s.add_message(role, text)
    if summary:
        s.commit_summary_checkpoint("Un brazo de tres piezas.", insert_at=2)
    mgr.save(s)
    return mgr


def stored(tmp_path: Path, key: str = TARGET) -> Session:
    """What is on disk, by a reader of its own: a manager belongs to one loop."""
    return asyncio.run(SessionManager(tmp_path).state.read(key))


def test_all_of_it_without_an_anchor(tmp_path):
    mgr = seeded(tmp_path)
    out = asyncio.run(fork_session(mgr, SOURCE, TARGET, "", "user", _message_text, True))
    assert out["kept"] == 4
    assert [_message_text(m) for m in stored(tmp_path).messages] == ["un brazo", "listo", "más grande", "ya"]
    assert len(stored(tmp_path, SOURCE).messages) == 4


def test_what_was_summarised_stays_summarised(tmp_path):
    mgr = seeded(tmp_path, summary=True)
    source = stored(tmp_path, SOURCE)
    asyncio.run(fork_session(mgr, SOURCE, TARGET, "", "user", _message_text, True))
    new = stored(tmp_path)
    assert new.last_consolidated == source.last_consolidated == 2
    assert new.metadata["_last_summary"]["text"] == "Un brazo de tres piezas."
    assert [m["content"] for m in new.get_history()] == [m["content"] for m in source.get_history()]


def test_the_two_go_their_own_way(tmp_path):
    mgr = seeded(tmp_path)

    async def go():
        await fork_session(mgr, SOURCE, TARGET, "", "user", _message_text, True)
        draft = await mgr.state.get(TARGET)
        draft.add_message("user", "con base")
        await mgr.state.finish_turn(draft)
        with pytest.raises(ForkError) as again:
            await fork_session(mgr, SOURCE, TARGET, "", "user", _message_text, True)
        return again.value.status

    assert asyncio.run(go()) == 409
    assert len(stored(tmp_path).messages) == 5
    assert len(stored(tmp_path, SOURCE).messages) == 4


def test_nothing_there_is_said_as_such(tmp_path):
    with pytest.raises(ForkError) as e:
        asyncio.run(fork_session(SessionManager(tmp_path), SOURCE, TARGET, "", "user", _message_text, True))
    assert e.value.status == 404

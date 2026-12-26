"""A long message is classified, not labelled by its length.

`long` tells a turn to plan 3-8 steps. Given to every message past 600
characters without asking the classifier, it made a cron job that is one
`curl` plan a single step (four plan calls), and a message explaining a
correction re-read two chores in sixteen (2026-11-29/30).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from nanobot.household.classify import TurnClassifier


class _Provider:
    def __init__(self, answer=None, exc=None, delay=0.0):
        self.answer, self.exc, self.delay, self.calls = answer, exc, delay, 0

    async def chat(self, **kw):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return SimpleNamespace(content=self.answer)


LONG = "Run exec with this exact command and report the result. " * 30  # ~1700 chars


@pytest.mark.asyncio
async def test_a_long_message_is_asked_about_like_any_other():
    p = _Provider('{"label": "action", "reason": "one command"}')
    got = await TurnClassifier(p, "m", timeout_s=1.0).classify(LONG)
    assert p.calls == 1
    assert (got.label, got.source) == ("action", "model")


@pytest.mark.asyncio
async def test_a_dead_classifier_still_treats_a_long_message_as_work():
    got = await TurnClassifier(_Provider(exc=RuntimeError("down")), "m").classify(LONG)
    assert (got.label, got.source) == ("long", "default")


@pytest.mark.asyncio
async def test_a_slow_one_too_and_a_short_message_stays_an_action():
    slow = TurnClassifier(_Provider('{"label": "chat"}', delay=0.5), "m", timeout_s=0.05)
    assert (await slow.classify(LONG)).label == "long"
    assert (await slow.classify("prendé la luz")).label == "action"


@pytest.mark.asyncio
async def test_an_unreadable_answer_falls_back_the_same_way():
    c = TurnClassifier(_Provider("no idea"), "m")
    assert (await c.classify(LONG)).label == "long"
    assert (await c.classify("hola")).label == "action"


def test_attachments_still_skip_the_model():
    got = TurnClassifier(_Provider(), "m").fast_path("mirá esto", attachments=1)
    assert got is not None and got.label == "complex"


async def test_the_classifier_alone_asks_the_houses_own_server_not_to_think(monkeypatch):
    monkeypatch.setenv("NANOBOT_HOUSEHOLD", "1")
    from types import SimpleNamespace

    from nanobot.household.compat_retries import LOCAL_EFFORT_NONE, sends_effort_none

    local, cloud = SimpleNamespace(name="programmer_local"), SimpleNamespace(name="custom")
    seen = []

    class Provider:
        async def chat(self, **kw):
            seen.append((sends_effort_none(local), sends_effort_none(cloud)))
            return SimpleNamespace(content='{"label": "action", "reason": "x"}')

    got = await TurnClassifier(Provider(), "m").classify("prende la luz")
    assert got.source == "model" and seen == [(True, False)]
    assert not sends_effort_none(local) and LOCAL_EFFORT_NONE.get() is False

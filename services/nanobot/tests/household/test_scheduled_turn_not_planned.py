"""A turn a cron job started is never told to plan (nightly review #49).

The 06:05 wake-up -- "send X, then say Y" -- read as two actions, was planned
in two steps, and its first step said "call exec", which a plan step is never
given: the local model read files until its budget ran out and the message went
out 72 s late. A scheduled turn's text was settled when it was scheduled; it
runs in one turn with every tool, still routed for its model.
"""

import inspect
from types import SimpleNamespace

from nanobot.bus.events import InboundMessage
from nanobot.cron.session_turns import CRON_TRIGGER_META
from nanobot.household import loop as household_loop


def _msg(metadata):
    return InboundMessage(channel="homeweb", sender_id="u", chat_id="c", content="x", metadata=metadata)


def test_a_cron_turn_is_scheduled():
    meta = {CRON_TRIGGER_META: {"job_id": "wake-605", "run_id": "r1"}}
    assert household_loop._scheduled(_msg(meta))


def test_a_person_turn_is_not():
    assert not household_loop._scheduled(_msg({}))
    assert not household_loop._scheduled(SimpleNamespace(metadata=None))


def test_the_plan_note_is_withheld_from_scheduled_turns():
    src = inspect.getsource(household_loop)
    cond = src[src.index('route.label == "long"'):src.index("household_plan.MODE_NOTE")]
    assert "not _scheduled(ctx.msg)" in cond

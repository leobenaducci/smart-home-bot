"""household (#16): an escalation after an empty answer says so.

`llm:empty` measured 2026-11-30: 90 of 119 calls in seven days, on the two
DeepSeek thinking models through NanoGPT; 22 of the 30 affected turns recovered
inside the turn (the A3 nudge hook), 5 escalated, 3 ended empty. An escalation
is the household's last chance at an answer, and until now it handed the strong
model the same conversation the cheap one had been given: with nothing executed,
`continuation_messages` dropped the trailing assistant message and appended
nothing (`classify.py`, tools_ran=False), so the model that answered nothing
was asked nothing different.

The line exists already for the other shape -- an attempt whose tools did run
gets a bracketed instruction not to repeat them. This is the same rule for the
shape where no tool ran: the previous reply reached nobody, so act or answer.
"""

from nanobot.household.classify import continuation_messages


def test_an_escalation_after_an_empty_answer_tells_the_strong_model():
    history = [{"role": "user", "content": "apagá la luz"}]
    out = continuation_messages(history, "empty_final_response", tools_ran=False)

    assert len(out) == 2, out
    assert out[0] is history[0]
    carried = out[-1]
    assert carried["role"] == "user"
    assert carried["content"].startswith("[") and carried["content"].endswith("]")
    lowered = carried["content"].lower()
    assert "empty" in lowered
    assert "tool call" in lowered and "answer" in lowered


def test_an_empty_answer_that_ran_tools_keeps_the_old_line():
    # Tools ran: their results stay, and the instruction not to repeat them
    # is the one that already worked. Replacing it would lose that rule.
    history = [{"role": "user", "content": "apagá la luz"},
               {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
               {"role": "tool", "content": "ok"}]
    out = continuation_messages(history, "empty_final_response", tools_ran=True)

    assert len(out) == 4, out
    assert "Do not repeat calls that already ran" in out[-1]["content"]


def test_an_escalation_after_a_bad_invocation_is_unchanged():
    # Not this fix: a block that resolved to no call left a visible trace for
    # the person and the strong model sees the same request it was answered.
    history = [{"role": "user", "content": "apagá la luz"},
               {"role": "assistant", "content": '{"skill": "lights"}'}]
    out = continuation_messages(history, "bad_invocation", tools_ran=False)

    assert [m["role"] for m in out] == ["user"], out

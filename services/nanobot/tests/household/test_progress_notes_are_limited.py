"""Progress messages stop at three a turn.

On 2026-12-05 the Designer, unable to get an upload right, sent twenty notes
("Listo.", "Ya.", "Un momento.", then "." seven times), each a push to the
person's phone, before the repetition guard ended the turn: each note said
something different, so none of them repeated. A note past the third is
refused, and refused ones that keep coming end the turn.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from household.fork_compat import AgentRunSpec, AgentRunner
from nanobot.household import nudges
from nanobot.providers.base import LLMResponse, ToolCallRequest


async def _run(calls):
    provider = MagicMock()
    n = {"i": 0}

    async def chat_with_retry(*, messages, **kwargs):
        i = n["i"]; n["i"] += 1
        if kwargs.get("tools") is None:
            return LLMResponse(content="done", tool_calls=[], usage={})
        if i < len(calls):
            name, args = calls[i]
            return LLMResponse(content="", tool_calls=[ToolCallRequest(id=f"c{i}", name=name, arguments=args)])
        return LLMResponse(content="done", tool_calls=[], usage={})

    provider.chat_with_retry = chat_with_retry
    tools = MagicMock()
    tools.get_definitions.return_value = []
    tools.tool_names = ["message", "exec"]
    tools.has = lambda name: name in ("message", "exec")
    tools.execute = AsyncMock(return_value="ok")
    result = await AgentRunner(provider).run(AgentRunSpec(
        initial_messages=[{"role": "user", "content": "subí el archivo"}],
        tools=tools, model="test-model", max_iterations=60, max_tool_result_chars=16_000,
    ))
    sent = [c.args[0] for c in tools.execute.await_args_list if c.args and c.args[0] == "message"]
    return result, sent


@pytest.mark.asyncio
async def test_twenty_different_notes_reach_the_person_three_times_and_the_turn_ends():
    words = ["Listo.", "Ya.", "Un momento.", "Ya está.", "Preparado.", "Paso a la entrega."] * 4
    result, sent = await _run([("message", {"content": w}) for w in words])
    assert len(sent) == nudges.MAX_PROGRESS_NOTES
    assert result.stop_reason in ("completed", "repeated_tool_calls")


@pytest.mark.asyncio
async def test_a_file_or_another_chat_is_not_a_note():
    calls = [("message", {"content": f"foto {i}", "media": [f"/tmp/{i}.png"]}) for i in range(5)]
    calls += [("message", {"content": "aviso", "chat_id": f"other{i}"}) for i in range(3)]
    _, sent = await _run(calls)
    assert len(sent) == 8


def test_only_text_for_the_current_chat_counts():
    assert nudges.is_progress_note("message", {"content": "Listo."})
    assert not nudges.is_progress_note("message", {"content": "x", "media": ["a.png"]})
    assert not nudges.is_progress_note("message", {"content": "x", "buttons": [["Sí"]]})
    assert not nudges.is_progress_note("exec", {"command": "ls"})


@pytest.mark.asyncio
async def test_the_same_closing_message_reaches_the_person_once():
    """2026-12-05: a design turn sent its closing message about twenty times."""
    done = "Every step is done: the files are in your folder."
    with_file = [("message", {"content": done, "media": ["/tmp/a.step"]})] * 3
    result, sent = await _run(with_file + [("message", {"content": "  every step is DONE: the files are in your folder. "})] * 2)
    assert len(sent) == 2                       # once with the file, once without
    _, sent = await _run([("message", {"content": "aviso", "chat_id": c}) for c in ("a", "b", "a")])
    assert len(sent) == 2                       # another chat is another message; the repeat is not

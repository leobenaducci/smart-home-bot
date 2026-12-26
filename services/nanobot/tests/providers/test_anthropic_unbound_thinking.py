"""household: a thinking block refused as "bound to a different conversation" is dropped (with every thinking
block after it) and the request is sent once more; any other error is not retried."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from nanobot.providers.anthropic_provider import AnthropicProvider



@pytest.fixture(autouse=True)
def _nothing_refused_yet():
    AnthropicProvider._refused_thinking.clear()
    yield
    AnthropicProvider._refused_thinking.clear()


def _final_message_stub(text: str) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=3, output_tokens=2, cache_creation_input_tokens=None,
                                                 cache_read_input_tokens=None))


class _FakeAsyncStream:
    def __init__(self, chunks: list[SimpleNamespace]) -> None:
        self._chunks = list(chunks)
        self.get_final_message = AsyncMock(return_value=_final_message_stub("Hi"))

    async def __anext__(self) -> SimpleNamespace:
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)

REFUSAL = ("Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': "
           "'messages.1.content.0: Invalid `signature` in `thinking` block. The block is bound to a different "
           "conversation. Remove the block, or set `thinking.block_binding.prefix_mismatch_behavior` to "
           "\"drop_block\".'}}")

HISTORY = [
    {"role": "user", "content": "good morning prompt"},
    {"role": "assistant", "content": "", "thinking_blocks": [{"type": "thinking", "thinking": "a", "signature": "s1"}],
     "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "weather", "arguments": "{}"}}]},
    {"role": "tool", "tool_call_id": "t1", "name": "weather", "content": "sunny"},
    {"role": "assistant", "content": "Good morning, sunny today.",
     "thinking_blocks": [{"type": "thinking", "thinking": "b", "signature": "s2"}]},
    {"role": "user", "content": "thanks!"},
]


def _thinking(messages):
    return [(i, b["signature"]) for i, m in enumerate(messages) if isinstance(m.get("content"), list)
            for b in m["content"] if isinstance(b, dict) and b.get("type") == "thinking"]


def test_strip_drops_the_named_block_and_every_later_one() -> None:
    kwargs = {"messages": [
        {"role": "user", "content": [{"type": "text", "text": "q"}]},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "a", "signature": "s1"},
                                          {"type": "tool_use", "id": "t1", "name": "w", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}]},
        {"role": "assistant", "content": [{"type": "redacted_thinking", "data": "z"},
                                          {"type": "text", "text": "ok"}]},
    ]}
    out = AnthropicProvider._without_unbound_thinking(kwargs, Exception(REFUSAL))
    assert out is not None
    assert [b["type"] for b in out["messages"][1]["content"]] == ["tool_use"]
    assert [b["type"] for b in out["messages"][3]["content"]] == ["text"]
    assert kwargs["messages"][1]["content"][0]["type"] == "thinking"        # the caller's copy is untouched
    assert AnthropicProvider._without_unbound_thinking(kwargs, Exception("overloaded")) is None


@pytest.mark.asyncio
async def test_chat_retries_once_without_the_refused_thinking() -> None:
    provider = AnthropicProvider(api_key="sk-test")
    provider._client = MagicMock()
    ok = _final_message_stub("You're welcome")
    provider._client.messages.create = AsyncMock(side_effect=[Exception(REFUSAL), ok])
    r = await provider.chat(messages=list(HISTORY))
    assert r.content == "You're welcome" and r.finish_reason != "error"
    first, second = (c.kwargs["messages"] for c in provider._client.messages.create.await_args_list)
    assert len(_thinking(first)) == 2 and _thinking(second) == []


@pytest.mark.asyncio
async def test_chat_stream_retries_once_and_other_errors_are_not_retried() -> None:
    provider = AnthropicProvider(api_key="sk-test")
    provider._client = MagicMock()
    fake = _FakeAsyncStream([SimpleNamespace(type="content_block_delta",
                                             delta=SimpleNamespace(type="text_delta", text="You're welcome"))])
    fake.get_final_message = AsyncMock(return_value=_final_message_stub("You're welcome"))
    good = MagicMock()
    good.__aenter__ = AsyncMock(return_value=fake)
    good.__aexit__ = AsyncMock(return_value=None)
    bad = MagicMock()
    bad.__aenter__ = AsyncMock(side_effect=Exception(REFUSAL))
    bad.__aexit__ = AsyncMock(return_value=None)
    provider._client.messages.stream = MagicMock(side_effect=[bad, good])
    r = await provider.chat_stream(messages=list(HISTORY))
    assert r.content == "You're welcome"
    sent = [c.kwargs["messages"] for c in provider._client.messages.stream.call_args_list]
    assert len(sent) == 2 and _thinking(sent[1]) == []

    # anything else: one attempt, an error answer, as before
    other = MagicMock()
    other.__aenter__ = AsyncMock(side_effect=Exception("Error code: 529 - overloaded"))
    other.__aexit__ = AsyncMock(return_value=None)
    provider._client.messages.stream = MagicMock(return_value=other)
    r = await provider.chat_stream(messages=list(HISTORY))
    assert r.finish_reason == "error" and provider._client.messages.stream.call_count == 1


@pytest.mark.asyncio
async def test_what_was_refused_is_not_sent_again_and_newer_thinking_stays() -> None:
    provider = AnthropicProvider(api_key="sk-test")
    provider._client = MagicMock()
    ok = _final_message_stub("ok")
    provider._client.messages.create = AsyncMock(side_effect=[Exception(REFUSAL), ok, ok])
    await provider.chat(messages=list(HISTORY))
    # the history still holds s1 and s2; s3 was signed for one without them
    later = [*HISTORY, {"role": "assistant", "content": "You're welcome",
                        "thinking_blocks": [{"type": "thinking", "thinking": "c", "signature": "s3"}]},
             {"role": "user", "content": "and tomorrow?"}]
    await provider.chat(messages=later)
    sent = [c.kwargs["messages"] for c in provider._client.messages.create.await_args_list]
    assert len(sent) == 3                                       # one call, not a refusal and a retry
    assert [name for _, name in _thinking(sent[2])] == ["s3"]
    assert "Good morning, sunny today." in str(sent[2])         # only the thinking goes
    assert later[1]["thinking_blocks"][0]["signature"] == "s1"  # the history is left as it is


def test_the_log_says_what_changed() -> None:
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="WARNING", format="{message}")
    try:
        for tail in ("", " That setting requires the `x` value in the `anthropic-beta` header. The `system` prompt differs."):
            kwargs = {"messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "a", "signature": "s1"}, {"type": "text", "text": "ok"}]}]}
            AnthropicProvider._without_unbound_thinking(kwargs, Exception(REFUSAL.replace(".'}}", "." + tail + "'}}")))
    finally:
        logger.remove(sink)
    assert "(no reason given)" in lines[0] and "(The `system` prompt differs.)" in lines[1]

"""household: a thinking block refused as "bound to a different conversation" is dropped (with every thinking
block after it) and the request is sent once more; any other error is not retried."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from nanobot.providers.anthropic_provider import AnthropicProvider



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

"""household: a remote model that produces nothing gives up within the
first-output deadline, so a fallback can answer (NanoGPT, 2026-12-04)."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from nanobot.providers.openai_compat_provider import OpenAICompatProvider


def _chunk(content=None, finish=None):
    from openai.types.chat import ChatCompletionChunk
    return ChatCompletionChunk.model_validate({
        "id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": content},
                     "finish_reason": finish}]})


class _Stream:
    def __init__(self, chunks, gap):
        self._chunks, self._gap = list(chunks), gap

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._chunks:
            raise StopAsyncIteration
        await asyncio.sleep(self._gap)
        return self._chunks.pop(0)

    async def close(self):
        pass


def _provider(monkeypatch, api_base, stream, create_delay=0.0):
    monkeypatch.setenv("NANOBOT_FIRST_OUTPUT_TIMEOUT_S", "0.5")
    p = OpenAICompatProvider(api_key="k", api_base=api_base, default_model="m")

    async def create(**kw):
        await asyncio.sleep(create_delay)
        return stream

    p._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return p


async def _ask(p):
    t = time.monotonic()
    r = await p.chat_stream(messages=[{"role": "user", "content": "hi"}], model="m")
    return r, time.monotonic() - t


@pytest.mark.asyncio
async def test_keepalive_chunks_without_output_give_up(monkeypatch):
    p = _provider(monkeypatch, "https://gateway.example/v1", _Stream([_chunk()] * 50, 0.05))
    r, took = await _ask(p)
    assert r.finish_reason == "error" and r.error_kind == "timeout", r
    assert "no output within" in r.content and took < 1.5, (r.content, took)


@pytest.mark.asyncio
async def test_a_silent_request_gives_up(monkeypatch):
    p = _provider(monkeypatch, "https://gateway.example/v1", _Stream([], 0), create_delay=5)
    r, took = await _ask(p)
    assert r.error_kind == "timeout" and took < 1.5, (r, took)


@pytest.mark.asyncio
async def test_output_in_time_streams_on_past_the_deadline(monkeypatch):
    chunks = [_chunk("Ho")] + [_chunk("la")] * 8 + [_chunk(None, "stop")]
    p = _provider(monkeypatch, "https://gateway.example/v1", _Stream(chunks, 0.1))
    r, took = await _ask(p)
    assert r.finish_reason == "stop" and r.content.startswith("Hola"), r
    assert took > 0.5


@pytest.mark.asyncio
async def test_a_local_server_may_take_longer(monkeypatch):
    chunks = [_chunk()] * 12 + [_chunk("ok"), _chunk(None, "stop")]
    p = _provider(monkeypatch, "http://127.0.0.1:11438/v1", _Stream(chunks, 0.07))
    r, _ = await _ask(p)
    assert r.finish_reason == "stop" and r.content == "ok", r

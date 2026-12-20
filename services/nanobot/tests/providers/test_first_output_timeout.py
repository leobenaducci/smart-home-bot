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


@pytest.mark.asyncio
@pytest.mark.parametrize("base", ["http://everyday-local:8080/v1", "http://llm.home:8080/v1"])
async def test_a_server_named_on_the_household_network_may_take_longer(monkeypatch, base):
    """2026-12-06 review: the house's own model is reached by a container name,
    which the address rule did not count as local."""
    p = _provider(monkeypatch, base, _Stream([_chunk()] * 15 + [_chunk("hola", "stop")], 0.05))
    r, took = await _ask(p)
    assert r.finish_reason != "error" and took > 0.5, (r, took)


def test_a_reasoning_request_gets_a_longer_deadline(monkeypatch):
    from nanobot.providers import openai_compat_provider as P
    monkeypatch.setenv("NANOBOT_FIRST_OUTPUT_TIMEOUT_S", "30")
    assert P._first_output_timeout_s(None) == 30
    assert P._first_output_timeout_s("none") == 30
    assert P._first_output_timeout_s("high") == P._FIRST_OUTPUT_REASONING_S


@pytest.mark.asyncio
async def test_a_missed_deadline_takes_the_fallback_but_is_not_an_outage(monkeypatch):
    from nanobot.household import outages
    p = _provider(monkeypatch, "https://gateway.example/v1", _Stream([_chunk()] * 50, 0.05))
    r, _ = await _ask(p)
    assert r.error_code == "first_output_timeout"
    assert outages.FallbackProvider._should_fallback(r) and not outages.outage_shaped(r)


def test_out_of_credit_is_an_outage_although_it_is_a_400_invalid_request():
    """Anthropic's spent balance is a 400 `invalid_request_error`: request-shaped
    by its markers, but the model is unavailable, so a window must open."""
    from nanobot.household import outages
    from nanobot.providers.base import LLMResponse
    spent = LLMResponse(content="Your credit balance is too low to access the Anthropic API.",
                        finish_reason="error", error_status_code=400,
                        error_type="invalid_request_error")
    assert outages.outage_shaped(spent)
    bad_image = LLMResponse(content="upstream request failed: [invalid_request_error] invalid image",
                            finish_reason="error", error_status_code=400,
                            error_type="invalid_request_error")
    assert not outages.outage_shaped(bad_image), "a bad request still opens no window"

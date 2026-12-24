"""household: an account out of credit, a server that is not there, and the
rescue that answers (2026-12-24, 02:27-09:06: every hosted rescue went to the
account that was already empty, a turn made up to 180 calls before failing).

The servers here are real sockets, so what is tested is the whole path: the
SDKs' errors, the retry ladder, the chain and its windows, on the shipped
configs of a member's assistant and of the house.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from nanobot.config.schema import Config, ModelPresetConfig
from nanobot.household import outages, provider_status, routing, subagents
from nanobot.household.outage_store import SHARED_OUTAGES
from nanobot.providers.base import LLMProvider, LLMResponse
from nanobot.providers.factory import make_provider

ROOT = Path(__file__).resolve().parents[2]
CREDIT = {"type": "error", "error": {
    "type": "invalid_request_error",
    "message": "Your credit balance is too low to access the Anthropic API. "
               "Please go to Plans & Billing to upgrade or purchase credits."},
    "request_id": "req_011429500503"}      # digits that read as transient statuses
ASK = [{"role": "user", "content": "hi"}]


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    def wipe():
        outages._LOCAL.clear()
        outages._FAILURES.clear()
        routing._PROVIDERS.clear()
        provider_status._sent.clear()
        for task in provider_status._rechecks.values():
            task.cancel()
        provider_status._rechecks.clear()

    monkeypatch.setenv("NANOBOT_HOUSEHOLD", "1")     # as the image sets it
    for name in ("HOMECORE_URL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    SHARED_OUTAGES.use_dir(tmp_path)
    wipe()
    yield
    wipe()


class Server:
    """An HTTP server that gives one answer; ``asked`` is the models it was asked for."""

    def __init__(self, status: int = 200, body: dict | None = None):
        self.status, self.body, self.asked = status, body, []

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}/v1"
        return self

    async def __aexit__(self, *exc):
        self._server.close()

    async def _serve(self, reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        size = int(head.split("content-length:")[1].split("\r\n")[0])
        model = json.loads(await reader.readexactly(size))["model"]
        self.asked.append(model)
        kind, body = "application/json", json.dumps(self.body or {}).encode()
        if self.status == 200:
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": model,
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": f"{model} here"},
                                  "finish_reason": "stop"}]}
            kind, body = "text/event-stream", f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
        writer.write(f"HTTP/1.1 {self.status} X\r\ncontent-type: {kind}\r\nconnection: close\r\n"
                     f"content-length: {len(body)}\r\n\r\n".encode() + body)
        await writer.drain()
        writer.close()


async def _closed_port() -> str:
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    return f"http://127.0.0.1:{port}/v1"


def _config(which: str, *, anthropic: str, zen: str, ollama_cloud: str, ollama: str) -> Config:
    """The shipped config of *which* assistant with the household's roles on
    Anthropic, and the rescues as the deployer writes them (test_deploy.py)."""
    doc = json.loads((ROOT / "config" / which).read_text())
    for name, base in (("anthropic", anthropic), ("custom", zen), ("ollama_cloud", ollama_cloud),
                       ("ollama", ollama)):
        doc["providers"][name].update(apiBase=base, apiKey="k")
    doc["agents"]["defaults"].update(
        model="claude-haiku-5-5", provider="anthropic", modelPowerful="claude-sonnet-5-5",
        providerPowerful="anthropic", modelFallback=[
            {"model": "claude-haiku-5-5", "provider": "custom"},
            {"model": "minimax-m3", "provider": "custom"},
            {"model": "gemma4:31b", "provider": "ollama_cloud"},
            {"model": "qwen3.5:9b", "provider": "ollama"}])
    return Config.model_validate(doc)


async def _turn(provider, model=None):
    started = time.monotonic()
    first: list[float] = []

    async def delta(text):
        first.append(time.monotonic() - started)

    r = await provider.chat_stream_with_retry(messages=ASK, model=model, retry_mode="persistent",
                                              on_content_delta=delta)
    return r, (first[0] if first else time.monotonic() - started)


BOTH = pytest.mark.parametrize("which", ["config.json", "instances/house/config.json"])


@BOTH
@pytest.mark.asyncio
async def test_an_empty_account_hands_over_to_another_account_at_once(which):
    async with Server(400, CREDIT) as anthropic, Server() as zen:
        dead = await _closed_port()
        provider = make_provider(_config(which, anthropic=anthropic.url, zen=zen.url,
                                         ollama_cloud=dead, ollama=dead))
        r, first = await _turn(provider)
        assert r.content == "claude-haiku-5-5 here" and zen.asked == ["claude-haiku-5-5"]
        assert len(anthropic.asked) == 1 and first < 5, (anthropic.asked, first)
        # The *account* is out: another role's model on it is not even asked.
        r, _ = await _turn(provider, "claude-sonnet-5-5")
        assert r.content == "claude-haiku-5-5 here" and len(anthropic.asked) == 1


@BOTH
@pytest.mark.asyncio
async def test_the_last_rescue_answers_within_seconds_past_two_dead_accounts_and_a_refusal(which):
    async with (Server(400, CREDIT) as anthropic, Server() as local,
                Server(402, {"error": "payment required"}) as cloud):
        provider = make_provider(_config(which, anthropic=anthropic.url, zen=await _closed_port(),
                                         ollama_cloud=cloud.url, ollama=local.url))
        r, first = await _turn(provider)
        assert r.content == "qwen3.5:9b here" and first < 5, first
        assert (len(anthropic.asked), len(cloud.asked)) == (1, 1)


@pytest.mark.asyncio
async def test_a_primary_that_refuses_the_connection_hands_over_in_seconds():
    async with Server() as zen:
        dead = await _closed_port()
        provider = make_provider(_config("config.json", anthropic=dead, zen=zen.url,
                                         ollama_cloud=dead, ollama=dead))
        r, first = await _turn(provider)
        assert r.content == "claude-haiku-5-5 here" and first < 5, first


@pytest.mark.asyncio
async def test_when_nothing_answers_the_turn_ends_soon_and_after_few_calls():
    """The night itself, rescues fixed: both accounts empty, the local model off."""
    async with (Server(400, CREDIT) as anthropic, Server(400, CREDIT) as zen,
                Server(402, {"error": "payment required"}) as cloud):
        provider = make_provider(_config("config.json", anthropic=anthropic.url, zen=zen.url,
                                         ollama_cloud=cloud.url, ollama=await _closed_port()))
        for _ in range(2):          # the second turn finds every window open
            anthropic.asked.clear(), zen.asked.clear(), cloud.asked.clear()
            r, took = await _turn(provider)
            assert r.finish_reason == "error" and took < 10, took
            assert len(anthropic.asked + zen.asked + cloud.asked) <= 6
        # The person is told it is the account, not a riddle about a connection.
        assert LLMProvider.public_error_kind(r) == "billing"


@pytest.mark.asyncio
async def test_a_topped_up_account_is_used_again():
    async with Server(400, CREDIT) as anthropic, Server() as zen:
        dead = await _closed_port()
        cfg = _config("config.json", anthropic=anthropic.url, zen=zen.url, ollama_cloud=dead, ollama=dead)
        await _turn(make_provider(cfg))
        gw = anthropic.url
        assert outages.account_out(gw)[0] == "credit"
        assert 0 < outages.account_out(gw)[1] <= outages.CREDIT_OUT_S
        # Another container of the house reads it from the shared file ...
        outages._LOCAL.clear()
        assert outages.account_out(gw)[0] == "credit"
        # ... and a good answer from the account ends it for everybody.
        outages.reopen_account(gw)
        assert outages.account_out(gw) is None and not outages.remaining(gw, "claude-haiku-5-5")


# --- which answers are about the account ----------------------------------

@pytest.mark.parametrize("fields", [
    dict(content=str(CREDIT), error_status_code=400, error_type="invalid_request_error"),
    dict(content="{'message': 'You have reached your specified API usage limits. You will regain "
                 "access on 2027-01-01 at 00:00 UTC.'}", error_status_code=400),
    dict(content="Insufficient balance. Manage your billing here", error_status_code=401,
         error_type="creditserror"),                                       # OpenCode Zen
    dict(content="Your workspace has reached its monthly spending limit of $20",
         error_status_code=401, error_type="monthlylimiterror"),           # OpenCode Zen
    dict(content="you've reached your weekly usage limit", error_status_code=429),   # Ollama cloud
    dict(content="payment required", error_status_code=402, error_should_retry=True),
])
def test_no_credit_is_recognised_and_never_retried(fields):
    r = LLMResponse(finish_reason="error", **fields)
    assert outages.account_failure(r) == "credit"
    assert not LLMProvider.is_transient_response(r) and outages.outage_shaped(r)


@pytest.mark.parametrize("fields", [
    dict(content="Model is disabled", error_status_code=401),
    dict(content="429 rate limit", error_status_code=429),
    dict(content="upstream 503", error_status_code=503),
    dict(content="Error calling LLM: Model stream ended before a finish reason was received",
         error_kind="connection"),
])
def test_a_models_own_failure_does_not_close_the_account(fields):
    assert outages.account_failure(LLMResponse(finish_reason="error", **fields)) is None


# --- fakes, for what needs no socket ---------------------------------------

class _Fake(LLMProvider):
    def __init__(self, name, base, *answers):
        super().__init__(provider_name=name)
        self.api_base, self.answers, self.asked = base, list(answers), []

    def get_default_model(self):
        return "main"

    async def chat(self, **kwargs):
        self.asked.append(kwargs.get("model") or "main")
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    async def chat_stream(self, **kwargs):
        return await self.chat(**kwargs)


def _busy(**kw):
    return LLMResponse(content="overloaded", finish_reason="error", error_status_code=529, **kw)


GOOD = LLMResponse(content="ok", finish_reason="stop")


@pytest.mark.asyncio
async def test_a_blip_is_still_ridden_out_on_the_households_own_model(monkeypatch):
    async def no_wait(*a, **k):
        return None

    monkeypatch.setattr(LLMProvider, "_sleep_with_heartbeat", no_wait)
    primary, backup = _Fake("anthropic", None, _busy(), _busy(), GOOD), _Fake("custom", "https://z/v1", GOOD)
    chain = outages.HouseholdFallbackProvider(primary, [ModelPresetConfig(model="r")], lambda _: backup)
    assert (await chain.chat_with_retry(messages=ASK)).content == "ok"
    assert len(primary.asked) == 3 and not backup.asked


@pytest.mark.asyncio
async def test_a_provider_that_says_when_to_come_back_is_not_waited_for():
    primary = _Fake("anthropic", "https://a/v1", _busy(error_retry_after_s=40.0))
    chain = outages.HouseholdFallbackProvider(primary, [ModelPresetConfig(model="r")],
                                              lambda _: _Fake("custom", "https://z/v1", GOOD))
    started = time.monotonic()
    assert (await chain.chat_with_retry(messages=ASK)).content == "ok"
    assert time.monotonic() - started < 1 and primary.asked == ["main"]
    assert 30 < outages.remaining("https://a/v1", "main") <= 40      # as long as it said, not an hour


@pytest.mark.asyncio
async def test_a_healthy_model_inside_a_window_is_asked_before_giving_up():
    empty = LLMResponse(content="payment required", finish_reason="error", error_status_code=402)
    primary, backup = _Fake("anthropic", "https://a/v1", GOOD), _Fake("custom", "https://z/v1", empty)
    outages.mark_down("https://a/v1", "main")
    chain = outages.HouseholdFallbackProvider(primary, [ModelPresetConfig(model="r")], lambda _: backup)
    assert (await chain.chat_with_retry(messages=ASK, retry_mode="persistent")).content == "ok"


@pytest.mark.asyncio
async def test_a_lone_model_that_refuses_the_connection_is_not_asked_ten_times(monkeypatch):
    """The private chat: no chain, so nothing else may answer -- but soon."""
    async def no_wait(*a, **k):
        return None

    monkeypatch.setattr(LLMProvider, "_sleep_with_heartbeat", no_wait)
    lone = _Fake("ollama", "http://h/v1", LLMResponse(content="Connection error.", finish_reason="error",
                                                      error_kind="connection"))
    r = await lone.chat_with_retry(messages=ASK, retry_mode="persistent")
    assert r.finish_reason == "error" and len(lone.asked) == 4


# --- a sub-agent's model stays on its own account ---------------------------

def test_a_sub_agent_from_a_role_on_another_provider_keeps_its_own(monkeypatch):
    """A notification turn runs on the house's own server; its sub-agent, on
    the default provider, was sent to that server under a hosted model's name."""
    cfg = _config("config.json", anthropic="https://a/v1", zen="https://z/v1",
                  ollama_cloud="https://o/v1", ollama="http://h/v1")
    d = cfg.agents.defaults
    d.subagent_model, d.subagent_provider = "claude-haiku-5-5", "anthropic"
    parent = SimpleNamespace(provider=_Fake("ollama", "http://h/v1", GOOD), model="qwen3.5:9b",
                             context_window_tokens=65536)
    for provider_name in ("anthropic", None):
        d.subagent_provider = provider_name
        assert subagents.subagent_runtime(parent, config=cfg).provider.provider_name == "anthropic"
    d.model_powerful, d.provider_powerful = "claude-sonnet-5-5", "anthropic"
    assert subagents.subagent_runtime(parent, rescue=True, config=cfg).provider.provider_name == "anthropic"
    # Already there: the loop's own client, not a second one.
    parent.provider = make_provider(cfg)
    assert subagents.subagent_runtime(parent, config=cfg).provider is parent.provider


# --- what the portal hears --------------------------------------------------

@pytest.fixture
def said(monkeypatch):
    posts: list[tuple[str, str]] = []

    async def post(payload):
        posts.append((payload["provider"], payload["state"]))

    monkeypatch.setattr(provider_status, "_post", post)
    return posts


@pytest.mark.asyncio
async def test_the_portal_hears_the_news_once_and_never_about_the_houses_own_servers(said):
    empty = LLMResponse(content="payment required", finish_reason="error", error_status_code=402)
    refused = LLMResponse(content="Connection error.", finish_reason="error", error_kind="connection")
    servers = {"zen": _Fake("custom", "https://z/v1", empty), "own": _Fake("ollama", "http://h/v1", refused),
               "good": _Fake("together_ai", "https://t/v1", GOOD)}
    chain = outages.HouseholdFallbackProvider(
        _Fake("anthropic", None, empty),
        [ModelPresetConfig(model=m) for m in servers], lambda preset: servers[preset.model])
    for _ in range(3):
        assert (await chain.chat(messages=ASK)).content == "ok"
    await asyncio.sleep(0)
    assert said == [("anthropic", "credit"), ("custom", "credit"), ("together_ai", "ok")]


@pytest.mark.asyncio
async def test_a_provider_that_is_down_is_asked_again_until_it_is_back(said, monkeypatch):
    answers = [False, True]

    async def reachable(url, headers):
        assert url == "https://z/v1/models" and headers == {"x-opencode-session": "s"}
        return answers.pop(0)

    monkeypatch.setattr(provider_status, "RECHECK_S", 0.01)
    monkeypatch.setattr(provider_status, "_reachable", reachable)
    provider = _Fake("custom", "https://z/v1", _busy())
    provider._default_headers = {"x-opencode-session": "s", "authorization": "never sent"}
    provider_status.failed(provider, "down")
    await asyncio.wait_for(provider_status._rechecks["custom"], 2)
    assert said == [("custom", "down"), ("custom", "down"), ("custom", "ok")]


@pytest.mark.asyncio
async def test_one_broken_model_on_a_provider_that_answers_is_not_repeated(said, monkeypatch):
    async def reachable(url, headers):
        return True

    monkeypatch.setattr(provider_status, "RECHECK_S", 0.01)
    monkeypatch.setattr(provider_status, "_reachable", reachable)
    provider_status.failed(_Fake("custom", "https://z/v1", _busy()), "down")
    await asyncio.wait_for(provider_status._rechecks["custom"], 2)
    assert said == [("custom", "down")]

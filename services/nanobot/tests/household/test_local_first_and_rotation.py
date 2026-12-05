"""household: the household's own model first, and models rotated per conversation.

``localFirst``: while the server on the house's card answers, everyday (and
planner) turns run there; when it does not, they run on the role's cloud model
as if it did not exist. A server that goes away mid-turn hands the rest of the
turn to that same cloud model, not to the outage chain.

``modelRotation``: a role lists several models and each conversation gets one,
so a month of the household's own traffic compares them (2026-12-05: Haiku
against Luna for everyday, Sol against Sonnet for the Designer).
"""

from __future__ import annotations

from typing import Any

import pytest
from agent.conftest import make_provider

from nanobot.config.schema import Config
from nanobot.household import routing, telemetry, turn_router
from nanobot.household.classify import TurnClass
from nanobot.household.runtime import RUNTIME
from nanobot.providers.base import LLMProvider, LLMResponse
from nanobot.utils.llm_runtime import LLMRuntime


def _config(**extra: Any) -> Config:
    turn_router._CLASSIFIERS.clear()
    routing._PROVIDERS.clear()
    routing._LOCAL_STATE.clear()
    d = {"model": "cheap", "provider": "custom", "modelPowerful": "strong",
         "visionModel": "eyes", "subagentModel": "worker",
         "modelProfiles": {"designer": "sol"},
         "routing": {"mode": "off"}, **extra}
    return Config.model_validate({
        "agents": {"defaults": d},
        "providers": {"everyday_local": {"apiBase": "http://everyday-local:8080/v1", "apiKey": "k"}},
    })


_LOCAL = {"provider": "everyday_local", "model": "qwen4-35b-a3b-compact"}


class _Loop:
    """What routing reads of a loop: its provider and its window."""

    def __init__(self) -> None:
        self.provider = make_provider(default_model="cheap")
        self.provider.provider_name = "custom"
        self.context_window_tokens = 128_000


def _probe(monkeypatch, answers: list[bool]) -> list[str]:
    asked: list[str] = []

    async def probe(base, key, timeout):
        asked.append(base)
        return answers[min(len(asked) - 1, len(answers) - 1)]

    monkeypatch.setattr(routing, "_probe", probe)
    return asked


async def _route(loop, cfg, key="websocket:homeweb:999000111:2026-12-05:1"):
    return await turn_router.route_turn(loop, text="prendé la Luz Paula", media=[], chat_id="c",
                                        session_metadata={}, history=[], config=cfg,
                                        session_key=key)


@pytest.mark.asyncio
async def test_an_everyday_turn_runs_on_the_local_model_while_it_is_up(monkeypatch):
    cfg = _config(localFirst=_LOCAL)
    _probe(monkeypatch, [True])
    route, runtime = await _route(_Loop(), cfg)
    assert runtime.model == "qwen4-35b-a3b-compact" and route.local
    assert runtime.generation.reasoning_effort == "none"     # Strata's Qwen4 reasons otherwise
    assert telemetry.route_dict(route)["source"] == "local"
    assert telemetry.route_dict(route)["arm"] == "qwen4-35b-a3b-compact"


@pytest.mark.asyncio
async def test_down_the_turn_stays_on_its_cloud_model(monkeypatch):
    cfg = _config(localFirst=_LOCAL)
    _probe(monkeypatch, [False])
    route, runtime = await _route(_Loop(), cfg)
    assert runtime is None and not route.local                # the loop's own model, "cheap"
    assert telemetry.route_dict(route)["source"] == "off"


@pytest.mark.asyncio
async def test_the_answer_is_cached_and_a_stale_one_asked_again(monkeypatch):
    cfg = _config(localFirst={**_LOCAL, "upTtlS": 10, "downTtlS": 10})
    asked = _probe(monkeypatch, [True, False])
    now = [100.0]
    clock = lambda: now[0]  # noqa: E731
    assert await routing.local_up(cfg, clock=clock)
    assert await routing.local_up(cfg, clock=clock)
    assert len(asked) == 1
    now[0] += 11
    assert not await routing.local_up(cfg, clock=clock)
    assert len(asked) == 2


@pytest.mark.asyncio
async def test_a_slow_server_counts_as_down_within_the_timeout():
    import time

    start = time.monotonic()
    up = await routing._probe("http://10.255.255.1:9/v1", "k", 0.3)   # not routable
    assert up is False and time.monotonic() - start < 2


@pytest.mark.asyncio
async def test_only_the_listed_roles_go_local(monkeypatch):
    cfg = _config(localFirst={**_LOCAL, "roles": ["planner"]})
    _probe(monkeypatch, [True])
    route, runtime = await _route(_Loop(), cfg)
    assert runtime is None and not route.local


class _Fake(LLMProvider):
    def __init__(self, name: str, response: LLMResponse) -> None:
        super().__init__(provider_name=name)
        self.response, self.calls = response, 0

    def get_default_model(self) -> str:
        return self.provider_name

    async def chat(self, **kwargs: Any) -> LLMResponse:
        self.calls += 1
        return self.response


@pytest.mark.asyncio
async def test_a_server_gone_mid_turn_hands_the_turn_to_the_roles_cloud_model(monkeypatch):
    """Its first fallback is the arm this conversation rotates to, not the chain."""
    from nanobot.providers import factory

    cfg = _config(localFirst=_LOCAL, modelFallback=["chain-model"],
                  modelRotation={"everyday": [{"model": "haiku", "provider": "custom"}]})
    _probe(monkeypatch, [True])
    gone = LLMResponse(content="connection refused", finish_reason="error", error_status_code=503)
    made: dict[str, _Fake] = {}

    def core(config, *, preset=None, model=None):
        fake = _Fake(preset.model, gone if preset.provider == "everyday_local"
                     else LLMResponse(content=f"answered by {preset.model}"))
        made[preset.model] = fake
        return fake

    monkeypatch.setattr(factory, "_make_provider_core", core)
    route, runtime = await _route(_Loop(), cfg)
    assert route.local
    out = await runtime.provider.chat(messages=[{"role": "user", "content": "hola"}],
                                      model=runtime.model)
    assert out.content == "answered by haiku"
    assert "chain-model" not in made                     # the chain only after the cloud model


def test_rotation_is_stable_per_conversation_and_splits_across_them():
    cfg = _config(modelRotation={"everyday": [{"model": "haiku", "provider": "custom"},
                                              {"model": "luna", "provider": "custom"}]})
    d = cfg.agents.defaults
    key = "websocket:homeweb:999000111:2026-12-05:1796500000000"
    first = routing.rotation_arm(d, "everyday", key)
    assert all(routing.rotation_arm(d, "everyday", key) == first for _ in range(5))
    arms = {routing.rotation_arm(d, "everyday", f"websocket:homeweb:999000111:2026-12-{n:02d}")[0]
            for n in range(1, 30)}
    assert arms == {"haiku", "luna"}


def test_a_rotated_everyday_turn_runs_on_its_arm():
    cfg = _config(modelRotation={"everyday": [{"model": "haiku", "provider": "custom"}]})
    RUNTIME.config = cfg
    runtime = routing.resolve_runtime(_Loop(), config=cfg, session_key="whatsapp-own:1")
    assert runtime.model == "haiku"


def test_a_profession_rotates_too():
    cfg = _config(modelRotation={"designer": [{"model": "sol", "provider": "custom"},
                                              {"model": "sonnet", "provider": "custom"}]})
    seen = {routing.resolve_runtime(_Loop(), profile="designer", config=cfg,
                                    session_key=f"websocket:homeweb:999000111:2026-12-05:dsg:{n}").model
            for n in range(20)}
    assert seen == {"sol", "sonnet"}


def test_a_profession_only_in_the_rotation_still_resolves():
    cfg = _config(modelRotation={"teacher": [{"model": "sonnet", "provider": "custom"}]})
    assert routing.resolve_runtime(_Loop(), profile="teacher", config=cfg,
                                   session_key="k").model == "sonnet"


@pytest.mark.asyncio
async def test_vision_powerful_and_sub_agents_are_untouched(monkeypatch):
    from nanobot.household.subagents import subagent_runtime

    cfg = _config(localFirst=_LOCAL,
                  modelRotation={"everyday": [{"model": "haiku", "provider": "custom"}]})
    RUNTIME.config = cfg
    _probe(monkeypatch, [True])
    loop = _Loop()
    assert routing.resolve_runtime(loop, vision=True, config=cfg, session_key="k").model == "eyes"
    assert routing.resolve_runtime(loop, powerful=True, config=cfg, session_key="k").model == "strong"
    parent = LLMRuntime.capture(loop.provider, "cheap", context_window_tokens=1000)
    assert subagent_runtime(parent, config=cfg).model == "worker"
    # a space session is forced powerful and never asks the local server
    route, runtime = await turn_router.route_turn(
        loop, text="x", media=[], chat_id="homeweb:999000111:2026-12-05:dsg",
        session_metadata={}, history=[], config=cfg, session_key="k")
    assert runtime.model == "strong" and not route.local


@pytest.mark.asyncio
async def test_the_planner_goes_local_and_falls_back_to_its_own_model(monkeypatch):
    cfg = _config(localFirst=_LOCAL, planModel="glm", routing={"mode": "active"},
                  classifierModel="tiny")
    loop = _Loop()
    _probe(monkeypatch, [True])

    async def classify(self, text, **kw):
        return TurnClass("long", "everyday", "steps", "model")

    monkeypatch.setattr(turn_router.TurnClassifier, "classify", classify)
    route, runtime = await turn_router.route_turn(loop, text="planeá la semana", media=[],
                                                  chat_id="c", session_metadata={}, history=[],
                                                  config=cfg, session_key="k")
    assert route.local and runtime.model == "qwen4-35b-a3b-compact"
    assert runtime.provider._fallback_presets[0].model == "glm"


def test_the_usage_report_carries_the_arm():
    route = TurnClass("action", "everyday", "", "model", arm="haiku")
    assert telemetry.route_dict(route)["arm"] == "haiku"
    assert telemetry.route_dict(route)["source"] == "model"

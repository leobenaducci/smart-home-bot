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


# Sub-agents (2026-12-05: "Qwen4 for planner and subagent"). Background work:
# nobody waits on the first read, so the house's model takes it while it answers.

def _parent() -> LLMRuntime:
    return LLMRuntime.capture(make_provider(default_model="cheap"), "cheap", context_window_tokens=1000)


@pytest.mark.asyncio
async def test_a_sub_agent_runs_on_the_local_model_when_listed_and_up(monkeypatch):
    from nanobot.household.subagents import local_subagent_runtime, subagent_runtime

    cfg = _config(localFirst={**_LOCAL, "roles": ["planner", "subagent"]})
    RUNTIME.config = cfg
    _probe(monkeypatch, [True])
    cloud = subagent_runtime(_parent(), config=cfg)
    local = await local_subagent_runtime(_Loop(), cloud, config=cfg)
    assert local is not None and local.model == "qwen4-35b-a3b-compact"
    assert local.generation.reasoning_effort == "none"
    # its first fallback is the sub-agent's own cloud model
    assert local.provider._fallback_presets[0].model == "worker"


@pytest.mark.asyncio
async def test_a_sub_agent_stays_in_the_cloud_when_down_or_not_listed(monkeypatch):
    from nanobot.household.subagents import local_subagent_runtime, subagent_runtime

    cfg = _config(localFirst={**_LOCAL, "roles": ["planner", "subagent"]})
    _probe(monkeypatch, [False])
    assert await local_subagent_runtime(_Loop(), subagent_runtime(_parent(), config=cfg), config=cfg) is None
    cfg = _config(localFirst=_LOCAL)           # everyday + planner only
    _probe(monkeypatch, [True])
    assert await local_subagent_runtime(_Loop(), subagent_runtime(_parent(), config=cfg), config=cfg) is None


def _household_loop(tmp_path):
    from nanobot.bus.queue import MessageBus
    from nanobot.household.loop import HouseholdAgentLoop

    provider = make_provider(default_model="cheap")
    provider.provider_name = "custom"
    return HouseholdAgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path,
                              model="cheap", context_window_tokens=128_000)


@pytest.mark.asyncio
async def test_spawn_gives_pi_the_local_model_and_a_rescue_never_goes_local(monkeypatch, tmp_path):
    from nanobot.agent.subagent import SubagentManager
    from nanobot.household import subagents

    cfg = _config(localFirst={**_LOCAL, "roles": ["subagent"]})
    RUNTIME.config = cfg
    _probe(monkeypatch, [True])
    loop = _household_loop(tmp_path)
    seen = []

    async def fake_spawn(self, task, *args, runtime=None, **kw):
        seen.append((runtime.model, subagents._HARNESS_OK.get()))
        return "started"

    monkeypatch.setattr(SubagentManager, "spawn", fake_spawn)
    await loop.subagents.spawn("resumí el informe", runtime=_parent(),
                               session_key="websocket:homeweb:999000111:2026-12-05")
    await loop.subagents.spawn("resumí el informe otra vez", runtime=_parent(), rescue=True,
                               session_key="websocket:homeweb:999000111:2026-12-05")
    assert seen[0] == ("qwen4-35b-a3b-compact", True)       # pi may take it
    assert seen[1][0] != "qwen4-35b-a3b-compact"
    # Work judged complex goes to the powerful model, never local first.
    await loop.subagents.spawn("compará los dos contratos", runtime=_parent(), complex=True,
                               session_key="websocket:homeweb:999000111:2026-12-05")
    assert seen[2][0] != "qwen4-35b-a3b-compact"


def _record(runtime):
    from types import SimpleNamespace

    return SimpleNamespace(runtime=runtime, announce=True,
                           session=SimpleNamespace(messages=[{"role": "user", "content": "resumí"}]),
                           status=SimpleNamespace(task_id="t1", label="resumen"),
                           origin={"channel": "websocket", "chat_id": "homeweb:999000111:2026-12-05",
                                   "session_key": "websocket:homeweb:999000111:2026-12-05"})


@pytest.mark.asyncio
@pytest.mark.parametrize("local_result", ["error", "done"])
async def test_a_pi_run_on_the_local_model_that_fails_runs_again_on_pi_with_haiku(
        monkeypatch, tmp_path, local_result):
    from nanobot.agent.subagent import _SubagentOutcome
    from nanobot.household import subagents
    from nanobot.household.harness import pi_runner

    cfg = _config(localFirst={**_LOCAL, "roles": ["subagent"]}, subagentModel="claude-haiku-5-5",
                  harness={"enabled": True, "engine": "pi"})
    RUNTIME.config = cfg
    _probe(monkeypatch, [True])
    loop = _household_loop(tmp_path)
    monkeypatch.setattr(pi_runner, "available", lambda: True)
    ran = []

    async def fake_harness(self, record, endpoint):
        ran.append(endpoint.model)
        if endpoint.model == "qwen4-35b-a3b-compact":
            return _SubagentOutcome(local_result, "x", "completed" if local_result == "done" else "error")
        return _SubagentOutcome("done", "listo", "completed")

    monkeypatch.setattr(subagents.HouseholdSubagentManager, "_run_on_harness", fake_harness)
    monkeypatch.setattr(subagents, "cloud_endpoint",
                        lambda config=None: pi_runner.Endpoint(base_url="https://opencode.ai/zen/v1",
                                                               model="claude-haiku-5-5"))
    local = await subagents.local_subagent_runtime(loop, subagents.subagent_runtime(_parent(), config=cfg),
                                                   config=cfg)
    token = subagents._HARNESS_OK.set(True)
    try:
        outcome = await loop.subagents._household_run_admitted(_record(local))
    finally:
        subagents._HARNESS_OK.reset(token)
    assert outcome.state == "done"
    if local_result == "done":
        assert ran == ["qwen4-35b-a3b-compact"]
    else:
        assert ran == ["qwen4-35b-a3b-compact", "claude-haiku-5-5"]


def test_the_powerful_role_rotates_per_conversation():
    cfg = _config(modelRotation={"powerful": [{"model": "claude-sonnet-5-5", "provider": "custom"},
                                              {"model": "gpt-6-sol", "provider": "custom"}]})
    d = cfg.agents.defaults
    keys = [f"websocket:homeweb:999000111:2026-12-05:{i}" for i in range(12)]
    picked = {routing.role_route(d, powerful=True, session_key=k)[0] for k in keys}
    assert picked == {"claude-sonnet-5-5", "gpt-6-sol"}
    k = keys[0]
    assert routing.role_route(d, powerful=True, session_key=k) == routing.role_route(d, powerful=True, session_key=k)


def test_a_rescue_takes_the_powerful_arm_of_its_conversation():
    from nanobot.household.subagents import subagent_runtime

    cfg = _config(modelRotation={"powerful": [{"model": "claude-sonnet-5-5", "provider": "custom"},
                                              {"model": "gpt-6-sol", "provider": "custom"}]})
    d = cfg.agents.defaults
    for i in range(6):
        k = f"websocket:homeweb:999000111:2026-12-05:{i}"
        assert (subagent_runtime(_parent(), rescue=True, config=cfg, session_key=k).model
                == routing.role_route(d, powerful=True, session_key=k)[0])


def test_pi_reaches_haiku_on_zen_through_the_bare_provider():
    """The loop's provider is wrapped in the outage chain, which pi cannot speak to;
    the retry on Haiku is built from the bare one."""
    from nanobot.household.subagents import cloud_endpoint

    cfg = Config.model_validate({"agents": {"defaults": {
        "model": "claude-haiku-5-5", "provider": "custom", "subagentModel": "claude-haiku-5-5",
        "subagentProvider": "custom"}},
        "providers": {"custom": {"apiBase": "https://opencode.ai/zen/v1", "apiKey": "k"}}})
    ep = cloud_endpoint(cfg)
    assert ep is not None and ep.model == "claude-haiku-5-5" and ep.base_url.startswith("https://opencode.ai/zen")


def test_a_task_on_the_wrapped_sub_agent_model_reaches_pi_through_the_bare_provider(monkeypatch):
    """Live 2026-12-05: "pi cannot reach claude-haiku-5-5; the loop runs it" -- the
    runtime pi was handed was the loop's, wrapped in the outage chain."""
    from nanobot.household import subagents
    from nanobot.household.harness import pi_runner

    cfg = Config.model_validate({"agents": {"defaults": {
        "model": "claude-haiku-5-5", "provider": "custom", "subagentModel": "claude-haiku-5-5",
        "subagentProvider": "custom", "harness": {"enabled": True, "engine": "pi"}}},
        "providers": {"custom": {"apiBase": "https://opencode.ai/zen/v1", "apiKey": "k"}}})
    monkeypatch.setattr(pi_runner, "available", lambda: True)
    wrapped = LLMRuntime.capture(make_provider(default_model="claude-haiku-5-5"), "claude-haiku-5-5", context_window_tokens=128_000)
    ep = subagents.harness_endpoint(wrapped, cfg)
    assert ep is not None and ep.model == "claude-haiku-5-5"
    other = LLMRuntime.capture(make_provider(default_model="something-else"), "something-else", context_window_tokens=128_000)
    assert subagents.harness_endpoint(other, cfg) is None


def test_claude_behind_an_openai_gateway_gets_no_message_names():
    """Zen hands Claude to Anthropic's Messages API, which refuses `name` on any
    message; a tool result carries one, so every tool turn on Haiku failed."""
    from nanobot.providers.openai_compat_provider import OpenAICompatProvider

    p = OpenAICompatProvider(api_key="k", api_base="https://opencode.ai/zen/v1", default_model="claude-haiku-5-5")
    msgs = [{"role": "user", "content": "hola"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "call_1", "type": "function",
             "function": {"name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_1", "name": "read_file", "content": "x"}]
    assert all("name" not in m for m in p._sanitize_messages(msgs, "claude-haiku-5-5"))
    assert any(m.get("name") == "read_file" for m in p._sanitize_messages(msgs, "gpt-6-luna"))


def test_a_rescue_on_any_powerful_arm_gets_the_powerful_budget():
    """2026-12-06 review: only the first arm counted as strong."""
    from types import SimpleNamespace

    from nanobot.household import subagents as S

    arm = lambda m: SimpleNamespace(model=m, provider=None)  # noqa: E731
    cfg = SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(
        subagent_model_powerful=None, model_powerful="sonnet", model="haiku", subagent_model=None,
        model_profiles={}, model_rotation={"powerful": [arm("sonnet"), arm("sol")]},
        routing=SimpleNamespace(complex_iterations=60, everyday_iterations=20, mode="active",
                                max_escalations_per_turn=1, escalate_on=["error"]))))
    assert S.iteration_budget("sol", cfg) == 60 and S.iteration_budget("haiku", cfg) == 20
    assert not S.should_escalate("error", "sol", cfg) and S.should_escalate("error", "haiku", cfg)


def test_sub_agents_take_their_own_effort_when_set():
    from nanobot.household.subagents import subagent_runtime

    parent = _parent().with_generation_overrides(reasoning_effort="medium")
    # unset: the sub-agent model's provider default (none sent), not the turn's
    cfg = _config()
    assert subagent_runtime(parent, config=cfg).generation.reasoning_effort is None
    cfg = _config(subagentReasoningEffort="high")
    assert cfg.agents.defaults.subagent_reasoning_effort == "high"
    assert subagent_runtime(parent, config=cfg).generation.reasoning_effort == "high"
    # a rescue keeps the rescue model's own
    assert subagent_runtime(parent, config=cfg, rescue=True).generation.reasoning_effort != "high"


def test_the_planner_takes_its_own_effort_when_set():
    cfg = _config(planModel="planner-model", reasoningEffortDefault="medium")
    d = cfg.agents.defaults
    assert routing.role_route(d, plan=True, session_key="k")[2] == "medium"
    cfg = _config(planModel="planner-model", reasoningEffortDefault="medium",
                  planReasoningEffort="high")
    d = cfg.agents.defaults
    assert routing.role_route(d, plan=True, session_key="k")[2] == "high"
    # the everyday turn keeps its own
    assert routing.role_route(d, session_key="k")[2] == "medium"
    assert routing.resolve_runtime(_Loop(), plan=True, config=cfg,
                                   session_key="k").generation.reasoning_effort == "high"

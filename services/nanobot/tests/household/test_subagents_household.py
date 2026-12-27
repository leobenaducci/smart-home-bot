"""household: sub-agent model, dedup, media, gone sessions, `spawn` (B1)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agent.conftest import make_provider

from nanobot.bus.queue import MessageBus
from nanobot.config.schema import Config
from nanobot.household.loop import HouseholdAgentLoop
from nanobot.household.runtime import RUNTIME
from nanobot.household.subagents import HouseholdSubagentManager, subagent_runtime
from nanobot.utils.llm_runtime import LLMRuntime


def _loop(tmp_path):
    provider = make_provider(default_model="cheap")
    provider.provider_name = "custom"
    return HouseholdAgentLoop(bus=MessageBus(), provider=provider, workspace=tmp_path,
                              model="cheap", context_window_tokens=128_000)


def _cfg():
    return Config.model_validate({"agents": {"defaults": {
        "model": "cheap", "provider": "custom",
        "subagentModel": "worker", "subagentModelPowerful": "thinker",
    }}})


def test_household_loop_installs_manager_and_spawn(tmp_path):
    loop = _loop(tmp_path)
    assert isinstance(loop.subagents, HouseholdSubagentManager)
    assert loop.tools.has("spawn") and loop.tools.has("subagent")


def test_sub_agent_runs_on_its_own_model():
    parent = LLMRuntime.capture(make_provider(), "cheap", context_window_tokens=1000)
    cfg = _cfg()
    assert subagent_runtime(parent, config=cfg).model == "worker"
    assert subagent_runtime(parent, complex=True, config=cfg).model == "thinker"
    assert subagent_runtime(parent, config=Config()).model == "cheap"


@pytest.mark.asyncio
async def test_a_running_duplicate_is_not_started_twice(tmp_path):
    loop = _loop(tmp_path)
    manager = loop.subagents
    status = SimpleNamespace(finished_at=None, owner="websocket:homeweb:999000111:2026-11-17:1",
                             task_description="Prepare the watering report")
    manager._tasks["t1"] = SimpleNamespace(status=status)
    out = await manager.spawn("prepare the   WATERING report", runtime=None,
                              session_key="websocket:homeweb:999000111:2026-11-17:1")
    assert "t1" in out


@pytest.mark.asyncio
async def test_media_is_handed_over_and_the_model_swapped(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    RUNTIME.config = _cfg()
    captured = {}

    async def fake_spawn(self, task, *args, runtime=None, **kwargs):
        captured.update(task=task, model=runtime.model)
        return "ok"

    monkeypatch.setattr("nanobot.agent.subagent.SubagentManager.spawn", fake_spawn)
    parent = LLMRuntime.capture(loop.provider, "cheap", context_window_tokens=1000)
    bill = tmp_path / "bill.pdf"
    bill.write_bytes(b"%PDF")
    await loop.subagents.spawn("Check the bill", runtime=parent,
                               media=[str(bill), str(tmp_path / "gone.pdf")], session_key="k")
    assert str(bill) in captured["task"] and "gone.pdf" not in captured["task"]
    assert captured["model"] == "worker"


@pytest.mark.asyncio
async def test_a_result_for_a_gone_session_is_delivered_not_dropped(tmp_path):
    loop = _loop(tmp_path)
    manager = loop.subagents
    manager.sessions = SimpleNamespace(exists=lambda key: False)
    manager.bus.publish_outbound = AsyncMock()
    await manager._announce_result("t9", "watering", "task", "The report is ready",
                                   {"channel": "websocket", "chat_id": "homeweb:999000111:2026-07-01:5",
                                    "session_key": "websocket:homeweb:999000111:2026-07-01:5"}, "ok")
    out = manager.bus.publish_outbound.await_args.args[0]
    assert out.content == "The report is ready" and out.chat_id.endswith(":5")


def _active_cfg():
    return Config.model_validate({"agents": {"defaults": {
        "model": "cheap", "provider": "custom", "modelPowerful": "big",
        "subagentModel": "worker", "subagentModelPowerful": "thinker",
        "classifierModel": "tiny", "routing": {"mode": "active"},
    }}})


def test_escalation_rule():
    from nanobot.household.subagents import should_escalate

    cfg = _active_cfg()
    assert should_escalate("max_iterations", "worker", config=cfg)
    assert not should_escalate("max_iterations", "thinker", config=cfg)  # already strong
    assert not should_escalate("completed", "worker", config=cfg)
    assert not should_escalate("max_iterations", "worker", config=_cfg())  # routing off


@pytest.mark.asyncio
async def test_a_stalled_cheap_task_continues_on_the_strong_model(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    RUNTIME.config = _active_cfg()
    runs = []

    async def fake_run(self, record):
        runs.append(record.runtime.model)
        return SimpleNamespace(stop_reason="max_iterations" if len(runs) == 1 else "completed")

    monkeypatch.setattr("nanobot.agent.subagent.SubagentManager._run_admitted_subagent", fake_run)
    session = SimpleNamespace(messages=[
        {"role": "user", "content": "Turn on Oficina Tomi"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ])
    record = SimpleNamespace(runtime=LLMRuntime.capture(loop.provider, "worker", context_window_tokens=1000),
                             session=session, status=SimpleNamespace(task_id="t1", label="lights"),
                             origin={"channel": "whatsapp", "chat_id": "5491100000000"})
    outcome = await loop.subagents._run_admitted_subagent(record)
    assert runs == ["worker", "thinker"] and outcome.stop_reason == "completed"
    assert session.messages[-1]["role"] == "user" and "max_iterations" in session.messages[-1]["content"]
    assert len([m for m in session.messages if m["role"] == "tool"]) == 1  # not re-run


@pytest.mark.asyncio
async def test_a_task_the_classifier_calls_hard_gets_the_strong_model(tmp_path, monkeypatch):
    from nanobot.household import subagents as mod

    loop = _loop(tmp_path)
    RUNTIME.config = _active_cfg()
    classifier = SimpleNamespace(classify=AsyncMock(return_value=SimpleNamespace(tier="powerful", source="model")))
    monkeypatch.setattr("nanobot.household.turn_router._classifier", lambda _loop, _cfg: classifier)
    assert await mod.classify_complex(loop, "Plan the whole garden for spring")
    captured = {}

    async def fake_spawn(self, task, *args, runtime=None, **kwargs):
        captured["model"] = runtime.model
        return "ok"

    monkeypatch.setattr("nanobot.agent.subagent.SubagentManager.spawn", fake_spawn)
    parent = LLMRuntime.capture(loop.provider, "cheap", context_window_tokens=1000)
    await loop.subagents.spawn("Plan the whole garden for spring", runtime=parent, session_key="k")
    assert captured["model"] == "thinker"


def test_a_strong_task_gets_complex_iterations_and_a_cheap_one_the_everyday_budget():
    from nanobot.household.subagents import iteration_budget

    cfg = Config.model_validate({"agents": {"defaults": {
        "model": "cheap", "provider": "custom", "subagentModel": "worker",
        "subagentModelPowerful": "thinker",
        "routing": {"complexIterations": 150, "everydayIterations": 30},
    }}})
    assert iteration_budget("thinker", config=cfg) == 150
    assert iteration_budget("worker", config=cfg) == 30


@pytest.mark.asyncio
async def test_the_budget_reaches_the_run_spec_even_above_the_loops(tmp_path):
    from nanobot.agent.runner import CURRENT_RUN_SPEC
    from nanobot.household.plan import TurnBudgetHook

    loop = _loop(tmp_path)
    RUNTIME.config = Config.model_validate({"agents": {"defaults": {
        "model": "cheap", "provider": "custom", "subagentModelPowerful": "thinker",
        "routing": {"complexIterations": 500}}}})
    record = SimpleNamespace(runtime=SimpleNamespace(model="thinker"), origin={"chat_id": "c"},
                             status=SimpleNamespace(task_id="t1", label="research"))
    hooks = [h for h in loop.subagents._extra_turn_hooks(record) if isinstance(h, TurnBudgetHook)]
    spec = SimpleNamespace(max_iterations=200)
    token = CURRENT_RUN_SPEC.set(spec)
    try:
        await hooks[0].before_run(None)
    finally:
        CURRENT_RUN_SPEC.reset(token)
    assert spec.max_iterations == 500


@pytest.mark.asyncio
async def test_a_task_past_its_time_limit_stops_with_what_it_managed(tmp_path, monkeypatch):
    import asyncio

    loop = _loop(tmp_path)
    RUNTIME.config = _cfg()
    monkeypatch.setenv("NANOBOT_SUBAGENT_MAX_RUNTIME_S", "0.05")
    stopped = asyncio.Event()

    async def slow_run(self, record):
        record.status.tool_events = [{"name": "web_search", "status": "ok", "detail": "3 results"},
                                     {"name": "web_fetch", "status": "error", "detail": "403"}]
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.set()
            raise

    monkeypatch.setattr("nanobot.agent.subagent.SubagentManager._run_admitted_subagent", slow_run)
    status = SimpleNamespace(task_id="t1", label="flights", tool_events=[], result="interim")
    record = SimpleNamespace(runtime=LLMRuntime.capture(loop.provider, "worker", context_window_tokens=1000),
                             session=SimpleNamespace(messages=[]), status=status, announce=False,
                             origin={"channel": "whatsapp", "chat_id": "5491100000000"})
    outcome = await loop.subagents._run_admitted_subagent(record)
    assert stopped.is_set()
    assert outcome.state == "incomplete" and outcome.stop_reason == "timeout"
    assert "web_search: 3 results" in outcome.result and "web_fetch" not in outcome.result
    assert status.result == outcome.result      # upstream's finish() reports this one


def test_a_sub_agent_can_describe_an_attached_picture(tmp_path):
    loop = _loop(tmp_path)
    RUNTIME.config = Config.model_validate({"agents": {"defaults": {
        "model": "cheap", "provider": "custom", "visionModel": "qwen3-vl:8b"}}})
    assert loop.subagents._build_tools().has("describe_image")
    RUNTIME.config = _cfg()                                  # no vision model
    assert not _loop(tmp_path / "b").subagents._build_tools().has("describe_image")


def _result_turn(task_id="t7"):
    from nanobot.bus.events import InboundMessage

    msg = InboundMessage(channel="system", sender_id="subagent", chat_id="whatsapp:5491100000000",
                         content="[Subagent 'flights' completed]",
                         metadata={"injected_event": "subagent_result", "subagent_task_id": task_id})
    return SimpleNamespace(msg=msg, session_key="whatsapp:5491100000000", transcript_input=None,
                           all_messages=[], final_content=None, stop_reason="", streamed_content=False)


@pytest.mark.asyncio
async def test_a_stalled_summary_delivers_the_raw_result(tmp_path, monkeypatch):
    import asyncio

    from nanobot.household import loop as household_loop

    loop = _loop(tmp_path)
    loop.subagents._raw_results = {"t7": "Cheapest flight: 12 March, 340 USD"}
    monkeypatch.setattr(household_loop, "SUMMARY_TIMEOUT_S", 0.05)

    async def stalled(self, ctx):
        await asyncio.sleep(30)

    monkeypatch.setattr(household_loop.HouseholdAgentLoop, "_household_run_turn", stalled)
    ctx = _result_turn()
    await loop._summarise_capped(ctx)
    assert ctx.final_content == "Cheapest flight: 12 March, 340 USD"
    assert ctx.all_messages[-1] == {"role": "assistant", "content": ctx.final_content}
    assert ctx.stop_reason == "summary_timeout" and loop.subagents._raw_results == {}


@pytest.mark.asyncio
async def test_a_summary_in_time_is_left_alone(tmp_path, monkeypatch):
    from nanobot.household import loop as household_loop

    loop = _loop(tmp_path)
    loop.subagents._raw_results = {"t7": "raw"}

    async def quick(self, ctx):
        ctx.final_content = "Found it: 12 March is cheapest."

    monkeypatch.setattr(household_loop.HouseholdAgentLoop, "_household_run_turn", quick)
    ctx = _result_turn()
    await loop._summarise_capped(ctx)
    assert ctx.final_content == "Found it: 12 March is cheapest."
    assert household_loop._is_subagent_result(ctx)


@pytest.mark.asyncio
async def test_the_raw_result_is_kept_for_the_summary_turn(tmp_path):
    loop = _loop(tmp_path)
    manager = loop.subagents
    manager.sessions = None
    manager.bus.publish_inbound = AsyncMock()
    await manager._announce_result("t8", "flights", "find flights", "340 USD",
                                   {"channel": "whatsapp", "chat_id": "5491100000000"}, "ok")
    assert manager.take_raw_result("t8") == "340 USD" and manager.take_raw_result("t8") is None


@pytest.mark.asyncio
async def test_a_sub_agent_runs_a_tool_call_its_model_wrote_as_text(tmp_path):
    """The fork's sub-agents ran the chat turn's runner: a call written as text
    (or a skill block) was executed. Upstream's sub-agent runner ignored it and
    returned the text as the result."""
    from unittest.mock import MagicMock

    from nanobot.providers.base import GenerationSettings, LLMProvider, LLMResponse

    (tmp_path / "notes.txt").write_text("Water the roses on Tuesday.")
    provider = MagicMock(spec=LLMProvider)
    provider.get_default_model.return_value = "worker"
    provider.generation = GenerationSettings()
    seen: list[list[dict]] = []
    replies = iter([LLMResponse(content='read_file(path="notes.txt")'),
                    LLMResponse(content="The roses get water on Tuesday.")])

    async def chat(**kw):
        seen.append(kw["messages"])
        return next(replies)

    provider.chat_stream_with_retry = chat
    provider.chat_with_retry = chat
    loop = _loop(tmp_path)
    RUNTIME.config = _cfg()
    result = await loop.subagents.run_inline(
        task="When do the roses get water?", session_key="websocket:homeweb:999000111:2026-11-22:1",
        runtime=LLMRuntime.capture(provider, "worker", context_window_tokens=128_000))
    assert result == "The roses get water on Tuesday."
    assert any("Water the roses on Tuesday." in str(m.get("content")) for m in seen[-1])


def _retired_cfg():
    """This house's shape: the powerful sub-agent tier retired, a powerful role set."""
    return Config.model_validate({"agents": {"defaults": {
        "model": "cheap", "provider": "custom", "subagentModel": "worker",
        "modelPowerful": "strong", "classifierModel": "tiny", "routing": {"mode": "active"},
    }}})


def test_without_a_powerful_sub_agent_a_failed_task_moves_to_the_powerful_role():
    """2026-12-05: with subagentModelPowerful retired, a failed sub-agent had
    nothing to move to and the person got "Falló"."""
    from nanobot.household.subagents import should_escalate

    cfg = _retired_cfg()
    parent = LLMRuntime.capture(make_provider(), "cheap", context_window_tokens=1000)
    assert should_escalate("error", "worker", config=cfg)
    assert not should_escalate("error", "strong", config=cfg)  # already the strong one
    assert subagent_runtime(parent, rescue=True, config=cfg).model == "strong"
    # complex background work stays where the retirement put it
    assert subagent_runtime(parent, complex=True, config=cfg).model == "worker"
    # a powerful sub-agent tier, when set, still wins
    assert subagent_runtime(parent, rescue=True, config=_cfg()).model == "thinker"


@pytest.mark.asyncio
async def test_a_failed_task_continues_on_the_powerful_role(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    RUNTIME.config = _retired_cfg()
    runs = []

    async def fake_run(self, record):
        runs.append(record.runtime.model)
        return SimpleNamespace(stop_reason="error" if len(runs) == 1 else "completed")

    monkeypatch.setattr("nanobot.agent.subagent.SubagentManager._run_admitted_subagent", fake_run)
    record = SimpleNamespace(runtime=LLMRuntime.capture(loop.provider, "worker", context_window_tokens=1000),
                             session=SimpleNamespace(messages=[{"role": "user", "content": "descomprimí"}]),
                             status=SimpleNamespace(task_id="t1", label="unzip"),
                             origin={"channel": "websocket", "chat_id": "homeweb:999000111:2026-12-05"})
    outcome = await loop.subagents._run_admitted_subagent(record)
    assert runs == ["worker", "strong"] and outcome.stop_reason == "completed"


@pytest.mark.asyncio
async def test_a_rescue_spawn_starts_on_the_powerful_role(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    RUNTIME.config = _retired_cfg()
    seen = {}

    async def fake_spawn(self, task, *args, runtime=None, **kw):
        seen["model"] = runtime.model
        return "started"

    monkeypatch.setattr("nanobot.agent.subagent.SubagentManager.spawn", fake_spawn)
    parent = LLMRuntime.capture(loop.provider, "cheap", context_window_tokens=1000)
    await loop.subagents.spawn("descomprimí los zips", runtime=parent, rescue=True,
                               session_key="websocket:homeweb:999000111:2026-12-05")
    assert seen["model"] == "strong"


# --- a profession keeps its model past the chat turn (household/professions.py) ---

ARCHITECT = "websocket:homeweb:999000111:2026-12-27:arq"


def _professions(monkeypatch, **extra):
    from nanobot.household import routing

    cfg = Config.model_validate({"agents": {"defaults": {
        "model": "cheap", "provider": "custom", "subagentModel": "worker",
        "modelPowerful": "thinker", "subagentReasoningEffort": "low",
        "modelProfiles": {"architect": "draws", "notifications": "house", "events": "worker"},
        "providerProfiles": {"architect": "anthropic"},
        "reasoningEffortProfiles": {"architect": "high"}, **extra}}})
    monkeypatch.setattr(RUNTIME, "config", cfg)
    monkeypatch.setattr(routing, "_provider_for", lambda *a, **k: make_provider(default_model="draws"))
    return cfg


def _in_architect(loop, monkeypatch, persona="Never draw a plan by hand."):
    from nanobot.household import professions
    from nanobot.household.context_extras import STANDING_KEY

    monkeypatch.setattr(professions, "_LIVE", {})
    session = loop.sessions.get_or_create(ARCHITECT)
    monkeypatch.setattr(loop.sessions, "get_existing", lambda key: session if key == ARCHITECT else None)
    session.metadata[professions.PROFILE_KEY] = "architect"
    session.metadata[STANDING_KEY] = persona


@pytest.mark.asyncio
async def test_background_work_from_a_profession_keeps_its_model_and_rules(tmp_path, monkeypatch):
    loop = _loop(tmp_path)
    _professions(monkeypatch)
    _in_architect(loop, monkeypatch)
    seen = {}

    async def fake_spawn(self, task, *args, runtime=None, **kwargs):
        from nanobot.household.activity import ACTIVITY
        from nanobot.household.subagents import _HARNESS_OK

        seen.update(task=task, model=runtime.model, effort=runtime.generation.reasoning_effort,
                    pi=_HARNESS_OK.get(), activity=ACTIVITY.get())
        return "ok"

    monkeypatch.setattr("nanobot.agent.subagent.SubagentManager.spawn", fake_spawn)
    parent = LLMRuntime.capture(loop.provider, "cheap", context_window_tokens=1000)
    await loop.subagents.spawn("Model the bracket", runtime=parent, session_key=ARCHITECT)
    assert (seen["model"], seen["effort"], seen["pi"]) == ("draws", "high", False)
    assert seen["task"].startswith("Model the bracket") and "Never draw a plan by hand." in seen["task"]
    assert seen["activity"] is None  # its tools do not keep the chat turn alive

    # The turn died before the session knew: the API names the profession itself.
    await loop.subagents.spawn("Another", runtime=parent, session_key="websocket:new", profile="architect")
    assert seen["model"] == "draws"
    # The ordinary chat, and the roles that are not professions, as before.
    await loop.subagents.spawn("Plain", runtime=parent, session_key="websocket:plain")
    assert seen["model"] == "worker" and seen["task"] == "Plain"
    await loop.subagents.spawn("Judge", runtime=parent, session_key="websocket:n", profile="notifications")
    assert seen["model"] == "worker"


def test_a_professions_model_has_the_full_budget_and_nothing_above_it(monkeypatch):
    from nanobot.household.subagents import iteration_budget, should_escalate

    cfg = _professions(monkeypatch, routing={"mode": "active", "maxEscalationsPerTurn": 1,
                                             "escalateOn": ["max_iterations"],
                                             "complexIterations": 80, "everydayIterations": 40})
    assert iteration_budget("draws", cfg) == 80 and iteration_budget("worker", cfg) == 40
    assert not should_escalate("max_iterations", "draws", cfg)
    assert should_escalate("max_iterations", "worker", cfg)  # though the events role is on it too


def test_the_conversation_remembers_its_profession(tmp_path, monkeypatch):
    from nanobot.household import professions

    loop = _loop(tmp_path)
    _professions(monkeypatch)
    monkeypatch.setattr(professions, "_LIVE", {})
    session = SimpleNamespace(metadata={})
    for said, kept in (("architect", "architect"), (None, "architect"), ("notifications", None), ("architect", "architect"),
                       ("", None)):
        token = professions.TURN_PROFILE.set(said)
        professions.remember(session, ARCHITECT)
        professions.TURN_PROFILE.reset(token)
        # A turn that was cut saved nothing, and its work still belongs to it.
        assert professions.of(loop, ARCHITECT) == kept, said
        assert session.metadata.get(professions.PROFILE_KEY) == kept, said
    assert professions.runtime(loop, "websocket:plain") is None


@pytest.mark.asyncio
async def test_the_result_is_told_by_the_profession(tmp_path, monkeypatch):
    from nanobot.agent.loop import AgentLoop

    loop = _loop(tmp_path)
    _professions(monkeypatch)
    _in_architect(loop, monkeypatch)
    monkeypatch.setattr(AgentLoop, "_build_turn", AsyncMock())
    ctx = _result_turn()
    ctx.runtime, ctx.attributes, ctx.kind = None, {}, None
    ctx.session_key = ARCHITECT
    await loop._household_build_turn(ctx)
    assert ctx.runtime.model == "draws"
    ctx.runtime, ctx.session_key = None, "websocket:plain"
    await loop._household_build_turn(ctx)
    assert ctx.runtime is None

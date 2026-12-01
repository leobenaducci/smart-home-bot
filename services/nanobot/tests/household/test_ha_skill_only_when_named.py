"""The home-assistant skill runs only when the person named Home Assistant,
where the devices tool is there to answer instead (household, 2026-12-01)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

from household.fork_compat import AgentRunner
from nanobot.agent.tools.shell import ExecTool
from nanobot.household.skill_roots import HOUSEHOLD_SKILLS_DIR
from nanobot.household.skill_translation import not_asked_for
from nanobot.providers.base import LLMResponse, ToolCallRequest

HA = str(Path(HOUSEHOLD_SKILLS_DIR) / "home-assistant" / "SKILL.md")
WITH_DEVICES = frozenset({"exec", "mcp_devices_find", "mcp_devices_set"})


def said(*texts):
    return [{"role": "user", "content": t} for t in texts]


def test_named_or_not():
    for text in ["¿qué luces están prendidas en el living?", "me ha dicho Tomi que la luz no anda",
                 "prendé la luz de la oficina"]:
        assert "only for when the person asks" in not_asked_for("home-assistant", said(text), WITH_DEVICES)
    for text in ["revisá en Home Assistant cómo se llama la luz", "en HA, ¿qué área tiene la lámpara?",
                 "¿qué automatización usa el botón?", "automatizá las luces del patio",
                 "fix the automation for the porch"]:
        assert not_asked_for("home-assistant", said(text), WITH_DEVICES) is None, text


def test_a_recent_message_counts_and_an_old_one_does_not():
    assert not_asked_for("home-assistant", said("mirá en Home Assistant", "¿y la otra?"), WITH_DEVICES) is None
    old = said("mirá en Home Assistant", "gracias", "ok", "¿y la del living?")
    assert not_asked_for("home-assistant", old, WITH_DEVICES)


def test_without_the_devices_tool_nothing_changes():
    assert not_asked_for("home-assistant", said("¿qué luces están prendidas?"), frozenset({"exec"})) is None
    assert not_asked_for("chores", said("x"), WITH_DEVICES) is None


def test_the_runner_answers_the_call_with_the_refusal():
    r = LLMResponse(content=None, tool_calls=[ToolCallRequest(
        id="c1", name="__skill_translate",
        arguments={"path": HA, "invocation": {"skill": "home-assistant", "action": "search_ha",
                                              "search": "living"}})])
    spec = SimpleNamespace(tools=SimpleNamespace(tool_names=sorted(WITH_DEVICES)), model="m",
                           session_key="websocket:homeweb:user1:2026-12-01:1")
    out = asyncio.run(AgentRunner._maybe_translate_skill_calls(
        None, r, spec, said("¿qué luces están prendidas en el living?")))
    command = out.tool_calls[0].arguments.get("command", "")
    assert not ExecTool._python_payloads(command) and "devices tool" in command

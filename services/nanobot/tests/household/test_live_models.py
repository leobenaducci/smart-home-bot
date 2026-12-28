"""household: a role's model switched on the settings page, with no restart (live_models.py)."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any

import pytest
from agent.conftest import make_provider

from nanobot.config.schema import Config
from nanobot.household import live_models, routing, subagents
from nanobot.household.runtime import RUNTIME

OPUS, SOL = "claude-opus-5-6", "gpt-6.2-sol"


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    routing._PROVIDERS.clear()
    monkeypatch.setenv("NANOBOT_SHARED_STATE_DIR", str(tmp_path))
    config = Config.model_validate({
        "agents": {"defaults": {
            "model": "claude-haiku-5-5", "provider": "anthropic", "modelPowerful": "claude-sonnet-5-6",
            "subagentModel": "claude-haiku-5-5", "subagentProvider": "anthropic",
            "subagentModelPowerful": "claude-sonnet-5-6", "subagentProviderPowerful": "anthropic",
            "planModel": "claude-haiku-5-5", "visionModel": "eyes", "visionProvider": "openai",
            "modelProfiles": {"architect": OPUS, "events": "house"},
            "reasoningEffortProfiles": {"architect": "high"}}},
        "providers": {"openai": {"apiKey": "k"}, "anthropic": {"apiKey": "k"}},
    })
    monkeypatch.setattr(RUNTIME, "config", config)
    monkeypatch.setattr(RUNTIME, "loop", None)
    return config


class _Loop:
    def __init__(self) -> None:
        self.provider: Any = make_provider(default_model="claude-haiku-5-5")
        self.provider.provider_name = "anthropic"
        self.context_window_tokens = 128_000
        self.sessions = SimpleNamespace(get_existing=lambda key: None)


def say(tmp_path, **roles: Any) -> None:
    new = tmp_path / "new"
    new.write_text(json.dumps({r: {"model": m, "provider": p} for r, (m, p) in roles.items()}))
    os.replace(new, tmp_path / live_models.FILE)


def test_the_next_turn_runs_on_the_new_model_and_back(cfg, tmp_path):
    loop = _Loop()
    assert routing.resolve_runtime(loop, profile="architect").model == OPUS
    say(tmp_path, architect=(SOL, "openai"), everyday=("gpt-6-luna", "openai"))
    run = routing.resolve_runtime(loop, profile="architect")
    assert (run.model, run.generation.reasoning_effort) == (SOL, "high")
    assert run.provider is not loop.provider
    assert routing.resolve_runtime(loop).model == "gpt-6-luna"
    assert routing.resolve_runtime(loop, powerful=True).model == "claude-sonnet-5-6"
    say(tmp_path, architect=(OPUS, "anthropic"), everyday=("claude-haiku-5-5", "anthropic"))
    assert routing.resolve_runtime(loop, profile="architect").model == OPUS
    assert routing.resolve_runtime(loop) is None     # the loop's own


def test_only_the_role_named_moves(cfg, tmp_path):
    loop = _Loop()
    say(tmp_path, everyday=("gpt-6-luna", "openai"))
    assert routing.resolve_runtime(loop, plan=True).model == "claude-haiku-5-5"
    assert routing.resolve_runtime(loop, vision=True).model == "eyes"
    assert routing.resolve_runtime(loop, profile="events").model == "house"
    parent = SimpleNamespace(provider=loop.provider, model="x", context_window_tokens=1)
    assert subagents._subagent_model_runtime(parent, cfg, complex=False, rescue=False,
                                             session_key=None).model == "claude-haiku-5-5"


def test_the_hard_background_work_follows_powerful(cfg, tmp_path):
    say(tmp_path, powerful=("gpt-6.1-terra", "openai"))
    parent = SimpleNamespace(provider=_Loop().provider, model="x", context_window_tokens=1)
    assert subagents._subagent_model_runtime(parent, cfg, complex=True, rescue=False,
                                             session_key=None).model == "gpt-6.1-terra"
    assert "gpt-6.1-terra" in subagents._strong_models(cfg)


def test_a_model_that_cannot_be_built_leaves_the_roles_own(cfg, tmp_path, monkeypatch):
    real = routing._provider_for

    def build(config, name, *a, **k):
        if name == "openai":
            raise ValueError("no key")
        return real(config, name, *a, **k)

    monkeypatch.setattr(routing, "_provider_for", build)
    say(tmp_path, architect=(SOL, "openai"))
    assert routing.resolve_runtime(_Loop(), profile="architect").model == OPUS


def test_a_broken_file_keeps_what_was_in_use(cfg, tmp_path):
    say(tmp_path, architect=(SOL, "openai"))
    assert live_models.of("architect") == (SOL, "openai")
    (tmp_path / live_models.FILE).write_text("{half")
    assert live_models.of("architect") == (SOL, "openai")
    (tmp_path / live_models.FILE).unlink()
    assert live_models.of("architect") is None

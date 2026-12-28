"""household: which model a turn runs on, by role (fork B3, first part).

HomeCore names a *role* -- a Profession (``profile``) or ``powerful`` -- and
the roster lives in this process's config (``modelProfiles``,
``providerProfiles``, ``reasoningEffortProfiles``, ``modelPowerful``...), so a
client never has to know which model serves it. Upstream has model presets
and a per-session resolver but no roles; this turns a role into an
``LLMRuntime`` for ``process_direct(runtime=...)``.

A role on the default provider reuses the loop's provider; one on another
provider gets its own client from upstream's ``make_provider`` (cached).
OpenCode Go is refused by upstream routing (household area 7), whatever the
role says. ``plan=True`` is the planner (``planModel``/``planProvider``) that
a ``long`` turn runs on; unset, the turn keeps the everyday model.
``plan_step=True`` is ``planStepModel``/``planStepProvider`` (plan_steps.py).

Fallback (A5, the fork's ``_outage_fallback_for``): a role on the default
provider reuses the loop's provider, whose ``fallbackModels`` chain (the
household's ``modelFallback``) takes the role's own model as its primary, so
the role falls back like the everyday model does. A role on another provider
falls back to the same chain (household decision, 2026-11-21; the fork gave it none), and
vision never takes one.

Rotation (``modelRotation``): a role -- ``everyday``, ``planner`` or a
profession such as ``designer`` -- may list several ``{model, provider}`` arms
instead of one model. Each *conversation* gets one arm, chosen from a sha256
of its session key, so every turn of it stays on the same model (a warm cache,
one voice) and a month of conversations splits evenly between them for the
household to compare. The arm replaces the role's single model; the role's
effort still applies.

Local first (``localFirst``): ``{provider, model, roles, probeTimeoutS,
upTtlS, downTtlS, reasoningEffort, contextWindowTokens}``. A model on the
household's own card answers the listed roles' turns (``everyday``, the plain
turn; ``planner``, a ``long`` turn's planner) while its server is up. Before
the turn, ``GET <provider apiBase>/models`` with the provider's key decides --
at most ``probeTimeoutS``, cached ``upTtlS`` when up and ``downTtlS`` when
down -- so a busy card costs a turn half a second, never the retry ladder. Up,
the turn runs on the local model with the role's cloud model (its arm, when
rotated) as its first fallback and the household chain after it: a server
that goes away mid-turn hands the rest to the model the turn would have had.
Down, the turn runs on the cloud model as if the local one did not exist.
Never for vision, plan steps, professions, ``powerful``, escalations or
sub-agents. The server is started and stopped on the host as the card comes
free and is wanted (the deployer's job); this side only asks whether it is up.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import time
from typing import Any

from loguru import logger

from nanobot.household import live_models
from nanobot.household.runtime import RUNTIME

_PROVIDERS: dict[tuple[str, str, bool], Any] = {}


def rotation_arm(defaults: Any, role: str, session_key: str | None) -> tuple[str, str | None] | None:
    """(model, provider) of the arm this conversation gets for *role*, or None
    when the role does not rotate. No session key: the first arm, so the
    choice is still the same every time."""
    arms = list((getattr(defaults, "model_rotation", None) or {}).get(role) or [])
    arms = [a for a in arms if getattr(a, "model", "")]
    if not arms:
        return None
    index = (int(hashlib.sha256(session_key.encode()).hexdigest(), 16) % len(arms)
             if session_key else 0)
    return arms[index].model, arms[index].provider


def role_route(defaults: Any, *, powerful: bool = False, profile: str | None = None,
               vision: bool = False, plan: bool = False, plan_step: bool = False,
               session_key: str | None = None) -> tuple[str, str | None, str | None] | None:
    """(model, provider, reasoning effort) for a role, or None for the default turn."""
    if vision and defaults.vision_model:
        return defaults.vision_model, defaults.vision_provider, None
    if plan_step and defaults.plan_step_model:  # effort: routing.planStepEffort (plan_steps)
        return defaults.plan_step_model, defaults.plan_step_provider, None
    if plan and defaults.plan_model:
        model, provider = (rotation_arm(defaults, "planner", session_key)
                           or (defaults.plan_model, defaults.plan_provider))
        return model, provider, (getattr(defaults, "plan_reasoning_effort", None)
                                 or defaults.reasoning_effort_default)
    if profile and (profile in defaults.model_profiles
                    or rotation_arm(defaults, profile, session_key)):
        model, provider = (rotation_arm(defaults, profile, session_key)
                           or (defaults.model_profiles[profile], defaults.provider_profiles.get(profile)))
        return model, provider, defaults.reasoning_effort_profiles.get(profile)
    if powerful and (defaults.model_powerful or rotation_arm(defaults, "powerful", session_key)):
        model, provider = (rotation_arm(defaults, "powerful", session_key)
                           or (defaults.model_powerful, defaults.provider_powerful))
        return model, provider, defaults.reasoning_effort_powerful
    arm = rotation_arm(defaults, "everyday", session_key)
    if arm:
        return arm[0], arm[1], defaults.reasoning_effort_default
    if defaults.reasoning_effort_default:
        return defaults.model, None, defaults.reasoning_effort_default
    return None


def _provider_for(config: Any, provider_name: str, model: str, effort: str | None,
                  *, chain: bool = True) -> Any:
    key = (provider_name, model, chain)
    if key not in _PROVIDERS:
        from nanobot.config.schema import ModelPresetConfig
        from nanobot.providers.factory import _make_provider_core, make_provider

        d = config.agents.defaults
        preset = ModelPresetConfig(
            model=model, provider=provider_name, max_tokens=d.max_tokens,
            context_window_tokens=d.context_window_tokens, temperature=d.temperature,
            reasoning_effort=effort,
        )
        # Household decision, 2026-11-21: a role on another provider falls back to the main
        # provider's `fallbackModels` (the household's `modelFallback`, whose
        # entries name the default provider). The fork gave it no rescue.
        # Vision never takes a chain: a text model cannot stand in for it.
        build = make_provider if chain else _make_provider_core
        _PROVIDERS[key] = build(config, preset=preset)
    return _PROVIDERS[key]


def provider_beside(current: Any, config: Any, provider_name: str | None, model: str,
                    effort: str | None = None) -> Any:
    """The provider *model* belongs to: *current* when it is that one already,
    else its own client. No name means the config's default provider -- not
    whatever *current* happens to be, which on a role's turn (notifications on
    the house's own server, say) is another account that never heard of it."""
    home = config.agents.defaults.provider
    name = provider_name or home
    on = getattr(current, "provider_name", None)
    if current is not None and (on == name or on is None or name == "auto"):
        return current
    return _provider_for(config, name, model, effort)


def resolve_runtime(loop: Any, *, powerful: bool = False, profile: str | None = None,
                    vision: bool = False, plan: bool = False, plan_step: bool = False,
                    config: Any = None, session_key: str | None = None) -> Any:
    """An LLMRuntime for the role, or None to let the loop pick its own."""
    from nanobot.utils.llm_runtime import LLMRuntime

    cfg = config or RUNTIME.config
    if cfg is None:
        return None
    d = cfg.agents.defaults
    route = role_route(d, powerful=powerful, profile=profile, vision=vision, plan=plan,
                       plan_step=plan_step, session_key=session_key)
    # Switched on the settings page since this config was written.
    if not (vision or plan or plan_step):
        live = live_models.of(profile or ("powerful" if powerful else "everyday"))
        if live and live[0] != (route[0] if route else d.model):
            effort = route[2] if route else d.reasoning_effort_default
            try:
                if live[1] != d.provider:
                    _provider_for(cfg, live[1], live[0], effort)
                route = (*live, effort)
            except Exception as exc:  # no key for it: the config's model answers
                logger.warning("switched model {}/{} unavailable ({}); keeping the role's",
                               live[1], live[0], exc)
    if route is None:
        return None
    model, provider_name, effort = route
    try:
        if provider_name and provider_name != d.provider:
            # Notifications on a local model get no chain either. HomeCore
            # sends every phone notification to Alfred when that model is
            # local (NOTIF_JUDGE_ALL), because judging them costs card time
            # and nothing else; a hosted fallback would turn a busy card into
            # one paid turn per notification, ads included.
            from nanobot.household.private import is_local_provider

            local_notifications = profile == "notifications" and is_local_provider(provider_name)
            provider = _provider_for(cfg, provider_name, model, effort,
                                     chain=not vision and not local_notifications)
        else:
            provider = loop.provider
            if vision:
                # Never a text model in place of the vision one (fork: "not
                # applied to visionModel: different modality").
                from nanobot.providers.fallback_provider import FallbackProvider

                if isinstance(provider, FallbackProvider):
                    provider = provider._primary
    except Exception as exc:  # a role must not take the turn down
        logger.warning("role route {}/{} unavailable ({}); using the default model",
                       provider_name, model, exc)
        return None
    runtime = LLMRuntime.capture(
        provider, model, context_window_tokens=getattr(loop, "context_window_tokens", None)
        or d.context_window_tokens,
    )
    if effort:
        runtime = dataclasses.replace(
            runtime, generation=dataclasses.replace(runtime.generation, reasoning_effort=effort),
        )
    return runtime


# --- local first ---------------------------------------------------------

# apiBase -> (up, when the answer goes stale)
_LOCAL_STATE: dict[str, tuple[bool, float]] = {}
_LOCAL_LOCK: asyncio.Lock | None = None


def _provider_block(config: Any, name: str) -> Any:
    extra = getattr(config.providers, "model_extra", None) or {}
    return extra.get(name) or getattr(config.providers, name, None)


async def local_up(config: Any, clock=time.monotonic) -> bool:
    """Is the local server answering? One probe at a time, cached (``upTtlS`` /
    ``downTtlS``); never longer than ``probeTimeoutS``."""
    global _LOCAL_LOCK
    lf = config.agents.defaults.local_first
    block = _provider_block(config, lf.provider) if lf else None
    base = str(getattr(block, "api_base", "") or "").rstrip("/")
    if not base:
        return False
    cached = _LOCAL_STATE.get(base)
    if cached and clock() < cached[1]:
        return cached[0]
    if _LOCAL_LOCK is None:
        _LOCAL_LOCK = asyncio.Lock()
    async with _LOCAL_LOCK:
        cached = _LOCAL_STATE.get(base)
        if cached and clock() < cached[1]:
            return cached[0]
        up = await _probe(base, str(getattr(block, "api_key", "") or ""), lf.probe_timeout_s)
        _LOCAL_STATE[base] = (up, clock() + (lf.up_ttl_s if up else lf.down_ttl_s))
        if not cached or cached[0] != up:
            logger.info("local model {} at {} is {}", lf.model, base, "up" if up else "down")
        return up


async def _probe(base: str, key: str, timeout: float) -> bool:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{base}/models",
                                 headers={"Authorization": f"Bearer {key}"} if key else {})
        return r.status_code == 200 and bool((r.json() or {}).get("data"))
    except Exception:  # down, slow, refused, not JSON: all mean "not now"
        return False


def _local_provider(config: Any, lf: Any, cloud_model: str, cloud_provider: str | None,
                    cloud_effort: str | None) -> Any:
    """The local model, with the role's cloud model as its first fallback and
    the household chain after it."""
    key = ("local", lf.provider, lf.model, cloud_provider or "", cloud_model)
    if key not in _PROVIDERS:
        from nanobot.config.schema import ModelPresetConfig
        from nanobot.household.outages import HouseholdFallbackProvider
        from nanobot.providers.factory import _make_provider_core, _resolve_fallback_presets

        d = config.agents.defaults
        window = lf.context_window_tokens or d.context_window_tokens
        local = ModelPresetConfig(model=lf.model, provider=lf.provider, max_tokens=d.max_tokens,
                                  context_window_tokens=window, temperature=d.temperature,
                                  reasoning_effort=lf.reasoning_effort)
        cloud = ModelPresetConfig(model=cloud_model, provider=cloud_provider or d.provider,
                                  max_tokens=d.max_tokens, context_window_tokens=d.context_window_tokens,
                                  temperature=d.temperature, reasoning_effort=cloud_effort)
        chain = [cloud, *_resolve_fallback_presets(config, cloud)]
        _PROVIDERS[key] = HouseholdFallbackProvider(
            primary=_make_provider_core(config, preset=local),
            fallback_presets=chain,
            provider_factory=lambda fb: _make_provider_core(config, preset=fb),
            primary_context_window_tokens=window,
            fallback_preset_names=[None] * len(chain),
        )
    return _PROVIDERS[key]


async def local_first_runtime(loop: Any, role: str, *, session_key: str | None = None,
                              config: Any = None,
                              cloud: tuple[str, str | None, str | None] | None = None) -> Any:
    """The local runtime for *role* (``everyday``, ``planner`` or ``subagent``) when it is
    listed and its server is up, else None. Its first fallback is the model
    the role would otherwise have run on: its rotation arm for this
    conversation, or its configured model."""
    from nanobot.utils.llm_runtime import LLMRuntime

    cfg = config or RUNTIME.config
    lf = cfg.agents.defaults.local_first if cfg is not None else None
    if not lf or not lf.provider or not lf.model or role not in (lf.roles or []):
        return None
    if not await local_up(cfg):
        return None
    d = cfg.agents.defaults
    if cloud is not None:   # the caller knows its cloud model (a sub-agent's is its own)
        cloud_model, cloud_provider, cloud_effort = cloud
    else:
        route = role_route(d, plan=role == "planner", session_key=session_key)
        cloud_model, cloud_provider, cloud_effort = route or (d.model, None, d.reasoning_effort_default)
    try:
        provider = _local_provider(cfg, lf, cloud_model, cloud_provider, cloud_effort)
    except Exception as exc:  # a misconfigured local model must not take the turn down
        logger.warning("local model {}/{} unavailable ({}); staying on {}", lf.provider, lf.model,
                       exc, cloud_model)
        return None
    runtime = LLMRuntime.capture(provider, lf.model,
                                 context_window_tokens=lf.context_window_tokens
                                 or getattr(loop, "context_window_tokens", None) or d.context_window_tokens)
    return dataclasses.replace(
        runtime, generation=dataclasses.replace(runtime.generation, reasoning_effort=lf.reasoning_effort),
    )

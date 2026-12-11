"""household: the Private space -- a conversation that leaves nothing behind
and never leaves this machine (fix request #10, docs/private-space.md).

The portal keeps the conversation in the browser tab and sends the earlier
transcript inside each turn's one user message, so this side keeps nothing
between turns:

- a fresh, non-persistent session per request (``SessionPolicy(persist=False,
  log_content=False)``, nanobot's own "temporary chat" policy): no session
  row, no memory journal, nothing for consolidation or Dream;
- the model is ``modelProfiles.private`` on a *local* provider, built without
  the household's fallback chain and never replaced by the default model. If
  it is missing, not local, or does not answer, the turn ends with
  ``UNAVAILABLE`` -- it is never retried anywhere else;
- the tools that write or send something somewhere are not offered, and exec
  runs only the runtime's own skill translations;
- the log never carries the text, the date or the login.

A request is private when its profile is ``private`` *or* its chat_id's scope
is ``private``: either alone is enough, so a client that forgets one is still
held to it.
"""

from __future__ import annotations

import contextvars
import os
import uuid
from typing import Any

from nanobot.agent.hook import AgentHook, AgentHookContext
from nanobot.agent.tools.registry import ToolRegistry

PRIVATE = "private"
# What the person reads when the local model cannot do the turn.
UNAVAILABLE = ("The local model did not answer; nothing was sent anywhere else. "
               "Try again in a moment.")
# A private chat_id sent with another space's profile.
MIXED = ("This conversation is private, but the request named another space. "
         "Nothing was run.")

# Not offered in a private turn: each one writes something down, sends
# something off this machine, or starts work that outlives the turn.
BLOCKED_TOOLS = frozenset({
    "spawn", "subagent", "cron", "message",
    "write_file", "edit_file", "apply_patch",
    "plan", "web_search", "web_fetch",
    "create_goal", "update_goal", "generate_image", "whatsapp",
    "my", "run_cli_app", "send_session_message",
    "exec_session", "list_exec_sessions",
})
BLOCKED_TOOL_PREFIXES = ("mcp_brightdata",)

# Skills refused in a private turn: they file things (self-improve), message
# people (whatsapp, family-message, notifications), make images (studio) or
# hand the conversation to another space (profession).
BLOCKED_SKILLS = frozenset({
    "self-improve", "whatsapp", "notifications", "family-message",
    "studio", "profession", "image", "image-generation",
})

# Local providers: Ollama servers and the house's everyday local model. Never
# ollama_cloud, which is hosted despite its prefix.
_LOCAL_EXACT = frozenset({"ollama", "everyday_local"})

# Set for the length of a private turn, read by skill translation.
PRIVATE_TURN: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "household_private_turn", default=False)


class PrivateUnavailable(RuntimeError):
    """The local model cannot do this private turn."""


def chat_id_scope(chat_id: Any) -> str:
    """The 4th segment of ``homeweb:<login>:<day>:<scope>``, or ''."""
    parts = str(chat_id or "").split(":")
    return parts[3] if len(parts) >= 4 and parts[0] == "homeweb" else ""


def is_private(profile: Any, chat_id: Any) -> bool:
    return str(profile or "").strip() == PRIVATE or chat_id_scope(chat_id) == PRIVATE


def refusal(profile: Any, chat_id: Any) -> str | None:
    """Why a request cannot run, or None: a private conversation sent with
    another space's profile is refused rather than guessed at."""
    p = str(profile or "").strip()
    if chat_id_scope(chat_id) == PRIVATE and p and p != PRIVATE:
        return MIXED
    return None


def session_key() -> str:
    """A key no other turn shares and nothing can find again."""
    return f"{PRIVATE}:{uuid.uuid4().hex}"


def is_local_provider(name: str | None) -> bool:
    n = str(name or "").strip()
    return n in _LOCAL_EXACT or (n.startswith("ollama_") and n != "ollama_cloud")


def blocked_tool(name: str) -> bool:
    return name in BLOCKED_TOOLS or name.startswith(BLOCKED_TOOL_PREFIXES)


def runtime(loop: Any, config: Any = None) -> Any:
    """The private turn's LLMRuntime: ``modelProfiles.private`` on its own,
    chainless provider. Raises PrivateUnavailable instead of falling back."""
    from nanobot.household.routing import RUNTIME, _provider_for
    from nanobot.utils.llm_runtime import LLMRuntime

    cfg = config or RUNTIME.config
    if cfg is None:
        raise PrivateUnavailable("no configuration")
    d = cfg.agents.defaults
    model = (d.model_profiles or {}).get(PRIVATE)
    if not model:
        raise PrivateUnavailable("modelProfiles.private is not set")
    provider_name = (d.provider_profiles or {}).get(PRIVATE) or d.provider
    if not is_local_provider(provider_name):
        raise PrivateUnavailable(f"provider {provider_name!r} is not a local one")
    effort = (d.reasoning_effort_profiles or {}).get(PRIVATE)
    try:
        # chain=False always, even on the default provider: loop.provider
        # carries modelFallback, whose entries are hosted.
        provider = _provider_for(cfg, provider_name, model, effort, chain=False)
    except Exception as exc:
        raise PrivateUnavailable(f"provider {provider_name!r} unavailable: {exc}") from exc
    rt = LLMRuntime.capture(
        provider, model,
        context_window_tokens=getattr(loop, "context_window_tokens", None) or d.context_window_tokens,
    )
    if effort:
        import dataclasses

        rt = dataclasses.replace(
            rt, generation=dataclasses.replace(rt.generation, reasoning_effort=effort))
    return rt


def tools(registry: ToolRegistry) -> ToolRegistry:
    """The private turn's registry: everything not blocked, with exec hidden
    and limited to the runtime's skill translations (plan steps' rule)."""
    from nanobot.household.plan_steps import StepTools

    reg = StepTools()
    for name in registry.tool_names:
        if blocked_tool(name):
            continue
        tool = registry.get(name)
        if tool is not None and not reg.has(name):
            reg.register(tool)
    return reg


def skill_refusal(skill: str) -> str | None:
    if not PRIVATE_TURN.get() or skill not in BLOCKED_SKILLS:
        return None
    return (f"This is a private conversation: the '{skill}' skill would write or send "
            f"something outside it, so it was not run. Say so, and offer to do it from "
            f"an ordinary chat.")


def usage_key(session_key: str | None) -> str | None:
    """What telemetry records for a private turn: the scope, nothing else."""
    if session_key and str(session_key).startswith(f"{PRIVATE}:"):
        return PRIVATE
    return session_key


def discard_media(paths: list[str] | None) -> None:
    for p in paths or []:
        try:
            os.unlink(p)
        except OSError:
            pass


class ErrorWatch(AgentHook):
    """Notices a model error in the turn, so the caller can end it with
    UNAVAILABLE instead of the runner's generic apology."""

    def __init__(self) -> None:
        super().__init__()
        self.failed = False

    async def after_iteration(self, context: AgentHookContext) -> None:
        if getattr(context, "stop_reason", None) == "error":
            self.failed = True

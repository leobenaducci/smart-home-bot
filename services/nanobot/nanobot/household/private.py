"""household: the Private space -- a conversation that never leaves this
house (fix request #10, docs/private-space.md).

Until 2026-12-15 it was also incognito (the tab held it, nothing was kept);
the household changed that: it is kept like any chat, only on this machine,
with a memory of its own (``household.private_memory``):

- a durable session per conversation, under an opaque key
  (``SessionPolicy(persist=True, log_content=False)``): kept in the session
  store, never written to a log, compacted into the *private* journal;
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
# `programmer_local` is the Programmer's local model, lent to this chat by the
# deployer (`programmer-local:`), started on demand on this machine's card.
_LOCAL_EXACT = frozenset({"ollama", "everyday_local", "programmer_local"})

# Skills that run in a private turn and nowhere else: a skill says so itself,
# `metadata: {"nanobot": {"privateOnly": true}}`, when what it reads must only
# ever reach a model on this machine (a person's money, say). Outside a private
# turn it is left out of the prompt and refused by name. Learned from the
# skills each time a prompt is built (`note_private_only`), because a remote
# skill can arrive or change while the assistant runs.
_PRIVATE_ONLY: set[str] = set()
# What marks such a skill's data, so no other way reaches it outside a private
# turn either: `privateOnly: {"signals": [...], "env": [...]}` -- text (a file
# name, a share folder) and environment variables whose name and host:port a
# file read, a shell command or another skill's call must not carry. Without
# these, the skill being refused is a polite request: the same figures sit in
# a database file in the workspace and in statements on the share.
_PRIVATE_SIGNALS: set[str] = set()
_MIN_SIGNAL = 4
PRIVATE_DATA_REFUSAL = (
    "Error: this reaches '{signal}', which belongs to '{skill}' and is only read in "
    "the Private chat, where only this house's own model sees it. "
    "Do not try another way. Tell the person in one short sentence to ask in the "
    "Private chat.")
_SIGNAL_OWNER: dict[str, str] = {}
# The Private chat's own data, a signal whatever the skills say: its memory
# directory and the store its sessions are kept in (household.private_memory).
_CHAT_OWNER = "the Private chat"
_STATIC_SIGNALS = {"private-memory": _CHAT_OWNER, "sessions.sqlite3": _CHAT_OWNER}
_PRIVATE_SIGNALS.update(_STATIC_SIGNALS)
_SIGNAL_OWNER.update(_STATIC_SIGNALS)
PRIVATE_ONLY_REFUSAL = (
    "'{skill}' only answers in the Private chat, where only this house's own model "
    "reads it. Tell the person that in one short sentence and "
    "suggest they ask it there. Do not try another way to get the same information.")

# Set for the length of a private turn, read by skill translation.
PRIVATE_TURN: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "household_private_turn", default=False)


# Set as well for the turns that read what other people wrote (WhatsApp, email).
# They run on the local model like the Private chat, but a stranger's words are
# in front of it, so the person's own private data stays out of its reach.
READER_SCOPES = frozenset({"wa-scout", "wa-cover", "mail-intake"})
# Of those, the ones whose answer is sent to somebody else: they get the
# conversation they were given and nothing to look anything else up with -- no
# tool, no skill -- so there is nothing personal within reach to say.
REPLY_SCOPES = frozenset({"wa-cover"})
# The rest may look at a picture, read the calendar and use the shopping list,
# and nothing else: a reader that had been told to make a reminder and had no
# tool for one went looking, and called the climate control over a message
# about a barbecue (2026-12-27). A reminder is a line in its answer, which the
# portal reads and sets (home-core, _reader_reminders).
READER_TOOLS = ("exec", "describe_image")   # exec: skill translations only (StepTools)
READER_SKILLS = frozenset({"calendar", "grocery"})
READER_TURN: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "household_reader_turn", default=False)


def in_private_chat() -> bool:
    return PRIVATE_TURN.get() and not READER_TURN.get()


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


def session_key(chat_id: Any = None) -> str:
    """The conversation's durable key (``household.private_memory``), or, for a
    request that names no conversation, a key no other turn shares."""
    from nanobot.household.private_memory import durable_key

    return durable_key(chat_id) or f"{PRIVATE}:{uuid.uuid4().hex}"


def is_durable(key: Any) -> bool:
    """A private conversation's key, as opposed to a throwaway one."""
    from nanobot.household.private_memory import is_durable as durable

    return durable(key)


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
    from nanobot.household.private_memory import PrivateMemoryTool

    reg.register(PrivateMemoryTool())  # the private memory: here and nowhere else
    return reg


def reader_tools(registry: ToolRegistry) -> ToolRegistry:
    """What a turn that reads other people's messages is given."""
    from nanobot.household.plan_steps import StepTools

    reg = StepTools()
    for name in READER_TOOLS:
        if (tool := registry.get(name)) is not None:
            reg.register(tool)
    return reg


def skill_refusal(skill: str) -> str | None:
    if READER_TURN.get() and skill not in READER_SKILLS:
        return (f"The '{skill}' skill is not available while reading other people's messages, so it "
                f"was not run. Here there are only {' and '.join(sorted(READER_SKILLS))}, and a reminder "
                f"is a REMIND line in your answer. Do not look for another way.")
    if not PRIVATE_TURN.get() or skill not in BLOCKED_SKILLS:
        return None
    return (f"This is a private conversation: the '{skill}' skill would write or send "
            f"something outside it, so it was not run. Say so, and offer to do it from "
            f"an ordinary chat.")


def note_private_only(skills: Any) -> None:
    """Remember which skills declare themselves private-only (a SkillsLoader)."""
    try:
        found: set[str] = set()
        owners: dict[str, str] = {}
        for entry in skills.list_skills(filter_unavailable=False):
            flag = skills._get_skill_meta(entry["name"]).get("privateOnly")
            if flag is not True and not isinstance(flag, dict):
                continue
            found.add(entry["name"])
            if isinstance(flag, dict):
                for signal in _signals_of(flag):
                    owners.setdefault(signal, entry["name"])
    except Exception:  # noqa: BLE001 -- keep what was known rather than forget a rule
        return
    _PRIVATE_ONLY.clear()
    _PRIVATE_ONLY.update(found)
    _SIGNAL_OWNER.clear()
    _SIGNAL_OWNER.update(owners)
    _SIGNAL_OWNER.update(_STATIC_SIGNALS)
    _PRIVATE_SIGNALS.clear()
    _PRIVATE_SIGNALS.update(_SIGNAL_OWNER)


def _signals_of(flag: dict) -> list[str]:
    out = [str(x).strip() for x in flag.get("signals") or [] if isinstance(x, str)]
    for var in flag.get("env") or []:
        if not isinstance(var, str) or not var.strip():
            continue
        out.append(var.strip())
        url = (os.environ.get(var.strip()) or "").strip()
        host = url.split("://", 1)[-1].split("/", 1)[0]
        # A bare loopback is every service on the box, not this one's.
        if host and host.split(":", 1)[0] not in ("127.0.0.1", "localhost"):
            out.append(host)
    return [x for x in out if len(x) >= _MIN_SIGNAL]


def private_data_refusal(*texts: str) -> str | None:
    """The refusal for text that reaches a private-only skill's data outside a
    private turn, or None."""
    if in_private_chat() or not _PRIVATE_SIGNALS:
        return None
    for text in texts:
        low = str(text or "").lower()
        for signal in sorted(_PRIVATE_SIGNALS, key=len, reverse=True):
            if signal.lower() in low:
                return PRIVATE_DATA_REFUSAL.format(signal=signal, skill=_SIGNAL_OWNER[signal])
    return None


def hidden_skills() -> set[str]:
    """The skills a prompt leaves out: the private-only ones, outside a private turn."""
    return set() if in_private_chat() else set(_PRIVATE_ONLY)


def private_only_notice(names: list[str]) -> str:
    """What an ordinary turn is told about the skills it was not given."""
    return ("# Private-only skills\n\n"
            f"These answer only in the Private chat, never here: {', '.join(names)}. "
            "When a request needs one, say so in one short sentence and suggest the "
            "person ask in the Private chat. Do not look for the same information "
            "another way.")


def private_only_refusal(skill: str) -> str | None:
    if in_private_chat() or skill not in _PRIVATE_ONLY:
        return None
    return PRIVATE_ONLY_REFUSAL.format(skill=skill)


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

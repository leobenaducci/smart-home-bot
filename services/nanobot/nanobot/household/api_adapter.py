"""household: the fork's view of the agent loop, on upstream's AgentLoop.

``api_server`` was written against the fork's loop: ``process_direct`` took
``powerful`` and ``profile``, sub-agents took ``context``/``complex``/
``media`` and were cancelled by id alone, and sessions were read
synchronously. This adapter answers those names with upstream's structure so
the server itself stays nearly verbatim.
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from nanobot.agent.hook import AgentHook, AgentHookContext


class _UsageHook(AgentHook):
    """Reports each model call's usage the way the fork's progress did."""

    def __init__(self, on_progress: Any, model: str | None) -> None:
        super().__init__()
        self._on_progress = on_progress
        self._model = model

    async def after_iteration(self, context: AgentHookContext) -> None:
        usage = context.usage
        if usage is None or self._on_progress is None:
            return
        # v0.4.1's LLMUsage says input/output; the fork's dict said
        # prompt/completion, which is what the API's usage step reads.
        payload = {
            "prompt_tokens": (getattr(usage, "input_tokens", None)
                              or getattr(usage, "prompt_tokens", 0) or 0),
            "completion_tokens": (getattr(usage, "output_tokens", None)
                                  or getattr(usage, "completion_tokens", 0) or 0),
            "model": self._model,
        }
        try:
            await self._on_progress("", usage=payload)
        except Exception:
            logger.debug("api usage step failed", exc_info=True)


def _household_manager(loop: Any) -> bool:
    from nanobot.household.subagents import HouseholdSubagentManager

    return isinstance(getattr(loop, "subagents", None), HouseholdSubagentManager)


class _Subagents:
    def __init__(self, loop: Any) -> None:
        self._loop = loop

    async def spawn(
        self,
        task: str,
        *,
        context: str | None = None,
        complex: bool = False,  # noqa: A002 - the fork's name
        origin_channel: str = "api",
        origin_chat_id: str = "default",
        session_key: str | None = None,
        media: list[str] | None = None,
        harness: bool = True,
        rescue: bool = False,
        profile: str | None = None,
        **_ignored: Any,
    ) -> str:
        text = f"{context}\n\n---\n\n{task}" if context else task
        from nanobot.utils.llm_runtime import LLMRuntime

        runtime = LLMRuntime.capture(
            self._loop.provider, self._loop.model,
            context_window_tokens=self._loop.context_window_tokens,
        )
        kwargs = ({"media": media, "complex": complex, "harness": harness, "rescue": rescue,
                   "profile": profile}
                  if _household_manager(self._loop) else {})
        return await self._loop.subagents.spawn(
            text,
            origin_channel=origin_channel,
            origin_chat_id=origin_chat_id,
            session_key=session_key,
            runtime=runtime,
            **kwargs,
        )

    async def cancel(self, task_id: str) -> bool:
        manager = self._loop.subagents
        record = getattr(manager, "_tasks", {}).get(task_id)
        if record is None or record.status.finished_at is not None:
            return False
        await manager.cancel(task_id, record.status.owner)
        return True


class _Sessions:
    def __init__(self, loop: Any) -> None:
        self._loop = loop

    def get_or_create(self, key: str) -> Any:
        from nanobot.session.manager import Session

        return self._loop.sessions.get_existing(key) or Session(key=key)


class LoopAdapter:
    def __init__(self, loop: Any) -> None:
        self._loop = loop
        self.subagents = _Subagents(loop)
        self.sessions = _Sessions(loop)

    @property
    def workspace(self) -> Any:
        return self._loop.workspace

    @property
    def cron_service(self) -> Any:
        return getattr(self._loop, "cron_service", None)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._loop, name)

    async def process_direct(
        self,
        content: str,
        *,
        powerful: bool = False,
        profile: str | None = None,
        on_progress: Any = None,
        **kwargs: Any,
    ) -> Any:
        from nanobot.household.routing import resolve_runtime

        if profile == "private":
            return await self._process_private(content, on_progress=on_progress, **kwargs)

        # Only a role the caller asked for is preset. A plain turn is left to
        # the loop, which classifies it like a chat turn and applies the
        # default effort itself (turn_router); presetting it here whenever
        # `reasoningEffortDefault` is set skipped routing for every API turn.
        runtime = (resolve_runtime(self._loop, powerful=powerful, profile=profile,
                                   session_key=kwargs.get("session_key"))
                   if powerful or profile else None)
        model = runtime.model if runtime is not None else getattr(self._loop, "model", None)
        extra: dict[str, Any] = {}
        if runtime is not None:
            extra["runtime"] = runtime
        if on_progress is not None:
            extra["on_progress"] = on_progress
            extra["hooks"] = [_UsageHook(on_progress, model)]
        from nanobot.household.professions import TURN_PROFILE

        token = TURN_PROFILE.set(profile or "")
        try:
            return await self._loop.process_direct(content=content, **kwargs, **extra)
        finally:
            TURN_PROFILE.reset(token)

    async def _process_private(self, content: str, *, on_progress: Any = None, **kwargs: Any) -> Any:
        """A Private-space turn (household.private): its own session, kept
        when it names a conversation and never logged; the local model with
        no chain; the reduced registry. Raises PrivateUnavailable rather than
        answering on anything else."""
        from nanobot.household import private
        from nanobot.session.manager import SessionPolicy

        watch = private.ErrorWatch()
        kwargs.pop("hooks", None)
        token = private.PRIVATE_TURN.set(True)
        # What the request's chat_id said this was: by here a private turn's key
        # and chat_id are its own, so neither can say it is a reader's.
        scope = str(kwargs.pop("scope", None) or "")
        reader = private.READER_TURN.set(scope in private.READER_SCOPES)
        from nanobot.agent.tools.registry import ToolRegistry

        if scope in private.REPLY_SCOPES:
            tools = ToolRegistry()
        elif scope in private.READER_SCOPES:
            # Registered on the first chat turn; a reader may come before one.
            getattr(self._loop, "_ensure_describe_image", lambda: None)()
            tools = private.reader_tools(self._loop.tools)
        else:
            tools = private.tools(self._loop.tools)
        try:
            runtime = private.runtime(self._loop)  # raises PrivateUnavailable
            hooks: list[Any] = [watch]
            if on_progress is not None:
                hooks.append(_UsageHook(on_progress, runtime.model))
            result = await self._loop.process_direct(
                content=content,
                runtime=runtime,
                tools=tools,
                hooks=hooks,
                on_progress=on_progress,
                _run_extra_hooks_for_ephemeral=True,
                _session_policy=SessionPolicy(
                    persist=private.is_durable(kwargs.get("session_key")), log_content=False),
                **kwargs,
            )
        finally:
            private.PRIVATE_TURN.reset(token)
            private.READER_TURN.reset(reader)
            # Pictures sent with the turn are not kept past it.
            private.discard_media(kwargs.get("media"))
        if watch.failed:
            raise private.PrivateUnavailable("the local model returned an error")
        return result

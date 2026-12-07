"""household: a checklist for work that takes several steps, done in the chat.

Ported from the fork's ``agent/tools/plan.py`` (plans 1/4, the planner). The
tool is registered by ``HouseholdAgentLoop``, which gives every turn a fresh
``TurnPlan``; ``spec`` defaults to the run in progress
(``runner.CURRENT_RUN_SPEC``), so ``set`` grows that run's call budget. The
planner model is ``planModel`` (``household/routing.py``, ``plan=True``).
The step runner (``executor``) and the step shell guard are
``household/plan_steps.py`` (A2, A3). A4: ``MODE_NOTE`` tells a ``long`` turn
to plan, ``TurnBudgetHook`` gives a cheap turn ``routing.everydayIterations``,
and past the time limit the loop hands the steps left to a sub-agent.

Since 2026-09-24 a request the router labels ``long`` -- several steps, several
systems, checking one thing against another -- runs on the everyday model in
the chat rather than on the powerful one or in the background. What made that
fail before was structure, not the model: asked to cross-reference the lights
with Home Assistant, the turn spent its call budget on shell placeholders and
stopped "repeating the same action without progress". So the model first
writes a short plan, then works through it one step at a time:

* ``set`` -- the steps (1 to 10). Each step buys the turn ``per_step`` more
  model calls, so a plan of six steps is not held to the budget of a one-line
  question.
* ``done`` -- a step finished, with a note. The person sees "✓ 2/6 …" as it
  happens.
* ``show`` -- the checklist so far.

Past ``limit_s`` in the chat, ``done`` tells the model to stop and write one
line; the loop hands the steps left to a sub-agent, with what is done, and the
answer arrives later in the same conversation.
"""
from __future__ import annotations

import asyncio
import math
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from nanobot.agent.hook import AgentHook
from nanobot.agent.tools.base import Tool, tool_parameters
from nanobot.agent.tools.schema import (ArraySchema, IntegerSchema, StringSchema,
                                        tool_parameters_schema)

MAX_STEPS = 10
HEARTBEAT_S = 10.0
TIME_UP = ("Time is up for doing this in the chat. Do not call any more tools: "
           "write one short line saying what is done so far. The steps left "
           "continue in the background on their own, and the answer arrives here.")

# What a `long` turn is told (fork `_run_agent_loop`). A smaller model runs
# each step and sees only that step: it follows an instruction well and works
# one out badly (2026-09-24: Home Assistant called six times where chores.list
# was meant). So the planner, which reads the whole request, says exactly what
# to call.
MODE_NOTE = (
    "Mode: this request takes several steps. First call the plan tool with "
    "action=set and 3-8 steps, then call it with action=run for each "
    "step in order and read the result before the next. If a result calls "
    "for it, change the plan; if a step needs the person's decision, ask. "
    "Each step is run by a smaller model that sees only that step, so write "
    "it as an exact instruction: the tool or skill action to call, with its "
    "arguments (names, ids, values from earlier steps written out), and what "
    "to report back. One action per step, or one action repeated over a list "
    "you spell out. Example: 'Call skill lights, action flash_light, for each "
    "of: Oficina Tomi, Luz Paula. Report which calls succeeded.'")


@dataclass
class TurnPlan:
    """One turn's plan. The loop creates it; the tool fills it in."""
    limit_s: float = 300.0
    per_step: int = 12
    max_budget: int = 160
    spec: Any = None                     # the AgentRunSpec, whose budget grows
    progress: Callable[[dict], Awaitable[None]] | None = None
    started: float = field(default_factory=time.monotonic)
    steps: list[str] = field(default_factory=list)
    done: dict[int, str] = field(default_factory=dict)
    handoff: bool = False
    # Carries out one step and returns {"text", "by", "tools"} (AgentLoop):
    # the planner stays the everyday model; the steps can run on another.
    executor: Callable[[int], Awaitable[dict]] | None = None
    results: dict[int, str] = field(default_factory=dict)
    # What an earlier version of the plan found, labelled with that version's
    # step text. Setting the plan again replaces the steps, and results kept
    # under the old numbers then named steps that were no longer there:
    # "Step 2 (...)" on a one-step plan was an IndexError (2026-12-04).
    earlier: list[tuple[str, str]] = field(default_factory=list)
    by: dict[int, str] = field(default_factory=dict)
    tools: dict[int, list[str]] = field(default_factory=dict)
    running: int | None = None
    # The steps that may change something -- switch a lamp, add to a list,
    # send. The planner names them, and only when the person asked for that
    # change; every other step reads and nothing else (2026-09-24: a step
    # asked to cross-reference the lights turned every lamp in the house on).
    acts: set[int] = field(default_factory=set)
    # household (A4b): the step stopped mid-way at the time limit, if any.
    interrupted: int | None = None
    # Changes a read-only step tried and was refused, by step, until a run of
    # that step with it in acts goes through. Named again when the answer is
    # due: on 2026-11-29 the planner was told "Not done", gave up on the plan
    # and told the person the chores were split, and nothing had changed.
    refused: dict[int, list[str]] = field(default_factory=dict)

    def not_made(self) -> str:
        """The refused changes still standing, for the planner, or ''."""
        left = [f"step {k}: {', '.join(v)}" for k, v in sorted(self.refused.items()) if v]
        if not left:
            return ""
        return ("\n\nNOT MADE -- these changes were refused and nothing ran them since: "
                + "; ".join(left) + ". Tell the person plainly that they were not made. "
                "Do not say or imply they were.")

    def remaining(self) -> list[tuple[int, str]]:
        return [(i, s) for i, s in enumerate(self.steps, 1) if i not in self.done]

    def state(self, event: str) -> dict:
        """The checklist as the chat page draws it: the steps, which are done
        and with what note, and how long the turn has been at it."""
        return {"event": event, "steps": list(self.steps),
                "done": {str(i): n for i, n in self.done.items()},
                "running": self.running,
                "by": {str(i): b for i, b in self.by.items()},
                "tools": {str(i): t for i, t in self.tools.items()},
                "elapsed_s": int(time.monotonic() - self.started),
                "handoff": self.handoff}

    def found(self, skip: int | None = None, limit: int = 3000) -> list[str]:
        """Everything the steps found so far, earlier versions of the plan
        first, each labelled with the step text it answered."""
        out = [f"Before the plan changed, a step ({s}) found:\n{t[:limit]}" for s, t in self.earlier]
        out += [f"Step {i} ({self.steps[i - 1]}) found:\n{self.results[i][:limit]}"
                for i in sorted(self.results) if i != skip and 1 <= i <= len(self.steps)]
        return out

    def summary(self) -> str:
        lines = []
        for i, s in enumerate(self.steps, 1):
            mark = "✓" if i in self.done else "·"
            note = f" -- {self.done[i]}" if self.done.get(i) else ""
            lines.append(f"{mark} {i}. {s}{note}")
        return "\n".join(lines)


_current: ContextVar[TurnPlan | None] = ContextVar("turn_plan", default=None)


async def say(plan: TurnPlan, event: str) -> None:
    """Send the checklist to whoever is watching the turn. Narration only: a
    page that has gone away never costs the turn anything."""
    if plan.progress is not None:
        try:
            await plan.progress(plan.state(event))
        except Exception:                                  # noqa: BLE001
            pass


def begin(plan: TurnPlan) -> Any:
    """Make *plan* this turn's; returns the token to hand to ``end``."""
    return _current.set(plan)


def end(token: Any) -> None:
    _current.reset(token)


@tool_parameters(
    tool_parameters_schema(
        action=StringSchema("set: write the steps. run: carry out one step and get its result. "
                            "done: mark a step you did yourself. show: the checklist.",
                            enum=["set", "run", "done", "show"]),
        steps=ArraySchema(StringSchema("one step, as an exact instruction: the tool or skill "
                                       "action to call, its arguments, and what to report"),
                          description="For set: the steps, in order (1 to 10).", nullable=True),
        step=IntegerSchema(description="For run and done: the step's number.", nullable=True),
        note=StringSchema("For done: what came of it, in a few words.", nullable=True),
        acts=ArraySchema(IntegerSchema(description="a step number"),
                         description="For set: the steps that change something (switch, add, "
                                     "send, rename, delete) -- only ones the person asked for. "
                                     "Every other step can only read.", nullable=True),
        required=["action"],
    )
)
class PlanTool(Tool):
    """Plan a request that takes several steps, then tick the steps off."""

    @property
    def name(self) -> str:
        return "plan"

    @property
    def description(self) -> str:
        # The same tool serves two kinds of turn: one whose steps a step model
        # runs (`run`), and one -- the powerful model, a profession -- that does
        # them itself. In the second, set/run/done were each a round trip of
        # their own between the real calls: six of a CAD turn's ~29 model calls,
        # ~4 s each (2026-12-05). The reply to `set` says which kind this is.
        return ("For a request that takes several steps: set the steps first, then work through "
                "them in order as the reply to set says -- with run when a step model carries "
                "them out, otherwise yourself. When you do a step yourself, send plan done in the "
                "same response as the next step's first call, never as a call on its own. Not "
                "for a one-step request.")

    async def _say(self, plan: TurnPlan, event: str) -> None:
        await say(plan, event)

    def _grant(self, plan: TurnPlan, calls: int) -> None:
        spec = plan.spec
        if spec is None:  # household: the run in progress (an escalation is a new run)
            from nanobot.agent.runner import CURRENT_RUN_SPEC

            spec = CURRENT_RUN_SPEC.get()
        if spec is not None and calls > 0:
            spec.max_iterations = min(plan.max_budget, spec.max_iterations + calls)

    async def execute(self, action: str, steps: list[str] | None = None, step: int | None = None,
                      note: str | None = None, acts: list[int] | None = None,
                      **kwargs: Any) -> str:
        plan = _current.get()
        if plan is None:
            return "There is no plan in this turn: just do the request."
        if action == "set":
            clean = [str(s).strip()[:200] for s in (steps or []) if str(s).strip()][:MAX_STEPS]
            if not clean and acts and plan.steps:
                # Only the acts: the refusal says "set the plan again with step
                # N in acts", and a model reads that as sending just the acts.
                # Refusing it threw them away, and the next run was refused
                # again (2026-11-29).
                plan.acts = {int(a) for a in acts
                             if isinstance(a, int) and 1 <= a <= len(plan.steps)}
                await self._say(plan, "set")
                named = ", ".join(str(a) for a in sorted(plan.acts)) or "none"
                return (f"Steps unchanged; the steps that may change something are now: {named}. "
                        f"Run them again (action=run).")
            if not clean:
                return "Give the steps: a list of 1 to 10 short strings."
            granted_before = len(plan.steps)
            plan.earlier = (plan.earlier + [(plan.steps[i - 1], plan.results[i])
                                            for i in sorted(plan.results)
                                            if 1 <= i <= len(plan.steps)])[-MAX_STEPS:]
            plan.steps, plan.done, plan.refused = clean, {}, {}
            plan.results, plan.by, plan.tools = {}, {}, {}
            plan.acts = {int(a) for a in (acts or [])
                         if isinstance(a, int) and 1 <= a <= len(clean)}
            self._grant(plan, plan.per_step * max(0, len(clean) - granted_before))
            await self._say(plan, "set")
            if plan.executor is not None:
                reads = ("" if plan.acts else
                         " Every step only reads: to change something the person asked for, "
                         "set the plan again with that step in acts.")
                return (f"Plan saved, {len(clean)} steps.{reads} Call plan with action=run and step=1. "
                        f"Read each result before the next: change the plan (set again) if a "
                        f"result calls for it, and ask the person if a step needs their decision.")
            return (f"Plan saved, {len(clean)} steps. You do them yourself; do not call run. "
                    f"Start step 1 now ({clean[0]}). Mark a step done (action=done, its number "
                    f"and a short note) in the same response as the next step's first call. If a "
                    f"step needs the person's decision, stop and ask them.")
        if action == "done":
            if not plan.steps:
                return "Set the steps first (action=set)."
            if not isinstance(step, int) or not 1 <= step <= len(plan.steps):
                return f"step must be a number from 1 to {len(plan.steps)}."
            plan.done[step] = (note or "").strip()[:200]
            await self._say(plan, "done")
            left = plan.remaining()
            if not left:
                return "Every step is done. Write the answer for the person now." + plan.not_made()
            if time.monotonic() - plan.started > plan.limit_s:
                plan.handoff = True
                return TIME_UP
            nxt, text = left[0]
            warn = ""
            if plan.refused.get(step):
                warn = (f" Step {step}'s change was refused and has not been made "
                        f"({', '.join(plan.refused[step])}): marking it done does not make it.")
            return f"Step {step} done.{warn} Next: step {nxt}, {text}."
        if action == "run":
            if not plan.steps:
                return "Set the steps first (action=set)."
            if not isinstance(step, int) or not 1 <= step <= len(plan.steps):
                return f"step must be a number from 1 to {len(plan.steps)}."
            if plan.executor is None:
                return (f"Do step {step} yourself; there is no need to call run. Send plan done "
                        f"with your next step's first call.")
            if plan.handoff or (plan.done and time.monotonic() - plan.started > plan.limit_s):
                plan.handoff = True
                return TIME_UP
            plan.running = step
            await self._say(plan, "run")
            # A step on a local model can take minutes and says nothing while
            # it works. The checklist goes out again every few seconds: the
            # card's clock moves, and the API server's stall timer -- which
            # hands a silent turn to a sub-agent -- sees the turn is alive
            # (measured 2026-09-24: a 70 s step was taken for a dead turn).
            async def _heartbeat() -> None:
                while True:
                    await asyncio.sleep(HEARTBEAT_S)
                    await self._say(plan, "run")
            beat = asyncio.ensure_future(_heartbeat())
            # household (A4b): a step may not outlive the chat's time limit.
            # Upstream owns the turn until it ends, so the fork's detach (the
            # same run going on after the reply) does not fit; instead a step
            # still running at the limit is stopped, and the steps left --
            # this one included -- go to a sub-agent with what is done
            # (HouseholdAgentLoop._hand_off), before the API's own
            # request timeout would cut the turn and lose them.
            work = asyncio.ensure_future(plan.executor(step))
            try:
                if math.isfinite(plan.limit_s):
                    left = plan.limit_s - (time.monotonic() - plan.started)
                    finished, _ = await asyncio.wait({work}, timeout=max(0.0, left))
                    if not finished:
                        work.cancel()
                        await asyncio.gather(work, return_exceptions=True)
                        plan.handoff, plan.interrupted = True, step
                        return TIME_UP
                res = await work
            except asyncio.CancelledError:
                work.cancel()
                raise
            finally:
                beat.cancel()
                plan.running = None
            text = str(res.get("text") or "").strip() or "(the step returned nothing)"
            plan.results[step] = text[:3000]
            plan.by[step] = str(res.get("by") or "")
            plan.tools[step] = list(res.get("tools") or [])[:20]
            plan.refused[step] = list(res.get("refused") or [])
            plan.done[step] = text.splitlines()[0][:160]
            await self._say(plan, "done")
            left = plan.remaining()
            nxt = (f"Next: step {left[0][0]}, {left[0][1]}." if left
                   else "Every step is done: write the answer for the person now. Say only "
                        "what the steps actually did -- nothing was tested or checked "
                        "unless a step's tools did it." + plan.not_made())
            # A step that called nothing produced reasoning, not data: the
            # planner must know before it passes it on as fact.
            unchecked = ("" if plan.tools.get(step) else
                         "\n(This step called no tools: its result is the step model's own "
                         "reasoning over earlier results, not checked data. Verify it with a "
                         "tool, or present it as unconfirmed.)")
            return f"Step {step} result:\n{text[:3000]}{unchecked}\n\n{nxt}"
        if action == "show":
            return plan.summary() or "No steps yet."
        return "action must be set, done or show."


class TurnBudgetHook(AgentHook):
    """household: the cheap tier's call budget for one turn (A4).

    Upstream gives every turn ``maxToolIterations``; the fork gave a turn the
    classifier sent to the cheap tier ``routing.everydayIterations``. Applied
    to the turn's first run only (an escalated run keeps the loop's budget),
    before the first model call, so a plan's grants add to it.
    """

    def __init__(self, budget: int, *, exact: bool = False) -> None:
        super().__init__()
        self._budget = budget
        self._exact = exact  # a sub-agent's budget may exceed the loop's (A7)
        self._applied = False

    async def before_run(self, context: Any) -> None:
        if self._applied:
            return
        from nanobot.agent.runner import CURRENT_RUN_SPEC

        spec = CURRENT_RUN_SPEC.get()
        if spec is not None:
            spec.max_iterations = (self._budget if self._exact
                                   else min(spec.max_iterations, self._budget))
            self._applied = True

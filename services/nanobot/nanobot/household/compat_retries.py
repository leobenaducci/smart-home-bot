"""household: the fork's narrow 400 retries on OpenAI-compatible providers (D1).

A 400 is usually wrong the same way twice, so upstream does not retry it.
The fork had three exceptions, because each one changes nothing the person
chose and each one made a whole model unreachable without it:

- **effort refusal**: NanoGPT names the accepted ``reasoning_effort`` levels
  in its refusal ("Supported values are: none, high"); the nearest accepted
  level is remembered per model and sent instead (ties go up);
- **temperature refusal** ("only 1 is allowed for this model"): the model is
  remembered as taking no temperature and the request re-sent without it;
- **streaming only** (Together: "This model only supports streaming"): the
  non-streamed call is re-sent down the streaming path. Without it the
  household's Together fallback was unreachable during an outage.

Called from ``OpenAICompatProvider.chat``/``chat_stream`` (the same thin
wrappers that settle a reasoning echo). Errors only: a good reply is never
re-sent.
"""

from __future__ import annotations

import inspect
import re
from contextvars import ContextVar
from typing import Any, Awaitable, Callable

from loguru import logger

NO_TEMPERATURE: set[str] = set()
EFFORTS_ACCEPTED: dict[str, tuple[str, ...]] = {}
EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def accepted_efforts(text: str | None) -> tuple[str, ...] | None:
    text = text or ""
    if "reasoning_effort" not in text:
        return None
    m = re.search(r"[Ss]upported values are:?\s*([a-z][a-z ,]*)", text)
    if not m:
        return None
    levels = tuple(v.strip() for v in m.group(1).split(",") if v.strip())
    return levels or None


def nearest_effort(want: str, accepted: tuple[str, ...]) -> str:
    if want in accepted:
        return want
    order = EFFORT_ORDER
    at = order.index(want) if want in order else order.index("low")
    known = [a for a in accepted if a in order] or list(accepted)
    return min(known, key=lambda a: (abs(order.index(a) - at) if a in order else 99,
                                     -(order.index(a) if a in order else 0)))


def rejected_temperature(text: str | None) -> bool:
    text = (text or "").lower()
    return "temperature" in text and (
        "only 1" in text or "not support" in text or "unsupported" in text
        or "invalid" in text or "does not support" in text)


def requires_streaming(text: str | None) -> bool:
    text = (text or "").lower()
    return "stream" in text and (
        "only supports streaming" in text
        or "only support streaming" in text
        or ('"stream": true' in text or "'stream': true" in text)
        or ("must" in text and "stream" in text and "true" in text))


def refuses_temperature(model_name: str | None) -> bool:
    return bool(model_name) and model_name.lower() in NO_TEMPERATURE


def _bind(fn: Callable[..., Any], messages: Any, args: tuple, kwargs: dict) -> dict[str, Any]:
    bound = inspect.signature(fn).bind(messages, *args, **kwargs)
    return dict(bound.arguments)


async def call(provider: Any, *, streaming: bool, messages: Any, args: tuple,
               kwargs: dict) -> Any:
    inner: Callable[..., Awaitable[Any]] = (
        provider._chat_stream_unsettled if streaming else provider._chat_unsettled)
    call_kw = _bind(inner, messages, args, kwargs)
    model = call_kw.get("model") or provider.default_model or ""
    names = {model.lower(), provider._request_model_name(model).lower()}
    want = call_kw.get("reasoning_effort")
    for name in names:
        if want and name in EFFORTS_ACCEPTED:
            call_kw["reasoning_effort"] = nearest_effort(want, EFFORTS_ACCEPTED[name])
    response = await inner(**call_kw)
    if getattr(response, "finish_reason", None) != "error":
        return response
    text = response.content
    if not streaming and requires_streaming(text):
        logger.info("provider: {} answers only streamed; re-sending on the streaming path", model)
        stream_kw = _bind(provider._chat_stream_unsettled, call_kw.pop("messages"), (), call_kw)
        return await provider._chat_stream_unsettled(**stream_kw)
    accepted = accepted_efforts(text)
    if accepted and call_kw.get("reasoning_effort"):
        for name in names:
            EFFORTS_ACCEPTED[name] = accepted
        retry = nearest_effort(call_kw["reasoning_effort"], accepted)
        if retry != call_kw["reasoning_effort"]:
            logger.info("provider: {} accepts reasoning_effort {} only; sending {}",
                        model, ", ".join(accepted), retry)
            call_kw["reasoning_effort"] = retry
            return await inner(**call_kw)
    if rejected_temperature(text) and not (names & NO_TEMPERATURE):
        NO_TEMPERATURE.update(names)
        logger.info("provider: {} refuses temperature; retrying without it", model)
        return await inner(**call_kw)
    return response


__all__ = ["accepted_efforts", "call", "nearest_effort", "refuses_temperature",
           "rejected_temperature", "requires_streaming"]


def normalize_outgoing(messages: list[dict]) -> None:
    """household: the fork's rules for the assistant messages a request carries.

    - An assistant message with tool calls is sent with content ``""``. Some
      OpenAI-compatible gateways refuse non-empty content beside tool calls,
      and ``null`` does not survive everywhere: Together answers 400 for it on
      gpt-oss and GLM-5.3 does not answer with valid JSON. Measured by the fork
      across every model the house ran, ``""`` was accepted by all six.
    - When any assistant message already carries ``reasoning_content``, the
      conversation is in thinking mode and every assistant message needs the
      field (DeepSeek's rule), even through a gateway whose spec has no
      thinking style -- DeepSeek on NanoGPT, the household's everyday route.
      ``""`` reads as "no thinking that turn".
    - Reasoning from *earlier* turns (before the latest user message) is
      emptied, the field kept (fork ``_strip_stale_reasoning``): it is scratch
      work for the turn that produced it, re-sent and billed on every later
      request otherwise. The key stays because a thinking model refuses an
      assistant message without it (absent or None: 400, "": 200). The
      current turn keeps its reasoning between a tool call and its result.
    """
    if not household_on():
        return
    thinking = any(m.get("role") == "assistant" and "reasoning_content" in m for m in messages)
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    for i, m in enumerate(messages):
        if m.get("role") != "assistant":
            continue
        if m.get("tool_calls"):
            m["content"] = ""
        if thinking and "reasoning_content" not in m:
            m["reasoning_content"] = ""
        elif i < last_user and m.get("reasoning_content"):
            m["reasoning_content"] = ""


def household_on() -> bool:
    from nanobot.household.skill_roots import household_enabled

    return household_enabled()


# Set around a call that must not think on this machine's own llama server either
# (the turn classifier). Only that call: notifications, events and the heartbeat ask
# for "none" too, but were measured on that server while it still thought.
LOCAL_EFFORT_NONE: ContextVar[bool] = ContextVar("local_effort_none", default=False)
_LOCAL_SERVERS = ("programmer_local", "everyday_local")


def sends_effort_none(spec: Any) -> bool:
    """An Ollama server (local or ollama.com) given reasoning_effort "none", or the
    house's own model server when the caller set LOCAL_EFFORT_NONE."""
    name = getattr(spec, "name", "") or ""
    if name in _LOCAL_SERVERS:
        return household_on() and LOCAL_EFFORT_NONE.get()
    return household_on() and (name == "ollama" or name.startswith("ollama_"))

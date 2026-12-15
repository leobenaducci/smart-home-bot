"""household: telemetry the fork kept on every run (B5).

- **Profiler feed**: upstream already observes every physical provider call
  (``set_llm_call_observer``, for its own ``llm_usage`` store). The gateway
  chains this observer behind it, so ``household/profiling.py`` -- the data
  behind ``/v1/debug/profile`` -- sees the same calls, attributed to the turn
  or task span that is open, with the provider that served each one.
- **Spans**: every household turn is a ``turn`` span and every sub-agent run a
  ``task`` span (``HouseholdAgentLoop`` / ``HouseholdSubagentManager``).
- **Usage report**: one POST per completed run to HomeCore's ``/chat/usage``
  (``household/usage_report.py``, verbatim), which is where ``usage.db`` lives:
  model, tokens, tool names, **the provider that served it** (a fallback is
  billed to the fallback), stop reason, route (tier, label, source,
  escalated_from) and the turn block (latency, errors, event codes).
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator

from loguru import logger

from nanobot.household.profiling import PROFILER, current_span


def usage_dict(usage: Any) -> dict[str, int]:
    """Upstream's ``LLMUsage`` (or a fork-shaped dict) as the fork's usage dict."""
    if not usage:
        return {}
    if isinstance(usage, dict):
        return {k: int(v) for k, v in usage.items() if isinstance(v, (int, float))}
    out = {"prompt_tokens": int(getattr(usage, "input_tokens", 0) or 0),
           "completion_tokens": int(getattr(usage, "output_tokens", 0) or 0),
           "total_tokens": int(getattr(usage, "total_tokens", 0) or 0)}
    cached = getattr(usage, "cache_read_tokens", None)
    if cached:
        out["cached_tokens"] = int(cached)
    return out


# What the reply held, for the call being observed right now. Upstream's
# ``LLMCallRecord`` leaves content out on purpose ("Sessions already own that
# content"), so without this every call reached the profiler with no text and
# no tool calls -- and was counted ``llm:empty``, the very event that exists to
# catch a model spending its whole budget thinking and answering nothing.
_SHAPE: ContextVar[dict[str, int] | None] = ContextVar("household_llm_shape", default=None)


def error_text(response: Any) -> str:
    """A failed call's own words, short: ``400 invalid_request_error: <message>``.

    A provider puts the failure in ``content`` (``Error: <body>`` or ``Error
    calling LLM: <exception>``); the body is usually the provider's JSON, whose
    ``message`` is the part worth reading. Not redacted here -- the profiler
    does that before it keeps anything."""
    text = str(getattr(response, "content", None) or "").strip()
    for prefix in ("Error calling LLM:", "Error:"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
            break
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    if isinstance(body, dict):
        inner = body.get("error") if isinstance(body.get("error"), dict) else body
        if isinstance(inner.get("message"), str):
            text = inner["message"]
    head = " ".join(str(x) for x in (getattr(response, "error_status_code", None),
                                     getattr(response, "error_type", None)
                                     or getattr(response, "error_kind", None)) if x)
    return f"{head}: {text}" if head and text else head or text


@contextmanager
def response_shape(response: Any) -> Iterator[None]:
    """Hold ``response``'s sizes while upstream's observer runs -- never its
    text, except a failed call's error, which is what the failure *is*."""
    try:
        shape = {"content_chars": len(getattr(response, "content", None) or ""),
                 "reasoning_chars": len(getattr(response, "reasoning_content", None) or ""),
                 "tool_calls": len(getattr(response, "tool_calls", None) or [])}
        if getattr(response, "finish_reason", None) == "error":
            shape["error"] = error_text(response)
    except Exception:  # noqa: BLE001 -- instrumentation never fails a call
        shape = None
    token = _SHAPE.set(shape)
    try:
        yield
    finally:
        _SHAPE.reset(token)


def observe_call(record: Any) -> None:
    """One upstream ``LLMCallRecord`` into the profiler, attributed to the open span."""
    try:
        span = current_span()
        if span is not None and getattr(record, "finish_reason", "") != "error":
            span.note(provider=record.provider, served_by=record.model)
        duration_s = max(0.0, float(record.duration_ms) / 1000.0)
        shape = dict(_SHAPE.get() or {}) if _SHAPE.get() is not None else None
        error = (shape.pop("error", None) if shape else None) or record.error_kind
        PROFILER.record_call(
            model=record.model, served_by=record.model, api_base=None,
            duration_s=duration_s, request_s=duration_s, attempts=1,
            finish_reason=record.finish_reason, usage=usage_dict(record.usage),
            stream=bool(record.stream), error=error,
            # Unknown is not empty: a call observed outside the seam says
            # nothing about its reply, and must not be counted as answerless.
            shape_known=shape is not None, **(shape or {}),
        )
    except Exception:  # noqa: BLE001 -- instrumentation never fails a call
        logger.debug("profiler observer failed", exc_info=True)


def chain(first: Callable[[Any], None] | None) -> Callable[[Any], None]:
    """Upstream's observer, then the household's."""
    def observer(record: Any) -> None:
        if first is not None:
            first(record)
        observe_call(record)

    return observer


def tool_names(messages: list[dict[str, Any]] | None) -> list[str]:
    names: list[str] = []
    for m in messages or []:
        for call in m.get("tool_calls") or []:
            fn = call.get("function") if isinstance(call, dict) else None
            name = (fn or {}).get("name") if isinstance(fn, dict) else None
            if name:
                names.append(name)
    return names


def turn_messages(ctx: Any) -> list[dict[str, Any]]:
    """The messages this turn added: ``all_messages`` is the whole transcript,
    history included, so counting tools over it gave every turn of a
    conversation the tools of every turn before it (a 6.7 s turn recorded 31
    calls, and the nightly review read that as looping). The turn starts
    after the messages it was built from; if the runner shortened the
    transcript mid-turn, after the last message from the person instead."""
    messages = list(getattr(ctx, "all_messages", None) or [])
    transcript = getattr(ctx, "transcript_input", None)
    start = transcript.message_count if transcript is not None else 0
    if not start or start > len(messages):
        start = next((i + 1 for i in range(len(messages) - 1, -1, -1)
                      if messages[i].get("role") == "user"), 0)
    return messages[start:]


def route_dict(route: Any) -> dict[str, Any] | None:
    if route is None:
        return None
    # `local`: the household's own model answered (localFirst) -- what the
    # portal's `route_source` column shows, next to the classifier's sources.
    out = {"tier": route.tier, "label": route.label,
           "source": "local" if getattr(route, "local", False) else route.source}
    if getattr(route, "arm", ""):
        out["arm"] = route.arm
    if getattr(route, "ms", None) is not None:
        out["classifier_ms"] = route.ms
    if getattr(route, "escalated_from", None):
        out["escalated"] = True
        out["escalated_from"] = route.escalated_from
    return out


def report(session_key: str | None, model: str | None, usage: Any, *, tools: list[str] | int = 0,
           route: dict[str, Any] | None = None, provider: str | None = None,
           stop_reason: str | None = None, span: Any = None,
           latency_ms: float | None = None) -> None:
    from nanobot.household.usage_report import report_usage

    span = span or current_span()
    provider = provider or (span.outcome.get("provider") if span is not None else None)
    try:
        report_usage(session_key, model, usage_dict(usage), tools, route=route,
                     provider=provider, stop_reason=stop_reason, span=span,
                     latency_ms=latency_ms)
    except Exception:  # noqa: BLE001
        logger.debug("usage report failed", exc_info=True)


__all__ = ["chain", "observe_call", "report", "response_shape", "report_cancelled", "route_dict", "tool_names",
           "usage_dict"]


def report_cancelled(session_key: str | None, model: str | None, span: Any,
                     route: dict[str, Any] | None = None) -> None:
    """A13: bill what a cancelled run spent (fork ``_billed_if_cut``).

    Stop, or the chat's time limit, cancels a turn before its report runs,
    so the costliest turns of the day were missing from usage.db."""
    from nanobot.household.usage_report import report_cut

    try:
        report_cut(session_key, model, span, route=route, stop_reason="cancelled")
    except Exception:  # noqa: BLE001 -- instrumentation never changes a cancel
        pass


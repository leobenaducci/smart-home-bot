"""household: outage windows per model, shared across the house (fork D1).

Upstream's ``FallbackProvider`` keeps one in-memory circuit per wrapper: three
consecutive failures of the primary skip it for 60 s, in this process only.
The fork learned an outage once for the whole house:

- a window per *model* at its gateway (base URL), not per wrapper, so every
  route reaching the same dead model skips it -- primary or fallback;
- an hour long (``MODEL_OUTAGE_COOLDOWN_S``): a vendor outage lasts hours;
- written to ``model-outages.json`` under ``NANOBOT_SHARED_STATE_DIR``
  (``household/outage_store.py``, verbatim), so the other members'
  containers skip it too.

``HouseholdFallbackProvider`` adds that around upstream's candidate walk: a
candidate inside a window answers a synthetic transient error at once, which
upstream's own rules treat as "try the next one". A candidate that failed
with an outage-shaped error opens its window as soon as another candidate
answers in its place -- the fork's rule, and only that: a rescue is what tells
a broken model from everything being down. When nothing rescues it, no window
opens (an earlier version opened one after three failures in a row; in a
mixed fleet that marked a model down in the file the fork's members read, on
evidence the fork treats as "the gateway is down"). When no candidate outside
a window answers, the ones inside are asked after all -- a slow answer beats
none.

Two failures are about the *account*, not the model, and close the whole
gateway at once, with no rescue needed as evidence (2026-12-24: the account
ran out of credit at night, and each turn asked it for every model in turn):

- **no credit** (``is_arrearage_response``: Anthropic's 400, a 402, Zen's
  ``CreditsError``, Ollama cloud's usage limits), for ``CREDIT_OUT_S``;
- **nobody there** (a refused connection), for ``UNREACHABLE_S``.

Both are short, because trying again costs one refused call and the household
gets its own model back that much sooner; both are shared like a model's
window, under ``*credit`` and ``*down`` in the place of a model name. The
first good answer from the account ends them.

``retries`` keeps the walk short: while another candidate waits, one that
fails gets a retry or two, not the whole ladder, so the first working rescue
answers within about 5 s of the first failure. ``provider_status`` tells the
portal, which tells the admins once.

Detours (A11, fork ``_serving_route``): while the admin page lends a server's
card to a benchmark it writes ``model-detours.json`` (``DetourStore``), and a
call for that gateway goes to the detour's model and provider until the
deadline. It is decided, not discovered, so no window opens and the chain is
not walked; a failing detour target is treated like any other candidate.
"""

from __future__ import annotations

import time
from typing import Any

from loguru import logger

from nanobot.household import provider_status
from nanobot.household.outage_store import SHARED_DETOURS, SHARED_OUTAGES
from nanobot.providers.base import RETRY_LIMIT, LLMProvider, LLMResponse
from nanobot.providers.fallback_provider import FallbackProvider

MODEL_OUTAGE_COOLDOWN_S = 3600.0
# One request that ran out of time says less than a model that kept refusing.
TIMEOUT_COOLDOWN_S = 300.0
CREDIT_OUT_S = 900.0
UNREACHABLE_S = 120.0
# In a window's model slot: the whole gateway. No model is named like this.
_CREDIT, _DOWN = "*credit", "*down"
# Longest a candidate may ask us to wait while another one could answer.
_PATIENCE_S = 2.0
FAILURE_THRESHOLD = 3

# gateway -> model -> monotonic deadline (this process); the shared store is
# the cross-process copy, in wall-clock time.
_LOCAL: dict[str, dict[str, float]] = {}
_FAILURES: dict[tuple[str, str], int] = {}


_NO_BASE = "provider:"  # a gateway with no base URL: windows stay in this process


def gateway_of(provider: Any) -> str:
    """The gateway half of a window's key, exactly as the fork wrote it (B5).

    The fork keyed the shared file by the provider's ``api_base`` with the
    trailing slash stripped and nothing else changed, and shared nothing for a
    provider without one. A mixed fleet (fork and trial containers) reads and
    writes one ``model-outages.json``, so the keys must match byte for byte.
    """
    base = getattr(provider, "api_base", None) or getattr(provider, "_effective_base", None) or ""
    base = str(base).rstrip("/")
    return base or _NO_BASE + str(getattr(provider, "provider_name", "") or "")


def model_key(model: str | None) -> str:
    """The model half, as the fork's ``LLMProvider._model_identity`` spelled it.

    The wire name after a ``vendor/`` prefix, lower-cased: six specs strip the
    prefix, so ``deepseek/DeepSeek-V4`` and ``deepseek-v4`` are one model and
    one outage."""
    return (model or "").split("/")[-1].strip().lower()


def _shared(gateway: str) -> bool:
    return bool(gateway) and not gateway.startswith(_NO_BASE)


def account_out(gateway: str) -> tuple[str, float] | None:
    """(``credit`` or ``down``, seconds left) while the whole gateway is out."""
    for key in (_CREDIT, _DOWN):
        local = _LOCAL.get(gateway, {}).get(key)
        left = max(0.0, local - time.monotonic()) if local else 0.0
        # Shared even for a provider with no base URL (Anthropic's own API):
        # its name is the same one in every container of the house.
        if left := left or SHARED_OUTAGES.remaining(gateway, key):
            return key[1:], left
    return None


def close_account(gateway: str, kind: str) -> None:
    seconds = CREDIT_OUT_S if kind == "credit" else UNREACHABLE_S
    _LOCAL.setdefault(gateway, {})[f"*{kind}"] = time.monotonic() + seconds
    SHARED_OUTAGES.mark(gateway, f"*{kind}", time.time() + seconds)
    logger.warning("outage: every model at {} skipped for {:.0f} s ({})", gateway, seconds, kind)


def reopen_account(gateway: str) -> None:
    for key in (_CREDIT, _DOWN):
        _LOCAL.get(gateway, {}).pop(key, None)
        if SHARED_OUTAGES.remaining(gateway, key):
            SHARED_OUTAGES.mark(gateway, key, 0)   # already past: pruned as it is written


def account_failure(response: LLMResponse) -> str | None:
    """``credit`` or ``down`` when the answer is about the account, not the model."""
    if response.finish_reason != "error":
        return None
    if LLMProvider.is_arrearage_response(response):
        return "credit"
    # A stream that broke off is a server that was there.
    if (response.error_kind == "connection" and response.error_status_code is None
            and "stream ended" not in (response.content or "")):
        return "down"
    return None


def retries(response: LLMResponse, *, first: bool, more: bool) -> int:
    """How often a failed candidate is asked again. ``more``: another follows.

    The last one keeps upstream's ladder, except for a refused connection."""
    if account_failure(response) == "down":
        return 1 if first or not more else 0
    if not more:
        return len(LLMProvider._CHAT_RETRY_DELAYS)
    wait = LLMProvider._extract_retry_after_from_response(response) or 0.0
    if response.error_kind == "timeout" or wait > _PATIENCE_S:
        return 0
    return 2 if first else 1


def _window_s(response: LLMResponse) -> float:
    """How long a rescued model is skipped: as long as it said, when it said."""
    if wait := LLMProvider._extract_retry_after_from_response(response):
        return min(max(wait, 1.0), MODEL_OUTAGE_COOLDOWN_S)
    return TIMEOUT_COOLDOWN_S if response.error_kind == "timeout" else MODEL_OUTAGE_COOLDOWN_S


def remaining(gateway: str, model: str) -> float:
    """Seconds *model* is skipped for: its own window, or the account's."""
    if out := account_out(gateway):
        return max(out[1], _model_remaining(gateway, model))
    return _model_remaining(gateway, model)


def _model_remaining(gateway: str, model: str) -> float:
    key = model_key(model)
    local = _LOCAL.get(gateway, {}).get(key)
    left = max(0.0, local - time.monotonic()) if local else 0.0
    if left or not _shared(gateway):
        return left
    return SHARED_OUTAGES.remaining(gateway, key)


def mark_down(gateway: str, model: str, seconds: float = MODEL_OUTAGE_COOLDOWN_S) -> None:
    key = model_key(model)
    _LOCAL.setdefault(gateway, {})[key] = time.monotonic() + seconds
    if _shared(gateway):
        SHARED_OUTAGES.mark(gateway, key, time.time() + seconds)
    logger.warning("outage: {} at {} presumed down for {:.0f} s", model, gateway, seconds)


# Errors about the *request*, whatever status a gateway wraps them in. Zen
# answers a request every model would refuse -- an image no model reads -- as
# "upstream request failed: [invalid_request_error] ...", which looks like the
# gateway failing. A local model then "rescued" it by ignoring the image, and
# that rescue opened hour-long windows on gpt-6-sol and gpt-6-luna for the
# whole house (2026-12-06). The fallback is still taken; no window opens.
REQUEST_SHAPED_ERROR_MARKERS = (
    "invalid_request_error", "invalid image", "unsupported image", "image_url",
)


def request_shaped(response: LLMResponse) -> bool:
    text = " ".join(str(v or "") for v in (response.content, response.error_code,
                                           response.error_type)).lower()
    return any(marker in text for marker in REQUEST_SHAPED_ERROR_MARKERS)


def outage_shaped(response: LLMResponse) -> bool:
    """An error that says the model is unavailable, not that the request was wrong.

    Out of credit wins over the request-shaped markers: Anthropic answers a
    spent balance as a 400 `invalid_request_error`, which `request_shaped`
    would otherwise take for a bad request -- the fallback still ran, but no
    window opened, so every turn paid a failed call on the dead model first.
    """
    if response.finish_reason != "error":
        return False
    if LLMProvider.is_arrearage_response(response):
        return True
    return (FallbackProvider._should_fallback(response)
            and response.error_kind not in ("authentication", "oauth_auth_required")
            and response.error_code != "first_output_timeout"
            and not request_shaped(response))


def record(gateway: str, model: str, response: LLMResponse) -> None:
    key = (gateway, model_key(model))
    if response.finish_reason != "error":
        _FAILURES.pop(key, None)
        return
    if not FallbackProvider._should_fallback(response) or response.error_kind in (
        "authentication", "oauth_auth_required",
    ):
        return  # request-shaped or credential problems are not an outage of the model
    # Counted for /status-style diagnostics only; a window opens on a rescue.
    _FAILURES[key] = _FAILURES.get(key, 0) + 1


# Fork providers/base.py, measured 2026-09-02: a retired model, a parameter one
# model refuses ("input validation error" from gpt-oss on reasoning_effort
# "none"), and prompts past a model's context ceiling.
MODEL_SPECIFIC_ERROR_MARKERS = (
    "model_not_found", "model not found", "unknown model", "no such model", "does not exist",
    "decommissioned", "has been deprecated", "has been retired", "input validation error",
    "prompt is too long", "context length", "maximum context length",
    "reduce the length of the messages", "context_length",
)


def _skipped(model: str, left: float, account: str | None = None) -> LLMResponse:
    if account == "credit":   # what the person reads, and never worth a retry
        return LLMResponse(
            content=f"Model '{model}' is on an account that is out of credits ({left:.0f} s left)",
            finish_reason="error", error_code="insufficient_credits", error_should_retry=False,
        )
    return LLMResponse(
        content=f"Model '{model}' is inside a shared outage window ({left:.0f} s left)",
        finish_reason="error", error_kind="timeout", error_status_code=503,
        error_should_retry=True,
    )


class HouseholdFallbackProvider(FallbackProvider):
    """Upstream's wrapper plus shared per-model outage windows.

    Upstream's own circuit (three primary failures skip the primary for 60 s)
    is per *wrapper* and keyed on nothing. The household's role runtimes on
    the default provider (powerful, profiles, sub-agents, plans, heartbeat,
    classifier) all reuse the loop's wrapper with their own model, so that
    circuit would skip a healthy everyday model because the powerful one
    failed. The per-model windows above do its job, so it is off (A5).
    """

    def _primary_available(self) -> bool:
        return True

    @staticmethod
    def _should_fallback(response: LLMResponse) -> bool:
        """Upstream's rule, plus the fork's errors that are about the *model*
        (fork providers/base.py ``_MODEL_SPECIFIC_ERROR_*``): a 404 or a model
        that is gone, a parameter this model refuses, a prompt it cannot hold.
        Retrying sends the same request to the same refusal; another model
        answers it. Upstream treats all of them as the caller's mistake, so
        the person got the raw error. They take the fallback but never open
        an outage window (``record`` keeps upstream's rule)."""
        if FallbackProvider._should_fallback(response):
            return True
        if response.finish_reason != "error":
            return False
        if response.error_status_code == 404:
            return True
        text = " ".join(str(v or "") for v in (response.content, response.error_code,
                                               response.error_type, response.error_kind)).lower()
        return any(marker in text for marker in MODEL_SPECIFIC_ERROR_MARKERS)

    def _detoured(self, provider: LLMProvider, detour: dict[str, Any]) -> LLMProvider:
        """The client for a detour's target: the same one unless it names another provider."""
        name = detour.get("provider")
        if not name or name == getattr(provider, "provider_name", None):
            return provider
        cache = self.__dict__.setdefault("_detour_providers", {})
        key = (name, detour["model"])
        if key not in cache:
            from nanobot.config.schema import ModelPresetConfig

            cache[key] = self._provider_factory(ModelPresetConfig(model=detour["model"], provider=name))
        return cache[key]

    @staticmethod
    def _account_failed(state: dict[str, Any], gateway: str, provider: LLMProvider,
                        response: LLMResponse) -> str | None:
        kind = account_failure(response)
        if kind:
            state["out"][gateway] = kind
            close_account(gateway, kind)
            provider_status.failed(provider, kind)
        return kind

    async def _run_with_retry(self, call, kw, **options):
        """The *whole chain* again, for a turn that retries persistently: twice
        more, or once when the last candidate refused the connection. Upstream
        asks for ten identical errors, and each pass here already walked every
        candidate -- a turn made 180 calls to dead accounts (2026-12-24)."""
        token = RETRY_LIMIT.set(lambda failed: 1 if account_failure(failed) else 2)
        try:
            return await super()._run_with_retry(call, kw, **options)
        finally:
            RETRY_LIMIT.reset(token)

    async def _try_candidates(self, call, kwargs, has_streamed, on_stream_recover, on_fallback_attempt):
        # `seen`: candidates this walk has reached; `out`: gateways this request
        # found out of credit or unreachable, which even a bypass leaves alone.
        state: dict[str, Any] = {"bypass": False, "skipped": 0, "seen": 0,
                                 "failed": [], "out": {}, "answers": {}}

        async def windowed(provider: LLMProvider, call_kwargs: dict[str, Any]) -> LLMResponse:
            gw = gateway_of(provider)
            model = call_kwargs.get("model") or provider.get_default_model()
            if (detour := SHARED_DETOURS.target(gw)) and detour["model"] != model:
                logger.info("detour: {} at {} is lent out; calling {}", model, gw, detour["model"])
                provider = self._detoured(provider, detour)
                call_kwargs = {**call_kwargs, "model": detour["model"]}
                gw, model = gateway_of(provider), detour["model"]
            state["seen"] += 1
            first, more = state["seen"] == 1, state["seen"] <= len(self._fallback_presets)
            left = 0.0 if state["bypass"] else remaining(gw, model)
            if left or gw in state["out"]:
                state["skipped"] += 1
                account = state["out"].get(gw) or (account_out(gw) or (None,))[0]
                return _skipped(model, left, account)
            if (gw, model) in state["answers"]:     # the second walk: asked already
                return state["answers"][gw, model]
            token = RETRY_LIMIT.set(lambda failed: retries(failed, first=first, more=more))
            try:
                response = await call(provider, call_kwargs)
            except Exception as exc:
                if not isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    failure = LLMProvider._error_response_from_exception(exc)
                    record(gw, model, failure)
                    self._account_failed(state, gw, provider, failure)
                raise
            finally:
                RETRY_LIMIT.reset(token)
            record(gw, model, response)
            if self._account_failed(state, gw, provider, response):
                pass                            # the account's window covers the model
            elif outage_shaped(response):
                state["failed"].append((gw, model, _window_s(response)))
                provider_status.failed(provider, "down")
            elif response.finish_reason != "error":
                reopen_account(gw)
                provider_status.answered(provider)
                # Rescued: another candidate answered in the failed ones' place,
                # which is what tells "this model is broken" from "everything
                # is down" (fork `_mark_model_down`, called once the fallback
                # has answered). Their windows open now, not after two more
                # slow turns: each failed call already ran the retry ladder.
                for down_gw, down_model, seconds in state["failed"]:
                    if (down_gw, model_key(down_model)) != (gw, model_key(model)) \
                            and not remaining(down_gw, down_model):
                        mark_down(down_gw, down_model, seconds)
                state["failed"].clear()
            state["answers"][gw, model] = response
            return response

        response = await super()._try_candidates(windowed, kwargs, has_streamed, on_stream_recover,
                                                 on_fallback_attempt)
        if (response.finish_reason == "error" and state["skipped"]
                and (has_streamed is None or not has_streamed[0])):
            logger.warning("outage: nothing answered; trying the candidates inside a window anyway")
            state["bypass"], state["seen"] = True, 0
            self._primary_tripped_at = None
            response = await super()._try_candidates(windowed, kwargs, has_streamed, on_stream_recover,
                                                     on_fallback_attempt)
        return response


def serving_label(provider: Any, model: str) -> str:
    """The model answering now, for ``/status`` (A15, fork ``serving_model``).

    During an outage window the wrapper skips the configured model; saying so
    keeps ``/status`` from naming a model that is not the one answering."""
    if not isinstance(provider, HouseholdFallbackProvider) or not model:
        return model
    if not remaining(gateway_of(provider._primary), model):
        return model
    for preset in provider._fallback_presets:
        try:
            candidate = provider._provider_factory(preset) if preset.provider else provider._primary
        except Exception:  # noqa: BLE001 -- a label must not fail /status
            continue
        if not remaining(gateway_of(candidate), preset.model):
            return f"{preset.model} (fallback for {model})"
    return model


__all__ = ["HouseholdFallbackProvider", "gateway_of", "model_key", "serving_label", "MODEL_OUTAGE_COOLDOWN_S", "mark_down", "record", "remaining",
           "account_out", "close_account", "reopen_account", "retries"]

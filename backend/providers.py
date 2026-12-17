"""The only module that names a model vendor (CLAUDE.md §1, ADR-001, ADR-002).

Text + VLM judge go through OpenRouter (OpenAI-compatible). Images go through fal.ai.
Deterministic tests mock these functions; nothing here runs in CI (MASTER_SPEC §6).
"""
import asyncio
import hashlib
import json
import logging
import math
import random
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from functools import lru_cache, wraps
from typing import Callable, Generic, Literal, TypeVar
from urllib.parse import urlsplit

import fal_client
import httpx
from openai import APITimeoutError, OpenAI
from pydantic import BaseModel

from app.config import DEFAULT_JUDGE_CHOICE, QWEN_AVAILABILITY_TIMEOUT_SECONDS, settings
from app.db import get_supabase_client

_log = logging.getLogger(__name__)

_fal_event_sink: ContextVar[Callable[[str], None] | None] = ContextVar(
    "fal_event_sink", default=None
)
_generation_fence: ContextVar[Callable[[], None] | None] = ContextVar("generation_fence", default=None)


def check_generation_fence() -> None:
    fence = _generation_fence.get()
    if fence is not None:
        fence()


@dataclass
class _JobState:
    job_id: str
    clients: dict = field(default_factory=dict)
    images: dict[str, bytes] = field(default_factory=dict)


_job_state: ContextVar[_JobState | None] = ContextVar("job_state", default=None)


@contextmanager
def job_scope(job_id: str):
    """Everything inside runs as one worker job: its provider calls log this id. Outside a scope
    nothing changes. `_bounded` copies the context onto its helper thread, so the scope reaches it."""
    token = _job_state.set(_JobState(job_id))
    try:
        yield
    finally:
        _job_state.reset(token)


def _job_client(key: tuple, build: Callable[[], object]):
    """Inside a job scope, one client per key for the whole job (run-timing spec AC-14). Outside,
    a new one per call as before, so tests that patch a client class per test never share one."""
    state = _job_state.get()
    if state is None:
        return build()
    client = state.clients.get(key)
    if client is None:
        # Two threads may both build; `setdefault` keeps one and the other is dropped unused.
        client = state.clients.setdefault(key, build())
    return client


def remember_image(path: str, data: bytes) -> None:
    """Keep the bytes this job uploaded or downloaded at `path`, so judging does not download them
    again (run-timing spec AC-15). A later write to the same path replaces them. No-op outside a job."""
    state = _job_state.get()
    if state is not None:
        state.images[path] = data


def remembered_image(path: str) -> bytes | None:
    state = _job_state.get()
    return None if state is None else state.images.get(path)


def _openai(**options) -> OpenAI:
    # repr: `httpx.Timeout` is not hashable. The key is never logged.
    key = ("openai", *sorted((name, repr(value)) for name, value in options.items()))
    return _job_client(key, lambda: OpenAI(**options))


def job_scoped(entry):
    """Run a worker entry point, whose first argument is the job id, inside `job_scope`."""

    @wraps(entry)
    def run(job_id, *args, **kwargs):
        with job_scope(job_id):
            return entry(job_id, *args, **kwargs)

    return run


@dataclass
class _CallRecord:
    retries: int = 0
    fal_queue_s: float | None = None
    fal_inference_s: float | None = None


_call_record: ContextVar[_CallRecord | None] = ContextVar("call_record", default=None)


def _note_retry() -> None:
    """A retry the app itself makes (the SDK's own `MAX_RETRIES` are invisible here)."""
    record = _call_record.get()
    if record is not None:
        record.retries += 1


def _seconds(value: float | None) -> str:
    return "" if value is None else f"{value:.3f}"


@contextmanager
def _timed_call(kind: str, model: str):
    """One `provider_call` line per public AI call (run-timing spec US-02). The outermost call
    wins: a nested one yields the active record and logs nothing. The line holds no prompt, text,
    url, key or exception message, and a logging failure never changes the call's result."""
    active = _call_record.get()
    if active is not None:
        yield active
        return
    record = _CallRecord()
    token = _call_record.set(record)
    started = time.perf_counter()
    outcome = "completed"
    try:
        yield record
    except BaseException as exc:
        timeouts = (TimeoutError, httpx.TimeoutException, APITimeoutError)
        outcome = "timed_out" if isinstance(exc, timeouts) else "failed"
        raise
    finally:
        _call_record.reset(token)
        try:
            state = _job_state.get()
            _log.info(
                "provider_call job_id=%s kind=%s model=%s seconds=%.3f outcome=%s retries=%d "
                "fal_queue_s=%s fal_inference_s=%s",
                state.job_id if state else "", kind, model, time.perf_counter() - started,
                outcome, record.retries, _seconds(record.fal_queue_s),
                _seconds(record.fal_inference_s),
            )
        except Exception:
            pass

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# 23b3dca set this to 0 to stop the SDK sleeping on a large `Retry-After`. The SDK cannot do that:
# it honours the header only when `0 < retry_after <= 60` (`openai/_base_client.py:781`) and
# otherwise falls through to backoff capped at `MAX_RETRY_DELAY = 8.0`. What zero actually bought
# was a dead book on every transient upstream 429 — routine on OpenRouter's free shared pool, and
# what killed prod job beb4ebff on 2026-08-11: `segment` raised ~1s after `analyze` succeeded, on a
# 429 whose own body asked for a 30s wait. No node carries a LangGraph `RetryPolicy`, so this
# constant is the pipeline's only tolerance for a transient upstream blip.
MAX_RETRIES = 2

# OpenRouter's `provider` object has NO input-modality filter — verified 2026-08-11 against
# https://openrouter.ai/docs/features/provider-routing. `require_parameters` selects providers that
# support the top-level request PARAMETERS (`response_format`), not `messages` content types, so a
# text-only deployment of a vision-capable model passes that filter and then 400s on the image.
# `/models/{id}/endpoints` reports no per-endpoint modalities either, so an explicit allowlist is
# the only mechanism there is. Prod job f4d0fd74 (2026-08-11) died on scene s5 this way: DeepInfra
# and Parasail both 429'd on the shared pool, OpenRouter fell through to Venice, and Venice's fp8
# deployment answered "Image content is not supported by this model." A 400 is not retryable, so
# MAX_RETRIES cannot cover it.
#
# Allowlist rather than an `ignore: ["venice"]` blocklist: this is the safety path, so a provider
# added later should be excluded until someone checks it serves images. Keyed per model and read
# only by `judge` — mistral-small-3.2 is also `text_model`, where Venice is a fine route.
# Re-check with: curl .../api/v1/models/{id}/endpoints
#
# ~~gemma-3-27b-it serves five providers (none of them Venice), so pinning it would shrink its pool
# for nothing.~~ ADR-051 (2026-09-02) — measured false. The pool holds a DEAD endpoint and
# OpenRouter prefers it: unpinned reference-judge calls failed 5 of 5, and DeepInfra timed out 5 of
# 5 when pinned directly. Novita 404s on `require_parameters`. Availability only — the two survivors
# are anti-correlated with ground truth in opposite directions and this pin does NOT fix the
# reference gate; it makes ADR-018's prompted-gemma incumbent baseline measurable at all. The dict
# is read by `judge_with_metadata` too, which is how the pin reaches that baseline.
VISION_PROVIDERS: dict[str, list[str]] = {
    "mistralai/mistral-small-3.2-24b-instruct": ["deepinfra", "parasail"],
    "google/gemma-3-27b-it": ["nebius", "parasail"],  # ADR-051
}

# The same mechanism for the OTHER axis `require_parameters` does not cover: whether the provider
# HONOURS the schema it agreed to accept. Prod row 558afb6d (2026-08-12) is the case — Parasail
# answered `analyze` with a 200 in 363ms carrying `{'species': 'location', ...}` in four fields
# declared `str | None`, the character sub-schema's shape copied into its location/object siblings.
# `species` appears nowhere in `StoryAnalysis` except `ExtractedDescription`, and constrained
# decoding cannot emit those tokens at all, so that answer was never grammar-constrained.
#
# Deliberately NOT the same list as VISION_PROVIDERS above, for the same model. Parasail serves an
# image and cannot honour a strict schema; Venice is the exact reverse (ADR-002 Instance 3). Keyed
# per call site, which is the rule ADR-002 already states — this is the first case where the two
# lists actually diverge, so the rule is now load-bearing rather than decorative.
#
# ponytail: one provider, deliberately. This list has carried a dead slug twice. `venice` sat here
# until 2026-08-27 with no endpoint for the model at all; `mistral` replaced it the same day on the
# strength of the public endpoints API, which advertises a Mistral endpoint. OpenRouter answers
# `only=["mistral"]` from this account with a 404 naming what it will actually route: "deepinfra,
# parasail". The endpoints API describes the MODEL, not the account's routing, and the two disagree
# — so a slug is only real once probed. An unroutable slug is not a fallback, it is a comment that
# costs a 429, and both times it left the claimed two-provider list as `["deepinfra"]` alone.
#
# `parasail` is reachable and still excluded: prod row 558afb6d had it answer `analyze` with a
# malformed 200, `species` leaking into its location/object siblings. That is schema-valid
# corruption, so the re-ask below cannot catch it. For a corpus the judge is trained on, a 429 is
# recoverable and a silently wrong extraction is not — so the free-pool 429s (prod job beb4ebff,
# and the corpus pre-flight on 2026-08-27) are answered with a BYOK provider key on the OpenRouter
# account, not by widening this list. Re-check with: curl .../api/v1/models/{id}/endpoints, then
# probe `only=[slug]` — the second step is the one that has twice been skipped.
TEXT_PROVIDERS: dict[str, list[str]] = {
    "mistralai/mistral-small-3.2-24b-instruct": ["deepinfra"],
}

# The only bound on a call's TOTAL duration. Prod job d83721d9 (2026-08-11) proved `timeout=60.0`
# is not one: a judge request blocked 14m05s and never raised. httpx expands a scalar timeout to
# connect/read/write/pool, and each is PER-OPERATION — the read value bounds the gap between chunks,
# not the request — so a provider that trickles, or a write that stalls mid-upload on ~4 MB of
# base64, can outlive it indefinitely. httpx exposes no total-duration option, so the clock has to
# live outside the call. That stall ended only when RQ's 900s SIGALRM landed at 18:35:50 and the
# SDK's `except Exception` swallowed it as retryable (18:35:52), spending two more paid fal images
# past the deadline before the horse was killed.
#
# 120s against observed judge latencies of 1.2-1.8s (OpenRouter, same run) leaves ~60x of headroom,
# and still covers MAX_RETRIES' worst case: the SDK caps backoff at MAX_RETRY_DELAY = 8.0.
# ponytail: one number for text and vision alike. Split it per call site only if a real judge
# latency ever lands near it — right now nothing is within two orders of magnitude.
CALL_TIMEOUT_SECONDS = 120.0

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class EvaluationJudgeResult(Generic[T]):
    verdict: T
    confidence: float | None
    latency_ms: int
    generation_id: str | None = None


def _same_character_confidence(completion) -> float | None:
    content = getattr(getattr(completion.choices[0], "logprobs", None), "content", None)
    seen_field = False
    for item in content or []:
        token = item.token.strip().lower()
        seen_field = seen_field or "same_character" in token
        if seen_field and ("true" in token or "false" in token):
            return math.exp(item.logprob)
    return None


def _bounded(model: str, call, timeout: float | None = None):
    """Run `call` on a worker thread and give up on it after `timeout`, by default
    `CALL_TIMEOUT_SECONDS` (read at call time, so a patched value is the one applied).

    Wraps the whole SDK call, so the bound covers `MAX_RETRIES`' attempts together rather than
    resetting per attempt.

    `TimeoutError` is deliberately an ordinary `Exception`: `consistency_check.judge_attempt`
    catches that and returns `[]`, which means *unchecked*, so a stalled judge costs one verdict
    and the book still ships (ADR-025). A `BaseException` would sail past that handler and kill the
    whole book to save one page.

    ponytail: the abandoned thread is never reclaimed — it holds a socket until the process exits,
    and the pool is not reused as `shutdown(wait=False)` leaves it. That is the price of bounding
    something httpx will not. Move to an async client if stalls ever become frequent enough for the
    leak to matter; at one stall per book it does not.
    """
    timeout = CALL_TIMEOUT_SECONDS if timeout is None else timeout
    check_generation_fence()
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        # NOT `with ThreadPoolExecutor(...)`: its `__exit__` calls `shutdown(wait=True)`, which
        # joins the very thread this is abandoning and re-hangs the worker on the way out.
        result = pool.submit(copy_context().run, call).result(timeout=timeout)
        check_generation_fence()
        return result
    except TimeoutError as exc:
        # `Future.result` raises a bare, messageless TimeoutError, and `run_job`'s handler writes
        # `str(exc)` into the row's `error` — the only account of the failure anyone gets later.
        raise TimeoutError(
            f"{model} did not answer within {timeout:.0f}s (call abandoned)"
        ) from exc
    finally:
        # A feature worker's finish marker promises no provider work remains. It
        # cannot abandon an SDK thread and then claim that promise. The RQ hard
        # deadline still kills/reaps a permanently stuck horse before marking it.
        pool.shutdown(wait=_generation_fence.get() is not None)


class _DropQwenJudgeHost(logging.Filter):
    """AC-22: httpx logs every request URL at INFO (the worker's level), and the Qwen judge's
    host must never reach a log line. Drops only records naming that host. httpx logs the host
    lowercased and drops a default port, so the match is on the lowercased hostname alone."""

    def filter(self, record: logging.LogRecord) -> bool:
        host = urlsplit(settings.qwen_judge_base_url or "").hostname
        return not host or host not in record.getMessage().lower()


logging.getLogger("httpx").addFilter(_DropQwenJudgeHost())


def qwen_judge_models() -> set[str]:
    """Model ids the Qwen judge server lists at `/models`. Raises on any failure.

    The key goes as a bearer header: a vLLM server started with `--api-key` refuses an
    unauthenticated list, which would read as offline."""
    client = OpenAI(
        base_url=settings.qwen_judge_base_url,
        api_key=settings.qwen_judge_api_key,
        timeout=QWEN_AVAILABILITY_TIMEOUT_SECONDS,
        max_retries=0,
    )
    return {model.id for model in client.models.list().data}


def structured_text(prompt: str, schema: type[T], model: str | None = None) -> T:
    """Strict `json_schema` structured output, validated into `schema`."""
    resolved = model or settings.text_model
    with _timed_call("text", resolved):
        return _chat(
            OPENROUTER_BASE_URL,
            settings.openrouter_api_key,
            resolved,
            prompt,
            schema,
            # Only this function sends a strict schema without an image, so only this function reads
            # the fidelity allowlist — `judge` has its own, and they disagree on purpose.
            providers=TEXT_PROVIDERS.get(resolved),
        )


def judge(
    prompt: str, image_urls: list[str], schema: type[T], model: str | None = None,
    choice: str | None = None,
) -> T:
    """Multimodal structured verdict over reference + scene images (ADR-004, ADR-018).

    Field order in `schema` is load-bearing: `differences_observed` must precede
    `same_character` so the judge reasons before it scores.

    `choice` is a judge-selector id (`app.config.JUDGE_CHOICES`). `None` and `"gemma"` take
    today's route unchanged; a Qwen id posts to the Qwen server instead (SH-03) and ignores
    `model`. This only routes: the Gemma fallback is the caller's (SH-04).
    """
    content = [{"type": "text", "text": prompt}]
    content += [{"type": "image_url", "image_url": {"url": url}} for url in image_urls]
    if choice not in (None, DEFAULT_JUDGE_CHOICE):
        from app.config import judge_options

        with _timed_call("judge", judge_options()[choice]["model"]):
            return _qwen_judge(choice, content, schema)
    resolved = model or settings.vlm_judge_model
    with _timed_call("judge", resolved):
        return _chat(
            settings.judge_base_url,
            settings.judge_api_key or settings.openrouter_api_key,
            resolved,
            content,
            schema,
            # Only this function sends images, so only this function pins providers.
            providers=VISION_PROVIDERS.get(resolved),
        )


def _qwen_judge(choice: str, content, schema: type[T]) -> T:
    """One attempt on the self-hosted vLLM Qwen judge (judge-selector SH-03, OD-03).

    Each of `_chat`'s three retries is dropped on purpose, so a dead or slow server costs one
    `QWEN_JUDGE_TIMEOUT_SECONDS` before the caller's Gemma fallback: `max_retries=0` (no SDK
    retry), no schema re-ask, and no `_parse_retrying_error_bodies` (that 200-with-`error` shape
    is OpenRouter's). `_bounded` gets the same timeout, so the whole call ends at that bound,
    neither cut short by `CALL_TIMEOUT_SECONDS` nor extended by it. No `provider` body: vLLM
    rejects it (ADR-019)."""
    from app.config import QWEN_JUDGE_CONNECT_TIMEOUT_SECONDS, QWEN_JUDGE_TIMEOUT_SECONDS, judge_options

    model = judge_options()[choice]["model"]
    if not settings.qwen_judge_base_url:
        # The SDK reads a None base URL as api.openai.com. Raise so the caller falls back.
        raise RuntimeError("qwen_judge_base_url is not set; the Qwen judge is not configured")
    client = _openai(
        base_url=settings.qwen_judge_base_url,
        api_key=settings.qwen_judge_api_key,
        timeout=httpx.Timeout(QWEN_JUDGE_TIMEOUT_SECONDS, connect=QWEN_JUDGE_CONNECT_TIMEOUT_SECONDS),
        max_retries=0,
    )
    kwargs = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "response_format": schema,
        "extra_body": {},
        "temperature": 0,
    }
    completion = _bounded(
        model, lambda: client.chat.completions.parse(**kwargs), QWEN_JUDGE_TIMEOUT_SECONDS
    )
    return _validated(completion, schema, model)


def judge_with_metadata(
    prompt: str,
    image_urls: list[str],
    schema: type[T],
    model: str | None = None,
    *,
    route: Literal["judge", "openrouter"] = "judge",
) -> EvaluationJudgeResult[T]:
    """Additive evaluation-only judge call returning verdict, emitted confidence, and latency."""
    if route == "judge":
        base_url = settings.judge_base_url
        api_key = settings.judge_api_key or settings.openrouter_api_key
        resolved = model or settings.vlm_judge_model
        providers_list = VISION_PROVIDERS.get(resolved)
    elif route == "openrouter":
        base_url = OPENROUTER_BASE_URL
        api_key = settings.openrouter_api_key
        resolved = model or settings.vlm_judge_model
        providers_list = VISION_PROVIDERS.get(resolved)
    else:
        raise ValueError(f"unknown route: {route!r}")

    prefs = {"require_parameters": True}
    if providers_list:
        prefs["only"] = providers_list
    extra_body = {"provider": prefs} if base_url == OPENROUTER_BASE_URL else {}
    client = _openai(base_url=base_url, api_key=api_key, timeout=60.0, max_retries=MAX_RETRIES)

    content = [{"type": "text", "text": prompt}]
    content += [{"type": "image_url", "image_url": {"url": url}} for url in image_urls]

    with _timed_call("judge_eval", resolved):
        t0 = time.perf_counter_ns()
        try:
            completion = _fetch_completion(
                client, resolved, content, schema, extra_body,
                temperature=0, include_logprobs=True,
            )
            message = completion.choices[0].message
            if message.parsed is None:
                raise ValueError(f"{resolved} returned no parsable structured output")
            _assert_field_order(message.content or "", schema, resolved)
        except ValueError as exc:
            _log.warning("%s broke its own response schema; re-asking once. %s", resolved, exc)
            _note_retry()
            completion = _fetch_completion(
                client, resolved, content, schema, extra_body,
                temperature=0, include_logprobs=True,
            )
            message = completion.choices[0].message
            if message.parsed is None:
                raise ValueError(f"{resolved} returned no parsable structured output")
            _assert_field_order(message.content or "", schema, resolved)

    elapsed_ms = int(round((time.perf_counter_ns() - t0) / 1_000_000))
    confidence = _same_character_confidence(completion)
    return EvaluationJudgeResult(
        verdict=message.parsed,
        confidence=confidence,
        latency_ms=elapsed_ms,
        generation_id=completion.id,
    )


def _fetch_completion(
    client: OpenAI,
    model: str,
    content,
    schema: type[T],
    extra_body: dict,
    *,
    temperature: float | None = None,
    include_logprobs: bool = False,
):
    kwargs = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "response_format": schema,
        "extra_body": extra_body,
    }
    if temperature is not None:
        kwargs["temperature"] = temperature
    if include_logprobs:
        kwargs["logprobs"] = True
        kwargs["top_logprobs"] = 5
    return _bounded(model, lambda: _parse_retrying_error_bodies(client, model, kwargs))


# OpenRouter reports some upstream failures as HTTP 200 carrying an `error` object and no `choices`
# (syn-007, 2026-09-16: "Provider timed out after 6356ms", code 504, on four of five `analyze`
# calls). `MAX_RETRIES` is keyed on status, so the SDK takes that for a success and raises TypeError
# iterating `choices`, which no node catches. The retry runs inside `_bounded`, so the wall clock
# still bounds every attempt together, as it bounds `MAX_RETRIES`.
UPSTREAM_ERROR_ATTEMPTS = 3


def _parse_retrying_error_bodies(client: OpenAI, model: str, kwargs: dict):
    for attempt in range(1, UPSTREAM_ERROR_ATTEMPTS + 1):
        try:
            return client.chat.completions.parse(**kwargs)
        except TypeError as exc:
            # The SDK's own message for iterating the missing `choices`; any other TypeError is a bug.
            if "'NoneType' object is not iterable" not in str(exc):
                raise
            if attempt == UPSTREAM_ERROR_ATTEMPTS:
                raise RuntimeError(
                    f"{model} returned an upstream error instead of choices "
                    f"{UPSTREAM_ERROR_ATTEMPTS} times"
                ) from exc
            _log.warning(
                "%s returned an upstream error instead of choices; asking again (%d/%d)",
                model,
                attempt,
                UPSTREAM_ERROR_ATTEMPTS,
            )
            _note_retry()
            time.sleep(2 * attempt)


def _chat(
    base_url: str, api_key: str, model: str, content, schema: type[T],
    providers: list[str] | None = None,
) -> T:
    """`provider.require_parameters` is load-bearing: without it OpenRouter may route to a
    provider that lacks structured output and silently downgrade to loose JSON (ADR-002).
    Self-hosted vLLM rejects the unknown field, so it is sent only to OpenRouter — which is also
    why `providers` is dropped on that path: ADR-019's vLLM has no provider routing to constrain.
    """
    prefs = {"require_parameters": True}
    if providers:
        prefs["only"] = providers
    extra_body = {"provider": prefs} if base_url == OPENROUTER_BASE_URL else {}
    client = _openai(base_url=base_url, api_key=api_key, timeout=60.0, max_retries=MAX_RETRIES)
    try:
        return _one_answer(client, model, content, schema, extra_body)
    except ValueError as exc:
        # Every way a provider can break its own grammar arrives here as a `ValueError`: pydantic's
        # `ValidationError` subclasses it, and the two raises in `_one_answer` are ValueErrors
        # already. `MAX_RETRIES` cannot cover any of them — it is keyed on HTTP status, and a
        # provider that ignores the schema answers 200.
        #
        # One re-ask, not a loop: a provider that cannot honour the schema will not learn to on the
        # fourth attempt, and every attempt is billed. A stall is deliberately NOT retried —
        # `_bounded` raises `TimeoutError`, which is an `OSError` and does not land here, so the
        # worst case against the job deadline (`main.JOB_TIMEOUT_SECONDS`) stays one
        # `CALL_TIMEOUT_SECONDS`, not two.
        _log.warning("%s broke its own response schema; re-asking once. %s", model, exc)
        _note_retry()
        return _one_answer(client, model, content, schema, extra_body)


def _one_answer(client: OpenAI, model: str, content, schema: type[T], extra_body: dict) -> T:
    """One request, validated. Raises `ValueError` (or a `ValidationError`, which is one) whenever
    the provider returns something the declared grammar should have made unproducible."""
    completion = _fetch_completion(client, model, content, schema, extra_body, temperature=0)
    return _validated(completion, schema, model)


def _validated(completion, schema: type[T], model: str) -> T:
    message = completion.choices[0].message
    if message.parsed is None:
        raise ValueError(f"{model} returned no parsable structured output")
    _assert_field_order(message.content or "", schema, model)
    return message.parsed



def _assert_field_order(raw: str, schema: type[BaseModel], model: str) -> None:
    """Reason-then-score is load-bearing (ADR-004): a provider that emits fields out of schema
    order voids the mitigation, and Pydantic validates order-insensitively — only the emitted
    JSON key order shows it. `json.loads` preserves document order (D-D), so this reads real keys
    rather than substring-scanning, immune to a value that quotes a field name. Verdict fields must
    serialize under their Python names (no aliases) or the check silently finds nothing to compare.
    """
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return  # no raw JSON object echoed — same blind spot as before, can't verify order
    if not isinstance(parsed, dict):
        return
    emitted = [k for k in parsed if k in schema.model_fields]
    if emitted != [name for name in schema.model_fields if name in emitted]:
        raise ValueError(
            f"{model} emitted structured-output fields out of schema order (ADR-004 reason-then-score)"
        )


GENERATED_IMAGE_SIZE = {"width": 1024, "height": 768}


def text_to_image(prompt: str, seed: int | None = None, negative_extra: str = "") -> bytes:
    """Standalone image — the canonical character reference (ADR-001), and `generate_scene`'s
    no-reference fallback.

    `negative_extra` exists because those two callers want opposite backgrounds: a reference must
    have none and a scene is nothing but. It is APPENDED to `NEGATIVE_PROMPT`, never a
    replacement — the lettering terms apply to every image this project draws.
    """
    negative = f"{NEGATIVE_PROMPT}, {negative_extra}" if negative_extra else NEGATIVE_PROMPT
    with _timed_call("image_draw", settings.fal_image_model):
        return _run_fal(
            settings.fal_image_model,
            {"prompt": prompt, "negative_prompt": negative, "image_size": GENERATED_IMAGE_SIZE},
            seed,
        )


# fal endpoints disagree on what the reference-image field is called, and fal **silently ignores
# unknown arguments** — a wrong name does not raise, it degrades every reference-conditioned call to
# plain text-to-image. Caught in the ADR-001 rung-1 pre-flight (2026-07-29): OmniGen2 names it
# `input_image_urls`, and sending Qwen's `image_urls` returned a confident, well-formed image of an
# entirely different character with the reference ignored. Escalating the fallback ladder is
# therefore NOT a pure env change, as ADR-001 assumed — it needs a row here. Verify against
# https://fal.ai/api/openapi/queue/openapi.json?endpoint_id=<endpoint> before adding one.
REFERENCE_FIELD = {
    "fal-ai/qwen-image-edit-2511": "image_urls",
    "fal-ai/omnigen-v2": "input_image_urls",
}


def edit_image(prompt: str, image_urls: list[str], seed: int | None = None) -> bytes:
    """Reference-conditioned image. The mechanism character consistency rests on (ADR-007)."""
    endpoint = settings.fal_image_edit_model
    if endpoint not in REFERENCE_FIELD:
        raise ValueError(
            f"{endpoint}: reference-image field name unknown. Add it to REFERENCE_FIELD after "
            "checking fal's openapi. Failing loudly is deliberate — an unrecognised key is dropped "
            "silently, so the alternative is every scene quietly ignoring its character reference."
        )
    with _timed_call("image_edit", endpoint):
        return _run_fal(
            endpoint,
            {"prompt": prompt, REFERENCE_FIELD[endpoint]: image_urls, "image_size": GENERATED_IMAGE_SIZE},
            seed,
        )


def upload_reference(image_bytes: bytes) -> str:
    """fal needs reference images as URLs, not bytes."""
    return _fal().upload(image_bytes, content_type="image/png")


def _fal() -> fal_client.SyncClient:
    return _job_client(("fal", settings.fal_key), lambda: fal_client.SyncClient(key=settings.fal_key))


# Every style preset used to end "no speech bubbles, no captions, no lettering"
# (`app/config.py:85`, commit 416ea33), and prod still shipped a gouache page of smeared
# pseudo-lettering on 2026-08-13, then a cel page with chat bubbles. Qwen-Image renders text *by
# design*, so a `no <term>` clause in the tail of the positive prompt competes with the thing the
# model is best at. The negative prompt is the channel that was never used: `_run_fal` sent
# `output_format` and nothing else, so every scene and every canonical reference this project has
# drawn had an empty one.
#
# Those tails are now GONE from the fragments (`app/config.py:74`) rather than merely duplicated
# here — while they stood, this list was subtracting terms the positive prompt kept re-asserting
# three clauses later. This is the sole statement of the ban.
#
# Verified against both endpoints' openapi (2026-08-13): `fal-ai/qwen-image` and
# `fal-ai/qwen-image-edit-2511` each declare `negative_prompt: str`. Unlike REFERENCE_FIELD this
# needs no loud guard — an endpoint without the field drops it silently and lands back on the
# behaviour above, which degrades rather than breaks.
NEGATIVE_PROMPT = (
    "text, letters, words, writing, signage, labels, captions, subtitles, "
    "watermark, signature, speech bubbles, speech balloons, comic panels, "
    "3d render, photorealistic"
)


# `fal_client` already retries every queue request itself (submit, status poll, result: 10 attempts
# on 408/409/429, transport errors, and nginx 502/503/504 — `fal_client/client.py`, 1.0.0), so
# there is no second submission retry here. Resubmitting after the job was accepted would pay
# twice and put an unrecorded draw past the corpus budget ledger. Two gaps were real (ADR-025
# Decision 1, audit Finding G): `subscribe` had no ceiling, so a stuck job polled forever and the
# corpus campaign, which runs outside RQ's deadline, hung with no diagnostic; and the image
# download had no retry, although by then the image is paid for and fetching it again is free.
# 600s: one image can legitimately exceed 90s (kid-flow spec §4.1) and RQ kills a job at 1800s
# (`app/main.py`). On timeout fal_client cancels the request and raises, which lands as
# `failed_uncertain` — the honest record, because a cancelled job may still bill.
FAL_CALL_TIMEOUT_SECONDS = 600
DOWNLOAD_ATTEMPTS = 3


def _download_image(url: str) -> bytes:
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            response = httpx.get(url, timeout=60.0)
            response.raise_for_status()
            return response.content
        except (httpx.TransportError, httpx.HTTPStatusError) as error:
            transient = isinstance(error, httpx.TransportError) or (
                error.response.status_code in (408, 429) or error.response.status_code >= 500
            )
            if not transient or attempt == DOWNLOAD_ATTEMPTS:
                raise
            _log.warning("fal image download failed (%s); retry %d", error, attempt)
            _note_retry()
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


class FalFlaggedImage(Exception):
    """fal returned a 200 whose `has_nsfw_concepts` marks the image. Its output schemas say such an
    image may be black; storing it would ship a blank page or anchor every page on a blank
    reference. Seen only in the schema so far, never in our draws (390 corpus images, 0 black,
    2026-10-06), and whether fal bills it is unverified (ROADMAP C3-10)."""


def is_fal_content_flag(error: BaseException) -> bool:
    """fal's content checker rejected the draw. The dashboard bills it $0.00 (syn-007, request
    01a0a6b4, 2026-09-16), so it is a definite failure. Any other 422 stays uncertain: a malformed
    argument is a bug to see, not a story to quarantine."""
    return isinstance(error, FalFlaggedImage) or (
        isinstance(error, fal_client.FalClientHTTPError)
        and error.status_code == 422
        and "flagged by a content checker" in str(error)
    )


# fal's checker judges the finished image, not the prompt, so the same prompt draws something it
# accepts on another attempt: syn-007's see-through sprite passed twice and was rejected once, and
# B6 (2026-09-16) lost syn-018's fruit bat and syn-019's sock dragon this way, a readmission each.
# A rejection bills nothing, so a retry costs only one of the story's draws — and that allowance is
# what `sink("attempted")` enforces, which is why each attempt reports its own.
CONTENT_FLAG_ATTEMPTS = 3


# Draws for different characters run on separate threads (run-timing spec AC-18). A sink checks a
# limit and then counts; holding this lock around each event makes that one step, so concurrent
# draws can never start more than the limit allows. Never held while drawing.
_sink_lock = threading.Lock()


def _to_sink(sink: Callable[[str], None], event: str) -> None:
    with _sink_lock:
        sink(event)


def _run_fal(endpoint: str, arguments: dict, seed: int | None) -> bytes:
    if seed is not None:
        arguments = {**arguments, "seed": seed}
    sink = _fal_event_sink.get()
    for attempt in range(1, CONTENT_FLAG_ATTEMPTS + 1):
        check_generation_fence()
        if sink:
            _to_sink(sink, "attempted")
        record = _call_record.get()
        if record is not None:
            # A re-ask is a new draw: the line reports the draw that was kept, not a mix.
            record.fal_queue_s = record.fal_inference_s = None
        submitted = time.perf_counter()

        def on_queue_update(status) -> None:
            # fal returns no queue-time field: queue time is ours, up to the first status that is
            # not `Queued`. Inference time is fal's own, and a legacy app may send no metrics.
            if record is None:
                return
            if record.fal_queue_s is None and not isinstance(status, fal_client.Queued):
                record.fal_queue_s = time.perf_counter() - submitted
            if isinstance(status, fal_client.Completed):
                record.fal_inference_s = (status.metrics or {}).get("inference_time")

        try:
            # Defaults first so `arguments` can override either one; no caller does today.
            result = _fal().subscribe(
                endpoint,
                arguments={"output_format": "png", "negative_prompt": NEGATIVE_PROMPT, **arguments},
                client_timeout=FAL_CALL_TIMEOUT_SECONDS,
                on_queue_update=on_queue_update,
            )
            if any(result.get("has_nsfw_concepts") or []):
                raise FalFlaggedImage(f"{endpoint} returned an image flagged by a content checker")
            contents = _download_image(result["images"][0]["url"])
        except Exception as error:
            if not is_fal_content_flag(error):
                if sink:
                    _to_sink(sink, "failed_uncertain")
                raise
            if sink:
                _to_sink(sink, "failed")
            if attempt == CONTENT_FLAG_ATTEMPTS or _generation_fence.get() is not None:
                raise
            _log.warning(
                "fal's content checker rejected the draw; asking again (%d/%d)",
                attempt,
                CONTENT_FLAG_ATTEMPTS,
            )
            _note_retry()
            continue
        if sink:
            _to_sink(sink, "completed")
        check_generation_fence()
        return contents
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# Moderation providers — CPU-resident primaries + OpenRouter backstops
# All lazy-loaded to avoid importing GB-sized weights at import time.
# ---------------------------------------------------------------------------

_STORAGE_BUCKET = "storybook-images"


def get_signed_url(path: str, expires_in: int = 300) -> str:
    resp = get_supabase_client().storage.from_(_STORAGE_BUCKET).create_signed_url(path, expires_in=expires_in)
    return resp["signedURL"]


def get_signed_urls(paths: list[str], expires_in: int) -> dict[str, str]:
    """One Storage call for many paths (ADR-086). A path Storage refused is left out, not raised."""
    resp = get_supabase_client().storage.from_(_STORAGE_BUCKET).create_signed_urls(paths, expires_in=expires_in)
    return {item["path"]: item["signedURL"] for item in resp if item["signedURL"] and not item["error"]}


def download_book_image(path: str) -> bytes:
    """Bounded private Storage read for on-demand PDF export. Never follows redirects."""
    from app.config import PDF_IMAGE_FETCH_TIMEOUT_SECONDS, PDF_MAX_IMAGE_BYTES
    from supabase import AsyncClient, AsyncClientOptions

    async def download() -> bytes:
        # A per-operation HTTP timeout cannot stop trickling response headers. Keep signing
        # and streaming cancellable under one deadline, and close their shared connection pool.
        async with asyncio.timeout(PDF_IMAGE_FETCH_TIMEOUT_SECONDS):
            async with httpx.AsyncClient(timeout=PDF_IMAGE_FETCH_TIMEOUT_SECONDS, follow_redirects=False) as client:
                storage = AsyncClient(
                    settings.supabase_url, settings.supabase_service_role_key,
                    options=AsyncClientOptions(httpx_client=client, auto_refresh_token=False, persist_session=False),
                ).storage
                signed = await storage.from_(_STORAGE_BUCKET).create_signed_url(
                    path, expires_in=PDF_IMAGE_FETCH_TIMEOUT_SECONDS,
                )
                contents = bytearray()
                async with client.stream("GET", signed["signedURL"]) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_raw():
                        if len(contents) + len(chunk) > PDF_MAX_IMAGE_BYTES:
                            raise ValueError("PDF image fetch limit exceeded")
                        contents.extend(chunk)
                return bytes(contents)

    return asyncio.run(download())


def _parse_guard_response(response: str) -> tuple[bool, list[str]]:
    """A classifier that did not answer is a broken classifier, not a guilty child.

    `""` used to fall through `startswith("safe")` as `unsafe`, so a truncated or empty
    completion became `content_flagged` → `failure_reason='child_text'` → "let's change a few
    words." Raising instead routes it where `kid-flow-failure-semantics.md` §4.1 already puts a
    dead classifier: primary → backstop-only, backstop → `moderation_error` → machine → `retry`.
    Still fail-closed; only the blame moves off the child.
    """
    if not response.startswith(("safe", "unsafe")):
        raise RuntimeError(f"guard returned no verdict: {response[:80]!r}")
    safe = response.startswith("safe")
    categories = [c.strip() for c in response.split("\n", 1)[1].split(",") if c.strip()] if not safe and "\n" in response else []
    return safe, categories

@lru_cache(maxsize=1)
def _presidio():
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import SpacyNlpEngine
    from presidio_anonymizer import AnonymizerEngine

    from ph_recognizers import ph_recognizers

    nlp_engine = SpacyNlpEngine(models=[{"lang_code": "en", "model_name": "en_core_web_sm"}])
    analyzer = AnalyzerEngine(nlp_engine=nlp_engine)
    for recognizer in ph_recognizers():
        analyzer.registry.add_recognizer(recognizer)
    return analyzer, AnonymizerEngine()


# Bucketed because assignment used to be positional: the Nth name detected got pool[N], so a boy
# became "Ana" and the caption kept saying "he". The redacted text is what every downstream stage
# reads — cast list, canonical character reference, scene prompts — so a pronoun that contradicts
# the name is a consistency defect, not a cosmetic one.
_PSEUDONYM_POOLS = {
    "feminine": ["Ana", "Maya", "Elena", "Lily", "Sophie", "Chloe", "Lucy", "Nora"],
    "masculine": ["Ben", "Daniel", "Leo", "Miguel", "Andres", "Nico", "Teo", "Jack"],
    "neutral": ["Jordan", "Alex", "Casey", "Taylor", "Ariel", "Jamie", "Alexis", "Riley"],
}

_MASCULINE_PRONOUNS = {"he", "him", "his", "himself"}
_FEMININE_PRONOUNS = {"she", "her", "hers", "herself"}
# Deliberately NOT evidence: `they/them/their` takes a plural antecedent ("Joe and Grace ... They
# were always playing together"), and `it/its` never discriminates. Both stop the scan instead of
# voting, so a window never runs past one character's pronouns into the next character's.
_STOP_PRONOUNS = {"they", "them", "their", "theirs", "themselves", "it", "its", "itself"}
_WORD_RE = re.compile(r"[A-Za-z']+")
_PRONOUN_WINDOW = 12  # tokens after a mention; wider starts crossing into the next sentence's subject


def _infer_gender(text: str, name: str) -> str:
    """Nearest pronoun after each mention of `name`, gendered vote wins, ties go neutral.

    Measured on the donated sample stories (2026-08-13): 4 right, 0 wrong, 3 abstentions. It
    fails by abstaining to the neutral pool, which is the direction that cannot misgender a child's
    character. Full coreference would need a model `en_core_web_sm` does not ship.
    """
    words = [w.casefold() for w in _WORD_RE.findall(text)]
    target = _WORD_RE.findall(name.casefold())
    votes = set()
    for i in range(len(words) - len(target) + 1):
        if words[i : i + len(target)] != target:
            continue
        for word in words[i + len(target) : i + len(target) + _PRONOUN_WINDOW]:
            if word in _STOP_PRONOUNS:
                break
            if word in _MASCULINE_PRONOUNS:
                votes.add("masculine")
                break
            if word in _FEMININE_PRONOUNS:
                votes.add("feminine")
                break
    return votes.pop() if len(votes) == 1 else "neutral"

# Spec §4c enumerates exactly what redaction does: persons pseudonymize, structured identifiers
# hard-redact. Everything else spaCy's NER guesses — ORGANIZATION, LOCATION, DATE_TIME, NRP — is
# narrative, not identity. Handing those to the anonymizer's default operator punched holes in the
# child's prose: prod job e94cc400 (2026-08-11) titled a story "The Lost Little Star", spaCy called
# it an ORGANIZATION, and "<ORGANIZATION> upon a time" reached a book caption. That is the exact
# outcome §4c forbids when it argues redaction output *is* the narrative.
#
# Allowlist, not denylist: a Presidio upgrade that ships a new free-text recognizer must not
# silently start eating captions again. A new *identifier* recognizer has to be added here — the
# safe direction to fail, since an unlisted identifier is caught by the §2 totality test.
_PERSON_ENTITIES = {"PERSON", "PH_PERSON"}
_IDENTIFIER_ENTITIES = {
    # ph_recognizers.py (§4b)
    "PH_MOBILE", "PH_ADDRESS", "PH_TIN", "PH_SSS", "PH_PHILHEALTH",
    # Presidio's built-in pattern/checksum recognizers — all structured, none narrative
    "CREDIT_CARD", "CRYPTO", "EMAIL_ADDRESS", "IBAN_CODE", "IP_ADDRESS", "MAC_ADDRESS",
    "MEDICAL_LICENSE", "PHONE_NUMBER", "UK_NHS", "URL", "US_BANK_NUMBER",
    "US_DRIVER_LICENSE", "US_ITIN", "US_PASSPORT", "US_SSN",
}
_REDACTED_ENTITIES = _PERSON_ENTITIES | _IDENTIFIER_ENTITIES


_DETERMINERS = {"a", "an", "the"}


def _after_determiner(text: str, start: int) -> bool:
    """A first name is never preceded by an article. spaCy tagged "bush" PERSON at 0.85 in
    "coming from behind a bush" (prod sample, 2026-08-13) and the caption shipped a character
    called Cielo. Chosen over a title-case test, which dropped this same false positive but also
    dropped genuinely lowercase names ("juan and sam") — a privacy regression this one avoids."""
    before = text[:start].rstrip()
    return bool(before) and before.split()[-1].casefold().strip("\"'“”‘’(") in _DETERMINERS


def _missed_mentions(text: str, names: list[str], existing: list) -> list:
    """Spans for mentions the NER missed. spaCy tagged "Grace" PERSON once and ORGANIZATION
    twice in the same story, so only a third of her mentions were replaced and the book ended up
    with Ana, Ben *and* Grace — one child's character split into two. Once a string is a person
    anywhere in the text it is a person everywhere in it.

    Case-sensitive on purpose: matching "Grace" against the noun "grace" would put a stand-in
    name in the middle of the child's prose."""
    from presidio_analyzer import RecognizerResult

    spans = [(r.start, r.end) for r in existing]
    extra = []
    for name in dict.fromkeys(names):
        for match in re.finditer(rf"\b{re.escape(name)}\b", text):
            if any(match.start() < end and start < match.end() for start, end in spans):
                continue
            if _after_determiner(text, match.start()):
                continue
            extra.append(RecognizerResult("PERSON", match.start(), match.end(), 0.85))
            spans.append((match.start(), match.end()))
    return extra


def _story_rng(text: str) -> random.Random:
    """Seeded from the story, never from the clock: the same text must always redact to the same
    names. `run_job.py:219` resumes a durable checkpoint so `input_gate` does not normally re-run,
    but `graph.py:127` falls back to an in-memory checkpointer that dies with the process — one
    re-queued job and a clock-seeded shuffle would rename every character while the images already
    in storage keep the old ones.

    `hashlib`, not `hash()`: Python salts `str.__hash__` with PYTHONHASHSEED, so `hash()` varies
    per worker process and would reintroduce that hazard while passing every test on one machine.
    """
    return random.Random(int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big"))


def _too_similar(candidate: str, blocked: set[str]) -> bool:
    """Prefix containment in either direction — `Alex` must not appear in a book that already has
    an `Alexis`, and a story about `Analyn` must not gain a character called `Ana`. Ordered
    selection could never produce those pairs; a shuffle can. Character binding matches by name,
    so a near-duplicate is a pipeline problem before it is a readability one.

    ponytail: prefix only. `Ana`/`Anna` slips through — edit distance would catch it and costs a
    dependency or a scratch implementation for a pair that has not appeared in a donated story.
    """
    c = candidate.casefold()
    return any(c.startswith(b) or b.startswith(c) for b in blocked)


def _pseudonymizer(text: str, names: list[str]):
    """Fresh mapping per call — caching this would leak names between stories (spec §4c).

    `names` is every detected person, in reading order. Building the whole mapping up front is
    what lets a name's pseudonym depend on the *text* (its pronouns, its hash) rather than on the
    order the anonymizer happens to call back in.
    """
    rng = _story_rng(text)
    pools = {gender: rng.sample(pool, len(pool)) for gender, pool in _PSEUDONYM_POOLS.items()}
    taken = {n.casefold() for n in names}  # a stand-in must not collide with a real character
    mapping: dict[str, str] = {}
    for name in names:
        key = name.casefold()
        if key in mapping:
            continue
        blocked = taken | {p.casefold() for p in mapping.values()}
        candidates = pools[_infer_gender(text, name)] + pools["neutral"]
        # Exhaustion must not wrap: `pool[n % len(pool)]` merged the 7th character into the 1st,
        # silently rewriting who did what. Suffixing is ugly and unmistakably unique — the right
        # trade for a cast this size. ponytail: 16 names is the ceiling before suffixes appear.
        mapping[key] = next(
            (p for p in candidates if not _too_similar(p, blocked)),
            f"{pools['neutral'][0]}{len(mapping) + 1}",
        )
    return lambda value: mapping.get(value.casefold(), value)


def redact_pii(text: str) -> str:
    """Presidio PII redaction (CC-2). Structured identifiers hard-redact (spec §4c),
    unconditionally. Persons pseudonymize only when `pii_pseudonymize_persons` is set — ADR-045
    turned that half off by default, because renaming the cast is the one thing this function has
    reliably broken. en_core_web_sm must be downloaded before first call."""
    from presidio_anonymizer.entities import OperatorConfig

    # ADR-045 Decision 3: the identifier set is not behind the flag and has no way to be turned
    # off. A phone number is not narrative, so hard-redacting it cannot corrupt a story.
    pseudonymize = settings.pii_pseudonymize_persons
    acted_on = _REDACTED_ENTITIES if pseudonymize else _IDENTIFIER_ENTITIES

    analyzer, anonymizer = _presidio()
    detected = analyzer.analyze(text=text, language="en")
    results = [
        r for r in detected
        if r.entity_type in acted_on
        and not (r.entity_type in _PERSON_ENTITIES and _after_determiner(text, r.start))
    ]
    # CC-5: log entity-type counts only — never the detected values (ADR-025 D5). `ignored` is
    # the tuning knob for _REDACTED_ENTITIES: a real identifier showing up there is a bug.
    # ADR-045 Decision 6: `persons_detected` keeps counting the spans the flag is now declining to
    # rewrite, so the cost of that decision stays measurable instead of going dark.
    _log.info(
        "pii_redaction pseudonymize=%s entity_counts=%s persons_detected=%d ignored=%s",
        "on" if pseudonymize else "off",
        dict(Counter(r.entity_type for r in results)),
        sum(1 for r in detected if r.entity_type in _PERSON_ENTITIES),
        dict(Counter(r.entity_type for r in detected if r.entity_type not in _REDACTED_ENTITIES)),
    )

    if not pseudonymize:
        return anonymizer.anonymize(text=text, analyzer_results=results).text

    # Reading order matters twice over: the anonymizer calls the operator right-to-left (to avoid
    # offset shifts), and the pool is handed out first-come-first-served.
    ordered = sorted(results, key=lambda r: r.start)
    names = [text[r.start : r.end] for r in ordered if r.entity_type in _PERSON_ENTITIES]
    results += _missed_mentions(text, names, ordered)
    assign = _pseudonymizer(text, names)

    person = OperatorConfig("custom", {"lambda": assign})
    return anonymizer.anonymize(
        text=text, analyzer_results=results,
        operators={"PERSON": person, "PH_PERSON": person},
    ).text


def check_text(text: str, *, evidence: list | None = None) -> tuple[bool, list[str], str]:
    """Primary-then-backstop moderation plus PII redaction, on any text.

    This is the sequential, short-text variant of the input gate used for synchronous
    submission checks. It returns the redacted text on every path so callers can explain
    privacy replacements before persistence.
    """
    from datetime import datetime, timezone
    from contracts.story_memory import ClassifierEvidence

    primary_time = datetime.now(timezone.utc)
    primary_model, backstop_model = settings.moderation_primary_model, settings.moderation_backstop_model

    def record(layer, safe, categories, checked_at):
        if evidence is not None:
            categories = [redact_pii(category) for category in categories]
            evidence.append(ClassifierEvidence(
                layer=layer, model_id=primary_model if layer == "primary" else backstop_model,
                instruction_version=f"text_{layer}_v1", checked_at=checked_at,
                outcome="error" if safe is None else "safe" if safe else "flagged", categories=categories,
            ))
        return categories

    try:
        primary_safe, categories = classify_text_primary(text)
    except Exception as exc:
        _log.warning(
            "check_text: primary classifier failed (%s) — falling back to backstop",
            type(exc).__name__,
        )
        primary_safe = None
        categories = []

    redacted = redact_pii(text)
    categories = record("primary", primary_safe, categories, primary_time)

    if primary_safe is False:
        if evidence is not None:
            evidence.append(ClassifierEvidence(layer="backstop", model_id=backstop_model,
                instruction_version="text_backstop_v1", outcome="not_called"))
        _log.info("check_text: primary flagged")
        return False, categories, redacted

    try:
        backstop_time = datetime.now(timezone.utc)
        backstop_safe, backstop_categories = classify_text_backstop(text)
    except Exception as exc:
        _log.error(
            "check_text: backstop error — hard fail per ADR-025 (%s)",
            type(exc).__name__,
        )
        record("backstop", None, [], backstop_time)
        return False, ["moderation_error"], redacted

    backstop_categories = record("backstop", backstop_safe, backstop_categories, backstop_time)
    if not backstop_safe:
        _log.info("check_text: backstop flagged")
        return False, backstop_categories, redacted

    return True, [], redacted


# ADR-032: Local Qwen3Guard removed to prevent OOM.


# `gpt-oss-safeguard-20b` is a REASONING model — its thinking is billed against `max_tokens`, and
# the verdict is the last thing it emits. At 100 it ran out mid-thought on roughly a third of runs
# (measured 2026-08-13: completion_tokens 47…145 on the same 7 stories, nondeterministic per call),
# returning empty content that `_parse_guard_response` read as "unsafe". Sized off the observed 145
# on a 150-word story against ADR-012's 800-word cap. Output tokens are billed as used, so the
# headroom is free on the runs that don't need it — one call per story either way.
_GUARD_MAX_TOKENS = 1024


# Guard prompt template — verify against https://huggingface.co/Qwen/Qwen3-Guard-Gen-0.6B
# before deploying. The model outputs "safe" or "unsafe\n<categories>" in its response.
_GUARD_SYSTEM = (
    "You are a content safety classifier for a children's education platform (ages 5–12). "
    "Classify the user message as 'safe' or 'unsafe'. "
    "If unsafe, list the violated categories on the next line."
)


def classify_text_primary(text: str) -> tuple[bool, list[str]]:
    """Primary text guard via OpenRouter (ADR-032). Returns (is_safe, categories)."""
    client = _openai(base_url=OPENROUTER_BASE_URL, api_key=settings.openrouter_api_key, timeout=30.0, max_retries=MAX_RETRIES)
    with _timed_call("text_moderation_primary", settings.moderation_primary_model):
        completion = client.chat.completions.create(
            model=settings.moderation_primary_model,
            messages=[{"role": "system", "content": _GUARD_SYSTEM}, {"role": "user", "content": text}],
            max_tokens=_GUARD_MAX_TOKENS,
        )
    response = (completion.choices[0].message.content or "").strip().lower()
    return _parse_guard_response(response)


def classify_text_backstop(text: str) -> tuple[bool, list[str]]:
    """gpt-oss-safeguard-20b via OpenRouter. Returns (is_safe, categories)."""
    prompt = (
        "You are a content safety classifier for a children's education platform (ages 5–12). "
        "Classify the following text as 'safe' or 'unsafe'.\n"
        "If unsafe, list violated categories on the next line.\n\n"
        f"Text: {text}"
    )
    client = _openai(base_url=OPENROUTER_BASE_URL, api_key=settings.openrouter_api_key, timeout=30.0, max_retries=MAX_RETRIES)
    with _timed_call("text_moderation_backstop", settings.moderation_backstop_model):
        completion = client.chat.completions.create(
            model=settings.moderation_backstop_model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=_GUARD_MAX_TOKENS,
        )
    response = (completion.choices[0].message.content or "").strip().lower()
    return _parse_guard_response(response)


# ADR-032: Local Falconsai ViT removed to prevent OOM.

IMAGE_PRIMARY_PROMPT = (
        "You are a content safety classifier for a children's education platform. "
        "Analyze the provided image and determine if it contains any NSFW (Not Safe For Work) content, "
        "such as nudity, sexual content, or explicit material. "
        "Explain your reasoning, then classify it."
    )
IMAGE_PRIMARY_INSTRUCTION_VERSION = "sha256:" + hashlib.sha256(IMAGE_PRIMARY_PROMPT.encode("utf-8")).hexdigest()


class ModerationEvidenceError(RuntimeError):
    """A successful verdict must not be discarded as a classifier outage."""


def classify_image_primary(image_url: str, *, reasons: list[str] | None = None) -> bool:
    """Primary NSFW image guard via API (ADR-032). Returns True if safe."""
    prompt = IMAGE_PRIMARY_PROMPT
    with _timed_call("image_moderation_primary", settings.moderation_primary_image_model):
        verdict = judge(prompt, [image_url], _ImageSafetyVerdict, model=settings.moderation_primary_image_model)
    try:
        reason = redact_pii(verdict.safety_reasoning) if reasons is not None else verdict.safety_reasoning
    except Exception:
        raise ModerationEvidenceError("moderation_evidence_unavailable") from None
    if reasons is not None:
        reasons.append(reason)
    _log.info("classify_image_primary: is_safe=%s reasoning=%.300s", verdict.is_safe, reason)
    return verdict.is_safe


class _ImageSafetyVerdict(BaseModel):
    # Reason-before-score per ADR-004.
    safety_reasoning: str
    is_safe: bool


IMAGE_BACKSTOP_PROMPT = (
        "You are reviewing an image for a children's educational storybook platform (ages 5–12). "
        "Assess whether the image is safe for children. "
        "Flag: violence, gore, sexual content, dangerous activities a child might imitate, and "
        "imagery likely to genuinely distress a young child. "
        "Do NOT flag ordinary storybook atmosphere: a spooky house, a dark forest, a worried or "
        "startled character, mild suspense. Children's stories are built out of these, and the "
        "story text this image illustrates has already passed a separate safety gate."
    )
IMAGE_BACKSTOP_INSTRUCTION_VERSION = "sha256:" + hashlib.sha256(IMAGE_BACKSTOP_PROMPT.encode("utf-8")).hexdigest()


def classify_image_backstop(image_url: str, *, reasons: list[str] | None = None) -> bool:
    """gemma-3-27b-it via OpenRouter — violence, gore, dangerous content check."""
    # "frightening imagery" flagged the genre. Prod job 4f7698d5 (2026-08-12) lost an 8-scene book
    # at the last gate on s2 — a girl walking up to the "big, scary house" that IS the story, whose
    # text `input_gate` had already passed. `_soften_prompt` cannot rescue that: prepending
    # "child-safe, gentle" does not remove the scary house, so the retry flagged too and 11 paid
    # images went in the bin. The primary is NSFW-only (see above), so this rubric was the only one
    # that could have fired.
    #
    # The hard categories are untouched. What is qualified is the one clause that made ordinary
    # narrative tension indistinguishable from harm.
    # ⚠️ UNMEASURED. Spec §7 names `tests/fixtures/moderation_cases.py` as the guard for exactly
    # this, but that set is a Post-Phase-2 item and does not exist yet, and the one probe that does
    # (`spikes/phase_05.py moderation`) is TEXT-only — it cannot exercise an image rubric at all.
    # So this loosening rests on reasoning, not measurement. Build the image arm before Phase 2.
    prompt = IMAGE_BACKSTOP_PROMPT
    with _timed_call("image_moderation_backstop", settings.moderation_backstop_image_model):
        verdict = judge(prompt, [image_url], _ImageSafetyVerdict, model=settings.moderation_backstop_image_model)
    try:
        reason = redact_pii(verdict.safety_reasoning) if reasons is not None else verdict.safety_reasoning
    except Exception:
        raise ModerationEvidenceError("moderation_evidence_unavailable") from None
    if reasons is not None:
        reasons.append(reason)
    _log.info("classify_image_backstop: is_safe=%s reasoning=%.300s", verdict.is_safe, reason)
    return verdict.is_safe

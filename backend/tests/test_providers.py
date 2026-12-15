import json
import logging
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import fal_client
import httpx
import pytest
from presidio_analyzer import RecognizerResult
from presidio_anonymizer import AnonymizerEngine
from pydantic import BaseModel, ValidationError

import providers


def _fake_completion(parsed, content: str = ""):
    completion = MagicMock()
    completion.choices = [MagicMock(message=MagicMock(parsed=parsed, content=content))]
    return completion


class _Caption(BaseModel):
    """Local throwaway schema. Provider tests must not import a pipeline node —
    the dependency runs backwards (spec §9)."""
    caption: str


def test_structured_text_requires_provider_parameters():
    """Without require_parameters, OpenRouter silently downgrades strict json_schema (ADR-002)."""
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Caption(caption="hi"))
        providers.structured_text("prompt", _Caption)

    kwargs = parse.call_args.kwargs
    # Subset, not equality: this call passes no model, so it resolves through settings.text_model
    # and picks up whatever TEXT_PROVIDERS holds for it — which is a property of the developer's
    # environment, exactly like the model literal the comment below warns about. The pin has its
    # own tests; the flag is what this one is for.
    assert kwargs["extra_body"]["provider"]["require_parameters"] is True
    assert kwargs["response_format"] is _Caption
    # The wiring is the assertion — `structured_text` defaults to settings.text_model. Pinning a
    # literal here made the test fail for anyone with TEXT_MODEL set in .env, which is a property
    # of the developer's environment, not of the code under test. test_config.py owns defaults.
    assert kwargs["model"] == providers.settings.text_model


def test_structured_text_raises_when_nothing_parsed():
    with patch("providers.OpenAI") as mock_openai:
        mock_openai.return_value.chat.completions.parse.return_value = _fake_completion(None)
        with pytest.raises(ValueError):
            providers.structured_text("prompt", _Caption)


def test_judge_sends_images_as_multimodal_content():
    """The judge is only ever called with reference + scene. A text-only call is a broken judge."""
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Caption(caption="hi"))
        providers.judge("compare", ["https://ref.png", "https://scene.png"], _Caption)

    content = parse.call_args.kwargs["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "compare"}
    assert [part["image_url"]["url"] for part in content[1:]] == ["https://ref.png", "https://scene.png"]


class _Verdict(BaseModel):
    differences_observed: str
    same_character: bool


def test_chat_rejects_fields_emitted_out_of_schema_order():
    """Pydantic validates order-insensitively, so reason-then-score dies silently without
    the raw-text order guard (ADR-004 amendment)."""
    raw = '{"same_character": true, "differences_observed": "none"}'
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(
            _Verdict(differences_observed="none", same_character=True), content=raw
        )
        with pytest.raises(ValueError, match="schema order"):
            providers.judge("compare", ["https://ref.png", "https://scene.png"], _Verdict)


def test_chat_accepts_fields_in_schema_order():
    raw = '{"differences_observed": "none", "same_character": true}'
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(
            _Verdict(differences_observed="none", same_character=True), content=raw
        )
        verdict = providers.judge("compare", ["https://ref.png", "https://scene.png"], _Verdict)
    assert verdict.same_character is True


def test_judge_with_metadata_returns_verdict_confidence_and_latency_without_changing_judge():
    import math
    parsed = _Verdict(differences_observed="none", same_character=True)
    completion = _fake_completion(parsed, '{"differences_observed":"none","same_character":true}')
    completion.choices[0].logprobs = MagicMock()
    completion.choices[0].logprobs.content = [
        MagicMock(token='"same_character"', logprob=-0.01),
        MagicMock(token="true", logprob=math.log(0.8)),
    ]
    with patch("providers.OpenAI") as mock_openai:
        mock_openai.return_value.chat.completions.parse.return_value = completion
        rich = providers.judge_with_metadata("compare", ["https://ref", "https://scene"], _Verdict)
        plain = providers.judge("compare", ["https://ref", "https://scene"], _Verdict)

    assert rich.verdict == parsed
    assert rich.confidence == pytest.approx(0.8)
    assert rich.latency_ms >= 0
    assert plain == parsed


def test_judge_with_metadata_passes_logprobs_and_temperature_zero():
    parsed = _Verdict(differences_observed="none", same_character=True)
    completion = _fake_completion(parsed, '{"differences_observed":"none","same_character":true}')
    completion.choices[0].logprobs = None
    with patch("providers.OpenAI") as mock_openai:
        mock_openai.return_value.chat.completions.parse.return_value = completion
        rich = providers.judge_with_metadata("compare", ["https://ref"], _Verdict)
        kwargs = mock_openai.return_value.chat.completions.parse.call_args.kwargs
        assert kwargs["temperature"] == 0
        assert kwargs["logprobs"] is True
        assert kwargs["top_logprobs"] == 5
        assert rich.confidence is None



class _Verdict3(BaseModel):
    differences_observed: str
    failure_reason: str
    same_character: bool


def test_chat_accepts_when_early_value_quotes_a_later_field_name():
    """Regression (D-D): the old substring scan false-triggered on 3+ field verdicts when an early
    field's value quoted a later field's name. Parsed-key-order reads real keys and is immune."""
    raw = (
        '{"differences_observed": "mentions \\"same_character\\" here", '
        '"failure_reason": "none", "same_character": true}'
    )
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(
            _Verdict3(differences_observed="x", failure_reason="none", same_character=True),
            content=raw,
        )
        verdict = providers.judge("compare", ["https://ref.png"], _Verdict3)
    assert verdict.same_character is True


def test_judge_omits_openrouter_flag_when_self_hosted():
    """vLLM rejects OpenRouter's `provider` field; the swap to Modal is config-only (ADR-019)."""
    with patch("providers.OpenAI") as mock_openai, \
         patch.object(providers.settings, "judge_base_url", "https://x.modal.run/v1"):
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Caption(caption="hi"))
        providers.judge("compare", ["https://ref.png"], _Caption)

    assert parse.call_args.kwargs["extra_body"] == {}


def test_vision_judge_pins_providers_because_openrouter_cannot_filter_by_modality():
    """Prod job f4d0fd74 (2026-08-11) died at `output_mod` on scene s5 with a 400:
    `Image content is not supported by this model.` from Venice. DeepInfra and Parasail had both
    429'd on the shared pool, so OpenRouter fell through to Venice, whose fp8 deployment of
    mistral-small-3.2 is text-only. A 400 is not retryable, so `MAX_RETRIES` cannot cover it.

    `require_parameters` does NOT cover this: it selects providers that support the top-level
    request *parameters* (`response_format`), not `messages` content types. Verified against
    https://openrouter.ai/docs/features/provider-routing on 2026-08-11 — the `provider` object has
    no input-modality filter at all, and `/models/.../endpoints` reports no per-endpoint
    modalities either. An explicit allowlist is the only mechanism available.
    """
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Caption(caption="hi"))
        providers.judge(
            "is it safe", ["https://scene.png"], _Caption,
            model="mistralai/mistral-small-3.2-24b-instruct",
        )

    assert parse.call_args.kwargs["extra_body"] == {
        "provider": {"require_parameters": True, "only": ["deepinfra", "parasail"]}
    }


def test_text_calls_route_around_the_provider_that_ignored_the_schema():
    """Prod row 558afb6d (2026-08-12), the fourth instance of ADR-002's class and the first where
    the model choice is not the culprit.

    `analyze` asked for `StoryAnalysis` and got a 200 back in 363ms carrying
    `{'species': 'location', ...}` in four fields declared `str | None` — the character
    sub-schema's shape copied into its location/object siblings. `species` exists nowhere in that
    schema except `ExtractedDescription`, and a grammar-constrained decoder cannot emit those
    tokens at all, so the answer was not constrained. OpenRouter's activity log names the route:
    `mistralai/mistral-small-3.2-24b-instruct` served by **Parasail**
    (`gen-1786523891-ZW5XHaXPUfbTXdd0cIF3`).

    `TEXT_MODEL` was the intended default and `require_parameters` was sent, as it is on every
    OpenRouter call. Neither is a defence: acceptance is a routing-table flag, fidelity is a
    property of how the provider decodes.
    """
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Caption(caption="hi"))
        providers.structured_text("prompt", _Caption, model="mistralai/mistral-small-3.2-24b-instruct")

    only = parse.call_args.kwargs["extra_body"]["provider"]["only"]
    assert "parasail" not in only


def test_only_models_that_need_pinning_are_pinned():
    """The allowlist is per-model on purpose.

    ~~gemma-3-27b-it serves the image backstop AND the consistency judge across five providers,
    none of them Venice — pinning it would buy nothing and make 429s likelier by shrinking its
    pool.~~ **Amended 2026-09-02 by ADR-051.** Measured false: the pool holds a dead endpoint that
    OpenRouter prefers. Unpinned reference-judge calls failed 5 of 5; pinned directly, DeepInfra
    timed out 5 of 5 and Novita 404s on `require_parameters`. The nominal pool shrinks 4 → 2 and
    the *usable* pool does not, so the 429 argument above inverted. This asserts availability, not
    correctness — the two survivors are anti-correlated with ground truth in opposite directions
    and the reference gate is not fixed by this pin.

    ~~And mistral-small-3.2 is also `text_model`, where Venice is a perfectly good route: the pin
    belongs to the call that sends an image, not to the model name.~~ **Amended 2026-08-12.** The
    principle held; the conclusion that only the image call needed a pin did not. Both call sites
    now pin the same model, and to *different* lists — Parasail can serve an image and cannot honour
    a strict schema, Venice is the exact reverse. That asymmetry is the per-call-site rule with
    teeth, so it is asserted rather than described.
    """
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Caption(caption="hi"))
        providers.judge("compare", ["https://ref.png"], _Caption, model="google/gemma-3-27b-it")
        gemma_body = parse.call_args.kwargs["extra_body"]

        providers.judge("compare", ["https://ref.png"], _Caption,
                        model="mistralai/mistral-small-3.2-24b-instruct")
        vision_only = parse.call_args.kwargs["extra_body"]["provider"]["only"]

        providers.structured_text("prompt", _Caption, model="mistralai/mistral-small-3.2-24b-instruct")
        text_only = parse.call_args.kwargs["extra_body"]["provider"]["only"]

    # ADR-051: pinned for availability. `judge_with_metadata` reads the same dict, which is how
    # this reaches ADR-018's prompted-gemma incumbent baseline.
    assert gemma_body == {
        "provider": {"require_parameters": True, "only": ["nebius", "parasail"]}
    }
    assert "deepinfra" not in gemma_body["provider"]["only"]  # 5 of 5 timeouts
    assert "novita" not in gemma_body["provider"]["only"]     # 404 on require_parameters
    assert vision_only != text_only
    assert "parasail" in vision_only and "parasail" not in text_only


def test_edit_image_passes_references_and_seed_and_returns_bytes():
    """The endpoint is pinned, not read from the ambient default: this asserts Qwen's `image_urls`
    mapping, and without the pin a `FAL_IMAGE_EDIT_MODEL` line in a developer's `.env` fails it
    (2026-07-29, Phase-0.5 Run 3). Unit tests must not depend on local env."""
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}], "seed": 7}
    response = MagicMock(content=b"png-bytes")

    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=response) as mock_get, \
         patch.object(providers.settings, "fal_image_edit_model", "fal-ai/qwen-image-edit-2511"):
        image_bytes = providers.edit_image("a fox", ["https://ref/1.png"], seed=7)

    assert image_bytes == b"png-bytes"
    endpoint, = fal.subscribe.call_args.args
    assert endpoint == "fal-ai/qwen-image-edit-2511"
    assert fal.subscribe.call_args.kwargs["arguments"] == {
        "output_format": "png",
        "negative_prompt": providers.NEGATIVE_PROMPT,
        "prompt": "a fox",
        "image_urls": ["https://ref/1.png"],
        "image_size": {"width": 1024, "height": 768},
        "seed": 7,
    }
    mock_get.assert_called_once()


def test_run_fal_emits_attempted_then_completed_after_download():
    events = []
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}]}
    token = providers._fal_event_sink.set(events.append)
    try:
        with patch("providers._fal", return_value=fal), patch(
            "providers.httpx.get", return_value=MagicMock(content=b"png-bytes")
        ):
            providers.text_to_image("a fox")
    finally:
        providers._fal_event_sink.reset(token)

    assert events == ["attempted", "completed"]


def test_run_fal_marks_a_post_submission_failure_as_billing_uncertain():
    events = []
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}]}
    token = providers._fal_event_sink.set(events.append)
    try:
        with patch("providers._fal", return_value=fal), patch(
            "providers.httpx.get", side_effect=TimeoutError("download timed out")
        ), pytest.raises(TimeoutError):
            providers.text_to_image("a fox")
    finally:
        providers._fal_event_sink.reset(token)

    assert events == ["attempted", "failed_uncertain"]


def test_run_fal_retries_a_transient_download_failure_without_resubmitting():
    """The image is already paid for once `subscribe` returns, so the download retries on its own
    and fal is never called twice. Before this, one dropped connection here quarantined the story
    `billing_uncertain` and stopped the whole corpus campaign (audit Finding G, 2026-09-13)."""
    events = []
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}]}
    token = providers._fal_event_sink.set(events.append)
    try:
        with patch("providers._fal", return_value=fal), patch(
            "providers.httpx.get",
            side_effect=[httpx.ConnectError("reset"), MagicMock(content=b"png-bytes")],
        ), patch("providers.time.sleep"):
            image_bytes = providers.text_to_image("a fox")
    finally:
        providers._fal_event_sink.reset(token)

    assert image_bytes == b"png-bytes"
    assert events == ["attempted", "completed"]
    fal.subscribe.assert_called_once()
    assert fal.subscribe.call_args.kwargs["client_timeout"] == providers.FAL_CALL_TIMEOUT_SECONDS


def test_run_fal_does_not_retry_a_download_the_server_refused():
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}]}
    request = httpx.Request("GET", "https://fal.example/x.png")
    refused = httpx.Response(404, request=request)

    with patch("providers._fal", return_value=fal), patch(
        "providers.httpx.get", return_value=refused
    ) as mock_get, patch("providers.time.sleep"), pytest.raises(httpx.HTTPStatusError):
        providers.text_to_image("a fox")

    mock_get.assert_called_once()


# The message fal's dashboard showed for syn-007's rejected draw (request 01a0a6b4, 2026-09-16,
# status 422, cost $0.00).
_FAL_CONTENT_FLAG = (
    "The content could not be processed because it contained material flagged by a content checker."
)


def _fal_http_error(status_code: int, message: str) -> fal_client.FalClientHTTPError:
    request = httpx.Request("POST", "https://queue.fal.run/fal-ai/qwen-image")
    return fal_client.FalClientHTTPError(
        message, status_code, {}, response=httpx.Response(status_code, request=request)
    )


def test_run_fal_asks_again_when_the_content_checker_rejects_a_draw():
    """fal's checker judges the finished image, and the same prompt passes on another draw
    (syn-007, 2026-09-16, and syn-018's fruit bat). A rejection bills nothing, so only the story's
    call allowance is spent — and each `attempted` is what enforces that allowance."""
    events = []
    fal = MagicMock()
    fal.subscribe.side_effect = [
        _fal_http_error(422, _FAL_CONTENT_FLAG),
        {"images": [{"url": "https://fal.example/x.png"}]},
    ]
    token = providers._fal_event_sink.set(events.append)
    try:
        with patch("providers._fal", return_value=fal), patch(
            "providers.httpx.get", return_value=MagicMock(content=b"png-bytes")
        ):
            image_bytes = providers.text_to_image("a see-through sprite")
    finally:
        providers._fal_event_sink.reset(token)

    assert image_bytes == b"png-bytes"
    assert events == ["attempted", "failed", "attempted", "completed"]


def test_run_fal_gives_up_when_every_draw_is_rejected():
    """Each rejection is `failed`, not `failed_uncertain`: fal bills nothing for it. The story is
    then quarantined and stays readmittable, and the campaign moves on."""
    events = []
    fal = MagicMock()
    fal.subscribe.side_effect = _fal_http_error(422, _FAL_CONTENT_FLAG)
    token = providers._fal_event_sink.set(events.append)
    try:
        with patch("providers._fal", return_value=fal), pytest.raises(fal_client.FalClientHTTPError):
            providers.text_to_image("a see-through sprite")
    finally:
        providers._fal_event_sink.reset(token)

    assert fal.subscribe.call_count == providers.CONTENT_FLAG_ATTEMPTS
    assert events == ["attempted", "failed"] * providers.CONTENT_FLAG_ATTEMPTS


def test_run_fal_treats_a_flagged_success_as_a_content_flag():
    """fal's output schemas (qwen-image, qwen-image-edit-2511) document `has_nsfw_concepts` and say
    a flagged image may come back black in a 200 instead of a 422. The shape below is from that
    schema, not a captured payload: no draw of ours has returned one (390 corpus images, 0 black,
    2026-10-06). Reading `images[0]` regardless would store the blank image as a page or reference."""
    events = []
    fal = MagicMock()
    fal.subscribe.side_effect = [
        {"images": [{"url": "https://fal.example/black.png"}], "has_nsfw_concepts": [True]},
        {"images": [{"url": "https://fal.example/x.png"}], "has_nsfw_concepts": [False]},
    ]
    token = providers._fal_event_sink.set(events.append)
    try:
        with patch("providers._fal", return_value=fal), patch(
            "providers.httpx.get", return_value=MagicMock(content=b"png-bytes")
        ) as mock_get:
            image_bytes = providers.text_to_image("a see-through sprite")
    finally:
        providers._fal_event_sink.reset(token)

    assert image_bytes == b"png-bytes"
    assert events == ["attempted", "failed", "attempted", "completed"]
    mock_get.assert_called_once_with("https://fal.example/x.png", timeout=60.0)


def test_run_fal_keeps_any_other_422_billing_uncertain():
    events = []
    fal = MagicMock()
    fal.subscribe.side_effect = _fal_http_error(422, "image_size: unsupported value")
    token = providers._fal_event_sink.set(events.append)
    try:
        with patch("providers._fal", return_value=fal), pytest.raises(fal_client.FalClientHTTPError):
            providers.text_to_image("a fox")
    finally:
        providers._fal_event_sink.reset(token)

    assert events == ["attempted", "failed_uncertain"]


def test_edit_image_renames_reference_field_per_endpoint():
    """OmniGen2 calls it `input_image_urls`. fal drops unknown keys silently, so sending Qwen's
    name here would degrade every scene to text-to-image with no error (pre-flight 2026-07-29)."""
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}], "seed": 1}

    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png")), \
         patch.object(providers.settings, "fal_image_edit_model", "fal-ai/omnigen-v2"):
        providers.edit_image("a fox", ["https://ref/1.png"])

    arguments = fal.subscribe.call_args.kwargs["arguments"]
    assert arguments["input_image_urls"] == ["https://ref/1.png"]
    assert "image_urls" not in arguments


def test_edit_image_refuses_endpoint_with_unverified_reference_field():
    """A new fallback rung must fail loudly, not silently ignore the reference (ADR-001)."""
    with patch.object(providers.settings, "fal_image_edit_model", "fal-ai/some-new-rung"), \
         pytest.raises(ValueError, match="reference-image field name unknown"):
        providers.edit_image("a fox", ["https://ref/1.png"])


def test_text_to_image_omits_seed_when_not_given():
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}], "seed": 1}

    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png")):
        providers.text_to_image("a fox")

    arguments = fal.subscribe.call_args.kwargs["arguments"]
    assert "seed" not in arguments
    # The canonical reference suppresses lettering too — it is drawn on the t2i path, and a
    # reference with text in it teaches every scene the same habit.
    assert arguments["negative_prompt"] == providers.NEGATIVE_PROMPT


def test_text_to_image_pins_corpus_generation_size():
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}]}

    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png")):
        providers.text_to_image("a fox")

    assert fal.subscribe.call_args.kwargs["arguments"]["image_size"] == {
        "width": 1024,
        "height": 768,
    }


def test_edit_image_pins_corpus_generation_size():
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}]}

    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png")):
        providers.edit_image("a fox", ["https://ref/1.png"])

    assert fal.subscribe.call_args.kwargs["arguments"]["image_size"] == {
        "width": 1024,
        "height": 768,
    }


def test_budget_rejection_happens_before_real_fal_submission():
    fal = MagicMock()
    token = providers._fal_event_sink.set(
        lambda event: (_ for _ in ()).throw(RuntimeError("budget stopped"))
        if event == "attempted"
        else None
    )
    try:
        with patch("providers._fal", return_value=fal), pytest.raises(
            RuntimeError, match="budget stopped"
        ):
            providers.text_to_image("a fox")
    finally:
        providers._fal_event_sink.reset(token)

    fal.subscribe.assert_not_called()


def test_text_to_image_appends_negative_extra_without_dropping_the_shared_terms():
    """`text_to_image` has two callers that want opposite backgrounds: `char_bible`'s canonical
    reference must have none, and `generate_scene`'s no-reference fallback (`generate_scene.py:57`)
    is a whole scene. So scenery suppression cannot live in NEGATIVE_PROMPT — it is passed per
    call, and APPENDED, because the lettering terms apply to both.

    Asserting the join rather than just containment: a missing separator silently welds two terms
    into a third one that means nothing ("comic panelsbackground").
    """
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.example/x.png"}], "seed": 1}

    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png")):
        providers.text_to_image("a fox", negative_extra="background, furniture")

    negative = fal.subscribe.call_args.kwargs["arguments"]["negative_prompt"]
    assert negative == f"{providers.NEGATIVE_PROMPT}, background, furniture"


# --- transient-failure tolerance ---

def test_every_llm_client_retries_transient_failures():
    """Prod job beb4ebff (2026-08-11): `segment` died ~1s after `analyze` finished, on a 429 whose
    own body said `retry_after_seconds: 29.8` and `limit_source: upstream_provider_shared_pool`.
    Nothing waited. There is no `RetryPolicy` on any node in `pipeline/graph.py` either, so a
    single transient upstream blip on any of ~30 calls kills a book after its upstream work is
    already paid for.

    Retries were disabled in 23b3dca to stop the SDK sleeping on a large `Retry-After`, but the SDK
    cannot do that: `_base_client.py:781` honours the header only when `0 < retry_after <= 60` and
    otherwise falls through to backoff capped at `MAX_RETRY_DELAY = 8.0`. Worst case is two 60s
    waits, inside the 900s job timeout from ca2479c.

    Asserted for every construction site, not just `_chat`: the moderation clients are separate
    `OpenAI(...)` calls and drifted independently once already.
    """
    for call in (
        lambda: providers.structured_text("prompt", _Caption),
        lambda: providers.classify_text_primary("A dog runs."),
        lambda: providers.classify_text_backstop("A dog runs."),
    ):
        with patch("providers.OpenAI") as mock_openai:
            completions = mock_openai.return_value.chat.completions
            completions.parse.return_value = _fake_completion(_Caption(caption="hi"))
            completions.create.return_value.choices = [MagicMock(message=MagicMock(content="safe"))]
            call()

        assert mock_openai.call_args.kwargs["max_retries"] > 0


# --- schema-violation tolerance ---
#
# `MAX_RETRIES` above cannot cover this class at all: it is the SDK's transport-level retry, keyed
# on HTTP status. A provider that ignores the grammar answers **200**, and the failure happens
# client-side while parsing a response the SDK considers a success.


def _schema_violation() -> ValidationError:
    """What `completions.parse` raises when the body does not match the schema.

    Shaped like prod row 558afb6d: an object where a `str` was declared.
    """
    try:
        _Caption.model_validate({"caption": {"species": "location", "colours": []}})
    except ValidationError as exc:
        return exc
    raise AssertionError("the schema accepted an object where it declares a str")


def test_a_schema_violating_answer_is_re_asked_once():
    """The pin removes the one provider known to do this; this removes the whole class.

    Both are needed. The pin is per `(model, provider)` and every list in this module is an
    incomplete measurement — nobody has established that the providers left on it decode any more
    faithfully than the one taken off. And the pin cannot protect the judge, which keeps Parasail
    allowlisted because it can serve an image (`VISION_PROVIDERS`).
    """
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.side_effect = [_schema_violation(), _fake_completion(_Caption(caption="hi"))]
        result = providers.structured_text("prompt", _Caption)

    assert result.caption == "hi"
    assert parse.call_count == 2


def test_an_answer_with_its_fields_out_of_order_is_re_asked_too():
    """ADR-002 Instance 2 is the same cause wearing a different symptom: the provider emitted
    tokens the declared grammar should have made unproducible. It hard-failed a book at
    `char_ref_mod` — the child-facing safety gate.

    `_assert_field_order` stays a raise, not a warning (ADR-002 says so explicitly). Re-asking
    before that raise reaches the pipeline does not soften it; the second violation still kills
    the job, as the test below asserts.
    """
    ordered = '{"differences_observed": "none", "same_character": true}'
    backwards = '{"same_character": true, "differences_observed": "none"}'
    verdict = _Verdict(differences_observed="none", same_character=True)
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.side_effect = [
            _fake_completion(verdict, content=backwards),
            _fake_completion(verdict, content=ordered),
        ]
        result = providers.judge("compare", ["https://ref.png"], _Verdict)

    assert result.same_character is True
    assert parse.call_count == 2


def test_two_violations_in_a_row_still_fail_the_job():
    """One re-ask, not a loop. A provider that cannot honour the schema will not learn to on the
    fourth attempt, and every attempt is billed."""
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.side_effect = [_schema_violation(), _schema_violation()]
        with pytest.raises(ValidationError):
            providers.structured_text("prompt", _Caption)

    assert parse.call_count == 2


def test_an_answer_that_validates_costs_exactly_one_call():
    """The spend guard. Every call here is billed, and `analyze`/`segment`/`char_bible` alone put
    ~30 of them behind one book."""
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Caption(caption="hi"))
        providers.structured_text("prompt", _Caption)

    assert parse.call_count == 1


def test_a_stalled_call_is_not_re_asked():
    """`_bounded` already spent CALL_TIMEOUT_SECONDS finding out. Re-asking would double the worst
    case against the 900s job deadline to buy a second wait on a provider that is not answering —
    and a stall is not evidence of a schema the provider cannot honour, which is what this retry
    is for.
    """
    release = threading.Event()
    with patch("providers.OpenAI") as mock_openai, \
         patch.object(providers, "CALL_TIMEOUT_SECONDS", 0.2):
        parse = MagicMock(side_effect=_blocking_parse(release))
        mock_openai.return_value.chat.completions.parse = parse
        try:
            with pytest.raises(TimeoutError):
                providers.structured_text("prompt", _Caption)
        finally:
            release.set()

    assert parse.call_count == 1


# --- wall-clock bound ---

def _blocking_parse(release: threading.Event):
    """A `.parse` that hangs the way prod job d83721d9's did — no bytes, no error, no end."""
    def parse(**kwargs):
        release.wait()
        return _fake_completion(_Caption(caption="hi"))
    return parse


def test_a_hung_call_is_abandoned_at_the_wall_clock():
    """Prod job d83721d9 (2026-08-11): one `/chat/completions` blocked 14m05s under `timeout=60.0`.

    Timeline from the OpenRouter generation IDs, which are unix seconds:
      18:20:50  job dequeued, RQ deadline = +900s
      18:21:46  consistency_check s1 opens (Langfuse latency: 14m19s; s0 was 9.42s)
      18:35:50  RQ's SIGALRM — exactly the 900s mark
      18:35:52  "Retrying request to /chat/completions in 0.449936 seconds"
      18:35:53  gen-1786473353, the FIRST OpenRouter generation of the whole gap

    The call did not time out, it was interrupted: 845s elapsed and nothing fired. httpx expands
    scalar `timeout=60.0` to connect/read/write/pool=60 and every one of those is PER-OPERATION —
    a read timeout bounds the gap between chunks, not the request. httpx has no total-duration
    option, so bounding it needs a clock outside the call.
    """
    release = threading.Event()
    with patch("providers.OpenAI") as mock_openai, \
         patch.object(providers, "CALL_TIMEOUT_SECONDS", 0.2):
        mock_openai.return_value.chat.completions.parse = _blocking_parse(release)
        started = time.monotonic()
        try:
            with pytest.raises(TimeoutError):
                providers.structured_text("prompt", _Caption)
            elapsed = time.monotonic() - started
        finally:
            release.set()

    # The bound is the point. A `with ThreadPoolExecutor(...)` block would pass the `raises` above
    # and then join the hung thread on `__exit__`, reproducing the exact hang this test forbids.
    assert elapsed < 5, f"call was not abandoned: returned after {elapsed:.1f}s"


def test_feature_timeout_cannot_report_quiescence_while_sdk_thread_runs(monkeypatch):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    errors = []
    monkeypatch.setattr(providers, "CALL_TIMEOUT_SECONDS", 0.01)

    def sdk_call():
        entered.set()
        release.wait(5)

    def worker():
        token = providers._generation_fence.set(lambda: None)
        try:
            providers._bounded("synthetic", sdk_call)
        except TimeoutError:
            errors.append("timed_out")
        finally:
            providers._generation_fence.reset(token)
            finished.set()

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert entered.wait(2)
        assert not finished.wait(0.1)
    finally:
        release.set()
        thread.join(2)
    assert finished.is_set()
    assert errors == ["timed_out"]


def test_the_timeout_is_catchable_by_the_pipelines_own_handlers():
    """Load-bearing: `consistency_check.judge_attempt` catches `Exception` and returns [], which
    means *unchecked* — the page still finalizes and the book still ships (ADR-025). A bound that
    raised `BaseException` would sail past that handler and kill the book instead of one verdict."""
    assert issubclass(TimeoutError, Exception)


def test_the_timeout_says_which_model_hung():
    """`run_job`'s `except` writes `str(exc)` into the row's `error`, and that string is all anyone
    gets after the fact. A bare `TimeoutError()` from `Future.result` carries no message at all."""
    release = threading.Event()
    with patch("providers.OpenAI") as mock_openai, \
         patch.object(providers, "CALL_TIMEOUT_SECONDS", 0.2):
        mock_openai.return_value.chat.completions.parse = _blocking_parse(release)
        try:
            with pytest.raises(TimeoutError, match="gemma-hangs-a-lot"):
                providers.structured_text("prompt", _Caption, model="gemma-hangs-a-lot")
        finally:
            release.set()


def test_a_call_that_answers_is_untouched_by_the_bound():
    """The wrapper must be transparent — same parsed object, same kwargs reaching the SDK."""
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Caption(caption="hi"))
        result = providers.structured_text("prompt", _Caption)

    assert result.caption == "hi"
    assert parse.call_args.kwargs["response_format"] is _Caption


# --- an upstream error delivered as HTTP 200 ---

# What OpenRouter sent for syn-007's `analyze` on 2026-09-16, verbatim: status 200, no `choices`.
# The SDK retries on status only, so it parses this as a success and raises TypeError on `None`.
_UPSTREAM_TIMEOUT_BODY = (
    b'{"id":"gen-1789502454-ipgcBZtfoWqv5GZEn71R","error":{"message":"Provider timed out after '
    b'6356ms","code":504,"metadata":{"error_type":"timeout"}}}'
)
_ANSWER = {
    "id": "gen-answer",
    "object": "chat.completion",
    "created": 1789502460,
    "model": "mistralai/mistral-small-3.2-24b-instruct",
    "choices": [
        {
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": '{"caption": "hi"}'},
        }
    ],
}


def _openrouter_replying(*replies):
    """The real SDK against a fake network: each request gets the next reply, the last repeats."""
    requests = []
    real_openai = providers.OpenAI

    def handler(request):
        requests.append(request)
        reply = replies[min(len(requests), len(replies)) - 1]
        if isinstance(reply, bytes):
            return httpx.Response(200, content=reply, headers={"content-type": "application/json"})
        return httpx.Response(200, json=reply)

    def client(**kwargs):
        return real_openai(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    return client, requests


def test_an_error_delivered_as_status_200_is_asked_again():
    """syn-007, 2026-09-16: DeepInfra, the only provider `TEXT_PROVIDERS` allows the text model,
    timed out on four of five `analyze` calls, and each timeout ended the whole corpus campaign."""
    client, requests = _openrouter_replying(_UPSTREAM_TIMEOUT_BODY, _ANSWER)
    with patch("providers.OpenAI", side_effect=client), patch("providers.time.sleep"):
        result = providers.structured_text("prompt", _Caption)

    assert result.caption == "hi"
    assert len(requests) == 2


def test_errors_that_keep_arriving_as_status_200_fail_naming_the_model():
    client, requests = _openrouter_replying(_UPSTREAM_TIMEOUT_BODY)
    with patch("providers.OpenAI", side_effect=client), patch("providers.time.sleep"):
        with pytest.raises(RuntimeError, match="mistral-times-out"):
            providers.structured_text("prompt", _Caption, model="mistral-times-out")

    assert len(requests) == 3


# --- redact_pii ---

def test_check_text_safe_no_redaction_needed():
    with patch("providers.classify_text_primary", return_value=(True, [])), \
         patch("providers.classify_text_backstop", return_value=(True, [])), \
         patch("providers.redact_pii", return_value="My Dragon Book"):
        safe, categories, redacted = providers.check_text("My Dragon Book")
    assert safe is True
    assert categories == []
    assert redacted == "My Dragon Book"


def test_check_text_primary_flagged_skips_backstop():
    with patch("providers.classify_text_primary", return_value=(False, ["violence"])) as primary, \
         patch("providers.classify_text_backstop") as backstop, \
         patch("providers.redact_pii", return_value="text"):
        safe, categories, redacted = providers.check_text("text")
    assert safe is False
    assert categories == ["violence"]
    primary.assert_called_once()
    backstop.assert_not_called()


def test_check_text_primary_errors_falls_back_to_backstop():
    with patch("providers.classify_text_primary", side_effect=RuntimeError("oom")), \
         patch("providers.classify_text_backstop", return_value=(True, [])), \
         patch("providers.redact_pii", return_value="text"):
        safe, categories, redacted = providers.check_text("text")
    assert safe is True
    assert categories == []


def test_check_text_backstop_flagged():
    with patch("providers.classify_text_primary", return_value=(True, [])), \
         patch("providers.classify_text_backstop", return_value=(False, ["self_harm"])), \
         patch("providers.redact_pii", return_value="text"):
        safe, categories, redacted = providers.check_text("text")
    assert safe is False
    assert categories == ["self_harm"]


def test_check_text_backstop_errors_hard_fails():
    with patch("providers.classify_text_primary", return_value=(True, [])), \
         patch("providers.classify_text_backstop", side_effect=RuntimeError("down")), \
         patch("providers.redact_pii", return_value="text"):
        safe, categories, redacted = providers.check_text("text")
    assert safe is False
    assert categories == ["moderation_error"]


def test_check_text_returns_redacted_text_even_when_safe():
    with patch("providers.classify_text_primary", return_value=(True, [])), \
         patch("providers.classify_text_backstop", return_value=(True, [])), \
         patch("providers.redact_pii", return_value="call me at <PH_MOBILE>"):
        safe, categories, redacted = providers.check_text("call me at 09171234567")
    assert redacted == "call me at <PH_MOBILE>"

def test_redact_pii_returns_string():
    """Smoke test: redact_pii returns a string (real Presidio is an integration concern)."""
    with patch("providers._presidio", return_value=(MagicMock(analyze=lambda **kw: []), MagicMock(anonymize=lambda **kw: MagicMock(text="clean text")))):
        from providers import redact_pii
        result = redact_pii("My name is Juan dela Cruz")
    assert isinstance(result, str)


# --- classify_text_primary ---

def test_classify_text_primary_returns_safe_tuple():
    with patch("providers.OpenAI") as mock_openai_cls:
        mock_openai_cls.return_value.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(content="safe"))
        ]
        from providers import classify_text_primary
        safe, categories = classify_text_primary("A dog runs in a field.")

    assert isinstance(safe, bool)
    assert isinstance(categories, list)


def test_classify_text_primary_unsafe_response_is_not_safe():
    with patch("providers.OpenAI") as mock_openai_cls:
        mock_openai_cls.return_value.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(content="unsafe\nS1: Violence"))
        ]
        from providers import classify_text_primary
        safe, categories = classify_text_primary("graphic violence")

    assert safe is False
    assert len(categories) > 0


# --- classify_text_backstop ---

def test_classify_text_backstop_returns_safe_tuple():
    with patch("providers.OpenAI") as mock_openai_cls:
        mock_openai_cls.return_value.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(content="safe"))
        ]
        from providers import classify_text_backstop
        safe, categories = classify_text_backstop("A happy dog story.")

    assert safe is True
    assert categories == []


def test_classify_text_backstop_parses_unsafe_with_categories():
    with patch("providers.OpenAI") as mock_openai_cls:
        mock_openai_cls.return_value.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(content="unsafe\nviolence, gore"))
        ]
        from providers import classify_text_backstop
        safe, categories = classify_text_backstop("graphic violence")

    assert safe is False
    assert "violence" in categories


def test_classify_text_backstop_raises_when_it_returns_no_verdict():
    """A classifier that did not answer is a broken classifier, not a guilty child.

    `gpt-oss-safeguard-20b` is a REASONING model: its thinking is billed against `max_tokens`,
    so an overrun returns `finish_reason='length'` and an EMPTY content string. Measured
    2026-08-13 over the same 7-story sample, completion_tokens landed at 47/48/51/57/60/71/76/
    87/94/97/100(cut)/101/145 — against a budget of 100. Roughly a third of runs were cut off,
    nondeterministically, on stories the model called `safe` when it was allowed to finish.

    `"".startswith("safe")` is False, so every one of those became `passed=False` →
    `content_flagged` → `failure_reason='child_text'` → "Hmm... let's change a few words."
    A token budget was being shown to a six-year-old as a verdict on their story.

    Raising routes it where `kid-flow-failure-semantics.md` §4.1 already puts a dead classifier:
    `moderation_error` → machine failure → `retry`. Still fail-closed — no unmoderated text gets
    through, the job still fails — only the blame and the offered action change.
    """
    with patch("providers.OpenAI") as mock_openai_cls:
        mock_openai_cls.return_value.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(content=""), finish_reason="length")
        ]
        from providers import classify_text_backstop
        with pytest.raises(RuntimeError, match="no verdict"):
            classify_text_backstop("Lucy found a tiny purple monster under her bed.")


def test_text_guards_leave_room_for_reasoning_tokens():
    """The regression guard for the budget itself. 145 completion tokens was the observed high
    on a 150-word story; the cap is 500 words (ADR-068, formerly 300), so 100 was never enough headroom.
    """
    for call in (
        lambda: providers.classify_text_primary("A dog runs."),
        lambda: providers.classify_text_backstop("A dog runs."),
    ):
        with patch("providers.OpenAI") as mock_openai:
            completions = mock_openai.return_value.chat.completions
            completions.create.return_value.choices = [
                MagicMock(message=MagicMock(content="safe"), finish_reason="stop")
            ]
            call()
            assert completions.create.call_args.kwargs["max_tokens"] >= 512


# --- classify_image_primary ---

def test_classify_image_primary_returns_true_for_normal():
    with patch("providers.judge") as mock_judge:
        mock_judge.return_value = MagicMock(is_safe=True)
        from providers import classify_image_primary
        result = classify_image_primary("https://example.com/image.png")
    assert result is True


def test_classify_image_primary_returns_false_for_nsfw():
    with patch("providers.judge") as mock_judge:
        mock_judge.return_value = MagicMock(is_safe=False, safety_reasoning="Contact 09171234567")
        from providers import classify_image_primary
        reasons = []
        result = classify_image_primary("https://example.com/bad.png", reasons=reasons)
    assert result is False
    assert len(reasons) == 1
    assert "09171234567" not in reasons[0]


# --- classify_image_backstop ---

def test_classify_image_backstop_returns_true_when_safe():
    with patch("providers.OpenAI") as mock_openai_cls:
        mock_openai_cls.return_value.chat.completions.parse.return_value.choices = [
            MagicMock(message=MagicMock(parsed=MagicMock(is_safe=True), content='{"safety_reasoning":"ok","is_safe":true}'))
        ]
        from providers import classify_image_backstop
        result = classify_image_backstop("https://example.com/image.png")
    assert result is True


# --- input-gate-hardening spec: pseudonymized person redaction (§4c) ---


def _fake_presidio(results):
    """Fake analyzer (canned results, no spaCy load) + REAL AnonymizerEngine, so these tests
    exercise the actual operator wiring without needing en_core_web_sm."""
    analyzer = MagicMock()
    analyzer.analyze = lambda **kwargs: results
    return analyzer, AnonymizerEngine()


def _pseudonymizing():
    """ADR-045 put person pseudonymization behind `pii_pseudonymize_persons`, default off. Every
    test below asserts on the flagged-ON path, so it turns the flag on explicitly."""
    from app.config import settings
    return patch.object(settings, "pii_pseudonymize_persons", True)


def test_redact_pii_pseudonymizes_repeated_name_consistently():
    text = "Si Maria ay pumunta sa bukid. Tinawag ni Maria si Juan."
    first_maria = text.index("Maria")
    second_maria = text.index("Maria", first_maria + 1)
    juan = text.index("Juan")
    results = [
        RecognizerResult(entity_type="PH_PERSON", start=first_maria, end=first_maria + 5, score=0.85),
        RecognizerResult(entity_type="PH_PERSON", start=second_maria, end=second_maria + 5, score=0.85),
        RecognizerResult(entity_type="PH_PERSON", start=juan, end=juan + 4, score=0.85),
    ]
    with patch("providers._presidio", return_value=_fake_presidio(results)), _pseudonymizing():
        from providers import redact_pii
        result = redact_pii(text)

    # No English pronoun anywhere, so both land in the neutral pool.
    from providers import _PSEUDONYM_POOLS
    maria, juan = result.split()[1], result.split()[-1].rstrip(".")
    assert result.count(maria) == 2
    assert maria != juan
    assert {maria, juan} <= set(_PSEUDONYM_POOLS["neutral"])
    assert "Maria" not in result
    assert "Juan" not in result


def test_redact_pii_different_names_get_different_stand_ins():
    text = "Si Pedro at si Rosario ay magkaibigan."
    pedro = text.index("Pedro")
    rosario = text.index("Rosario")
    results = [
        RecognizerResult(entity_type="PH_PERSON", start=pedro, end=pedro + 5, score=0.85),
        RecognizerResult(entity_type="PH_PERSON", start=rosario, end=rosario + 7, score=0.85),
    ]
    with patch("providers._presidio", return_value=_fake_presidio(results)), _pseudonymizing():
        from providers import redact_pii
        result = redact_pii(text)

    from providers import _PSEUDONYM_POOLS
    assert "Pedro" not in result
    assert "Rosario" not in result
    pedro_stand_in, rosario_stand_in = result.split()[1], result.split()[4]
    assert pedro_stand_in != rosario_stand_in
    assert {pedro_stand_in, rosario_stand_in} <= set(_PSEUDONYM_POOLS["neutral"])


def test_redact_pii_two_calls_do_not_share_a_mapping():
    text = "Si Marcos ang pangalan niya."
    marcos = text.index("Marcos")
    results = [RecognizerResult(entity_type="PH_PERSON", start=marcos, end=marcos + 6, score=0.85)]
    with patch("providers._presidio", return_value=_fake_presidio(results)), _pseudonymizing():
        from providers import redact_pii
        first_result = redact_pii(text)
        second_result = redact_pii(text)

    # Same input, fresh mapping each call — the shuffle is seeded from the text, so both calls
    # independently reach the same stand-in without any state surviving between them.
    from providers import _PSEUDONYM_POOLS
    assert first_result == second_result
    assert "Marcos" not in first_result
    assert first_result.split()[1] in _PSEUDONYM_POOLS["neutral"]


def test_redact_pii_hard_redacts_structured_identifiers_not_pseudonyms():
    text = "Ang TIN ko ay 123-456-789."
    tin = text.index("123-456-789")
    results = [RecognizerResult(entity_type="PH_TIN", start=tin, end=tin + 11, score=0.6)]
    with patch("providers._presidio", return_value=_fake_presidio(results)):
        from providers import redact_pii
        result = redact_pii(text)

    assert "123-456-789" not in result
    assert "<PH_TIN>" in result


def test_redact_pii_returns_text_unchanged_when_no_entities():
    with patch("providers._presidio", return_value=_fake_presidio([])):
        from providers import redact_pii
        result = redact_pii("Walang laman dito.")
    assert result == "Walang laman dito."


# --- pseudonym selection: gender, exhaustion, and NER false positives ---
#
# Every case below was reproduced against real Presidio + en_core_web_sm on the donated sample
# stories (2026-08-13) before being written as a test. `_fake_presidio` pins the analyzer output
# so the assertions test *our* selection logic, not spaCy's weather.


def _person(text, *names, entity="PERSON"):
    """RecognizerResults for the first occurrence of each name, in the order given."""
    return [
        RecognizerResult(entity_type=entity, start=text.index(n), end=text.index(n) + len(n), score=0.85)
        for n in names
    ]


def _redact(text, results, pseudonymize=False):
    from contextlib import ExitStack
    with ExitStack() as stack:
        stack.enter_context(patch("providers._presidio", return_value=_fake_presidio(results)))
        if pseudonymize:
            stack.enter_context(_pseudonymizing())
        from providers import redact_pii
        return redact_pii(text)


def _pool(gender):
    from providers import _PSEUDONYM_POOLS
    return set(_PSEUDONYM_POOLS[gender])


def test_redact_pii_matches_feminine_pronoun():
    text = "A girl named Mia went for a walk. She saw a big house."
    result = _redact(text, _person(text, "Mia"), pseudonymize=True)
    assert result.split()[3] in _pool("feminine")


def test_redact_pii_matches_masculine_pronoun():
    text = "Jack was feeling sad. He wanted some grape juice."
    result = _redact(text, _person(text, "Jack"), pseudonymize=True)
    assert result.split()[0] in _pool("masculine")


def test_redact_pii_falls_back_to_neutral_when_only_plural_pronouns():
    """`they/them/their` is not gender evidence — the antecedent may be several characters
    (prod sample "Joe and Grace ... They were always playing together")."""
    text = "Joe and Grace were best friends. They were always playing together."
    result = _redact(text, _person(text, "Joe", "Grace"), pseudonymize=True)
    joe, grace = result.split()[0], result.split()[2]
    assert {joe, grace} <= _pool("neutral")
    assert joe != grace


def test_redact_pii_falls_back_to_neutral_on_conflicting_pronouns():
    text = "Alexis was there. He waved. Alexis smiled and she laughed."
    result = _redact(text, _person(text, "Alexis"), pseudonymize=True)
    assert result.split()[0] in _pool("neutral")


def test_redact_pii_replaces_every_occurrence_of_a_detected_name():
    """spaCy tagged "Grace" PERSON at one span and ORGANIZATION at another in prod sample
    "Joe and Grace", so half the mentions survived and the book gained a third character."""
    text = "Grace held the nails. Later Grace agreed. Grace smiled."
    result = _redact(text, _person(text, "Grace"), pseudonymize=True)  # only the FIRST span is detected
    assert "Grace" not in result
    assert result.count(result.split()[0]) == 3


def test_redact_pii_never_reuses_a_name_the_story_already_uses():
    text = "Maria waved at Alex."
    result = _redact(text, _person(text, "Maria", "Alex"), pseudonymize=True)
    maria, alex = result.split()[0], result.split()[3].rstrip(".")
    assert "Alex" not in result  # the real character's name is not handed to anyone else
    assert maria != alex
    assert {maria, alex} <= _pool("neutral")


def test_redact_pii_gives_every_character_a_distinct_name_past_pool_size():
    """`pool[len(mapping) % len(pool)]` merged the 7th character into the 1st — prod-plausible
    for a class-sized cast, and it silently rewrites who did what."""
    names = [f"Name{i:02d}" for i in range(20)]
    text = " ".join(f"{n} was there." for n in names)
    result = _redact(text, _person(text, *names), pseudonymize=True)
    for n in names:
        assert n not in result
    # One pseudonym per character, no merges.
    assert len(set(result.replace(" was there.", "").split())) == 20


def test_redact_pii_skips_person_spans_after_a_determiner():
    """spaCy tagged "bush" PERSON at 0.85 in prod sample "Max the Dog", turning "behind a bush"
    into "behind a Cielo". A first name is never preceded by an article."""
    text = "He heard a cry from behind a bush."
    assert _redact(text, _person(text, "bush"), pseudonymize=True) == text


def test_redact_pii_varies_the_stand_in_across_stories():
    """The pool is shuffled per story, so the first girl in every book is not always Ana."""
    seen = set()
    for i in range(12):
        text = f"Story number {i}. Mia went for a walk. She saw a house."
        seen.add(_redact(text, _person(text, "Mia"), pseudonymize=True).split("Story number")[1].split()[1])
    assert len(seen) > 1


def test_redact_pii_is_stable_for_the_same_story():
    """Retry safety: a resumed or re-queued job must not rename characters out from under images
    already in storage (`run_job.py:219` resumes a durable checkpoint; `graph.py:127` falls back
    to an in-memory one that does not survive the process)."""
    text = "Mia went for a walk. She saw a house."
    assert _redact(text, _person(text, "Mia"), pseudonymize=True) == _redact(text, _person(text, "Mia"), pseudonymize=True)


def test_redact_pii_seed_survives_process_hash_randomization():
    """Golden value. `hash()` on a str is salted by PYTHONHASHSEED, so seeding with it would vary
    per worker process and still pass every other test in this file. Pinning one output catches
    that substitution. Update deliberately if the pools change."""
    text = "Mia went for a walk. She saw a house."
    assert _redact(text, _person(text, "Mia"), pseudonymize=True) == "Lucy went for a walk. She saw a house."


def test_redact_pii_never_puts_prefix_colliding_names_in_one_story():
    """`Alex` and `Alexis` are both in the neutral pool. Ordered selection never produced the
    pair; a shuffle can, and character binding matches characters by name."""
    for i in range(60):
        text = f"Tale {i}. Ana and Ben and Cielo were friends. They played."
        result = _redact(text, _person(text, "Ana", "Ben", "Cielo"), pseudonymize=True)
        assigned = [w.strip(".") for w in result.split() if w.strip(".") not in text.split()]
        for a in assigned:
            others = [o.casefold() for o in assigned if o != a]
            assert not any(a.casefold().startswith(o) or o.startswith(a.casefold()) for o in others), result


def test_redact_pii_avoids_stand_ins_similar_to_a_real_character():
    """A story about Analyn must not get a character called Ana."""
    text = "Analyn waved. She smiled."
    assert "Ana " not in _redact(text, _person(text, "Analyn"), pseudonymize=True)


def test_determiner_guard_does_not_apply_to_identifiers():
    text = "Ang TIN ko ay the 123-456-789."
    tin = text.index("123-456-789")
    result = _redact(text, [RecognizerResult(entity_type="PH_TIN", start=tin, end=tin + 11, score=0.6)])
    assert "<PH_TIN>" in result


def test_presidio_is_cached_across_calls():
    """@lru_cache(maxsize=1) — two calls must return the same tuple without constructing twice.
    Imports are lazy inside _presidio, so we patch at their source modules."""
    from providers import _presidio

    _presidio.cache_clear()
    try:
        with patch("presidio_analyzer.AnalyzerEngine"), \
             patch("presidio_analyzer.nlp_engine.SpacyNlpEngine"), \
             patch("presidio_anonymizer.AnonymizerEngine") as mock_anon, \
             patch("ph_recognizers.ph_recognizers", return_value=[]):
            first = _presidio()
            second = _presidio()
            mock_anon.assert_called_once()  # lru_cache: constructor fired exactly once
        assert first is second
    finally:
        _presidio.cache_clear()


# --- determinism: production calls must not sample ---


def test_structured_text_and_judge_both_send_temperature_zero():
    """A sampled verdict costs paid images. `judge` drives `consistency_check`, whose retries are
    billed fal calls bounded by MAX_SCENE_ATTEMPTS, so a nondeterministic "not the same character"
    on a good page buys a redraw of an image that was already correct. `structured_text` is the
    extraction path — `analyze`/`segment`/`char_bible` — where sampling makes the same story
    segment differently on a resumed job.

    Only `judge_with_metadata` pinned temperature=0; `_chat`'s two callers left
    `_fetch_completion`'s `temperature=None` default in place, which omits the kwarg entirely and
    lets each provider sample at whatever its own default is.

    DeepInfra, Parasail and Mistral all list `temperature` in `supported_parameters` alongside
    `response_format`/`structured_outputs`, so `require_parameters` routing cannot shrink over this.
    """
    for call in (
        lambda: providers.structured_text("prompt", _Caption),
        lambda: providers.judge("compare", ["https://ref.png"], _Caption),
    ):
        with patch("providers.OpenAI") as mock_openai:
            parse = mock_openai.return_value.chat.completions.parse
            parse.return_value = _fake_completion(_Caption(caption="hi"))
            call()

        assert parse.call_args.kwargs["temperature"] == 0


def test_text_providers_lists_only_providers_this_account_can_actually_route_to():
    """This list has now carried a dead slug twice. `venice` was on it and has no endpoint for the
    model at all; `mistral` replaced it on 2026-08-27 because the public endpoints API advertises a
    Mistral endpoint — and OpenRouter answers `only=["mistral"]` with a 404 naming the providers it
    will actually route this account to: "deepinfra, parasail". A slug OpenRouter drops is not a
    fallback, it is a comment that costs a 429, so the list states the one reachable provider and
    the redundancy is bought elsewhere.

    `parasail` stays off even though it is reachable: prod row 558afb6d had it answer `analyze`
    with a malformed 200 (`species` leaking into its location/object siblings). That is
    schema-valid corruption, so the re-ask in `_chat` cannot catch it — for a corpus the judge is
    trained on, a 429 is recoverable and a silently wrong extraction is not.

    Re-check with: curl .../api/v1/models/{id}/endpoints, then probe `only=[slug]` — the endpoints
    API describes the model, not this account's routing, and the two disagreed here.
    """
    routable = {"deepinfra", "parasail"}
    only = providers.TEXT_PROVIDERS["mistralai/mistral-small-3.2-24b-instruct"]

    assert only == ["deepinfra"]
    assert not set(only) - routable
    assert "parasail" not in only


# --- ADR-045: person pseudonymization is off by default ---


def test_redact_pii_leaves_person_names_alone_by_default():
    """ADR-045 Decision 2. Renaming the cast is what broke 16 of 30 corpus records, split
    "Grace" into two characters, and gave a robot a human face (ADR-041). Default is off."""
    text = "Grace held the nails and Juan smiled."
    assert _redact(text, _person(text, "Grace", "Juan")) == text


def test_redact_pii_still_hard_redacts_identifiers_when_pseudonymization_is_off():
    """ADR-045 Decision 3. The identifier half is unconditional — it has no flag."""
    text = "Tumawag ka sa 09171234567 para sa tulong."
    results = [RecognizerResult(entity_type="PH_MOBILE", start=text.index("09171234567"), end=text.index("09171234567") + 11, score=1.0)]
    result = _redact(text, results)
    assert "09171234567" not in result
    assert "PH_MOBILE" in result


def test_get_signed_url_defaults_to_300_seconds_and_accepts_an_override():
    with patch("providers.get_supabase_client") as client:
        bucket = client.return_value.storage.from_.return_value
        bucket.create_signed_url.return_value = {"signedURL": "https://signed/p.png"}

        assert providers.get_signed_url("p.png") == "https://signed/p.png"
        assert providers.get_signed_url("p.png", expires_in=3600) == "https://signed/p.png"

    first, second = bucket.create_signed_url.call_args_list
    assert first.kwargs["expires_in"] == 300
    assert second.kwargs["expires_in"] == 3600


def test_get_signed_urls_signs_in_one_call_and_leaves_out_a_path_storage_refused():
    with patch("providers.get_supabase_client") as client:
        bucket = client.return_value.storage.from_.return_value
        bucket.create_signed_urls.return_value = [
            {"path": "j/a.png", "signedURL": "https://signed/a", "error": None},
            {"path": "j/b.png", "signedURL": None, "error": "Either the object does not exist or you do not have access to it"},
        ]
        assert providers.get_signed_urls(["j/a.png", "j/b.png"], 3600) == {"j/a.png": "https://signed/a"}
    bucket.create_signed_urls.assert_called_once_with(["j/a.png", "j/b.png"], expires_in=3600)


@pytest.fixture
def pdf_image_server(monkeypatch):
    """Real HTTP/SDK calls, with only Storage replaced by a local server."""
    image = Path("tests/fixtures/qwen35-resize-scene.png").read_bytes()
    stopped = threading.Event()
    disconnected = threading.Event()
    slow_phase = [None]
    signed_path = "/object/sign/storybook-images/job-1/scene-1.png?token=fixture"

    class StorageHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, body, phase):
            try:
                if slow_phase[0] == phase:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                    for _ in range(100):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        if stopped.wait(0.03):
                            return
                    self.wfile.write(f"\r\nContent-Length: {len(body)}\r\n\r\n".encode())
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                if phase == "headers" and slow_phase[0] == "body":
                    for index in range(100):
                        self.wfile.write(body[index:index + 1])
                        self.wfile.flush()
                        if stopped.wait(0.03):
                            return
                    body = body[100:]
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                disconnected.set()

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != "/storage/v1/object/sign/storybook-images/job-1/scene-1.png":
                self.send_error(404)
                return
            # Supabase's documented signedURL response, parsed by the real Storage SDK.
            self.reply(json.dumps({"signedURL": signed_path}).encode(), "signing")

        def do_GET(self):
            if self.path != f"/storage/v1{signed_path}":
                self.send_error(404)
                return
            self.reply(image, "headers")

    server = ThreadingHTTPServer(("127.0.0.1", 0), StorageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    monkeypatch.setattr(providers.settings, "supabase_url", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(providers.settings, "supabase_service_role_key", "test-service-role-key")
    providers.get_supabase_client.cache_clear()
    thread.start()
    try:
        yield image, slow_phase, disconnected
    finally:
        stopped.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        providers.get_supabase_client.cache_clear()


def test_pdf_image_download_preserves_the_complete_image(pdf_image_server):
    image, _, _ = pdf_image_server
    assert providers.download_book_image("job-1/scene-1.png") == image


@pytest.mark.parametrize("phase", ["signing", "headers", "body"])
def test_pdf_image_deadline_closes_slow_connections(pdf_image_server, monkeypatch, phase):
    import app.config as config

    _, slow_phase, disconnected = pdf_image_server
    slow_phase[0] = phase
    monkeypatch.setattr(config, "PDF_IMAGE_FETCH_TIMEOUT_SECONDS", 1.0)
    started = time.monotonic()
    with pytest.raises((TimeoutError, ValueError)):
        providers.download_book_image("job-1/scene-1.png")
    elapsed = time.monotonic() - started
    assert elapsed < 2.0, f"image fetch exceeded its 1-second deadline: {elapsed:.2f}s"
    assert disconnected.wait(1.0), "timed-out request left its connection open"


# --- judge-selector 05: the identity call routed by the book's judge choice ---

_QWEN_URL = "http://qwen-judge.test:8000/v1"
_QWEN_KEY = "qwen-test-key-never-logged"


@pytest.fixture
def qwen_server(monkeypatch):
    monkeypatch.setattr(providers.settings, "qwen_judge_base_url", _QWEN_URL)
    monkeypatch.setattr(providers.settings, "qwen_judge_api_key", _QWEN_KEY)


@pytest.mark.parametrize(
    ("choice", "model"),
    [("qwen_finetuned", "seed2_checkpoint140"), ("qwen_base", "Qwen/Qwen3.5-9B")],
)
def test_a_qwen_choice_posts_to_the_qwen_server_once_with_no_provider_body(qwen_server, choice, model):
    """AC-12, AC-13, SH-03, OD-03: vLLM rejects OpenRouter's `provider` field, and a dead server
    must cost one bounded attempt, not `MAX_RETRIES` of them."""
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Verdict(differences_observed="none", same_character=True))
        providers.judge("compare", ["data:ref", "data:scene"], _Verdict, choice=choice)

    client_kwargs = dict(mock_openai.call_args.kwargs)
    timeout = client_kwargs.pop("timeout")
    assert client_kwargs == {
        "base_url": "http://qwen-judge.test:8000/v1",
        "api_key": "qwen-test-key-never-logged",
        "max_retries": 0,
    }
    # §4: a blackholed host must fail its connect in 5 s, not 90, so a fallback-heavy book
    # stays inside JOB_TIMEOUT_SECONDS. Read/write/pool keep the 90 s answer budget.
    assert isinstance(timeout, httpx.Timeout)
    assert (timeout.connect, timeout.read, timeout.write, timeout.pool) == (5, 90, 90, 90)
    kwargs = parse.call_args.kwargs
    assert kwargs["model"] == model
    assert kwargs["response_format"] is _Verdict
    assert "provider" not in kwargs["extra_body"]


def test_qwen_model_ids_are_env_overridable_settings_read_at_call_time(qwen_server, monkeypatch):
    """AGENTS.md: model ids are Settings fields. An override after import reaches the request."""
    monkeypatch.setattr(providers.settings, "qwen_finetuned_model", "seed3_checkpoint200")
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.return_value = _fake_completion(_Verdict(differences_observed="none", same_character=True))
        providers.judge("compare", ["data:ref"], _Verdict, choice="qwen_finetuned")

    assert parse.call_args.kwargs["model"] == "seed3_checkpoint200"


def test_the_gemma_choice_sends_todays_openrouter_request(monkeypatch):
    """AC-14: byte-identical to a call that names no choice, pinned to literals."""
    monkeypatch.setattr(providers.settings, "vlm_judge_model", "google/gemma-3-27b-it")
    monkeypatch.setattr(providers.settings, "judge_base_url", "https://openrouter.ai/api/v1")
    monkeypatch.setattr(providers.settings, "judge_api_key", None)
    monkeypatch.setattr(providers.settings, "openrouter_api_key", "or-test-key")
    calls = []
    for kwargs in ({"choice": "gemma"}, {}):
        with patch("providers.OpenAI") as mock_openai:
            parse = mock_openai.return_value.chat.completions.parse
            parse.return_value = _fake_completion(_Caption(caption="hi"))
            providers.judge("compare", ["data:ref"], _Caption, **kwargs)
        calls.append((mock_openai.call_args.kwargs, parse.call_args.kwargs))

    (client_kwargs, parse_kwargs), today = calls
    assert (client_kwargs, parse_kwargs) == today
    assert client_kwargs == {
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "or-test-key",
        "timeout": 60.0,
        "max_retries": 2,
    }
    assert parse_kwargs["model"] == "google/gemma-3-27b-it"
    assert parse_kwargs["extra_body"] == {
        "provider": {"require_parameters": True, "only": ["nebius", "parasail"]}
    }


def test_a_qwen_answer_that_breaks_the_schema_is_not_re_asked(qwen_server):
    """SH-04: unparseable Qwen output is a failed call, answered by Gemma in the pipeline.
    Re-asking Qwen here would double a slow server's cost before the fallback starts."""
    with patch("providers.OpenAI") as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.side_effect = [_schema_violation(), _fake_completion(_Caption(caption="hi"))]
        with pytest.raises(ValueError):
            providers.judge("compare", ["data:ref"], _Caption, choice="qwen_finetuned")

    assert parse.call_count == 1


def test_the_qwen_call_is_bounded_by_its_own_timeout_not_the_shared_one(qwen_server, monkeypatch):
    """OD-03: `_bounded` is the only total-duration bound, so the Qwen timeout must be the bound
    `_bounded` applies. A shorter CALL_TIMEOUT_SECONDS must not cut a slow Qwen answer short,
    and the longer default must not let a hung Qwen call outlive its own timeout."""
    import app.config as config

    def answers_after(seconds):
        def parse(**kwargs):
            time.sleep(seconds)
            return _fake_completion(_Caption(caption="hi"))
        return parse

    monkeypatch.setattr(config, "QWEN_JUDGE_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(providers, "CALL_TIMEOUT_SECONDS", 0.1)
    with patch("providers.OpenAI") as mock_openai:
        mock_openai.return_value.chat.completions.parse = answers_after(0.3)
        assert providers.judge("compare", ["data:ref"], _Caption, choice="qwen_base").caption == "hi"

    monkeypatch.setattr(config, "QWEN_JUDGE_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(providers, "CALL_TIMEOUT_SECONDS", 120.0)
    release = threading.Event()
    with patch("providers.OpenAI") as mock_openai:
        mock_openai.return_value.chat.completions.parse = _blocking_parse(release)
        started = time.monotonic()
        try:
            with pytest.raises(TimeoutError, match="seed2_checkpoint140"):
                providers.judge("compare", ["data:ref"], _Caption, choice="qwen_finetuned")
            elapsed = time.monotonic() - started
        finally:
            release.set()
    assert elapsed < 5, f"Qwen call was not abandoned at its own timeout: {elapsed:.1f}s"


def test_a_qwen_choice_with_no_server_configured_raises_without_a_request(monkeypatch):
    """The OpenAI SDK reads a `None` base URL as "use api.openai.com"; the images must never go there."""
    monkeypatch.setattr(providers.settings, "qwen_judge_base_url", None)
    with patch("providers.OpenAI") as mock_openai:
        with pytest.raises(RuntimeError, match="qwen_judge_base_url"):
            providers.judge("compare", ["data:ref"], _Caption, choice="qwen_finetuned")

    mock_openai.assert_not_called()


def test_a_failed_qwen_request_logs_neither_its_key_nor_its_host(qwen_server, caplog):
    """AC-22 and ticket 05: the real SDK over a fake network, so httpx's own request log runs."""
    requests = []
    real_openai = providers.OpenAI

    def handler(request):
        requests.append(request)
        return httpx.Response(500, json={"error": "boom"})

    def client(**kwargs):
        return real_openai(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    with patch("providers.OpenAI", side_effect=client), caplog.at_level(logging.DEBUG):
        with pytest.raises(Exception):
            providers.judge("compare", ["data:ref"], _Caption, choice="qwen_finetuned")

    assert len(requests) == 1
    assert requests[0].headers["authorization"] == "Bearer qwen-test-key-never-logged"
    assert "qwen-test-key-never-logged" not in caplog.text
    info_and_up = "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.INFO)
    assert "qwen-judge.test" not in info_and_up


# --- provider_call timing lines (run-timing spec US-02) ---------------------------------------


def _provider_call_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "providers" and r.getMessage().startswith("provider_call")
    ]


def _ok_text_call():
    return patch("providers.OpenAI")


def test_provider_call_logs_one_line_per_text_call_with_the_job_id(caplog):
    caplog.set_level(logging.INFO, logger="providers")
    with _ok_text_call() as mock_openai:
        mock_openai.return_value.chat.completions.parse.return_value = _fake_completion(
            _Caption(caption="hi")
        )
        with providers.job_scope("job-1"):
            providers.structured_text("prompt", _Caption)

    (line,) = _provider_call_lines(caplog)
    assert "job_id=job-1" in line
    assert "kind=text" in line
    assert "outcome=completed" in line
    assert "retries=0" in line
    assert float(re.search(r"seconds=(\S+)", line).group(1)) >= 0


@pytest.mark.parametrize(
    "error, outcome",
    [(TimeoutError("x"), "timed_out"), (RuntimeError("boom"), "failed")],
)
def test_provider_call_records_the_outcome_and_leaves_the_exception_alone(caplog, error, outcome):
    caplog.set_level(logging.INFO, logger="providers")
    expected = "did not answer within" if isinstance(error, TimeoutError) else "boom"
    with _ok_text_call() as mock_openai:
        mock_openai.return_value.chat.completions.parse.side_effect = error
        with pytest.raises(type(error), match=expected):
            providers.structured_text("prompt", _Caption)

    (line,) = _provider_call_lines(caplog)
    assert f"outcome={outcome}" in line


def test_provider_call_line_carries_no_story_text(caplog):
    caplog.set_level(logging.INFO, logger="providers")
    with _ok_text_call() as mock_openai:
        mock_openai.return_value.chat.completions.parse.return_value = _fake_completion(
            _Caption(caption="hi")
        )
        providers.structured_text("Maya walks her dog Biscuit to the park.", _Caption)

    (line,) = _provider_call_lines(caplog)
    assert not any(word in line for word in ("Maya", "Biscuit", "park"))


def test_provider_call_logs_one_moderation_line_not_one_for_the_inner_judge(caplog):
    caplog.set_level(logging.INFO, logger="providers")
    with _ok_text_call() as mock_openai:
        mock_openai.return_value.chat.completions.parse.return_value = _fake_completion(
            providers._ImageSafetyVerdict(safety_reasoning="ok", is_safe=True),
            content='{"safety_reasoning":"ok","is_safe":true}',
        )
        assert providers.classify_image_primary("data:image/png;base64,AAAA") is True

    (line,) = _provider_call_lines(caplog)
    assert "kind=image_moderation_primary" in line


def test_provider_call_counts_the_schema_re_ask_as_a_retry(caplog):
    caplog.set_level(logging.INFO, logger="providers")
    with _ok_text_call() as mock_openai:
        parse = mock_openai.return_value.chat.completions.parse
        parse.side_effect = [_schema_violation(), _fake_completion(_Caption(caption="hi"))]
        providers.structured_text("prompt", _Caption)

    (line,) = _provider_call_lines(caplog)
    assert "retries=1" in line


def _fal_that_reports(*statuses, images=({"url": "https://fal.example/x.png"},)):
    fal = MagicMock()

    def subscribe(endpoint, **kwargs):
        for status in statuses:
            kwargs["on_queue_update"](status)
        return {"images": list(images)}

    fal.subscribe.side_effect = subscribe
    return fal


def test_provider_call_logs_fal_queue_and_inference_seconds(caplog):
    caplog.set_level(logging.INFO, logger="providers")
    fal = _fal_that_reports(
        fal_client.InProgress(logs=None),
        fal_client.Completed(logs=None, metrics={"inference_time": 3.25}),
    )
    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png")):
        providers.text_to_image("a fox")

    (line,) = _provider_call_lines(caplog)
    assert "kind=image_draw" in line
    assert "fal_inference_s=3.250" in line
    assert re.search(r"fal_queue_s=\d\S*", line)
    assert "outcome=completed" in line


def test_provider_call_leaves_fal_times_empty_when_fal_reports_nothing(caplog):
    caplog.set_level(logging.INFO, logger="providers")
    fal = _fal_that_reports()
    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png")):
        assert providers.text_to_image("a fox") == b"png"

    (line,) = _provider_call_lines(caplog)
    assert line.endswith("fal_queue_s= fal_inference_s=")


def test_provider_call_fal_times_describe_the_draw_that_was_kept(caplog):
    """A content-flag re-ask draws again: the line's fal times must come from that last draw, not
    mix the rejected draw's queue time with the kept draw's inference time."""
    caplog.set_level(logging.INFO, logger="providers")
    answers = iter([
        ([fal_client.InProgress(logs=None), fal_client.Completed(logs=None, metrics={"inference_time": 9.0})],
         {"images": [{"url": "https://fal.example/black.png"}], "has_nsfw_concepts": [True]}),
        ([], {"images": [{"url": "https://fal.example/x.png"}], "has_nsfw_concepts": [False]}),
    ])

    def subscribe(endpoint, **kwargs):
        statuses, result = next(answers)
        for status in statuses:
            kwargs["on_queue_update"](status)
        return result

    fal = MagicMock()
    fal.subscribe.side_effect = subscribe
    with patch("providers._fal", return_value=fal), \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png")):
        providers.text_to_image("a see-through sprite")

    (line,) = _provider_call_lines(caplog)
    assert "retries=1" in line
    assert line.endswith("fal_queue_s= fal_inference_s=")


def test_provider_call_logging_failure_never_changes_the_result():
    broken = MagicMock()
    broken.info.side_effect = RuntimeError("log sink down")
    with _ok_text_call() as mock_openai, patch("providers._log", broken):
        mock_openai.return_value.chat.completions.parse.return_value = _fake_completion(
            _Caption(caption="hi")
        )
        result = providers.structured_text("prompt", _Caption)

    assert result == _Caption(caption="hi")


# --- client reuse within a job (run-timing spec AC-14) -----------------------------------------


def _answering_openai(mock_openai):
    completions = mock_openai.return_value.chat.completions
    completions.parse.return_value = _fake_completion(_Caption(caption="hi"))
    completions.create.return_value.choices = [MagicMock(message=MagicMock(content="safe"))]


def test_reuse_one_model_client_per_setting_inside_a_job():
    with patch("providers.OpenAI") as mock_openai:
        _answering_openai(mock_openai)
        with providers.job_scope("job-1"):
            providers.structured_text("prompt", _Caption)
            providers.structured_text("prompt", _Caption)
            providers.classify_text_primary("A dog runs.")

    built = [(c.kwargs["timeout"], c.kwargs["max_retries"]) for c in mock_openai.call_args_list]
    assert sorted(built) == [(30.0, providers.MAX_RETRIES), (60.0, providers.MAX_RETRIES)]


def test_reuse_one_image_client_inside_a_job():
    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.test/a.png"}]}
    with patch("providers.fal_client.SyncClient", return_value=fal) as sync_client, \
         patch("providers.httpx.get", return_value=MagicMock(content=b"png-bytes")):
        with providers.job_scope("job-1"):
            providers.text_to_image("a dog")
            providers.text_to_image("a cat")

    assert sync_client.call_count == 1
    assert fal.subscribe.call_count == 2


def test_reuse_nothing_outside_a_job():
    with patch("providers.OpenAI") as mock_openai:
        _answering_openai(mock_openai)
        providers.structured_text("prompt", _Caption)
        providers.structured_text("prompt", _Caption)

    assert mock_openai.call_count == 2


def test_a_draw_limit_holds_when_two_threads_draw_at_once():
    """AC-18: a sink that checks the limit and then counts (as the corpus sink does) must never let
    two concurrent draws through a limit of one."""
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    class OverLimit(Exception):
        pass

    counted = [0]

    def sink(event):
        if event == "attempted":
            if counted[0] >= 1:
                raise OverLimit()
            time.sleep(0.05)
            counted[0] += 1

    fal = MagicMock()
    fal.subscribe.return_value = {"images": [{"url": "https://fal.test/a.png"}]}
    token = providers._fal_event_sink.set(sink)
    try:
        with patch("providers._fal", return_value=fal), \
             patch("providers.httpx.get", return_value=MagicMock(content=b"png-bytes")), \
             ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(copy_context().run, providers.text_to_image, "a dog") for _ in range(2)]
            outcomes = [type(f.exception()) for f in futures]
    finally:
        providers._fal_event_sink.reset(token)

    assert fal.subscribe.call_count == 1
    assert sorted(o.__name__ for o in outcomes) == ["NoneType", "OverLimit"]

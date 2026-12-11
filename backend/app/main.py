import logging
import uuid
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator

from app.config import (
    DEFAULT_JUDGE_CHOICE, JUDGE_CHOICES, MAX_PENCIL_CHARS, MAX_TITLE_CHARS, MIN_STORY_WORDS,
    SELECTABLE_STYLE_PRESET_IDS, judge_options, settings,
)
from app.moderation_policy import TEACHER_MODERATION_POLICY_VERSION
from app.length import clamp_story, word_count
from app.db import get_supabase_client
from app.queue import get_queue
from app.auth import get_current_user, teacher_router
from app.research import research_router
from app.pdf_export import pdf_router
from app.onboarding import onboarding_router
from app.teacher_agreement import teacher_agreement_router
from app.moderation_hold import hold_router, insert_review_job
from app.page_pencil import page_pencil_router
import app.classrooms  # noqa: F401 — registers routes on teacher_router as side-effect
import app.review  # noqa: F401 — registers routes on teacher_router as side-effect
import app.review_notes  # noqa: F401 — registers routes on teacher_router as side-effect
from app.review_notes import child_notes_router
from app.avatar import AvatarRequest, patch_avatar
from providers import check_text
import providers

_log = logging.getLogger(__name__)


app = FastAPI()

# RQ's hard deadline, armed by `run_worker._HardDeathPenalty` and shared by BOTH entrypoints — a
# resume re-enters the graph at `reveal`, which sits ahead of every scene node, so it must draw the
# whole book inside one window exactly like a fresh run does.
#
# Raised from 900s after prod job 37b21dc2 (2026-08-13) died 11s into scene 7's second attempt —
# one judge call short of `_finish`. Its neighbours completed at 4 and 7 regens, so 900s was not
# wrong, just thin: a retry-heavy 7-scene book crosses it and a calm one does not.
#
# ponytail: more clock, not a smarter budget. If 1800s also proves thin the answer is capping total
# regens, not another bump — the deadline cannot tell a slow book from a runaway one.
JOB_TIMEOUT_SECONDS = 1800

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_methods=["POST", "GET", "PATCH", "PUT", "DELETE"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


@app.exception_handler(RequestValidationError)
async def _validation_error_without_request_values(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """FastAPI's default 422 body carries `input` — the rejected value verbatim.

    For `/storybooks` that value is an unchecked title or story, and a 422 body ends up in logs
    and traces (CC-5, story-titles §4: "Do not log request values in
    validation errors"). The field location and message are what a client needs to show a
    field error; the value it just sent is not.
    """
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {"type": error["type"], "loc": error["loc"], "msg": error["msg"]}
                for error in exc.errors()
            ]
        },
    )

app.include_router(teacher_router)
app.include_router(research_router)
app.include_router(pdf_router)
app.include_router(onboarding_router)
app.include_router(teacher_agreement_router)
app.include_router(hold_router)
app.include_router(page_pencil_router)
app.include_router(child_notes_router)


class CreateStorybookRequest(BaseModel):
    text: str
    title: str
    style_preset_id: str | None = None
    # judge-selector SH-01: a choice id, never a model id. None (old client) stores the default.
    judge_choice: str | None = None
    # Set only on a resubmission after a 409 asked the child to confirm a redacted title.
    title_ack: str | None = None

    @field_validator("text")
    @classmethod
    def validate_min_length(cls, v: str) -> str:
        if word_count(v) < MIN_STORY_WORDS:
            raise ValueError(f"Story text must be at least {MIN_STORY_WORDS} words")
        return v

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        # Reject before trimming: an embedded newline is invalid regardless of outer whitespace.
        if "\n" in v or "\r" in v:
            raise ValueError("Title must be a single line")
        trimmed = v.strip()
        if len(trimmed) < 1:
            raise ValueError("Give your story a title.")
        if len(trimmed) > MAX_TITLE_CHARS:
            raise ValueError(f"Keep your title to {MAX_TITLE_CHARS} characters.")
        return trimmed

    @field_validator("style_preset_id")
    @classmethod
    def validate_style_preset(cls, v: str | None) -> str | None:
        if v == "pixel" and settings.enable_pixel_style:
            return v
        if v is not None and v not in SELECTABLE_STYLE_PRESET_IDS:
            raise ValueError(f"Unknown style_preset_id: {v!r}")
        return v

    @field_validator("judge_choice")
    @classmethod
    def validate_judge_choice(cls, v: str | None) -> str | None:
        if v is not None and v not in JUDGE_CHOICES:
            raise ValueError(f"Unknown judge_choice: {v!r}")
        return v


class CreateStorybookResponse(BaseModel):
    job_id: str


class ConfirmRequest(BaseModel):
    action: Literal["confirm", "try_again", "choose_version", "pencil", "pencil_choice"]
    char_id: str | None = None
    attribute: str | None = None
    # choose_version (ADR-082 Decision 1): `source` is the picture the child chose from (SH-08).
    version_id: str | None = None
    source: str | None = None
    # pencil (ADR-082 Decision 2): the child's change, raw until the hold path redacts it.
    text: str | None = None
    choice: Literal["kept", "old"] | None = None

    @field_validator("text")
    @classmethod
    def validate_pencil_text(cls, v: str | None) -> str | None:
        if v is None:
            return v
        trimmed = v.strip()
        if not trimmed or len(trimmed) > MAX_PENCIL_CHARS:
            raise ValueError(f"Write between 1 and {MAX_PENCIL_CHARS} characters.")
        return trimmed


class ConfirmResponse(BaseModel):
    status: str


@app.patch("/me/avatar")
def update_avatar(payload: AvatarRequest, user=Depends(get_current_user)) -> dict:
    return patch_avatar(payload, user)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


def _qwen_unavailable_reason() -> str | None:
    """SH-05: one answer for both Qwen choices. None means available."""
    if not settings.qwen_judge_base_url:
        return "not_configured"
    try:
        listed = providers.qwen_judge_models()
    except Exception as exc:
        # The exception text can carry the server URL (AC-22), so only its type is logged.
        _log.warning("qwen judge availability check failed: %s", type(exc).__name__)
        return "unreachable"
    if not {settings.qwen_base_model, settings.qwen_finetuned_model} <= listed:
        return "model_missing"
    return None


@app.get("/judges")
def list_judges(user=Depends(get_current_user)) -> list[dict]:
    """US-04: the three SH-01 options for the write screen. Gemma is always available."""
    qwen_reason = _qwen_unavailable_reason()
    return [
        {
            "id": choice,
            "label": option["label"],
            "available": choice == DEFAULT_JUDGE_CHOICE or qwen_reason is None,
            "reason": None if choice == DEFAULT_JUDGE_CHOICE else qwen_reason,
        }
        for choice, option in judge_options().items()
    ]


@app.post("/storybooks", response_model=CreateStorybookResponse)
def create_storybook(
    payload: CreateStorybookRequest, user=Depends(get_current_user)
) -> CreateStorybookResponse:
    # Authorization before moderation: `check_text` is two classifier calls plus Presidio, and
    # billing them for a caller who is about to get a 403 is paid work for a rejected request.
    supabase = get_supabase_client()
    profile_rows = (
        supabase.table("profiles").select("classroom_id").eq("id", user.id).execute().data
    )
    if not profile_rows or profile_rows[0]["classroom_id"] is None:
        raise HTTPException(403, "only students can submit stories")
    classroom_id = profile_rows[0]["classroom_id"]

    # Snapshot once. A later switch-off cannot downgrade an accepted submission.
    review_mode = settings.enable_teacher_moderation_review
    magic_pencil = settings.enable_magic_pencil
    text, truncated = clamp_story(payload.text)
    title = payload.title
    if review_mode:
        try:
            title = providers.redact_pii(title)
            text = providers.redact_pii(text)
        except Exception:
            raise HTTPException(503, "privacy_processing_unavailable") from None

    # ADR-059: checked synchronously, before any write, and never via input_gate/StoryMemory —
    # the title is job metadata, not pipeline input.
    title_evidence = []
    if review_mode:
        try:
            title_safe, title_categories, checked_title = check_text(title, evidence=title_evidence)
        except Exception:
            raise HTTPException(503, "moderation_unavailable") from None
        if "moderation_error" in title_categories:
            raise HTTPException(503, "moderation_unavailable")
    else:
        title_safe, _, checked_title = check_text(title)
    if not title_safe and not review_mode:
        raise HTTPException(422, "that title isn't allowed")
    if len(checked_title) < 1 or len(checked_title) > MAX_TITLE_CHARS:
        raise HTTPException(422, "give your story a different title")
    if checked_title != payload.title and payload.title_ack != checked_title:
        # Redaction changed the title and the child hasn't confirmed this exact string yet
        # (ADR-059 Decision 4) — nothing written, no silent post-submit rename.
        raise HTTPException(409, {"checked_title": checked_title})

    job_id = str(uuid.uuid4())
    before = word_count(payload.text)
    if truncated:
        # CC-5: log counts only, never the text (ADR-025 D5).
        _log.info("story truncated: %d words → %d words", before, word_count(text))
    job_values = {
            "id": job_id,
            "status": "queued",
            "current_stage": "queued",
            "input_text": text,
            "title": checked_title,
            "truncated": truncated,
            "style_preset_id": payload.style_preset_id or "gouache",
            "judge_choice": payload.judge_choice or DEFAULT_JUDGE_CHOICE,
            "profile_id": user.id,
            "classroom_id": classroom_id,
            **({
                "moderation_mode": "teacher_review_v1",
                "moderation_settings_snapshot": {
                    "policy_version": TEACHER_MODERATION_POLICY_VERSION,
                    "magic_pencil": magic_pencil,
                },
            } if review_mode else {}),
        }
    if review_mode:
        try:
            insert_review_job(job_values, title_evidence=title_evidence if not title_safe else None)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "moderation_storage_unavailable") from None
    else:
        supabase.table("jobs").insert(job_values).execute()
    if review_mode and not title_safe:
        return CreateStorybookResponse(job_id=job_id)
    queue = get_queue()
    try:
        entry = "worker.run_job.run_review_storybook_job" if review_mode else "worker.run_job.run_storybook_job"
        queue.enqueue(entry, job_id, job_timeout=JOB_TIMEOUT_SECONDS,
                      **({"expected_epoch": 0} if review_mode else {}))
    except Exception:
        # The row is already 'queued'; a Redis outage here would strand the book with no worker
        # coming and no job_id ever returned to retry against. Undo the one write — nothing else
        # ran, and the child has not seen this book. Same compensation as confirm_job below.
        if review_mode:
            from app.moderation_hold import connect
            with connect() as conn:
                conn.execute("delete from jobs where id=%s and status='queued'", (job_id,))
        else:
            supabase.table("jobs").delete().eq("id", job_id).execute()
        raise HTTPException(503, "could not start — try again")
    return CreateStorybookResponse(job_id=job_id)


@app.post("/jobs/{job_id}/confirm", response_model=ConfirmResponse)
def confirm_job(
    job_id: str, payload: ConfirmRequest, user=Depends(get_current_user)
) -> ConfirmResponse:
    supabase = get_supabase_client()

    rows = (
        supabase.table("jobs")
        .select("reveal, status, profile_id, moderation_mode, generation_epoch, worker_finished_at")
        .eq("id", job_id)
        .execute()
        .data
    )
    if not rows:
        raise HTTPException(404, "job not found")
    row = rows[0]

    if row["profile_id"] != user.id:
        raise HTTPException(403, "forbidden")

    if row.get("moderation_mode") == "teacher_review_v1":
        from app.moderation_hold import confirm_review_job
        # Each action carries only its own fields, so the other resume payloads keep their shape.
        keep = {"choose_version": {"version_id", "source"}, "pencil": {"text", "source"},
                "pencil_choice": {"choice", "source"}}.get(payload.action, set())
        resume = payload.model_dump(exclude={"version_id", "source", "text", "choice"} - keep)
        return ConfirmResponse(status=confirm_review_job(job_id, resume, str(user.id)))

    if payload.action in ("choose_version", "pencil", "pencil_choice"):
        raise HTTPException(422, "choice_unavailable")  # SH-01: baseline jobs have no versions
    if payload.action == "try_again":
        characters = row["reveal"].get("characters", [])
        character = next((c for c in characters if c["char_id"] == payload.char_id), None)
        if character is None or payload.attribute not in character["chips"]:
            raise HTTPException(422, "char_id or attribute not offered on this job's current reveal")

    cas = (
        supabase.table("jobs")
        .update({"status": "queued", "worker_finished_at": None})
        .eq("id", job_id)
        .eq("status", "awaiting_confirm")
        .execute()
    )
    if not cas.data:
        # Zero rows affected: already resumed, never paused, or swept. A double-tapping child
        # must not see an error (spec §4.9) — report the current status, enqueue nothing.
        return ConfirmResponse(status=row["status"])

    queue = get_queue()
    try:
        queue.enqueue("worker.run_job.resume_storybook_job", job_id, payload.model_dump(exclude={"version_id", "source", "text", "choice"}), job_timeout=JOB_TIMEOUT_SECONDS)
    except Exception:
        # The CAS already flipped status to 'queued'; a Redis outage here would strand the book
        # with no worker coming and no way to re-confirm. Roll it back — nothing else ran.
        from datetime import datetime, timezone
        supabase.table("jobs").update({"status": "awaiting_confirm", "worker_finished_at": datetime.now(timezone.utc).isoformat()}).eq("id", job_id).execute()
        raise HTTPException(503, "could not resume — try again")

    return ConfirmResponse(status="queued")

"""The node every other image in the book depends on (spec `docs/specs/character-bible.md`).

Draws one canonical reference per principal character, judges it against the
`CharacterDescription` it came from, re-rolls up to 3 times, and persists the accepted path
plus its verdict. ADR-028 falsified ADR-007's assumption that a reference is correct *because*
it was generated from the description; this node is the gate that makes that failure visible.

It does NOT fix the rate — 3 draws still ship an off-spec reference often, now with the verdict
persisted instead of silently.

ADR-056 narrows what used to be written here. This file used to claim the fix for the rate is
swapping `fal_image_model` (ADR-001's named seam). That is FALSE as a blanket claim and was
measured: on a stated "three eyes" the current model hits 3/6, on a stated "six legs" it hits
0/6. The swap survives only for a count far off the subject's canonical body plan, and no
candidate model has been tested. `fal_image_model` is a pinned freeze key — a swap needs its own
ADR and its own measurement. Do not re-propose it from this docstring alone.

ADR-028's "roughly 42%" is deliberately not quoted here any more: it was measured against a gate
that accepted whatever the judge's boolean said, and prod job b9506307 showed that boolean going
TRUE on a verdict whose own prose read "This is a contradiction". Every draw the old gate passed
is unmeasured, so 42% is a floor, not an estimate. ADR-034 re-derives acceptance from a list; the
series restarts at JUDGE_PROMPT_VERSION 3.
"""
import base64
import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from app.config import check_image_budget, settings
from app.db import get_supabase_client
from contracts.story_memory import (
    Character, CharacterDescription, PencilUse, RefVerdict, ReferenceChoice, ReferenceVersion, StoryMemory,
)
from pipeline.prompt_optimizer import filtered_description
from pipeline.reveal import MAX_RETRY_TAPS, has_versions
from providers import edit_image, get_signed_url, is_fal_content_flag, judge, remember_image, text_to_image

log = logging.getLogger(__name__)

MAX_DRAWS = 3   # ADR-028. Not ADR-010's 1: a bad scene is one page, a bad reference is every page.

BUCKET = "storybook-images"

# Reason-then-score (ADR-004) applies to EVERY judge call. `RefVerdict` already declares
# `differences_observed` before `matches_description`, and `providers._assert_field_order`
# enforces the ordering on the wire — this prompt only has to ask in the same order.
#
# v3 (ADR-034): the acceptance question is asked as a LIST, not as a boolean. v2 asked for prose
# and then for a verdict, and prod job b9506307 answered "This is a contradiction" followed by
# matches_description=true — ordering made the model reason first, it did not make the score
# follow the reasoning. The prompt below therefore asks for one list entry per contradicted
# attribute and the code derives acceptance from the list's length. The boolean is still asked
# for, and still recorded, purely so the disagreement rate stays measurable.
#
# The question is CONTRADICTION, not difference. Asking for "every difference" made a thin
# description unpassable: prod job 4cb31620 (2026-08-11) rendered c0 as "the narrator - girl;
# the protagonist", and the judge failed all 3 draws because the image showed hair and clothing
# the description never mentioned. Absence is not a defect — a text-to-image model must draw
# *some* hair, so unlisted details are unavoidable and would fail every draw at every draw
# count. ADR-028 targets off-spec on a *stated* feature; spec §4's "species-only" row is
# amended to match (it predicted near-vacuously TRUE and got the opposite).
#
# BUMP THIS whenever the wording above changes what a FALSE verdict means. It is persisted as
# `Character.ref_verdict_prompt_version`, and it is the only thing that makes the ADR-028 hit
# rate comparable across prompt revisions — v1 measured the judge's tolerance for sparse
# descriptions, v2 measures the generator. Unversioned, the 2026-08-11 change silently
# invalidated every verdict before it and the series had to restart.
# 4 (lettering-suppression §4.1): adds the text question. v3 verdicts carry no `text_free` signal
# at all — they default True — so the lettering rate is only measurable from v4 forward.
# 5 (visual-continuity §4.9): makes the walk explicit. Job 3cc05c4b's judge wrote that the
# 6 (canonical-character-consistency §4.2): removes character names from the fresh
# canonical-reference draw and judge subject projections. Assessed subject changed, so the
# series must be segmented even though the acceptance predicate did not.
# 7 (2026-09-02): v5's walk is rephrased because its wording stalled the judge. "Take the stated
#   attributes one at a time and check each one against the image; do not skip any" timed out
#   `gemma-3-27b-it` past `providers.CALL_TIMEOUT_SECONDS` on 7 of 7 calls; the identical prompt
#   with only that sentence removed answered 9 of 9 in under 10s. Length was controlled (1045 vs
#   1053 chars), and the image, schema and pinned provider were the same, so it is the phrasing,
#   not the length or the route. ADR-051 pinned the provider expecting `unchecked_references` to
#   reach 0; it stayed at 2 in `corpus-smoke-e` because BOTH references died here instead.
#   visual-continuity §4.9 still requires the per-attribute walk and still gets it; "Consider
#   every stated attribute" also cleared, so it is the enumerate-everything framing that costs
#   the call, not exhaustiveness. The acceptance predicate is untouched (ADR-034), but the
#   assessed prompt changed, so the series segments. NOT a correctness fix: no variant named the
#   yellow beak or the red comb, and `matches_description` still flips on identical calls --
#   that is ADR-018's problem, measured on one image and one description only.
JUDGE_PROMPT_VERSION = 7

JUDGE_PROMPT = """\
This image is meant to be a character reference drawn from the description below.

Description: {subject}

The description lists only what the story stated. The image will necessarily show details it \
does not mention — hair, clothing, background — and those are NOT differences.

Check each stated attribute against the image. \
First describe any way the image CONTRADICTS a stated attribute. Then list the contradictions: \
one entry for each stated attribute the image contradicts, naming the attribute and what the \
image shows instead. Everything you described as contradicted must appear in that list. If the \
image contradicts nothing that was stated, leave that list empty. \
Then say whether the image matches the description, list which of the described attributes \
are actually present in the image, and finally say whether the picture is free of any text — any \
letters, numbers or writing anywhere in it, including on signs, doors, books and clothing."""

# `analyze` now asks for concrete visual details, but legacy checkpoints or a model miss can still
# arrive with nothing drawable — prod job 4cb31620 (2026-08-11) drew c0 from "the narrator - girl;
# the protagonist". Every page inherits that reference, so the generator gets a neutral floor.
#
# Deliberately vague: it must not assert anything the story could contradict. Keyed on the
# three drawable appearance axes, not on how many fields are populated — species names physical
# kind and notes are narrative metadata; c0 had both while specifying nothing else to draw.
THIN_DESCRIPTION_FILLER = ", a friendly children's picture-book character"

# Two clauses here exist to stop the generator anthropomorphising a non-human subject. Prod job
# 4cb31620 (2026-08-11) drew c1 — "the star" — as a smiling mascot with arms and legs; the judge
# caught it, so it is a TRUE negative and not a judging bug.
#
# 1. The pose ask used to read "full-body ... standing". That is a human anatomy instruction, and
#    a model told to draw a star standing has to invent legs to comply — we authored half of that
#    failure. "shown in full" asks for the same framing without asserting a body.
# 2. The explicit guard below. Deliberately UNCONDITIONAL rather than branching on species:
#    deciding that "star" and "jeepney" are non-humanoid while "girl" is not needs a word list
#    that is wrong the first time a child writes something not on it, and the clause is a no-op
#    for a person anyway. Unlike THIN_DESCRIPTION_FILLER there is no structural signal to key on.
#
# Draw-prompt only, like the filler — the judge must keep measuring the generator against the
# STORY, not against our instructions to the generator.
# Everything a reference must NOT accrete, on the channel that actually subtracts (`providers.
# NEGATIVE_PROMPT`'s comment: a `no <term>` clause in the positive prompt competes with what
# Qwen-Image is best at and loses). The old prompt tail said "No other characters, no scenery, no
# text, no border" and the 2026-08-13 draws came back with a wall/floor horizon and a cast shadow
# behind both non-human subjects anyway — a half-drawn room, which is how furniture from the
# child's own story ends up standing behind a character who is supposed to be on nothing.
#
# Passed per call rather than folded into NEGATIVE_PROMPT: `text_to_image` is also
# `generate_scene`'s no-reference fallback (`generate_scene.py:57`), and a scene needs the exact
# scenery this suppresses. Terms are generic — "furniture", not "bed" — because the noun is
# whatever the child wrote.
# The framing terms are here for the same reason as the scenery ones. "shown in full" and then
# "drawn in full with nothing cropped" were BOTH measured being ignored for human subjects on
# 2026-08-13 — a "girl" came back cropped at the chest, then at the waist, while the monster and
# the robot came back whole. Portrait bias is strong enough on a human that only the negative
# channel moves it, and a reference cropped at the waist cannot anchor `clothing` — one of the
# four judged axes — for any scene that inherits it.
REFERENCE_NEGATIVE = (
    "background scenery, room, interior, furniture, floor, wall, horizon line, ground, landscape, "
    "cast shadow, second character, other characters, crowd, "
    "close-up, bust shot, head and shoulders, waist-up, cropped at the waist, cropped limbs, "
    "back view, seen from behind, "
    "letterbox, black bars, "
    "model sheet, turnaround, multiple views, colour swatches, name plate, border, frame"
)

# ADR-043: Suppresses human features when drawing non-human characters (robots, animals, objects).
# Kept orthogonal: does not ban clothing, eyes/mouth, or bipedal limbs so clothed animals and
# mechanical robots render correctly.
NON_HUMAN_NEGATIVE = (
    "human, human face, human body, person, human head, human skin, flesh, "
    "child face, boy, girl, human hands, human fingers"
)

# The opening clause describes the PICTURE and never names the document.
REFERENCE_PROMPT_BASE = """\
One character alone, a full shot showing the whole of it, seen from a slight angle rather than \
straight on, centred against a flat empty background of one single colour.

The character is {subject}."""

HUMANOID_CLOTHING_CLAUSE = "Show age-appropriate clothing covering the torso."


def _reference_negative(description: CharacterDescription) -> str:
    return REFERENCE_NEGATIVE if description.is_humanoid else f"{REFERENCE_NEGATIVE}, {NON_HUMAN_NEGATIVE}"


def _visual_axes(description: CharacterDescription) -> list[str]:
    return [
        axis
        for axis in [
            description.species,
            ", ".join(description.colours),
            ", ".join(description.body_features),
            ", ".join(description.clothing),
        ]
        if axis
    ]


def _describe(description: CharacterDescription, name: str, notes: bool = True) -> str:
    """The `CharacterDescription` axes as one line. Shared by the draw prompt and the judge
    prompt so they can never drift into describing different characters.

    `notes=False` excludes free-prose narrative metadata from both the normal draw and judge
    prompts. A role such as "builds and names the robot" is not visual identity and can make the
    canonical portrait draw the robot. Targeted redraws retain their tapped attribute through the
    unconditional `Be sure to include:` clause in `_mint_targeted`.
    """
    description = description.without_placeholders()
    visual_axes = _visual_axes(description)
    populated = [*visual_axes]
    if notes and description.notes:
        populated.append(description.notes)
    return ", ".join(populated) or name


def reference_prompt(description: CharacterDescription, name: str, style_fragment: str) -> str:
    """Pure. ADR-022: the fragment names a medium and its physical artifacts — it never says
    "beautiful", "8k" or "highly detailed".

    The enrichment below is the ONE sanctioned divergence from `_describe`'s shared output, and
    it is one-directional: the draw prompt gets it, the judge prompt never does. If the judge saw
    it, it would become a *stated* attribute and draws would start failing over our filler
    instead of over the story — ADR-028 measures the generator against the STORY.
    """
    description = description.without_placeholders()
    subject = _describe(description, name, notes=False)
    if not (description.colours or description.body_features or description.clothing):
        subject += THIN_DESCRIPTION_FILLER
    parts = [REFERENCE_PROMPT_BASE.format(subject=subject)]
    if description.is_humanoid:
        parts.append(HUMANOID_CLOTHING_CLAUSE)
    parts.append(f"Style: {style_fragment}")
    return "\n\n".join(parts)


def best_draw(verdicts: list[RefVerdict]) -> int:
    """Pure. Best-of when every draw failed: fewest contradictions, then most attributes present,
    ties → earliest (ADR-010, ADR-034).

    `attributes_present` was the sole key until ADR-034 and it is noisy — prod job b9506307 listed
    "glowing" for a flat teal image and "secondary character", which is a `notes` value and not a
    visual attribute at all. It is demoted to a tiebreak behind a count of actual defects rather
    than dropped: between two draws that contradict the description equally, "showed more of what
    was asked for" is still the better of the two signals available.

    `text_free` (lettering-suppression §4.2) sits BEHIND contradictions and AHEAD of
    attributes_present: a draw that contradicts the child's own description is worse than one
    with a sign in it, and `attributes_present` is documented noise (ADR-034).

    `char_bible`'s own rule over `RefVerdict`. UNRELATED to `regeneration-controller`'s
    lexicographic scene rule over `VlmVerdict` — different schema, different question. Do not
    unify them.
    """
    return max(
        range(len(verdicts)),
        key=lambda i: (
            -len(verdicts[i].contradictions),
            verdicts[i].text_free,
            len(verdicts[i].attributes_present),
            -i,
        ),
    )


def _data_uri(image: bytes) -> str:
    """The judge is shown base64, never a signed URL (CC-4). What is PERSISTED is the path.

    ponytail: inline base64. Risk recorded in spec §8 — a 1024^2 PNG is ~1.9 MB encoded and
    `providers._run_fal` hardcodes png. If OpenRouter rejects the body on the first real call,
    the fix is a signed-URL helper in `app/db.py` — a deliberate change, not a hotfix.
    """
    return "data:image/png;base64," + base64.b64encode(image).decode()


def _upload(image: bytes, story_id: str, char_id: str, n: int | str) -> str:
    path = f"{story_id}/ref-{char_id}-{n}.png"
    get_supabase_client().storage.from_(BUCKET).upload(
        path, image, {"content-type": "image/png", "upsert": "true"}
    )
    remember_image(path, image)
    return path


def _judge_reference(
    judge_prompt: str, image: bytes, char_id: str, draw: int
) -> RefVerdict | None:
    """ADR-050 Decision 1. Two attempts at the SAME already-paid image, then `None`.

    The retry draws nothing — `image` is in hand and already billed, and a judge call is a
    text/vision request bounded by `providers.CALL_TIMEOUT_SECONDS`. Abandoning the pipeline's
    highest-leverage gate on one transient stall bought nothing: on 2026-09-02
    `google/gemma-3-27b-it` stalled on BOTH of `syn-001`'s references, `corpus-smoke-b` shipped
    two `ref_verdict: null` references nobody looked at, and every page then inherited a rooster
    with the face its own spec says it does not have.

    ADR-025's asymmetry is untouched: `None` still means accept-unchecked, it is just reached
    less often. Scoped here and NOT to `consistency_check.judge_attempt` — a bad scene is one
    page, a bad reference is every page, the same asymmetry `MAX_DRAWS` already encodes against
    ADR-010's single scene retry.
    """
    image_uri = _data_uri(image)
    for attempt in (1, 2):
        try:
            return judge(judge_prompt, [image_uri], RefVerdict)
        except Exception:
            log.warning(
                "char_bible: %s judge raised on draw %d, attempt %d/2",
                char_id, draw, attempt, exc_info=True,
            )
    return None


def mint_reference(
    description: CharacterDescription,
    name: str,
    style_fragment: str,
    story_id: str,
    char_id: str,
    n: int = 1,
    unchosen: list[tuple[str, RefVerdict]] | None = None,
) -> tuple[str, RefVerdict | None, int]:
    """The node's ONE effect boundary (MASTER_SPEC §6): draw, judge, re-roll, upload.

    Returns `(storage_path, verdict, draws_made)`. The draw count is reported rather than
    inferred because the loop lives in here and the node needs it for CC-3 (invariant 4).

    `n` is the uniqueness suffix on the single monotonic per-book sequence all minting paths
    share (spec §4.4) — NOT a per-character draw count. It defaults to 1 for the initial mint;
    a moderation redraw passes a higher one so the flagged image survives as evidence.

    The loop is node-internal and adds no graph edge and no super-step (ADR-028 Decision 3),
    so ADR-003 and ADR-024 are unamended by it.

    `unchosen` (ADR-082 Decision 1): when a list is passed, every judged draw that is not returned
    is uploaded at `{n}-u{draw}` and appended as `(path, verdict)`. The `u` keeps those paths off
    the shared `n` sequence, so no later tap or redraw can overwrite one. Omitted, one upload as before.
    """
    # ADR-035 surfaces 1 and 2. Prod job b9506307 asked for `star; glowing; tiny` under a fragment
    # ending "no glow": the draw could not satisfy it, and post-ADR-034 the judge can legitimately
    # contradict it on all 3 draws, burning the budget on every job. Unlike the two one-directional
    # divergences in `_describe`, this is filtered for BOTH prompts — the defect is asking at all.
    description = filtered_description(description, style_fragment)
    legacy_name_fallback = not _visual_axes(description)
    if legacy_name_fallback:
        log.info("char_bible: %s legacy_name_fallback=%s", char_id, legacy_name_fallback)
    prompt = reference_prompt(description, name, style_fragment)
    judge_prompt = JUDGE_PROMPT.format(subject=_describe(description, name, notes=False))
    negative_extra = _reference_negative(description)
    candidates: list[tuple[bytes, RefVerdict]] = []
    draws = 0

    for _ in range(MAX_DRAWS):
        # No seed: a fixed one makes every draw identical and the re-roll a no-op (§4).
        # A hard failure raises → job `failed` with an ADR-025 `failure_reason`. No artifact
        # exists, so there is nothing to ship and no node-level retry.
        image = text_to_image(prompt, negative_extra=negative_extra)
        draws += 1
        verdict = _judge_reference(judge_prompt, image, char_id, draws)
        if verdict is None:
            # DIFFERENT policy from text_to_image above, deliberately (§4). The artifact exists
            # and is paid for; only the CHECK failed. `None` stays honest and is distinguishable
            # from a FAILED verdict (a non-empty `contradictions`). Do not "fix" this asymmetry.
            log.warning(
                "char_bible: %s judge failed on draw %d — accepting unchecked, ref_verdict=None",
                char_id, draws,
            )
            _upload_unchosen(candidates, unchosen, story_id, char_id, n)
            return _upload(image, story_id, char_id, n), None, draws

        # CC-5: a wrong character downstream traces back to a specific reference and draw.
        # `matches` is logged beside the list it no longer controls: the two disagreeing is the
        # ADR-034 failure, and this line is where it becomes visible in production.
        log.info(
            "char_bible: %s draw %d/%d contradictions=%s matches=%s attributes=%s text_free=%s",
            char_id, draws, MAX_DRAWS,
            verdict.contradictions, verdict.matches_description, verdict.attributes_present,
            verdict.text_free,
        )
        # lettering-suppression §4.2. ANDed with the ADR-034 list, never folded into it: a
        # contradiction is the wrong character, text is the right character in a marked room.
        if not verdict.contradictions and verdict.text_free:
            log.info("char_bible: %s accepted draw %d", char_id, draws)
            _upload_unchosen(candidates, unchosen, story_id, char_id, n)
            return _upload(image, story_id, char_id, n), verdict, draws
        candidates.append((image, verdict))

    winner = best_draw([v for _, v in candidates])
    log.warning(
        "char_bible: %s all %d draws failed — best-of picked draw %d, FAILING verdict persisted",
        char_id, draws, winner + 1,
    )
    image, verdict = candidates[winner]
    _upload_unchosen(candidates, unchosen, story_id, char_id, n, skip=winner)
    return _upload(image, story_id, char_id, n), verdict, draws


def _upload_unchosen(candidates: list, unchosen: list | None, story_id: str, char_id: str, n: int,
                     skip: int | None = None) -> None:
    """Upload the judged draws the mint did not return; `skip` is the returned one's index."""
    if unchosen is None:
        return
    for index, (image, verdict) in enumerate(candidates):
        if index != skip:
            unchosen.append((_upload(image, story_id, char_id, f"{n}-u{index + 1}"), verdict))


def _mint_targeted(state: StoryMemory) -> dict:
    """ADR-029 §2: one draw, one judge call, unconditional overwrite. `n` is a uniqueness
    suffix, not a per-character draw count — `ref_retry_count` is per BOOK (spec §4.6), so a
    second tap on a different character still advances `n`. A per-character counter would be a
    second source of truth for something that only needs to be unique.
    """
    retry = state.reference_retry
    character = next(c for c in state.characters if c.char_id == retry.char_id)
    style_fragment = state.style.prompt_fragment or settings.default_style_fragment
    # ADR-035 filters the chip at source, so the selected attribute cannot contradict the active
    # style. ADR-039 keeps it separate from narrative `notes` and restates it unconditionally.
    description = filtered_description(character.description, style_fragment)
    legacy_name_fallback = not _visual_axes(description)
    if legacy_name_fallback:
        log.info("char_bible: %s legacy_name_fallback=%s", character.char_id, legacy_name_fallback)
    prompt = (
        f"{reference_prompt(description, character.name, style_fragment)}"
        f"\n\nBe sure to include: {retry.attribute}."
    )
    judge_prompt = JUDGE_PROMPT.format(subject=_describe(description, character.name, notes=False))
    negative_extra = _reference_negative(description)

    image = text_to_image(prompt, negative_extra=negative_extra)

    verdict = judge(judge_prompt, [_data_uri(image)], RefVerdict)
    # PRE-bump on BOTH counters — rc is incremented below, mrc is not touched by this path.
    # +2 = +1(initial mint) +1(this tap). Spec §4.4.
    n = state.cost.ref_retry_count + state.cost.ref_mod_retry_count + 2
    path = _upload(image, state.story_id, character.char_id, n)

    characters = [
        c.model_copy(update={
            "canonical_ref_image": path,
            "ref_verdict": verdict,
            "ref_verdict_prompt_version": JUDGE_PROMPT_VERSION,
            "ref_moderation_status": None,
            # Recorded in every mode: in baseline it is how a moderation redraw knows this picture
            # came from a tap and keeps the chip (ADR-082 Decision 7).
            "ref_generation_prompt": prompt,
            # ADR-082 Decision 2: the overwrite stays, but the replaced picture is kept.
            "versions": [*c.versions, *_kept(c, "draw_again")] if has_versions(state) else c.versions,
        })
        if c.char_id == character.char_id
        else c
        for c in state.characters
    ]
    cost = state.cost.model_copy(
        update={"image_count": state.cost.image_count + 1, "ref_retry_count": state.cost.ref_retry_count + 1}
    )
    log.info(
        "char_bible: targeted redraw for %s, attribute=%r, ref_retry_count=%d",
        character.char_id, retry.attribute, cost.ref_retry_count,
    )
    return {"characters": characters, "cost": cost, "reference_retry": None}


def _kept(c: Character, source: str) -> list[ReferenceVersion]:
    """The current reference as a version, or nothing unless the classifier passed it (AC-02). A
    teacher-allowed picture is not kept: `teacher_withdraw` can reach only the current reference."""
    if c.canonical_ref_image is None or c.ref_moderation_status != "passed":
        return []
    return [ReferenceVersion(
        version_id=c.canonical_ref_image.rsplit("/", 1)[-1].removesuffix(".png"),
        image_path=c.canonical_ref_image, ref_moderation_status=c.ref_moderation_status,
        ref_verdict=c.ref_verdict, ref_verdict_prompt_version=c.ref_verdict_prompt_version,
        ref_generation_prompt=c.ref_generation_prompt, source=source,
    )]


def _choose_version(state: StoryMemory) -> dict:
    """ADR-082 Decision 1: no draw, no judge, no go. The chosen picture comes back exactly as it was
    kept, moderation verdict included, so `char_ref_mod` passes it through; the one it replaces
    becomes a version. A choice made from a picture that is no longer current changes nothing
    (SH-08)."""
    choice = state.reference_choice
    char = next((c for c in state.characters if c.char_id == choice.char_id), None)
    chosen = next((v for v in char.versions if v.version_id == choice.version_id), None) if char else None
    # An unchosen draw is checked on open by the API, not here: `cleared` says it passed (SH-02).
    passed = chosen is not None and (chosen.ref_moderation_status == "passed" or (
        chosen.ref_moderation_status is None and chosen.source == "unchosen_draw" and choice.cleared))
    if not passed or char.canonical_ref_image != choice.source:
        return {"reference_choice": None}
    restored = char.model_copy(update={
        "canonical_ref_image": chosen.image_path, "ref_moderation_status": "passed",
        "ref_verdict": chosen.ref_verdict, "ref_verdict_prompt_version": chosen.ref_verdict_prompt_version,
        "ref_generation_prompt": chosen.ref_generation_prompt,
        "versions": [*(v for v in char.versions if v is not chosen), *_kept(char, "version_choice")],
    })
    log.info("char_bible: %s version %s chosen", char.char_id, chosen.version_id)
    return {"characters": [restored if c.char_id == char.char_id else c for c in state.characters],
            "reference_choice": None}


# ADR-082 Decision 2. The 2026-11-01 tap-as-edit probe's keep clause, minus "its colours": the
# child may be asking for a colour change.
PENCIL_KEEP_CLAUSE = "Keep everything else about the character, the art style and the plain background exactly the same."


def _pencil_prompt(use: PencilUse) -> str:
    return f"{use.text}\n\n{PENCIL_KEEP_CLAUSE}"


def _with_use(state: StoryMemory, use_id: str, **update) -> list:
    return [u.model_copy(update=update) if u.use_id == use_id else u for u in state.pencil_uses]


def _pencil_edit(state: StoryMemory) -> dict:
    """ADR-082 Decision 2: one edit of the current picture with the child's redacted words as
    written (SH-10), no judge (Decision 3). The result becomes the reference so `char_ref_mod`
    moderates it like any redraw; the old picture is kept as a version, and the reveal waits for
    "Keep this" or "Use the old one" before the book goes on. A go is spent only when a picture
    comes back (SH-04)."""
    use = next(u for u in state.pencil_uses if u.use_id == state.reference_pencil)
    char = next((c for c in state.characters if c.char_id == use.char_id), None)
    if (char is None or char.canonical_ref_image != use.before_path or char.ref_moderation_status != "passed"
            or state.cost.ref_retry_count >= MAX_RETRY_TAPS):
        return {"reference_pencil": None, "pencil_uses": _with_use(state, use.use_id, reason="stale")}
    check_image_budget(state.cost.image_count)
    prompt = _pencil_prompt(use)
    try:
        image = edit_image(prompt, [get_signed_url(char.canonical_ref_image)])
    except Exception as exc:
        if not is_fal_content_flag(exc):
            raise
        log.info("char_bible: %s pencil edit refused by fal", char.char_id)
        return {"reference_pencil": None, "pencil_uses": _with_use(state, use.use_id, reason="refused")}
    n = state.cost.ref_retry_count + state.cost.ref_mod_retry_count + 2
    path = _upload(image, state.story_id, char.char_id, n)
    edited = char.model_copy(update={
        "canonical_ref_image": path, "ref_moderation_status": None, "ref_verdict": None,
        "ref_verdict_prompt_version": None, "ref_generation_prompt": prompt,
        "versions": [*char.versions, *_kept(char, "pencil")],
    })
    log.info("char_bible: %s pencil edit, ref_retry_count=%d", char.char_id, state.cost.ref_retry_count + 1)
    return {
        "characters": [edited if c.char_id == char.char_id else c for c in state.characters],
        "cost": state.cost.model_copy(update={"image_count": state.cost.image_count + 1,
                                             "ref_retry_count": state.cost.ref_retry_count + 1}),
        "reference_pencil": None,
        "pencil_uses": _with_use(state, use.use_id, after_path=path),
    }


def _settle_pencil(state: StoryMemory) -> dict:
    """"Keep this" or "Use the old one" (AC-11). Old restores the kept version exactly as
    `_choose_version` does, and the pencil result becomes a version. A choice from a picture that
    is no longer the waiting result changes nothing (SH-08)."""
    choice = state.reference_pencil_choice
    char = next((c for c in state.characters if c.char_id == choice.char_id), None)
    use = next((u for u in state.pencil_uses if char and u.char_id == char.char_id and u.choice is None
                and u.after_path == choice.source == char.canonical_ref_image), None)
    old = next((v for v in char.versions if use and v.image_path == use.before_path
                and v.ref_moderation_status == "passed"), None) if char else None
    if old is None:
        return {"reference_pencil_choice": None}
    update = {"reference_pencil_choice": None, "pencil_uses": _with_use(state, use.use_id, choice=choice.choice)}
    if choice.choice == "old":
        restored = _choose_version(state.model_copy(update={"reference_choice": ReferenceChoice(
            char_id=char.char_id, version_id=old.version_id, source=choice.source)}))
        update["characters"] = restored["characters"]
    else:
        # ADR-082 Decision 4: the kept words reach later pages through `build_prompt`; the
        # analysed description stays as it was (ADR-069).
        kept = char.model_copy(update={"child_changes": [*char.child_changes, use.text]})
        update["characters"] = [kept if c.char_id == char.char_id else c for c in state.characters]
    return update


def _redraw_recorded(state: StoryMemory, char: Character, n: int) -> tuple[str, RefVerdict | None]:
    """One draw from `char.ref_generation_prompt`, judged and uploaded at suffix `n`."""
    check_image_budget(state.cost.image_count)
    description = filtered_description(char.description, state.style.prompt_fragment or settings.default_style_fragment)
    image = text_to_image(char.ref_generation_prompt, negative_extra=_reference_negative(description))
    verdict = _judge_reference(JUDGE_PROMPT.format(subject=_describe(description, char.name, notes=False)), image, char.char_id, 1)
    return _upload(image, state.story_id, char.char_id, n), verdict


def replace_reference(state: StoryMemory, char_id: str) -> dict:
    """ADR-080: one same-intent picture, keeping the rejected immutable object. A pencil result is
    replaced by the same edit of the same source picture, never a fresh draw (AC-10), and the new
    result waits for "Keep this" or "Use the old one" again."""
    char = next(c for c in state.characters if c.char_id == char_id)
    check_image_budget(state.cost.image_count)
    n = state.cost.ref_retry_count + state.cost.ref_mod_retry_count + 2
    use = next((u for u in state.pencil_uses if u.char_id == char_id and u.after_path == char.canonical_ref_image), None)
    if use:
        # A fal refusal propagates, as it does for any ADR-080 replacement.
        image = edit_image(_pencil_prompt(use), [get_signed_url(use.before_path)])
        path = _upload(image, state.story_id, char_id, n)
        verdict = version = None
        update = {"pencil_uses": _with_use(state, use.use_id, after_path=path, choice=None)}
        if use.choice == "kept":
            # Keep/old is asked again, so the change this use added waits for it (SH-06).
            changes = char.child_changes[::-1]   # the latest entry with this text is the one it added
            if use.text in changes:
                changes.remove(use.text)
            char = char.model_copy(update={"child_changes": changes[::-1]})   # read by the return below
    else:
        path, verdict = _redraw_recorded(state, char, n)
        version = JUDGE_PROMPT_VERSION
        update = {}
    return {
        **update,
        "characters": [char.model_copy(update={
            "canonical_ref_image": path, "ref_moderation_status": None, "ref_verdict": verdict,
            "ref_verdict_prompt_version": version,
        }) if c.char_id == char_id else c for c in state.characters],
        "cost": state.cost.model_copy(update={"image_count": state.cost.image_count + 1,
                                             "ref_mod_retry_count": state.cost.ref_mod_retry_count + 1}),
    }


def char_bible(state: StoryMemory) -> dict:
    """Pure: select, map, bump, partial-return. Every effect is behind `mint_reference` (or,
    on a retry, `_mint_targeted`).
    """
    if state.reference_retry is not None:
        return _mint_targeted(state)
    if state.reference_choice is not None:
        return _choose_version(state)
    if state.reference_pencil is not None:
        return _pencil_edit(state)
    if state.reference_pencil_choice is not None:
        return _settle_pencil(state)

    # Cap FIRST (invariant 1, ADR-004), THEN filter (invariant 6). The order is load-bearing:
    # filtering first slides the 2-slot window onto c2 when c0 is already referenced, producing
    # three canonical references and breaking the cap.
    selected = [c for c in state.characters[:2] if c.canonical_ref_image is None]

    # ADR-048: `segment` runs before this node, so a character no scene contains is never drawn
    # into a page and never judged — its reference is bought and never read. Applied AFTER the cap
    # for the reason above: it can only shrink `selected`, never slide the window.
    # An empty union is indistinguishable from a segmenter that left the field unpopulated, so it
    # falls back to the whole capped roster rather than stripping every reference in the book.
    present = {char_id for scene in state.scenes for char_id in scene.characters_present}
    if present:
        selected = [c for c in selected if c.char_id in present]

    if not selected:
        return {}

    # Nothing writes `style` today, so this fallback is the normal Phase-1 path, not an error
    # path. The three-preset dict and `style_preset_id` resolution belong to `style-presets`.
    style_fragment = state.style.prompt_fragment or settings.default_style_fragment

    # CC-3 accounting, computed BEFORE the loop because §4.4's suffix is derived from it. A
    # post-loop bump would hand mint_reference n=1 on a redraw and upsert over the flagged image.
    # Once per CYCLE, not once per character: char_ref_mod screens the whole roster in one node
    # run, so a book where both c0 and c1 flag spends one redraw, not two (spec §2).
    was_flagged = any(c.ref_moderation_status == "flagged" for c in selected)
    mrc = state.cost.ref_mod_retry_count + (1 if was_flagged else 0)
    n = state.cost.ref_retry_count + mrc + 1

    # ADR-082 Decision 7: in baseline only a tap records `ref_generation_prompt`, so a flagged
    # character carrying one is a "Draw again" picture. Replay that prompt in one draw so the
    # child's chip survives; the untargeted re-mint below would drop it.
    baseline = state.moderation_context.mode != "teacher_review_v1"
    replayed = {
        c.char_id for c in selected
        if baseline and c.ref_moderation_status == "flagged" and c.ref_generation_prompt
    }

    # ADR-082 Decision 1 (AC-02): the initial mint's unchosen draws are already paid for, so a
    # feature job keeps them, unreviewed; they are moderated only if the child opens them.
    keep = has_versions(state) and not was_flagged
    unchosen: dict[str, list[tuple[str, RefVerdict]]] = {c.char_id: [] for c in selected} if keep else {}

    def draw(character: Character) -> tuple[str, RefVerdict | None, int]:
        if character.char_id in replayed:
            return (*_redraw_recorded(state, character, n), 1)
        return mint_reference(
            character.description, character.name, style_fragment, state.story_id,
            character.char_id, n=n, unchosen=unchosen[character.char_id] if keep else None,
        )

    # Different characters share nothing, so their draws run together (run-timing spec AC-17);
    # one character's redraws stay in order inside its own call. Each call gets its own copy of
    # the context, so the fence, the fal event sink and the job scope reach it. Leaving the `with`
    # waits for every draw, so a paid draw still running is counted before any failure is raised,
    # and the first failure in `selected` order is the one raised, as serial drawing raised it.
    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        futures = [pool.submit(copy_context().run, draw, c) for c in selected]
    minted: dict[str, tuple[str, RefVerdict | None]] = {}
    draws_made = 0
    for character, future in zip(selected, futures):
        path, verdict, draws = future.result()
        minted[character.char_id] = (path, verdict)
        draws_made += draws

    def recorded_prompt(c: Character) -> str | None:
        if c.char_id in replayed:
            return c.ref_generation_prompt   # the tap's prompt, chip included
        if baseline:
            return None   # baseline records a prompt only for a tap
        return reference_prompt(filtered_description(c.description, style_fragment), c.name, style_fragment)

    # Invariant 2: `characters` has NO reducer, so a partial return REPLACES the list —
    # returning only the modified entries would silently delete every other character.
    characters = [
        c.model_copy(update={
            "canonical_ref_image": minted[c.char_id][0],
            "ref_verdict": minted[c.char_id][1],
            # Stamped even when the verdict is None (degraded judge): it records which prompt
            # this reference was checked against, which is true whether or not a verdict came back.
            "ref_verdict_prompt_version": JUDGE_PROMPT_VERSION,
            # A status describes the image that was in `canonical_ref_image` when it was written.
            # This path now overwrites that image on a moderation redraw, so the status has to go
            # with it (`moderation-stack.md` §4b) — `_mint_targeted` has always done the same.
            "ref_moderation_status": None,
            "ref_generation_prompt": recorded_prompt(c),
            "versions": [*c.versions, *(
                ReferenceVersion(
                    version_id=p.rsplit("/", 1)[-1].removesuffix(".png"), image_path=p, ref_verdict=v,
                    ref_verdict_prompt_version=JUDGE_PROMPT_VERSION, ref_generation_prompt=recorded_prompt(c),
                    source="unchosen_draw",
                ) for p, v in unchosen.get(c.char_id, []))],
        })
        if c.char_id in minted
        else c
        for c in state.characters
    ]
    # Invariant 4: `cost` has no reducer either — copy and bump, never rebuild from zero.
    # CC-3: this node's prelude bound is 6 (2 references x 3 draws), doubled to 12 by one
    # moderation redraw cycle. `image-generator` owns the scene-image half of `image_count`.
    cost = state.cost.model_copy(update={
        "image_count": state.cost.image_count + draws_made,
        "ref_mod_retry_count": mrc,
    })

    log.info("char_bible: minted %s in %d draws, n=%d, ref_mod_retry_count=%d",
             sorted(minted), draws_made, n, mrc)
    return {"characters": characters, "cost": cost}

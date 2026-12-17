"""Deterministic tests for `consistency_check` (spec `docs/specs/consistency-checker.md` §6).

Two seams (MASTER_SPEC §6): `judge_attempt` with `providers.judge` + Supabase mocked, and the
node with `judge_attempt` patched. The router is pure and needs no mocks at all.
"""
import base64
import logging
from unittest.mock import MagicMock, patch

import httpx
import openai
import pytest

from contracts.story_memory import (
    CURRENT_SCHEMA_VERSION,
    Attempt,
    Character,
    CharacterDescription,
    Cost,
    FailureReason,
    Input,
    RefVerdict,
    Scene,
    StoryMemory,
    VlmVerdict,
)
from app.config import settings
from pipeline.consistency_check import (
    GATING_REASONS,
    SCENE_CONSTRAINT_PROMPT,
    SCENE_CONSTRAINT_PROMPT_VERSION,
    SceneConstraintVerdict,
    SceneVerdict,
    _rank,
    consistency_check,
    judge_attempt,
)
from pipeline.graph import route_after_check, route_next_scene


def _uri(path: str) -> str:
    """What `judge_attempt` should build for a download that returns `path.encode()`."""
    return "data:image/png;base64," + base64.b64encode(path.encode()).decode()


def _verdict(
    same: bool = True,
    *,
    anatomy: bool = True,
    style: bool = True,
    unique: bool = True,
    text_free: bool = True,
    attributes: list[str] | None = None,
    reasons: list[FailureReason] | None = None,
    differences: str = "none",
) -> SceneVerdict:
    return SceneVerdict(
        differences_observed=differences,
        same_character=same,
        attributes_present=attributes or [],
        style_match=style,
        anatomy_intact=anatomy,
        subjects_unique=unique,
        text_free=text_free,
        failure_reasons=reasons or [],
    )


def _by_gemma(verdicts: list[SceneVerdict]) -> list[tuple[SceneVerdict, str]]:
    """`judge_attempt`'s identity shape: each verdict with the model id that answered it."""
    return [(v, "google/gemma-3-27b-it") for v in verdicts]



def _supabase_returning_path_bytes() -> MagicMock:
    """Storage mock whose download echoes the path, so each image is identifiable."""
    fake = MagicMock()
    fake.storage.from_.return_value.download.side_effect = lambda path: path.encode()
    return fake


# --- judge_attempt (providers.judge + Supabase mocked) ---

def _data_uri_of(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode()


_CLEAN = SceneConstraintVerdict(differences_observed="none", contradictions=[])


def _keyed_judge(identity_by_ref: dict, composition=_CLEAN):
    """Answers by schema and by the reference image it was shown, never by call order. A value
    that is an exception is raised."""
    def answer(prompt, images, schema, **kwargs):
        value = composition if schema is SceneConstraintVerdict else identity_by_ref[images[0]]
        if isinstance(value, BaseException):
            raise value
        return value
    return answer


def _downloaded(fake: MagicMock) -> list[str]:
    return [c.args[0] for c in fake.storage.from_.return_value.download.call_args_list]


def test_judge_attempt_makes_one_call_per_subject_with_its_own_reference_first():
    """Spec §6 + invariant 5: one call per character, `[reference, scene]` in that order."""
    fake = _supabase_returning_path_bytes()
    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])

    with patch("pipeline.consistency_check.get_supabase_client", return_value=fake), \
         patch("pipeline.consistency_check.judge", side_effect=_keyed_judge(
             {_uri("job-1/ref-c0.png"): _verdict(), _uri("job-1/ref-c1.png"): _verdict()}, clean)) as judge_mock:
        verdicts, composition = judge_attempt(
            "job-1/s0.png",
            [("the dog", "job-1/ref-c0.png"), ("the cat", "job-1/ref-c1.png")],
            "prompt",
        )

    assert len(verdicts) == 2
    assert composition == clean
    assert judge_mock.call_count == 3
    assert sorted(c.args[1] for c in judge_mock.call_args_list) == sorted([
        [_uri("job-1/ref-c0.png"), _uri("job-1/s0.png")],
        [_uri("job-1/ref-c1.png"), _uri("job-1/s0.png")],
        [_uri("job-1/s0.png")],
    ])


def test_judge_attempt_shows_the_judge_base64_never_a_url():
    """CC-4 posture, inherited from char_bible: base64 in, durable paths persisted."""
    fake = _supabase_returning_path_bytes()
    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])

    with patch("pipeline.consistency_check.get_supabase_client", return_value=fake), \
         patch("pipeline.consistency_check.judge",
               side_effect=_keyed_judge({_uri("job-1/ref-c0.png"): _verdict()}, clean)) as judge_mock:
        judge_attempt("job-1/s0.png", [("the dog", "job-1/ref-c0.png")], "prompt")

    for call in judge_mock.call_args_list:
        for url in call.args[1]:
            assert url.startswith("data:image/png;base64,")
            assert not url.startswith("http")


def test_judge_attempt_swallows_a_raising_judge():
    """Spec §4: the artifact exists and is paid for; only the CHECK failed. Never a job failure."""
    fake = _supabase_returning_path_bytes()

    with patch("pipeline.consistency_check.get_supabase_client", return_value=fake), \
         patch("pipeline.consistency_check.judge", side_effect=RuntimeError("openrouter 500")):
        verdicts, composition = judge_attempt("job-1/s0.png", [("the dog", "job-1/ref-c0.png")], "prompt")

    assert verdicts is None
    assert composition is None


def test_judge_attempt_swallows_a_raising_storage_download():
    """Spec §4: failing the job over a check would violate ADR-010's shippable-page rule."""
    fake = MagicMock()
    fake.storage.from_.return_value.download.side_effect = Exception("404 not found")

    with patch("pipeline.consistency_check.get_supabase_client", return_value=fake), \
         patch("pipeline.consistency_check.judge") as judge_mock:
        verdicts, composition = judge_attempt("job-1/s0.png", [("the dog", "job-1/ref-c0.png")], "prompt")

    assert verdicts is None
    assert composition is None
    judge_mock.assert_not_called()


def test_scene_verdict_declares_differences_first_and_failure_reasons_last():
    """ADR-004 reason-then-score. `providers._assert_field_order` enforces this on the wire,
    but only if the schema declares it — this test is what pins the declaration."""
    names = list(SceneVerdict.model_fields)
    assert names[0] == "differences_observed"
    assert names[-1] == "failure_reasons"
    assert names == [
        "differences_observed",
        "same_character",
        "attributes_present",
        "style_match",
        "anatomy_intact",
        "subjects_unique",
        "text_free",
        "failure_reasons",
    ]


def test_scene_constraint_verdict_is_reason_then_structured_contradictions():
    assert list(SceneConstraintVerdict.model_fields) == [
        "differences_observed",
        "contradictions",
    ]
    assert SCENE_CONSTRAINT_PROMPT_VERSION == 4


def test_scene_constraint_prompt_gates_permanent_setting_features_only():
    """setting-consistency §6 test 6. The version is asserted above; this covers the clause the
    bump is FOR — permanent features gate, excerpt-supported temporary conditions do not."""
    assert "Setting:" in SCENE_CONSTRAINT_PROMPT
    assert "permanent description" in SCENE_CONSTRAINT_PROMPT
    assert "concrete violations of stated permanent features" in SCENE_CONSTRAINT_PROMPT
    assert "do not report weather, lighting, time" in SCENE_CONSTRAINT_PROMPT.lower()


def test_scene_constraint_prompt_excludes_unstated_detail():
    """visual-continuity §7.1. `concrete_failure` reads `bool(scene_contradictions)`, so a
    contradiction over a detail the constraints never stated buys a paid redraw of a good page.
    The rescore measured exactly that; this is the same clause `char_bible.JUDGE_PROMPT` carries.

    The version bump rides in the sibling test above because it is the same edit: an unversioned
    reword makes v1's contradiction counts silently incomparable to v2's."""
    from pipeline.consistency_check import SCENE_CONSTRAINT_PROMPT

    prompt = SCENE_CONSTRAINT_PROMPT.format(constraints="Ana: a girl; barefoot.")
    assert "is NOT a contradiction" in prompt
    # Stated before the questions are asked, never after — the exclusion has to be in force while
    # the model is still reading the page, not offered as an afterthought.
    assert prompt.index("is NOT a contradiction") < prompt.index("First describe")


def test_judge_attempt_runs_composition_once_with_no_identity_subjects():
    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])
    with patch("pipeline.consistency_check.get_supabase_client") as db, patch(
        "pipeline.consistency_check.judge", return_value=clean
    ) as judge_provider:
        db.return_value.storage.from_.return_value.download.return_value = b"scene"
        identity, composition = judge_attempt(
            "story/s0-1.png",
            [],
            "Exactly one character: Maya. Visual direction: Maya runs right.",
        )

    assert identity == []
    assert composition == clean
    assert judge_provider.call_count == 1
    assert judge_provider.call_args.args[2] is SceneConstraintVerdict


def test_identity_failure_does_not_erase_a_clean_composition_result():
    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])
    with patch("pipeline.consistency_check.get_supabase_client") as db, patch(
        "pipeline.consistency_check.judge",
        side_effect=_keyed_judge({_data_uri_of(b"png"): RuntimeError("identity unavailable")}, clean),
    ):
        db.return_value.storage.from_.return_value.download.return_value = b"png"
        identity, composition = judge_attempt(
            "story/s0-1.png",
            [("Ana", "story/ref-c0.png")],
            "Exactly one character: Ana.",
        )

    assert identity is None
    assert composition == clean


def test_composition_failure_does_not_erase_identity_results():
    identity_verdict = SceneVerdict(
        differences_observed="none",
        same_character=True,
    )
    with patch("pipeline.consistency_check.get_supabase_client") as db, patch(
        "pipeline.consistency_check.judge",
        side_effect=_keyed_judge({_data_uri_of(b"png"): identity_verdict}, RuntimeError("composition unavailable")),
    ):
        db.return_value.storage.from_.return_value.download.return_value = b"png"
        identity, composition = judge_attempt(
            "story/s0-1.png",
            [("Ana", "story/ref-c0.png")],
            "Exactly one character: Ana.",
        )

    assert identity == [(identity_verdict, "google/gemma-3-27b-it")]
    assert composition is None


# --- §4.4 D3(b): uniqueness, measured not gated ---

def test_scene_verdict_declares_subjects_unique_between_anatomy_and_the_reasons():
    """ADR-004: the wire order must match the schema, and `providers._assert_field_order` rejects
    a provider that answers out of order. The prompt asks in exactly this order."""
    names = list(SceneVerdict.model_fields)
    assert names.index("anatomy_intact") < names.index("subjects_unique") < names.index("failure_reasons")


def test_the_judge_prompt_asks_the_uniqueness_question_after_anatomy_and_before_the_reasons():
    from pipeline.consistency_check import JUDGE_PROMPT

    assert JUDGE_PROMPT.index("anatomy is intact") < JUDGE_PROMPT.index("drawn exactly once")
    assert JUDGE_PROMPT.index("drawn exactly once") < JUDGE_PROMPT.index("failure reasons")


def test_the_uniqueness_question_scopes_to_the_character_not_the_noun():
    """§4.4: `REFERENCE_CLAUSE` already draws this distinction — "the stars" in "she looked up at
    the stars" names no character and stays drawable. A question phrased "is there more than one
    star" fails a legitimate night sky."""
    from pipeline.consistency_check import JUDGE_PROMPT

    question = JUDGE_PROMPT.format(name="the star")
    assert "the star is drawn exactly once" in question
    assert "not other things of the same kind" in question


def test_scene_verdict_subjects_unique_defaults_to_true():
    """A provider that omits the field must not read as a duplicate — same default as the
    contract field, for the same CC-10 reason."""
    verdict = SceneVerdict(differences_observed="d", same_character=True)
    assert verdict.subjects_unique is True


def test_the_judge_prompt_states_viewpoint_tolerance_before_the_verdict_questions():
    """§7 test 2. v4's tolerance paragraph has to land BEFORE the structured questions, or the
    judge reads the questions first and the tolerance never conditions the verdict. ADR-004's
    field order is asserted separately (see the schema-order test below) and must survive intact:
    this paragraph is prepended to the framing, not interleaved with the questions.
    """
    from pipeline.consistency_check import JUDGE_PROMPT

    prompt = JUDGE_PROMPT.format(name="the dog")

    # The five things §5.2 says v4 must state.
    for phrase in (
        "Rear, profile, foreshortened, and partially occluded views",
        "pose, crop, expression, and viewing angle are not identity differences",
        "visible evidence only",
        "naturally hidden by the requested viewpoint is not a missing body part",
        "still fails normally",
    ):
        assert phrase in prompt, phrase

    # Naturally-hidden features must not be routed to these three reasons.
    for reason in ("wrong_body_feature", "different_face", "character_absent"):
        assert reason in prompt

    # Before the questions: the whole tolerance block precedes the first "First describe".
    assert prompt.index("Rear, profile") < prompt.index("First describe")
    assert prompt.index("still fails normally") < prompt.index("First describe")


def test_rank_prioritizes_composition():
    from pipeline.consistency_check import _rank
    from contracts.story_memory import Attempt, VlmVerdict

    def make_attempt(same_character=True, contradictions=None, checked=True):
        vlm = VlmVerdict(
            same_character=same_character, anatomy_intact=True, text_free=True,
            subjects_unique=True, style_match=True, differences_observed=""
        ) if checked else None
        return Attempt(
            image_ref="dummy.png", passed=False, vlm_verdict=vlm,
            scene_contradictions=contradictions, failure_reasons=[]
        )

    a_comp_clean = make_attempt(same_character=False, contradictions=[])
    a_comp_fail = make_attempt(same_character=True, contradictions=["Pose"])
    a_two_contra = make_attempt(same_character=True, contradictions=["1", "2"])
    a_comp_fail_id_fail = make_attempt(same_character=False, contradictions=["Pose"])
    a_unchecked = make_attempt(checked=False, contradictions=None)
    a_comp_unavail = make_attempt(same_character=True, contradictions=None)

    # Composition clean > composition failed
    assert _rank(a_comp_clean) > _rank(a_comp_fail)

    # Fewer scene contradictions wins
    assert _rank(a_comp_fail) > _rank(a_two_contra)

    # Identity breaks tie for equal contradictions
    assert _rank(a_comp_fail) > _rank(a_comp_fail_id_fail)

    # Fully unchecked is lowest
    assert _rank(a_comp_fail_id_fail) > _rank(a_unchecked)

    # Clean > Unavailable > Bad
    assert _rank(a_comp_clean) > _rank(a_comp_unavail)
    assert _rank(a_comp_unavail) > _rank(a_comp_fail)


def test_the_scene_judge_asks_about_text_in_schema_order_and_the_version_is_bumped():
    """§6 test 14. `providers._assert_field_order` rejects a provider that answers out of schema
    order, so the prompt asks in `SceneVerdict`'s declaration order: uniqueness, then text, then
    the failure reasons. Naming doors and clothing is safe here — this string goes to the VLM
    JUDGE and never to the image model (§4.1).
    """
    from pipeline.consistency_check import JUDGE_PROMPT, JUDGE_PROMPT_VERSION

    assert JUDGE_PROMPT_VERSION == 4

    prompt = JUDGE_PROMPT.format(name="the dog")
    assert "free of any text" in prompt
    assert prompt.index("drawn exactly once") < prompt.index("free of any text")
    assert prompt.index("free of any text") < prompt.index("failure reasons")


def test_one_duplicated_subject_folds_the_whole_verdict_to_not_unique():
    """§6 test 18: worst-wins, like every other folded boolean."""
    state = _state(
        [_scene_with_attempt(characters_present=["c0", "c1"])],
        [_char("c0", "the dog", "job-1/ref-c0.png"), _char("c1", "the cat", "job-1/ref-c1.png")],
    )

    result = _run(state, [_verdict(True, unique=True), _verdict(True, unique=False)])

    assert result["scenes"][0].attempts[-1].vlm_verdict.subjects_unique is False


def test_all_unique_verdicts_fold_to_unique():
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])

    result = _run(state, [_verdict(True, unique=True)])

    assert result["scenes"][0].attempts[-1].vlm_verdict.subjects_unique is True


def test_a_duplicated_subject_alone_does_not_flip_passed():
    """§6 test 19 / §4.4: `passed` is unchanged — `same_character and anatomy_intact`. Gating
    means more regenerations, and issue #26 is open and already critical: prod job f4d0fd74 burned
    500s of a 900s timeout on a 7-scene book. Cost is not the constraint; latency is."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])

    result = _run(state, [_verdict(True, anatomy=True, unique=False)])

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.vlm_verdict.subjects_unique is False
    assert attempt.passed is True
    assert result["scenes"][0].final_image_ref == "job-1/s0-1.png"    # and it finalized


def test_a_duplicated_subject_alone_does_not_buy_a_regeneration():
    """The consequence of not gating, pinned separately: `route_after_check` must still send this
    scene onward, not back to `regenerate`."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])

    result = _run(state, [_verdict(True, unique=False)])
    merged = _state([result["scenes"][0]], [_char("c0", "the dog")])

    assert route_after_check(merged) != "regenerate"


def test_an_unchecked_attempt_writes_no_verdict_and_therefore_no_uniqueness_signal():
    """A judge or Storage outage means *unchecked*, not *unique* — the verdict stays None."""
    state = _state([_scene_with_attempt(characters_present=[])])

    result = _run(state, [])

    assert result["scenes"][0].attempts[-1].vlm_verdict is None


def test_a_lettered_verdict_from_any_character_folds_the_page_to_not_text_free():
    """§6 test 9 / §4.3: worst-wins, like every other boolean in this fold. Two subjects, one
    judge call each; one comes back lettered and the page is lettered."""
    scene = _scene_with_attempt(characters_present=["c0", "c1"])
    state = _state([scene], [_char("c0", "the dog"), _char("c1", "the star")])

    result = _run(state, [_verdict(True, text_free=True), _verdict(True, text_free=False)])

    assert result["scenes"][0].attempts[-1].vlm_verdict.text_free is False


def test_lettering_alone_no_longer_flips_passed_to_false():
    """lettering-suppression §4.6 risk 2, taken 2026-09-02: `text_free` is rank-only, the shape
    `subjects_unique` already sits in. Everything else on this verdict is clean and the page passes.

    §4.6 pre-registered this demotion and DECLINED it on `corpus-smoke-b`, where removing the gate
    changed 0 of 21 attempts. That basis went stale. Replayed over every bundle on disk -- 9
    bundles, 128 draws, all of project history -- demoting `text_free` takes passes from 7 to 20,
    and the entire gain sits in the three post-ADR-045/049/050 bundles (smoke-c 2->4, smoke-e 1->8,
    smoke-f 2->6). 111 of the 121 failed draws were `text_free=False`, against 6 for
    `same_character` and 0 for `anatomy_intact`; two shipped smoke-f pages judged lettered
    (`s1-2`, `s4-3`) have no text anywhere, and §4.6's own read of smoke-b found 1 true positive
    against 5 false. The judge is reading rust mottling and hatch-mark quills as writing.

    It still RECORDS and still RANKS, so a genuinely lettered page loses best-of to a clean one --
    that is what makes this a demotion and not a removal. `NEGATIVE_PROMPT` remains the channel
    that suppresses lettering, unchanged.
    """
    scene = _scene_with_attempt(characters_present=["c0"])
    state = _state([scene], [_char("c0", "the dog")])

    result = _run(state, [_verdict(True, anatomy=True, unique=True, style=True, text_free=False)])

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.vlm_verdict.text_free is False   # still recorded
    assert attempt.passed is True


def test_a_lettered_page_is_finalized_and_buys_no_retry():
    """The point of the demotion: a page whose ONLY fault is `text_free` no longer buys a paid
    redraw (~$0.024 and ~40s each). A finalized scene is what routes control past `regenerate`."""
    scene = _scene_with_attempt(characters_present=["c0"])
    state = _state([scene], [_char("c0", "the dog")])

    result = _run(state, [_verdict(True, text_free=False)])

    assert result["scenes"][0].final_image_ref is not None


def test_text_free_is_declared_after_subjects_unique_and_before_the_failure_reasons():
    """ADR-004: `providers._assert_field_order` enforces schema order on the wire, and
    `failure_reasons` must stay LAST — it is what `correct_prompt` iterates."""
    fields = list(SceneVerdict.model_fields)
    assert fields[-1] == "failure_reasons"
    assert fields.index("subjects_unique") < fields.index("text_free") < fields.index("failure_reasons")





# --- consistency_check node (judge_attempt patched — the node seam) ---

def _char(char_id: str, name: str, ref: str | None = "job-1/ref.png", verdict: RefVerdict | None = None) -> Character:
    return Character(
        char_id=char_id,
        name=name,
        description=CharacterDescription(species="dog"),
        canonical_ref_image=ref,
        ref_verdict=verdict,
    )


def _state(scenes: list[Scene], characters: list[Character] | None = None, cost: Cost | None = None) -> StoryMemory:
    return StoryMemory(
        schema_version=CURRENT_SCHEMA_VERSION,
        story_id="job-1",
        classroom_id="dev-classroom",
        profile_id="dev-profile",
        input=Input(raw_text="x", redacted_text="x"),
        characters=characters or [],
        scenes=scenes,
        cost=cost or Cost(),
    )


def _scene_with_attempt(scene_id: str = "s0", image_ref: str = "job-1/s0-1.png", **kwargs) -> Scene:
    return Scene(
        scene_id=scene_id,
        text_excerpt="The dog ran.",
        attempts=[Attempt(image_ref=image_ref, prompt="p", passed=False)],
        **kwargs,
    )


def _state_with_attempt(
    *,
    characters: list[Character] | None = None,
    characters_present: list[str] | None = None,
) -> StoryMemory:
    if characters is None:
        characters = [_char("c0", "Ana", "job-1/ref-c0.png")]
    if characters_present is None:
        characters_present = ["c0"]
    return _state(
        [_scene_with_attempt(characters_present=characters_present)],
        characters,
    )


def _run(state: StoryMemory, verdicts: list[SceneVerdict] | None, composition: SceneConstraintVerdict | None = None) -> dict:
    if composition is None and verdicts is not None:
        composition = SceneConstraintVerdict(differences_observed="none", contradictions=[])
    identity = None if verdicts is None else _by_gemma(verdicts)
    with patch("pipeline.consistency_check.judge_attempt", return_value=(identity, composition)):
        return consistency_check(state)


def test_no_reference_scene_passes_on_clean_composition_alone():
    state = _state_with_attempt(characters=[], characters_present=[])
    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])
    with patch("pipeline.consistency_check.judge_attempt", return_value=([], clean)):
        result = consistency_check(state)

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.vlm_verdict is None
    assert attempt.scene_contradictions == []
    assert attempt.passed is True
    assert result["scenes"][0].final_image_ref == attempt.image_ref


def test_scene_contradictions_persist_and_buy_one_retry():
    """ADR-049 changed the judge's shape, not this behaviour: a real contradiction still lands on
    the attempt and still costs one retry. It now persists as the RENDERED string rather than a
    verbatim judge line, because the contract field stays `list[str]` (Decision 2)."""
    from pipeline.consistency_check import Contradiction

    state = _state_with_attempt()
    composition = SceneConstraintVerdict(
        differences_observed="The wizard faces the wrong direction.",
        contradictions=[
            Contradiction(
                subject="Shadow Wizard",
                required="fleeing away from Ana",
                observed="facing Ana",
            ),
        ],
    )
    with patch(
        "pipeline.consistency_check.judge_attempt",
        return_value=(_by_gemma([_verdict(True)]), composition),
    ):
        result = consistency_check(state)

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.scene_contradictions == [
        "Shadow Wizard: facing Ana, but the constraints require fleeing away from Ana"
    ]
    assert attempt.passed is False
    assert result["scenes"][0].final_image_ref is None


def test_composition_outage_does_not_buy_a_blind_retry():
    state = _state_with_attempt(characters=[], characters_present=[])
    with patch("pipeline.consistency_check.judge_attempt", return_value=([], None)):
        result = consistency_check(state)

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.scene_contradictions is None
    assert attempt.passed is False
    assert result["scenes"][0].final_image_ref == attempt.image_ref


def test_identity_failure_still_buys_retry_when_composition_is_unavailable():
    state = _state_with_attempt()
    failed = SceneVerdict(
        differences_observed="Ana's face differs.",
        same_character=False,
        failure_reasons=[FailureReason.different_face],
    )
    with patch("pipeline.consistency_check.judge_attempt", return_value=(_by_gemma([failed]), None)):
        result = consistency_check(state)

    assert result["scenes"][0].final_image_ref is None


def test_rank_uses_the_nine_declared_terms():
    clean = Attempt(
        image_ref="clean.png",
        vlm_verdict=VlmVerdict(differences_observed="none", same_character=True),
        scene_contradictions=[],
    )
    one_problem = clean.model_copy(
        update={"image_ref": "one.png", "scene_contradictions": ["wrong viewpoint"]}
    )
    two_problems = clean.model_copy(
        update={
            "image_ref": "two.png",
            "scene_contradictions": ["wrong viewpoint", "missing sword"],
        }
    )

    assert len(_rank(clean)) == 9
    assert _rank(clean) > _rank(one_problem) > _rank(two_problems)


def test_node_folds_two_verdicts_worst_wins():
    """Spec §6: one failing subject drags every folded boolean to False; lists union and dedupe;
    differences_observed names both characters."""
    state = _state(
        [_scene_with_attempt(characters_present=["c0", "c1"])],
        [_char("c0", "the dog", "job-1/ref-c0.png"), _char("c1", "the cat", "job-1/ref-c1.png")],
    )
    result = _run(state, [
        _verdict(True, anatomy=True, style=True, attributes=["orange", "scarf"],
                 reasons=[FailureReason.wrong_colour], differences="tail is shorter"),
        _verdict(False, anatomy=False, style=False, attributes=["scarf", "whiskers"],
                 reasons=[FailureReason.wrong_colour, FailureReason.different_face],
                 differences="entirely different animal"),
    ])

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.vlm_verdict.same_character is False
    assert attempt.vlm_verdict.anatomy_intact is False
    assert attempt.vlm_verdict.style_match is False
    assert attempt.vlm_verdict.attributes_present == ["orange", "scarf", "whiskers"]
    assert attempt.failure_reasons == [FailureReason.wrong_colour, FailureReason.different_face]
    assert "the dog: tail is shorter" in attempt.vlm_verdict.differences_observed
    assert "the cat: entirely different animal" in attempt.vlm_verdict.differences_observed


def test_node_emits_failure_reasons_in_enum_declaration_order():
    """Spec §6: declaration order regardless of subject order — it is the order `correct_prompt`
    iterates, so a different order silently reorders the correction clauses."""
    state = _state(
        [_scene_with_attempt(characters_present=["c0", "c1"])],
        [_char("c0", "the dog", "job-1/ref-c0.png"), _char("c1", "the cat", "job-1/ref-c1.png")],
    )
    result = _run(state, [
        _verdict(False, reasons=[FailureReason.character_absent, FailureReason.wrong_style]),
        _verdict(False, reasons=[FailureReason.wrong_species]),
    ])

    assert result["scenes"][0].attempts[-1].failure_reasons == [
        FailureReason.wrong_species,
        FailureReason.wrong_style,
        FailureReason.character_absent,
    ]


def test_node_passes_when_same_character_and_anatomy_intact_even_if_style_fails():
    """Spec §4 the pass rule: `style_match` is recorded and folded but does NOT gate.
    Consequence, stated rather than hidden: a genuinely off-style page can ship."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])
    result = _run(state, [_verdict(True, anatomy=True, style=False)])

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.passed is True
    assert attempt.vlm_verdict.style_match is False


def test_node_fails_the_gate_on_anatomy_alone():
    """Spec §4 ⚠️: an anatomy-only failure gates the attempt and produces NO failure_reasons —
    ADR-028 excluded anatomy from the closed 7. Recorded, handed to regeneration-controller.
    Do not 'fix' this by adding an 8th enum value."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])
    result = _run(state, [_verdict(True, anatomy=False)])

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.passed is False
    assert attempt.failure_reasons == []


def test_node_finalizes_unchecked_when_the_helper_returns_nothing():
    """Spec §6 + invariant 4: vlm_verdict None means UNCHECKED, never checked-and-clean.
    The page still ships (ADR-010) — final_image_ref is still set."""
    state = _state([_scene_with_attempt(characters_present=[])])
    result = _run(state, None, None)

    scene = result["scenes"][0]
    attempt = scene.attempts[-1]
    assert attempt.vlm_verdict is None
    assert attempt.failure_reasons == []
    assert attempt.passed is False
    assert scene.final_image_ref == "job-1/s0-1.png"


def test_node_sets_final_image_ref_to_the_last_attempts_image():
    """Invariant 2: final_image_ref is written by THIS node only."""
    state = _state([_scene_with_attempt(image_ref="job-1/scene-abc.png", characters_present=["c0"])],
                   [_char("c0", "the dog")])
    result = _run(state, [_verdict(True)])

    scene = result["scenes"][0]
    assert scene.final_image_ref == scene.attempts[-1].image_ref == "job-1/scene-abc.png"


def test_node_mutates_only_the_last_attempt():
    """Invariant 3: earlier attempts are never rewritten — byte-identical in, byte-identical out."""
    earlier = Attempt(image_ref="job-1/s0-a.png", prompt="first", passed=False)
    scene = Scene(
        scene_id="s0",
        text_excerpt="x",
        characters_present=["c0"],
        attempts=[earlier, Attempt(image_ref="job-1/s0-b.png", prompt="second", passed=False)],
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(True)])

    returned = result["scenes"][0]
    assert returned.attempts[0] == earlier
    assert returned.attempts[1].passed is True
    assert returned.final_image_ref == "job-1/s0-b.png"


def test_node_selects_the_first_unfinalized_scene():
    """ADR-024: same selection rule as generate_scene — no cursor, no second rule."""
    state = _state(
        [
            Scene(scene_id="s0", text_excerpt="0", final_image_ref="job-1/s0-1.png"),
            _scene_with_attempt("s1", "job-1/s1-1.png"),
        ]
    )
    result = _run(state, [])

    scene, = result["scenes"]
    assert scene.scene_id == "s1"


def test_node_returns_empty_when_every_scene_is_finalized():
    """Invariant 1: exactly one scene finalizes per invocation, or nothing is left to do."""
    state = _state([Scene(scene_id="s0", text_excerpt="0", final_image_ref="job-1/s0-1.png")])

    with patch("pipeline.consistency_check.judge_attempt") as helper:
        result = consistency_check(state)

    assert result == {}
    helper.assert_not_called()


def test_node_returns_empty_when_the_selected_scene_has_no_attempts():
    """Spec §4 step 2: unreachable in the linear flow, so this is a guard, not a path."""
    state = _state([Scene(scene_id="s0", text_excerpt="0")])

    with patch("pipeline.consistency_check.judge_attempt") as helper:
        result = consistency_check(state)

    assert result == {}
    helper.assert_not_called()


def test_node_skips_a_char_id_absent_from_the_roster():
    """Spec §4: this node may not extend the roster. Same posture as generate_scene."""
    state = _state(
        [_scene_with_attempt(characters_present=["c0", "ghost-id", "c0"])],
        [_char("c0", "the dog", "job-1/ref-c0.png")],
    )

    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])
    with patch("pipeline.consistency_check.judge_attempt", return_value=(_by_gemma([_verdict(True)]), clean)) as helper:
        consistency_check(state)

    helper.assert_called_once_with("job-1/s0-1.png", [("the dog", "job-1/ref-c0.png")], "p", "gemma")


def test_node_skips_a_character_carrying_no_reference():
    """Spec §4: no reference means no identity to judge against — not a subject."""
    state = _state(
        [_scene_with_attempt(characters_present=["c0", "c1"])],
        [_char("c0", "the dog", "job-1/ref-c0.png"), _char("c1", "the cat", ref=None)],
    )

    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])
    with patch("pipeline.consistency_check.judge_attempt", return_value=(_by_gemma([_verdict(True)]), clean)) as helper:
        consistency_check(state)

    helper.assert_called_once_with("job-1/s0-1.png", [("the dog", "job-1/ref-c0.png")], "p", "gemma")


def test_node_judges_against_a_reference_whose_ref_verdict_failed():
    """Spec §4: ADR-028 ships the best-of reference and generate_scene conditions on it.
    Judging against anything else would fail every scene of a book for the reference's fault."""
    off_spec = RefVerdict(differences_observed="the scarf is blue", matches_description=False)
    state = _state(
        [_scene_with_attempt(characters_present=["c0"])],
        [_char("c0", "the dog", "job-1/ref-c0.png", verdict=off_spec)],
    )

    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])
    with patch("pipeline.consistency_check.judge_attempt", return_value=(_by_gemma([_verdict(True)]), clean)) as helper:
        consistency_check(state)

    helper.assert_called_once_with("job-1/s0-1.png", [("the dog", "job-1/ref-c0.png")], "p", "gemma")


def test_node_returns_only_scenes_and_never_touches_cost_or_state():
    """Invariant 6: Cost counts images and this node buys none. ADR-024: partial return, never mutate."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")],
                   cost=Cost(image_count=7, regen_count=1, usd_estimate=2.5))
    before = state.model_dump()

    result = _run(state, [_verdict(True)])

    assert set(result) == {"scenes"}
    assert state.model_dump() == before


# --- ADR-010 best-of and the three-term finalize rule (regeneration-controller §4) ---

def _attempt(
    image_ref: str,
    *,
    same: bool | None = None,
    anatomy: bool = True,
    style: bool = True,
    unique: bool = True,
    text: bool = True,
    reasons: list[FailureReason] | None = None,
    contradictions: list[str] | None = None,
) -> Attempt:
    """An already-judged attempt. same=None means UNCHECKED (vlm_verdict is None)."""
    if same is None:
        return Attempt(image_ref=image_ref, prompt="p", passed=False)
    reasons = reasons or []
    if contradictions is None:
        contradictions = []
    return Attempt(
        image_ref=image_ref,
        prompt="p",
        vlm_verdict=VlmVerdict(
            differences_observed="d",
            same_character=same,
            style_match=style,
            anatomy_intact=anatomy,
            subjects_unique=unique,
            text_free=text,
        ),
        failure_reasons=reasons,
        scene_contradictions=contradictions,
        passed=same and anatomy and text and not (GATING_REASONS & set(reasons)) and contradictions == [],
    )


def test_rank_prefers_the_unique_attempt_when_the_higher_keys_tie():
    """§6 test 20 / §4.4: the free improvement. When a retry fires for some OTHER reason, best-of
    now prefers the non-duplicated attempt at no extra draw."""
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=True, unique=False, style=True),
        _attempt("job-1/s0-2.png", same=False, anatomy=True, unique=True, style=True),
        Attempt(image_ref="job-1/s0-3.png", prompt="p", passed=False),
    )

    result = _run(
        _state([scene], [_char("c0", "the dog")]),
        [_verdict(False, anatomy=True, unique=False, style=True)],
    )

    assert result["scenes"][0].final_image_ref == "job-1/s0-2.png"


def test_rank_puts_uniqueness_above_style_match():
    """The declared order is (same_character, anatomy_intact, subjects_unique, style_match), so a
    unique-but-off-style attempt beats a duplicated-but-on-style one."""
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=True, unique=True, style=False),
        _attempt("job-1/s0-2.png", same=False, anatomy=True, unique=False, style=True),
        Attempt(image_ref="job-1/s0-3.png", prompt="p", passed=False),
    )

    result = _run(
        _state([scene], [_char("c0", "the dog")]),
        [_verdict(False, anatomy=True, unique=False, style=True)],
    )

    assert result["scenes"][0].final_image_ref == "job-1/s0-1.png"


def test_rank_puts_uniqueness_below_anatomy():
    """Anatomy GATES and uniqueness does not, so anatomy must outrank it."""
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=True, unique=False),
        _attempt("job-1/s0-2.png", same=False, anatomy=False, unique=True),
        Attempt(image_ref="job-1/s0-3.png", prompt="p", passed=False),
    )

    result = _run(
        _state([scene], [_char("c0", "the dog")]),
        [_verdict(False, anatomy=False, unique=True)],
    )

    assert result["scenes"][0].final_image_ref == "job-1/s0-1.png"


def test_rank_sorts_a_lettered_attempt_below_a_clean_one_and_above_an_anatomy_failure():
    """§6 test 11 / §4.3 ordering rationale: text_free sits AFTER anatomy_intact, because a
    merged limb is a worse picture than a lettered door."""
    clean = _attempt("job-1/s0-1.png", same=True, anatomy=True, text=True)
    lettered = _attempt("job-1/s0-2.png", same=True, anatomy=True, text=False)
    broken = _attempt("job-1/s0-3.png", same=True, anatomy=False, text=True)

    assert _rank(clean) > _rank(lettered) > _rank(broken)


def test_rank_prefers_a_text_free_attempt_over_a_unique_subject_one():
    """§6 test 12 / §4.3: text_free sits AHEAD of subjects_unique and style_match, because those
    two deliberately do not gate and this one does."""
    text_free_but_duplicated = _attempt(
        "job-1/s0-1.png", same=True, anatomy=True, text=True, unique=False, style=False
    )
    lettered_but_unique = _attempt(
        "job-1/s0-2.png", same=True, anatomy=True, text=False, unique=True, style=True
    )

    assert _rank(text_free_but_duplicated) > _rank(lettered_but_unique)


def test_the_unchecked_rank_tuple_widened_to_nine_zeros():
    """§6 test 13: unchecked still sorts below EVERY checked attempt (invariant 4). The tuple
    widened to 9 terms."""
    unchecked = Attempt(image_ref="job-1/s0-1.png", prompt="p", passed=False)
    assert _rank(unchecked) == (False, False, 0, True, True, True, True, True, True)

    worst_checked = _attempt(
        "job-1/s0-2.png", same=False, anatomy=False, text=False, unique=False, style=False
    )
    assert _rank(worst_checked) > _rank(unchecked)


def test_the_checked_rank_tuple_is_nine_terms_in_the_declared_order():
    ranked = _rank(
        _attempt(
            "job-1/s0-1.png", same=True, anatomy=False, text=True, unique=False, style=True,
            reasons=[FailureReason.wrong_colour],
        )
    )
    assert ranked == (True, True, 0, True, False, True, False, False, True)


def test_the_worst_possible_checked_attempt_still_outranks_an_unchecked_one():
    """§6 test 21, the behavioural half. Promoting an unjudged image over a judged one would let
    a judge outage silently decide the page (invariant 4)."""
    worst = _attempt("job-1/s0-1.png", same=False, anatomy=False, unique=False, style=False)
    unchecked = _attempt("job-1/s0-2.png", same=None)

    assert _rank(worst) > _rank(unchecked)



def _two_attempt_scene(first: Attempt, second: Attempt) -> Scene:
    return Scene(scene_id="s0", text_excerpt="x", characters_present=["c0"], attempts=[first, second])


def _three_attempt_scene(first: Attempt, second: Attempt, third: Attempt) -> Scene:
    return Scene(scene_id="s0", text_excerpt="x", characters_present=["c0"], attempts=[first, second, third])


def test_node_defers_finalization_when_a_single_attempt_fails_the_gate():
    """The whole point of the change: a checked FAILURE with one attempt is left unfinalized so
    route_after_check can send it to regenerate."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])
    result = _run(state, [_verdict(False)])

    assert result["scenes"][0].final_image_ref is None


def test_node_defers_finalization_when_second_attempt_fails_the_gate():
    """Spend-and-retry-economics: concrete failure on attempt 2 remains unfinalized and routes to regenerate."""
    scene = _two_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=False),
        Attempt(image_ref="job-1/s0-2.png", prompt="corrected", passed=False),
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(False, anatomy=False)])

    assert result["scenes"][0].final_image_ref is None


def test_node_finalizes_a_single_unchecked_attempt_rather_than_retrying():
    """The `verdict is None` term is load-bearing. A judge or Storage outage must not buy a
    second paid draw with no signal to correct on — that redraw would be a pure resample."""
    state = _state([_scene_with_attempt(characters_present=[])])
    result = _run(state, [], None)

    assert result["scenes"][0].final_image_ref == "job-1/s0-1.png"


def test_node_finalizes_a_single_passing_attempt():
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])
    result = _run(state, [_verdict(True)])

    assert result["scenes"][0].final_image_ref == "job-1/s0-1.png"


def test_best_of_prefers_the_attempt_that_wins_on_same_character():
    """Lexicographic: same_character is the first term and outranks everything below it."""
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=True, anatomy=False, style=False),
        _attempt("job-1/s0-2.png", same=False, anatomy=True, style=True),
        Attempt(image_ref="job-1/s0-3.png", prompt="p", passed=False),
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(False, anatomy=True, style=True)])

    assert result["scenes"][0].final_image_ref == "job-1/s0-1.png"


def test_best_of_prefers_the_attempt_that_wins_on_anatomy_when_identity_ties():
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=True, style=False),
        _attempt("job-1/s0-2.png", same=False, anatomy=False, style=True),
        Attempt(image_ref="job-1/s0-3.png", prompt="p", passed=False),
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(False, anatomy=False, style=True)])

    assert result["scenes"][0].final_image_ref == "job-1/s0-1.png"


def test_best_of_prefers_the_attempt_that_wins_on_style_when_the_first_two_terms_tie():
    """style_match does not GATE, but it is the ninth term of the ranking."""
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=True, style=False),
        _attempt("job-1/s0-2.png", same=False, anatomy=True, style=True),
        Attempt(image_ref="job-1/s0-3.png", prompt="p", passed=False),
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(False, anatomy=True, style=False)])

    assert result["scenes"][0].final_image_ref == "job-1/s0-2.png"


def test_best_of_breaks_a_genuine_tie_in_favour_of_newest_attempt():
    """Pinned explicitly: max returns the FIRST maximal element, so this only holds because the
    ranking iterates in reverse. On a tie the corrected prompt is the better prior — ADR-010
    calls attempt 3 refinement, not resampling."""
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=True, style=True),
        _attempt("job-1/s0-2.png", same=False, anatomy=True, style=True),
        Attempt(image_ref="job-1/s0-3.png", prompt="corrected 2", passed=False),
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(False, anatomy=True, style=True)])

    assert result["scenes"][0].final_image_ref == "job-1/s0-3.png"


def test_best_of_ranks_a_checked_failure_above_an_unchecked_attempt():
    """Unchecked sorts last (0,0,0,0,0,0,0,0,0). Promoting an unjudged image over a judged one would let
    a judge outage silently decide the page — invariant 4 says unchecked is never a pass."""
    scene = _two_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=False, style=False),
        _attempt("job-1/s0-2.png", same=None),
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), None, None)

    assert result["scenes"][0].final_image_ref == "job-1/s0-1.png"


def test_three_attempts_always_finalize_even_when_all_fail():
    """Spend-and-retry-economics: at most two regenerations per scene (3 attempts total). A real image ships."""
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=False),
        _attempt("job-1/s0-2.png", same=False, anatomy=False),
        Attempt(image_ref="job-1/s0-3.png", prompt="corrected 2", passed=False),
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(False, anatomy=False)])

    finalized = result["scenes"][0]
    assert finalized.final_image_ref is not None
    assert len(finalized.attempts) == 3
    assert all(a.passed is False for a in finalized.attempts)


def test_best_of_uses_the_verdict_written_this_pass_not_the_stale_one():
    """Ranking runs over `updated`, not scene.attempts. If it ranked the pre-fold list, attempt 2
    would carry no verdict, sort last, and attempt 1 would win every retry."""
    scene = _two_attempt_scene(
        _attempt("job-1/s0-1.png", same=False, anatomy=False, style=False),
        Attempt(image_ref="job-1/s0-2.png", prompt="corrected", passed=False),   # unjudged going in
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(True, anatomy=True)])

    assert result["scenes"][0].final_image_ref == "job-1/s0-2.png"


def test_the_second_pass_never_rewrites_attempt_ones_verdict():
    """consistency-checker invariant 3: only the last attempt is judged and mutated."""
    first = _attempt("job-1/s0-1.png", same=False, anatomy=False, style=False)
    scene = _two_attempt_scene(first, Attempt(image_ref="job-1/s0-2.png", prompt="corrected"))
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(True)])

    assert result["scenes"][0].attempts[0] == first


def test_the_returned_attempt_list_replaces_rather_than_appends():
    """len(updated) == len(scene.attempts). Appending here would let a scene reach three attempts
    and break ADR-010's at-most-one-regeneration rule."""
    scene = _two_attempt_scene(
        _attempt("job-1/s0-1.png", same=False),
        Attempt(image_ref="job-1/s0-2.png", prompt="corrected"),
    )
    result = _run(_state([scene], [_char("c0", "the dog")]), [_verdict(True)])

    assert len(result["scenes"][0].attempts) == 2


# --- route_next_scene (pure — no mocks) ---

def test_router_moderates_a_just_finalized_scene_before_drawing_the_next():
    """Spec §4c granularity (resolved 2026-08-13): the gate runs INSIDE the loop, so a book that
    is going to fail moderation fails two images in rather than eleven. s0 is drawn and unscreened
    while s1 is not drawn at all — screening s0 comes first."""
    state = _state([
        Scene(scene_id="s0", text_excerpt="0", final_image_ref="job-1/s0-1.png"),
        Scene(scene_id="s1", text_excerpt="1"),
    ])
    assert route_next_scene(state) == "output_mod"


def test_router_sends_an_unfinalized_scene_back_to_generate_scene_once_the_drawn_one_is_screened():
    """The other half of the pair above: nothing is owed to output_mod, so the loop continues.
    Without the `moderation_status is None` term this returns "output_mod" forever."""
    state = _state([
        Scene(scene_id="s0", text_excerpt="0", final_image_ref="job-1/s0-1.png", moderation_status="passed"),
        Scene(scene_id="s1", text_excerpt="1"),
    ])
    assert route_next_scene(state) == "generate_scene"


def test_router_sends_a_fully_finalized_book_to_output_mod():
    state = _state([Scene(scene_id="s0", text_excerpt="0", final_image_ref="job-1/s0-1.png")])
    assert route_next_scene(state) == "output_mod"


def test_router_sends_a_fully_screened_book_to_compose():
    state = _state([
        Scene(scene_id="s0", text_excerpt="0", final_image_ref="job-1/s0-1.png", moderation_status="passed"),
    ])
    assert route_next_scene(state) == "compose"


def test_router_sends_an_empty_scene_list_to_compose():
    """ADR-024: segment produced no scenes. The loop head must not enter a loop with no work.

    Destination moved from "output_mod" to "compose" when moderation moved into the loop: there is
    nothing for output_mod to screen, and compose raises "no scenes" either way — one hop earlier.
    """
    assert route_next_scene(_state([])) == "compose"


# --- route_after_check (pure — no mocks) ---

def test_route_after_check_sends_a_checked_failing_scene_to_regenerate():
    state = _state([_scene_with_attempt(characters_present=["c0"])])
    assert route_after_check(state) == "regenerate"


def test_route_after_check_sends_a_scene_with_no_attempts_to_generate_scene():
    """The ping-pong guard. Without the `scene.attempts` term this returns "regenerate", which
    raises, or — if it returned {} instead — loops until recursion_limit. A scene with no
    attempts belongs to generate_scene, and route_next_scene says so."""
    state = _state([Scene(scene_id="s0", text_excerpt="0")])
    assert route_after_check(state) == "generate_scene"


def test_route_after_check_sends_a_fully_finalized_book_to_output_mod():
    state = _state([Scene(scene_id="s0", text_excerpt="0", final_image_ref="job-1/s0-1.png")])
    assert route_after_check(state) == "output_mod"


def test_route_after_check_sends_an_empty_scene_list_to_compose():
    assert route_after_check(_state([])) == "compose"


def test_route_after_check_skips_finalized_scenes_when_selecting():
    """Same selection rule as every other node in the loop — the FIRST unfinalized scene."""
    state = _state([
        Scene(scene_id="s0", text_excerpt="0", final_image_ref="job-1/s0-1.png"),
        _scene_with_attempt("s1", "job-1/s1-1.png"),
    ])
    assert route_after_check(state) == "regenerate"


def test_the_per_scene_log_line_carries_uniqueness_and_the_prompt_version(caplog):
    """CC-5: a duplicated page in the finished book traces to a scene, an attempt, the verdict
    that let it through, AND the prompt version that produced the verdict."""
    import logging

    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])
    with caplog.at_level(logging.INFO):
        _run(state, [_verdict(True, unique=False)])

    assert "subjects_unique=False" in caplog.text
    assert "identity_prompt_version=4" in caplog.text


# --- The identity-attribute gate (prod job 483056e0: s3 and s4 shipped off-colour) ---

def test_wrong_colour_alone_fails_the_gate():
    """Prod job 483056e0 s3 passed with `['wrong_colour', 'wrong_clothing']` and s4 with four
    reasons: the judge caught the dragon's colour and the gate shrugged. A red dragon that comes
    back green is still `same_character=True`."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dragon")])
    result = _run(state, [_verdict(True, reasons=[FailureReason.wrong_colour])])

    assert result["scenes"][0].attempts[-1].passed is False
    assert result["scenes"][0].final_image_ref is None      # unfinalized → buys the one retry


def test_wrong_body_feature_alone_fails_the_gate():
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dragon")])
    result = _run(state, [_verdict(True, reasons=[FailureReason.wrong_body_feature])])

    assert result["scenes"][0].attempts[-1].passed is False


def test_wrong_clothing_alone_still_passes():
    """Deliberately NOT gated: a red sash reading differently under gouache lighting is a
    plausible false positive, and the cost of a false gate is a paid redraw."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])
    result = _run(state, [_verdict(True, reasons=[FailureReason.wrong_clothing])])

    assert result["scenes"][0].attempts[-1].passed is True


def test_wrong_style_alone_still_passes():
    """`style_match` stays record-and-rank (ADR-007) and so does its reason."""
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])
    result = _run(state, [_verdict(True, style=False, reasons=[FailureReason.wrong_style])])

    assert result["scenes"][0].attempts[-1].passed is True


def test_a_gating_reason_from_either_subject_fails_the_whole_scene():
    """Worst-wins: the fold unions failure_reasons, so one bad subject gates the page."""
    state = _state(
        [_scene_with_attempt(characters_present=["c0", "c1"])],
        [_char("c0", "the dog", "job-1/ref-c0.png"), _char("c1", "the dragon", "job-1/ref-c1.png")],
    )
    result = _run(state, [
        _verdict(True),
        _verdict(True, reasons=[FailureReason.wrong_colour]),
    ])

    assert result["scenes"][0].attempts[-1].passed is False


def test_a_third_attempt_that_still_fails_the_attribute_gate_is_finalized_anyway():
    """Spend-and-retry-economics caps the consistency retry at 2 (3 attempts total). The gate buys corrections, never an unbounded loop."""
    scene = _three_attempt_scene(
        _attempt("job-1/s0-1.png", same=True, reasons=[FailureReason.wrong_colour]),
        _attempt("job-1/s0-2.png", same=True, reasons=[FailureReason.wrong_colour]),
        Attempt(image_ref="job-1/s0-3.png", prompt="corrected 2", passed=False),
    )
    result = _run(_state([scene], [_char("c0", "the dragon")]), [
        _verdict(True, reasons=[FailureReason.wrong_colour]),
    ])

    assert result["scenes"][0].final_image_ref is not None


def test_rank_prefers_the_on_colour_attempt_when_the_higher_keys_tie():
    """The corrected redraw is only worth paying for if best-of can see the correction."""
    on_colour = _attempt("job-1/s0-2.png", same=True)
    off_colour = _attempt("job-1/s0-1.png", same=True, reasons=[FailureReason.wrong_colour])

    assert _rank(on_colour) > _rank(off_colour)


def test_rank_puts_the_attribute_gate_below_text_and_above_uniqueness():
    """Gating axes outrank the two record-only ones; within the gating axes a lettered page is
    worse than an off-colour one."""
    lettered = _attempt("job-1/s0-1.png", same=True, text=False)
    off_colour = _attempt("job-1/s0-2.png", same=True, reasons=[FailureReason.wrong_colour])
    duplicated = _attempt("job-1/s0-3.png", same=True, unique=False)

    assert _rank(duplicated) > _rank(off_colour) > _rank(lettered)


# --- C: an unchecked page names WHY it was unchecked (CC-5) ---

def test_the_log_distinguishes_no_subjects_from_a_judge_outage(caplog):
    no_subjects = _state([_scene_with_attempt(characters_present=[])], [])
    with caplog.at_level(logging.INFO):
        _run(no_subjects, [])

    assert "identity_available=True" in caplog.text

    caplog.clear()
    outage = _state(
        [_scene_with_attempt(characters_present=["c0"])],
        [_char("c0", "the dragon", "job-1/ref-c0.png")],
    )
    with caplog.at_level(logging.INFO):
        _run(outage, None, None)

    assert "identity_available=False" in caplog.text
    assert "scene_constraint_available=False" in caplog.text


def test_consistency_check_logs_visual_direction(caplog):
    scene = Scene(
        scene_id="s0",
        text_excerpt="Ana ran.",
        characters_present=["c0"],
        visual_direction="Ana runs toward the trees.",
        attempts=[Attempt(image_ref="job-1/s0-1.png", prompt="p", passed=False)],
    )
    state = StoryMemory(
        schema_version=CURRENT_SCHEMA_VERSION,
        story_id="job-123",
        classroom_id="dev-classroom",
        profile_id="dev-profile",
        input=Input(raw_text="x", redacted_text="x"),
        scenes=[scene],
    )
    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])
    with caplog.at_level(logging.INFO, logger="pipeline.consistency_check"), \
         patch("pipeline.consistency_check.judge_attempt", return_value=([], clean)):
        consistency_check(state)

    assert "visual_direction='Ana runs toward the trees.'" in caplog.text


def test_a_lowered_scene_attempt_cap_finalizes_on_the_first_concrete_failure(monkeypatch):
    """The corpus builder pays per draw, and at the ceiling the scene finalizes on its best-ranked
    attempt whether or not it passed. On syn-002 that made 11 of 16 scene draws pure cost: a page
    shipped either way. `research-corpus-operations` lets a build lower the cap so those draws are
    never bought; production keeps the spec'd 3. This is the same story as
    `test_node_defers_finalization_when_a_single_attempt_fails_the_gate`, with the cap at 1.
    """
    monkeypatch.setattr(settings, "max_scene_attempts", 1)
    state = _state([_scene_with_attempt(characters_present=["c0"])], [_char("c0", "the dog")])

    result = _run(state, [_verdict(False)])

    finalized = result["scenes"][0]
    assert finalized.final_image_ref is not None
    assert len(finalized.attempts) == 1
    assert finalized.attempts[-1].passed is False


def test_the_constraint_judge_is_given_the_original_scene_prompt_not_the_corrected_one():
    """ADR-047: correction clauses must not become checkable scene constraints.

    On a corrected retry `attempt.prompt` is `scene.prompt` plus clauses appended by
    `correct_prompt` — including `TEXT_CLAUSE` ("every surface in the picture is blank and
    unmarked"). Feeding that back in as the constraint list makes the judge check the page
    against the correction, so a house's windows and doors get reported as contradictions and
    the retry fails on the instruction that was meant to save it.
    """
    scene = Scene(
        scene_id="s0",
        text_excerpt="The dog ran past the house.",
        prompt="A dog runs past a house.",
        characters_present=["c0"],
        attempts=[
            Attempt(image_ref="job-1/s0-1.png", prompt="A dog runs past a house.", passed=False),
            Attempt(
                image_ref="job-1/s0-2.png",
                prompt="A dog runs past a house. every surface in the picture is blank and unmarked",
                passed=False,
            ),
        ],
    )
    state = _state([scene], [_char("c0", "Ana", "job-1/ref-c0.png")])
    clean = SceneConstraintVerdict(differences_observed="none", contradictions=[])

    with patch("pipeline.consistency_check.judge_attempt", return_value=(None, clean)) as spy:
        consistency_check(state)

    assert spy.call_args.args[2] == "A dog runs past a house."


def test_a_structured_contradiction_renders_to_one_contract_string():
    """ADR-049. The judge returns `Contradiction(subject, required, observed)`; the frozen contract
    field `Attempt.scene_contradictions` stays `list[str]`, so each object renders on the way in.

    The shape is the enforcement: a bare axis label like "Quill - framing: medium shot" — which the
    2026-09-02 syn-001 smoke run produced 5 times on attempts whose identity verdict was completely
    clean — cannot be expressed, because it has no `observed` to set against a `required`.
    """
    from pipeline.consistency_check import Contradiction

    composition = SceneConstraintVerdict(
        differences_observed="Bok-Bok has a face.",
        contradictions=[
            Contradiction(subject="Bok-Bok", required="no face", observed="has a face"),
        ],
    )
    state = _state_with_attempt()

    with patch("pipeline.consistency_check.judge_attempt", return_value=(None, composition)):
        result = consistency_check(state)

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.scene_contradictions == [
        "Bok-Bok: has a face, but the constraints require no face"
    ]
    assert attempt.passed is False


# --- judge-selector 05: the node on real StoryMemory, `providers.OpenAI` patched ---

_QWEN_URL = "http://qwen-judge.test:8000/v1"
_OPENROUTER_URL = "https://openrouter.ai/api/v1"
_GEMMA = "google/gemma-3-27b-it"


@pytest.fixture
def judge_settings(monkeypatch):
    monkeypatch.setattr(settings, "vlm_judge_model", _GEMMA)
    monkeypatch.setattr(settings, "judge_base_url", _OPENROUTER_URL)
    monkeypatch.setattr(settings, "qwen_judge_base_url", _QWEN_URL)
    monkeypatch.setattr(settings, "qwen_judge_api_key", "qwen-test-key")


def _completion(parsed):
    completion = MagicMock()
    completion.choices = [MagicMock(message=MagicMock(parsed=parsed, content=""))]
    return completion


def _routes(qwen_parse, gemma_identity=None):
    """A fake `OpenAI` that answers by `base_url`. Records `(base_url, model, schema)` per request.

    `qwen_parse` answers every Qwen request; OpenRouter answers identity with `gemma_identity`
    (raised when it is an exception) and the scene-constraint call with a clean verdict."""
    sent: list[tuple[str, str, type]] = []

    def openrouter(**kwargs):
        if kwargs["response_format"] is SceneConstraintVerdict:
            return _completion(SceneConstraintVerdict(differences_observed="none", contradictions=[]))
        if isinstance(gemma_identity, Exception):
            raise gemma_identity
        return _completion(gemma_identity or _verdict(True, differences="gemma looked"))

    def factory(**client_kwargs):
        client = MagicMock()
        answer = qwen_parse if client_kwargs["base_url"] == _QWEN_URL else openrouter

        def parse(**kwargs):
            sent.append((client_kwargs["base_url"], kwargs["model"], kwargs["response_format"]))
            return answer(**kwargs)

        client.chat.completions.parse.side_effect = parse
        return client

    return factory, sent


def _identity_then_constraint(sent: list) -> list:
    """Identity and constraint calls run together, so only each one's own order is defined."""
    return ([r for r in sent if r[2] is SceneVerdict]
            + [r for r in sent if r[2] is SceneConstraintVerdict])


def _qwen_answers(**kwargs):
    return _completion(_verdict(True, differences="qwen looked"))


def _check(state: StoryMemory, factory) -> dict:
    with patch("providers.OpenAI", side_effect=factory), \
         patch("pipeline.consistency_check.get_supabase_client", return_value=_supabase_returning_path_bytes()):
        return consistency_check(state)


def _qwen_state(choice: str = "qwen_finetuned") -> StoryMemory:
    return _state_with_attempt().model_copy(update={"judge_choice": choice})


def test_a_qwen_book_has_its_identity_answered_by_qwen_and_its_constraints_by_openrouter(judge_settings, caplog):
    """AC-12, AC-15, OD-02: only the identity call follows the choice."""
    factory, sent = _routes(_qwen_answers)
    with caplog.at_level(logging.INFO, logger="pipeline.consistency_check"):
        result = _check(_qwen_state(), factory)

    attempt = result["scenes"][0].attempts[-1]
    assert _identity_then_constraint(sent) == [
        (_QWEN_URL, "seed2_checkpoint140", SceneVerdict),
        (_OPENROUTER_URL, _GEMMA, SceneConstraintVerdict),
    ]
    assert attempt.identity_checks["c0"].judge_model == "seed2_checkpoint140"
    assert attempt.vlm_verdict.differences_observed == "Ana: qwen looked"
    assert "judge_model=seed2_checkpoint140" in caplog.text


def _connection_error(**kwargs):
    raise openai.APIConnectionError(request=httpx.Request("POST", _QWEN_URL))


def _timeout(**kwargs):
    raise TimeoutError("seed2_checkpoint140 did not answer within 90s (call abandoned)")


def _http_error(**kwargs):
    request = httpx.Request("POST", _QWEN_URL)
    raise openai.InternalServerError("boom", response=httpx.Response(500, request=request), body=None)


def _unparseable(**kwargs):
    return _completion(None)


@pytest.mark.parametrize("qwen_parse", [_connection_error, _timeout, _http_error, _unparseable])
def test_a_failed_qwen_call_is_answered_by_gemma_and_recorded(judge_settings, caplog, qwen_parse):
    """AC-16, SH-04: one Qwen attempt, then Gemma answers that subject and the book continues."""
    factory, sent = _routes(qwen_parse)
    with caplog.at_level(logging.INFO, logger="pipeline.consistency_check"):
        result = _check(_qwen_state(), factory)

    attempt = result["scenes"][0].attempts[-1]
    assert _identity_then_constraint(sent) == [
        (_QWEN_URL, "seed2_checkpoint140", SceneVerdict),
        (_OPENROUTER_URL, _GEMMA, SceneVerdict),
        (_OPENROUTER_URL, _GEMMA, SceneConstraintVerdict),
    ]
    assert attempt.identity_checks["c0"].judge_model == "google/gemma-3-27b-it"
    assert attempt.vlm_verdict.differences_observed == "Ana: gemma looked"
    assert attempt.passed is True
    assert "judge_model=google/gemma-3-27b-it" in caplog.text


def test_a_qwen_book_with_no_qwen_server_configured_is_answered_by_gemma(judge_settings, monkeypatch):
    """§4 'server destroyed': an unset URL is a failed Qwen call, never a crash."""
    monkeypatch.setattr(settings, "qwen_judge_base_url", None)
    factory, sent = _routes(_qwen_answers)
    result = _check(_qwen_state("qwen_base"), factory)

    assert [route for route, _, _ in sent] == [_OPENROUTER_URL, _OPENROUTER_URL]
    assert result["scenes"][0].attempts[-1].identity_checks["c0"].judge_model == "google/gemma-3-27b-it"


def test_when_qwen_and_the_gemma_retry_both_fail_identity_is_unavailable(judge_settings):
    """AC-17: today's outcome."""
    factory, sent = _routes(_connection_error, gemma_identity=RuntimeError("openrouter 500"))
    result = _check(_qwen_state(), factory)

    attempt = result["scenes"][0].attempts[-1]
    assert attempt.identity_checks is None
    assert attempt.vlm_verdict is None
    assert len(sent) == 3


def test_a_gemma_book_gets_no_extra_identity_attempt(judge_settings):
    """AC-14 at the node: a failed Gemma identity call is not retried, exactly as today."""
    factory, sent = _routes(_qwen_answers, gemma_identity=RuntimeError("openrouter 500"))
    result = _check(_state_with_attempt(), factory)

    assert _identity_then_constraint(sent) == [
        (_OPENROUTER_URL, _GEMMA, SceneVerdict),
        (_OPENROUTER_URL, _GEMMA, SceneConstraintVerdict),
    ]
    assert result["scenes"][0].attempts[-1].identity_checks is None


def test_a_gemma_book_records_gemma_as_the_identity_judge(judge_settings):
    factory, _ = _routes(_qwen_answers)
    result = _check(_state_with_attempt(), factory)

    assert result["scenes"][0].attempts[-1].identity_checks["c0"].judge_model == "google/gemma-3-27b-it"


def test_a_later_attempt_resumed_from_a_checkpoint_keeps_the_books_choice(judge_settings):
    """AC-18, SH-06: the choice rides on StoryMemory, so a checkpoint round-trip and a second
    attempt still route to Qwen."""
    state = _qwen_state("qwen_base")
    scene = state.scenes[0]
    second = scene.model_copy(update={"attempts": [*scene.attempts, Attempt(image_ref="job-1/s0-2.png", prompt="p")]})
    resumed = StoryMemory.model_validate(
        state.model_copy(update={"scenes": [second]}).model_dump(mode="json")
    )

    factory, sent = _routes(_qwen_answers)
    result = _check(resumed, factory)

    assert _identity_then_constraint(sent)[0] == (_QWEN_URL, "Qwen/Qwen3.5-9B", SceneVerdict)
    assert result["scenes"][0].attempts[-1].identity_checks["c0"].judge_model == "Qwen/Qwen3.5-9B"


# --- images the job already holds (run-timing spec AC-15) ----------------------------------------


def test_remember_judges_held_images_without_downloading():
    import providers
    fake = _supabase_returning_path_bytes()
    judge = _keyed_judge({_data_uri_of(b"ref"): _verdict()})
    with patch("pipeline.consistency_check.get_supabase_client", return_value=fake), \
         patch("pipeline.consistency_check.judge", side_effect=judge) as judge_mock, \
         providers.job_scope("job-1"):
        providers.remember_image("job-1/s0-1.png", b"scene")
        providers.remember_image("job-1/ref-c0.png", b"ref")
        identity, _ = judge_attempt("job-1/s0-1.png", [("Ana", "job-1/ref-c0.png")], "p")

    assert _downloaded(fake) == []
    assert identity == _by_gemma([_verdict()])
    identity_calls = [c for c in judge_mock.call_args_list if c.args[2] is SceneVerdict]
    assert [c.args[1] for c in identity_calls] == [[_data_uri_of(b"ref"), _data_uri_of(b"scene")]]


def test_remember_downloads_a_reference_once_per_job():
    import providers
    fake = _supabase_returning_path_bytes()
    judge = _keyed_judge({_uri("job-1/ref-c0.png"): _verdict()})
    with patch("pipeline.consistency_check.get_supabase_client", return_value=fake), \
         patch("pipeline.consistency_check.judge", side_effect=judge), \
         providers.job_scope("job-1"):
        judge_attempt("job-1/s0-1.png", [("Ana", "job-1/ref-c0.png")], "p")
        judge_attempt("job-1/s0-2.png", [("Ana", "job-1/ref-c0.png")], "p")

    assert _downloaded(fake).count("job-1/ref-c0.png") == 1


def test_remember_never_serves_an_earlier_draw():
    import providers
    fake = _supabase_returning_path_bytes()
    with patch("pipeline.consistency_check.get_supabase_client", return_value=fake), \
         patch("pipeline.consistency_check.judge", side_effect=_keyed_judge({})) as judge_mock, \
         providers.job_scope("job-1"):
        providers.remember_image("job-1/s0-1.png", b"first")
        providers.remember_image("job-1/s0-1.png", b"second")
        judge_attempt("job-1/s0-1.png", [], "p")
        providers.remember_image("job-1/s0-1.png", b"one")
        judge_attempt("job-1/s0-2.png", [], "p")

    shown = [c.args[1] for c in judge_mock.call_args_list]
    assert shown == [[_data_uri_of(b"second")], [_uri("job-1/s0-2.png")]]
    assert _downloaded(fake) == ["job-1/s0-2.png"]


def test_remember_does_nothing_outside_a_job():
    import providers
    fake = _supabase_returning_path_bytes()
    judge = _keyed_judge({_uri("job-1/ref-c0.png"): _verdict()})
    with patch("pipeline.consistency_check.get_supabase_client", return_value=fake), \
         patch("pipeline.consistency_check.judge", side_effect=judge):
        providers.remember_image("job-1/s0-1.png", b"scene")
        judge_attempt("job-1/s0-1.png", [("Ana", "job-1/ref-c0.png")], "p")
        judge_attempt("job-1/s0-1.png", [("Ana", "job-1/ref-c0.png")], "p")

    assert providers.remembered_image("job-1/s0-1.png") is None
    assert _downloaded(fake) == ["job-1/s0-1.png", "job-1/ref-c0.png"] * 2


# --- identity and scene-constraint checks together (run-timing spec AC-19 to AC-21) -------------


def test_together_identity_and_constraint_checks_run_at_the_same_time():
    import threading
    barrier = threading.Barrier(3, timeout=2)
    keyed = _keyed_judge({_uri("job-1/ref-c0.png"): _verdict(differences="dog"),
                          _uri("job-1/ref-c1.png"): _verdict(differences="cat")})

    def judge(*args, **kwargs):
        barrier.wait()
        return keyed(*args, **kwargs)

    with patch("pipeline.consistency_check.get_supabase_client", return_value=_supabase_returning_path_bytes()), \
         patch("pipeline.consistency_check.judge", side_effect=judge):
        identity, composition = judge_attempt(
            "job-1/s0.png", [("the dog", "job-1/ref-c0.png"), ("the cat", "job-1/ref-c1.png")], "p")

    assert identity == _by_gemma([_verdict(differences="dog"), _verdict(differences="cat")])
    assert composition == _CLEAN


_TWO = [("Ana", "job-1/ref-c0.png"), ("Bo", "job-1/ref-c1.png")]


def _judged(judge) -> tuple:
    with patch("pipeline.consistency_check.get_supabase_client", return_value=_supabase_returning_path_bytes()), \
         patch("pipeline.consistency_check.judge", side_effect=judge):
        return judge_attempt("job-1/s0-1.png", _TWO, "p")


def test_together_one_failed_identity_call_leaves_identity_unchecked_and_keeps_composition():
    identity, composition = _judged(_keyed_judge({
        _uri("job-1/ref-c0.png"): RuntimeError("identity unavailable"),
        _uri("job-1/ref-c1.png"): _verdict(differences="Bo"),
    }))
    assert identity is None
    assert composition == _CLEAN


def test_together_failed_composition_keeps_identities_in_subject_order():
    identity, composition = _judged(_keyed_judge({
        _uri("job-1/ref-c0.png"): _verdict(differences="Ana"),
        _uri("job-1/ref-c1.png"): _verdict(differences="Bo"),
    }, RuntimeError("composition unavailable")))
    assert identity == _by_gemma([_verdict(differences="Ana"), _verdict(differences="Bo")])
    assert composition is None


def test_together_a_qwen_failure_falls_back_to_gemma_for_that_subject_only(judge_settings):
    def judge(prompt, images, schema, choice=None, **kwargs):
        if schema is SceneConstraintVerdict:
            return _CLEAN
        if choice == "qwen_finetuned" and images[0] == _uri("job-1/ref-c0.png"):
            raise TimeoutError("qwen did not answer")
        return _verdict(differences=f"{images[0][-8:]} by {choice or 'gemma'}")

    with patch("pipeline.consistency_check.get_supabase_client", return_value=_supabase_returning_path_bytes()), \
         patch("pipeline.consistency_check.judge", side_effect=judge):
        identity, _ = judge_attempt("job-1/s0-1.png", _TWO, "p", judge_choice="qwen_finetuned")

    assert identity == [
        (_verdict(differences=f"{_uri('job-1/ref-c0.png')[-8:]} by gemma"), _GEMMA),
        (_verdict(differences=f"{_uri('job-1/ref-c1.png')[-8:]} by qwen_finetuned"), "seed2_checkpoint140"),
    ]


def test_together_the_same_answers_give_the_same_attempt():
    state = _state(
        [_scene_with_attempt(characters_present=["c0", "c1"])],
        [_char("c0", "Ana", "job-1/ref-c0.png"), _char("c1", "Bo", "job-1/ref-c1.png")],
    )
    judge = _keyed_judge({
        _uri("job-1/ref-c0.png"): _verdict(False, reasons=[FailureReason.wrong_colour], differences="Ana"),
        _uri("job-1/ref-c1.png"): _verdict(False, reasons=[FailureReason.wrong_species], differences="Bo"),
    })
    attempts = []
    for _ in range(2):
        with patch("pipeline.consistency_check.get_supabase_client", return_value=_supabase_returning_path_bytes()), \
             patch("pipeline.consistency_check.judge", side_effect=judge):
            attempts.append(consistency_check(state)["scenes"][0].attempts[-1])

    assert attempts[0] == attempts[1]
    assert attempts[0].passed is False
    assert attempts[0].failure_reasons == [FailureReason.wrong_colour, FailureReason.wrong_species]
    assert attempts[0].vlm_verdict.differences_observed == "Ana: Ana\nBo: Bo"


def test_together_every_judge_call_logs_the_job_id(caplog, judge_settings):
    """AC-22: timing lines from the added threads still carry the job."""
    import providers
    caplog.set_level(logging.INFO, logger="providers")
    factory, _ = _routes(_qwen_answers)
    with patch("providers.OpenAI", side_effect=factory), \
         patch("pipeline.consistency_check.get_supabase_client", return_value=_supabase_returning_path_bytes()), \
         providers.job_scope("job-7"):
        judge_attempt("job-7/s0-1.png", [("Ana", "job-7/ref-c0.png"), ("Bo", "job-7/ref-c1.png")], "p")

    lines = [r.getMessage() for r in caplog.records
             if r.name == "providers" and r.getMessage().startswith("provider_call")]
    assert len(lines) == 3
    assert all("job_id=job-7 " in line and "kind=judge " in line for line in lines)

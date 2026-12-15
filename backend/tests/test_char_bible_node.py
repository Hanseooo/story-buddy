import logging
import re
from unittest.mock import MagicMock, patch

import pytest

from app.config import STYLE_PRESETS
from contracts.story_memory import CURRENT_SCHEMA_VERSION, Character, CharacterDescription, Cost, Input, RefVerdict, Scene, StoryMemory, Style
from pipeline.char_bible import (
    HUMANOID_CLOTHING_CLAUSE,
    NON_HUMAN_NEGATIVE,
    REFERENCE_NEGATIVE,
    best_draw,
    char_bible,
    mint_reference,
    reference_prompt,
)



FRAG = "flat cel-shaded cartoon, thick clean black outlines"
DRAWS = [b"draw-1-bytes", b"draw-2-bytes", b"draw-3-bytes"]


def _verdict(matches: bool, attributes: list[str] | None = None) -> RefVerdict:
    """A SELF-CONSISTENT judge: the list and the boolean agree. Post-ADR-034 only the list is
    read, so `matches` alone would no longer decide anything — the tests below say "a failing
    draw" and must keep meaning it. The verdict where the two DISAGREE is the production bug,
    and it is constructed explicitly in its own test rather than reachable from this helper."""
    return RefVerdict(
        differences_observed="the scarf is blue, not red",
        contradictions=[] if matches else ["the scarf is blue, the description says red"],
        matches_description=matches,
        attributes_present=attributes or [],
    )


def _contradicting(attributes: list[str], contradictions: list[str]) -> RefVerdict:
    """A failing verdict whose two lists vary independently — the only way to see which one
    `best_draw` actually ranks on."""
    return RefVerdict(
        differences_observed="the scarf is blue, not red",
        contradictions=contradictions,
        matches_description=False,
        attributes_present=attributes,
    )


def _lettered(contradictions: list[str], attributes: list[str] | None = None) -> RefVerdict:
    """A draw whose only new defect is text on the canvas. `contradictions` varies independently
    so the KEY ORDER is what the tests below observe, not a coincidence of two aligned axes."""
    return RefVerdict(
        differences_observed="a word is lettered across the burrow door",
        contradictions=contradictions,
        matches_description=not contradictions,
        attributes_present=attributes or [],
        text_free=False,
    )


# --- best_draw (pure) ---

def test_best_draw_ranks_on_contradiction_count_first():
    """ADR-034: fewest contradictions wins even when it shows the FEWEST attributes.

    Index 1 contradicts once and shows one attribute; index 0 contradicts three times and shows
    three. Under the pre-ADR-034 key (attributes only) index 0 won — best-of shipped the draw
    that got more things wrong because it also got more things listed.
    """
    verdicts = [
        _contradicting(["a", "b", "c"], ["c1", "c2", "c3"]),
        _contradicting(["a"], ["c1"]),
        _contradicting(["a", "b"], ["c1", "c2"]),
    ]
    assert best_draw(verdicts) == 1


def test_best_draw_prefers_the_text_free_draw_when_contradiction_counts_tie():
    """lettering-suppression §4.2: text_free sits behind contradictions and AHEAD of
    attributes_present. Index 1 letters and shows three attributes; index 0 is clean and shows
    one. attributes_present is documented as noisy (ADR-034), so the clean draw must win."""
    verdicts = [
        _contradicting(["a"], ["c1"]),
        _lettered(["c1"], ["a", "b", "c"]),
    ]
    assert best_draw(verdicts) == 0


def test_best_draw_still_prefers_fewer_contradictions_over_text_free():
    """§6 test 7 — the key order is load-bearing. A draw that contradicts the child's own
    description is worse than one with a sign in it: the first is the wrong character, the second
    is the right character in a marked room."""
    verdicts = [
        _contradicting(["a", "b"], ["c1", "c2"]),   # clean of text, contradicts twice
        _lettered(["c1"], ["a", "b"]),              # letters, contradicts once
    ]
    assert best_draw(verdicts) == 1


def test_best_draw_breaks_equal_contradictions_on_attributes_present_length():
    """Spec §4, demoted to a tiebreak by ADR-034: equal contradiction counts, attribute lengths
    1, 3, 2 → index 1."""
    verdicts = [
        _verdict(False, ["a"]),
        _verdict(False, ["a", "b", "c"]),
        _verdict(False, ["a", "b"]),
    ]
    assert best_draw(verdicts) == 1


def test_best_draw_breaks_ties_toward_the_earliest_draw():
    """Spec §4: ties → earliest draw. Lengths 2, 2, 2 → index 0."""
    verdicts = [_verdict(False, ["a", "b"]) for _ in range(3)]
    assert best_draw(verdicts) == 0


def test_best_draw_returns_zero_when_every_verdict_is_empty():
    """Spec §4 edge case: all attributes_present empty → 0. Deterministic, never arbitrary."""
    verdicts = [_verdict(False), _verdict(False), _verdict(False)]
    assert best_draw(verdicts) == 0


# --- reference_prompt (pure) ---

def test_reference_prompt_omits_character_name_for_fresh_physical_identity():
    description = CharacterDescription(
        species="robot",
        colours=["silver"],
        body_features=[
            "small box-shaped metal body with short hinged limbs",
            "rounded metal head with two blue LED lenses",
        ],
        clothing=[],
    )

    prompt = reference_prompt(description, "Leo", STYLE_PRESETS["gouache"])

    assert "Leo" not in prompt
    for value in [
        "robot",
        "silver",
        "small box-shaped metal body with short hinged limbs",
        "rounded metal head with two blue LED lenses",
    ]:
        assert value in prompt


def test_mint_reference_gives_draw_and_judge_the_same_name_free_axes():
    description = CharacterDescription(
        species="robot",
        colours=["silver"],
        body_features=[
            "small box-shaped metal body with short hinged limbs",
            "rounded metal head with two blue LED lenses",
        ],
    )

    (_, _, draws), t2i, judge_mock, _ = _mint(
        [_verdict(True)],
        description=description,
        name="Leo",
        style_fragment=STYLE_PRESETS["gouache"],
    )

    draw_prompt = t2i.call_args.args[0]
    judge_prompt = judge_mock.call_args.args[0]

    assert draws == 1
    assert "Leo" not in draw_prompt
    assert "Leo" not in judge_prompt
    for value in description.body_features:
        assert value in draw_prompt
        assert value in judge_prompt


def test_reference_prompt_contains_the_identity_projection_but_not_notes():
    description = CharacterDescription(
        species="dog",
        colours=["orange"],
        body_features=["three eyes"],
        clothing=["a red scarf"],
        notes="always smiling",
    )
    prompt = reference_prompt(description, "the orange dog", FRAG)
    for axis in ["dog", "orange", "three eyes", "a red scarf"]:
        assert axis in prompt
    assert "always smiling" not in prompt


@pytest.mark.parametrize("placeholder", ["none", "unknown", "unspecified", "neutral", " NONE ", ""])
def test_reference_prompt_replaces_placeholder_visual_values_with_the_safe_floor(placeholder):
    description = CharacterDescription(
        species="human",
        colours=[placeholder],
        body_features=[placeholder],
        clothing=[placeholder],
    )

    prompt = reference_prompt(description, "Andres", FRAG)

    assert "friendly children's picture-book character" in prompt
    assert "age-appropriate clothing" in prompt
    if placeholder.strip():
        assert placeholder.strip().casefold() not in prompt.casefold()


def test_mint_reference_scrubs_placeholder_axes_from_draw_and_judge_prompts():
    description = CharacterDescription(
        species="human",
        colours=["unspecified"],
        body_features=["none"],
        clothing=["unknown"],
    )

    (_, _, draws), t2i, judge_mock, _ = _mint(
        [_verdict(True)], description=description, name="Andres"
    )

    assert draws == 1
    assert "unspecified" not in t2i.call_args.args[0].lower()
    assert "none" not in t2i.call_args.args[0].lower()
    assert "unknown" not in t2i.call_args.args[0].lower()
    assert "unspecified" not in judge_mock.call_args.args[0].lower()
    assert "none" not in judge_mock.call_args.args[0].lower()
    assert "unknown" not in judge_mock.call_args.args[0].lower()


def test_reference_prompt_floors_to_the_character_name_on_an_empty_description():
    """Spec §4: CharacterDescription is all-Optional, so a fully empty one is contract-legal
    (a resumed pre-story-analyzer checkpoint could carry one). The prompt floors to the name."""
    prompt = reference_prompt(CharacterDescription(), "the orange dog", FRAG)
    assert "The character is the orange dog," in prompt


def test_species_only_legacy_description_stays_name_free():
    prompt = reference_prompt(
        CharacterDescription(species="robot"),
        "Leo",
        STYLE_PRESETS["gouache"],
    )

    assert "Leo" not in prompt
    assert "robot" in prompt
    assert "friendly children's picture-book character" in prompt


def test_fully_empty_legacy_projection_uses_name_and_logs_only_id_and_boolean(caplog):
    with caplog.at_level(logging.INFO, logger="pipeline.char_bible"):
        (_, _, draws), t2i, _, _ = _mint(
            [_verdict(True)],
            description=CharacterDescription(),
            name="Leo",
            style_fragment=STYLE_PRESETS["gouache"],
        )

    assert draws == 1
    assert "Leo" in t2i.call_args.args[0]
    assert "legacy_name_fallback=True" in caplog.text
    assert "c0" in caplog.text
    assert "Leo" not in caplog.text
    assert "prompt" not in caplog.text.lower()


# --- visually-thin descriptions (2026-08-11) ---

def test_reference_prompt_enriches_a_description_with_no_visual_axis():
    """A legacy checkpoint or model miss can leave all three appearance axes empty — prod job
    4cb31620 (2026-08-11) drew c0 from "the narrator, girl, the protagonist". Every page of the
    book inherits that reference, so the generator needs *something* to draw beyond a role noun.

    Triggered on the appearance axes, NOT on len(populated): c0 had species and notes but no
    colours, body features, or clothing.
    """
    prompt = reference_prompt(CharacterDescription(species="girl", notes="the protagonist"), "the narrator", FRAG)

    assert "girl" in prompt
    assert "the narrator" not in prompt
    assert "the protagonist" not in prompt
    assert "friendly children's picture-book character" in prompt


@pytest.mark.parametrize("description", [
    CharacterDescription(species="dog", colours=["orange"]),
    CharacterDescription(species="dog", body_features=["three eyes"]),
    CharacterDescription(species="dog", clothing=["a red scarf"]),
])
def test_reference_prompt_leaves_a_description_with_any_visual_axis_alone(description):
    """One drawable attribute is enough. Enriching on top of it would dilute the story's own
    detail, which is the thing the reference exists to preserve."""
    assert "friendly children's picture-book character" not in reference_prompt(description, "the dog", FRAG)


def test_enrichment_reaches_the_draw_prompt_but_never_the_judge_prompt():
    """THE load-bearing property of this whole approach. `_describe` is deliberately shared so
    the two prompts cannot drift into describing different characters; this is the one sanctioned
    exception, and it is one-directional.

    If the enrichment reached the judge it would become a *stated* attribute, and the judge
    (which checks contradiction of stated attributes) would start failing draws over invented
    detail — reintroducing the exact bug the 2026-08-11 rewording fixed, from the other end.
    ADR-028 must keep measuring the generator against the STORY, never against our filler.
    """
    thin = CharacterDescription(species="girl", notes="the protagonist")
    _, t2i_mock, judge_mock, _ = _mint([_verdict(True)], description=thin, name="the narrator")

    draw_prompt = t2i_mock.call_args.args[0]
    judge_prompt = judge_mock.call_args.args[0]

    assert "friendly children's picture-book character" in draw_prompt
    assert "friendly children's picture-book character" not in judge_prompt
    # Narrative notes are excluded from both prompts; the draw-only filler is the sole divergence.
    assert "girl" in draw_prompt
    assert "girl" in judge_prompt
    assert "the narrator" not in draw_prompt
    assert "the narrator" not in judge_prompt
    assert "the protagonist" not in judge_prompt
    assert "the protagonist" not in draw_prompt


# --- non-humanoid subjects (2026-08-11) ---

def test_reference_prompt_does_not_order_a_humanoid_pose():
    """"standing, facing forward" is a HUMAN pose instruction, and this prompt sent it for every
    character including the ones with no legs. Prod job 4cb31620 (2026-08-11) drew c1 — "the
    star" — as a smiling mascot with arms and legs, and the judge correctly failed it.

    The pose ask is the half of that failure we authored: a text-to-image model told to draw a
    star "standing" has to invent legs to comply. "shown in full" asks for the same framing (the
    thing the reference actually needs) without asserting an anatomy.
    """
    assert "standing" not in reference_prompt(CharacterDescription(species="star"), "the star", FRAG)


def test_reference_prompt_branches_clothing_clause_on_is_humanoid():
    """ADR-043: only humanoid characters get the torso clothing clause in positive prompt."""
    human_prompt = reference_prompt(CharacterDescription(species="girl", is_humanoid=True), "the girl", FRAG)
    assert HUMANOID_CLOTHING_CLAUSE in human_prompt
    assert "not a person" not in human_prompt

    non_human_prompt = reference_prompt(CharacterDescription(species="star", is_humanoid=False), "the star", FRAG)
    assert HUMANOID_CLOTHING_CLAUSE not in non_human_prompt
    assert "not a person" not in non_human_prompt


def test_reference_prompt_excludes_narrative_notes_from_a_human_identity():
    """A role note is not an instruction to draw its story object into the canonical portrait."""
    described = CharacterDescription(
        species="human",
        colours=["warm brown skin"],
        body_features=["round face"],
        clothing=["yellow shirt"],
        notes="The protagonist who builds and names the robot",
    )

    prompt = reference_prompt(described, "Mina", FRAG)

    assert "human" in prompt
    assert "builds and names the robot" not in prompt
    assert "robot" not in prompt


# --- lettering and scenery (2026-08-13) ---

def test_the_positive_prompt_never_utters_a_word_the_negative_prompt_suppresses():
    """The general form of the "Reference;" bug, and the reason it is a test rather than a note:
    it recurred DURING the fix. A draft of the clause above read "the whole of it inside the
    frame", and the very next draw of a rabbit came back sitting inside a drawn border — with
    "frame" already sitting in REFERENCE_NEGATIVE, two lines away.

    Qwen-Image renders what the positive prompt says. A term in both channels is not belt and
    braces, it is a contradiction the positive side wins, so the negative list doubles as a list of
    words this prompt may not use. Word-boundary matched, or "ground" would fire on "background".
    """
    prompt = reference_prompt(CharacterDescription(species="dog", colours=["orange"]), "the dog", FRAG)
    said = [
        term for term in REFERENCE_NEGATIVE.split(", ")
        if re.search(rf"\b{re.escape(term)}\b", prompt, re.IGNORECASE)
    ]
    assert said == []


def test_reference_prompt_never_names_the_artifact_it_is_asking_for():
    """Measured 2026-08-13: the draw for "the monster - monster; purple; tiny, lost" came back
    with the word **"Reference;"** lettered across the top in the style's own font.

    Nothing hallucinated it. `REFERENCE_PROMPT` opened "A single character reference of one
    character", and Qwen-Image renders text *by design* — hand it a noun that names a kind of
    document and it draws the document, title and all. `providers.NEGATIVE_PROMPT` already lists
    "text, letters, words, labels, captions" and did not stop it, because a negative prompt
    subtracts a tendency and cannot outvote a word sitting in the positive prompt.

    "character reference" also carries the model-sheet prior: in training data that phrase means
    a sheet with a name plate, a turnaround and colour swatches. We were asking for the artifact
    whose defining feature is the label we then asked not to have.

    So the prompt describes the PICTURE and never names the document. Asserted case-insensitively
    on the whole prompt, subject included — a child's character can be called anything, but our
    own framing must never contribute the word.
    """
    prompt = reference_prompt(CharacterDescription(species="monster", colours=["purple"]), "the monster", FRAG)
    assert "reference" not in prompt.lower()


def test_reference_prompt_states_its_background_positively_instead_of_negating():
    """The same 2026-08-13 draws put a wall/floor horizon and a cast shadow behind the monster and
    behind Bolt, under a prompt whose tail read "No other characters, no scenery, no text, no
    border". `providers.py`'s NEGATIVE_PROMPT comment already recorded this lesson for the style
    presets: a `no <term>` clause in a positive prompt competes with the thing the model is best
    at, and loses. It was still being written here.

    A room half-drawn behind a character reference is how a bed ends up behind a girl whose story
    happens at bedtime — and every scene inherits this image, so it is a per-book defect, not a
    per-page one. The prohibitions move to REFERENCE_NEGATIVE, which rides the channel that works.
    """
    prompt = reference_prompt(CharacterDescription(species="dog"), "the dog", FRAG)
    assert "no scenery" not in prompt
    assert "No other characters" not in prompt


def test_reference_prompt_asks_for_a_full_shot_without_asserting_an_anatomy():
    """Two framing phrasings were measured being ignored for human subjects on 2026-08-13 —
    "shown in full" cropped a girl at the chest, "drawn in full with nothing cropped" cropped her
    at the waist — while the monster and the robot came back whole both times. `clothing` is one of
    the four judged axes and every scene inherits this image, so a waist-up reference silently
    drops the story's own detail from the whole book.

    The escalation is a framing term plus the matching REFERENCE_NEGATIVE entries, NOT "full body"
    or "head to toe": the 2026-08-11 lesson that killed "standing" applies to any phrasing that
    hands a star a pair of legs to comply with.
    """
    prompt = reference_prompt(CharacterDescription(species="star"), "the star", FRAG)
    assert "full shot" in prompt
    for anatomical in ["full body", "full-body", "head to toe", "standing"]:
        assert anatomical not in prompt.lower()
    assert "cropped limbs" in REFERENCE_NEGATIVE


def test_reference_prompt_asks_for_an_angled_view_not_a_head_on_one():
    """Head-on is the worst view of a snouted or long-bodied subject: foreshortening hides the
    snout, neck, tail and wing profile, so the reference anchors least of the character it matters
    most for. Prod job 483056e0's dragon came back front-facing and all 9 pages inherited it.

    Unconditional, like the non-human clause and for the same reason — a "has a snout" test is the
    species word list `test_reference_prompt_guards_against_anthropomorphising_a_non_human_subject`
    already rejects, and it would be wrong on "the star" first, which has no face to turn.

    "three-quarter view" is deliberately not the phrasing: REFERENCE_NEGATIVE spends four terms
    suppressing the model-sheet prior that phrase carries. The overshoot — a turn that runs all the
    way to a back view — is subtracted on the negative channel instead, which is where framing moves.
    """
    for species in ["dragon", "girl", "star"]:
        prompt = reference_prompt(CharacterDescription(species=species), f"the {species}", FRAG)
        assert "slight angle" in prompt
        assert "facing forward" not in prompt
    assert "back view" in REFERENCE_NEGATIVE


def test_the_reference_draw_suppresses_scenery_through_the_negative_prompt():
    """The positive prompt says what the picture IS; REFERENCE_NEGATIVE says what a reference must
    never accrete. It is passed per call rather than added to `providers.NEGATIVE_PROMPT` because
    `text_to_image` is also `generate_scene`'s no-reference fallback (`generate_scene.py:57`), and
    a scene needs the scenery this suppresses.
    """
    _, t2i_mock, _, _ = _mint([_verdict(True)], description=CharacterDescription(is_humanoid=True))
    assert t2i_mock.call_args.kwargs["negative_extra"] == REFERENCE_NEGATIVE


def test_non_human_reference_draw_suppresses_human_features_in_negative_prompt():
    """ADR-043: is_humanoid=False appends NON_HUMAN_NEGATIVE to negative_extra."""
    _, t2i_mock, _, _ = _mint([_verdict(True)], description=CharacterDescription(species="robot", is_humanoid=False))
    assert t2i_mock.call_args.kwargs["negative_extra"] == f"{REFERENCE_NEGATIVE}, {NON_HUMAN_NEGATIVE}"


def test_the_humanoid_clothing_guard_never_reaches_the_judge_prompt():
    """Same one-directional rule the thin-description filler follows, for the same reason.

    Structural today — the clause lives in reference_prompt and the judge is built from
    JUDGE_PROMPT — but asserted anyway, because "obviously separate" is exactly what the shared
    `_describe` helper was before it started leaking.
    """
    _, t2i_mock, judge_mock, _ = _mint(
        [_verdict(True)], description=CharacterDescription(species="girl", is_humanoid=True), name="the girl"
    )
    assert HUMANOID_CLOTHING_CLAUSE in t2i_mock.call_args.args[0]
    assert HUMANOID_CLOTHING_CLAUSE not in judge_mock.call_args.args[0]


def test_reference_prompt_always_contains_the_style_fragment():
    """ADR-022: style rides the reference, so the fragment is never optional in this prompt."""
    assert FRAG in reference_prompt(CharacterDescription(), "the orange dog", FRAG)
    assert FRAG in reference_prompt(CharacterDescription(species="dog"), "the orange dog", FRAG)



# --- mint_reference (effect boundary) ---

def _mint(judge_side_effect, images=None, description=None, name="the orange dog", style_fragment=FRAG):
    """Runs mint_reference with all three effects patched.

    Returns (result, text_to_image_mock, judge_mock, fake_supabase).
    """
    fake_supabase = MagicMock()
    with patch("pipeline.char_bible.text_to_image", side_effect=list(images or DRAWS)) as t2i, \
         patch("pipeline.char_bible.judge", side_effect=judge_side_effect) as judge_mock, \
         patch("pipeline.char_bible.get_supabase_client", return_value=fake_supabase):
        result = mint_reference(
            description or CharacterDescription(species="dog", colours=["orange"]),
            name,
            style_fragment,
            "story-1",
            "c0",
        )
    return result, t2i, judge_mock, fake_supabase


def _uploaded_bytes(fake_supabase) -> bytes:
    return fake_supabase.storage.from_.return_value.upload.call_args.args[1]


def _uploaded_path(fake_supabase) -> str:
    return fake_supabase.storage.from_.return_value.upload.call_args.args[0]


def test_mint_reference_accepts_a_passing_first_draw():
    """Spec §6: one text_to_image call, one judge call, verdict returned unchanged."""
    passing = _verdict(True, ["dog", "orange"])
    (path, verdict, draws), t2i, judge_mock, supabase = _mint([passing])

    assert t2i.call_count == 1
    assert judge_mock.call_count == 1
    assert verdict is passing
    assert draws == 1


def test_mint_reference_rejects_a_lettered_draw_and_redraws():
    """§6 test 4 / §4.2. The reference is the higher-value catch: char_bible mints ONE canonical
    image per character and every page inherits it, so a lettered reference letters the book.
    No contradictions at all here — text alone must be enough to burn a draw."""
    (_, verdict, draws), t2i, _, supabase = _mint([_lettered([]), _verdict(True, ["dog"])])

    assert t2i.call_count == 2
    assert draws == 2
    assert verdict.text_free is True
    assert _uploaded_bytes(supabase) == b"draw-2-bytes"


def test_mint_reference_accepts_a_clean_text_free_first_draw_on_the_spot():
    """§6 test 5: the unchanged path, asserted so the new gate cannot silently swallow it.
    `_verdict` defaults text_free to True, which is the same default a v3 checkpoint carries."""
    passing = _verdict(True, ["dog"])
    (path, verdict, draws), t2i, judge_mock, supabase = _mint([passing])

    assert (t2i.call_count, judge_mock.call_count, draws) == (1, 1, 1)
    assert verdict is passing
    assert draws == 1
    assert _uploaded_bytes(supabase) == b"draw-1-bytes"
    assert path == "story-1/ref-c0-1.png"


def test_mint_reference_rejects_a_draw_whose_verdict_declares_a_contradiction():
    """ADR-034: acceptance is derived from `contradictions`, never asked for as a boolean.

    The verbatim shape from prod job b9506307 (2026-08-11), character c1 "the star": the judge
    wrote "This is a contradiction" and set the boolean to TRUE. ADR-004's ordering worked — the
    reason WAS emitted first — and the gate accepted it anyway, because ordering makes the model
    reason before it scores, not score in line with its reasoning. Every scene then carried a
    description its own reference contradicts (#23's star branch).
    """
    inconsistent = RefVerdict(
        differences_observed=(
            "The description states the star is 'tiny', but the image depicts the star as a "
            "significant size relative to the image frame. This is a contradiction."
        ),
        contradictions=["the image draws the star large; the description states it is tiny"],
        matches_description=True,
        attributes_present=["star", "glowing"],
    )
    (_, verdict, draws), t2i, _, supabase = _mint([inconsistent, _verdict(True, ["star"])])

    assert t2i.call_count == 2          # the boolean did NOT end the loop
    assert draws == 2
    assert verdict.contradictions == []
    assert _uploaded_bytes(supabase) == b"draw-2-bytes"


def test_mint_reference_rerolls_until_a_draw_passes():
    """Spec §6: fail → fail → pass yields 3 draws, and the THIRD image's bytes are uploaded."""
    (_, verdict, draws), t2i, _, supabase = _mint(
        [_verdict(False), _verdict(False), _verdict(True, ["dog"])]
    )

    assert t2i.call_count == 3
    assert draws == 3
    assert verdict.matches_description is True
    assert _uploaded_bytes(supabase) == b"draw-3-bytes"


def test_mint_reference_best_of_uploads_the_draw_with_most_attributes_present():
    """Spec §6 exhaustion best-of: attributes_present lengths 1, 3, 2 → the SECOND draw wins.
    Guards the ranking key."""
    (_, verdict, draws), _, _, supabase = _mint([
        _verdict(False, ["a"]),
        _verdict(False, ["a", "b", "c"]),
        _verdict(False, ["a", "b"]),
    ])

    assert _uploaded_bytes(supabase) == b"draw-2-bytes"
    assert draws == 3
    # A FAILING verdict is persisted — loud, never a placeholder, never a failed job (ADR-010).
    assert verdict.matches_description is False


def test_mint_reference_best_of_ties_go_to_the_earliest_draw():
    """Spec §6: lengths 2, 2, 2 → the FIRST draw's bytes are uploaded."""
    (_, _, _), _, _, supabase = _mint([
        _verdict(False, ["a", "b"]),
        _verdict(False, ["c", "d"]),
        _verdict(False, ["e", "f"]),
    ])

    assert _uploaded_bytes(supabase) == b"draw-1-bytes"


def test_mint_reference_never_draws_more_than_three_times():
    """Spec §6 cap (ADR-028): never more than 3 text_to_image calls, however many verdicts fail."""
    (_, _, draws), t2i, _, _ = _mint([_verdict(False) for _ in range(3)])

    assert t2i.call_count == 3
    assert draws == 3


def test_mint_reference_retries_the_judge_once_on_the_image_it_already_paid_for():
    """ADR-050 Decision 1. `gemma-3-27b-it` stalled on BOTH references of the 2026-09-02 smoke run
    and `corpus-smoke-b` shipped two `ref_verdict: null` references nobody looked at; every page
    then inherited a rooster with a face the spec says it does not have. The image is already
    drawn and paid for, so a second judge call draws nothing — one transient raise must not cost
    the whole gate."""
    passing = _verdict(True, ["dog", "orange"])
    (_, verdict, draws), t2i, judge_mock, _ = _mint([RuntimeError("openrouter 500"), passing])

    assert verdict is passing
    assert judge_mock.call_count == 2
    assert t2i.call_count == 1, "the retry judges the image in hand — it must not redraw"
    assert draws == 1


def test_mint_reference_degrades_to_a_null_verdict_when_the_judge_fails():
    """Spec §4 two-policies table: the artifact exists and is paid for, only the CHECK failed.
    Accept the draw, return None, and STOP re-rolling — exactly one text_to_image call.

    ADR-050 Decision 2 leaves this terminal behaviour alone and only makes it rarer: the draw
    still ships unchecked once the retry has also raised."""
    (path, verdict, draws), t2i, judge_mock, supabase = _mint(RuntimeError("openrouter 500"))

    assert verdict is None
    assert draws == 1
    assert t2i.call_count == 1
    assert judge_mock.call_count == 2
    assert path == "story-1/ref-c0-1.png"
    assert _uploaded_bytes(supabase) == b"draw-1-bytes"


def test_mint_reference_propagates_a_text_to_image_failure():
    """Spec §6 (guards ADR-025 Decision 1): no artifact exists, so there is nothing to ship.
    The exception propagates and the job fails. No node-level retry."""
    fake_supabase = MagicMock()
    with patch("pipeline.char_bible.text_to_image", side_effect=RuntimeError("fal 503")), \
         patch("pipeline.char_bible.judge") as judge_mock, \
         patch("pipeline.char_bible.get_supabase_client", return_value=fake_supabase):
        with pytest.raises(RuntimeError, match="fal 503"):
            mint_reference(CharacterDescription(species="dog"), "the dog", FRAG, "story-1", "c0")

    judge_mock.assert_not_called()
    fake_supabase.storage.from_.return_value.upload.assert_not_called()


def test_mint_reference_uploads_to_the_exact_reference_path():
    """Spec §6 upload target: `{story_id}/ref-{char_id}.png`, in the storybook-images bucket."""
    (path, _, _), _, _, supabase = _mint([_verdict(True)])

    assert path == "story-1/ref-c0-1.png"
    assert _uploaded_path(supabase) == "story-1/ref-c0-1.png"
    supabase.storage.from_.assert_called_with("storybook-images")


def test_mint_reference_shows_the_judge_a_data_uri_never_a_url():
    """Spec §6 (guards invariant 5 and the CC-4 posture): the judge sees base64, never a signed
    URL, and what is PERSISTED is the path, never the data URI."""
    (path, _, _), _, judge_mock, _ = _mint([_verdict(True)])

    image_urls = judge_mock.call_args.args[1]
    assert len(image_urls) == 1
    assert image_urls[0].startswith("data:image/png;base64,")
    assert not image_urls[0].startswith("http")
    assert not path.startswith("data:")
    assert not path.startswith("http")


def test_judge_prompt_scopes_the_question_to_contradiction_not_to_any_difference():
    """Regression, prod job 4cb31620 (2026-08-11): c0's description rendered to
    "the narrator, girl, the protagonist" and all 3 draws returned matches_description=False.
    The judge's own reasoning was the proof — "the description is incredibly brief... the image
    offers a lot of details *not* present in the description" — and it went on to list hair and
    clothing. Neither contradicts "a girl who is the protagonist"; a text-to-image model cannot
    draw a girl with no hair and no clothes, so unlisted details are unavoidable, and under the
    old "describe every difference" wording a thin description could never pass at ANY draw
    count. Spec §4 predicted the opposite failure (near-vacuously TRUE, loop collapses to 1
    draw); production falsified it and charged 3 draws instead.

    ADR-028 targets *off-spec on a stated feature*, so the question must be contradiction of a
    stated attribute, never mere absence from the description.
    """
    _, _, judge_mock, _ = _mint([_verdict(True)])
    prompt = judge_mock.call_args.args[0]

    assert "CONTRADICTS" in prompt
    assert "are NOT differences" in prompt
    # ADR-004 reason-then-score survives the rewording: reason is still asked for first.
    assert prompt.index("First describe") < prompt.index("Then say whether")
    # The description still reaches the judge — _describe and the prompt must not drift apart.
    assert "dog, orange" in prompt
    assert "the orange dog" not in prompt


def test_the_judge_is_asked_about_text_last_and_the_version_is_bumped():
    """§6 test 8. ADR-004: `providers._assert_field_order` rejects a provider that answers out of
    schema order, so the prompt must ask in schema order — `RefVerdict.text_free` is declared
    LAST, so the question comes after the attributes question.

    Naming signs and doors here is safe and is the point: this prompt goes to the VLM JUDGE,
    never to the image model. The rule that naming summons applies to the generator's prompt;
    the judge has to be told what to look at, and the door is exactly where it landed.

    The version bump is asserted in the same test because it is the same edit: an unversioned
    reword silently invalidates every verdict before it, which already cost one series (v3).
    """
    from pipeline.char_bible import JUDGE_PROMPT, JUDGE_PROMPT_VERSION

    assert JUDGE_PROMPT_VERSION == 7

    prompt = JUDGE_PROMPT.format(subject="the orange dog, dog, orange")
    assert "free of any text" in prompt
    assert prompt.index("attributes are actually present") < prompt.index("free of any text")


def test_reference_judge_prompt_binds_the_prose_to_the_contradiction_list():
    """visual-continuity §4.9. Job 3cc05c4b's judge described the mismatch in prose and returned
    an empty list; ADR-034 derives acceptance from the list, so the prose alone changed nothing.
    The prompt has to say the two must agree, and has to ask for a per-attribute walk.

    v7 (2026-09-02): the walk survives, its v5 phrasing does not. "Take the stated attributes one
    at a time and check each one against the image; do not skip any" stalled `gemma-3-27b-it` past
    `providers.CALL_TIMEOUT_SECONDS` on 7 of 7 calls, against 9 of 9 successes for the identical
    prompt with that one sentence removed -- length controlled, same image, same pinned provider.
    Both references in `corpus-smoke-e` shipped `ref_verdict=None` because of it. The replacement
    asks the same thing without the enumerate-everything framing and answers in under 10s.
    """
    from pipeline.char_bible import JUDGE_PROMPT

    prompt = JUDGE_PROMPT.format(subject="the shadow wizard, wizard, dark, imposing")
    assert "Check each stated attribute against the image" in prompt
    assert "one at a time" not in prompt  # the v5 phrasing is what stalled the judge
    assert "must appear in that list" in prompt
    # Still reason-then-score (ADR-004): the walk is asked before the list, never after.
    assert prompt.index("Check each stated attribute") < prompt.index("list the contradictions")


def test_mint_reference_reports_a_draw_count_equal_to_the_provider_calls():
    """Spec §6: the count the helper reports equals the number of text_to_image calls.
    Invariant 4 rides on this — the node cannot compute it, the loop is in here."""
    for side_effect, expected in [
        ([_verdict(True)], 1),
        ([_verdict(False), _verdict(True)], 2),
        ([_verdict(False), _verdict(False), _verdict(False)], 3),
    ]:
        (_, _, draws), t2i, _, _ = _mint(side_effect)
        assert draws == t2i.call_count == expected


def test_mint_reference_passes_no_seed_to_the_image_model():
    """Spec §4 "No seed, by necessity": a fixed seed makes all three draws identical and the
    re-roll a no-op. CC-7 is unsatisfied here as a consequence of the mechanism (§5)."""
    _, t2i, _, _ = _mint([_verdict(False), _verdict(False), _verdict(False)])

    for call in t2i.call_args_list:
        assert call.kwargs.get("seed") is None
        assert len(call.args) == 1   # prompt only — no positional seed


# --- char_bible node (mint_reference mocked) ---

def _char(char_id: str, name: str, ref: str | None = None) -> Character:
    return Character(
        char_id=char_id,
        name=name,
        description=CharacterDescription(species="dog"),
        canonical_ref_image=ref,
    )


def _state(characters: list[Character], style: Style | None = None, cost: Cost | None = None) -> StoryMemory:
    return StoryMemory(
        schema_version=CURRENT_SCHEMA_VERSION,
        story_id="story-1",
        classroom_id="dev-classroom",
        profile_id="dev-profile",
        input=Input(raw_text="The dog ran.", redacted_text="The dog ran."),
        characters=characters,
        style=style or Style(),
        cost=cost or Cost(),
    )


def _minted(path: str = "story-1/ref.png", draws: int = 1):
    """A mint_reference stand-in: same 3-tuple shape, one accepted draw."""
    return (path, _verdict(True, ["dog"]), draws)


def test_char_bible_resets_ref_moderation_status_on_a_re_mint():
    """Spec §4.3 change 1. A moderation redraw arrives with the character still reading
    "flagged" (char_ref_mod cleared the image, not the status). Without this reset the router
    either raises on a brand-new image or spins on the same flag forever.

    It is also the precondition for char_ref_mod's skip-if-passed guard:
    `moderation-stack.md:144-148` — a status describes the image that was in
    `canonical_ref_image` when it was written, so overwriting the image without clearing the
    status would route an UNMODERATED image straight to a child.
    """
    flagged = _char("c0", "the dog")
    flagged = flagged.model_copy(update={"ref_moderation_status": "flagged"})
    state = _state([flagged])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()):
        result = char_bible(state)

    assert result["characters"][0].ref_moderation_status is None
    assert result["characters"][0].canonical_ref_image == "story-1/ref.png"


def test_char_bible_references_at_most_two_characters():
    """Invariant 1 (ADR-004: max 2 canonical refs, v1): a 3-character roster calls the helper
    exactly twice, for c0 and c1."""
    state = _state([_char("c0", "the dog"), _char("c1", "the cat"), _char("c2", "the bird")])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        char_bible(state)

    assert mint.call_count == 2
    assert [call.args[4] for call in mint.call_args_list] == ["c0", "c1"]


def test_char_bible_returns_the_complete_character_list():
    """Invariant 2 — THE REDUCER TRAP. `characters` has no reducer, so a partial return
    REPLACES the list. Returning only the two modified entries deletes c2 silently."""
    c2 = _char("c2", "the bird")
    state = _state([_char("c0", "the dog"), _char("c1", "the cat"), c2])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()):
        result = char_bible(state)

    assert len(result["characters"]) == 3
    assert result["characters"][2] == c2          # byte-identical to input
    assert result["characters"][2].canonical_ref_image is None
    assert [c.char_id for c in result["characters"]] == ["c0", "c1", "c2"]


def test_char_bible_writes_the_path_and_verdict_onto_the_referenced_characters():
    state = _state([_char("c0", "the dog")])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted("story-1/ref-c0-1.png")):
        result = char_bible(state)

    assert result["characters"][0].canonical_ref_image == "story-1/ref-c0-1.png"
    assert result["characters"][0].ref_verdict.matches_description is True


def test_char_bible_stamps_the_judge_prompt_version_next_to_the_verdict():
    """`matches_description` is both a product gate and the capstone's ADR-028 hit rate, and the
    prompt that produces it is under active development — it changed on 2026-08-11 (every
    difference → contradiction only) and that silently invalidated every verdict measured before
    it. Spec §7 warned this could happen; nothing recorded which prompt a verdict came from, so
    the only honest response was to reset the series.

    Stamping the version makes the next change segment the series instead of resetting it. It
    lives on `Character`, NOT on `RefVerdict`: `RefVerdict` is handed to `providers.judge` as
    `response_format`, so a field there becomes a required model output under strict json_schema
    and the judge would be asked to invent its own prompt version.
    """
    from pipeline.char_bible import JUDGE_PROMPT_VERSION

    state = _state([_char("c0", "the dog")])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()):
        result = char_bible(state)

    assert result["characters"][0].ref_verdict_prompt_version == JUDGE_PROMPT_VERSION
    # A bare int is only comparable if it moves when the prompt moves.
    assert JUDGE_PROMPT_VERSION >= 2, "bump this when JUDGE_PROMPT changes meaning"


def test_char_bible_persists_a_failing_verdict_rather_than_failing_the_job():
    """ADR-010/ADR-028: a failed acceptance loop is loud, never a failed job, never a placeholder."""
    failing = ("story-1/ref-c0-1.png", _verdict(False, ["dog"]), 3)
    state = _state([_char("c0", "the dog")])

    with patch("pipeline.char_bible.mint_reference", return_value=failing):
        result = char_bible(state)

    assert result["characters"][0].canonical_ref_image == "story-1/ref-c0-1.png"
    assert result["characters"][0].ref_verdict.matches_description is False


def test_char_bible_accepts_a_null_verdict_from_a_degraded_judge():
    """Spec §4: ref_verdict=None is honest and distinguishable from a FAILED verdict."""
    state = _state([_char("c0", "the dog")])

    with patch("pipeline.char_bible.mint_reference", return_value=("story-1/ref-c0-1.png", None, 1)):
        result = char_bible(state)

    assert result["characters"][0].canonical_ref_image == "story-1/ref-c0-1.png"
    assert result["characters"][0].ref_verdict is None


def test_char_bible_bumps_image_count_by_the_draws_made_and_preserves_the_rest_of_cost():
    """Invariant 4: cost has no reducer, so it is COPIED and bumped — never rebuilt from zero,
    which would erase any field a future node has written."""
    state = _state(
        [_char("c0", "the dog"), _char("c1", "the cat")],
        cost=Cost(image_count=4, regen_count=2, usd_estimate=1.25),
    )

    draws = {"c0": 3, "c1": 2}
    with patch("pipeline.char_bible.mint_reference",
               side_effect=lambda *args, **kwargs: _minted(draws=draws[args[4]])):
        result = char_bible(state)

    assert result["cost"].image_count == 4 + 3 + 2
    assert result["cost"].regen_count == 2
    assert result["cost"].usd_estimate == 1.25


def test_char_bible_on_an_empty_roster_returns_without_calling_the_helper():
    """Spec §4 edge case: zero characters → no refs, no cost change, and the node does NOT raise.
    Scenes generate unreferenced — a book with drifting art beats no book (ADR-010)."""
    with patch("pipeline.char_bible.mint_reference") as mint:
        result = char_bible(_state([]))

    mint.assert_not_called()
    assert result == {}


def test_char_bible_on_a_single_character_mints_exactly_one_reference():
    """Spec §4: the cap is a ceiling, not a quota."""
    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        result = char_bible(_state([_char("c0", "the dog")]))

    assert mint.call_count == 1
    assert len(result["characters"]) == 1


def test_char_bible_skips_a_character_that_already_has_a_reference():
    """Invariant 6 / CC-10: idempotent re-entry — zero draws, zero cost for an existing ref."""
    state = _state([_char("c0", "the dog", ref="story-1/ref-c0-1.png"), _char("c1", "the cat")])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted(draws=1)) as mint:
        result = char_bible(state)

    assert mint.call_count == 1
    assert mint.call_args.args[4] == "c1"
    assert result["characters"][0].canonical_ref_image == "story-1/ref-c0-1.png"


def test_char_bible_makes_zero_helper_calls_when_both_references_already_exist():
    """Invariant 6: full re-entry after success costs nothing."""
    state = _state([
        _char("c0", "the dog", ref="story-1/ref-c0-1.png"),
        _char("c1", "the cat", ref="story-1/ref-c1-1.png"),
    ])

    with patch("pipeline.char_bible.mint_reference") as mint:
        result = char_bible(state)

    mint.assert_not_called()
    assert result == {}


def test_char_bible_caps_before_it_filters():
    """Spec §4's trap. A 3-character roster where c0 is already referenced calls the helper
    ONCE, for c1 only — never for c2. Filtering before capping slides the 2-slot window onto c2
    and mints a THIRD canonical reference against ADR-004."""
    state = _state([
        _char("c0", "the dog", ref="story-1/ref-c0-1.png"),
        _char("c1", "the cat"),
        _char("c2", "the bird"),
    ])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        result = char_bible(state)

    assert mint.call_count == 1
    assert mint.call_args.args[4] == "c1"
    assert result["characters"][2].canonical_ref_image is None


def test_char_bible_leaves_ref_moderation_status_untouched():
    """Contract slice: ref_moderation_status is owned by the Phase-2 char-ref moderation node.
    CC-1 is NOT closed by this node completing (spec §5)."""
    state = _state([_char("c0", "the dog"), _char("c1", "the cat"), _char("c2", "the bird")])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()):
        result = char_bible(state)

    for character in result["characters"]:
        assert character.ref_moderation_status is None


def test_char_bible_partial_returns_exactly_characters_and_cost_without_mutating_state():
    """ADR-024: partial-return, never mutate."""
    state = _state([_char("c0", "the dog")])
    before = state.model_dump()

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()):
        result = char_bible(state)

    assert set(result) == {"characters", "cost"}
    assert state.model_dump() == before


def test_char_bible_falls_back_to_the_default_style_fragment():
    """Spec §4: nothing writes `style` today, so the fallback is the NORMAL Phase-1 path."""
    from app.config import settings

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        char_bible(_state([_char("c0", "the dog")], style=Style(prompt_fragment=None)))

    assert mint.call_args.args[2] == settings.default_style_fragment


def test_char_bible_prefers_the_state_style_fragment_when_set():
    """ADR-022: the style is frozen before the reference is drawn, and state wins over the default."""
    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        char_bible(_state([_char("c0", "the dog")], style=Style(prompt_fragment="flat gouache storybook")))

    assert mint.call_args.args[2] == "flat gouache storybook"


# --- targeted mode (ADR-029, spec §4.5-4.7) ---

def _targeted_state(char_id: str = "c0", attribute: str = "orange sock", ref_retry_count: int = 0,
                    style: Style | None = None) -> StoryMemory:
    from contracts.story_memory import ReferenceRetry

    c0 = _char("c0", "the dog", ref="story-1/ref-c0-1.png").model_copy(
        update={"description": CharacterDescription(species="dog", clothing=["orange sock"])}
    )
    c0.ref_verdict = _verdict(True, ["dog"])
    c0.ref_moderation_status = "passed"
    return _state(
        [c0, _char("c1", "the cat", ref="story-1/ref-c1-1.png")],
        style=style,
        cost=Cost(image_count=2, ref_retry_count=ref_retry_count),
    ).model_copy(update={"reference_retry": ReferenceRetry(char_id=char_id, attribute=attribute)})


def test_char_bible_targeted_mode_makes_exactly_one_draw_and_one_judge_call():
    state = _targeted_state()
    with patch("pipeline.char_bible.text_to_image", return_value=b"redraw-bytes") as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(True, ["dog"])) as judge_mock, \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(state)

    assert t2i.call_count == 1
    assert judge_mock.call_count == 1
    assert result["characters"][0].char_id == "c0"


def test_char_bible_targeted_mode_emphasizes_an_attribute_already_in_a_visual_axis():
    state = _targeted_state(attribute="orange sock")
    with patch("pipeline.char_bible.text_to_image", return_value=b"x") as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        char_bible(state)

    assert "Be sure to include: orange sock." in t2i.call_args.args[0]


def test_targeted_legacy_redraw_uses_neutral_chip_and_the_same_fallback():
    from contracts.story_memory import ReferenceRetry

    character = _char("c0", "Leo", ref="story-1/ref-c0-1.png").model_copy(
        update={"description": CharacterDescription()}
    )
    state = _state(
        [character],
        cost=Cost(image_count=1),
    ).model_copy(update={
        "reference_retry": ReferenceRetry(
            char_id="c0",
            attribute="overall physical appearance",
        )
    })

    with patch("pipeline.char_bible.text_to_image", return_value=b"x") as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        char_bible(state)

    prompt = t2i.call_args.args[0]
    assert "Leo" in prompt
    assert prompt.count("overall physical appearance") == 1


def test_char_bible_targeted_mode_suppresses_scenery_like_the_first_draw():
    """A targeted redraw replaces the canonical reference outright, so a room drawn behind THIS
    draw reaches every page exactly the same way. Two call sites, one policy."""
    state = _targeted_state()
    with patch("pipeline.char_bible.text_to_image", return_value=b"x") as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        char_bible(state)

    assert t2i.call_args.kwargs["negative_extra"] == REFERENCE_NEGATIVE


def test_char_bible_still_describes_a_species_the_style_forbids():
    """The counterpart to the reveal test: filtering the species is CHIP SCOPE ONLY. ADR-035
    Decision 2 stands where it was reasoned about — `analyze` makes species required so the judge
    always has something to check, and stripping it here would make acceptance vacuous."""
    orb = Character(
        char_id="c0", name="the orb",
        description=CharacterDescription(species="glowing orb", colours=["blue"]),
    )
    comic = STYLE_PRESETS["comic"]
    with patch("pipeline.char_bible.text_to_image", return_value=b"x") as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)) as judge_mock, \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        char_bible(_state([orb], style=Style(prompt_fragment=comic)))

    assert "glowing orb" in t2i.call_args.args[0]
    assert "glowing orb" in judge_mock.call_args.args[0]


def test_char_bible_targeted_mode_only_mutates_the_flagged_character():
    state = _targeted_state()
    c1_before = next(c for c in state.characters if c.char_id == "c1")
    with patch("pipeline.char_bible.text_to_image", return_value=b"x"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(state)

    c1_after = next(c for c in result["characters"] if c.char_id == "c1")
    assert c1_after == c1_before


def test_char_bible_targeted_mode_bumps_image_count_and_ref_retry_count_and_clears_retry():
    state = _targeted_state(ref_retry_count=1)
    with patch("pipeline.char_bible.text_to_image", return_value=b"x"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(state)

    assert result["cost"].image_count == 3
    assert result["cost"].ref_retry_count == 2
    assert result["reference_retry"] is None


def test_char_bible_targeted_mode_overwrites_unconditionally():
    """ADR-029 §2: best-of over old-versus-new would risk showing the child the same picture
    back, the worst answer to "try again". The overwrite never compares to the prior verdict."""
    state = _targeted_state()
    with patch("pipeline.char_bible.text_to_image", return_value=b"x"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(False, ["dog"])), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(state)

    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert c0.ref_verdict.matches_description is False   # overwritten even though it "got worse"


def test_char_bible_targeted_mode_uploads_to_a_new_path_and_clears_moderation_status():
    """Invariant 6 (spec §4.6-4.7): first tap (ref_retry_count=0) must write ref-c0-2.png, not
    ref-c0-1.png (the initial mint's path). Uses the realistic first-tap state so the Storage-path
    collision the spec warns against is directly covered."""
    state = _targeted_state()   # ref_retry_count=0: the first tap
    fake_supabase = MagicMock()
    with patch("pipeline.char_bible.text_to_image", return_value=b"x"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=fake_supabase):
        result = char_bible(state)

    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert c0.canonical_ref_image == "story-1/ref-c0-2.png"
    assert c0.ref_moderation_status is None
    assert _uploaded_path(fake_supabase) == "story-1/ref-c0-2.png"


def test_char_bible_targeted_mode_also_stamps_the_judge_prompt_version():
    """The targeted redraw judges with the same JUDGE_PROMPT, so its verdict is part of the same
    series and must carry the same stamp — otherwise the ADR-029 retries are the unlabelled
    subset that makes the ADR-028 series unsegmentable again."""
    from pipeline.char_bible import JUDGE_PROMPT_VERSION

    state = _targeted_state()
    with patch("pipeline.char_bible.text_to_image", return_value=b"x"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(state)

    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert c0.ref_verdict_prompt_version == JUDGE_PROMPT_VERSION


def test_char_bible_ignores_invariant_six_skip_when_reference_retry_targets_an_existing_ref():
    """The targeted overwrite applies even though c0 already has canonical_ref_image set —
    invariant 6's skip is for the first-pass path only (spec §3)."""
    state = _targeted_state()
    with patch("pipeline.char_bible.text_to_image", return_value=b"x") as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        char_bible(state)

    assert t2i.call_count == 1


# --- ADR-035: the style fragment's prohibitions filter the description ---

COMIC = STYLE_PRESETS["comic"]   # "...no gradients, no glow"


def test_a_style_forbidden_attribute_reaches_neither_the_draw_prompt_nor_the_judge_prompt():
    """ADR-035 surfaces 1 and 2, from prod job b9506307. `reference_prompt` used to ask for
    `star; glowing; tiny` in the same payload whose style clause ended "no glow", so the draw
    could not satisfy it and — post-ADR-034 — the judge could legitimately contradict it on all
    three draws, burning the whole budget on every job for that character.

    Unlike the two `notes`/filler divergences this is NOT one-directional: an unsatisfiable
    attribute must reach neither prompt, because the defect is in asking for it at all.
    """
    star = CharacterDescription(species="star", colours=["glowing"], body_features=["tiny"])
    _, t2i_mock, judge_mock, _ = _mint(
        [_verdict(True)], description=star, name="the star", style_fragment=COMIC
    )

    assert "glowing" not in t2i_mock.call_args.args[0]
    assert "glowing" not in judge_mock.call_args.args[0]
    # Narrowed, not gutted: species and the permitted axes still describe the character.
    assert "star, tiny" in judge_mock.call_args.args[0]
    assert "the star" not in judge_mock.call_args.args[0]


def test_an_attribute_the_active_fragment_never_forbids_still_reaches_both_prompts():
    """ADR-035 is per-preset, not a blanket ban: `cel` never says "no glow"."""
    star = CharacterDescription(species="star", colours=["glowing"])
    _, t2i_mock, judge_mock, _ = _mint(
        [_verdict(True)], description=star, name="the star", style_fragment=STYLE_PRESETS["cel"]
    )

    assert "glowing" in t2i_mock.call_args.args[0]
    assert "glowing" in judge_mock.call_args.args[0]


def test_mint_reference_uploads_to_the_suffix_it_is_given():
    """Spec §4.4. Both minting paths join ONE monotonic per-book sequence; the flagged image at
    suffix 1 is preserved as evidence (`providers.py:625` marks the backstop rubric UNMEASURED),
    so a redraw must not land back on suffix 1 and upsert over it."""
    fake_supabase = MagicMock()
    with patch("pipeline.char_bible.text_to_image", side_effect=list(DRAWS)), \
         patch("pipeline.char_bible.judge", side_effect=[_verdict(True)]), \
         patch("pipeline.char_bible.get_supabase_client", return_value=fake_supabase):
        path, _, _ = mint_reference(
            CharacterDescription(species="dog"), "the dog", FRAG, "story-1", "c0", n=2,
        )

    assert path == "story-1/ref-c0-2.png"
    assert _uploaded_path(fake_supabase) == "story-1/ref-c0-2.png"
    # §6 test 14's second clause, on the only path that can actually reach Storage: suffix 1 is
    # neither overwritten (the upload above names 2) nor deleted. `_upload` sends upsert=true, so
    # path uniqueness is the ONLY thing protecting the evidence — and nothing may remove it.
    fake_supabase.storage.from_.return_value.remove.assert_not_called()


def test_mint_reference_defaults_to_suffix_one():
    """The default keeps every pre-existing caller and fixture on the path they already assert."""
    (path, _, _), _, _, supabase = _mint([_verdict(True)])

    assert path == "story-1/ref-c0-1.png"
    assert _uploaded_path(supabase) == "story-1/ref-c0-1.png"


def test_mint_targeted_after_a_moderation_redraw_picks_a_suffix_that_collides_with_nothing():
    """§6 test 15 / §4.4. rc=0, mrc=1 (both PRE-bump here) → 0 + 1 + 2 = 3. Suffix 1 is the
    flagged original and suffix 2 is the moderation redraw; a tap must land clear of both."""
    from contracts.story_memory import Cost, ReferenceRetry

    state = _state(
        [_char("c0", "the dog", ref="story-1/ref-c0-2.png")],
        cost=Cost(ref_retry_count=0, ref_mod_retry_count=1),
    )
    state.reference_retry = ReferenceRetry(char_id="c0", attribute="a red hat")

    fake_supabase = MagicMock()
    with patch("pipeline.char_bible.text_to_image", return_value=b"img"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True, ["dog"])), \
         patch("pipeline.char_bible.get_supabase_client", return_value=fake_supabase):
        result = char_bible(state)

    assert result["characters"][0].canonical_ref_image == "story-1/ref-c0-3.png"


def _flag(state: StoryMemory, update: dict, char_id: str = "c0") -> StoryMemory:
    """Apply a char_bible update, then do what baseline char_ref_mod does to a flagged ref."""
    state = state.model_copy(update=update)
    return state.model_copy(update={"characters": [
        c.model_copy(update={"ref_moderation_status": "flagged", "canonical_ref_image": None})
        if c.char_id == char_id else c
        for c in state.characters
    ]})


def test_a_flagged_tap_in_baseline_is_redrawn_once_with_the_tapped_chip():
    """magic-pencil AC-23/24 (ADR-082 Decision 7). The moderation redraw of a "Draw again"
    picture replays the tap's prompt in one draw; it does not fall back to the 3-draw re-mint
    that loses the chip. It spends the moderation budget, not the tap budget."""
    state = _targeted_state(attribute="orange sock")
    with patch("pipeline.char_bible.text_to_image", return_value=b"tap"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True, ["dog"])), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        flagged = _flag(state, char_bible(state))

    # A failing verdict: the untargeted path would re-roll to 3 draws, the targeted one must not.
    with patch("pipeline.char_bible.text_to_image", return_value=b"redraw") as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(False, ["dog"])), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(flagged)

    assert t2i.call_count == 1
    assert "Be sure to include: orange sock." in t2i.call_args.args[0]
    c0 = result["characters"][0]
    # rc=1 after the tap, mrc=1 after this redraw: 1 + 1 + 1 = 3, clear of the tap's suffix 2.
    assert c0.canonical_ref_image == "story-1/ref-c0-3.png"
    assert c0.ref_moderation_status is None
    assert result["cost"].ref_mod_retry_count == 1
    assert result["cost"].ref_retry_count == 1
    assert result["cost"].image_count == 4   # 2 initial + 1 tap + 1 redraw


def test_the_baseline_redraw_of_a_tap_checks_the_image_budget_first():
    """magic-pencil SH-04, AGENTS.md "every spend site calls check_image_budget first": the replay
    is a paid draw, so a book at the 55-image budget draws nothing."""
    state = _targeted_state(attribute="orange sock")
    with patch("pipeline.char_bible.text_to_image", return_value=b"tap"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True, ["dog"])), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        flagged = _flag(state, char_bible(state))
    flagged = flagged.model_copy(update={"cost": flagged.cost.model_copy(update={"image_count": 55})})

    with patch("pipeline.char_bible.text_to_image", return_value=b"redraw") as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(True, ["dog"])), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()), \
         pytest.raises(RuntimeError, match="image budget exceeded"):
        char_bible(flagged)
    t2i.assert_not_called()


def test_a_flagged_untapped_reference_in_baseline_still_gets_the_untargeted_re_mint():
    """magic-pencil AC-25. No tap, no recorded prompt: today's 3-draw path stands."""
    flagged = _char("c0", "the dog").model_copy(update={"ref_moderation_status": "flagged"})
    state = _state([flagged])

    with patch("pipeline.char_bible.text_to_image", side_effect=DRAWS) as t2i, \
         patch("pipeline.char_bible.judge", return_value=_verdict(False)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(state)

    assert t2i.call_count == 3
    assert all("Be sure to include" not in call.args[0] for call in t2i.call_args_list)
    assert result["cost"].ref_mod_retry_count == 1


def test_ref_mod_retry_count_bumps_by_exactly_one_when_two_characters_arrive_flagged():
    """§6 test 12 / §2. The counter is per BOOK — it measures loop iterations, not characters.
    One cycle re-mints both, so a book where c0 and c1 both flag spends 1, not 2."""
    from contracts.story_memory import Cost

    flagged = [
        _char("c0", "the dog").model_copy(update={"ref_moderation_status": "flagged"}),
        _char("c1", "the cat").model_copy(update={"ref_moderation_status": "flagged"}),
    ]
    state = _state(flagged, cost=Cost(ref_mod_retry_count=0))

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        result = char_bible(state)

    assert mint.call_count == 2
    assert result["cost"].ref_mod_retry_count == 1


def test_ref_mod_retry_count_does_not_bump_on_a_first_unflagged_mint():
    """§6 test 13. The ordinary path must not spend budget it never used."""
    state = _state([_char("c0", "the dog"), _char("c1", "the cat")])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()):
        result = char_bible(state)

    assert result["cost"].ref_mod_retry_count == 0


def test_the_re_mint_uploads_to_suffix_two_and_leaves_the_flagged_image_alone():
    """§6 test 14 / §4.4. The bump happens BEFORE the loop so `n` reads the post-bump counter:
    rc=0, mrc=1 → 0 + 1 + 1 = 2. A pre-bump read would give 1 and upsert over the evidence."""
    from contracts.story_memory import Cost

    flagged = _char("c0", "the dog").model_copy(update={"ref_moderation_status": "flagged"})
    state = _state([flagged], cost=Cost(ref_mod_retry_count=0))

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        char_bible(state)

    assert mint.call_args.kwargs["n"] == 2


def test_the_initial_mint_asks_for_suffix_one():
    """The other half of the arithmetic: rc=0, mrc=0 (no flag, no bump) → 0 + 0 + 1 = 1."""
    state = _state([_char("c0", "the dog")])

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        char_bible(state)

    assert mint.call_args.kwargs["n"] == 1


def test_a_flag_on_one_character_bumps_the_counter_even_when_another_is_a_fresh_mint():
    """§4.6 row 3, on the cost side. c0 arrives flagged-and-cleared, c1 never had a reference.
    Both are in `selected`, one cycle is spent, and both land on the same suffix — which is safe
    because char_id is in the path."""
    from contracts.story_memory import Cost

    flagged = _char("c0", "the dog").model_copy(update={"ref_moderation_status": "flagged"})
    state = _state([flagged, _char("c1", "the cat")], cost=Cost(ref_mod_retry_count=0))

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        result = char_bible(state)

    assert result["cost"].ref_mod_retry_count == 1
    assert {call.kwargs["n"] for call in mint.call_args_list} == {2}


def _scene(scene_id: str, present: list[str]) -> Scene:
    return Scene(scene_id=scene_id, text_excerpt="The dog ran.", characters_present=present)


def test_char_bible_skips_a_character_no_scene_contains():
    """ADR-048. `segment` runs before this node, so `characters_present` is already known. A
    character in no scene is never drawn into a page and never identity-judged, so its canonical
    reference is provably unused — `syn-003` paid for "the gardener", whose whole appearance in
    the story is "the gardener never figured out what happened", and it reached zero scenes.

    The filter is applied AFTER the ADR-004 cap, so it only ever shrinks the selection and cannot
    slide the 2-slot window onto c2.
    """
    state = _state([_char("c0", "the dog"), _char("c1", "the gardener")]).model_copy(
        update={"scenes": [_scene("s0", ["c0"]), _scene("s1", ["c0"])]}
    )

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        result = char_bible(state)

    assert mint.call_count == 1
    assert [call.args[4] for call in mint.call_args_list] == ["c0"]
    assert result["characters"][1].canonical_ref_image is None


def test_char_bible_references_the_whole_roster_when_no_scene_names_anyone():
    """The fallback. `characters_present` defaults to an empty list and `segment` never forces it
    non-empty, so an empty union cannot be distinguished from a segmenter that failed to populate
    the field. Filtering on it there would strip every reference and silently drop the reveal
    screen, so the empty union falls back to the pre-ADR-048 behaviour instead.
    """
    state = _state([_char("c0", "the dog"), _char("c1", "the cat")]).model_copy(
        update={"scenes": [_scene("s0", []), _scene("s1", [])]}
    )

    with patch("pipeline.char_bible.mint_reference", return_value=_minted()) as mint:
        char_bible(state)

    assert mint.call_count == 2


# --- ADR-082 Decision 1: "Draw again" is undoable (magic-pencil US-01) ---

def _feature(state: StoryMemory) -> StoryMemory:
    from contracts.story_memory import ModerationContext

    return state.model_copy(update={"moderation_context": ModerationContext(mode="teacher_review_v1", magic_pencil=True)})


def test_a_tap_on_a_feature_job_keeps_the_replaced_picture_as_a_version():
    state = _feature(_targeted_state())
    with patch("pipeline.char_bible.text_to_image", return_value=b"x"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(state)

    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert c0.canonical_ref_image == "story-1/ref-c0-2.png"
    assert [(v.version_id, v.image_path, v.ref_moderation_status, v.source) for v in c0.versions] == [
        ("ref-c0-1", "story-1/ref-c0-1.png", "passed", "draw_again")]
    assert c0.versions[0].ref_verdict == _verdict(True, ["dog"])


def test_a_tap_on_a_teacher_allowed_picture_keeps_no_version():
    state = _feature(_targeted_state())
    state.characters[0].ref_moderation_status = "teacher_allowed"
    with patch("pipeline.char_bible.text_to_image", return_value=b"x"),          patch("pipeline.char_bible.judge", return_value=_verdict(True)),          patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(state)

    assert next(c for c in result["characters"] if c.char_id == "c0").versions == []


def test_a_tap_on_a_job_without_the_feature_records_no_version():
    with patch("pipeline.char_bible.text_to_image", return_value=b"x"), \
         patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(_targeted_state())

    assert next(c for c in result["characters"] if c.char_id == "c0").versions == []


def _chosen_state(source: str = "story-1/ref-c0-2.png", version_id: str = "ref-c0-1",
                  current_status: str = "passed") -> StoryMemory:
    from contracts.story_memory import ReferenceChoice, ReferenceVersion

    state = _feature(_targeted_state()).model_copy(update={"reference_retry": None})
    earlier = ReferenceVersion(version_id="ref-c0-1", image_path="story-1/ref-c0-1.png", ref_moderation_status="passed",
                               ref_verdict=_verdict(True, ["dog"]), ref_verdict_prompt_version=7, source="draw_again")
    c0 = state.characters[0].model_copy(update={
        "canonical_ref_image": "story-1/ref-c0-2.png", "ref_moderation_status": current_status,
        "ref_verdict": _verdict(False, ["dog"]), "ref_generation_prompt": "tap prompt", "versions": [earlier]})
    return state.model_copy(update={
        "characters": [c0, state.characters[1]],
        "cost": Cost(image_count=3, ref_retry_count=1),
        "reference_choice": ReferenceChoice(char_id="c0", version_id=version_id, source=source),
    })


@pytest.mark.parametrize("current_status,kept", [
    ("passed", [("ref-c0-2", "story-1/ref-c0-2.png", "passed", "tap prompt", "version_choice")]),
    ("teacher_allowed", []),
])
def test_choosing_a_version_restores_it_at_no_image_cost(current_status, kept):
    with patch("pipeline.char_bible.text_to_image") as t2i, patch("pipeline.char_bible.judge") as judge_mock:
        result = char_bible(_chosen_state(current_status=current_status))

    t2i.assert_not_called()
    judge_mock.assert_not_called()
    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert (c0.canonical_ref_image, c0.ref_moderation_status) == ("story-1/ref-c0-1.png", "passed")
    assert c0.ref_verdict == _verdict(True, ["dog"])
    assert c0.ref_generation_prompt is None
    assert [(v.version_id, v.image_path, v.ref_moderation_status, v.ref_generation_prompt, v.source)
            for v in c0.versions] == kept
    assert "cost" not in result
    assert result["reference_choice"] is None


@pytest.mark.parametrize("source,version_id", [("story-1/ref-c0-1.png", "ref-c0-1"), ("story-1/ref-c0-2.png", "ref-c0-9")])
def test_a_stale_or_unknown_version_choice_changes_nothing(source, version_id):
    result = char_bible(_chosen_state(source=source, version_id=version_id))
    assert result == {"reference_choice": None}


# --- ADR-082 Decision 1: unchosen first-round draws are kept (magic-pencil 05) ---

def _first_mint(state: StoryMemory) -> tuple[dict, MagicMock]:
    """All three draws fail; best-of picks draw 2 (the most attributes present)."""
    verdicts = [_verdict(False, ["dog"]), _verdict(False, ["dog", "orange"]), _verdict(False, ["dog"])]
    fake_supabase = MagicMock()
    with patch("pipeline.char_bible.text_to_image", side_effect=list(DRAWS)), \
         patch("pipeline.char_bible.judge", side_effect=verdicts), \
         patch("pipeline.char_bible.get_supabase_client", return_value=fake_supabase):
        result = char_bible(state)
    return result, fake_supabase


def _uploads(fake_supabase) -> list[tuple[str, bytes]]:
    return [(c.args[0], c.args[1]) for c in fake_supabase.storage.from_.return_value.upload.call_args_list]


def test_a_feature_mint_keeps_the_two_unchosen_draws_as_unreviewed_versions():
    result, supabase = _first_mint(_feature(_state([_char("c0", "the dog")])))

    assert sorted(_uploads(supabase)) == [
        ("story-1/ref-c0-1-u1.png", b"draw-1-bytes"),
        ("story-1/ref-c0-1-u3.png", b"draw-3-bytes"),
        ("story-1/ref-c0-1.png", b"draw-2-bytes"),
    ]
    c0 = result["characters"][0]
    assert c0.canonical_ref_image == "story-1/ref-c0-1.png"
    assert [(v.version_id, v.image_path, v.ref_moderation_status, v.source) for v in c0.versions] == [
        ("ref-c0-1-u1", "story-1/ref-c0-1-u1.png", None, "unchosen_draw"),
        ("ref-c0-1-u3", "story-1/ref-c0-1-u3.png", None, "unchosen_draw"),
    ]
    assert c0.versions[0].ref_verdict == _verdict(False, ["dog"])
    assert c0.versions[0].ref_generation_prompt == c0.ref_generation_prompt


def test_a_mint_without_the_feature_uploads_only_the_chosen_draw():
    result, supabase = _first_mint(_state([_char("c0", "the dog")]))

    assert _uploads(supabase) == [("story-1/ref-c0-1.png", b"draw-2-bytes")]
    assert result["characters"][0].versions == []


@pytest.mark.parametrize("cleared,restored", [(True, True), (False, False)])
def test_an_unchosen_draw_is_restored_only_when_cleared_on_open(cleared, restored):
    from contracts.story_memory import ReferenceChoice, ReferenceVersion

    state = _chosen_state()
    unchosen = ReferenceVersion(version_id="ref-c0-1-u1", image_path="story-1/ref-c0-1-u1.png",
                                ref_verdict=_verdict(False, ["dog"]), source="unchosen_draw")
    c0 = state.characters[0].model_copy(update={"versions": [unchosen]})
    state = state.model_copy(update={"characters": [c0, state.characters[1]], "reference_choice": ReferenceChoice(
        char_id="c0", version_id="ref-c0-1-u1", source="story-1/ref-c0-2.png", cleared=cleared)})

    result = char_bible(state)

    if not restored:
        assert result == {"reference_choice": None}
        return
    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert (c0.canonical_ref_image, c0.ref_moderation_status) == ("story-1/ref-c0-1-u1.png", "passed")
    assert [v.version_id for v in c0.versions] == ["ref-c0-2"]


# --- ADR-082 Decision 2: the character magic pencil (magic-pencil 06) ---

def _pencil_state(source: str = "story-1/ref-c0-1.png", ref_retry_count: int = 0) -> StoryMemory:
    from contracts.story_memory import PencilUse

    state = _feature(_targeted_state(ref_retry_count=ref_retry_count)).model_copy(update={"reference_retry": None})
    use = PencilUse(use_id="pencil-1", char_id="c0", text="dale un sombrero rojo", before_path=source,
                    text_moderation="cleared")
    return state.model_copy(update={"reference_pencil": "pencil-1", "pencil_uses": [use]})


def _pencil(state: StoryMemory, edit=None):
    supabase = MagicMock()
    with patch("pipeline.char_bible.edit_image", **(edit or {"return_value": b"edited"})) as edit_mock, \
         patch("pipeline.char_bible.get_signed_url", return_value="https://signed/ref-c0-1") as sign, \
         patch("pipeline.char_bible.text_to_image") as t2i, \
         patch("pipeline.char_bible.judge") as judge_mock, \
         patch("pipeline.char_bible.get_supabase_client", return_value=supabase):
        result = char_bible(state)
    t2i.assert_not_called()
    judge_mock.assert_not_called()   # AC-09: no checker on the child's choice
    return result, edit_mock, sign, supabase


def test_the_pencil_edits_the_current_picture_once_with_the_childs_words_and_the_keep_clause():
    result, edit_mock, sign, supabase = _pencil(_pencil_state())

    sign.assert_called_once_with("story-1/ref-c0-1.png")
    # SH-10: the redacted text reaches the model as written, in any language.
    edit_mock.assert_called_once_with(
        "dale un sombrero rojo\n\nKeep everything else about the character, the art style and the plain "
        "background exactly the same.", ["https://signed/ref-c0-1"])
    assert _uploads(supabase) == [("story-1/ref-c0-2.png", b"edited")]
    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert (c0.canonical_ref_image, c0.ref_moderation_status, c0.ref_verdict) == ("story-1/ref-c0-2.png", None, None)
    assert [(v.version_id, v.image_path, v.ref_moderation_status, v.source) for v in c0.versions] == [
        ("ref-c0-1", "story-1/ref-c0-1.png", "passed", "pencil")]
    assert (result["cost"].image_count, result["cost"].ref_retry_count) == (3, 1)
    assert result["pencil_uses"][0].after_path == "story-1/ref-c0-2.png"
    assert result["reference_pencil"] is None


def test_a_fal_refusal_of_the_pencil_edit_spends_no_go_and_changes_no_picture():
    from providers import FalFlaggedImage

    result, _, _, supabase = _pencil(_pencil_state(), edit={"side_effect": FalFlaggedImage()})

    assert _uploads(supabase) == []
    assert "characters" not in result and "cost" not in result
    assert (result["pencil_uses"][0].after_path, result["pencil_uses"][0].reason) == (None, "refused")
    assert result["reference_pencil"] is None


@pytest.mark.parametrize("source,taps", [("story-1/ref-c0-9.png", 0), ("story-1/ref-c0-1.png", 3)])
def test_a_stale_pencil_request_or_one_past_the_shared_goes_draws_nothing(source, taps):
    result, edit_mock, _, _ = _pencil(_pencil_state(source=source, ref_retry_count=taps))

    edit_mock.assert_not_called()
    assert "characters" not in result and "cost" not in result
    assert result["pencil_uses"][0].reason == "stale"
    assert result["reference_pencil"] is None


def test_the_pencil_draws_nothing_on_a_picture_it_could_not_bring_back():
    """`_kept` keeps only a classifier-passed picture, so a teacher-allowed one has no "old one" (AC-11)."""
    state = _pencil_state()
    state.characters = [state.characters[0].model_copy(update={"ref_moderation_status": "teacher_allowed"}),
                        *state.characters[1:]]
    result, edit_mock, _, _ = _pencil(state)

    edit_mock.assert_not_called()
    assert "characters" not in result and "cost" not in result
    assert result["pencil_uses"][0].reason == "stale"


def _choice_state(choice: str, source: str = "story-1/ref-c0-2.png") -> StoryMemory:
    from contracts.story_memory import PencilChoice, PencilUse, ReferenceVersion

    state = _feature(_targeted_state()).model_copy(update={"reference_retry": None})
    old = ReferenceVersion(version_id="ref-c0-1", image_path="story-1/ref-c0-1.png", ref_moderation_status="passed",
                           ref_verdict=_verdict(True, ["dog"]), source="pencil")
    c0 = state.characters[0].model_copy(update={
        "canonical_ref_image": "story-1/ref-c0-2.png", "ref_moderation_status": "passed", "ref_verdict": None,
        "ref_generation_prompt": "a red hat\n\nKeep", "versions": [old]})
    use = PencilUse(use_id="pencil-1", char_id="c0", text="a red hat", before_path="story-1/ref-c0-1.png",
                    after_path="story-1/ref-c0-2.png", text_moderation="cleared")
    return state.model_copy(update={"characters": [c0, state.characters[1]], "pencil_uses": [use],
                                    "reference_pencil_choice": PencilChoice(char_id="c0", choice=choice, source=source)})


def test_keeping_the_pencil_result_records_the_choice_and_appends_the_text_as_a_child_change():
    """AC-12, SH-06: the kept text reaches later pages; the picture and description stay as they are."""
    state = _choice_state("kept")
    state.characters[0].child_changes = ["blue hair"]

    result = char_bible(state)

    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert c0.child_changes == ["blue hair", "a red hat"]
    assert c0.canonical_ref_image == "story-1/ref-c0-2.png"
    assert c0.description == state.characters[0].description
    assert result["characters"][1] == state.characters[1]
    assert result["pencil_uses"][0].choice == "kept"
    assert result["reference_pencil_choice"] is None


def test_using_the_old_one_restores_it_and_keeps_the_pencil_result_as_a_version():
    with patch("pipeline.char_bible.edit_image") as edit_mock, patch("pipeline.char_bible.text_to_image") as t2i:
        result = char_bible(_choice_state("old"))

    edit_mock.assert_not_called()
    t2i.assert_not_called()
    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert (c0.canonical_ref_image, c0.ref_moderation_status) == ("story-1/ref-c0-1.png", "passed")
    assert [(v.version_id, v.image_path, v.source) for v in c0.versions] == [
        ("ref-c0-2", "story-1/ref-c0-2.png", "version_choice")]
    assert result["pencil_uses"][0].choice == "old"
    assert c0.child_changes == []
    assert "cost" not in result
    assert result["reference_pencil_choice"] is None


def test_a_stale_keep_or_old_choice_changes_nothing():
    assert char_bible(_choice_state("old", source="story-1/ref-c0-1.png")) == {"reference_pencil_choice": None}


def test_a_teacher_replacement_of_a_held_pencil_result_reruns_the_same_edit():
    """AC-10 (ticket 07): the same source picture and redacted text, edited once more in ADR-080's
    replacement slot, never a fresh text-to-image draw. The new result waits for keep or old again."""
    from contracts.story_memory import ReviewContext
    from pipeline.moderation_replace import moderation_replace

    state = _choice_state("kept").model_copy(update={"reference_pencil_choice": None})
    state.characters[0].ref_moderation_status = "flagged"
    state.pencil_uses[0].choice = "kept"   # a withdrawn clearance on a kept result is held again
    state.characters[0].child_changes = ["blue hair", "a red hat"]
    state.cost.ref_retry_count = 1         # the edit spent a go
    state.moderation_context.review = ReviewContext(
        review_id="1f7a7b8e-634f-44d1-953b-4d583ba0d13a", kind="character_reference", subject_id="c0",
        subject_version="held", return_node="char_ref_mod", resolution="replace", replacement=True)
    supabase = MagicMock()
    with patch("pipeline.char_bible.edit_image", return_value=b"again") as edit_mock, \
         patch("pipeline.char_bible.get_signed_url", return_value="https://signed/ref-c0-1") as sign, \
         patch("pipeline.char_bible.text_to_image") as t2i, \
         patch("pipeline.char_bible.judge") as judge_mock, \
         patch("pipeline.char_bible.get_supabase_client", return_value=supabase):
        result = moderation_replace(state)

    t2i.assert_not_called()
    judge_mock.assert_not_called()
    sign.assert_called_once_with("story-1/ref-c0-1.png")
    edit_mock.assert_called_once_with(
        "a red hat\n\nKeep everything else about the character, the art style and the plain "
        "background exactly the same.", ["https://signed/ref-c0-1"])
    assert _uploads(supabase) == [("story-1/ref-c0-3.png", b"again")]
    c0 = next(c for c in result["characters"] if c.char_id == "c0")
    assert (c0.canonical_ref_image, c0.ref_moderation_status, c0.ref_verdict) == ("story-1/ref-c0-3.png", None, None)
    assert [v.image_path for v in c0.versions] == ["story-1/ref-c0-1.png"]
    assert (result["cost"].image_count, result["cost"].ref_retry_count, result["cost"].ref_mod_retry_count) == (3, 1, 1)
    assert (result["pencil_uses"][0].after_path, result["pencil_uses"][0].choice) == ("story-1/ref-c0-3.png", None)
    assert c0.child_changes == ["blue hair"]   # the keep is asked again, so its change is withdrawn until then


# --- references for different characters drawn together (run-timing spec AC-17, AC-21, AC-22) ---


def _two_species() -> StoryMemory:
    return _state([
        Character(char_id="c0", name="Rex", description=CharacterDescription(species="walrus")),
        Character(char_id="c1", name="Tom", description=CharacterDescription(species="pelican")),
    ])


def _char_of(prompt: str) -> str:
    return "c0" if "walrus" in prompt else "c1"


def _drawn(images: list[str]) -> str:
    import base64
    return base64.b64decode(images[0].split(",", 1)[1]).decode()


def test_together_each_character_draws_its_references_in_order_at_the_same_time():
    import threading
    barrier = threading.Barrier(2, timeout=2)
    events = {"c0": [], "c1": []}

    def draw(prompt, **kwargs):
        char = _char_of(prompt)
        n = sum(e.startswith("draw") for e in events[char]) + 1
        events[char].append(f"draw {n}")
        if n == 1:
            barrier.wait()
        return f"{char}-{n}".encode()

    def judge(prompt, images, schema, **kwargs):
        char, n = _drawn(images).split("-")
        events[char].append(f"judge {n}")
        return _verdict(_drawn(images) != "c0-1")

    with patch("pipeline.char_bible.text_to_image", side_effect=draw), \
         patch("pipeline.char_bible.judge", side_effect=judge), \
         patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
        result = char_bible(_two_species())

    assert events == {"c0": ["draw 1", "judge 1", "draw 2", "judge 2"], "c1": ["draw 1", "judge 1"]}
    assert {c.char_id: c.canonical_ref_image for c in result["characters"]} == {
        "c0": "story-1/ref-c0-1.png", "c1": "story-1/ref-c1-1.png"}
    assert result["cost"].image_count == 3


def test_together_a_failed_draw_fails_the_job_only_after_the_other_draw_is_counted():
    import threading
    import time

    import providers
    finished = threading.Event()
    events: list[str] = []

    def subscribe(endpoint, arguments, **kwargs):
        if "pelican" in arguments["prompt"]:
            raise RuntimeError("fal 503")
        time.sleep(0.2)
        finished.set()
        return {"images": [{"url": "https://fal.test/c0.png"}]}

    fal = MagicMock()
    fal.subscribe.side_effect = subscribe
    token = providers._fal_event_sink.set(events.append)
    try:
        with patch("providers._fal", return_value=fal), \
             patch("providers.httpx.get", return_value=MagicMock(content=b"png-bytes")), \
             patch("pipeline.char_bible.judge", return_value=_verdict(True)), \
             patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
            with pytest.raises(RuntimeError, match="fal 503"):
                char_bible(_two_species())
            assert finished.is_set()
    finally:
        providers._fal_event_sink.reset(token)

    assert sorted(events) == ["attempted", "attempted", "completed", "failed_uncertain"]


def test_together_a_stale_job_starts_no_further_draw():
    """Edge case 'job goes stale during concurrent calls': the fence reaches both threads."""
    import threading

    import providers

    class Stale(BaseException):
        pass

    stale = threading.Event()
    barrier = threading.Barrier(2, timeout=2)

    def fence():
        if stale.is_set():
            raise Stale()

    def subscribe(endpoint, arguments, **kwargs):
        barrier.wait()
        if "walrus" in arguments["prompt"]:
            stale.set()
        else:
            stale.wait(2)
        return {"images": [{"url": "https://fal.test/a.png"}]}

    fal = MagicMock()
    fal.subscribe.side_effect = subscribe
    token = providers._generation_fence.set(fence)
    try:
        with patch("providers._fal", return_value=fal), \
             patch("providers.httpx.get", return_value=MagicMock(content=b"png-bytes")), \
             patch("pipeline.char_bible.judge", return_value=_verdict(False)), \
             patch("pipeline.char_bible.get_supabase_client", return_value=MagicMock()):
            with pytest.raises(Stale):
                char_bible(_two_species())
    finally:
        providers._generation_fence.reset(token)

    assert fal.subscribe.call_count == 2

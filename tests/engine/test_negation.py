"""
Unit tests for the negation scoper.

``negation.py`` is the module where a silent logic error changes a denial into an
asserted symptom (or, worse, the reverse). It is small enough to test directly,
so these tests pin its contract piece by piece - cues, pseudo-negation, clause
boundaries, the look-back window, postfix denials - instead of only checking the
end-to-end behaviour the extractor happens to exercise.

Two directions matter, and they are not equally dangerous:

* A cue that reaches too far turns a real symptom into a denial and routes the
  patient **down** a tier. Every boundary and window test below is about that.
* A cue that reaches too little turns a denial into a symptom and routes the
  patient **up**. Noisier, but it never withholds care.

Written alongside a mutation-testing pass (`mutmut run`, see ``[tool.mutmut]`` in
``pyproject.toml``); every test here exists because it pins a real behaviour, not
because a mutant needed killing.
"""

import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from medtriage.engine.negation import is_negated, search_unnegated

SYMPTOM = "chest pain"


# ---------------------------------------------------------------------------
# Empty / missing input
# ---------------------------------------------------------------------------
class TestEmptyInput:
    """Nothing to negate is not a denial; nothing to search is not a match."""

    def test_empty_text_is_not_negated(self):
        # A caller can pass an empty text with an index (the extractor does when a
        # field is blank). "Negated" would mean the caller drops a finding it
        # never had, so the contract has to be an explicit False, not "unknown".
        assert is_negated("", 0) is False
        assert is_negated("", 0, 0) is False

    def test_empty_text_has_no_unnegated_match(self):
        assert search_unnegated(SYMPTOM, "") is None

    def test_no_cue_means_not_negated(self):
        text = f"I have {SYMPTOM} since this morning"
        assert is_negated(text, text.index(SYMPTOM)) is False


# ---------------------------------------------------------------------------
# Negation cues
# ---------------------------------------------------------------------------
CUE_EXAMPLES = [
    f"no {SYMPTOM}",
    f"not having {SYMPTOM}",
    f"patient denies {SYMPTOM}",
    f"she denied {SYMPTOM}",
    f"they deny {SYMPTOM}",
    f"without {SYMPTOM}",
    f"never had {SYMPTOM}",
    f"negative for {SYMPTOM}",
    f"free of {SYMPTOM}",
    f"ruled out {SYMPTOM}",
    f"no evidence of {SYMPTOM}",
    f"no sign of {SYMPTOM}",
    f"no signs of {SYMPTOM}",
    f"he is not having {SYMPTOM}",
    f"he isn't having {SYMPTOM}",           # straight apostrophe
    f"he isn\u2019t having {SYMPTOM}",      # curly apostrophe (typed text)
    f"he was not having {SYMPTOM}",
    f"he wasn't having {SYMPTOM}",
    f"he has not had {SYMPTOM}",
    f"she does not have {SYMPTOM}",
    f"nothing resembling {SYMPTOM}",
]


@pytest.mark.parametrize("text", CUE_EXAMPLES)
def test_each_cue_negates_what_follows(text):
    assert is_negated(text, text.index(SYMPTOM)) is True
    assert search_unnegated(SYMPTOM, text) is None


NON_CUE_EXAMPLES = [
    # A contraction that is a symptom, not a denial. "I can't breathe" is an
    # emergency; treating it as a denial would withhold the escalation.
    "I can't breathe",
    "I cannot breathe",
    "I can\u2019t catch my breath",
    "I couldn't breathe",
]


@pytest.mark.parametrize("text", NON_CUE_EXAMPLES)
def test_breathing_contractions_are_not_cues(text):
    pattern = "breathe|breath"
    match = search_unnegated(pattern, text)
    assert match is not None, f"{text!r} was treated as a denial"


# ---------------------------------------------------------------------------
# Pseudo-negation: uncertainty about a real symptom is not a denial
# ---------------------------------------------------------------------------
PSEUDO_EXAMPLES = [
    f"I am not sure if I have {SYMPTOM}",
    f"not certain whether this is {SYMPTOM}",
    f"unsure about the {SYMPTOM}",
    f"unclear if {SYMPTOM}",
    f"I can't tell if it is {SYMPTOM}",
    f"maybe {SYMPTOM}",
    f"possibly {SYMPTOM}",
    f"might be {SYMPTOM}",
    f"rule out {SYMPTOM}",
    f"r/o {SYMPTOM}",
    f"question of {SYMPTOM}",
]


@pytest.mark.parametrize("text", PSEUDO_EXAMPLES)
def test_pseudo_negation_is_not_a_denial(text):
    assert is_negated(text, text.index(SYMPTOM)) is False
    assert search_unnegated(SYMPTOM, text) is not None


def test_pseudo_negation_with_curly_apostrophe():
    # "can’t tell" with a typographic apostrophe is what a phone keyboard emits.
    text = f"I can\u2019t tell if this is {SYMPTOM}"
    assert is_negated(text, text.index(SYMPTOM)) is False


@pytest.mark.parametrize("text", [
    "I could not sleep because of chest pain",
    "I couldn't sleep because of chest pain",
    "I can't eat because of chest pain",
    "I can't walk due to chest pain",
    "she is unable to lie flat because of chest pain",
    "they couldn't work from the chest pain",
])
def test_a_functional_impact_clause_does_not_deny_the_cause(text):
    """
    "I could not sleep because of chest pain" reports the chest pain.

    The cue belongs to the functional-impact verb, and the causal connector ends
    its reach. Before the fix this denied the chest pain and the tier dropped
    from EMERGENCY to UNDETERMINED.
    """
    assert search_unnegated(SYMPTOM, text) is not None


@pytest.mark.parametrize("text", [
    # A real denial after the functional clause is still a denial.
    "couldn't sleep, no chest pain",
    # A causal connector must not un-deny a plain denial.
    "no chest pain because of the fall",
    "no fever because I took paracetamol",
    "denies chest pain due to the tablets",
])
def test_a_real_denial_survives_the_functional_impact_exception(text):
    """The escape hatch is narrow: it must not flip denials into findings."""
    symptom = "fever" if "fever" in text else SYMPTOM
    assert is_negated(text, text.index(symptom)) is True
    assert search_unnegated(symptom, text) is None


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Still open, and a different defect from the functional-impact fix: a "
        "bare 'not' with a non-causal connector ('and') still negates the later "
        "symptom, so 'he did not rest and has chest pain' denies the chest pain "
        "and the tier drops from EMERGENCY to UNDETERMINED. Telling 'not <verb>' "
        "from 'not <finding>' in general needs part-of-speech knowledge, so it is "
        "reported for review rather than guessed at. When this starts passing, "
        "delete the marker and the entry in DIVERGENCES.md."
    ),
)
@pytest.mark.parametrize("text", [
    "he did not rest and has chest pain",
])
def test_bare_not_before_a_verb_does_not_deny_a_later_symptom(text):
    assert search_unnegated(SYMPTOM, text) is not None


# ---------------------------------------------------------------------------
# Clause boundaries: a cue never reaches into the next clause
# ---------------------------------------------------------------------------
BOUNDARIES = [
    ", ", "; ", ": ", ". ", "! ", "? ", "\n",
    " but ", " however ", " although ", " though ", " except ", " apart from ",
    " other than ", " besides ", " yet ", " instead ",
    # Dashes are used as sentence separators constantly in typed messages. They
    # must end the scope like any other boundary, or a denial swallows the next
    # complaint - which routes the patient *down*.
    " - ", " \u2013 ", " \u2014 ",
]


@pytest.mark.parametrize("boundary", BOUNDARIES)
def test_boundary_ends_the_negation_scope(boundary):
    text = f"no fever{boundary}{SYMPTOM}"
    assert is_negated(text, text.index(SYMPTOM)) is False, (
        f"a denial reached across {boundary!r} and swallowed {SYMPTOM!r}"
    )
    assert search_unnegated(SYMPTOM, text) is not None


def test_dash_separated_emergency_is_not_swallowed_by_an_earlier_denial():
    """The concrete failure: "no fever - now he is confused" must flag confusion."""
    from medtriage.engine.risk import assess_clinical_risk
    from medtriage.engine.extractor import extract_medical_entities

    for separator in (" - ", " \u2013 ", " \u2014 "):
        narrative = f"no fever{separator}now he is confused and sleepy"
        risk = assess_clinical_risk(extract_medical_entities(narrative))
        assert "Confusion/altered consciousness" in risk["red_flags_present"], (
            f"{narrative!r}: the earlier denial negated the later symptom"
        )


def test_intra_word_hyphen_does_not_end_the_scope():
    # The dash rule is space-delimited on purpose. "shortness-of-breath" is one
    # word, so its hyphens must not act as clause breaks - otherwise an
    # intra-word hyphen would silently re-open a denial's scope onto the next
    # symptom in the same clause.
    text = "no shortness-of-breath and chest pain"
    assert is_negated(text, text.index("chest pain")) is True


def test_boundary_only_ends_the_scope_it_closes():
    # The clause *after* the boundary can still be denied by its own cue.
    text = f"I have no fever, and no {SYMPTOM}"
    assert is_negated(text, text.index(SYMPTOM)) is True


# ---------------------------------------------------------------------------
# Look-back window
# ---------------------------------------------------------------------------
class TestWindow:
    def test_cue_within_the_window_negates(self):
        text = "no" + " " * 28 + SYMPTOM
        assert is_negated(text, text.index(SYMPTOM)) is True

    def test_cue_beyond_the_window_does_not_reach(self):
        # A denial 130 characters away is in a different thought, not this clause.
        text = "no" + " " * 128 + SYMPTOM
        assert is_negated(text, text.index(SYMPTOM)) is False

    def test_boundary_beats_the_window(self):
        # Even inside the window, the last boundary wins.
        text = "no fever, " + "x " * 3 + SYMPTOM
        assert is_negated(text, text.index(SYMPTOM)) is False


# ---------------------------------------------------------------------------
# Postfix denial: the denial follows the symptom
# ---------------------------------------------------------------------------
POSTFIX_EXAMPLES = [
    f"{SYMPTOM} is absent",
    f"{SYMPTOM} was negative",
    f"{SYMPTOM} absent",
    f"{SYMPTOM} is not present",
    f"{SYMPTOM} is denied",
    f"{SYMPTOM}   are   absent",  # extra whitespace between the words
]


@pytest.mark.parametrize("text", POSTFIX_EXAMPLES)
def test_postfix_denial_is_detected(text):
    start = text.index(SYMPTOM)
    assert is_negated(text, start, start + len(SYMPTOM)) is True
    assert search_unnegated(SYMPTOM, text) is None


def test_postfix_denial_needs_the_match_end():
    # Without ``end`` the tail cannot be examined, so the symptom counts as
    # asserted. This is the contract that keeps the two call styles honest.
    text = f"{SYMPTOM} is absent"
    assert is_negated(text, 0) is False

    # And search_unnegated has to pass the end through, or every postfix denial
    # becomes an asserted symptom.
    assert search_unnegated(SYMPTOM, text) is None


def test_postfix_word_must_be_a_denial():
    assert is_negated(f"{SYMPTOM} is different today", 0, len(SYMPTOM)) is False


# ---------------------------------------------------------------------------
# search_unnegated
# ---------------------------------------------------------------------------
class TestSearchUnnegated:
    def test_returns_none_when_every_match_is_negated(self):
        assert search_unnegated(SYMPTOM, f"no {SYMPTOM}, denies {SYMPTOM}") is None

    def test_returns_the_first_asserted_match(self):
        text = f"no {SYMPTOM}, but {SYMPTOM} started an hour ago"
        match = search_unnegated(SYMPTOM, text)
        assert match is not None
        assert match.start() == text.index(SYMPTOM, text.index("but"))

    def test_string_pattern_is_case_sensitive_by_default(self):
        # The default has to be plain re semantics: a caller that wants
        # case-insensitive matching passes the flag, and nothing is hidden.
        assert search_unnegated("CHEST PAIN", SYMPTOM) is None
        assert search_unnegated("CHEST PAIN", SYMPTOM, re.IGNORECASE) is not None

    def test_flags_are_honoured_for_string_patterns(self):
        text = "No Chest Pain"
        assert search_unnegated("chest pain", text, re.IGNORECASE) is None
        match = search_unnegated("chest pain", text, re.IGNORECASE | re.IGNORECASE)
        assert match is None  # still negated; the flag changed nothing else

    def test_compiled_pattern_works(self):
        pattern = re.compile(SYMPTOM, re.IGNORECASE)
        assert search_unnegated(pattern, "CHEST PAIN") is not None
        assert search_unnegated(pattern, "no CHEST PAIN") is None

    def test_compiled_pattern_with_flags_does_not_raise(self):
        # Documented contract: flags are only used for string patterns. Passing
        # them anyway must be a no-op, not a ValueError from re.compile().
        pattern = re.compile(SYMPTOM)
        assert search_unnegated(pattern, SYMPTOM, re.IGNORECASE) is not None

    def test_returns_the_match_object(self):
        match = search_unnegated(r"(chest)\s+(pain)", f"I have {SYMPTOM} today")
        assert match is not None
        assert match.group(1) == "chest"
        assert match.group(2) == "pain"

    def test_no_match_at_all_is_none(self):
        assert search_unnegated(SYMPTOM, "sore ankle") is None


# ---------------------------------------------------------------------------
# Hypothesis: the invariant a cue must never break
# ---------------------------------------------------------------------------
#: Cues and boundaries drawn from the module's own vocabulary - the property is
#: about the relationship between the two, not about arbitrary unicode.
CUES = st.sampled_from(["no", "denies", "without", "negative for", "not"])
BETTER_BOUNDARIES = st.sampled_from(
    [", ", "; ", ". ", "\n", " but ", " however ", " - ", " \u2014 "]
)
SYMPTOMS = st.sampled_from(
    ["chest pain", "fever", "cough", "confusion", "shortness of breath"]
)


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(cue=CUES, symptom=SYMPTOMS)
def test_cue_negates_without_a_boundary(cue, symptom):
    text = f"{cue} {symptom}"
    assert is_negated(text, text.index(symptom)) is True
    assert search_unnegated(re.escape(symptom), text) is None


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(boundary=BETTER_BOUNDARIES, symptom=SYMPTOMS)
def test_boundary_always_wins_over_the_cue(boundary, symptom):
    """A cue never survives across a clause boundary, whatever the wording."""
    text = f"no fever{boundary}{symptom}"
    match = search_unnegated(re.escape(symptom), text)
    assert match is not None, (
        f"{text!r}: the cue reached across {boundary!r}"
    )

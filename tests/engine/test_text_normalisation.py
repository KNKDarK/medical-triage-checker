"""
Tests for the shared text normaliser and for the three engines agreeing on it.

The engines must never disagree about what a sentence says, so most of these
tests assert *equivalence*: a narrative typed with typographic quotes, extra
whitespace or a non-breaking space has to produce exactly the same entities,
red flags and care tier as the plain-ASCII version.
"""

import pytest

from medtriage.engine.risk import assess_clinical_risk
from medtriage.engine.router import route_patient
from medtriage.engine.extractor import extract_medical_entities
from medtriage.engine.text_normalisation import normalise, normalise_terms, tidy


class TestNormalise:
    def test_lowercases(self):
        assert normalise("CHEST PAIN") == "chest pain"

    def test_collapses_whitespace(self):
        assert normalise("  no \t chest \n\n pain  ") == "no chest pain"

    def test_maps_curly_apostrophes(self):
        assert normalise("I don\u2019t have fever") == "i don't have fever"
        assert normalise("I don\u2018t have fever") == normalise("I don't have fever")

    def test_maps_curly_quotes(self):
        assert normalise("\u201csevere\u201d pain") == '"severe" pain'

    def test_maps_dashes_and_minus_signs(self):
        assert normalise("chest pain \u2014 2 days") == "chest pain - 2 days"
        assert normalise("chest pain \u2212 2 days") == normalise("chest pain - 2 days")

    def test_maps_non_breaking_and_zero_width_spaces(self):
        assert normalise("no\u00a0chest\u00a0pain") == "no chest pain"
        assert normalise("chest\u200bpain") == "chestpain"

    def test_none_becomes_empty_string(self):
        assert normalise(None) == ""

    def test_is_idempotent(self):
        messy = "  I don\u2019t  have\u00a0CHEST pain \u2014 at all "
        once = normalise(messy)
        assert normalise(once) == once

    def test_tidy_preserves_case(self):
        assert tidy("I don\u2019t  have chest pain") == "I don't have chest pain"

    def test_normalise_terms_drops_blanks_and_duplicates(self):
        assert normalise_terms([" Severe  Pain ", "severe pain", "", None]) == ["severe pain"]

    def test_normalise_terms_handles_none(self):
        assert normalise_terms(None) == []


class TestEnginesAgreeOnNormalisedText:
    """Same sentence, different typography, same medical conclusion."""

    MANGLED = [
        ("I don't have chest pain", "I don\u2019t  have\u00a0chest pain"),
        ("no chest pain", "NO  CHEST  PAIN"),
        ("chest pain started 2 days ago", "chest pain \u2014 started 2 days ago"),
        ("denies fever, denies nausea", "denies  fever ,\u00a0denies  nausea"),
        ("i have a fever and a cough", "i have a fever\tand\na cough"),
    ]

    # Fields that feed matching. ``chief_complaint`` is deliberately excluded:
    # it is shown back to the patient with its own casing and only tidied.
    MATCHED_FIELDS = (
        "age", "sex", "symptoms_found", "negated_symptoms",
        "timeline_onset", "aggravating_or_alleviating_factors",
    )

    @pytest.mark.parametrize("plain,mangled", MANGLED)
    def test_extraction_identical(self, plain, mangled):
        plain_entities = extract_medical_entities(plain)
        mangled_entities = extract_medical_entities(mangled)
        assert {field: mangled_entities[field] for field in self.MATCHED_FIELDS} == {
            field: plain_entities[field] for field in self.MATCHED_FIELDS
        }

    @pytest.mark.parametrize("plain,mangled", MANGLED)
    def test_risk_and_tier_identical(self, plain, mangled):
        def outcome(text):
            entities = extract_medical_entities(text)
            risk = assess_clinical_risk(entities)
            decision = route_patient(entities, risk)
            return risk["red_flags_present"], decision["care_tier"]

        assert outcome(mangled) == outcome(plain)

    def test_curly_apostrophe_denial_does_not_become_a_symptom(self):
        entities = extract_medical_entities("I don\u2019t have chest pain")
        assert entities["symptoms_found"] == []
        assert "chest pain" in entities["negated_symptoms"]

    def test_chief_complaint_keeps_its_casing(self):
        entities = extract_medical_entities("Sudden Severe Headache")
        assert entities["chief_complaint"] == "Sudden Severe Headache"

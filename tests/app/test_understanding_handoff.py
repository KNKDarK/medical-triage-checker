"""
Tests for the "here's what I understood" step, return precautions and the
clinician handoff card.

The theme is the same as everywhere else in this repository: the text a patient
is shown and the text a clinician is handed must be the same text the rules
actually scored. These tests pin that, and pin the fact that every precaution
carries a time bound (an advice line without a deadline is not advice).
"""

import os
import re

import pytest


from medtriage.engine.assessment import assess_narrative, build_assessment
from medtriage.engine.checklist import entities_from_checklist, vitals_from_checklist
from medtriage.engine.risk import ClinicalRiskAssessmentEngine
from medtriage.engine.router import TIER_RANK
from medtriage.intake.handoff import build_handoff
from medtriage.intake.precautions import emergency_phrases, return_precautions
from medtriage.engine.risk import assess_clinical_risk
from medtriage.engine.extractor import extract_medical_entities
from medtriage.intake.understanding import (
    EXTREME_READING_NOTE,
    PEDIATRIC_VITALS_WARNING,
    absence_phrases,
    correct_entities,
    extreme_reading_warnings,
    entity_signature,
    format_findings,
    paediatric_vitals_warning,
    parse_terms,
    understanding_summary,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestParseTerms:
    def test_splits_on_commas_semicolons_and_newlines(self):
        assert parse_terms("chest pain, fever; nausea\ncough") == [
            "chest pain", "fever", "nausea", "cough",
        ]

    def test_normalises_and_deduplicates(self):
        assert parse_terms("  Chest   PAIN , chest pain ") == ["chest pain"]

    def test_blank_text_is_empty(self):
        assert parse_terms("") == []
        assert parse_terms(None) == []
        assert parse_terms(" , ; \n ") == []

    def test_format_findings_round_trips(self):
        assert parse_terms(format_findings(["chest pain", "fever"])) == ["chest pain", "fever"]


class TestCorrections:
    def test_correction_changes_the_tier(self):
        entities = entities_from_checklist(emergency_symptoms=["Chest pain or pressure"])
        assert build_assessment(entities).tier == "EMERGENCY"

        corrected = correct_entities(entities, findings="mild fatigue")
        assert build_assessment(corrected).tier == "HOME-CARE"

    def test_correction_refreshes_the_chief_complaint(self):
        # The chief complaint feeds the same matchers; a stale one would keep
        # matching the symptom the patient just removed.
        entities = entities_from_checklist(emergency_symptoms=["Chest pain or pressure"])
        corrected = correct_entities(entities, findings="mild fatigue")
        assert corrected["chief_complaint"] == "mild fatigue"
        assert "chest pain" not in corrected["chief_complaint"]

    def test_adding_a_finding_escalates(self):
        entities = entities_from_checklist(general_symptoms=["Fatigue"])
        corrected = correct_entities(entities, findings="mild fatigue, chest pain")
        assert build_assessment(corrected).tier == "EMERGENCY"

    def test_denials_are_kept_separate_from_findings(self):
        corrected = correct_entities(
            entities_from_checklist(general_symptoms=["Fatigue"]),
            findings="mild fatigue",
            denials="chest pain, fever",
        )
        assert corrected["symptoms_found"] == ["mild fatigue"]
        assert corrected["negated_symptoms"] == ["chest pain", "fever"]
        assert build_assessment(corrected).tier == "HOME-CARE"

    def test_a_contradiction_keeps_the_finding(self):
        corrected = correct_entities(
            entities_from_checklist(general_symptoms=["Fatigue"]),
            findings="fever",
            denials="fever",
        )
        assert corrected["symptoms_found"] == ["fever"]
        assert corrected["negated_symptoms"] == []

    def test_clearing_the_findings_is_honoured(self):
        corrected = correct_entities(
            entities_from_checklist(emergency_symptoms=["Chest pain or pressure"]),
            findings="",
        )
        assert corrected["symptoms_found"] == []
        assert build_assessment(corrected).tier in TIER_RANK

    def test_corrections_pass_the_shared_schema_validator(self):
        # correct_entities validates, so a correction cannot smuggle a malformed
        # payload past the engines.
        with pytest.raises(ValueError):
            correct_entities(entities_from_checklist(), age=200)

    def test_untouched_fields_are_preserved(self):
        entities = entities_from_checklist(age=41, duration_days=4, general_symptoms=["Fatigue"])
        corrected = correct_entities(entities, timeline="2 days")
        assert corrected["age"] == 41
        assert corrected["timeline_onset"] == "2 days"
        assert corrected["symptoms_found"] == entities["symptoms_found"]


class TestUnderstandingSummary:
    def test_reports_findings_denials_and_missing_vitals(self):
        entities = correct_entities(
            entities_from_checklist(general_symptoms=["Fatigue"]),
            findings="mild fatigue", denials="fever",
        )
        summary = understanding_summary(entities, vitals_from_checklist(101.0, None, None, None))
        assert summary["findings"] == ["mild fatigue"]
        assert summary["denials"] == ["fever"]
        assert summary["measured_vitals"]["Temperature"] == "101.0 \u00b0F"
        assert "Heart rate" in summary["unmeasured_vitals"]

    def test_signature_is_stable_and_detects_change(self):
        entities = entities_from_checklist(general_symptoms=["Fatigue"])
        first = entity_signature(entities)
        assert first == entity_signature(entities)
        assert first != entity_signature(entities, vitals_from_checklist(spo2=97))


class TestReturnPrecautions:
    def test_every_tier_has_precautions(self):
        for tier in TIER_RANK:
            assert return_precautions(tier), tier

    @pytest.mark.parametrize("tier", ["HOME-CARE", "NON-URGENT", "URGENT", "UNDETERMINED"])
    def test_bounds_are_explicit(self, tier):
        text = " ".join(return_precautions(tier))
        assert re.search(r"\b(hours?|days?|today|now)\b", text), tier
        assert "call emergency services" in text.lower()

    def test_home_care_has_a_follow_up_deadline(self):
        text = " ".join(return_precautions("HOME-CARE")).lower()
        assert "12 hours" in text
        assert "3 days" in text

    def test_non_urgent_has_a_follow_up_deadline(self):
        text = " ".join(return_precautions("NON-URGENT")).lower()
        assert "3 days" in text
        assert "7 days" in text

    def test_emergency_tier_says_now(self):
        text = " ".join(return_precautions("EMERGENCY")).lower()
        assert "now" in text
        assert "do not drive yourself" in text

    def test_emergency_list_is_derived_from_the_red_flag_tables(self):
        engine = ClinicalRiskAssessmentEngine()
        descriptions = " ".join(
            rule.description.lower()
            for table in (engine.ABSENCE_RED_FLAGS, engine.CRITICAL_RED_FLAGS,
                          engine.VITAL_RED_FLAGS)
            for rule in table.values()
        )
        phrases = emergency_phrases()
        assert "chest pain/pressure" in phrases
        assert "not breathing" in phrases
        for phrase in phrases:
            first_word = phrase.split()[0]
            assert first_word in descriptions, phrase

    def test_unknown_tier_raises(self):
        with pytest.raises(KeyError):
            return_precautions("PROBABLY FINE")


class TestClinicianHandoff:
    def test_contains_everything_a_clinician_needs(self):
        entities = correct_entities(
            entities_from_checklist(age=34, emergency_symptoms=["Chest pain or pressure"]),
            findings="chest pain", denials="fever",
        )
        vitals = vitals_from_checklist(101.2, 112, 94, None)
        assessment = build_assessment(entities, vitals)
        card = build_handoff(entities, vitals, assessment)

        assert "chest pain" in card
        assert "fever" in card                    # the denial
        assert "Temperature: 101.2" in card
        assert "Systolic BP: not measured" in card
        assert assessment.tier in card
        assert assessment.ruleset_version in card
        assert assessment.disclaimer in card
        assert "WHAT THEY WILL WANT TO CHECK" in card
        for item in assessment.missing_data:
            assert item in card

    def test_missing_data_is_not_rendered_as_normal(self):
        entities = entities_from_checklist(general_symptoms=["Fatigue"])
        assessment = build_assessment(entities)
        card = build_handoff(entities, {}, assessment)
        assert "not measured" in card
        assert "not a clean bill" not in card     # wording is the UI's, not the card's

    def test_card_is_plain_text(self):
        entities = entities_from_checklist(emergency_symptoms=["Chest pain or pressure"])
        assessment = build_assessment(entities)
        card = build_handoff(entities, {}, assessment)
        assert "<" not in card and ">" not in card

    def test_user_text_cannot_inject_markup(self):
        # The card is text, so a script tag in a finding is inert; this pins that
        # nothing in the rendering pipeline rewrites it into HTML.
        entities = correct_entities(
            entities_from_checklist(), findings="<script>alert(1)</script>"
        )
        card = build_handoff(entities, {}, build_assessment(entities))
        assert "<script>" in card  # plain text, not executed anywhere

    def test_free_text_and_checklist_cards_agree(self):
        narrative_card = build_handoff(
            entities_from_checklist(emergency_symptoms=["Chest pain or pressure"]),
            {},
            assess_narrative("chest pain"),
        )
        assert "WHAT TO TELL THE CLINICIAN" in narrative_card


class TestRawNarrativeSurvivesCorrections:
    """
    Corrections change what the rules see, never what the patient said.

    Without this, a patient who edits the extraction silently rewrites their own
    history - and the clinician gets a card that no longer matches the words the
    patient used.
    """

    def test_extractor_keeps_the_words_verbatim(self):
        entities = extract_medical_entities("He is not breathing")
        assert entities["raw_narrative"] == "He is not breathing"

    def test_correction_preserves_the_raw_narrative(self):
        entities = extract_medical_entities("he is not breathing")
        corrected = correct_entities(entities, findings="mild fatigue")
        assert corrected["raw_narrative"] == entities["raw_narrative"]
        assert corrected["symptoms_found"] == ["mild fatigue"]

    def test_removing_an_arrest_phrase_stops_it_firing(self):
        entities = extract_medical_entities("he is not breathing")
        assert build_assessment(entities).tier == "EMERGENCY"

        corrected = correct_entities(entities, findings="mild fatigue")
        assessment = build_assessment(corrected)
        assert assessment.tier != "EMERGENCY"
        assert "Not breathing (respiratory arrest)" not in assessment.red_flags

    def test_raw_narrative_never_feeds_the_matchers(self):
        # If it did, the removed arrest phrase would keep firing.
        corrected = correct_entities(
            extract_medical_entities("he is not breathing"), findings="mild fatigue"
        )
        risk = assess_clinical_risk(corrected)
        assert risk["red_flags_present"] == []

    def test_handoff_shows_both_the_words_and_the_correction(self):
        corrected = correct_entities(
            extract_medical_entities("he is not breathing"), findings="mild fatigue"
        )
        card = build_handoff(corrected, {}, build_assessment(corrected), corrected=True)
        assert "ORIGINAL WORDS" in card
        assert "he is not breathing" in card
        assert "Findings: mild fatigue" in card
        assert "I edited the findings" in card

    def test_handoff_says_nothing_about_editing_when_untouched(self):
        entities = extract_medical_entities("mild fatigue")
        card = build_handoff(entities, {}, build_assessment(entities))
        assert "he is not breathing" not in card
        assert "I edited the findings" not in card


class TestPaediatricVitalsWarning:
    def test_warning_only_when_under_18_and_vitals_present(self):
        vitals = vitals_from_checklist(101.0, 100, 97, 110)
        assert paediatric_vitals_warning(7, vitals) == PEDIATRIC_VITALS_WARNING
        assert paediatric_vitals_warning(17, vitals) == PEDIATRIC_VITALS_WARNING
        assert paediatric_vitals_warning(18, vitals) is None
        assert paediatric_vitals_warning(7, {}) is None
        assert paediatric_vitals_warning(7, None) is None
        assert paediatric_vitals_warning(None, vitals) is None

    def test_warning_reaches_the_understanding_summary(self):
        summary = understanding_summary(
            entities_from_checklist(age=9, general_symptoms=["Fatigue"]),
            vitals_from_checklist(101.5, None, None, None),
        )
        assert summary["warning"] == PEDIATRIC_VITALS_WARNING

    def test_warning_reaches_the_handoff_card(self):
        entities = entities_from_checklist(age=9, general_symptoms=["Fatigue"])
        vitals = vitals_from_checklist(101.5, None, None, None)
        card = build_handoff(entities, vitals, build_assessment(entities, vitals))
        assert "ADULT VITAL RANGES ONLY" in card
        assert PEDIATRIC_VITALS_WARNING in card

    def test_no_warning_for_adults(self):
        entities = entities_from_checklist(age=34, general_symptoms=["Fatigue"])
        vitals = vitals_from_checklist(101.5, None, None, None)
        card = build_handoff(entities, vitals, build_assessment(entities, vitals))
        assert "ADULT VITAL RANGES ONLY" not in card


class TestHandoffIsPlainText:
    """The card is copied into messages; it must never be HTML."""

    def test_card_is_rendered_as_plain_text_in_the_app(self):
        # st.code (Streamlit escapes its content) and a .txt download - the app
        # never passes the card through unsafe_allow_html.
        source = open(os.path.join(REPO_ROOT, "src", "medtriage", "ui", "streamlit_app.py"),
                      encoding="utf-8").read()
        assert "st.code(_handoff" in source
        assert "build_handoff(" in source
        assert "unsafe_allow_html=True,\n        )" not in source.split("st.code(_handoff")[1][:400]

    def test_card_has_no_html_escapes_of_its_own(self):
        entities = correct_entities(
            entities_from_checklist(), findings="<b>pain</b> & co"
        )
        card = build_handoff(entities, {}, build_assessment(entities))
        # html.escape() would turn these into &lt;b&gt;; the card is text, so the
        # characters stay as the patient typed them and are never interpreted.
        assert "<b>pain</b> & co" in card
        assert "&lt;" not in card


class TestAbsentFunctionQuoting:
    """QA-04: a finding the phrase list cannot extract, shown verbatim.

    "he is not breathing" is an absence rule, so the tier is right - but nothing
    lands in ``symptoms_found``, and the card said "Findings: none recorded".
    """

    def test_the_phrases_are_found_in_the_patients_words(self):
        assert absence_phrases("he is not breathing") == ["not breathing"]
        assert absence_phrases("no pulse and not responding") == [
            "no pulse", "not responding"]
        assert absence_phrases("bleeding won't stop") == ["bleeding won't stop"]

    def test_ordinary_text_yields_nothing(self):
        assert absence_phrases("chest pain for 30 minutes") == []
        assert absence_phrases("") == []
        assert absence_phrases(None) == []

    def test_the_card_quotes_them_without_a_diagnosis(self):
        narrative = "my father is not breathing"
        entities = extract_medical_entities(narrative)
        assessment = assess_narrative(narrative)
        card = build_handoff(entities, {}, assessment, include_tier=False)
        assert "In the patient's own words" in card
        assert '"not breathing"' in card
        assert "respiratory arrest" not in card
        # No tier in intake mode, before or after this change.
        assert "THIS TOOL'S TIER" not in card
        assert "EMERGENCY" not in card

    def test_red_flag_reasons_reach_the_prototype_but_not_the_patient(self):
        """A red-flag reason names a diagnosis ("(ACS/MI risk)"); intake may not."""
        narrative = "chest pain for 30 minutes and sweating"
        entities = extract_medical_entities(narrative)
        assessment = assess_narrative(narrative)
        prototype = build_handoff(entities, {}, assessment)
        intake = build_handoff(entities, {}, assessment, include_tier=False)
        assert "ACS/MI risk" in prototype
        assert "ACS/MI risk" not in intake
        # The finding itself is still there, in the patient's words.
        assert "Findings: chest pain, sweating" in intake
        assert "Reason: Reported: chest pain" in intake

    def test_a_normal_card_has_no_such_line(self):
        narrative = "chest pain for 30 minutes"
        entities = extract_medical_entities(narrative)
        card = build_handoff(entities, {}, assess_narrative(narrative),
                             include_tier=False)
        assert "In the patient's own words" not in card


class TestDisplayVocabulary:
    """QA-12/QA-13: no engine keys reach a human."""

    def test_measured_vitals_carry_labels_and_units(self):
        summary = understanding_summary(
            entities_from_checklist(general_symptoms=["Fatigue"]),
            vitals_from_checklist(101.4, 118, 93, 88),
        )
        assert summary["measured_vitals"] == {
            "Temperature": "101.4 °F",
            "Heart rate": "118 bpm",
            "SpO2": "93%",
            "Systolic BP": "88 mmHg",
        }
        assert summary["unmeasured_vitals"] == []

    def test_unmeasured_vitals_are_named_not_keyed(self):
        summary = understanding_summary(entities_from_checklist(general_symptoms=["Fatigue"]))
        assert summary["unmeasured_vitals"] == [
            "Temperature", "Heart rate", "SpO2", "Systolic BP"]

    def test_the_card_missing_list_uses_the_same_words(self):
        narrative = "chest pain for 30 minutes"
        entities = extract_medical_entities(narrative)
        card = build_handoff(entities, {}, assess_narrative(narrative),
                             include_tier=False)
        for line in ("- Temperature not measured", "- Heart rate not measured",
                     "- SpO2 not measured", "- Systolic BP not measured"):
            assert line in card
        assert "heart_rate" not in card


class TestExtremeReadingCheck:
    """QA-05: an input-sanity prompt, not a tier."""

    def test_a_low_reading_is_flagged_in_a_neutral_way(self):
        warnings = extreme_reading_warnings({"spo2": 60})
        assert len(warnings) == 1
        assert "SpO2 60%" in warnings[0]
        assert "call 112 or 108" in warnings[0]
        assert EXTREME_READING_NOTE in warnings[0]
        for forbidden in ("EMERGENCY", "URGENT", "UNDETERMINED", "tier"):
            assert forbidden not in warnings[0]

    @pytest.mark.parametrize("vitals", [
        {"temperature": 95.0}, {"temperature": 103.9}, {"heart_rate": 45},
        {"heart_rate": 140}, {"spo2": 90}, {"blood_pressure": "90"},
        {"blood_pressure": "180"}, {},
    ])
    def test_readings_at_the_edge_are_not_flagged(self, vitals):
        assert extreme_reading_warnings(vitals) == []

    @pytest.mark.parametrize("vitals, expected", [
        ({"temperature": 94.9}, "Temperature"),
        ({"temperature": 104.0}, "Temperature"),
        ({"heart_rate": 44}, "Heart rate"),
        ({"heart_rate": 141}, "Heart rate"),
        ({"spo2": 89}, "SpO2"),
        ({"blood_pressure": "89"}, "Systolic BP"),
        ({"blood_pressure": "181"}, "Systolic BP"),
    ])
    def test_beyond_the_edge_is_flagged(self, vitals, expected):
        warnings = extreme_reading_warnings(vitals)
        assert warnings and warnings[0].startswith(expected)

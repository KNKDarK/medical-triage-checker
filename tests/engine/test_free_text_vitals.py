"""
Free-text vitals: read the numbers, refuse to guess, never drop a reading.

The contract these tests pin:

* a number written in prose is scored exactly as if it had been typed into the
  labelled field (same ``build_vitals`` thresholds, no second copy);
* a temperature without a unit is never guessed into °C or °F - it is reported
  back and the patient is asked;
* an implausible reading ("HR 400") produces a patient-facing warning, not a
  crash and not silence;
* the paediatric guardrail survives the free-text door.

Run: ``python -m pytest -q test_free_text_vitals.py``
"""

import pytest

from medtriage.engine.assessment import Assessment, assess_narrative, build_assessment
from medtriage.engine.checklist import entities_from_checklist, vitals_from_checklist
from medtriage.engine.risk import build_vitals
from medtriage.intake.handoff import build_handoff
from medtriage.engine.extractor import extract_medical_entities, extract_vitals
from medtriage.intake.understanding import PEDIATRIC_VITALS_WARNING, understanding_summary


class TestParsing:
    @pytest.mark.parametrize("text, key, value", [
        ("my BP is 180/110", "blood_pressure", "180"),
        ("bp is 180 over 110", "blood_pressure", "180"),
        ("blood pressure 90 by 60", "blood_pressure", "90"),
        ("sbp 85", "blood_pressure", "85"),
        ("pulse is 45", "heart_rate", 45),
        ("heart rate 130 bpm", "heart_rate", 130),
        ("hr 88", "heart_rate", 88),
        ("o2 sat 88", "spo2", 88),
        ("oxygen is 91%", "spo2", 91),
        ("my temp is 102 F", "temperature", 102),
        ("temp 39 C", "temperature", 102.2),
        ("39°C", "temperature", 102.2),
        ("39.4 C", "temperature", 102.9),
        ("102 F", "temperature", 102),
    ])
    def test_a_written_number_becomes_a_measurement(self, text, key, value):
        assert extract_vitals(text).values[key] == value

    def test_a_narrative_without_numbers_reads_nothing(self):
        read = extract_vitals("I feel terrible and my chest is tight")
        assert read.values == {}
        assert read.warnings == []

    def test_the_original_words_are_kept(self):
        read = extract_vitals("my BP is 180/110")
        assert read.raw["systolic_bp"] == "BP is 180/110"

    def test_an_age_and_sex_is_not_a_temperature(self):
        """"68 F" is someone's age and sex, not 68 °F."""
        assert extract_vitals("68 F with chest pain").values == {}


class TestUnitlessTemperature:
    @pytest.mark.parametrize("text, value", [
        ("temp 39", 39.0),
        ("fever 102", 102.0),
        ("temperature 38.5", 38.5),
    ])
    def test_a_unitless_temperature_is_never_guessed(self, text, value):
        read = extract_vitals(text)
        assert read.unknown_temperature == value
        assert "temperature" not in read.values
        assert any("no unit" in warning for warning in read.warnings)

    def test_the_patient_is_asked_instead_of_hypothermia(self):
        """39 without a unit must not be scored as 39 °F (hypothermia)."""
        assessment = assess_narrative("temp 39 and I feel cold")
        assert assessment.tier != "EMERGENCY" or "temperature" not in str(assessment.reasons)
        assert any("no unit" in warning for warning in assessment.vitals_warnings)
        assert not any("Measured temperature" in reason for reason in assessment.reasons)

    def test_a_unit_resolves_it(self):
        assert extract_vitals("temp 39 C").values["temperature"] == 102.2
        assert extract_vitals("temp 100.4 F").values["temperature"] == 100.4

    def test_an_implausible_fahrenheit_is_refused_with_a_hint(self):
        """"temp 39 F" is not a plausible Fahrenheit reading; say so, do not score it."""
        read = extract_vitals("temp 39 F")
        assert read.values == {}
        assert any("Did you mean °C?" in warning for warning in read.warnings)


class TestImpossibleValues:
    @pytest.mark.parametrize("text, label", [
        ("HR 400", "Heart rate"),
        ("SpO2 150", "SpO2"),
        ("sbp 400", "Systolic BP"),
        ("temp 400°C", "Temperature"),
    ])
    def test_an_impossible_reading_warns_and_is_not_scored(self, text, label):
        read = extract_vitals(text)
        assert read.values == {}
        assert read.warnings and label in read.warnings[0]
        assert "Double-check the number and the unit." in read.warnings[0]

    def test_an_impossible_reading_does_not_crash_the_pipeline(self):
        assessment = assess_narrative("HR 400 and chest pain")
        assert assessment.tier == "EMERGENCY"
        assert any("Heart rate 400 bpm" in warning for warning in assessment.vitals_warnings)

    def test_the_warning_reaches_the_handoff(self):
        narrative = "HR 400 and chest pain"
        entities = extract_medical_entities(narrative)
        assessment = assess_narrative(narrative)
        card = build_handoff(entities, extract_vitals(narrative).values, assessment)
        assert "Heart rate 400 bpm" in card


class TestParityWithTheChecklist:
    @pytest.mark.parametrize("narrative, checklist_vitals", [
        ("oxygen is 91% and I feel breathless", {"spo2": 91}),
        ("my BP is 180/110", {"systolic_bp": 180}),
        ("pulse is 45", {"heart_rate": 45}),
        ("my temp is 104 F", {"temperature_f": 104}),
    ])
    def test_both_front_doors_agree_on_the_tier(self, narrative, checklist_vitals):
        typed = assess_narrative(narrative)

        checklist_entities = entities_from_checklist(general_symptoms=["Weakness"])
        checklist_vitals_dict = vitals_from_checklist(**checklist_vitals)
        checklist = build_assessment(checklist_entities, checklist_vitals_dict)

        # The vital alone must not produce different scores for the same numbers.
        typed_vital_reasons = [r for r in typed.reasons if r.startswith("Measured")]
        checklist_vital_reasons = [r for r in checklist.reasons if r.startswith("Measured")]
        assert typed_vital_reasons == checklist_vital_reasons

    def test_a_labelled_field_wins_over_the_same_number_in_prose(self):
        """What the patient typed into the field is what gets scored."""
        explicit = assess_narrative("o2 sat 88 and chest pain", build_vitals(spo2=95))
        prose_only = assess_narrative("o2 sat 88 and chest pain")
        assert "Critical oxygen level (88%)" in prose_only.red_flags
        assert "Critical oxygen level (88%)" not in explicit.red_flags


class TestPaediatricGuardrail:
    def test_a_childs_free_text_vitals_still_warn(self):
        narrative = "my 6 year old has a heart rate 130 bpm and a fever"
        entities = extract_medical_entities(narrative)
        assert entities["age"] == 6
        summary = understanding_summary(entities, extract_vitals(narrative).values)
        assert summary["warning"] == PEDIATRIC_VITALS_WARNING

    def test_the_paediatric_warning_reaches_the_handoff(self):
        narrative = "my 6 year old has chest pain, o2 sat 88"
        entities = extract_medical_entities(narrative)
        read = extract_vitals(narrative)
        assessment = assess_narrative(narrative)
        card = build_handoff(entities, read.values, assessment)
        assert "ADULT VITAL RANGES ONLY" in card


class TestAssessmentContract:
    def test_vitals_warnings_are_frozen_into_the_result(self):
        assessment = assess_narrative("HR 400")
        assert isinstance(assessment, Assessment)
        assert isinstance(assessment.vitals_warnings, tuple)
        assert assessment.to_dict()["vitals_warnings"]

    def test_warnings_are_passed_through_explicitly(self):
        assessment = build_assessment({}, {"spo2": 97}, vitals_warnings=["custom warning"])
        assert assessment.vitals_warnings == ("custom warning",)

    def test_free_text_vitals_reach_the_score(self):
        with_vitals = assess_narrative("chest pain and o2 sat 88")
        without_vitals = assess_narrative("chest pain")
        assert with_vitals.score > without_vitals.score
        assert "Critical oxygen level (88%)" in with_vitals.red_flags

    @pytest.mark.parametrize("narrative", [
        "bp is 180 over 110", "pulse is 45", "o2 sat 88", "temp 39",
        "HR 400", "SpO2 150", "sbp 400", "temp 400°C",
    ])
    def test_no_free_text_vital_crashes_the_pipeline(self, narrative):
        assessment = assess_narrative(narrative)
        assert assessment.tier in {"EMERGENCY", "URGENT", "NON-URGENT",
                                   "HOME-CARE", "UNDETERMINED"}


class TestBareSystolicReading:
    """``bp 400`` with no diastolic (QA-10, QA-11).

    Only the ``120/80`` shape was matched, so a bare number after "bp" - the way
    people actually type a single reading - was invisible: no value, and no
    warning that the value was impossible.
    """

    @pytest.mark.parametrize("text, label", [
        ("bp 400", "Systolic BP 400 mmHg"),
        ("bp 20", "Systolic BP 20 mmHg"),
        ("blood pressure 400", "Systolic BP 400 mmHg"),
    ])
    def test_an_impossible_bare_reading_warns_and_is_not_scored(self, text, label):
        read = extract_vitals(text)
        assert read.values == {}
        assert read.warnings and label in read.warnings[0]

    @pytest.mark.parametrize("text, expected", [
        ("bp 140 today", "140"),
        ("my bp is 95", "95"),
        ("blood pressure 120/80", "120"),
    ])
    def test_a_plausible_bare_reading_is_still_read(self, text, expected):
        assert extract_vitals(text).values.get("blood_pressure") == expected

    def test_a_dose_is_not_a_reading(self):
        """"bp 400 mg twice a day" is a medication, not a blood pressure."""
        read = extract_vitals("bp 400 mg twice a day")
        assert read.values == {}
        assert read.warnings == []

    def test_the_warning_is_one_plain_sentence_per_reading(self):
        warning = extract_vitals("bp 400").warnings[0]
        assert warning.count("Double-check") == 1
        # No engine key, no exception text, no second copy of the advice.
        assert "systolic_bp" not in warning
        assert "heart_rate" not in warning
        assert "(" not in warning
        assert warning.endswith("It has not been added to the card.")

    def test_a_typed_temperature_slip_keeps_its_unit_hint(self):
        warning = extract_vitals("temp 39 F").warnings[0]
        assert "Did you mean °C?" in warning

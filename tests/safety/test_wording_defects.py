"""
The three small ConText / wording defects, pinned one commit at a time.

1. **Functional-impact negation** - "I could not sleep because of chest pain"
   used to deny the chest pain (EMERGENCY -> UNDETERMINED). Fixed in
   ``negation._functional_impact_denial``; the negative controls live next to the
   fix in ``test_negation.py``.

2. **"heart attack" without the words "chest pain"** - the phrase is not in the
   symptom vocabulary, so it never becomes a finding. That is a recorded gap, not
   a fix here: adding it would change the symptom tables and the ruleset hash.
   What these tests pin is the part that matters clinically - acute phrasing
   escalates, and a *past* heart attack does not.

3. **ConText wording** - "I had a seizure as a child" alone stays historical
   (never EMERGENCY), and a third party is described in the third person however
   the sentence is built ("chest pain in my mother", "my son isn't breathing").

Run: ``python -m pytest -q test_wording_defects.py``
"""

import pytest

from medtriage.engine.assessment import assess_narrative
from medtriage.intake.handoff import build_handoff
from medtriage.engine.extractor import extract_medical_entities, extract_vitals
from medtriage.intake.understanding import SUBJECT_OTHER, for_person, subject_label, understanding_summary

MYOCARDIAL = "Suspected myocardial infarction"


# ---------------------------------------------------------------------------
# 1. functional-impact negation
# ---------------------------------------------------------------------------
class TestFunctionalImpactNegation:
    @pytest.mark.parametrize("text", [
        "I could not sleep because of chest pain",
        "I couldn't eat because of chest pain",
        "I am unable to walk due to chest pain",
    ])
    def test_the_cause_is_not_denied(self, text):
        assert assess_narrative(text).tier == "EMERGENCY"

    def test_the_denial_does_not_leak_into_the_next_clause(self):
        assert assess_narrative("couldn't sleep, no chest pain").tier != "EMERGENCY"


# ---------------------------------------------------------------------------
# 2. "heart attack"
# ---------------------------------------------------------------------------
class TestHeartAttack:
    @pytest.mark.parametrize("text", [
        "I'm having a heart attack",
        "I am having a heart attack",
        "heart attack",
        "I think I am having a heart attack right now",
    ])
    def test_acute_phrasing_escalates_without_the_words_chest_pain(self, text):
        assessment = assess_narrative(text)
        assert assessment.tier == "EMERGENCY", text
        assert MYOCARDIAL in assessment.red_flags, text

    @pytest.mark.parametrize("text", [
        "history of heart attack 5 years ago",
        "I had a heart attack 5 years ago",
        "my father had a heart attack in 2018",
    ])
    def test_a_past_heart_attack_does_not_escalate(self, text):
        assessment = assess_narrative(text)
        assert MYOCARDIAL not in assessment.red_flags, text
        assert assessment.tier != "EMERGENCY", text

    def test_the_symptom_vocabulary_gap_is_recorded_not_patched(self):
        """
        "heart attack" is not a symptom keyword, so it produces no finding.

        Pinned so nobody adds it by accident: it would change the symptom tables
        and the ruleset hash, and the escalation above does not need it.
        """
        entities = extract_medical_entities("history of heart attack 5 years ago")
        assert entities["symptoms_found"] == []
        assert entities["historical_symptoms"] == []

    def test_a_third_partys_heart_attack_still_escalates(self):
        assert assess_narrative("my dad had a heart attack in 2018, now I have chest pain").tier == "EMERGENCY"


# ---------------------------------------------------------------------------
# 3. ConText wording
# ---------------------------------------------------------------------------
class TestSeizureAsAChild:
    def test_alone_it_is_history_not_an_emergency(self):
        assessment = assess_narrative("I had a seizure as a child")
        assert assessment.tier == "UNDETERMINED"
        assert "Seizure activity" not in assessment.red_flags
        assert "seizure" not in [r for r in assessment.reasons if r.startswith("Reported")]

    def test_it_is_recorded_and_handed_off(self):
        entities = extract_medical_entities("I had a seizure as a child")
        assert entities["historical_symptoms"] == ["seizure"]
        assert entities["context_tags"]["seizure"] == ["past"]
        card = build_handoff(entities, {}, assess_narrative("I had a seizure as a child"))
        assert "Past / historical (not scored as current): seizure" in card

    def test_it_is_still_shown_to_the_patient(self):
        summary = understanding_summary(extract_medical_entities("I had a seizure as a child"))
        assert summary["history"] == ["seizure"]
        assert summary["findings"] == []


class TestPostfixExperiencer:
    @pytest.mark.parametrize("text, finding", [
        ("chest pain in my mother", "chest pain"),
        ("a cough for my son", "cough"),
        ("a rash on my daughter", "rash"),
    ])
    def test_someone_else_named_after_the_finding(self, text, finding):
        entities = extract_medical_entities(text)
        assert entities["experiencer"] == "other", text
        assert subject_label(entities) == SUBJECT_OTHER
        assert "family/other" in entities["context_tags"].get(finding, []), text

    def test_a_possessed_body_part_is_still_the_patient(self):
        entities = extract_medical_entities("chest pain in my chest")
        assert entities["experiencer"] == "patient"
        assert subject_label(entities) == "you"

    def test_a_third_party_arrest_keeps_emergency_wording(self):
        text = "my son isn't breathing"
        entities = extract_medical_entities(text)
        assessment = assess_narrative(text)
        assert assessment.tier == "EMERGENCY"
        assert entities["experiencer"] == "other"
        card = build_handoff(entities, extract_vitals(text).values, assessment)
        assert f"SUBJECT: {SUBJECT_OTHER}" in card
        assert for_person("Call 911 if you have chest pain.", entities) == (
            "Call 911 if they have chest pain."
        )

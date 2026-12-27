"""
The checklist front door: label mapping, parity with free text, and the
recorded differences from the scorer it replaced.

``checklist.py`` translates 48 UI labels into the rule vocabulary. Two failure
modes matter here and neither is about clinical judgement:

* a label that maps to nothing (the symptom silently disappears, and the tier
  gets *less* urgent than the user's input deserves);
* a label whose mapped phrase no longer matches any rule, which looks identical
  to a mapped label until someone checks the tier.

Both are caught below for every label, not just the ones with tests written by
hand. The ``RETIRED_SCORER_TIERS`` table is the frozen output of
``assess_checklist_symptoms`` (deleted in this commit) for the same single-label
input, so every behaviour change the unification caused is visible in one place.
"""

import dataclasses
import json

import pytest

from medtriage.engine.assessment import DISCLAIMER, Assessment, assess_narrative, build_assessment
from medtriage.engine.rules import all_rules
from medtriage.engine.checklist import (
    CHECKLIST_GROUPS,
    COMBINATION_PHRASES,
    LABEL_PHRASES,
    PAIN_LOCATION_PHRASES,
    all_labels,
    entities_from_checklist,
    phrases_for_labels,
    vitals_from_checklist,
)
from medtriage.engine.router import TIER_RANK
from medtriage.engine.extractor import extract_medical_entities, validate_extracted_entities

GROUP_KEYWORDS = {
    "emergency": "emergency_symptoms",
    "respiratory": "respiratory_symptoms",
    "digestive": "digestive_symptoms",
    "general": "general_symptoms",
    "neuro": "neuro_symptoms",
    "skin": "skin_symptoms",
}

# What ``assess_checklist_symptoms`` returned for the same single label, taken
# from its own test suite before it was deleted. Kept as data, not prose, so the
# comparison below is mechanical.
RETIRED_SCORER_TIERS = {
    # emergency
    "Chest pain or pressure": "EMERGENCY",
    # emergency
    "Severe shortness of breath": "EMERGENCY",
    # emergency
    "Sudden weakness/numbness (one side)": "EMERGENCY",
    # emergency
    "Difficulty speaking": "EMERGENCY",
    # emergency
    "Loss of consciousness": "EMERGENCY",
    # emergency
    "Severe bleeding": "EMERGENCY",
    # emergency
    "Head injury with confusion": "EMERGENCY",
    # emergency
    "Severe allergic reaction": "EMERGENCY",
    # emergency
    "Suicidal thoughts": "EMERGENCY",
    # respiratory
    "Cough (dry)": "HOME-CARE",
    # respiratory
    "Cough (productive)": "HOME-CARE",
    # respiratory
    "Sore throat": "HOME-CARE",
    # respiratory
    "Runny nose": "HOME-CARE",
    # respiratory
    "Congestion": "HOME-CARE",
    # respiratory
    "Mild shortness of breath": "HOME-CARE",
    # respiratory
    "Wheezing": "HOME-CARE",
    # respiratory
    "Sneezing": "HOME-CARE",
    # digestive
    "Nausea": "HOME-CARE",
    # digestive
    "Vomiting": "HOME-CARE",
    # digestive
    "Diarrhea": "HOME-CARE",
    # digestive
    "Constipation": "HOME-CARE",
    # digestive
    "Mild stomach ache": "HOME-CARE",
    # digestive
    "Severe abdominal pain": "HOME-CARE",
    # digestive
    "Heartburn": "HOME-CARE",
    # digestive
    "Loss of appetite": "HOME-CARE",
    # general
    "Fever (feeling hot)": "HOME-CARE",
    # general
    "Chills": "HOME-CARE",
    # general
    "Fatigue": "HOME-CARE",
    # general
    "Body aches": "HOME-CARE",
    # general
    "Night sweats": "HOME-CARE",
    # general
    "Dizziness": "HOME-CARE",
    # general
    "Fainting": "HOME-CARE",
    # general
    "Unexplained weight loss": "HOME-CARE",
    # neuro
    "Headache (mild)": "HOME-CARE",
    # neuro
    "Headache (severe)": "URGENT",
    # neuro
    "Blurred vision": "HOME-CARE",
    # neuro
    "Numbness/tingling": "HOME-CARE",
    # neuro
    "Tremors": "HOME-CARE",
    # neuro
    "Confusion": "HOME-CARE",
    # neuro
    "Seizure": "HOME-CARE",
    # skin
    "Rash": "HOME-CARE",
    # skin
    "Itching": "HOME-CARE",
    # skin
    "Swelling": "HOME-CARE",
    # skin
    "Bruising": "HOME-CARE",
    # skin
    "Cut / wound": "HOME-CARE",
    # skin
    "Burn": "HOME-CARE",
    # skin
    "Signs of infection (redness, warmth)": "URGENT",
    # skin
    "Skin discoloration": "HOME-CARE",
}

# Restored in commit 4 as explicit rules (see DIVERGENCES.md). Kept as data so
# the labels and the rules stay paired in one place.
RESTORED_AS_RULES = {
    "Fainting": "triage.non_urgent.fainting",
    "Signs of infection (redness, warmth)": "triage.urgent.skin_infection",
}


def assess_checklist(**kwargs):
    """Checklist input -> the shared Assessment."""
    vitals = {key: kwargs.pop(key) for key in ("temperature_f", "heart_rate", "spo2", "systolic_bp") if key in kwargs}
    return build_assessment(entities_from_checklist(**kwargs), vitals_from_checklist(**vitals))


def tier_for_label(group, label):
    return assess_checklist(**{GROUP_KEYWORDS[group]: [label]}).tier


class TestLabelMapping:
    def test_every_label_is_mapped(self):
        labels = set(all_labels())
        mapped = set(LABEL_PHRASES)
        assert mapped == labels, {
            "unmapped labels": sorted(labels - mapped),
            "labels that no longer exist in the UI": sorted(mapped - labels),
        }

    def test_every_label_group_is_known(self):
        assert {key for key, _, _ in CHECKLIST_GROUPS} == set(GROUP_KEYWORDS)

    def test_every_mapped_phrase_survives_translation(self):
        empty = [label for label in all_labels() if not LABEL_PHRASES[label]]
        assert not empty, f"labels with no phrases: {empty}"

    def test_an_unknown_label_is_kept_not_dropped(self):
        # A label the mapping has never seen must still reach the engine as
        # plain text - silently dropping it would de-escalate the patient.
        phrases = phrases_for_labels(["A symptom nobody mapped yet"])
        assert phrases == ["a symptom nobody mapped yet"]

    def test_entities_match_the_canonical_schema(self):
        entities = entities_from_checklist(
            age=40,
            sex="Female",
            pain_level=3,
            pain_locations=["Chest"],
            pain_nature="Aching",
            duration_days=3,
            preexisting_conditions=["Diabetes", "None"],
            emergency_symptoms=["Chest pain or pressure"],
        )
        # The extractor's validator is the contract both front doors share.
        assert validate_extracted_entities(entities)["symptoms_found"] == entities["symptoms_found"]
        assert entities["risk_factors"] == ["diabetes"]
        assert entities["timeline_onset"] == "3 days"
        assert entities["sex"] == "female"
        assert entities["negated_symptoms"] == []

    def test_pain_locations_map_to_a_phrase(self):
        for location in PAIN_LOCATION_PHRASES:
            entities = entities_from_checklist(pain_level=2, pain_locations=[location])
            assert entities["symptoms_found"], location

    def test_combination_phrases_are_reachable(self):
        for required, phrases in COMBINATION_PHRASES:
            entities = entities_from_checklist(emergency_symptoms=list(required))
            for phrase in phrases:
                assert phrase in entities["symptoms_found"]


class TestNoSilentDeEscalation:
    """A label may not become *less* urgent than the scorer it replaced."""

    @pytest.mark.parametrize("group,label", [
        (group, label) for group, _, labels in CHECKLIST_GROUPS for label in labels
    ])
    def test_label_never_gets_less_urgent(self, group, label):
        """No label may become less urgent than the scorer it replaced.

        There is no exemption list any more: commit 4 restored the two labels
        that used to need one (fainting, signs of infection) as explicit rules,
        so this runs over all 48 labels with nothing skipped.
        """
        before = RETIRED_SCORER_TIERS[label]
        after = tier_for_label(group, label)
        assert TIER_RANK[after] >= TIER_RANK[before], (
            f"{label!r}: {before} -> {after} (unrecorded de-escalation)"
        )

    def test_restored_labels_route_through_their_own_rules(self):
        # These two were de-escalations in commit 2; they are explicit rules now.
        engine_rules = {rule.id for rule in all_rules()}
        for label, rule_id in RESTORED_AS_RULES.items():
            assert rule_id in engine_rules, f"{rule_id} missing from the ruleset"

        assert tier_for_label("general", "Fainting") == "NON-URGENT"
        assert tier_for_label("skin", "Signs of infection (redness, warmth)") == "URGENT"

    def test_pain_policy_is_unchanged_and_intentional(self):
        # Deliberate policy: 8-9/10 pain is URGENT, not EMERGENCY. Awaiting
        # clinician review; recorded in cases.yaml and DIVERGENCES.md.
        assert assess_checklist(pain_level=8).tier == "URGENT"
        assert assess_checklist(pain_level=9).tier == "URGENT"

    def test_every_label_produces_some_tier(self):
        for group, _, labels in CHECKLIST_GROUPS:
            for label in labels:
                assert tier_for_label(group, label) in TIER_RANK


class TestFrontDoorParity:
    """The two doors must agree when they are given the same complaint."""

    PAIRS = [
        (dict(emergency_symptoms=["Chest pain or pressure"]), "crushing chest pain"),
        (dict(neuro_symptoms=["Confusion"]), "I am confused"),
        (dict(general_symptoms=["Fatigue"]), "mild fatigue"),
        (dict(skin_symptoms=["Rash"]), "mild rash"),
    ]

    @pytest.mark.parametrize("checklist_input,narrative", PAIRS)
    def test_same_tier_as_free_text(self, checklist_input, narrative):
        assert assess_checklist(**checklist_input).tier == assess_narrative(narrative).tier

    def test_checklist_findings_are_what_the_extractor_would_extract(self):
        entities = entities_from_checklist(emergency_symptoms=["Chest pain or pressure"])
        free_text = extract_medical_entities("chest pain")
        assert set(entities["symptoms_found"]) == set(free_text["symptoms_found"])


class TestAssessmentContract:
    def test_fields_are_the_documented_ones(self):
        fields = {field.name for field in dataclasses.fields(Assessment)}
        assert {
            "tier", "score", "reasons", "red_flags", "missing_data",
            "worst_case", "ruleset_version", "disclaimer",
        } <= fields

    def test_assessment_is_frozen(self):
        assessment = assess_narrative("crushing chest pain")
        with pytest.raises(dataclasses.FrozenInstanceError):
            assessment.tier = "HOME-CARE"

    def test_disclaimer_and_ruleset_version_are_attached(self):
        assessment = assess_narrative("crushing chest pain")
        assert assessment.disclaimer == DISCLAIMER
        assert "not a medical device" in assessment.disclaimer.lower()
        assert len(assessment.ruleset_version) == 64

    def test_exports_are_json_serialisable(self):
        assessment = assess_narrative("crushing chest pain")
        payload = json.loads(assessment.to_json())
        assert payload["tier"] == assessment.tier
        assert isinstance(payload["red_flags"], list)
        assert payload["disclaimer"] == DISCLAIMER

    def test_empty_input_scores_zero_and_never_reassures(self):
        assessment = assess_checklist()
        assert assessment.tier == "UNDETERMINED"
        assert assessment.score == 0
        assert assessment.reasons == ()

    def test_rank_is_ordinal(self):
        assert assess_narrative("crushing chest pain").rank > assess_narrative("mild rash").rank

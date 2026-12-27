"""
ConText tests: experiencer, temporality, certainty.

Each class pins one dimension, then the interactions that matter clinically:

* a third party never changes the tier, only the wording;
* history is recorded and shown but never scored as an active emergency;
* a question is neither a symptom nor silence;
* clause boundaries isolate every cue;
* a finding is never in two buckets at once;
* an absent normal function is exempt from all three dimensions.

Run: ``python -m pytest -q test_context.py``
"""

import re

import pytest

from medtriage.engine.assessment import assess_narrative
from medtriage.engine.extractor import extract_medical_entities
from medtriage.engine.negation import (
    CERTAINTY_AFFIRMED,
    EXPERIENCER_OTHER,
    EXPERIENCER_PATIENT,
    TEMPORALITY_CURRENT,
    TEMPORALITY_HISTORICAL,
    Context,
    context,
    document_experiencer,
    looks_hypothetical,
    search_asserted,
)
from medtriage.intake.understanding import QUESTION_PROMPT, SUBJECT_OTHER, for_person, subject_label

BUCKETS = ("symptoms_found", "negated_symptoms", "historical_symptoms",
           "hypothetical_symptoms")


def _tags(text, finding):
    return extract_medical_entities(text)["context_tags"].get(finding, [])


# ---------------------------------------------------------------------------
# experiencer
# ---------------------------------------------------------------------------
class TestExperiencer:
    @pytest.mark.parametrize("text", [
        "my mother has chest pain",
        "my son has chest pain",
        "his lips are blue and his chest pain started today",
        "my wife has chest pain",
        "my friend has chest pain right now",
    ])
    def test_relation_noun_marks_the_finding_as_someone_else(self, text):
        entities = extract_medical_entities(text)
        assert "chest pain" in entities["symptoms_found"]
        assert "family/other" in entities["context_tags"]["chest pain"]
        assert entities["experiencer"] == "other"
        assert subject_label(entities) == SUBJECT_OTHER

    def test_third_party_emergency_keeps_the_worst_tier(self):
        """
        The whole point: someone else's emergency is still an emergency.

        A tool that reset the tier because the patient is not the one in danger
        would kill people whose first act is to type about their mother.
        """
        assert assess_narrative("my mother has chest pain").tier == "EMERGENCY"
        assert assess_narrative("his chest pain started today").tier == "EMERGENCY"
        assert assess_narrative("my wife has chest pressure").tier == "EMERGENCY"

    def test_own_findings_keep_second_person_wording(self):
        entities = extract_medical_entities("my chest pain started today")
        assert entities["experiencer"] == "patient"
        assert subject_label(entities) == "you"
        assert "family/other" not in entities["context_tags"].get("chest pain", [])

    def test_advice_is_rewritten_for_the_person_described(self):
        third_party = extract_medical_entities("my mother has chest pain")
        assert for_person("Call 911 if you have chest pain. Do not drive yourself.",
                          third_party) == (
            "Call 911 if they have chest pain. Do not drive themselves."
        )
        own = extract_medical_entities("I have chest pain")
        assert for_person("Call 911 if you have chest pain.", own) == (
            "Call 911 if you have chest pain."
        )

    def test_a_bare_pronoun_needs_an_antecedent(self):
        """'she' counts as someone else only after a relation introduced her."""
        opened = extract_medical_entities("my mother is unwell, now she has chest pain")
        assert opened["experiencer"] == "other"
        # Documented limitation: an opening "she" is read as the patient. The
        # tier is unaffected; only the wording is wrong.
        opening = extract_medical_entities("she has chest pain")
        assert opening["experiencer"] == "patient"
        assert assess_narrative("she has chest pain").tier == "EMERGENCY"

    def test_absent_function_with_no_symptom_tag_still_reads_as_third_party(self):
        """
        "my child is not breathing" scores through the absent-function table, so
        no symptom carries a tag - the wording still has to be third person.
        """
        entities = extract_medical_entities("my child is not breathing")
        assert entities["experiencer"] == "other"
        assert assess_narrative("my child is not breathing").tier == "EMERGENCY"

    def test_document_experiencer_reads_who_is_mentioned_first(self):
        assert document_experiencer("") == EXPERIENCER_PATIENT
        assert document_experiencer("my child is not breathing") == EXPERIENCER_OTHER
        assert document_experiencer("my lips are blue") == EXPERIENCER_PATIENT
        assert document_experiencer("i called because my child is blue") == EXPERIENCER_PATIENT


# ---------------------------------------------------------------------------
# temporality
# ---------------------------------------------------------------------------
class TestTemporality:
    @pytest.mark.parametrize("text", [
        "I had a seizure as a child",
        "history of seizure",
        "previous chest pain",
        "chest pain in 2019",
        "when I was a child I had a seizure",
        "I had a seizure 5 years ago",
    ])
    def test_past_cues_file_the_finding_as_history(self, text):
        entities = extract_medical_entities(text)
        finding = "chest pain" if "chest pain" in text else "seizure"
        assert finding in entities["historical_symptoms"], text
        assert finding not in entities["symptoms_found"], text

    def test_a_duration_is_not_a_history_cue(self):
        """'for the past 2 hours' is an active complaint, not a past one."""
        entities = extract_medical_entities("chest pain for the past 2 hours")
        assert "chest pain" in entities["symptoms_found"]
        assert entities["historical_symptoms"] == []

    def test_alone_a_childhood_seizure_is_not_an_emergency(self):
        """
        The single most important temporality case: "I had a seizure as a child"
        typed on its own must not route EMERGENCY, and must not disappear.
        """
        assessment = assess_narrative("I had a seizure as a child")
        assert assessment.tier == "UNDETERMINED"
        assert "Seizure activity" not in assessment.red_flags
        assert any("Past history" in reason for reason in assessment.reasons)

    @pytest.mark.parametrize("text", [
        "chest pain started 10 minutes ago",
        "I had chest pain 10 minutes ago",
        "chest pain right now",
        "chest pain today",
        "chest pain for 2 hours",
    ])
    def test_recent_time_stays_current(self, text):
        entities = extract_medical_entities(text)
        assert "chest pain" in entities["symptoms_found"], text
        assert entities["historical_symptoms"] == [], text

    def test_history_of_something_else_does_not_make_the_finding_past(self):
        entities = extract_medical_entities("chest pain and history of asthma")
        assert "chest pain" in entities["symptoms_found"]
        assert "chest pain" not in entities["historical_symptoms"]
        assert assess_narrative("chest pain and history of asthma").tier == "EMERGENCY"

    def test_history_is_reported_but_never_scored(self):
        entities = extract_medical_entities("history of asthma")
        assert entities["historical_symptoms"] == []


# ---------------------------------------------------------------------------
# certainty
# ---------------------------------------------------------------------------
class TestCertainty:
    @pytest.mark.parametrize("text", [
        "could this be a stroke?",
        "what if I have sepsis?",
        "might this be a seizure",
        "should I worry about a blood clot?",
    ])
    def test_a_question_is_not_an_asserted_finding(self, text):
        entities = extract_medical_entities(text)
        assert entities["symptoms_found"] == [], text
        assert entities["hypothetical_question"] is True, text

    def test_a_question_does_not_assert_the_symptom(self):
        assessment = assess_narrative("could this be a seizure?")
        assert assessment.tier == "UNDETERMINED"
        assert "Seizure activity" not in assessment.red_flags

    def test_a_question_is_never_reassurance(self):
        """UNDETERMINED plus a prompt, not "you are fine"."""
        entities = extract_medical_entities("should I worry about a blood clot?")
        from medtriage.intake.understanding import understanding_summary

        summary = understanding_summary(entities)
        assert summary["question_prompt"] == QUESTION_PROMPT
        assessment = assess_narrative("should I worry about a blood clot?")
        assert assessment.tier == "UNDETERMINED"
        assert any("question" in item for item in assessment.missing_data)

    def test_an_asserted_symptom_keeps_its_certainty(self):
        found = context("chest pain", 0, len("chest pain"))
        assert found.certainty == CERTAINTY_AFFIRMED
        assert looks_hypothetical("chest pain") is False
        assert looks_hypothetical("could this be chest pain?") is True


# ---------------------------------------------------------------------------
# clause isolation
# ---------------------------------------------------------------------------
class TestClauseIsolation:
    @pytest.mark.parametrize("text, finding, tag", [
        ("my dad had a stroke in 2018, and now I have chest pain", "chest pain", None),
        ("no chest pain, but my mother has chest pain", "chest pain", "family/other"),
        ("I had a seizure as a child. I have chest pain now.", "chest pain", None),
        ("his cough is mild, my chest pain is severe", "chest pain", None),
    ])
    def test_nothing_leaks_across_a_boundary(self, text, finding, tag):
        tags = _tags(text, finding)
        if tag is None:
            assert "family/other" not in tags, text
        else:
            assert tag in tags, text

    def test_a_third_partys_history_does_not_hide_the_patients_emergency(self):
        assessment = assess_narrative(
            "my mother had a seizure as a child, now she has chest pain"
        )
        assert assessment.tier == "EMERGENCY"
        entities = extract_medical_entities(
            "my mother had a seizure as a child, now she has chest pain"
        )
        assert entities["historical_symptoms"] == ["seizure"]
        assert entities["symptoms_found"] == ["chest pain"]

    def test_a_newline_is_a_clause_boundary(self):
        """normalise() collapses newlines, so they are re-inserted as boundaries."""
        assert "chest pain" in extract_medical_entities("chest pain\nno chest pain")["symptoms_found"]
        assert "fever" in extract_medical_entities("as a child\nfever")["symptoms_found"]
        assert extract_medical_entities("as a child\nfever")["historical_symptoms"] == []


# ---------------------------------------------------------------------------
# absent normal function is exempt from every dimension
# ---------------------------------------------------------------------------
class TestAbsentFunctionGuard:
    PHRASES = [
        "not breathing",
        "isn't breathing",
        "is not breathing",
        "stopped breathing",
        "no pulse",
        "has no pulse",
        "not responding",
        "isn't responding",
        "not waking up",
        "bleeding won't stop",
    ]

    @pytest.mark.parametrize("prefix", [
        "", "he ", "my son ", "my mother ", "I had ", "history of ",
        "should I worry about ", "as a child I had ",
    ])
    def test_every_cue_combination_still_escalates(self, prefix):
        for phrase in self.PHRASES:
            text = (prefix + phrase).strip()
            assert assess_narrative(text).tier == "EMERGENCY", text

    def test_positive_control_is_not_an_arrest(self):
        assert assess_narrative("my son is breathing").tier != "EMERGENCY"


# ---------------------------------------------------------------------------
# bucket invariants
# ---------------------------------------------------------------------------
class TestBuckets:
    def test_a_finding_is_never_in_two_buckets(self):
        corpus = [
            "no chest pain but chest pain started now",
            "I had a seizure as a child, now I have a seizure",
            "could this be a stroke? no stroke before",
            "my mother has chest pain, I have no chest pain",
            "as a child\nfever and now fever",
        ]
        for text in corpus:
            entities = extract_medical_entities(text)
            seen = []
            for bucket in BUCKETS:
                seen.extend(entities[bucket])
            assert len(seen) == len(set(seen)), text

    def test_active_wins_over_historical_and_denied(self):
        entities = extract_medical_entities("I had a seizure as a child, now I have a seizure")
        assert "seizure" in entities["symptoms_found"]
        assert entities["historical_symptoms"] == []

    def test_generated_text_never_lands_in_two_buckets(self):
        hypothesis = pytest.importorskip("hypothesis")
        from hypothesis import given, settings

        cues = ["", "no ", "history of ", "as a child ", "could this be ", "my mother has "]
        symptoms = ["chest pain", "fever", "cough", "seizure", "headache"]

        @settings(max_examples=200, deadline=None)
        @given(
            hypothesis.strategies.tuples(
                hypothesis.strategies.sampled_from(cues),
                hypothesis.strategies.sampled_from(symptoms),
            )
        )
        def check(pair):
            cue, symptom = pair
            entities = extract_medical_entities(f"{cue}{symptom}")
            seen = []
            for bucket in BUCKETS:
                seen.extend(entities[bucket])
            assert len(seen) == len(set(seen)), (cue, symptom)

        check()


# ---------------------------------------------------------------------------
# helper contracts
# ---------------------------------------------------------------------------
class TestHelperContracts:
    def test_context_to_dict_carries_every_dimension(self):
        payload = Context(experiencer="other", temporality="historical",
                          certainty="hypothetical").to_dict()
        assert payload == {
            "experiencer": "other",
            "temporality": "historical",
            "certainty": "hypothetical",
        }

    def test_context_defaults_to_the_patient_and_now(self):
        default = Context()
        assert default.is_active is True
        assert default.to_dict() == {"experiencer": "patient",
                                     "temporality": "current",
                                     "certainty": "affirmed"}
        assert default.tags() == []

    def test_a_symptom_at_the_very_start_keeps_its_time_expression(self):
        assert context("seizure as a child", 0).temporality == TEMPORALITY_HISTORICAL
        assert context("seizure", 0).temporality == TEMPORALITY_CURRENT

    def test_context_without_an_end_still_scopes_the_clause(self):
        assert context("heart attack 5 years ago", 0).temporality == TEMPORALITY_HISTORICAL
        assert context("chest pain started 10 minutes ago", 0).temporality == TEMPORALITY_CURRENT

    def test_case_insensitive_matching_is_opt_in(self):
        assert search_asserted("CHEST PAIN", "chest pain") is None
        assert search_asserted("chest pain", "chest pain") is not None
        assert search_asserted("Fever", "a fever", re.IGNORECASE) is not None

    def test_a_negated_first_mention_does_not_hide_a_later_one(self):
        assert search_asserted(r"chest pain", "no chest pain, but chest pain right now") is not None
        assert search_asserted(r"chest pain", "no chest pain") is None

    def test_a_postfix_denial_is_not_asserted(self):
        assert search_asserted("chest pain", "chest pain is absent") is None
        assert search_asserted("chest pain", "chest pain is not severe") is not None

    def test_flags_with_a_compiled_pattern_are_a_no_op(self):
        assert search_asserted(re.compile("chest pain"), "chest pain", re.IGNORECASE) is not None

    def test_a_start_only_scope_does_not_reach_into_the_next_clause(self):
        assert context("chest pain, my mother has a cough", 0).experiencer == EXPERIENCER_PATIENT

    def test_a_recent_time_expression_outweighs_distant_history(self):
        text = "10 minutes ago my chest pain started just like the seizure I had as a child"
        start = text.index("chest pain")
        assert context(text, start, start + len("chest pain")).temporality == TEMPORALITY_CURRENT

    def test_a_possessive_next_to_the_finding_marks_someone_else(self):
        """'his chest pain' - the cue is the phrase's own possessive."""
        entities = extract_medical_entities("his chest pain started today")
        assert entities["experiencer"] == "other"
        assert subject_label(entities) == SUBJECT_OTHER

    def test_a_skipped_match_does_not_stop_the_scan(self):
        """A historical first mention must not hide an active second one."""
        found = search_asserted(
            "chest pain", "history of chest pain, but chest pain started today"
        )
        assert found is not None
        assert found.start() > 0

    def test_search_asserted_skips_history_and_hypotheticals(self):
        assert search_asserted("seizure", "I had a seizure as a child") is None
        assert search_asserted("stroke", "could this be a stroke?") is None
        assert search_asserted("seizure", "I had a seizure this morning") is not None
        assert search_asserted("chest pain", "my mother has chest pain") is not None

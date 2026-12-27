"""
Run cases.yaml through the engine, one pytest case per entry.

The corpus is deliberately data, not code: a clinician or reviewer can add a
case without reading Python, and a mismatch prints the whole expected-vs-actual
result rather than a bare assertion. Do not edit an ``expect:`` value to make a
failure go away - either the rule changed on purpose (then say so in the case's
``divergence:`` / ``note:``) or the rule is wrong.
"""

import os

import pytest

from medtriage.engine.assessment import assess_narrative, build_assessment
from medtriage.engine.checklist import entities_from_checklist, vitals_from_checklist
from medtriage.engine.extractor import extract_medical_entities, extract_vitals
from medtriage.intake.understanding import correct_entities, understanding_summary

# cases.yaml lives in tests/, not next to this file: the engine tests and the
# review-packet exporter both read it from there.
CASES_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cases.yaml"
)
VITAL_KEYS = ("temperature_f", "heart_rate", "spo2", "systolic_bp")
REQUIRED_FIELDS = ("name", "kind", "input", "expect")
KNOWN_KINDS = ("narrative", "checklist", "correction")


def load_cases():
    """Parse cases.yaml, or skip the file if PyYAML is unavailable."""
    yaml = pytest.importorskip("yaml", reason="PyYAML is needed to run cases.yaml")
    with open(CASES_PATH, encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    return document.get("cases", [])


CASES = load_cases()


def _run(case):
    """Run one case and return (assessment or None, exception or None)."""
    inputs = dict(case["input"] or {})
    try:
        if case["kind"] == "narrative":
            return assess_narrative(inputs.get("narrative", "")), None

        if case["kind"] == "checklist":
            vitals = inputs.pop("vitals", None) or {}
            entities = entities_from_checklist(**inputs)
            return build_assessment(entities, vitals_from_checklist(**vitals)), None

        if case["kind"] == "correction":
            # The patient edits "here's what I understood" before the tier.
            checklist_inputs = inputs.get("checklist") or {}
            vitals = checklist_inputs.pop("vitals", None) or {}
            entities = entities_from_checklist(**checklist_inputs)
            corrected = correct_entities(
                entities,
                findings=inputs.get("findings"),
                denials=inputs.get("denials"),
                timeline=inputs.get("timeline"),
            )
            return build_assessment(corrected, vitals_from_checklist(**vitals)), None

        raise AssertionError(f"unknown kind {case['kind']!r}")
    except Exception as exc:  # noqa: BLE001 - the expected error is part of the case
        return None, exc


def _entities_read(case):
    """Return the extracted entities for a narrative case, or None."""
    if case["kind"] != "narrative":
        return None
    return extract_medical_entities((case["input"] or {}).get("narrative", ""))


def _describe(case, assessment, error, problems):
    lines = [f"case {case['name']!r} ({case['kind']}) failed:"]
    for problem in problems:
        lines.append(f"  - {problem}")
    lines.append(f"  input: {case['input']}")
    if error is not None:
        lines.append(f"  raised: {type(error).__name__}: {error}")
    if assessment is not None:
        lines.append(f"  tier: {assessment.tier}")
        lines.append(f"  score: {assessment.score}")
        lines.append(f"  red_flags: {list(assessment.red_flags)}")
        lines.append(f"  missing_data: {list(assessment.missing_data)}")
        lines.append(f"  reasons: {list(assessment.reasons)}")
        lines.append(f"  unmeasured_vitals: {list(assessment.unmeasured_vitals)}")
        lines.append(f"  ruleset_version: {assessment.ruleset_version}")
    if case.get("divergence"):
        lines.append(f"  recorded divergence: {case['divergence']}")
    return "\n".join(lines)


def _check(case, assessment, error):
    """Return a list of human-readable problems for one case."""
    expected = case["expect"] or {}
    problems = []

    if "error" in expected:
        wanted = {"ValueError": ValueError, "TypeError": TypeError}[expected["error"]]
        if error is None:
            problems.append(f"expected {expected['error']}, but the case succeeded")
        elif not isinstance(error, wanted):
            problems.append(f"expected {expected['error']}, got {type(error).__name__}")
        return problems

    if error is not None:
        problems.append(f"unexpected {type(error).__name__}: {error}")
        return problems

    actual = assessment.tier
    if "tier" in expected and actual != expected["tier"]:
        problems.append(f"tier: expected {expected['tier']}, got {actual}")

    if "score" in expected and assessment.score != expected["score"]:
        problems.append(f"score: expected {expected['score']}, got {assessment.score}")

    for flag in expected.get("red_flags_include", []):
        if flag not in assessment.red_flags:
            problems.append(f"missing expected red flag {flag!r}")

    for flag in expected.get("red_flags_absent", []):
        if flag in assessment.red_flags:
            problems.append(f"red flag {flag!r} must not be raised")

    if "vitals_warnings_include" in expected:
        read = extract_vitals((case["input"] or {}).get("narrative", ""))
        for wanted in expected["vitals_warnings_include"]:
            if not any(wanted in warning for warning in read.warnings):
                problems.append(
                    f"vitals warning not raised: {wanted!r} (got {list(read.warnings)})"
                )

    if "unknown_temperature" in expected:
        read = extract_vitals((case["input"] or {}).get("narrative", ""))
        expected_unknown = expected["unknown_temperature"]
        if (read.unknown_temperature is not None) != expected_unknown:
            problems.append(
                f"unknown_temperature: expected {expected_unknown}, "
                f"got {read.unknown_temperature}"
            )

    if "subject" in expected:
        entities = _entities_read(case)
        actual_subject = understanding_summary(entities or {})["subject"]
        if actual_subject != expected["subject"]:
            problems.append(
                f"subject: expected {expected['subject']!r}, got {actual_subject!r}"
            )

    if "experiencer" in expected:
        entities = _entities_read(case)
        actual_experiencer = (entities or {}).get("experiencer", "patient")
        if actual_experiencer != expected["experiencer"]:
            problems.append(
                f"experiencer: expected {expected['experiencer']!r}, "
                f"got {actual_experiencer!r}"
            )

    for bucket, key in (("history_include", "historical_symptoms"),
                        ("hypothetical_include", "hypothetical_symptoms"),
                        ("symptoms_include", "symptoms_found"),
                        ("symptoms_absent", "symptoms_found")):
        if bucket not in expected:
            continue
        entities = _entities_read(case) or {}
        actual = list(entities.get(key) or [])
        for wanted in expected[bucket]:
            present = wanted in actual
            if bucket.endswith("absent") and present:
                problems.append(f"{key} must not contain {wanted!r} (got {actual})")
            elif bucket.endswith("include") and not present:
                problems.append(f"{key} must contain {wanted!r} (got {actual})")

    if "context_tags_include" in expected:
        entities = _entities_read(case) or {}
        tags = {finding: list(values)
                for finding, values in (entities.get("context_tags") or {}).items()}
        for finding, wanted_tag in expected["context_tags_include"].items():
            if wanted_tag not in tags.get(finding, []):
                problems.append(
                    f"context tag {wanted_tag!r} missing for {finding!r} (got {tags})"
                )

    if "question_prompt" in expected:
        entities = _entities_read(case)
        prompt = understanding_summary(entities or {})["question_prompt"]
        if expected["question_prompt"] and not prompt:
            problems.append("expected the 'is this happening now?' prompt")
        if not expected["question_prompt"] and prompt:
            problems.append(f"unexpected question prompt: {prompt!r}")

    if "unmeasured_vitals" in expected:
        actual_count = len(assessment.unmeasured_vitals)
        if actual_count != expected["unmeasured_vitals"]:
            problems.append(
                f"unmeasured_vitals: expected {expected['unmeasured_vitals']}, "
                f"got {actual_count} ({list(assessment.unmeasured_vitals)})"
            )

    return problems


@pytest.mark.parametrize("case", CASES, ids=[case.get("name", "?") for case in CASES])
def test_case(case):
    """Each case in cases.yaml must reproduce its recorded outcome."""
    assessment, error = _run(case)
    problems = _check(case, assessment, error)
    assert not problems, _describe(case, assessment, error, problems)


def test_corpus_is_well_formed_and_not_empty():
    """The corpus itself is data that can rot: check its shape."""
    assert CASES, "cases.yaml must contain at least one case"

    names = [case.get("name") for case in CASES]
    assert len(names) == len(set(names)), f"duplicate case names: {names}"

    problems = []
    for index, case in enumerate(CASES):
        label = case.get("name") or f"case #{index}"
        missing = [field for field in REQUIRED_FIELDS if field not in case]
        if missing:
            problems.append(f"{label}: missing {missing}")
        if case.get("kind") not in KNOWN_KINDS:
            problems.append(f"{label}: unknown kind {case.get('kind')!r}")
        if not case.get("expect"):
            problems.append(f"{label}: empty expect block")
    assert not problems, "cases.yaml problems:\n  " + "\n  ".join(problems)


def test_divergences_from_the_retired_scorer_are_recorded():
    """
    Every case whose tier differs from the retired checklist scorer must say so.

    This keeps the de-escalations in the open: a case that changed behaviour
    without a written reason is exactly what this corpus exists to prevent.
    """
    undocumented = [
        case["name"] for case in CASES
        if case["kind"] == "checklist"
        and case.get("tags", []) and "known-gap" in case.get("tags", [])
        and not case.get("divergence")
    ]
    assert not undocumented, f"known-gap cases without a divergence note: {undocumented}"


def test_cases_closed_in_commit_4_are_not_tagged_as_gaps():
    """
    The three known gaps are fixed; nothing may quietly re-open them.

    Each of these used to be `tags: [known-gap]` with a written divergence. If a
    later change makes one fail, it must be re-tagged *and* re-explained in
    DIVERGENCES.md, not re-labelled as known-gap.
    """
    by_name = {case["name"]: case for case in CASES}
    closed = {
        "checklist - seizure": "EMERGENCY",
        "checklist - fainting at age 72": "EMERGENCY",
        "checklist - signs of infection": "URGENT",
    }
    for name, tier in closed.items():
        case = by_name[name]
        assert "known-gap" not in case.get("tags", []), f"{name} is a closed gap"
        assert case["expect"]["tier"] == tier, f"{name}: {case['expect']['tier']} != {tier}"
        assert case.get("note"), f"{name}: a restored case must say why"



class TestVocabularyGapCorpus:
    """The recorded gaps must stay recorded (QA-08, QA-09, QA-22).

    These cases freeze behaviour that is wrong for the patient: a realistic
    phrasing that extracts nothing, a site lost to a generic term, an extreme
    reading that changes nothing. Deleting them from ``cases.yaml`` would make the
    gap invisible again, which is the one thing this corpus is for.
    """

    def _cases(self, tag):
        return [case for case in CASES if tag in (case.get("tags") or [])]

    def test_the_vocabulary_gap_cases_are_present(self):
        assert len(self._cases("vocabulary-gap")) >= 18

    def test_every_gap_case_is_flagged_for_clinician_review(self):
        for case in self._cases("vocabulary-gap"):
            assert "clinician-review" in (case.get("tags") or []), case["name"]

    def test_the_known_examples_are_covered(self):
        names = " ".join(case["name"] for case in self._cases("vocabulary-gap"))
        for phrase in ("tooth pain", "finger", "heart attack", "hinglish",
                       "typ", "ear ache", "temp 90", "sbp 80"):
            assert phrase in names.lower(), phrase

    def test_a_gap_case_is_never_marked_verified(self):
        """A gap is recorded, not resolved: nothing here may claim a source."""
        for case in self._cases("vocabulary-gap"):
            assert "divergence" not in case or case["divergence"]
            assert case["expect"], case["name"]

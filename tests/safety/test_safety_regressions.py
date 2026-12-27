"""
Regression tests for the highest-severity safety fixes.

Each test here pins a bug that produced a *confidently wrong* clinical answer:

1. Negation blindness      - "no chest pain" routed as EMERGENCY.
2. Silent HOME-CARE        - empty/unrecognised input routed as HOME-CARE.
3. Credential handling     - salted PBKDF2 hashing, legacy hash upgrade.
4. Fabricated vitals       - diastolic invented from systolic, defaults as data.
5. Untested checklist core - scoring extracted into a pure, tested function.

Run with: ``python -m pytest -q`` (or ``python -m unittest test_safety_regressions``).
"""

import hashlib
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from medtriage.storage import auth_db as medtriage
from medtriage.engine.assessment import build_assessment
from medtriage.engine.checklist import entities_from_checklist, vitals_from_checklist
from medtriage.engine.risk import (
    assess_clinical_risk,
    build_vitals,
    validate_risk_assessment,
)
from medtriage.engine.router import route_patient
from medtriage.engine.extractor import (
    extract_medical_entities,
    validate_extracted_entities,
)


def run_pipeline(narrative, vitals=None):
    """Extract -> risk -> route, as the UI does."""
    entities = extract_medical_entities(narrative)
    risk = assess_clinical_risk(entities, vitals)
    return entities, risk, route_patient(entities, risk, vitals)


# ---------------------------------------------------------------------------
# 1. Negation and denial
# ---------------------------------------------------------------------------
class TestNegationInExtraction(unittest.TestCase):
    """Denied symptoms must never appear as asserted symptoms."""

    def test_denied_chest_pain_not_extracted_as_symptom(self):
        entities = extract_medical_entities(
            "I do not have chest pain, just a mild headache."
        )
        self.assertNotIn("chest pain", entities["symptoms_found"])
        self.assertIn("chest pain", entities["negated_symptoms"])
        self.assertIn("headache", entities["symptoms_found"])

    def test_denies_spans_conjunction(self):
        entities = extract_medical_entities(
            "Patient denies chest pain and difficulty breathing."
        )
        self.assertNotIn("chest pain", entities["symptoms_found"])
        self.assertNotIn("shortness of breath", entities["symptoms_found"])

    def test_negation_scope_stops_at_sentence_boundary(self):
        entities = extract_medical_entities(
            "No shortness of breath. Mild sore throat."
        )
        self.assertIn("sore throat", entities["symptoms_found"])
        self.assertNotIn("shortness of breath", entities["symptoms_found"])

    def test_negation_scope_stops_at_comma(self):
        entities = extract_medical_entities(
            "No nausea, but I have a bad headache now"
        )
        # "headache" must stay asserted even though a "no" appears earlier.
        self.assertIn("headache", entities["symptoms_found"])

    def test_postfix_denial(self):
        entities = extract_medical_entities("chest pain is absent")
        self.assertNotIn("chest pain", entities["symptoms_found"])

    def test_pseudo_negation_is_not_treated_as_denial(self):
        entities = extract_medical_entities("I am not sure if I have chest pain")
        self.assertIn("chest pain", entities["symptoms_found"])

    def test_asserted_symptom_still_extracted(self):
        entities = extract_medical_entities("I have crushing chest pain for 30 minutes")
        self.assertIn("chest pain", entities["symptoms_found"])
        self.assertEqual(entities["negated_symptoms"], [])


class TestNegationInRiskAssessment(unittest.TestCase):
    """A denied finding must not raise a red flag or a data gap."""

    def test_denied_chest_pain_raises_no_red_flag(self):
        risk = assess_clinical_risk(extract_medical_entities("no chest pain at all"))
        self.assertEqual(risk["red_flags_present"], [])

    def test_asserted_chest_pain_raises_red_flag(self):
        risk = assess_clinical_risk(extract_medical_entities("chest pain for 30 minutes"))
        self.assertTrue(risk["red_flags_present"])


class TestNegationInRouting(unittest.TestCase):
    """The headline bug: negated symptoms used to trigger EMERGENCY."""

    def test_denied_chest_pain_does_not_route_emergency(self):
        _, _, decision = run_pipeline(
            "I do not have chest pain, just a mild headache."
        )
        self.assertNotEqual(decision["care_tier"], "EMERGENCY")

    def test_denies_chest_pain_does_not_route_emergency(self):
        _, _, decision = run_pipeline(
            "Patient denies chest pain and difficulty breathing."
        )
        self.assertNotEqual(decision["care_tier"], "EMERGENCY")

    def test_asserted_chest_pain_still_routes_emergency(self):
        _, _, decision = run_pipeline("crushing chest pain for 30 minutes")
        self.assertEqual(decision["care_tier"], "EMERGENCY")

    def test_unable_to_breathe_still_routes_emergency(self):
        _, _, decision = run_pipeline("unable to breathe, lips turning blue")
        self.assertEqual(decision["care_tier"], "EMERGENCY")

    def test_contraction_cannot_breathe_routes_emergency(self):
        # "can't" must not be read as a denial cue, and must still escalate.
        _, _, decision = run_pipeline("can't breathe")
        self.assertEqual(decision["care_tier"], "EMERGENCY")

    def test_denial_does_not_leak_across_fields(self):
        # Regression: fields were joined with spaces, so "no fever" in the chief
        # complaint negated the "cough" symptom extracted from a later sentence.
        entities = extract_medical_entities("No fever. I have a bad cough.")
        self.assertIn("cough", entities["symptoms_found"])
        self.assertIn("fever", entities["negated_symptoms"])
        _, _, decision = run_pipeline("No fever. I have a bad cough.")
        self.assertEqual(decision["care_tier"], "NON-URGENT")

    def test_asserted_shortness_of_breath_is_at_least_urgent(self):
        _, _, decision = run_pipeline("no chest pain but shortness of breath")
        self.assertIn(decision["care_tier"], ["EMERGENCY", "URGENT"])


# ---------------------------------------------------------------------------
# 2. Never silently downgrade to HOME-CARE
# ---------------------------------------------------------------------------
class TestUndeterminedRouting(unittest.TestCase):
    """Unrecognised or empty input must be UNDETERMINED, never reassuring."""

    def test_empty_entities_are_undetermined(self):
        decision = route_patient({}, {})
        self.assertEqual(decision["care_tier"], "UNDETERMINED")
        self.assertNotEqual(decision["care_tier"], "HOME-CARE")

    def test_empty_risk_assessment_is_accepted(self):
        decision = route_patient({}, None)
        self.assertEqual(decision["care_tier"], "UNDETERMINED")

    def test_whitespace_only_complaint_is_undetermined(self):
        decision = route_patient(
            {"chief_complaint": "   ", "symptoms_found": []}, {}
        )
        self.assertEqual(decision["care_tier"], "UNDETERMINED")

    def test_unrecognised_text_is_undetermined(self):
        entities = extract_medical_entities("blorp glorp")
        decision = route_patient(entities, assess_clinical_risk(entities))
        self.assertEqual(decision["care_tier"], "UNDETERMINED")

    def test_undetermined_message_is_explicitly_not_reassurance(self):
        decision = route_patient({}, {})
        combined = (
            decision["clinical_justification"]
            + " "
            + decision["patient_facing_message"]
        ).lower()
        self.assertTrue(
            "not" in combined,
            "UNDETERMINED output must warn that it is not reassurance",
        )
        self.assertTrue(decision["immediate_actions"])

    def test_mild_symptom_still_routes_home_care(self):
        entities = extract_medical_entities("mild headache since this morning")
        decision = route_patient(entities, assess_clinical_risk(entities))
        self.assertEqual(decision["care_tier"], "HOME-CARE")

    def test_red_flag_still_beats_undetermined(self):
        entities = {"chief_complaint": "chest pain", "symptoms_found": ["chest pain"]}
        risk = {
            "red_flags_present": ["Chest pain/pressure (ACS/MI risk)"],
            "critical_missing_data_points": [],
            "worst_case_scenarios_to_exclude": [],
        }
        self.assertEqual(route_patient(entities, risk)["care_tier"], "EMERGENCY")


class TestExclusionCriteria(unittest.TestCase):
    """``require_exclusion`` used to be a no-op, so "mild" could beat "severe"."""

    def test_mild_and_severe_together_does_not_settle_at_home_care(self):
        entities = {
            "chief_complaint": "mild ache but severe pain in the leg",
            "symptoms_found": ["ache"],
        }
        decision = route_patient(entities, {})
        self.assertNotEqual(decision["care_tier"], "HOME-CARE")
        self.assertNotEqual(decision["care_tier"], "UNDETERMINED")

    def test_mild_alone_still_matches_lower_tier(self):
        entities = {"chief_complaint": "mild ache in the leg", "symptoms_found": ["ache"]}
        decision = route_patient(entities, {})
        self.assertIn(decision["care_tier"], ["NON-URGENT", "HOME-CARE"])


# ---------------------------------------------------------------------------
# 3. Input validation at module boundaries
# ---------------------------------------------------------------------------
class TestEntityValidation(unittest.TestCase):
    """Malformed payloads must raise instead of producing a quiet wrong tier."""

    def test_string_symptoms_rejected(self):
        with self.assertRaises(TypeError):
            validate_extracted_entities({"symptoms_found": "chest pain"})

    def test_non_dict_rejected(self):
        with self.assertRaises(TypeError):
            validate_extracted_entities(["chest pain"])

    def test_non_string_symptom_item_rejected(self):
        with self.assertRaises(TypeError):
            validate_extracted_entities({"symptoms_found": [42]})

    def test_age_out_of_range_rejected(self):
        with self.assertRaises(ValueError):
            validate_extracted_entities({"age": 400})

    def test_age_wrong_type_rejected(self):
        with self.assertRaises(TypeError):
            validate_extracted_entities({"age": "fifty"})

    def test_defaults_filled_and_normalised(self):
        result = validate_extracted_entities({"symptoms_found": [" chest pain "]})
        self.assertEqual(result["symptoms_found"], ["chest pain"])
        self.assertEqual(result["negated_symptoms"], [])
        self.assertEqual(result["chief_complaint"], "")
        self.assertIsNone(result["age"])

    def test_router_rejects_string_symptoms(self):
        with self.assertRaises(TypeError):
            route_patient({"symptoms_found": "chest pain"}, {})

    def test_router_rejects_bad_risk_assessment(self):
        with self.assertRaises(TypeError):
            route_patient({"chief_complaint": "chest pain"}, "EMERGENCY")

    def test_risk_assessment_single_string_rejected(self):
        with self.assertRaises(TypeError):
            route_patient(
                {"chief_complaint": "chest pain"},
                {"red_flags_present": "chest pain"},
            )

    def test_risk_engine_rejects_string_symptoms(self):
        with self.assertRaises(TypeError):
            assess_clinical_risk({"symptoms_found": "chest pain"})

    def test_validate_risk_assessment_fills_defaults(self):
        self.assertEqual(
            validate_risk_assessment(None),
            {
                "red_flags_present": [],
                "critical_missing_data_points": [],
                "worst_case_scenarios_to_exclude": [],
                "red_flag_tiers": {},
            },
        )


# ---------------------------------------------------------------------------
# 4. Vitals must never be invented
# ---------------------------------------------------------------------------
class TestVitalsHandling(unittest.TestCase):
    """Fabricated vitals used to be submitted as if they were measured."""

    def test_no_diastolic_estimate(self):
        vitals = build_vitals(systolic_bp=120)
        self.assertIn("blood_pressure", vitals)
        self.assertNotIn("72", vitals["blood_pressure"])

    def test_unmeasured_vitals_are_omitted(self):
        vitals = build_vitals(systolic_bp=120)
        self.assertEqual(set(vitals), {"blood_pressure"})

    def test_all_unmeasured_gives_empty_dict(self):
        self.assertEqual(build_vitals(), {})

    def test_measured_values_are_kept(self):
        vitals = build_vitals(temperature=101.2, heart_rate=88, spo2=97, systolic_bp=130)
        self.assertEqual(vitals["temperature"], 101.2)
        self.assertEqual(vitals["heart_rate"], 88)
        self.assertEqual(vitals["spo2"], 97)
        self.assertIn("130", vitals["blood_pressure"])

    def test_missing_vitals_are_reported_as_gaps(self):
        entities = extract_medical_entities("crushing chest pain, radiating to arm")
        without = assess_clinical_risk(entities, build_vitals())
        with_vitals = assess_clinical_risk(
            entities, build_vitals(temperature=98.6, heart_rate=75, spo2=98, systolic_bp=120)
        )
        self.assertIn(
            "MISSING: blood pressure reading", without["critical_missing_data_points"]
        )
        self.assertNotIn(
            "MISSING: blood pressure reading", with_vitals["critical_missing_data_points"]
        )


# ---------------------------------------------------------------------------
# 5. Checklist front door (the path the UI actually shows)
# ---------------------------------------------------------------------------
VITAL_KWARGS = ("temperature_f", "heart_rate", "spo2", "systolic_bp")


def checklist_assessment(**kwargs):
    """Run a checklist selection through the shared engine."""
    vitals = {key: kwargs.pop(key) for key in VITAL_KWARGS if key in kwargs}
    entities = entities_from_checklist(**kwargs)
    return build_assessment(entities, vitals_from_checklist(**vitals))


class TestChecklistFrontDoor(unittest.TestCase):
    """
    The UI path must be pure, tested and predictable.

    These assertions used to live on ``assess_checklist_symptoms``, a second
    scorer that duplicated the engine. It is deleted: the checklist now builds
    canonical entities and goes through ``build_assessment`` like the free-text
    box. Where the unified rules produce a different tier than the retired
    scorer, the change is stated in the test name and in DIVERGENCES.md.
    """

    def test_no_symptoms_is_undetermined_not_home_care(self):
        result = checklist_assessment()
        self.assertEqual(result.tier, "UNDETERMINED")
        self.assertEqual(result.score, 0)
        self.assertEqual(result.red_flags, ())

    def test_critical_checkbox_is_emergency(self):
        result = checklist_assessment(emergency_symptoms=["Chest pain or pressure"])
        self.assertEqual(result.tier, "EMERGENCY")
        self.assertIn("Chest pain/pressure (ACS/MI risk)", result.red_flags)

    def test_loss_of_consciousness_is_emergency(self):
        # The retired scorer sent a bare "Seizure" selection to HOME CARE: the
        # label lived outside the group its crit_symptoms set was intersected
        # with. The shared engine raises the seizure red flag instead, and loss
        # of consciousness matches an EMERGENCY criterion.
        self.assertEqual(
            checklist_assessment(emergency_symptoms=["Loss of consciousness"]).tier,
            "EMERGENCY",
        )

    def test_seizure_is_emergency(self):
        # The router used to decide EMERGENCY from a second, hand-written keyword
        # list that had no seizure term, so this critical flag floored at URGENT.
        # Routing now reads the tier of the rule that raised the flag.
        result = checklist_assessment(emergency_symptoms=["Seizure"])
        self.assertEqual(result.tier, "EMERGENCY")
        self.assertIn("Seizure activity", result.red_flags)

    def test_severe_pain_is_urgent(self):
        # The retired scorer escalated 8+/10 pain to EMERGENCY on its own
        # threshold; no triage rule fires EMERGENCY for pain alone, and "severe
        # pain" typed into the free-text box has always routed URGENT, so the
        # checklist now agrees with it (8-10 pain was the only de-escalation).
        result = checklist_assessment(pain_level=9)
        self.assertEqual(result.tier, "URGENT")
        self.assertGreaterEqual(result.rank, TIER_RANK_URGENT())

    def test_moderate_pain_is_urgent(self):
        self.assertEqual(checklist_assessment(pain_level=5).tier, "URGENT")

    def test_mild_symptom_is_home_care(self):
        self.assertEqual(checklist_assessment(general_symptoms=["Fatigue"]).tier, "HOME-CARE")

    def test_critical_vitals_are_red_flags(self):
        result = checklist_assessment(
            general_symptoms=["Fever (feeling hot)"],
            temperature_f=103.5,
            heart_rate=130,
            spo2=88,
            systolic_bp=190,
        )
        self.assertEqual(result.tier, "EMERGENCY")
        flags = " ".join(result.red_flags).lower()
        self.assertIn("oxygen", flags)
        self.assertIn("heart rate", flags)
        self.assertIn("blood pressure", flags)

    def test_single_critical_vital_escalates_on_its_own(self):
        # The vital thresholds moved out of the retired scorer into the risk
        # engine; a measured SpO2 of 88 must still be an emergency by itself.
        for vitals in ({"spo2": 88}, {"heart_rate": 130}, {"systolic_bp": 190},
                       {"temperature_f": 103.5}):
            result = checklist_assessment(general_symptoms=["Fatigue"], **vitals)
            self.assertEqual(result.tier, "EMERGENCY", vitals)

    def test_unmeasured_vitals_are_listed_not_scored(self):
        unmeasured = checklist_assessment(general_symptoms=["Fatigue"])
        measured_normal = checklist_assessment(
            general_symptoms=["Fatigue"],
            temperature_f=98.6,
            heart_rate=70,
            spo2=99,
            systolic_bp=118,
        )
        self.assertEqual(len(unmeasured.unmeasured_vitals), 4)
        self.assertEqual(measured_normal.unmeasured_vitals, ())
        # Unmeasured vitals contribute nothing to the score.
        self.assertEqual(unmeasured.score, measured_normal.score)

    def test_fainting_is_never_a_reassuring_tier(self):
        # Restored in commit 4: triage.non_urgent.fainting puts a first faint at
        # NON-URGENT (an ECG within days, not home care) and the age-conditioned
        # risk.fainting.elderly rule puts it back at EMERGENCY from 60 up, which
        # is what the retired scorer did.
        self.assertEqual(
            checklist_assessment(age=30, general_symptoms=["Fainting"]).tier, "NON-URGENT"
        )
        self.assertEqual(
            checklist_assessment(age=72, general_symptoms=["Fainting"]).tier, "EMERGENCY"
        )

    def test_age_missing_does_not_trigger_the_elderly_rule(self):
        # No age, no age-conditioned escalation - fainting stays NON-URGENT.
        self.assertEqual(
            checklist_assessment(general_symptoms=["Fainting"]).tier, "NON-URGENT"
        )

    def test_signs_of_infection_is_urgent(self):
        result = checklist_assessment(skin_symptoms=["Signs of infection (redness, warmth)"])
        self.assertEqual(result.tier, "URGENT")

    def test_severe_knee_pain_is_not_an_aaa_red_flag(self):
        # risk.critical.022 used to match any "severe/acute pain" because the
        # abdominal word was optional.
        from medtriage.engine.risk import assess_clinical_risk
        from medtriage.engine.extractor import extract_medical_entities

        knee = assess_clinical_risk(extract_medical_entities("severe knee pain"))
        abdomen = assess_clinical_risk(extract_medical_entities("severe abdominal pain"))
        self.assertNotIn(
            "Severe abdominal pain (AAA/perforation risk)", knee["red_flags_present"]
        )
        self.assertIn(
            "Severe abdominal pain (AAA/perforation risk)", abdomen["red_flags_present"]
        )

    def test_score_is_bounded(self):
        result = checklist_assessment(
            emergency_symptoms=[
                "Chest pain or pressure",
                "Severe shortness of breath",
                "Severe bleeding",
                "Seizure",
            ],
            pain_level=10,
            duration_days=30,
            preexisting_conditions=["Diabetes", "Hypertension", "Asthma"],
        )
        self.assertGreaterEqual(result.score, 0)
        self.assertLessEqual(result.score, 100)

    def test_extreme_values_do_not_reduce_score_below_floor(self):
        # Regression: (160 - sbp)/3 and (heart_rate - 70)/3 went negative and
        # silently subtracted from the severity score.
        result = checklist_assessment(
            general_symptoms=["Fatigue"],
            systolic_bp=220,
            heart_rate=45,
        )
        self.assertGreater(result.score, 0)


def TIER_RANK_URGENT():
    from medtriage.engine.router import TIER_RANK
    return TIER_RANK["URGENT"]


# ---------------------------------------------------------------------------
# 6. Password handling
# ---------------------------------------------------------------------------
class TestPasswordHashing(unittest.TestCase):
    """Unsalted SHA-256 used to be stored (and one real hash committed)."""

    def test_hash_is_salted_pbkdf2(self):
        stored = medtriage.hash_password("correct horse battery")
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))
        self.assertEqual(len(stored.split("$")), 4)

    def test_verify_roundtrip(self):
        stored = medtriage.hash_password("correct horse battery")
        self.assertTrue(medtriage.verify_password(stored, "correct horse battery"))
        self.assertFalse(medtriage.verify_password(stored, "wrong password"))

    def test_identical_passwords_get_distinct_hashes(self):
        self.assertNotEqual(
            medtriage.hash_password("same password"),
            medtriage.hash_password("same password"),
        )

    def test_legacy_sha256_hashes_still_verify(self):
        legacy = hashlib.sha256(b"123456").hexdigest()
        self.assertTrue(medtriage.is_legacy_hash(legacy))
        self.assertTrue(medtriage.verify_password(legacy, "123456"))
        self.assertFalse(medtriage.verify_password(legacy, "123457"))

    def test_garbage_hash_does_not_verify(self):
        self.assertFalse(medtriage.verify_password("nonsense", "anything"))
        self.assertFalse(medtriage.verify_password("", "anything"))


class TestAccounts(unittest.TestCase):
    """Account flows, run against a throwaway database."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get("MEDTRIAGE_DB")
        os.environ["MEDTRIAGE_DB"] = str(Path(self._tmpdir.name) / "users.db")

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("MEDTRIAGE_DB", None)
        else:
            os.environ["MEDTRIAGE_DB"] = self._old_env
        self._tmpdir.cleanup()

    def test_signup_and_login(self):
        ok, _ = medtriage.signup_user("alice", "alice@example.com", "longpassword")
        self.assertTrue(ok)
        ok, email = medtriage.login_user("alice", "longpassword")
        self.assertTrue(ok)
        self.assertEqual(email, "alice@example.com")

    def test_wrong_password_rejected(self):
        medtriage.signup_user("alice", "alice@example.com", "longpassword")
        ok, email = medtriage.login_user("alice", "wrongpassword")
        self.assertFalse(ok)
        self.assertEqual(email, "")

    def test_duplicate_username_rejected(self):
        medtriage.signup_user("alice", "alice@example.com", "longpassword")
        ok, message = medtriage.signup_user("alice", "other@example.com", "longpassword")
        self.assertFalse(ok)
        self.assertIn("already exists", message)

    def test_password_is_not_stored_in_plaintext(self):
        medtriage.signup_user("alice", "alice@example.com", "longpassword")
        with closing(medtriage.get_db()) as conn:
            stored = conn.execute(
                "SELECT password_hash FROM users WHERE username = ?", ("alice",)
            ).fetchone()[0]
        self.assertNotIn("longpassword", stored)
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))

    def test_short_password_rejected(self):
        ok, message = medtriage.signup_user("bob", "bob@example.com", "short")
        self.assertFalse(ok)
        self.assertIn("at least", message)

    def test_invalid_email_rejected(self):
        ok, _ = medtriage.signup_user("bob", "not-an-email", "longpassword")
        self.assertFalse(ok)

    def test_unknown_user_rejected(self):
        ok, _ = medtriage.login_user("nobody", "whatever")
        self.assertFalse(ok)

    def test_login_attempt_is_parameterised(self):
        medtriage.signup_user("alice", "alice@example.com", "longpassword")
        ok, _ = medtriage.login_user("' OR '1'='1", "longpassword")
        self.assertFalse(ok)

    def test_legacy_hash_is_upgraded_on_login(self):
        legacy = hashlib.sha256(b"123456").hexdigest()
        with closing(medtriage.get_db()) as conn:
            conn.execute(
                "INSERT INTO users (username, email, password_hash, created_at) "
                "VALUES (?, ?, ?, ?)",
                ("legacy", "legacy@example.com", legacy, "2024-01-01T00:00:00"),
            )
            conn.commit()

        ok, email = medtriage.login_user("legacy", "123456")
        self.assertTrue(ok)
        self.assertEqual(email, "legacy@example.com")

        with closing(medtriage.get_db()) as conn:
            upgraded = conn.execute(
                "SELECT password_hash FROM users WHERE username = ?", ("legacy",)
            ).fetchone()[0]
        self.assertTrue(upgraded.startswith("pbkdf2_sha256$"))
        self.assertEqual(medtriage.login_user("legacy", "123456"), (True, "legacy@example.com"))


class TestDatabaseLocation(unittest.TestCase):
    """The DB path must not depend on the process working directory."""

    def test_default_path_is_repo_relative(self):
        old_env = os.environ.pop("MEDTRIAGE_DB", None)
        try:
            path = medtriage.db_path()
        finally:
            if old_env is not None:
                os.environ["MEDTRIAGE_DB"] = old_env
        self.assertTrue(path.is_absolute())
        self.assertEqual(path.parent, Path(medtriage.__file__).resolve().parent)

    def test_env_override(self):
        os.environ["MEDTRIAGE_DB"] = "/tmp/custom-medtriage.db"
        try:
            self.assertEqual(str(medtriage.db_path()), "/tmp/custom-medtriage.db")
        finally:
            os.environ.pop("MEDTRIAGE_DB", None)


if __name__ == "__main__":
    unittest.main()

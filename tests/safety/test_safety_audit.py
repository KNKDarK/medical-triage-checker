"""
Phase-2 safety audit tests: the P0 defects confirmed by inspecting this codebase.

Each class maps to one audit item:

1. Auth gate          - emergency info and guest triage are reachable without an account.
3. XSS                - user text never reaches an unsafe_allow_html block unescaped.
2. Tier ordering      - TIER_RANK is a total order; vetoes and extra findings never downgrade.
4. Negation           - absent-normal-function phrases are emergencies, not denials.
5. Vitals             - implausible/ambiguous values are rejected, never scored.
10. Migration         - failed login leaves the stored hash untouched.
4/8. Rule coverage    - every red-flag rule reaches at least URGENT through the router.

Run: ``python -m pytest -q``
"""

import hashlib
import html
import os
import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import pytest

from medtriage.storage import auth_db as medtriage
from medtriage.engine.assessment import build_assessment
from medtriage.engine.checklist import entities_from_checklist, vitals_from_checklist
from medtriage.engine.risk import (
    ClinicalRiskAssessmentEngine,
    assess_clinical_risk,
    build_vitals,
    validate_vitals,
)
from medtriage.engine.router import (
    TIER_RANK,
    ClinicalTriageRouter,
    route_patient,
    tier_rank,
)
from medtriage.engine.extractor import extract_medical_entities


# ---------------------------------------------------------------------------
# 1. Auth gate: emergency access must not require an account
# ---------------------------------------------------------------------------
class TestAuthGate:
    """The gate used to hide the entire app (0 tabs) with no emergency advice."""

    APP = str(Path(__file__).resolve().parents[2] / "streamlit_app.py")

    def _app_test(self):
        pytest.importorskip("streamlit.testing.v1")
        from streamlit.testing.v1 import AppTest

        os.environ["MEDTRIAGE_DB"] = str(Path(tempfile.mkdtemp()) / "gate.db")
        return AppTest.from_file(self.APP, default_timeout=60)

    def test_gate_shows_emergency_numbers_before_login(self):
        at = self._app_test()
        at.run()
        rendered = " ".join(
            [str(m.value) for m in at.markdown]
            + [str(c.value) for c in at.caption]
            + [str(e.value) for e in at.error]
        )
        assert "tel:911" in rendered or "911" in rendered
        assert "do not wait" in rendered.lower() or "call emergency" in rendered.lower()

    def test_gate_offers_account_free_entry_as_primary_action(self):
        at = self._app_test()
        at.run()
        labels = [b.label for b in at.button]
        assert any("without an account" in label.lower() for label in labels), labels

    def test_guest_can_reach_an_emergency_result(self):
        at = self._app_test()
        at.run()
        at.session_state["is_guest"] = True
        at.session_state["guest_uses"] = 0
        at.run()
        assert len(at.tabs) == 7, "guest must get the full triage UI"
        at.multiselect[0].set_value(["Chest pain or pressure"]).run()
        assert not at.exception
        rendered = " ".join(
            str(el.value)
            for collection in (at.markdown, at.error, at.warning, at.metric, at.subheader)
            for el in collection
        )
        assert "EMERGENCY" in rendered, rendered[:300]


# ---------------------------------------------------------------------------
# 3. XSS: no raw user text in unsafe_allow_html blocks
# ---------------------------------------------------------------------------
class TestXssEscaping:
    """`location` was interpolated raw into st.markdown(unsafe_allow_html=True)."""

    APP = str(Path(__file__).resolve().parents[2] / "streamlit_app.py")
    PAYLOADS = ["<script>alert('xss')</script>", "<img src=x onerror=alert(1)>"]

    def _guest_app(self):
        pytest.importorskip("streamlit.testing.v1")
        from streamlit.testing.v1 import AppTest

        os.environ["MEDTRIAGE_DB"] = str(Path(tempfile.mkdtemp()) / "xss.db")
        at = AppTest.from_file(self.APP, default_timeout=60)
        at.run()
        at.session_state["is_guest"] = True
        at.session_state["guest_uses"] = 0
        at.run()
        return at

    def _set_location(self, at, value):
        [w for w in at.text_input if w.label == "City / ZIP code"][0].set_value(value)
        return at.run()

    def test_location_payload_is_escaped_in_html_blocks(self):
        for payload in self.PAYLOADS:
            at = self._guest_app()
            at.multiselect[0].set_value(["Chest pain or pressure"]).run()
            at = self._set_location(at, payload)
            assert not at.exception
            for block in at.markdown:
                assert payload not in block.value, (
                    "unescaped user input reached unsafe_allow_html markdown: "
                    f"{block.value[:200]}"
                )

    def test_location_payload_is_escaped_on_nearby_clinics_tab(self):
        payload = self.PAYLOADS[1]
        at = self._guest_app()
        at.multiselect[0].set_value(["Sore throat"]).run()
        at = self._set_location(at, payload)
        assert not at.exception
        for block in at.markdown:
            assert payload not in block.value

    def test_escape_helper_matches_html_escape(self):
        # The helper the app uses for every untrusted interpolation.
        assert html.escape("<b>&</b>", quote=True) == "&lt;b&gt;&amp;&lt;/b&gt;"


# ---------------------------------------------------------------------------
# 2. Total tier order
# ---------------------------------------------------------------------------
class TestTierOrdering:
    """There was no TIER_RANK; resolution relied on table order."""

    def test_rank_is_a_total_order(self):
        assert set(TIER_RANK) == {
            "HOME-CARE", "NON-URGENT", "UNDETERMINED", "URGENT", "EMERGENCY"
        }
        assert TIER_RANK["HOME-CARE"] < TIER_RANK["NON-URGENT"]
        assert TIER_RANK["NON-URGENT"] < TIER_RANK["UNDETERMINED"]
        assert TIER_RANK["UNDETERMINED"] < TIER_RANK["URGENT"]
        assert TIER_RANK["URGENT"] < TIER_RANK["EMERGENCY"]

    def test_undetermined_is_not_reassurance(self):
        decision = route_patient({}, {})
        assert decision["care_tier"] == "UNDETERMINED"
        assert tier_rank("UNDETERMINED") > tier_rank("NON-URGENT")
        blob = (decision["patient_facing_message"] + " ".join(decision["immediate_actions"])).lower()
        assert "today" in blob or "now" in blob, "UNDETERMINED must carry a time-bound action"

    def test_high_severity_terms_win_over_low_tier_keywords(self):
        # "mild"/"minor" and "high fever"/"severe" in one note used to be decided
        # purely by which table was consulted first.
        for text in [
            "mild sore throat, high fever",
            "minor rash with severe itch",
            "mild ache, severe pain",
        ]:
            tier = route_patient({"chief_complaint": text, "symptoms_found": []}, {})["care_tier"]
            assert tier_rank(tier) >= tier_rank("URGENT"), f"{text!r} -> {tier}"

    def test_failed_exclusion_never_lands_below_urgent(self):
        router = ClinicalTriageRouter()
        # A vetoed low-tier match must floor at URGENT, never UNDETERMINED or lower.
        for text in [
            "mild ache, severe pain",
            "minor rash with severe itch",
        ]:
            searchable = router._prepare_searchable_text(
                {"chief_complaint": text, "symptoms_found": []}, {}
            )
            router._exclusion_vetoed = False
            router._check_criteria_match(searchable, router.HOME_CARE_CRITERIA)
            router._check_criteria_match(searchable, router.NON_URGENT_CRITERIA)
            assert router._exclusion_vetoed, f"expected a veto for {text!r}"
            tier = route_patient({"chief_complaint": text, "symptoms_found": []}, {})["care_tier"]
            assert tier_rank(tier) >= tier_rank("URGENT")

    def test_adding_a_red_flag_never_deescalates(self):
        base = {"chief_complaint": "mild headache", "symptoms_found": ["headache"]}
        floor = tier_rank(route_patient(base, {})["care_tier"])

        chest_pain_rule = ClinicalTriageRouter.EMERGENCY_CRITERIA["triage.emergency.chest_pain"]
        for keyword in chest_pain_rule.patterns:
            entities = dict(base)
            entities["chief_complaint"] = f"{base['chief_complaint']} and {keyword}"
            tier = route_patient(entities, {})["care_tier"]
            assert tier_rank(tier) >= floor, f"adding {keyword!r} lowered the tier to {tier}"

    def test_escalation_is_monotone_over_a_ladder(self):
        ladder = [
            {"chief_complaint": "mild headache", "symptoms_found": ["headache"]},
            {"chief_complaint": "headache and fever", "symptoms_found": ["headache", "fever"]},
            {"chief_complaint": "severe headache with fever", "symptoms_found": ["headache", "fever"]},
            {"chief_complaint": "worst headache of my life", "symptoms_found": ["headache"]},
        ]
        ranks = [tier_rank(route_patient(e, {})["care_tier"]) for e in ladder]
        assert ranks == sorted(ranks), f"tier ranks must not decrease: {ranks}"


# ---------------------------------------------------------------------------
# 4. Negation invariance for absent-normal-function emergencies
# ---------------------------------------------------------------------------
class TestAbsentNormalFunction:
    """These phrases produced UNDETERMINED because "not"/"no" read as denials."""

    PHRASES = [
        "not breathing",
        "patient is not breathing",
        "he stopped breathing",
        "no pulse",
        "no heartbeat",
        "he is not responding",
        "she is not waking up",
        "bleeding won't stop",
        "the bleeding will not stop",
    ]

    def test_absent_function_phrases_route_emergency(self):
        for phrase in self.PHRASES:
            entities = extract_medical_entities(phrase)
            decision = route_patient(entities, assess_clinical_risk(entities))
            assert decision["care_tier"] == "EMERGENCY", f"{phrase!r} -> {decision['care_tier']}"

    def test_absent_function_is_flagged_by_the_risk_engine(self):
        engine = ClinicalRiskAssessmentEngine()
        for phrase in self.PHRASES:
            flags = engine._detect_red_flags(phrase)
            assert flags, f"{phrase!r} produced no red flag"

    def test_true_denials_are_still_denials(self):
        # The invariance must not swallow ordinary negation.
        for phrase in ["no chest pain", "denies fever", "no shortness of breath"]:
            entities = extract_medical_entities(phrase)
            assert entities["symptoms_found"] == [], phrase


# ---------------------------------------------------------------------------
# 5. Vitals: reject implausible values instead of scoring them
# ---------------------------------------------------------------------------
class TestVitalsSafety:
    """`build_vitals(heart_rate=400)` and `spo2=150` used to be scored as valid."""

    def test_impossible_values_rejected(self):
        for kwargs in (
            {"heart_rate": 400},
            {"heart_rate": 5},
            {"spo2": 150},
            {"spo2": 10},
            {"systolic_bp": 400},
            {"systolic_bp": 10},
        ):
            with pytest.raises(ValueError):
                build_vitals(**kwargs)

    def test_celsius_temperature_is_rejected_with_a_hint(self):
        with pytest.raises(ValueError, match="Celsius"):
            build_vitals(temperature=39)

    def test_fractional_spo2_is_rejected_with_a_hint(self):
        with pytest.raises(ValueError, match="fraction"):
            build_vitals(spo2=0.91)

    def test_valid_values_pass_through(self):
        assert build_vitals(temperature=102.5, heart_rate=130, spo2=91, systolic_bp=180) == {
            "temperature": 102.5,
            "heart_rate": 130,
            "spo2": 91,
            "blood_pressure": "180",
        }

    def test_unmeasured_values_are_not_validated(self):
        assert build_vitals() == {}
        validate_vitals()

    def test_checklist_scorer_rejects_impossible_vitals(self):
        with pytest.raises(ValueError):
            vitals_from_checklist(spo2=150)

    def test_impossible_vitals_cannot_yield_a_reassuring_tier(self):
        # Before the fix an SpO2 of 150 scored 0 and returned HOME CARE.
        with pytest.raises(ValueError):
            build_assessment(
                entities_from_checklist(general_symptoms=["Fatigue"]),
                vitals_from_checklist(spo2=150),
            )

    def test_non_numeric_vitals_rejected(self):
        with pytest.raises(ValueError):
            build_vitals(heart_rate="fast")


# ---------------------------------------------------------------------------
# 10. Legacy hash migration
# ---------------------------------------------------------------------------
class TestMigrationIsSafe(unittest.TestCase):
    """The upgrade runs on successful login only and never on failure."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get("MEDTRIAGE_DB")
        os.environ["MEDTRIAGE_DB"] = str(Path(self._tmpdir.name) / "users.db")
        self._legacy = hashlib.sha256(b"123456").hexdigest()
        with closing(medtriage.get_db()) as conn:
            conn.execute(
                "INSERT INTO users (username, email, password_hash, created_at) "
                "VALUES (?, ?, ?, ?)",
                ("legacy", "legacy@example.com", self._legacy, "2024-01-01T00:00:00"),
            )
            conn.commit()

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("MEDTRIAGE_DB", None)
        else:
            os.environ["MEDTRIAGE_DB"] = self._old_env
        self._tmpdir.cleanup()

    def _stored_hash(self):
        with closing(medtriage.get_db()) as conn:
            return conn.execute(
                "SELECT password_hash FROM users WHERE username = ?", ("legacy",)
            ).fetchone()[0]

    def test_failed_login_leaves_hash_untouched(self):
        ok, _ = medtriage.login_user("legacy", "not-the-password")
        self.assertFalse(ok)
        self.assertEqual(self._stored_hash(), self._legacy)

    def test_successful_login_upgrades_the_hash(self):
        ok, email = medtriage.login_user("legacy", "123456")
        self.assertTrue(ok)
        self.assertEqual(email, "legacy@example.com")
        self.assertTrue(self._stored_hash().startswith("pbkdf2_sha256$"))

    def test_upgraded_hash_still_authenticates(self):
        medtriage.login_user("legacy", "123456")
        self.assertEqual(
            medtriage.login_user("legacy", "123456"), (True, "legacy@example.com")
        )


# ---------------------------------------------------------------------------
# Rule coverage: every red-flag rule must be reachable and never reassuring
# ---------------------------------------------------------------------------
try:  # Python 3.11+
    from re import _parser as sre_parse
except ImportError:  # pragma: no cover - Python <= 3.10
    import sre_parse


def _sample_from_tokens(subpattern):
    """Best-effort concrete string for a parsed regex sub-pattern."""
    out = []
    for op, value in subpattern:
        name = str(op)
        if name == "LITERAL":
            out.append(chr(value))
        elif name == "NOT_LITERAL":
            # A non-word filler keeps surrounding \b anchors usable.
            out.append(" ")
        elif name == "ANY":
            out.append("x")
        elif name == "IN":
            # ``\s`` and friends arrive as IN[(CATEGORY, ...)], not as a literal.
            items = list(value)
            if any(str(item[0]) == "NEGATE" for item in items):
                # A negated class ([^.]) needs a non-word filler so that the
                # surrounding \b anchors can still match.
                out.append(" ")
                continue
            literals = [chr(item[1]) for item in items if str(item[0]) == "LITERAL"]
            categories = [str(item[1]) for item in items if str(item[0]) == "CATEGORY"]
            fallback = {"CATEGORY_SPACE": " ", "CATEGORY_DIGIT": "1",
                        "CATEGORY_WORD": "a"}.get(categories[0], "1") if categories else "1"
            out.append(literals[0] if literals else fallback)
        elif name == "CATEGORY":
            category = str(value)
            out.append({"CATEGORY_DIGIT": "1", "CATEGORY_SPACE": " ", "CATEGORY_WORD": "a"}
                       .get(category, "a"))
        elif name in ("MAX_REPEAT", "MIN_REPEAT"):
            low, _high, inner = value
            out.extend(_sample_from_tokens(inner) * max(low, 1))
        elif name == "SUBPATTERN":
            out.append(_sample_from_tokens(value[-1]))
        elif name == "BRANCH":
            out.append(_sample_from_tokens(value[1][0]))
        elif name in ("AT", "ASSERT", "ASSERT_NOT", "GROUPREF", "GROUPREF_EXISTS"):
            continue
    return "".join(out)


def _sample_text(pattern):
    """
    Generate one concrete sample string for a regex, so every rule can be pushed
    through the real pipeline. Used by the rule-coverage test below.
    """
    try:
        parsed = sre_parse.parse(pattern, re.IGNORECASE)
    except re.error:  # pragma: no cover
        return ""
    return sre_parse.SubPattern(sre_parse.State(), list(parsed)).__class__ and \
        _sample_from_tokens(list(parsed))


class TestRuleCoverage:
    """A red-flag rule that cannot escalate is a rule nobody has looked at."""

    def test_every_red_flag_rule_is_reachable_and_never_reassuring(self):
        engine = ClinicalRiskAssessmentEngine()
        rules = {}
        for table in (engine.ABSENCE_RED_FLAGS, engine.CRITICAL_RED_FLAGS, engine.CONCERNING_FLAGS):
            for rule in table.values():
                rules[rule.id] = rule.patterns[0]

        unreachable = []
        downgraded = []
        for name, pattern in rules.items():
            sample = _sample_text(pattern)
            if not sample or not re.search(pattern, sample, re.IGNORECASE):
                unreachable.append((name, sample))
                continue
            entities = extract_medical_entities(sample)
            decision = route_patient(entities, assess_clinical_risk(entities))
            if tier_rank(decision["care_tier"]) < tier_rank("URGENT"):
                downgraded.append((name, sample, decision["care_tier"]))

        assert not unreachable, f"rules whose sample text does not even match: {unreachable}"
        assert not downgraded, f"red-flag text routed below URGENT: {downgraded}"

    def test_every_emergency_keyword_escalates(self):
        router = ClinicalTriageRouter()
        for rule_id, rule in router.EMERGENCY_CRITERIA.items():
            for keyword in rule.patterns:
                entities = {"chief_complaint": keyword, "symptoms_found": []}
                decision = route_patient(entities, {})
                assert decision["care_tier"] == "EMERGENCY", (
                    f"{rule_id}/{keyword!r} -> {decision['care_tier']}"
                )


# ---------------------------------------------------------------------------
# Cross-front-door parity
# ---------------------------------------------------------------------------
_VITAL_KWARGS = ("temperature_f", "heart_rate", "spo2", "systolic_bp")


def _checklist_tier(**kwargs):
    """Care tier of a checklist selection, through the shared engine."""
    vitals = {key: kwargs.pop(key) for key in _VITAL_KWARGS if key in kwargs}
    return build_assessment(
        entities_from_checklist(**kwargs), vitals_from_checklist(**vitals)
    ).tier


def _free_text_tier(text):
    entities = extract_medical_entities(text)
    return route_patient(entities, assess_clinical_risk(entities))["care_tier"]


class TestFrontDoorParity:
    """The checklist and free-text paths must agree on escalation at least."""

    def test_emergency_agrees_across_front_doors(self):
        assert _checklist_tier(emergency_symptoms=["Chest pain or pressure"]) == "EMERGENCY"
        assert _free_text_tier("crushing chest pain") == "EMERGENCY"

    def test_urgent_agrees_across_front_doors(self):
        assert _checklist_tier(pain_level=6) == "URGENT"
        assert tier_rank(_free_text_tier("severe pain in the leg")) >= tier_rank("URGENT")

    def test_mild_agrees_across_front_doors(self):
        assert _checklist_tier(general_symptoms=["Fatigue"]) == "HOME-CARE"
        assert _free_text_tier("mild fatigue") == "HOME-CARE"

    def test_checklist_critical_vitals_escalate_like_free_text(self):
        assert _checklist_tier(
            general_symptoms=["Fatigue"], spo2=88
        ) == "EMERGENCY"
        assert tier_rank(
            _free_text_tier("severe respiratory distress")
        ) >= tier_rank("URGENT")


# ---------------------------------------------------------------------------
# Property test: asserted and denied sets must never overlap
# ---------------------------------------------------------------------------
class TestNegationInvariants:
    """symptoms_found and negated_symptoms are disjoint by construction."""

    def test_disjoint_on_curated_corpus(self):
        corpus = [
            "I do not have chest pain, just a mild headache.",
            "no chest pain but shortness of breath",
            "no fever, no chills, mild cough",
            "denies nausea. Vomiting twice today.",
            "no chest pain at all, feeling fine",
        ]
        for text in corpus:
            entities = extract_medical_entities(text)
            assert set(entities["symptoms_found"]).isdisjoint(entities["negated_symptoms"]), text

    def test_disjoint_on_generated_text(self):
        hypothesis = pytest.importorskip("hypothesis")
        from hypothesis import given, settings

        cues = ["no", "not", "denies", "without", "negative for", "no evidence of", "but", ","]
        symptoms = ["chest pain", "fever", "cough", "headache", "nausea", "sore throat"]

        @settings(max_examples=200, deadline=None)
        @given(
            hypothesis.strategies.lists(
                hypothesis.strategies.tuples(
                    hypothesis.strategies.sampled_from(cues),
                    hypothesis.strategies.sampled_from(symptoms),
                ),
                min_size=1,
                max_size=4,
            )
        )
        def check(pairs):
            text = " ".join(f"{cue} {symptom}" for cue, symptom in pairs)
            entities = extract_medical_entities(text)
            assert set(entities["symptoms_found"]).isdisjoint(
                entities["negated_symptoms"]
            ), text

        check()

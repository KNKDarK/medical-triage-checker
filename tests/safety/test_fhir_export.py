"""
The draft FHIR export: correct shape, honest labels, no patient data.

These tests are structural on purpose. They cannot tell you whether the mapping is
clinically right (nobody has reviewed it); they can tell you that it is a
well-formed, clearly-marked draft that carries no identifiers and makes no
external call.

Run: ``python -m pytest -q test_fhir_export.py``
"""

import json
from datetime import datetime, timezone

import pytest

from medtriage.intake.fhir_export import (
    DRAFT_NOTICE,
    DRAFT_TAG_SYSTEM,
    VITAL_OBSERVATIONS,
    build_consult_record,
    to_json,
)
from medtriage.engine.extractor import extract_medical_entities, extract_vitals

NARRATIVE = ("my mother has had chest pain for 30 minutes and is sweating, "
             "no fever, o2 sat 88")


@pytest.fixture(scope="module")
def bundle():
    entities = extract_medical_entities(NARRATIVE)
    vitals = extract_vitals(NARRATIVE).values
    return build_consult_record(entities, vitals,
                                instant=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc))


def _resources(bundle, resource_type):
    return [entry["resource"] for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == resource_type]


class TestShape:
    def test_a_document_bundle(self, bundle):
        assert bundle["resourceType"] == "Bundle"
        assert bundle["type"] == "document"
        assert bundle["timestamp"] == "2026-01-02T03:04:05+00:00"

    def test_composition_comes_first(self, bundle):
        assert bundle["entry"][0]["resource"]["resourceType"] == "Composition"
        composition = bundle["entry"][0]["resource"]
        assert composition["status"] == "preliminary"
        titles = [section["title"] for section in composition["section"]]
        assert "Chief complaints" in titles
        assert "Past history" in titles
        assert "Family history" in titles
        assert "Vital signs" in titles

    def test_a_placeholder_patient_with_no_identifiers(self, bundle):
        patients = _resources(bundle, "Patient")
        assert len(patients) == 1
        patient = patients[0]
        for field in ("name", "identifier", "telecom", "address", "birthDate"):
            assert field not in patient, field

    def test_one_observation_per_measured_vital(self, bundle):
        observations = _resources(bundle, "Observation")
        names = {observation["observation"] if "observation" in observation else None
                 for observation in observations}
        assert names == {None}  # no stray key
        codes = {observation["code"]["text"] for observation in observations}
        assert codes == {"Oxygen saturation"}
        assert observations[0]["valueQuantity"]["unit"] == "%"
        assert observations[0]["valueQuantity"]["value"] == 88

    def test_conditions_cover_findings_denials_and_history(self):
        bundle = build_consult_record(
            {"symptoms_found": ["chest pain"], "negated_symptoms": ["fever"],
             "historical_symptoms": ["seizure"], "chief_complaint": "chest pain"},
            {},
        )
        categories = {condition["category"][0]["text"]
                      for condition in _resources(bundle, "Condition")}
        assert {"chief complaint", "reported finding", "denied by patient",
                "past history"} <= categories

    def test_every_entry_knows_it_is_a_draft(self, bundle):
        for entry in bundle["entry"]:
            tags = entry["resource"]["meta"]["tag"]
            assert any(tag["code"] == "draft" for tag in tags)


class TestHonesty:
    def test_the_draft_marker_is_visible_in_the_bundle(self, bundle):
        assert DRAFT_NOTICE in json.dumps(bundle)
        assert bundle["meta"]["tag"][0]["code"] == "draft"
        assert bundle["meta"]["tag"][0]["system"] == DRAFT_TAG_SYSTEM
        assert any("ABDM" in extension["valueString"]
                   for extension in bundle["extension"])

    def test_no_coding_is_invented(self, bundle):
        """A draft carries wording, never a made-up SNOMED/LOINC/NRCeS code."""
        encoded = json.dumps(bundle).lower()
        for system in ("snomed.info", "loinc.org", "nrcs", "nrcses"):
            assert system not in encoded
        # Every CodeableConcept is text-only, so nothing claims a code system.
        assert '"coding"' not in encoded

    def test_nothing_claims_verification(self, bundle):
        encoded = json.dumps(bundle).lower()
        for word in ("verified", "certified record", "clinically validated"):
            assert word not in encoded


class TestNoPhiAndNoNetwork:
    def test_the_raw_narrative_is_not_exported(self, bundle):
        """The words are not copied into the bundle; only confirmed findings are."""
        encoded = json.dumps(bundle)
        assert NARRATIVE not in encoded
        assert "raw_narrative" not in encoded
        assert "my mother has had" not in encoded

    def test_no_contact_details(self, bundle):
        encoded = json.dumps(bundle).lower()
        for marker in ("@", "+91", "phone", "e-mail", "email"):
            assert marker not in encoded

    def test_serialises_to_json(self, bundle):
        text = to_json(bundle)
        assert json.loads(text)["resourceType"] == "Bundle"

    def test_no_external_calls(self, monkeypatch):
        """Building a bundle must never touch the network."""
        import socket

        def _fail(*args, **kwargs):
            raise AssertionError("fhir_export made a network call")

        monkeypatch.setattr(socket.socket, "connect", _fail, raising=False)
        monkeypatch.setattr(socket, "create_connection", _fail, raising=False)
        bundle = build_consult_record({"symptoms_found": ["chest pain"]},
                                      {"spo2": 88})
        assert bundle["entry"]


class TestContracts:
    def test_empty_input_still_produces_a_valid_skeleton(self):
        bundle = build_consult_record({}, {})
        assert _resources(bundle, "Composition")
        assert _resources(bundle, "Patient")
        assert _resources(bundle, "Observation") == []
        titles = [section["title"]
                  for section in bundle["entry"][0]["resource"]["section"]]
        assert "Presenting findings" in titles

    def test_unmeasured_vitals_are_named_not_omitted(self):
        bundle = build_consult_record({}, {"spo2": 88})
        section = next(section for section in bundle["entry"][0]["resource"]["section"]
                       if section["title"] == "Missing data (not measured is not normal)")
        assert "temperature" in section["text"]["div"]

    @pytest.mark.parametrize("key", sorted(VITAL_OBSERVATIONS))
    def test_every_supported_vital_maps(self, key):
        bundle = build_consult_record({}, {key: 1})
        observation = _resources(bundle, "Observation")[0]
        assert observation["code"]["text"] == VITAL_OBSERVATIONS[key][0]
        assert observation["valueQuantity"]["unit"] == VITAL_OBSERVATIONS[key][1]


class TestAgeInTheDraftBundle:
    """QA-19: the card prints "WHO: 44 years old", so the bundle carries the age.

    Plain, text-coded, no birth date and no custom extension URL: inventing a
    LOINC code or an extension for a field this draft cannot code properly is the
    same mistake as inventing a rule source.
    """

    def _observations(self, bundle):
        return [entry["resource"] for entry in bundle["entry"]
                if entry["resource"]["resourceType"] == "Observation"]

    def test_age_is_present_when_the_card_prints_it(self):
        bundle = build_consult_record({"age": 44, "symptoms_found": ["chest pain"]},
                                      {"spo2": 93})
        ages = [obs for obs in self._observations(bundle) if obs["code"]["text"] == "Age"]
        assert len(ages) == 1
        assert ages[0]["valueQuantity"] == {"value": 44, "unit": "years"}
        assert ages[0]["meta"]["tag"][0]["code"] == "draft"
        assert ages[0]["status"] == "preliminary"

    def test_age_is_absent_when_it_was_not_given(self):
        bundle = build_consult_record({"symptoms_found": ["chest pain"]}, {})
        assert not [obs for obs in self._observations(bundle)
                    if obs["code"]["text"] == "Age"]

    def test_the_bundle_gains_no_identifiers_or_birth_date(self):
        bundle = build_consult_record({"age": 44, "symptoms_found": ["chest pain"]}, {})
        patient = [entry["resource"] for entry in bundle["entry"]
                   if entry["resource"]["resourceType"] == "Patient"][0]
        assert "birthDate" not in patient
        assert "identifier" not in patient
        assert "extension" not in patient

    def test_the_age_reading_is_not_mistaken_for_a_vital(self):
        bundle = build_consult_record({"age": 44}, {})
        labels = [obs["code"]["text"] for obs in self._observations(bundle)]
        assert labels == ["Age"]

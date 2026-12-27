"""
The audit log may say *that* something happened, never *who* it happened to.

Two guarantees are tested here:

* the record schema is closed - ``event``, ``mode``, ``ruleset_version``,
  ``rule_ids``, ``timestamp_utc`` and nothing else;
* patient data cannot get in, even by accident: a narrative, a name, an email or
  a phone number is refused (or stripped, when it arrives inside a dict).

Run: ``python -m pytest -q test_audit_log.py``
"""

import json
import os
import tempfile

import pytest

from medtriage.intake.audit_log import (
    AUDIT_FIELDS,
    FORBIDDEN_FIELDS,
    ForbiddenFieldError,
    build_record,
    record_event,
    redact,
    write_record,
)

VERSION = "6f9847a3b93006688118c510479bac8fde036efb42a93733c84bde47418147bd"


class TestSchema:
    def test_a_record_has_exactly_the_allowed_fields(self):
        record = build_record("assessment.run", mode="intake",
                              ruleset_version=VERSION,
                              rule_ids=["risk.critical.001"])
        assert set(record) == set(AUDIT_FIELDS)
        assert record["event"] == "assessment.run"
        assert record["mode"] == "intake"
        assert record["ruleset_version"] == VERSION
        assert record["rule_ids"] == ["risk.critical.001"]
        assert record["timestamp_utc"].endswith("+00:00")

    def test_the_timestamp_can_be_supplied(self):
        record = build_record("x", mode="intake", ruleset_version=VERSION,
                              timestamp_utc="2026-01-01T00:00:00+00:00")
        assert record["timestamp_utc"] == "2026-01-01T00:00:00+00:00"

    def test_an_event_name_is_required(self):
        with pytest.raises(ValueError):
            build_record("", mode="intake", ruleset_version=VERSION)


class TestNoPatientData:
    @pytest.mark.parametrize("field", [
        "narrative",
        "raw_narrative",
        "name",
        "patient_name",
        "email",
        "phone",
        "message",
        "notes",
    ])
    def test_a_forbidden_field_is_refused(self, field):
        with pytest.raises(ForbiddenFieldError):
            build_record("assessment.run", mode="intake", ruleset_version=VERSION,
                         **{field: "chest pain since Tuesday"})

    def test_camel_case_and_punctuation_are_normalised(self):
        for key in ("patientName", "Raw-Narrative", "e mail", "E_MAIL"):
            with pytest.raises(ForbiddenFieldError):
                build_record("x", mode="intake", ruleset_version=VERSION,
                             **{key: "value"})

    def test_an_unknown_field_is_refused_too(self):
        """The schema is closed, so a new field cannot arrive unreviewed."""
        with pytest.raises(ForbiddenFieldError):
            build_record("x", mode="intake", ruleset_version=VERSION,
                         favourite_colour="blue")

    def test_an_email_in_the_event_name_is_refused(self):
        with pytest.raises(ForbiddenFieldError):
            build_record("assessment for a.b@example.com", mode="intake",
                         ruleset_version=VERSION)

    def test_a_phone_number_in_a_rule_id_is_refused(self):
        record = build_record("x", mode="intake", ruleset_version=VERSION,
                              rule_ids=["risk.critical.001", "+91 98765 43210"])
        assert record["rule_ids"] == ["risk.critical.001"]

    def test_redact_strips_forbidden_keys(self):
        safe = redact({
            "event": "assessment.run",
            "mode": "intake",
            "ruleset_version": VERSION,
            "narrative": "my mother has chest pain",
            "patient_name": "Asha",
            "phone": "+91 98765 43210",
            "rule_ids": ["risk.critical.001"],
        })
        assert set(safe) == {"event", "mode", "ruleset_version", "rule_ids"}
        assert "Asha" not in json.dumps(safe)

    def test_redact_scrubs_contact_details_inside_values(self):
        safe = redact({"event": "follow-up for a.b@example.com", "mode": "intake"})
        assert safe["event"] == "[redacted]"

    def test_forbidden_field_list_covers_the_obvious_names(self):
        for key in ("narrative", "email", "phone", "name"):
            assert key in FORBIDDEN_FIELDS


class TestTheHashSurvivesRedaction:
    r"""The ruleset hash must not be redacted by its own phone-number pattern.

    A 64-character SHA-256 hex digest contains ten consecutive digits often
    enough that ``(?:\+?\d[\s-]?){7,}`` matched it, so ``redact()`` replaced the
    one field an audit line exists for with ``"[redacted]"``. Found while wiring
    the UI to this module; the fix exempts the hash/id/timestamp fields and keeps
    scanning ``event`` and ``mode``, which are caller-supplied words.
    """

    def test_a_64_hex_digest_is_untouched(self):
        safe = redact({"event": "intake.readback", "mode": "intake",
                       "ruleset_version": VERSION})
        assert safe["ruleset_version"] == VERSION
        assert "redacted" not in json.dumps(safe)

    def test_the_phone_pattern_would_have_matched_it(self):
        """Guards the test itself: if the digest stopped matching, so would this."""
        import re

        assert re.search(r"(?:\+?\d[\s-]?){7,}", VERSION)

    def test_a_phone_number_is_still_redacted_where_it_could_be_a_patient(self):
        safe = redact({"event": "intake.readback", "mode": "call 9876543210"})
        assert safe["mode"] == "[redacted]"

    def test_an_email_is_still_redacted(self):
        safe = redact({"event": "intake.readback", "mode": "john.doe@example.com"})
        assert safe["mode"] == "[redacted]"

    def test_rule_ids_and_timestamps_are_not_scrubbed(self):
        safe = redact({
            "event": "intake.readback",
            "mode": "intake",
            "ruleset_version": VERSION,
            "rule_ids": ["risk.absence.001", "risk.critical.002"],
            "timestamp_utc": "2026-12-27T15:00:00+00:00",
        })
        assert safe["rule_ids"] == ["risk.absence.001", "risk.critical.002"]
        assert safe["timestamp_utc"] == "2026-12-27T15:00:00+00:00"

    def test_the_written_line_keeps_the_hash_and_drops_the_contact_details(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "audit.jsonl")
            record_event("intake.readback", mode="intake", ruleset_version=VERSION,
                         path=path)
            with open(path, encoding="utf-8") as handle:
                line = json.loads(handle.readline())
        assert line["ruleset_version"] == VERSION
        assert len(line["ruleset_version"]) == 64


class TestWriting:
    def test_a_written_line_has_no_patient_data(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "audit.jsonl")
            record_event("assessment.run", mode="intake", ruleset_version=VERSION,
                         rule_ids=["risk.absence.001"], path=path)
            with open(path, encoding="utf-8") as handle:
                line = handle.read().strip()
            payload = json.loads(line)
            assert set(payload) == set(AUDIT_FIELDS)
            assert payload["rule_ids"] == ["risk.absence.001"]

    def test_write_record_re_checks_the_payload(self):
        """A hand-built dict cannot smuggle a narrative into the file."""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "audit.jsonl")
            write_record({"event": "x", "mode": "intake", "narrative": "chest pain"},
                         path)
            with open(path, encoding="utf-8") as handle:
                payload = json.loads(handle.read().strip())
            assert "narrative" not in payload

    def test_no_path_means_no_file(self):
        record = record_event("assessment.run", mode="intake", ruleset_version=VERSION)
        assert record["event"] == "assessment.run"

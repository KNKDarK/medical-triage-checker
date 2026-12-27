"""
The clinician-review packet must be complete, blank where it must be blank, and
regenerable.

What these tests protect:

* every rule appears exactly once, so a new rule cannot be shipped without a row
  for a clinician to sign;
* the blind sheet carries no expected tier or red flag - a pre-filled answer is
  not a blind review;
* the engine's answers live in a *different* file, with the ruleset version that
  produced them;
* the open questions stay in sync with DIVERGENCES.md;
* the script runs from a clean checkout with the standard library only (openpyxl
  is optional).

Run: ``python -m pytest -q test_review_packet.py``
"""

import csv
import os
import subprocess
import sys
import tempfile

import pytest

from medtriage.engine.rules import all_rules, ruleset_version

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(REPO_ROOT, "scripts", "export_review_packet.py")


def _read_csv(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture(scope="module")
def packet():
    """Run the exporter once into a temporary directory."""
    with tempfile.TemporaryDirectory() as folder:
        result = subprocess.run(
            [sys.executable, SCRIPT, "--out", folder, "--quiet"],
            capture_output=True, text=True, cwd=REPO_ROOT, check=False,
        )
        assert result.returncode == 0, result.stderr
        yield {
            "dir": folder,
            "rules": _read_csv(os.path.join(folder, "rules_review.csv")),
            "blind": _read_csv(os.path.join(folder, "cases_blind_review.csv")),
            "reference": _read_csv(os.path.join(folder, "cases_engine_reference.csv")),
            "questions": _read_csv(os.path.join(folder, "open_questions.csv")),
            "guide": os.path.join(folder, "REVIEWER_GUIDE.md"),
        }


class TestRulesSheet:
    def test_the_script_runs_cleanly(self, packet):
        assert os.path.isdir(packet["dir"])
        assert packet["rules"], "rules_review.csv must not be empty"

    def test_one_row_per_rule(self, packet):
        assert len(packet["rules"]) == len(all_rules())

    def test_every_rule_id_appears_exactly_once(self, packet):
        ids = [row["rule_id"] for row in packet["rules"]]
        assert sorted(ids) == sorted(rule.id for rule in all_rules())
        assert len(ids) == len(set(ids))

    def test_the_columns_a_reviewer_needs_are_present(self, packet):
        headers = set(packet["rules"][0])
        for column in ("rule_id", "table", "tier", "description", "example_patterns",
                       "exclusions", "verified", "source_citation",
                       "clinician_verdict", "proposed_tier", "reviewer_notes",
                       "reviewer_name_reg_no"):
            assert column in headers, column

    def test_verdict_columns_are_empty_for_every_rule(self, packet):
        for row in packet["rules"]:
            for column in ("source_citation", "clinician_verdict", "proposed_tier",
                           "reviewer_notes", "reviewer_name_reg_no"):
                assert row[column] == "", (row["rule_id"], column)

    def test_nothing_is_exported_as_verified(self, packet):
        assert {row["verified"] for row in packet["rules"]} == {"no"}

    def test_patterns_are_readable(self, packet):
        first = packet["rules"][0]
        assert first["table"].startswith("risk.")
        assert first["example_patterns"], "a rule without patterns must still show why"


class TestBlindSheet:
    def test_one_row_per_case(self, packet):
        assert len(packet["blind"]) == len(packet["reference"])
        assert len(packet["blind"]) > 20

    def test_the_clinician_columns_are_blank(self, packet):
        for row in packet["blind"]:
            assert row["clinician_expected_tier"] == ""
            assert row["clinician_red_flags"] == ""

    def test_the_engine_answer_is_not_in_the_blind_sheet(self, packet):
        headers = set(packet["blind"][0])
        for column in ("engine_tier", "engine_score", "red_flags", "reasons"):
            assert column not in headers

    def test_the_blind_sheet_carries_the_inputs(self, packet):
        narratives = [row["narrative"] for row in packet["blind"]]
        assert "he is not breathing" in narratives
        kinds = {row["kind"] for row in packet["blind"]}
        assert kinds <= {"narrative", "checklist", "correction"}


class TestEngineReference:
    def test_every_case_has_an_answer(self, packet):
        for row in packet["reference"]:
            assert row["engine_tier"], row["case_name"]
            assert not row["engine_tier"].startswith("ERROR"), row["case_name"]

    def test_the_ruleset_version_is_recorded(self, packet):
        versions = {row["ruleset_version"] for row in packet["reference"]}
        assert versions == {ruleset_version()}

    def test_the_reference_sheet_has_tiers(self, packet):
        tiers = {row["engine_tier"] for row in packet["reference"]}
        # A case whose expectation is a refusal records "REFUSED (ValueError)":
        # the corpus asks for that, so it is an answer, not a crash.
        assert tiers <= {"EMERGENCY", "URGENT", "NON-URGENT", "HOME-CARE",
                         "UNDETERMINED", "REFUSED (ValueError)"}

    def test_a_refusal_is_recorded_as_a_refusal(self, packet):
        refusals = [row for row in packet["reference"]
                    if row["engine_tier"].startswith("REFUSED")]
        assert refusals, "the impossible-vitals case must show up as a refusal"
        for row in refusals:
            assert "implausible" in row["case_name"] or "impossible" in row["case_name"]


class TestOpenQuestions:
    def test_the_listed_questions_are_exported(self, packet):
        ids = {row["id"] for row in packet["questions"]}
        assert {"skin_infection", "fainting_age_cutoff", "risk.concerning.006",
                "pain_8_9_urgent", "severe_knee_pain",
                "paediatric_vitals_source"} <= ids

    def test_each_question_points_at_the_written_record(self, packet):
        for row in packet["questions"]:
            assert "DIVERGENCES.md" in row["where_it_is_recorded"]
            assert row["question"] and row["why_it_matters"]

    def test_the_questions_are_really_in_divergences(self):
        with open(os.path.join(REPO_ROOT, "docs", "DIVERGENCES.md"), encoding="utf-8") as handle:
            text = handle.read().lower()
        for needle in ("skin", "fainting", "risk.concerning.006", "8-9/10",
                       "severe knee pain", "paediatric"):
            assert needle in text, needle


class TestGuide:
    def test_the_guide_exists_and_is_plain_language(self, packet):
        with open(packet["guide"], encoding="utf-8") as handle:
            guide = handle.read()
        assert "30–45 minutes" in guide
        assert "draft" in guide.lower()
        # No code instructions: a reviewer must not need to run anything.
        assert "pytest" not in guide
        assert "git " not in guide

    def test_the_guide_says_nothing_is_verified(self, packet):
        with open(packet["guide"], encoding="utf-8") as handle:
            guide = handle.read()
        assert "verified: false" in guide or "`verified: false`" in guide


class TestOptionalXlsx:
    def test_the_workbook_is_written_when_openpyxl_is_installed(self, packet):
        pytest.importorskip("openpyxl")
        path = os.path.join(packet["dir"], "review_packet.xlsx")
        if not os.path.exists(path):
            pytest.skip("exporter ran before openpyxl was installed")
        from openpyxl import load_workbook

        workbook = load_workbook(path)
        assert set(workbook.sheetnames) == {
            "rules_review", "cases_blind_review", "cases_engine_reference",
            "open_questions",
        }
        assert workbook["rules_review"].max_row - 1 == len(all_rules())

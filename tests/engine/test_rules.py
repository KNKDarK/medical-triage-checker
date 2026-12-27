"""
Tests for the rule schema and the rule-provenance linter.

These guard the *bookkeeping* around the clinical rules (identity, provenance,
determinism) - not the clinical content itself. Every rule here ships
unverified, so these tests assert that nothing silently claims otherwise.
"""

import os
import sys

import pytest

from medtriage.engine.rules import Rule, all_rules, rule_ids, ruleset_version

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_REPO_ROOT, "scripts"))
from lint_rules import collect_errors, main  # noqa: E402


def test_all_rules_are_rule_instances():
    rules = all_rules()
    assert rules, "the repository must declare at least one rule"
    assert all(isinstance(rule, Rule) for rule in rules)


def test_every_engine_table_reaches_the_inventory():
    """
    No rule table may exist outside ``all_rules()``.

    The age-conditioned table was added in commit 4 and was briefly invisible to
    the inventory and the hash: a rule with no provenance is worse than no rule,
    because nothing flags it as unreviewed.
    """
    from medtriage.engine.risk import ClinicalRiskAssessmentEngine
    from medtriage.engine.router import ClinicalTriageRouter

    engine = ClinicalRiskAssessmentEngine()
    router = ClinicalTriageRouter()
    for table in (
        engine.ABSENCE_RED_FLAGS, engine.CRITICAL_RED_FLAGS, engine.CONCERNING_FLAGS,
        engine.VITAL_RED_FLAGS, engine.CONTEXT_RED_FLAGS,
        router.EMERGENCY_CRITERIA, router.URGENT_CRITERIA, router.NON_URGENT_CRITERIA,
        router.HOME_CARE_CRITERIA, router.EXCLUSION_FLOOR_CRITERIA,
        router.UNDETERMINED_CRITERIA,
    ):
        for rule_id in table:
            assert rule_id in rule_ids(all_rules()), f"{rule_id} is missing from all_rules()"


def test_rule_ids_are_unique_and_non_empty():
    ids = rule_ids(all_rules())
    assert all(rule_id and not rule_id.strip() == "" for rule_id in ids)
    assert len(ids) == len(set(ids))


def test_every_rule_has_a_tier_and_description():
    for rule in all_rules():
        assert rule.tier, f"{rule.id}: missing tier"
        assert rule.description, f"{rule.id}: missing description"


def test_nothing_is_marked_verified_yet():
    # No clinician has reviewed these rules, so no rule may claim provenance.
    for rule in all_rules():
        assert rule.verified is False, f"{rule.id} must not claim verification"
        assert rule.source is None, f"{rule.id} must not carry an invented source"
        assert rule.reviewer is None, f"{rule.id} must not carry an invented reviewer"


def test_verified_without_provenance_is_refused():
    with pytest.raises(ValueError):
        Rule(id="x.y", tier="URGENT", patterns=("p",), description="d", verified=True)


def test_verified_with_provenance_is_allowed():
    rule = Rule(
        id="x.y",
        tier="URGENT",
        patterns=("p",),
        description="d",
        source="Test citation",
        reviewer="Test Reviewer",
        verified=True,
    )
    assert rule.verified


def test_ruleset_version_is_deterministic():
    first = ruleset_version()
    second = ruleset_version()
    assert first == second
    assert len(first) == 64
    int(first, 16)  # hex digest


def test_linter_passes_on_the_real_ruleset():
    assert collect_errors(all_rules()) == []
    assert main([]) == 0


def test_linter_catches_duplicate_ids():
    dup = Rule(id="dup.id", tier="URGENT", patterns=("a",), description="d")
    errors = collect_errors([dup, dup])
    assert any("duplicate id" in error for error in errors)


def test_linter_catches_missing_ids():
    blank = Rule(id="   ", tier="URGENT", patterns=("a",), description="d")
    errors = collect_errors([blank, "not a rule"])
    assert any("missing id" in error for error in errors)
    assert any("not a Rule" in error for error in errors)


def test_linter_catches_verified_without_source_or_reviewer():
    # Bypass the dataclass guard to prove the linter is an independent check.
    sneaky = object.__new__(Rule)
    object.__setattr__(sneaky, "id", "sneaky.rule")
    object.__setattr__(sneaky, "tier", "URGENT")
    object.__setattr__(sneaky, "patterns", ("a",))
    object.__setattr__(sneaky, "description", "d")
    object.__setattr__(sneaky, "source", None)
    object.__setattr__(sneaky, "reviewer", "")
    object.__setattr__(sneaky, "verified", True)

    errors = collect_errors([sneaky])
    assert any("source is empty" in error for error in errors)
    assert any("reviewer is empty" in error for error in errors)

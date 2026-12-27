"""
Rule registry with provenance metadata.

Every red-flag and triage rule is a :class:`Rule` carrying an ``id``, its
patterns, a human description, the tier it belongs to, and **provenance**:
``source``, ``reviewer`` and ``verified``.

Provenance starts empty on purpose. Nothing in this repository was reviewed by a
clinician, so every rule ships as ``verified=False`` with ``source=None`` and
``reviewer=None``. Those fields must only be filled in from real, citable
sources by a named reviewer - never inferred, never invented.

``verified=True`` without a non-empty ``source`` and ``reviewer`` raises at
import time, and ``scripts/lint_rules.py`` enforces the same invariant in CI.
"""

from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


@dataclass(frozen=True)
class Rule:
    """A single, auditable rule."""

    id: str
    tier: str
    patterns: Tuple[str, ...]
    description: str
    source: Optional[str] = None
    reviewer: Optional[str] = None
    verified: bool = False

    # Triage-rule payload (empty for pure red-flag rules).
    justification: str = ""
    actions: Tuple[str, ...] = ()
    patient_message: str = ""
    require_exclusion: Tuple[str, ...] = ()
    ignore_negation: bool = False

    def __post_init__(self):
        if self.verified and not (self.source and self.reviewer):
            raise ValueError(
                f"rule {self.id!r} is marked verified without both a source and a "
                "reviewer; provenance must come from a real citation, never a guess"
            )


def _flag_rules(raw: Mapping[str, str], *, prefix: str, tier: str) -> Dict[str, Rule]:
    """
    Build rules from the historical ``pattern -> description`` tables.

    Args:
        raw: Ordered mapping of regex pattern to human description.
        prefix: Stable id prefix, e.g. ``risk.critical``.
        tier: Care tier this rule escalates to.

    Returns:
        Mapping of rule id to :class:`Rule`, preserving table order.
    """
    rules: Dict[str, Rule] = {}
    for index, (pattern, description) in enumerate(raw.items()):
        rule_id = f"{prefix}.{index:03d}"
        rules[rule_id] = Rule(
            id=rule_id,
            tier=tier,
            patterns=(pattern,),
            description=description,
        )
    return rules


def _criteria_rules(raw: Mapping[str, Mapping], *, prefix: str, tier: str) -> Dict[str, Rule]:
    """
    Build rules from the historical ``category -> criteria dict`` tables.

    Args:
        raw: Mapping of category name to a criteria dict with ``keywords``,
            ``justification``, ``actions``, ``patient_message`` and the optional
            ``require_exclusion`` / ``ignore_negation`` flags.
        prefix: Stable id prefix, e.g. ``triage.emergency``.
        tier: Care tier these criteria select.

    Returns:
        Mapping of rule id to :class:`Rule`, preserving table order.
    """
    rules: Dict[str, Rule] = {}
    for category, criteria in raw.items():
        rule_id = f"{prefix}.{category}"
        rules[rule_id] = Rule(
            id=rule_id,
            tier=tier,
            patterns=tuple(criteria.get("keywords", ())),
            description=criteria.get("justification", ""),
            justification=criteria.get("justification", ""),
            actions=tuple(criteria.get("actions", ())),
            patient_message=criteria.get("patient_message", ""),
            require_exclusion=tuple(criteria.get("require_exclusion", ())),
            ignore_negation=bool(criteria.get("ignore_negation", False)),
        )
    return rules


def all_rules() -> List[Rule]:
    """
    Return every rule in the repository, in a deterministic order.

    Imported lazily so that the engine modules can import this module without a
    circular dependency.
    """
    from clinical_risk_assessment import ClinicalRiskAssessmentEngine
    from clinical_triage_router import ClinicalTriageRouter

    engine = ClinicalRiskAssessmentEngine()
    router = ClinicalTriageRouter()

    tables: Sequence[Mapping[str, Rule]] = (
        engine.ABSENCE_RED_FLAGS,
        engine.CRITICAL_RED_FLAGS,
        engine.CONCERNING_FLAGS,
        # Numeric rules (measured vitals). No text pattern to match, but they
        # still carry an id, a tier and a description, so they belong to the
        # ruleset hash.
        engine.VITAL_RED_FLAGS,
        # Age-conditioned rules (e.g. fainting from 60 up). They are matched
        # against entities rather than raw text, but they are still rules: they
        # must have an id, a tier and provenance like every other one.
        engine.CONTEXT_RED_FLAGS,
        router.EMERGENCY_CRITERIA,
        router.URGENT_CRITERIA,
        router.NON_URGENT_CRITERIA,
        router.HOME_CARE_CRITERIA,
        router.EXCLUSION_FLOOR_CRITERIA,
        router.UNDETERMINED_CRITERIA,
    )

    rules: List[Rule] = []
    for table in tables:
        rules.extend(table[key] for key in table)
    return rules


def ruleset_version() -> str:
    """
    Deterministic SHA-256 hash of the canonical rule tables.

    Two builds produce the same version only if every rule id, tier, pattern and
    description matches, so any result can be reproduced against the ruleset that
    produced it.
    """
    import hashlib
    import json

    canonical = [
        {
            "id": rule.id,
            "tier": rule.tier,
            "patterns": list(rule.patterns),
            "description": rule.description,
            "source": rule.source,
            "reviewer": rule.reviewer,
            "verified": rule.verified,
            "require_exclusion": list(rule.require_exclusion),
            "ignore_negation": rule.ignore_negation,
        }
        for rule in all_rules()
    ]
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def rule_ids(rules: Iterable[Rule]) -> List[str]:
    """Return the ids of ``rules`` (small helper for tests and linting)."""
    return [rule.id for rule in rules]

"""
"Here's what I understood" - and the patient's chance to correct it.

Both front doors now produce the same canonical entities, which means the tool
can show exactly what it extracted *before* the tier is presented, and let the
person fix it. That matters more than it sounds: the extractor works from a
phrase list, so "my chest feels tight" may not become "chest pain" on its own,
and a patient who sees that can add it, instead of silently getting a lower tier.

Everything here is pure: parsing, correcting, and describing. The UI decides how
to render it, and escapes user text on the way into HTML.
"""

import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Optional

from medical_entity_extractor import validate_extracted_entities
from text_normalisation import normalise, tidy

__all__ = [
    "parse_terms",
    "correct_entities",
    "understanding_summary",
    "entity_signature",
    "paediatric_vitals_warning",
    "PEDIATRIC_VITALS_WARNING",
]

#: Shown whenever a child's vitals are entered. The thresholds in
#: ``clinical_risk_assessment`` are adult values, so a child can be flagged for a
#: reading that is normal for their age (and, more dangerously, a reading that is
#: abnormal for a child may not be flagged at all).
PEDIATRIC_VITALS_WARNING = (
    "Vital-sign thresholds in this tool are ADULT ranges only. This person is under 18, "
    "so a measured temperature, heart rate, breathing or blood pressure may be normal for "
    "their age yet still be flagged here, and a value that is abnormal for a child may not "
    "be flagged at all. Ask a clinician to interpret these numbers."
)

PEDIATRIC_AGE = 18

_SEPARATORS = re.compile(r"[,;\n\r]+")


def parse_terms(text: Optional[str]) -> List[str]:
    """
    Split free text back into a list of findings.

    Commas, semicolons and newlines separate terms; each term is normalised
    ("Chest  Pain" -> "chest pain") and blanks/duplicates are dropped.
    """
    if not text:
        return []
    terms: List[str] = []
    seen = set()
    for chunk in _SEPARATORS.split(text):
        term = normalise(chunk)
        if term and term not in seen:
            seen.add(term)
            terms.append(term)
    return terms


def correct_entities(entities: Dict[str, Any],
                     *,
                     findings: Optional[str] = None,
                     denials: Optional[str] = None,
                     timeline: Optional[str] = None,
                     age: Optional[int] = None) -> Dict[str, Any]:
    """
    Apply the patient's corrections to canonical entities.

    ``None`` means "the patient did not change this field"; an empty string means
    "the patient removed everything", which is honoured. The result is validated
    with the same contract the engines use, so a correction can never put a
    malformed payload in front of the rules.

    Args:
        entities: Entities to correct (not modified).
        findings: Replacement for ``symptoms_found``, comma/semicolon separated.
        denials: Replacement for ``negated_symptoms``, comma/semicolon separated.
        timeline: Replacement for ``timeline_onset``.
        age: Replacement age in years.

    Returns:
        A new, validated entity dict.
    """
    # The original wording is carried through untouched: corrections replace what
    # the *rules* see, they never rewrite what the patient said. handoff.py shows
    # both, and the rules never match against raw_narrative.
    corrected = dict(entities or {})
    corrected.setdefault("raw_narrative", "")

    if findings is not None:
        corrected["symptoms_found"] = parse_terms(findings)
        # The chief complaint feeds the same matchers as symptoms_found, so a
        # stale one would keep matching a finding the patient just removed
        # (e.g. correcting "chest pain" away but still routing EMERGENCY).
        corrected["chief_complaint"] = ", ".join(corrected["symptoms_found"])
    if denials is not None:
        corrected["negated_symptoms"] = parse_terms(denials)
    if timeline is not None:
        corrected["timeline_onset"] = tidy(timeline)
    if age is not None:
        corrected["age"] = int(age)

    # A symptom the patient both reports and denies stays reported: never let a
    # correction silently drop a finding.
    reported = set(corrected.get("symptoms_found") or [])
    corrected["negated_symptoms"] = [
        term for term in (corrected.get("negated_symptoms") or [])
        if term not in reported
    ]

    return validate_extracted_entities(corrected)


def paediatric_vitals_warning(age: Optional[int],
                             vitals: Optional[Dict[str, Any]] = None
                             ) -> Optional[str]:
    """
    Return the adult-ranges warning when a child's vitals are in play.

    Conditions: age is known and under 18, and at least one vital was measured.
    Without a measured value there is nothing to misread, so no warning.
    """
    if age is None or age >= PEDIATRIC_AGE:
        return None
    measured = [
        value for value in (vitals or {}).values()
        if value is not None and str(value).strip() != ""
    ]
    return PEDIATRIC_VITALS_WARNING if measured else None


def understanding_summary(entities: Dict[str, Any],
                          vitals: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Describe what the tool understood, for display.

    Returns a dict with ``findings``, ``denials``, ``timeline``, ``age``,
    ``sex``, ``conditions``, ``raw_narrative``, ``measured_vitals``,
    ``unmeasured_vitals`` and ``warning`` - already tidied for reading, but not
    escaped (the UI escapes on render).
    """
    vitals = vitals or {}
    measured = {
        key: value for key, value in vitals.items()
        if value is not None and str(value).strip() != ""
    }
    labels = {
        "temperature": "temperature",
        "heart_rate": "heart rate",
        "spo2": "SpO2",
        "blood_pressure": "systolic blood pressure",
    }
    unmeasured = [label for key, label in labels.items() if key not in measured]

    return {
        "raw_narrative": tidy(entities.get("raw_narrative", "")),
        "warning": paediatric_vitals_warning(entities.get("age"), measured),
        "findings": [tidy(term) for term in entities.get("symptoms_found") or []],
        "denials": [tidy(term) for term in entities.get("negated_symptoms") or []],
        "timeline": tidy(entities.get("timeline_onset", "")),
        "age": entities.get("age"),
        "sex": entities.get("sex"),
        "conditions": [tidy(c) for c in entities.get("risk_factors") or []],
        "measured_vitals": measured,
        "unmeasured_vitals": unmeasured,
    }


def entity_signature(entities: Dict[str, Any],
                     vitals: Optional[Dict[str, Any]] = None) -> str:
    """
    Stable hash of the inputs, used to detect "the user changed the inputs".

    The UI keeps the editable understanding box prefilled with the latest
    extraction, but must not overwrite what the patient typed unless the inputs
    underneath actually changed.
    """
    payload = json.dumps(
        {"entities": entities or {}, "vitals": vitals or {}},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def format_findings(values: Iterable[str]) -> str:
    """Join findings for an editable text box: "a, b, c"."""
    return ", ".join(tidy(value) for value in values or [] if tidy(value))

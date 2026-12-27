"""
The shared engine entry point: one Assessment for every front door.

Before this module the two front doors of the UI were two different programs:

* the free-text box ran entity extraction -> risk assessment -> triage routing;
* the checklist ran ``assess_checklist_symptoms``, a second, independent scorer
  with its own thresholds, its own red-flag list and its own severity formula.

The two disagreed. The retired scorer sent a bare "Seizure" or "Severe abdominal
pain" selection to HOME CARE (those labels live outside the emergency group its
``crit_symptoms`` set was intersected with), while the same words typed into the
free-text box escalated. ``build_assessment`` gives both doors the same
pipeline: canonical entities in, one frozen :class:`Assessment` out.

The numeric ``score`` is an ordinal severity indicator for the UI only. It is
*not* a validated clinical score, and it never decides the tier - the tier comes
from the rule tables in ``rules.py``.
"""

import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from medtriage.engine.risk import ClinicalRiskAssessmentEngine, validate_vitals
from medtriage.engine.router import ClinicalTriageRouter, tier_rank
from medtriage.engine.extractor import validate_extracted_entities
from medtriage.engine.rules import ruleset_version

#: Shown on every result and on every export. This tool is not a medical device
#: and no rule in it has been reviewed by a clinician.
DISCLAIMER = "Not a medical device - clinical rules are unreviewed - not medical advice"

#: Numeric weight per tier, so an EMERGENCY result never shows a low score.
#: Ordinal only: the numbers are not clinically validated and are not a risk
#: percentage.
TIER_SCORE = {
    "HOME-CARE": 0,
    "NON-URGENT": 5,
    "UNDETERMINED": 10,
    "URGENT": 20,
    "EMERGENCY": 40,
}

#: How many of the four vitals this tool can score.
KNOWN_VITALS = ("temperature", "heart_rate", "spo2", "systolic_bp")

_DURATION = re.compile(r"(\d+)\s*(day|week|month)", re.IGNORECASE)
_DURATION_UNIT_DAYS = {"day": 1, "week": 7, "month": 30}


@dataclass(frozen=True)
class Assessment:
    """
    The single result object both front doors produce.

    Frozen on purpose: a caller must not be able to adjust a tier after the
    rules ran (and after the disclaimer and ruleset hash were attached to it).
    """

    tier: str
    score: int
    reasons: Tuple[str, ...]
    red_flags: Tuple[str, ...]
    missing_data: Tuple[str, ...]
    worst_case: Tuple[str, ...]
    ruleset_version: str
    disclaimer: str = DISCLAIMER

    #: Which of the four vitals were not measured. Kept separate from
    #: ``missing_data`` because "we never measured it" is different from "the
    #: clinician will want it".
    unmeasured_vitals: Tuple[str, ...] = ()

    #: Free-text readings this tool refused to score ("HR 400"), and a
    #: temperature given without a unit. Shown verbatim to the patient: a value
    #: that was read but not scored must never disappear.
    vitals_warnings: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        """Return a plain dict (tuples become lists) for JSON/export."""
        data = asdict(self)
        for key, value in data.items():
            if isinstance(value, tuple):
                data[key] = list(value)
        return data

    def to_json(self) -> str:
        """Return the assessment as a JSON string."""
        return json.dumps(self.to_dict(), indent=2)

    @property
    def rank(self) -> int:
        """Order of this tier (higher is more urgent)."""
        return tier_rank(self.tier)


def _duration_days(timeline: str) -> int:
    """Read a day count out of a timeline phrase like "3 days" or "2 weeks"."""
    match = _DURATION.search(timeline or "")
    if not match:
        return 0
    value, unit = int(match.group(1)), match.group(2).lower()
    return value * _DURATION_UNIT_DAYS[unit]


def _systolic(vitals: Dict[str, Any]) -> Optional[float]:
    """Return the systolic reading as a number, or None when not measured."""
    value = vitals.get("blood_pressure")
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, str) and "/" in value:
        value = value.split("/")[0]
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"blood_pressure {value!r} is not a number; pass a systolic reading such as 120"
        )


def _vital_score(vitals: Dict[str, Any]) -> Tuple[float, List[str]]:
    """
    Vital-sign contribution to the severity score.

    Ported unchanged from the retired checklist scorer so the number the UI has
    always shown keeps the same meaning. A value that was not measured adds
    nothing: an absent reading is not a normal reading.
    """
    score = 0.0
    notes: List[str] = []

    temperature = vitals.get("temperature")
    if temperature is not None and temperature > 99:
        score += min(temperature - 97, 15)
        notes.append(f"temperature {temperature:g}\u00b0F")

    systolic = _systolic(vitals)
    if systolic is not None and (systolic > 140 or systolic < 90):
        score += max(0.0, min((160 - systolic) / 3, 10))
        notes.append(f"systolic blood pressure {systolic:g} mmHg")

    heart_rate = vitals.get("heart_rate")
    if heart_rate is not None and (heart_rate > 100 or heart_rate < 60):
        score += max(0.0, min((heart_rate - 70) / 3, 10))
        notes.append(f"heart rate {heart_rate:g} bpm")

    spo2 = vitals.get("spo2")
    if spo2 is not None and spo2 < 95:
        score += max(0.0, min((100 - spo2) * 2, 10))
        notes.append(f"SpO2 {spo2:g}%")

    return score, notes


def _reasons(entities: Dict[str, Any], vitals: Dict[str, Any],
             decision: Dict[str, Any], red_flags: Sequence[str]) -> Tuple[str, ...]:
    """Build the plain-language "why this tier" list."""
    reasons: List[str] = []

    if decision.get("clinical_justification"):
        reasons.append(decision["clinical_justification"])

    for flag in red_flags:
        reasons.append(f"Red flag: {flag}")

    for symptom in entities.get("symptoms_found", []):
        reasons.append(f"Reported: {symptom}")

    for symptom in entities.get("negated_symptoms", []):
        reasons.append(f"Denied: {symptom}")

    for symptom in entities.get("historical_symptoms", []):
        reasons.append(f"Past history, not a current finding: {symptom}")

    for symptom in entities.get("hypothetical_symptoms", []):
        reasons.append(f"Asked about, not reported as happening: {symptom}")

    for condition in entities.get("risk_factors", []):
        reasons.append(f"Recorded pre-existing condition: {condition}")

    days = _duration_days(entities.get("timeline_onset", ""))
    if days:
        reasons.append(f"Symptoms for {days} day{'s' if days != 1 else ''}")

    _, vital_notes = _vital_score(vitals)
    for note in vital_notes:
        reasons.append(f"Measured {note}")

    return tuple(reasons)


def build_assessment(entities: Dict[str, Any],
                     vitals: Optional[Dict[str, Any]] = None,
                     vitals_warnings: Sequence[str] = ()) -> Assessment:
    """
    Run the shared engine over canonical entities and measured vitals.

    Args:
        entities: Dict shaped like ``MedicalEntity.to_dict()``. Both front doors
            (free text and checklist) produce this shape.
        vitals: Measured vitals from ``build_vitals`` (omit what was not
            measured). Values are validated here, so an implausible reading
            raises instead of being scored.
        vitals_warnings: Notes from free-text parsing (``extract_vitals``) about
            readings that were refused or left unitless. Carried through to the
            patient and the handoff; never a reason to stop.

    Returns:
        A frozen :class:`Assessment`.

    Raises:
        TypeError: If entities or vitals are malformed.
        ValueError: If a vital sign is physiologically implausible.
    """
    entities = validate_extracted_entities(entities)
    vitals = {key: value for key, value in (vitals or {}).items()
              if value is not None and str(value).strip() != ""}

    # ``blood_pressure`` is stored as a string ("145" or "145/90") because the
    # engines carry it through text; validation needs the number.
    systolic = _systolic(vitals)
    validate_vitals(
        vitals.get("temperature"),
        vitals.get("heart_rate"),
        vitals.get("spo2"),
        systolic,
    )

    assessment = ClinicalRiskAssessmentEngine().assess(entities, vitals)
    risk = assessment.to_dict()
    decision = ClinicalTriageRouter().route(entities, risk, vitals).to_dict()

    red_flags = tuple(risk.get("red_flags_present", ()))
    missing = list(risk.get("critical_missing_data_points", ()))
    worst_case = tuple(risk.get("worst_case_scenarios_to_exclude", ()))

    warnings = tuple(dict.fromkeys(str(w) for w in vitals_warnings if str(w).strip()))

    # A question is not silence: say what is missing instead of implying nothing
    # is wrong. Hypothetical mentions never score, so the clinician needs to know
    # they were asked about.
    if entities.get("hypothetical_question") and not entities.get("symptoms_found"):
        missing.append(
            "the message was a question, not a description of symptoms - "
            "confirm what is actually happening right now"
        )
    for symptom in entities.get("hypothetical_symptoms", []):
        missing.append(f"asked about {symptom} - not confirmed as happening")

    measured = {
        "temperature": vitals.get("temperature"),
        "heart_rate": vitals.get("heart_rate"),
        "spo2": vitals.get("spo2"),
        "systolic_bp": systolic,
    }
    unmeasured = tuple(name for name, value in measured.items() if value is None)
    # Human labels only: this list is printed on the handoff card, where
    # "- heart_rate not measured" is the engine talking to itself.
    vital_labels = {
        "temperature": "Temperature",
        "heart_rate": "Heart rate",
        "spo2": "SpO2",
        "systolic_bp": "Systolic BP",
    }
    for name in unmeasured:
        missing.append(f"{vital_labels.get(name, name)} not measured")

    score, _ = _vital_score(vitals)
    score += len(red_flags) * 8
    score += TIER_SCORE.get(decision["care_tier"], 0)
    score += min(_duration_days(entities.get("timeline_onset", "")), 14)
    score = max(0, min(int(score), 100))

    has_input = bool(
        entities.get("symptoms_found")
        or entities.get("negated_symptoms")
        or entities.get("chief_complaint")
        or entities.get("timeline_onset")
        or vitals
    )
    if not has_input:
        return Assessment(
            tier="UNDETERMINED",
            score=0,
            reasons=(),
            red_flags=(),
            missing_data=tuple(missing),
            worst_case=(),
            ruleset_version=ruleset_version(),
            unmeasured_vitals=unmeasured,
            vitals_warnings=warnings,
        )

    return Assessment(
        tier=decision["care_tier"],
        score=score,
        reasons=_reasons(entities, vitals, decision, red_flags),
        red_flags=red_flags,
        missing_data=tuple(dict.fromkeys(missing)),
        worst_case=worst_case,
        ruleset_version=ruleset_version(),
        unmeasured_vitals=unmeasured,
        vitals_warnings=warnings,
    )


def assess_narrative(narrative: str,
                     vitals: Optional[Dict[str, Any]] = None) -> Assessment:
    """
    Convenience: free text in, :class:`Assessment` out.

    Vital signs typed into the narrative ("bp is 180 over 110", "o2 sat 88") are
    read with ``extract_vitals`` and merged in, so a number the patient wrote is
    never ignored just because it arrived as text. Explicitly passed ``vitals``
    win over the narrative, because those came from a labelled field.

    Args:
        narrative: Raw patient text.
        vitals: Vitals measured elsewhere (checklist); optional.

    Returns:
        A frozen :class:`Assessment` with ``vitals_warnings`` carrying anything
        that could not be scored.
    """
    from medtriage.engine.extractor import extract_medical_entities, extract_vitals

    read = extract_vitals(narrative)
    merged: Dict[str, Any] = dict(read.values)
    merged.update({key: value for key, value in (vitals or {}).items()
                   if value is not None and str(value).strip() != ""})

    return build_assessment(
        extract_medical_entities(narrative),
        merged,
        vitals_warnings=read.warnings,
    )

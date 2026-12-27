"""
The copyable "what to tell the clinician" card.

A patient who has just been told "URGENT - be seen today" has to retell their
story to a receptionist, a triage nurse and a doctor, usually within the hour,
usually from memory. This module renders what the tool actually understood as
plain text that can be copied into a message or printed: findings, explicit
denials, measured vitals, what was *not* measured (so the clinician knows to
check it), the tier with its reasons, and the ruleset hash that produced it.

The output is plain text on purpose - it is meant for `st.code`, a text file or a
chat message, never for HTML. Anything rendered into HTML in the UI goes through
``escape_html`` at the call site.
"""

from typing import Any, Dict, Iterable, List, Optional

from medtriage.engine.assessment import Assessment
from medtriage.engine.text_normalisation import tidy
from medtriage.intake.understanding import (
    VITAL_DISPLAY,
    absence_phrases,
    format_vital,
    paediatric_vitals_warning,
    subject_label,
)

__all__ = ["build_handoff", "HANDOFF_HEADER"]

HANDOFF_HEADER = "WHAT TO TELL THE CLINICIAN"

#: Vitals this tool can score, with the unit shown to the clinician. The table
#: lives in ``understanding`` so the form and the card cannot disagree about how a
#: reading is written ("Heart rate 118 bpm", never "heart_rate 118").


def _format_vital(vitals: Dict[str, Any], key: str, suffix: str) -> str:
    value = vitals.get(key)
    if value is None or str(value).strip() == "":
        return "not measured"
    return format_vital(value, suffix)


def _items(values: Optional[Iterable[str]], empty: str) -> str:
    cleaned: List[str] = [tidy(value) for value in (values or []) if tidy(value)]
    return ", ".join(cleaned) if cleaned else empty


def build_handoff(entities: Dict[str, Any],
                  vitals: Optional[Dict[str, Any]],
                  assessment: Assessment,
                  corrected: bool = False,
                  include_tier: bool = True) -> str:
    """
    Render the clinician handoff card.

    The card shows two different things on purpose: the **original words** the
    patient gave (``entities["raw_narrative"]``, which corrections never touch)
    and the **corrected findings** that the rules actually scored. A clinician
    needs to know that the patient read the extraction back and changed it.

    Args:
        entities: Canonical entities (after any patient correction).
        vitals: Measured vitals; unmeasured values must be absent, not None.
        assessment: The final :class:`assessment.Assessment`.
        corrected: True when the patient edited the extracted findings.
        include_tier: False in the patient-facing intake mode, where no dynamic
            tier, score or "safe to wait" wording may be shown. The findings,
            denials, history, vitals and missing-data list still render, because
            those are what a clinician needs.

    Returns:
        Plain text, ready to copy or download. Never HTML: the UI renders it in
        ``st.code`` and downloads it as ``.txt``.
    """
    vitals = vitals or {}
    lines: List[str] = []
    rule = "=" * 54

    lines.append(rule)
    lines.append(HANDOFF_HEADER)
    lines.append(rule)

    # Who this is about. A third party changes nothing about the tier, but the
    # clinician must not read the card as if the patient described themselves.
    lines.append("SUBJECT: " + subject_label(entities))

    age = entities.get("age")
    sex = entities.get("sex")
    if age is not None or sex:
        who = []
        if age is not None:
            who.append(f"{age} years old")
        if sex:
            who.append(str(sex))
        lines.append("WHO: " + ", ".join(who))

    # Original wording first: it is the one thing a correction cannot change.
    raw_narrative = tidy(entities.get("raw_narrative", ""))
    if raw_narrative:
        lines.append("")
        lines.append("ORIGINAL WORDS (as given, before any correction)")
        for chunk in raw_narrative.splitlines() or [raw_narrative]:
            lines.append("  " + chunk)
        if corrected:
            lines.append("  (I edited the findings below after reading them back.)")

    lines.append("")
    lines.append("WHAT I REPORTED (extracted by this tool, then checked by me)")
    lines.append("  Findings: " + _items(entities.get("symptoms_found"), "none recorded"))
    # "he is not breathing" is a finding in the patient's words, but the phrase
    # list has nothing to extract from it, so the card would otherwise say
    # "none recorded". Quoted verbatim and labelled, so it is not read as a
    # diagnosis this tool made: the absence rules still decide the tier.
    absent = absence_phrases(raw_narrative)
    if absent:
        lines.append(
            "  In the patient's own words (verbatim, not interpreted): "
            + "; ".join(f'"{phrase}"' for phrase in absent)
        )
    lines.append("  Denied:   " + _items(entities.get("negated_symptoms"), "none recorded"))
    history = _items(entities.get("historical_symptoms"), "")
    if history:
        lines.append("  Past / historical (not scored as current): " + history)
    hypothetical = _items(entities.get("hypothetical_symptoms"), "")
    if hypothetical:
        lines.append("  Only asked about, not reported as happening: " + hypothetical)
    tags = {
        tidy(finding): ", ".join(values)
        for finding, values in (entities.get("context_tags") or {}).items()
        if values
    }
    if tags:
        lines.append("  Context tags: " + "; ".join(
            f"{finding} = {values}" for finding, values in sorted(tags.items())
        ))
    timeline = tidy(entities.get("timeline_onset", ""))
    lines.append("  Timeline: " + (timeline or "not stated"))
    factors = _items(entities.get("aggravating_or_alleviating_factors"), "")
    if factors:
        lines.append("  Worse/better with: " + factors)
    conditions = _items(entities.get("risk_factors"), "")
    if conditions:
        lines.append("  Existing conditions: " + conditions)

    lines.append("")
    lines.append("MEASURED VITALS (blank means not measured, not normal)")
    for key, label, suffix in VITAL_DISPLAY:
        lines.append(f"  {label}: {_format_vital(vitals, key, suffix)}")

    for warning in getattr(assessment, "vitals_warnings", ()) or ():
        lines.append("  NOTE: " + warning)

    paediatric_warning = paediatric_vitals_warning(entities.get("age"), vitals)
    if paediatric_warning:
        lines.append("")
        lines.append("WARNING - ADULT VITAL RANGES ONLY")
        lines.append("  " + paediatric_warning)

    if include_tier:
        lines.append("")
        lines.append(f"THIS TOOL'S TIER: {assessment.tier}")
        lines.append(
            f"  Ordinal severity indicator: {assessment.score}/100 (not a validated score)"
        )
        for flag in assessment.red_flags:
            lines.append(f"  Red flag: {flag}")
    for reason in assessment.reasons:
        if reason.startswith("Red flag:"):
            continue
        if not include_tier and ("red flag" in reason.lower()
                                 or "care tier" in reason.lower()):
            # In the patient-facing mode a red-flag reason names a diagnosis
            # ("Chest pain/pressure (ACS/MI risk)"), and a tier explanation names
            # a tier this mode does not show. The finding and the patient's own
            # words are still on the card; the label is not.
            continue
        lines.append(f"  Reason: {reason}")

    lines.append("")
    lines.append("WHAT THEY WILL WANT TO CHECK / MEASURE")
    if assessment.missing_data:
        for item in assessment.missing_data:
            lines.append(f"  - {item}")
    else:
        lines.append("  - Nothing recorded as missing.")

    if assessment.worst_case:
        lines.append("")
        lines.append("WHAT A CLINICIAN WOULD WANT TO EXCLUDE")
        for scenario in assessment.worst_case:
            lines.append(f"  - {scenario}")

    lines.append("")
    lines.append(rule)
    lines.append(assessment.disclaimer)
    lines.append(f"Ruleset version: {assessment.ruleset_version}")
    lines.append("All rules are unreviewed; this is a structured summary, not a diagnosis.")
    lines.append(rule)

    return "\n".join(lines)


def handoff_to_text(handoff: str) -> str:
    """Return the handoff unchanged (helper kept for symmetry with .txt export)."""
    return handoff

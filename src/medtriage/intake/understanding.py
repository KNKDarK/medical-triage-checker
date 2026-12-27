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

from medtriage.engine.extractor import validate_extracted_entities
from medtriage.engine.rules import all_rules
from medtriage.engine.text_normalisation import normalise, tidy

__all__ = [
    "parse_terms",
    "correct_entities",
    "understanding_summary",
    "entity_signature",
    "paediatric_vitals_warning",
    "PEDIATRIC_VITALS_WARNING",
    "subject_label",
    "for_person",
    "QUESTION_PROMPT",
    "VITAL_DISPLAY",
    "format_vital",
    "absence_phrases",
    "extreme_reading_warnings",
    "EXTREME_READING_NOTE",
]

#: How each measurable vital is written for a human: ``(vitals key, label, unit
#: suffix)``. The suffix carries its own leading space where the unit is a word
#: ("118 bpm", "88 mmHg") and none where it is a symbol ("93%", "101.4 °F").
#: Everything patient-facing reads from this table, so a card cannot say
#: "heart_rate 118" while the form above it says "Heart rate: 118 bpm".
VITAL_DISPLAY = (
    ("temperature", "Temperature", " \u00b0F"),
    ("heart_rate", "Heart rate", " bpm"),
    ("spo2", "SpO2", "%"),
    ("blood_pressure", "Systolic BP", " mmHg"),
)

#: Said after an extreme-reading warning, so it cannot be read as a diagnosis.
EXTREME_READING_NOTE = "This is a typing check, not a diagnosis."

#: Rules whose patterns describe an *absence* of a normal function ("not
#: breathing", "no pulse"). The tier those rules produce is the engine's business;
#: the intake screen only quotes the patient's own words back to them.
ABSENCE_RULE_PREFIX = "risk.absence."

#: (key, label, unit, below, above, above_is_inclusive) for readings worth a
#: second look before anyone acts on them. Deliberately loose and deliberately
#: unverified: these are typing/device checks, not clinical thresholds, which is
#: why the message says so. A high threshold is exclusive unless noted, so a
#: textbook "140/90" does not produce a warning on every second patient.
_EXTREME_READINGS = (
    ("temperature", "Temperature", " \u00b0F", 95.0, 104.0, True),
    ("heart_rate", "Heart rate", " bpm", 45.0, 140.0, False),
    ("spo2", "SpO2", "%", 90.0, None, False),
    ("blood_pressure", "Systolic BP", " mmHg", 90.0, 180.0, False),
)


def format_vital(value: Any, suffix: str) -> str:
    """Write one reading the way a person writes it: ``98%``, ``101.4 °F``."""
    return f"{value}{suffix}"


def absence_phrases(narrative: Optional[str]) -> List[str]:
    """
    Quote the patient's own words for an absent function.

    "he is not breathing" is a finding in the patient's words, but the phrase list
    has nothing to turn it into, so the card used to show
    ``Findings: none recorded`` for it. The tier is still the engine's decision
    (the absence rules are untouched); this only surfaces the wording verbatim so
    neither the patient nor the clinician sees an empty card.
    """
    text = str(narrative or "")
    if not text:
        return []
    phrases: List[str] = []
    seen = set()
    for rule in all_rules():
        if not rule.id.startswith(ABSENCE_RULE_PREFIX):
            continue
        for pattern in rule.patterns:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                phrase = " ".join(match.group(0).split())
                if phrase and phrase.lower() not in seen:
                    seen.add(phrase.lower())
                    phrases.append(phrase)
    return phrases


def extreme_reading_warnings(vitals: Optional[Dict[str, Any]]) -> List[str]:
    """
    Flag readings that are unusual enough to double-check before acting on them.

    This is an input-sanity check, not a clinical decision: it never changes a
    tier and it says nothing about urgency beyond the static reminder to call
    112/108 if the number really is what was typed. It exists because the intake
    screen has no tier to fall back on - a typed SpO2 of 60 with no comment at all
    reads as if the form did not notice.
    """
    vitals = vitals or {}
    warnings: List[str] = []
    for key, label, suffix, below, above, above_inclusive in _EXTREME_READINGS:
        raw = vitals.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            value = float(str(raw).split("/")[0])
        except (TypeError, ValueError):
            continue
        too_high = above is not None and (
            value >= above if above_inclusive else value > above
        )
        if below is not None and value < below:
            warnings.append(
                f"{label} {format_vital(raw, suffix)} is an unusual reading to type. "
                f"Double-check the device, the number and the unit - and if it really "
                f"is {format_vital(raw, suffix)}, call 112 or 108 now. "
                + EXTREME_READING_NOTE
            )
        elif too_high:
            warnings.append(
                f"{label} {format_vital(raw, suffix)} is an unusual reading to type. "
                f"Double-check the device, the number and the unit - and if it really "
                f"is {format_vital(raw, suffix)}, call 112 or 108 now. "
                + EXTREME_READING_NOTE
            )
    return warnings

#: Wording used when the narrative describes someone else. The tier is the same
#: either way; only who the advice talks to changes.
SUBJECT_OTHER = "the person you're describing"
SUBJECT_PATIENT = "you"

#: Asked whenever the message was a question about a possibility.
QUESTION_PROMPT = (
    "You asked a question rather than describing symptoms. Are you (or the person "
    "you're describing) having any of these right now? If so, answer for what is "
    "happening now - and if this feels like an emergency, call 112 or 108."
)

_SECOND_PERSON = (
    (re.compile(r"\byourself\b", re.IGNORECASE), "themselves"),
    (re.compile(r"\byour\b", re.IGNORECASE), "their"),
    (re.compile(r"\byou['\u2019]re\b", re.IGNORECASE), "they're"),
    (re.compile(r"\byou\b", re.IGNORECASE), "they"),
)


def subject_label(entities: Dict[str, Any]) -> str:
    """Return "you" or "the person you're describing" for this narrative."""
    return SUBJECT_OTHER if (entities or {}).get("experiencer") == "other" else SUBJECT_PATIENT


def for_person(text: str, entities: Dict[str, Any]) -> str:
    """
    Rewrite second-person advice for a third-party narrative.

    "Call 911 if you have chest pain" becomes "Call 911 if they have chest pain"
    when the narrative is about someone else, so a daughter is not told to lie
    down herself. The tier and the advice itself are untouched.
    """
    if not text or subject_label(entities) == SUBJECT_PATIENT:
        return text
    rewritten = text
    for pattern, replacement in _SECOND_PERSON:
        def _fix(match, replacement=replacement):
            word = match.group(0)
            fixed = replacement
            return fixed.capitalize() if word[:1].isupper() else fixed
        rewritten = pattern.sub(_fix, rewritten)
    return rewritten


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
                          vitals: Optional[Dict[str, Any]] = None,
                          vitals_warnings: Iterable[str] = ()) -> Dict[str, Any]:
    """
    Describe what the tool understood, for display.

    Returns a dict with ``findings``, ``denials``, ``history``, ``hypothetical``,
    ``timeline``, ``age``, ``sex``, ``conditions``, ``raw_narrative``,
    ``measured_vitals``, ``unmeasured_vitals``, ``vitals_warnings``, ``subject``,
    ``experiencer``, ``context_tags``, ``question_prompt`` and ``warning`` -
    already tidied for reading, but not escaped (the UI escapes on render).
    """
    vitals = vitals or {}
    measured = {
        key: value for key, value in vitals.items()
        if value is not None and str(value).strip() != ""
    }
    # Label + unit, never the engine's key: "heart_rate 118" is not a sentence.
    displayed = {
        label: format_vital(measured[key], suffix)
        for key, label, suffix in VITAL_DISPLAY
        if key in measured
    }
    unmeasured = [label for key, label, _ in VITAL_DISPLAY if key not in measured]

    tags = {
        tidy(finding): list(values)
        for finding, values in (entities.get("context_tags") or {}).items()
        if values
    }
    experiencer = entities.get("experiencer") or "patient"

    return {
        "raw_narrative": tidy(entities.get("raw_narrative", "")),
        "warning": paediatric_vitals_warning(entities.get("age"), measured),
        "vitals_warnings": [tidy(str(warning)) for warning in vitals_warnings or []],
        "findings": [tidy(term) for term in entities.get("symptoms_found") or []],
        "denials": [tidy(term) for term in entities.get("negated_symptoms") or []],
        "history": [tidy(term) for term in entities.get("historical_symptoms") or []],
        "hypothetical": [tidy(term) for term in entities.get("hypothetical_symptoms") or []],
        "subject": subject_label(entities),
        "experiencer": experiencer,
        "context_tags": tags,
        "question_prompt": (QUESTION_PROMPT
                            if entities.get("hypothetical_question") else ""),
        "timeline": tidy(entities.get("timeline_onset", "")),
        "age": entities.get("age"),
        "sex": entities.get("sex"),
        "conditions": [tidy(c) for c in entities.get("risk_factors") or []],
        "measured_vitals": displayed,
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

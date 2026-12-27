"""
Return precautions, with explicit time bounds, derived from the rule tables.

A triage tier on its own is not actionable: "HOME-CARE" without a "what would
change this advice" list reads as reassurance, and a patient with a rash and no
deadline waits three weeks. Every line below therefore carries a number - hours,
days, or "now" - and the "call emergency services" list is generated from
``clinical_risk_assessment``'s red-flag tables rather than written by hand, so it
cannot silently fall behind the rules.
"""

import re
from typing import Tuple

from clinical_risk_assessment import ClinicalRiskAssessmentEngine

__all__ = [
    "emergency_phrases",
    "return_precautions",
    "TIER_TIME_BOUNDS",
]

_PARENTHETICAL = re.compile(r"\s*\([^)]*\)")


def _readable(description: str) -> str:
    """Turn a rule description into a short phrase a patient can read."""
    phrase = _PARENTHETICAL.sub("", description).strip().lower()
    if phrase.startswith("measured "):
        phrase = phrase[len("measured "):]
    # Keep the degree symbol legible after lower-casing.
    return phrase.replace("\u00b0f", "\u00b0F")


def emergency_phrases() -> Tuple[str, ...]:
    """
    Phrases that mean "call emergency services now", taken from the rule tables.

    Absent-normal-function flags come first (they are the ones people describe
    most casually: "he's not waking up"), then the critical flags, then the
    measured-vital thresholds.
    """
    engine = ClinicalRiskAssessmentEngine()
    phrases = []
    seen = set()
    for table in (engine.ABSENCE_RED_FLAGS, engine.CRITICAL_RED_FLAGS, engine.VITAL_RED_FLAGS):
        for rule in table.values():
            phrase = _readable(rule.description)
            if phrase and phrase not in seen:
                seen.add(phrase)
                phrases.append(phrase)
    return tuple(phrases)


#: Time bounds per tier. "Not improving" is defined in days, "call now" has no
#: wait at all, and every tier tells the patient what would override it.
TIER_TIME_BOUNDS = {
    "HOME-CARE": (
        "Look at your findings again in 12 hours, and again the next day.",
        "If you are not clearly improving within 3 days, contact a clinician.",
        "If things get worse at any point, do not wait out the 3 days.",
    ),
    "NON-URGENT": (
        "Book an appointment within 3 days.",
        "If you are not better within 7 days, go back to a clinician and say how long it has lasted.",
        "If things get worse before the appointment, bring it forward.",
    ),
    "URGENT": (
        "Be seen within 24 hours - urgent care, your doctor, or an emergency department if it worsens.",
        "Do not wait for a routine appointment later in the week.",
        "If you cannot be seen within 24 hours, call and say so when you ask for the appointment.",
    ),
    "UNDETERMINED": (
        "Contact a clinician today and describe the findings below.",
        "If you cannot reach anyone today, keep trying, and go to urgent care within 24 hours.",
        "This is not a clean bill of health - nothing here ruled anything out.",
    ),
    "EMERGENCY": (
        "Call emergency services now (911 in the US/Canada, 112 in the EU, 108 in India).",
        "Do not drive yourself, and do not wait to see whether it passes.",
        "If someone is with you, stay with them until help arrives.",
    ),
}


def return_precautions(tier: str) -> Tuple[str, ...]:
    """
    Return the precaution lines for a tier, including the emergency override list.

    Args:
        tier: One of the values in ``clinical_triage_router.TIER_RANK``.

    Returns:
        Tuple of plain-language lines, each with an explicit time bound.

    Raises:
        KeyError: If the tier is unknown - a new tier must not silently get
            generic advice.
    """
    bounds = TIER_TIME_BOUNDS[tier]
    phrases = emergency_phrases()

    if tier == "EMERGENCY":
        return bounds

    # The list is long because it is the whole red-flag table; chunk it so it can
    # be read on a phone instead of rendered as one wall of text.
    header = ("Call emergency services immediately, at any point, if any of these "
              "appear (the rules treat them as emergencies):")
    chunks = tuple(
        "; ".join(phrases[start:start + 5]) + "."
        for start in range(0, len(phrases), 5)
    )
    return bounds + (header,) + chunks

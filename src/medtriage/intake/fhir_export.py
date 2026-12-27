"""
A draft FHIR R4 document that is shaped like an NRCeS ABDM ``OPConsultRecord``.

**What this is.** A JSON bundle (Composition + Patient + Observations +
Conditions) generated from the same canonical entities the engine scores, so a
clinician or an integrator can see the shape an OPConsultRecord would take.

**What this is not.**

* Not ABDM-certified, not NRCeS-validated, not submitted to any registry.
* Not clinically reviewed: the conditions come from a phrase list and the
  observations are the raw readings, with no interpretation.
* Not a code-mapped document. Where a real OPConsultRecord carries a SNOMED CT or
  LOINC code, this draft carries a *text-only* CodeableConcept, because inventing
  a code is worse than omitting one. Filling those in is a review task, not a
  formatting task.

**No PHI by construction.** The Patient resource is a placeholder: no name, no
identifier, no address, no date of birth. Free-text narrative is not exported at
all - only the structured findings the patient already saw and confirmed, plus a
chief complaint *only* when the extractor produced a short phrase rather than a
paragraph (``MAX_CHIEF_COMPLAINT``). A sentence of narration is not a chief
complaint, and copying it here would put the narrative in a "structured" file.

Every bundle carries ``meta.tag`` = draft/not-ABDM-certified and a top-level
``extension`` saying the same in words, so a downstream consumer cannot mistake
it for a signed record.
"""

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

__all__ = [
    "DRAFT_NOTICE",
    "DRAFT_TAG_SYSTEM",
    "VITAL_OBSERVATIONS",
    "build_consult_record",
    "to_json",
]

#: Printed into every bundle, and into ``meta.tag``.
DRAFT_NOTICE = "draft / not ABDM-certified"

#: Tag system used to mark the draft. A local URL: no external registry is
#: contacted, and no external code is claimed.
DRAFT_TAG_SYSTEM = "https://medtriage.local/fhir/draft-status"

#: A chief complaint longer than this is narration, not a phrase, and is not
#: exported. The extractor falls back to the first sentence, which for a long
#: narrative is the narrative.
MAX_CHIEF_COMPLAINT = 60

#: Vitals this tool can represent, with a text-only code and a UCUM unit.
VITAL_OBSERVATIONS = {
    "temperature": ("Body temperature", "\u00b0F"),
    "heart_rate": ("Heart rate", "/min"),
    "spo2": ("Oxygen saturation", "%"),
    "blood_pressure": ("Systolic blood pressure", "mm[Hg]"),
}


def _now(instant: Optional[datetime] = None) -> str:
    return (instant or datetime.now(timezone.utc)).isoformat(timespec="seconds")


def _text_concept(text: str) -> Dict[str, str]:
    """A CodeableConcept with wording only - no invented coding."""
    return {"text": text}


def _observation(subject_reference: str, name: str, value: Any, issued: str,
                 observation_id: str) -> Dict[str, Any]:
    label, unit = VITAL_OBSERVATIONS[name]
    return {
        "resource": {
            "resourceType": "Observation",
            "id": observation_id,
            "meta": {"tag": [{"system": DRAFT_TAG_SYSTEM, "code": "draft"}]},
            "status": "preliminary",
            "category": [{"text": "vital-signs"}],
            "code": _text_concept(label),
            "subject": {"reference": subject_reference},
            "effectiveDateTime": issued,
            "valueQuantity": {"value": value, "unit": unit},
            "note": [_text_concept("Draft: unvalidated, unreviewed reading.")],
        }
    }


def _condition(subject_reference: str, text: str, category: str,
               condition_id: str) -> Dict[str, Any]:
    return {
        "resource": {
            "resourceType": "Condition",
            "id": condition_id,
            "meta": {"tag": [{"system": DRAFT_TAG_SYSTEM, "code": "draft"}]},
            "clinicalStatus": {"text": "active"},
            "category": [_text_concept(category)],
            "code": _text_concept(text),
            "subject": {"reference": subject_reference},
            "note": [_text_concept("Draft: phrase-list extraction, not a diagnosis.")],
        }
    }


def build_consult_record(entities: Optional[Dict[str, Any]] = None,
                         vitals: Optional[Dict[str, Any]] = None,
                         *,
                         instant: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Build the draft bundle.

    Args:
        entities: Canonical entities (``MedicalEntity.to_dict()`` shape).
        vitals: Measured vitals; absent keys mean "not measured".
        instant: Timestamp to stamp the document with (defaults to now, UTC).

    Returns:
        A ``Bundle`` dict ready for ``json.dumps``.
    """
    entities = entities or {}
    vitals = {key: value for key, value in (vitals or {}).items()
              if value is not None and str(value).strip() != ""}
    issued = _now(instant)
    bundle_id = f"draft-{uuid.uuid4().hex[:12]}"
    patient_reference = "urn:uuid:patient-placeholder"

    entries: List[Dict[str, Any]] = []

    # --- Patient placeholder: no name, no identifier, no date of birth -------
    entries.append({
        "resource": {
            "resourceType": "Patient",
            "id": "patient-placeholder",
            "meta": {"tag": [{"system": DRAFT_TAG_SYSTEM, "code": "draft"}]},
            "text": {
                "status": "generated",
                "div": ("<div xmlns='http://www.w3.org/1999/xhtml'>Placeholder "
                        "patient - this draft record carries no identifiers.</div>"),
            },
        }
    })

    # --- Observations: one per measured vital --------------------------------
    for name, value in sorted(vitals.items()):
        if name not in VITAL_OBSERVATIONS:
            continue
        entries.append(_observation(patient_reference, name, value, issued,
                                    observation_id=f"observation-{name}"))

    # --- Age, when the card prints it ---------------------------------------
    # The card says "WHO: 44 years old" when the patient gave an age, so leaving it
    # out of the bundle made the two disagree. It goes in as a plain text-coded
    # Observation - no birth date, no identifier, and no invented LOINC code.
    age = entities.get("age")
    if age is not None and str(age).strip() != "":
        entries.append({
            "resource": {
                "resourceType": "Observation",
                "id": "observation-age",
                "meta": {"tag": [{"system": DRAFT_TAG_SYSTEM, "code": "draft"}]},
                "status": "preliminary",
                "category": [{"text": "patient-reported"}],
                "code": _text_concept("Age"),
                "subject": {"reference": patient_reference},
                "effectiveDateTime": issued,
                "valueQuantity": {"value": age, "unit": "years"},
                "note": [_text_concept(
                    "Draft: age as stated by the patient, not a date of birth."
                )],
            }
        })

    # --- Conditions: chief complaint, then the scored findings ---------------
    conditions: List[Dict[str, Any]] = []
    chief = str(entities.get("chief_complaint") or "").strip()
    if chief and len(chief) > MAX_CHIEF_COMPLAINT:
        # Refuse to launder a sentence of narration into a "structured" field.
        chief = ""
    if chief:
        conditions.append(("chief-complaint", chief, "chief complaint"))
    for finding in entities.get("symptoms_found") or []:
        conditions.append((f"finding-{len(conditions)}", finding, "reported finding"))
    for finding in entities.get("negated_symptoms") or []:
        conditions.append((f"denied-{len(conditions)}", finding, "denied by patient"))
    for finding in entities.get("historical_symptoms") or []:
        conditions.append((f"history-{len(conditions)}", finding, "past history"))

    for condition_id, text, category in conditions:
        entries.append(_condition(patient_reference, text, category, condition_id))

    # --- Composition --------------------------------------------------------
    def _section(title: str, text: str) -> Dict[str, Any]:
        return {
            "title": title,
            "code": _text_concept(title),
            "text": {
                "status": "generated",
                "div": f"<div xmlns='http://www.w3.org/1999/xhtml'>{text}</div>",
            },
        }

    def _join(values: Iterable[str], empty: str = "None recorded") -> str:
        cleaned = [str(value) for value in values or [] if str(value).strip()]
        return ", ".join(cleaned) if cleaned else empty

    sections = [
        _section("Chief complaints",
                 _join([chief] if chief else [],
                       empty="Not exported (only a short phrase is kept)")),
        _section("Presenting findings", _join(entities.get("symptoms_found"))),
        _section("Denied symptoms", _join(entities.get("negated_symptoms"))),
        _section("Past history", _join(entities.get("historical_symptoms"))),
        # Family history is not extracted yet; the section exists so the shape is
        # complete, and says so rather than implying nobody has any.
        _section("Family history",
                 "Not collected by this tool. Ask the patient."),
        _section("Medications", _join(entities.get("risk_factors"))),
        _section("Vital signs",
                 _join([f"{name} {value}" for name, value in sorted(vitals.items())])),
        _section("Missing data (not measured is not normal)",
                 _join([name for name in VITAL_OBSERVATIONS if name not in vitals])),
    ]

    composition = {
        "resource": {
            "resourceType": "Composition",
            "id": "op-consult-draft",
            "meta": {"tag": [{"system": DRAFT_TAG_SYSTEM, "code": "draft"}]},
            "status": "preliminary",
            "type": _text_concept("Outpatient consultation record (draft)"),
            "subject": {"reference": patient_reference},
            "date": issued,
            "author": [{"text": "MedTriage Pro+ (automated draft, unreviewed)"}],
            "title": "OP consultation record - draft, not ABDM-certified",
            "custodian": {"text": "Not assigned - draft only"},
            "section": sections,
        }
    }
    entries.insert(0, composition)

    return {
        "resourceType": "Bundle",
        "id": bundle_id,
        "meta": {
            "tag": [{"system": DRAFT_TAG_SYSTEM, "code": "draft",
                     "display": DRAFT_NOTICE}],
        },
        "extension": [{
            "url": f"{DRAFT_TAG_SYSTEM}/notice",
            "valueString": (DRAFT_NOTICE + ". Shaped like an NRCeS ABDM "
                            "OPConsultRecord, validated by nobody, not payable, "
                            "not a legal medical record."),
        }],
        "type": "document",
        "timestamp": issued,
        "entry": entries,
    }


def to_json(bundle: Dict[str, Any]) -> str:
    """Serialise a bundle with stable indentation (no external service)."""
    import json

    return json.dumps(bundle, indent=2, sort_keys=True)

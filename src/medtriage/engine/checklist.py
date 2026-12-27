"""
The checklist front door.

The checklist used to be scored by its own function
(``assess_checklist_symptoms``) with its own thresholds, red flags and severity
formula, so ticking a box and typing the same words could produce different
advice. This module deletes that second opinion by translating checklist
selections into the *same canonical entities* the free-text extractor produces;
from there both doors share one engine (:mod:`assessment`).

Translation rules
-----------------
* Every label maps to one or more phrases taken from the existing rule
  vocabulary in ``clinical_triage_router``/``clinical_risk_assessment``. No new
  clinical keyword is introduced here - this module only says which existing
  concept a checkbox means. ``LABEL_PHRASES`` is checked by
  ``test_checklist_front_door`` so a label can never quietly map to nothing.
* An unmapped label falls back to its own text (lower-cased) rather than being
  dropped. Dropping a symptom would silently de-escalate, which is the one
  failure mode this file must never have.
* Benign self-reported symptoms ("Fatigue", "Rash", "Sneezing") map to the
  "mild <symptom>" form, which is how the same complaint is worded in free text
  when a patient says it is mild. Symptoms that have no reassuring wording in
  the rule tables map to their plain text and therefore land in UNDETERMINED
  ("we could not classify this - see a clinician today") instead of HOME-CARE.
"""

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from medtriage.engine.risk import build_vitals
from medtriage.engine.text_normalisation import normalise

#: Checklist groups, in UI order: (group key, heading, labels).
CHECKLIST_GROUPS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    (
        "emergency",
        "🚨 **Severe / Emergency**",
        (
            "Chest pain or pressure",
            "Severe shortness of breath",
            "Sudden weakness/numbness (one side)",
            "Difficulty speaking",
            "Loss of consciousness",
            "Severe bleeding",
            "Head injury with confusion",
            "Severe allergic reaction",
            "Suicidal thoughts",
        ),
    ),
    (
        "respiratory",
        "🫁 **Respiratory**",
        (
            "Cough (dry)",
            "Cough (productive)",
            "Sore throat",
            "Runny nose",
            "Congestion",
            "Mild shortness of breath",
            "Wheezing",
            "Sneezing",
        ),
    ),
    (
        "digestive",
        "🍽️ **Digestive**",
        (
            "Nausea",
            "Vomiting",
            "Diarrhea",
            "Constipation",
            "Mild stomach ache",
            "Severe abdominal pain",
            "Heartburn",
            "Loss of appetite",
        ),
    ),
    (
        "general",
        "🌡️ **General / Systemic**",
        (
            "Fever (feeling hot)",
            "Chills",
            "Fatigue",
            "Body aches",
            "Night sweats",
            "Dizziness",
            "Fainting",
            "Unexplained weight loss",
        ),
    ),
    (
        "neuro",
        "🧠 **Neurological**",
        (
            "Headache (mild)",
            "Headache (severe)",
            "Blurred vision",
            "Numbness/tingling",
            "Tremors",
            "Confusion",
            "Seizure",
        ),
    ),
    (
        "skin",
        "🧴 **Skin / Wounds**",
        (
            "Rash",
            "Itching",
            "Swelling",
            "Bruising",
            "Cut / wound",
            "Burn",
            "Signs of infection (redness, warmth)",
            "Skin discoloration",
        ),
    ),
)

#: label -> canonical phrases. Each phrase is either an existing rule keyword or
#: the "mild <symptom>" form that the HOME-CARE rule matches. The trailing
#: comment records what the retired checklist scorer did with the same label so
#: the change in behaviour is auditable case by case.
LABEL_PHRASES: Dict[str, Tuple[str, ...]] = {
    # --- severe / emergency group -------------------------------------------
    "Chest pain or pressure": ("chest pain",),                      # EMERGENCY
    "Severe shortness of breath": ("severe respiratory distress",),  # EMERGENCY
    "Sudden weakness/numbness (one side)": ("sudden weakness",),     # EMERGENCY
    "Difficulty speaking": ("speech difficulty",),                   # EMERGENCY
    "Loss of consciousness": ("loss of consciousness",),             # EMERGENCY
    "Severe bleeding": ("severe bleeding",),                         # EMERGENCY
    "Head injury with confusion": ("head injury with confusion",),   # EMERGENCY
    "Severe allergic reaction": ("severe allergic reaction",),       # EMERGENCY
    "Suicidal thoughts": ("suicidal thoughts",),                     # EMERGENCY
    # --- respiratory ---------------------------------------------------------
    "Cough (dry)": ("cough",),                       # HOME CARE -> NON-URGENT
    "Cough (productive)": ("cough",),                # HOME CARE -> NON-URGENT
    "Sore throat": ("sore throat",),                 # HOME CARE -> NON-URGENT
    "Runny nose": ("runny nose",),                   # HOME CARE -> NON-URGENT
    "Congestion": ("congestion",),                   # HOME CARE -> NON-URGENT
    "Mild shortness of breath": ("shortness of breath",),  # HOME CARE -> URGENT
    "Wheezing": ("mild wheezing",),                  # HOME CARE -> HOME-CARE
    "Sneezing": ("mild sneezing",),                  # HOME CARE -> HOME-CARE
    # --- digestive -----------------------------------------------------------
    "Nausea": ("mild nausea",),                      # HOME CARE -> NON-URGENT
    "Vomiting": ("vomiting",),                       # HOME CARE -> UNDETERMINED
    "Diarrhea": ("diarrhea",),                       # HOME CARE -> UNDETERMINED
    "Constipation": ("mild constipation",),          # HOME CARE -> HOME-CARE
    "Mild stomach ache": ("mild stomach ache",),     # HOME CARE -> NON-URGENT
    "Severe abdominal pain": ("severe pain in the abdomen",),  # HOME CARE -> URGENT
    "Heartburn": ("mild heartburn",),                # HOME CARE -> HOME-CARE
    "Loss of appetite": ("mild loss of appetite",),  # HOME CARE -> HOME-CARE
    # --- general / systemic --------------------------------------------------
    "Fever (feeling hot)": ("mild fever",),          # HOME CARE -> HOME-CARE
    "Chills": ("mild chills",),                      # HOME CARE -> HOME-CARE
    "Fatigue": ("mild fatigue",),                    # HOME CARE -> HOME-CARE
    "Body aches": ("mild body aches",),              # HOME CARE -> HOME-CARE
    "Night sweats": ("mild night sweats",),          # HOME CARE -> HOME-CARE
    "Dizziness": ("mild dizziness",),                # HOME CARE -> HOME-CARE
    "Fainting": ("fainting",),                       # HOME CARE -> UNDETERMINED
    "Unexplained weight loss": ("unexplained weight loss",),  # HOME CARE -> UNDETERMINED
    # --- neurological --------------------------------------------------------
    "Headache (mild)": ("mild headache",),           # HOME CARE -> HOME-CARE
    "Headache (severe)": ("severe headache",),       # NEEDS DOCTOR -> URGENT
    "Blurred vision": ("mild blurred vision",),      # HOME CARE -> HOME-CARE
    "Numbness/tingling": ("mild numbness",),         # HOME CARE -> HOME-CARE
    "Tremors": ("mild tremors",),                    # HOME CARE -> HOME-CARE
    "Confusion": ("confusion",),                     # HOME CARE -> URGENT
    "Seizure": ("seizure",),                         # HOME CARE -> UNDETERMINED
    # --- skin / wounds -------------------------------------------------------
    "Rash": ("rash",),                               # HOME CARE -> NON-URGENT
    "Itching": ("itching",),                         # HOME CARE -> NON-URGENT
    "Swelling": ("mild swelling",),                  # HOME CARE -> HOME-CARE
    "Bruising": ("mild bruising",),                  # HOME CARE -> HOME-CARE
    "Cut / wound": ("mild cut or wound",),           # HOME CARE -> HOME-CARE
    "Burn": ("mild burn",),                          # HOME CARE -> HOME-CARE
    "Signs of infection (redness, warmth)": ("skin infection",),  # NEEDS DOCTOR -> UNDETERMINED
    "Skin discoloration": ("mild skin discoloration",),  # HOME CARE -> NON-URGENT
}

#: Selections that are individually benign but together mean something more
#: serious. Kept explicit so unifying the front doors cannot de-escalate them:
#: vomiting *and* diarrhea is the "cannot keep fluids down" picture the retired
#: scorer escalated to NEEDS DOCTOR.
COMBINATION_PHRASES: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...]], ...] = (
    (("Vomiting", "Diarrhea"), ("persistent vomiting",)),
)

#: Pain level -> canonical phrase. 5-6 reads as new "acute pain" (URGENT);
#: 7+ as "severe pain" (URGENT). The retired scorer escalated 8+ straight to
#: EMERGENCY - the rule tables have no pain keyword at EMERGENCY, so the unified
#: path stops at URGENT ("evaluated today"), which is what typing "severe pain"
#: into the free-text box has always produced.
def pain_phrases(pain_level: int) -> Tuple[str, ...]:
    """Return the canonical phrases for a 0-10 pain rating."""
    if pain_level >= 7:
        return ("severe pain",)
    if pain_level >= 5:
        return ("acute pain",)
    if pain_level >= 1:
        return ("mild pain",)
    return ()


#: Pain location -> canonical phrase. Only "Chest" has its own rule (any chest
#: pain is EMERGENCY by policy); the rest are recorded, not interpreted.
PAIN_LOCATION_PHRASES: Dict[str, str] = {
    "Head": "head pain",
    "Neck": "neck pain",
    "Chest": "chest pain",
    "Upper Back": "upper back pain",
    "Lower Back": "lower back pain",
    "Abdomen": "abdominal pain",
    "Pelvis": "pelvic pain",
    "Shoulder": "shoulder pain",
    "Arm / Hand": "arm pain",
    "Leg / Foot": "leg pain",
    "Joints": "joint pain",
}


def all_labels() -> List[str]:
    """Return every checklist label, in UI order."""
    return [label for _, _, labels in CHECKLIST_GROUPS for label in labels]


def phrases_for_labels(labels: Iterable[str]) -> List[str]:
    """
    Translate labels into canonical phrases.

    Unknown labels fall back to their own normalised text: a label this table has
    never seen is still reported, never dropped.
    """
    selected = list(labels)
    phrases: List[str] = []

    for label in selected:
        mapped = LABEL_PHRASES.get(label)
        phrases.extend(mapped if mapped else (normalise(label),))

    selected_set = set(selected)
    for required, combination in COMBINATION_PHRASES:
        if set(required) <= selected_set:
            phrases.extend(combination)

    # De-duplicate without reordering the vocabulary-derived phrases.
    seen = set()
    unique: List[str] = []
    for phrase in phrases:
        key = normalise(phrase)
        if key and key not in seen:
            seen.add(key)
            unique.append(key)
    return unique


def entities_from_checklist(*,
                            age: Optional[int] = None,
                            sex: Optional[str] = None,
                            pain_level: int = 0,
                            pain_locations: Optional[Sequence[str]] = None,
                            pain_nature: str = "",
                            duration_days: int = 0,
                            preexisting_conditions: Optional[Sequence[str]] = None,
                            emergency_symptoms: Optional[Sequence[str]] = None,
                            general_symptoms: Optional[Sequence[str]] = None,
                            respiratory_symptoms: Optional[Sequence[str]] = None,
                            digestive_symptoms: Optional[Sequence[str]] = None,
                            neuro_symptoms: Optional[Sequence[str]] = None,
                            skin_symptoms: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """
    Build canonical entities from checklist selections.

    The returned dict matches ``MedicalEntity.to_dict()``, so it can be handed to
    ``assess_clinical_risk``, ``route_patient`` or ``build_assessment`` exactly
    like the free-text extractor's output.

    Args:
        age: Patient age in years.
        sex: "male", "female", "other" or None.
        pain_level: Worst pain 0-10.
        pain_locations: Selected pain locations.
        pain_nature: Nature of the pain ("Aching", "Sharp / Stabbing", ...).
        duration_days: How many days the symptoms have lasted.
        preexisting_conditions: Selected conditions ("None" is ignored).
        emergency_symptoms: Labels from the severe/emergency group.
        general_symptoms: Labels from the general/systemic group.
        respiratory_symptoms: Labels from the respiratory group.
        digestive_symptoms: Labels from the digestive group.
        neuro_symptoms: Labels from the neurological group.
        skin_symptoms: Labels from the skin group.

    Returns:
        Canonical entity dict. Never raises for an unknown label - it is kept as
        plain text so it still reaches the engine.
    """
    labels: List[str] = []
    for group in (emergency_symptoms, general_symptoms, respiratory_symptoms,
                  digestive_symptoms, neuro_symptoms, skin_symptoms):
        labels.extend(group or [])

    phrases = phrases_for_labels(labels)
    phrases.extend(pain_phrases(int(pain_level or 0)))
    for location in pain_locations or []:
        mapped = PAIN_LOCATION_PHRASES.get(location)
        phrases.append(mapped if mapped else normalise(f"{location} pain"))

    symptoms: List[str] = []
    seen = set()
    for phrase in phrases:
        key = normalise(phrase)
        if key and key not in seen:
            seen.add(key)
            symptoms.append(key)

    conditions = [
        normalise(condition)
        for condition in (preexisting_conditions or [])
        if condition and condition != "None"
    ]

    duration = int(duration_days or 0)
    if duration > 0:
        timeline = f"{duration} day" + ("s" if duration != 1 else "")
    else:
        timeline = ""

    normalised_sex = normalise(sex) if sex and sex != "Select" else None

    # The "original words" for the checklist are its selections; the handoff card
    # shows them next to any correction the patient makes.
    raw_parts = list(labels)
    if pain_level:
        location_text = f" in {' and '.join(pain_locations)}" if pain_locations else ""
        raw_parts.append(f"pain {pain_level}/10{location_text}")
    if duration > 0:
        raw_parts.append(f"for {duration} day" + ("s" if duration != 1 else ""))
    raw_narrative = ("selected: " + "; ".join(raw_parts)) if raw_parts else ""

    return {
        "age": int(age) if age is not None else None,
        "sex": normalised_sex or None,
        "raw_narrative": raw_narrative,
        "chief_complaint": ", ".join(symptoms),
        "symptoms_found": symptoms,
        "timeline_onset": timeline,
        "aggravating_or_alleviating_factors": (
            [normalise(pain_nature)] if pain_nature else []
        ),
        "negated_symptoms": [],
        "risk_factors": conditions,
    }


def vitals_from_checklist(temperature_f: Optional[float] = None,
                          heart_rate: Optional[float] = None,
                          spo2: Optional[float] = None,
                          systolic_bp: Optional[float] = None) -> Dict[str, Any]:
    """
    Build the measured-vitals dict for the checklist front door.

    Thin wrapper over :func:`clinical_risk_assessment.build_vitals` so the UI has
    one import and both doors agree on the vitals schema. Unmeasured values are
    omitted, never defaulted.
    """
    return build_vitals(temperature_f, heart_rate, spo2, systolic_bp)

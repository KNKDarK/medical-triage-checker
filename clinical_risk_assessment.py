"""
Clinical Risk Assessment Engine

Analyzes extracted clinical features and identifies:
1. Red flags indicating potential medical emergencies
2. Critical missing data points that would affect risk assessment
3. Worst-case scenarios to rule out or consider

IMPORTANT: This is a clinical decision support tool for EDUCATIONAL purposes.
It does NOT replace professional medical judgment or emergency response protocols.
Always defer to qualified healthcare professionals for actual clinical decisions.
"""

import json
from typing import Dict, List, Optional, Any, Sequence
from dataclasses import dataclass, asdict, field

from medical_entity_extractor import validate_extracted_entities
from negation import search_unnegated
from rules import _flag_rules


@dataclass
class ClinicalRiskAssessment:
    """Structured output for clinical risk assessment."""
    red_flags_present: List[str] = field(default_factory=list)
    critical_missing_data_points: List[str] = field(default_factory=list)
    worst_case_scenarios_to_exclude: List[str] = field(default_factory=list)

    def to_json(self) -> str:
        """Convert to JSON string."""
        return json.dumps(asdict(self), indent=2)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


class ClinicalRiskAssessmentEngine:
    """Assesses clinical risk from extracted medical entities."""

    # ABSENT NORMAL FUNCTION - matched *without* negation filtering, because the
    # denial is the finding: "no pulse" is an arrest, not a denied pulse.
    ABSENCE_RED_FLAGS = _flag_rules({
        r'\b(?:is|are|was)\s+not\s+breathing\b|\bnot\s+breathing\b|\b(?:has\s+)?stopped\s+breathing\b': 'Not breathing (respiratory arrest)',
        r'\bno\s+(?:pulse|heartbeat)\b': 'No pulse/heartbeat',
        r'\bnot\s+(?:responding|responsive|rousable|waking\s+up)\b': 'Unresponsive / not responding',
        r'\bbleeding\b[^.]{0,30}\b(?:won[\'\u2019]?t|will\s+not|does\s+not)\s+stop\b': 'Bleeding that will not stop',
    }, prefix="risk.absence", tier="EMERGENCY")

    # CRITICAL RED FLAGS - Life-threatening symptoms requiring immediate attention
    CRITICAL_RED_FLAGS = _flag_rules({
        # Cardiovascular emergencies
        r'chest\s+(?:pain|pressure|tightness|discomfort)': 'Chest pain/pressure (ACS/MI risk)',
        r'acute\s+coronary': 'Acute coronary syndrome symptoms',
        r'\bheart\s+attack': 'Suspected myocardial infarction',
        
        # Respiratory emergencies
        r'(?:severe|critical|inability|unable\s+to)\s+(?:shortness\s+of\s+breath|breathe|breathing)': 'Severe respiratory distress',
        r'(?:can(?:no|\')?t\s+breathe|can\s?not\s+breathe|gasping(?:\s+for\s+air)?)': 'Severe respiratory distress',
        r'\bstridor\b': 'Stridor (airway compromise)',
        r'\basthma\s+(?:exacerbation|attack)': 'Acute asthma exacerbation',
        
         # Neurological emergencies
         r'(?:sudden|acute)\s+(?:weakness|numbness|paralysis)': 'Acute focal weakness/paralysis (stroke risk)',
         r'(?:sudden|acute)\s+(?:unilateral\s+)?(?:numbness|weakness)': 'Unilateral neuro deficit',
         r'weakness|paralysis': 'Stroke risk indicator',
         r'(?:sudden|severe|worst)\s+headache': 'Severe headache (SAH/meningitis risk)',
         r'worst\s+headache\s+of\s+(?:my\s+)?life': 'Thunderclap headache (SAH risk)',
         r'\bloss\s+of\s+consciousness\b': 'Loss of consciousness',
         r'\bseizure\b': 'Seizure activity',
        
        # Severe bleeding/trauma
        r'(?:severe|uncontrolled|active)\s+(?:bleeding|hemorrhage)': 'Severe bleeding/hemorrhage',
        r'\bsevere\s+head\s+(?:injury|trauma)(?:\s+with\s+(?:confusion|altered|LOC))?': 'Head injury with neuro changes',
        
        # Severe infection/shock
        r'(?:fever|temperature)\s+(?:very|extremely|critically)?\s*(?:high|≥|>|103|104|105)': 'Critical fever (sepsis risk)',
        r'\bsepsis': 'Sepsis/septic shock indicators',
        r'\bshock': 'Signs of shock',
        
        # Severe allergic reaction
        r'(?:severe|anaphylactic?)\s+(?:allergic\s+)?reaction': 'Severe allergic reaction/anaphylaxis',
        r'\banaphylaxis': 'Anaphylaxis',
        r'\bthroat\s+swelling|swollen\s+throat': 'Throat swelling (airway compromise)',
        
        # Severe abdominal emergencies
        r'(?:severe|acute|sudden)\s+(?:abdominal\s+)?pain': 'Severe abdominal pain (AAA/perforation risk)',
        r'\bperitonitis': 'Peritonitis indicators',
        
        # Other critical conditions
        r'(?:suicidal|homicidal)\s+(?:ideation|thoughts)': 'Suicidal/homicidal ideation',
        r'\bpoisoning|overdose|ingestion': 'Toxin exposure/overdose',
        r'\btraumatic\s+(?:injury|accident)': 'Traumatic injury',
    }, prefix="risk.critical", tier="EMERGENCY")

    # CONCERNING SYMPTOMS - Not immediately life-threatening but concerning
    CONCERNING_FLAGS = _flag_rules({
         r'(?:persistent|recurrent)\s+(?:chest|heart)\s+(?:pain|pressure)': 'Persistent chest pain (cardiac evaluation needed)',
         r'(?:sudden|acute)\s+(?:shortness\s+of\s+breath|dyspnea)': 'Acute dyspnea (PE/pneumonia risk)',
         r'\bshortness\s+of\s+breath\b': 'Shortness of breath (needs evaluation)',
         r'(?:severe|intense)\s+headache': 'Severe headache (migraine vs structural lesion)',
         r'(?:severe|intense)\s+abdominal\s+pain': 'Severe abdominal pain (surgical abdomen?)',
         r'(?:high|elevated|≥|>)\s+(?:fever|temperature)(?:\s+\d+)?': 'Elevated fever (infection risk)',
         r'(?:altered|changed|decreased|confused|disoriented|confused)\s+(?:mental\s+)?status': 'Altered mental status',
         r'\bconfusion\b': 'Confusion/altered consciousness',
         r'\bpersistent\s+vomiting': 'Persistent vomiting (dehydration/obstruction)',
         r'(?:severe|profuse)\s+(?:bleeding|hemorrhage)': 'Significant bleeding',
         r'\bstroke\b': 'Possible stroke',
     }, prefix="risk.concerning", tier="URGENT")

    # CRITICAL DATA GAPS - Missing information that significantly impacts risk assessment
    # Format: (symptom_pattern, required_data_point)
    CRITICAL_GAPS = {
        # Chest pain without cardiac risk stratification
        'chest_pain': {
            'required': [
                'blood pressure reading',
                'heart rate/pulse',
                'EKG findings or description',
                'history of cardiac disease or risk factors',
                'troponin/cardiac markers (or note if not measured)',
            ],
            'trigger_symptoms': r'chest\s+(?:pain|pressure|tightness|discomfort)'
        },
        
        # Respiratory distress without oxygenation data
        'respiratory_distress': {
            'required': [
                'oxygen saturation (SpO2)',
                'respiratory rate',
                'breath sounds (clear/wheezing/crackles)',
                'ability to speak full sentences',
            ],
            'trigger_symptoms': r'(?:shortness\s+of\s+breath|dyspnea|respiratory\s+distress|breathe|breathing)'
        },
        
        # Focal neuro deficit without detailed exam
        'neuro_deficit': {
            'required': [
                'focal weakness location',
                'facial symmetry assessment',
                'speech clarity',
                'time of symptom onset (critical for stroke thrombolysis)',
                'mental status',
            ],
            'trigger_symptoms': r'(?:weakness|numbness|paralysis|stroke|weakness)'
        },
        
        # Severe headache without meningitis/SAH assessment
        'severe_headache': {
            'required': [
                'neck stiffness assessment',
                'fever presence/temperature',
                'photophobia assessment',
                'trauma history',
                'seizure activity',
            ],
            'trigger_symptoms': r'(?:severe|worst|worst\s+of\s+life)?\s*headache'
        },
        
        # High fever without infection source identification
        'high_fever': {
            'required': [
                'infection source (URI/UTI/wound/other)',
                'white blood cell count or infection markers',
                'mental status assessment',
                'hypotension presence/absence',
            ],
            'trigger_symptoms': r'(?:high|elevated|fever|temperature)'
        },
        
        # Severe allergic reaction without airway assessment
        'allergic_reaction': {
            'required': [
                'airway patency assessment',
                'presence/absence of stridor',
                'tongue/throat swelling',
                'epinephrine administration status',
            ],
            'trigger_symptoms': r'(?:allergic|reaction|anaphylaxis|hives|swelling)'
        },
        
        # Severe abdominal pain without surgical assessment
        'severe_abdominal_pain': {
            'required': [
                'location of pain (RLQ/LLQ/epigastric/periumbilical)',
                'abdominal rigidity/guarding',
                'vomiting presence',
                'blood pressure (AAA risk)',
                'imaging (ultrasound/CT) findings or status',
            ],
            'trigger_symptoms': r'(?:severe|acute|sudden).*abdominal\s+pain'
        },
        
        # Altered mental status without cause identification
        'altered_mental_status': {
            'required': [
                'baseline mental status/dementia history',
                'glucose level (hypoglycemia?)',
                'medication/substance use history',
                'recent trauma/head injury',
                'fever presence',
            ],
            'trigger_symptoms': r'(?:altered|confused|disoriented|delirious|decreased\s+consciousness)'
        },
    }

    # WORST-CASE SCENARIOS - Critical diagnoses to consider/rule out
    WORST_CASE_SCENARIOS = {
        'chest_pain': [
            'Acute Myocardial Infarction (AMI)',
            'Acute Coronary Syndrome (ACS)',
            'Aortic Dissection',
            'Pulmonary Embolism (PE)',
            'Tension Pneumothorax',
            'Acute Pericarditis with Tamponade',
            'Esophageal Rupture (Boerhaave Syndrome)',
        ],
        'respiratory_distress': [
            'Acute Asthma Exacerbation',
            'Anaphylaxis',
            'Tension Pneumothorax',
            'Massive Pulmonary Embolism',
            'Acute Epiglottitis',
            'Airway Obstruction',
            'Acute Decompensated Heart Failure (pulmonary edema)',
            'Acute Respiratory Distress Syndrome (ARDS)',
        ],
        'neuro_deficit': [
            'Acute Ischemic Stroke',
            'Hemorrhagic Stroke (Intracerebral or SAH)',
            'Todd\'s Paralysis (post-ictal)',
            'Spinal Cord Compression',
            'Guillain-Barré Syndrome',
            'Wernicke\'s Encephalopathy',
        ],
        'severe_headache': [
            'Subarachnoid Hemorrhage (SAH)',
            'Meningitis/Meningoencephalitis',
            'Subdural Hematoma',
            'Acute Angle-Closure Glaucoma',
            'Malignant Hypertension',
            'Thunderclap Headache',
        ],
        'high_fever': [
            'Sepsis/Septic Shock',
            'Meningitis',
            'Acute Bacterial Endocarditis',
            'Severe Community-Acquired Pneumonia',
            'Acute Hepatitis',
        ],
        'severe_bleeding': [
            'Uncontrolled Hemorrhage/Hypovolemic Shock',
            'Upper GI Bleed with Varices',
            'Intracranial Hemorrhage',
            'Ruptured Abdominal Aortic Aneurysm (AAA)',
            'Disseminated Intravascular Coagulation (DIC)',
        ],
        'allergic_reaction': [
            'Anaphylaxis',
            'Airway Obstruction',
            'Angioedema',
        ],
        'altered_mental_status': [
            'Hypoglycemia/Hyperglycemia',
            'Sepsis/Infection',
            'Intracranial Hemorrhage',
            'Acute Stroke',
            'Hypoxia',
            'Medication Toxicity/Overdose',
        ],
    }

    def __init__(self):
        """Initialize the risk assessment engine."""
        pass

    def assess(self, extracted_entities: Dict[str, Any], 
               additional_vitals: Optional[Dict[str, Any]] = None) -> ClinicalRiskAssessment:
        """
        Assess clinical risk from extracted medical entities.
        
        Args:
            extracted_entities: Output from MedicalEntityExtractor
            additional_vitals: Optional dict with vital signs (BP, HR, SpO2, temp, etc.)
            
        Returns:
            ClinicalRiskAssessment object with findings
        """
        assessment = ClinicalRiskAssessment()
        
        # Combine extracted entities and vitals into searchable text
        searchable_text = self._prepare_searchable_text(extracted_entities, additional_vitals)
        
        # 1. Detect critical red flags
        assessment.red_flags_present = self._detect_red_flags(searchable_text)
        
        # 2. Identify critical missing data points
        assessment.critical_missing_data_points = self._identify_gaps(
            extracted_entities, 
            additional_vitals,
            searchable_text
        )
        
        # 3. Determine worst-case scenarios to consider
        assessment.worst_case_scenarios_to_exclude = self._determine_scenarios(
            assessment.red_flags_present,
            extracted_entities,
            searchable_text
        )
        
        return assessment

    def _prepare_searchable_text(self, extracted_entities: Dict[str, Any], 
                                  additional_vitals: Optional[Dict[str, Any]] = None) -> str:
        """Prepare combined text for pattern matching."""
        text_parts = []
        
        # Add extracted entities
        if extracted_entities.get('chief_complaint'):
            text_parts.append(extracted_entities['chief_complaint'])
        
        if extracted_entities.get('symptoms_found'):
            text_parts.append(', '.join(extracted_entities['symptoms_found']))
        
        if extracted_entities.get('timeline_onset'):
            text_parts.append(extracted_entities['timeline_onset'])
        
        if extracted_entities.get('aggravating_or_alleviating_factors'):
            text_parts.append(', '.join(extracted_entities['aggravating_or_alleviating_factors']))
        
        # Add vital signs
        if additional_vitals:
            if additional_vitals.get('temperature'):
                text_parts.append(f"temperature {additional_vitals['temperature']}")
            if additional_vitals.get('blood_pressure'):
                text_parts.append(f"blood pressure {additional_vitals['blood_pressure']}")
            if additional_vitals.get('heart_rate'):
                text_parts.append(f"heart rate {additional_vitals['heart_rate']}")
            if additional_vitals.get('spo2'):
                text_parts.append(f"SpO2 {additional_vitals['spo2']}")
        
        # Fields are separated by a clause boundary so a denial in one field
        # ("no fever") cannot negate a finding in another ("bad cough").
        return ' . '.join(text_parts).lower()

    def _detect_red_flags(self, searchable_text: str) -> List[str]:
        """Detect critical red flags from text."""
        import re
        
        red_flags = []
        seen = set()
        
        # Absent normal function first: these are matched as-is, negation included.
        for rule in self.ABSENCE_RED_FLAGS.values():
            if any(re.search(pattern, searchable_text, re.IGNORECASE) for pattern in rule.patterns):
                if rule.description not in seen:
                    red_flags.append(rule.description)
                    seen.add(rule.description)

        # Check critical flags next (highest priority).
        # Denied findings ("no chest pain") must never raise a red flag.
        for rule in self.CRITICAL_RED_FLAGS.values():
            if any(search_unnegated(p, searchable_text, re.IGNORECASE) for p in rule.patterns):
                if rule.description not in seen:
                    red_flags.append(rule.description)
                    seen.add(rule.description)

        # Then check concerning flags
        for rule in self.CONCERNING_FLAGS.values():
            if any(search_unnegated(p, searchable_text, re.IGNORECASE) for p in rule.patterns):
                if rule.description not in seen:
                    red_flags.append(rule.description)
                    seen.add(rule.description)
        
        return red_flags

    def _identify_gaps(self, extracted_entities: Dict[str, Any],
                       additional_vitals: Optional[Dict[str, Any]],
                       searchable_text: str) -> List[str]:
        """Identify critical missing data points."""
        import re
        
        gaps = []
        seen = set()
        
        for gap_category, gap_info in self.CRITICAL_GAPS.items():
            trigger_pattern = gap_info['trigger_symptoms']
            
            # Check if this gap category applies (ignoring denied symptoms)
            if search_unnegated(trigger_pattern, searchable_text, re.IGNORECASE):
                # Check which required data points are missing
                for required_point in gap_info['required']:
                    if not self._is_data_present(required_point, extracted_entities, additional_vitals, searchable_text):
                        if required_point not in seen:
                            gaps.append(f"MISSING: {required_point}")
                            seen.add(required_point)
        
        return gaps

    def _is_data_present(self, data_point: str, extracted_entities: Dict[str, Any],
                        additional_vitals: Optional[Dict[str, Any]],
                        searchable_text: str) -> bool:
        """Check if a specific data point is present or mentioned."""
        import re
        
        data_point_lower = data_point.lower()
        
        # Check in searchable text
        if re.search(re.escape(data_point), searchable_text, re.IGNORECASE):
            return True
        
        # Check for common patterns
        if 'blood pressure' in data_point_lower and additional_vitals and additional_vitals.get('blood_pressure'):
            return True
        if 'heart rate' in data_point_lower and additional_vitals and additional_vitals.get('heart_rate'):
            return True
        if 'spo2' in data_point_lower and additional_vitals and additional_vitals.get('spo2'):
            return True
        if 'temperature' in data_point_lower and additional_vitals and additional_vitals.get('temperature'):
            return True
        
        # Check patterns in searchable text
        patterns = [
            r'spo2|oxygen\s+saturation',
            r'blood\s+pressure|bp|mmhg',
            r'heart\s+rate|pulse|bpm',
            r'fever|temperature|temp|°f|°c',
            r'ekg|ecg|electrocardiogram',
            r'troponin|cardiac\s+marker',
            r'mental\s+status|consciousness|alert',
        ]
        
        for pattern in patterns:
            if pattern in data_point_lower and re.search(pattern, searchable_text, re.IGNORECASE):
                return True
        
        return False

    def _determine_scenarios(self, red_flags: List[str], 
                            extracted_entities: Dict[str, Any],
                            searchable_text: str) -> List[str]:
        """Determine worst-case scenarios based on symptoms."""
        import re
        
        scenarios = []
        seen = set()
        
        # Determine which scenario category applies
        if re.search(r'chest\s+(?:pain|pressure)', searchable_text, re.IGNORECASE):
            scenarios.extend(self.WORST_CASE_SCENARIOS.get('chest_pain', []))
        
        if re.search(r'(?:shortness\s+of\s+breath|respiratory\s+distress|dyspnea)', 
                    searchable_text, re.IGNORECASE):
            scenarios.extend(self.WORST_CASE_SCENARIOS.get('respiratory_distress', []))
        
        if re.search(r'(?:weakness|numbness|paralysis|stroke)', searchable_text, re.IGNORECASE):
            scenarios.extend(self.WORST_CASE_SCENARIOS.get('neuro_deficit', []))
        
        if re.search(r'(?:severe|worst|worst\s+of\s+life)?\s*headache', 
                    searchable_text, re.IGNORECASE):
            scenarios.extend(self.WORST_CASE_SCENARIOS.get('severe_headache', []))
        
        if re.search(r'(?:high|elevated).*(?:fever|temperature)', searchable_text, re.IGNORECASE):
            scenarios.extend(self.WORST_CASE_SCENARIOS.get('high_fever', []))
        
        if re.search(r'(?:severe|active|uncontrolled).*(?:bleeding|hemorrhage)', 
                    searchable_text, re.IGNORECASE):
            scenarios.extend(self.WORST_CASE_SCENARIOS.get('severe_bleeding', []))
        
        if re.search(r'(?:allergic|anaphylaxis|reaction)', searchable_text, re.IGNORECASE):
            scenarios.extend(self.WORST_CASE_SCENARIOS.get('allergic_reaction', []))
        
        if re.search(r'(?:altered|confused|disoriented)', searchable_text, re.IGNORECASE):
            scenarios.extend(self.WORST_CASE_SCENARIOS.get('altered_mental_status', []))
        
        # Deduplicate and limit
        seen = set()
        unique_scenarios = []
        for scenario in scenarios:
            if scenario not in seen:
                seen.add(scenario)
                unique_scenarios.append(scenario)
        
        return unique_scenarios[:15]  # Limit to top 15


# Plausibility bounds for an adult. Values outside these are almost always a
# unit error or a typo, and scoring them silently is worse than refusing them.
VITAL_RANGES = {
    "temperature": (80.0, 115.0, "°F"),   # 26.7-46.1 °C
    "heart_rate": (20.0, 300.0, "bpm"),
    "spo2": (50.0, 100.0, "%"),
    "systolic_bp": (40.0, 300.0, "mmHg"),
}


def validate_vitals(temperature: Optional[float] = None,
                    heart_rate: Optional[float] = None,
                    spo2: Optional[float] = None,
                    systolic_bp: Optional[float] = None) -> None:
    """
    Reject physiologically impossible vital signs at the boundary.

    Catches unit errors instead of scoring them, e.g. a temperature in Celsius
    typed into the Fahrenheit field (``39``), an SpO2 given as a fraction
    (``0.91``), or a heart rate of ``400``.

    Args:
        temperature: Temperature in Fahrenheit, or None.
        heart_rate: Heart rate in bpm, or None.
        spo2: Oxygen saturation percent, or None.
        systolic_bp: Systolic blood pressure in mmHg, or None.

    Raises:
        ValueError: If any supplied value is outside ``VITAL_RANGES``, does not
            look like a plausible Fahrenheit/percent/bpm reading, or (for
            temperature) is more likely Celsius than Fahrenheit.
    """
    values = {
        "temperature": temperature,
        "heart_rate": heart_rate,
        "spo2": spo2,
        "systolic_bp": systolic_bp,
    }

    for name, value in values.items():
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be a number, got {type(value).__name__}")
        low, high, unit = VITAL_RANGES[name]
        if low <= value <= high:
            continue
        # Friendlier diagnosis for the two most common unit mistakes.
        if name == "temperature" and 26.0 <= value <= 46.0:
            raise ValueError(
                f"temperature {value} looks like Celsius; this tool scores Fahrenheit "
                f"(convert with value * 9/5 + 32)"
            )
        if name == "spo2" and 0.0 < value <= 1.0:
            raise ValueError(f"spo2 {value} looks like a fraction; pass a percentage (e.g. 91)")
        raise ValueError(
            f"{name} {value}{unit} is outside the plausible range "
            f"({low:g}-{high:g}{unit}); check the value and the unit"
        )


def build_vitals(temperature: Optional[float] = None,
                 heart_rate: Optional[float] = None,
                 spo2: Optional[float] = None,
                 systolic_bp: Optional[float] = None) -> Dict[str, Any]:
    """
    Build a vitals dict containing only the values that were actually measured.

    Unmeasured values are omitted entirely, so the engines treat them as missing
    data instead of "normal". Diastolic pressure is never derived from systolic:
    an invented value is worse than an absent one.

    Args:
        temperature: Temperature in Fahrenheit, or None.
        heart_rate: Heart rate in bpm, or None.
        spo2: Oxygen saturation percent, or None.
        systolic_bp: Systolic blood pressure in mmHg, or None.

    Returns:
        Dict suitable for ``assess_clinical_risk(..., additional_vitals)``.

    Raises:
        ValueError: If a supplied value is physiologically implausible
            (see ``validate_vitals``).
    """
    validate_vitals(temperature, heart_rate, spo2, systolic_bp)

    vitals: Dict[str, Any] = {}
    if temperature is not None:
        vitals["temperature"] = temperature
    if heart_rate is not None:
        vitals["heart_rate"] = heart_rate
    if spo2 is not None:
        vitals["spo2"] = spo2
    if systolic_bp is not None:
        # Systolic only; diastolic is unknown rather than estimated.
        vitals["blood_pressure"] = str(systolic_bp)
    return vitals


RISK_ASSESSMENT_FIELDS = (
    "red_flags_present",
    "critical_missing_data_points",
    "worst_case_scenarios_to_exclude",
)


def validate_risk_assessment(risk_assessment: Optional[Dict[str, Any]],
                             source: str = "risk_assessment") -> Dict[str, Any]:
    """
    Validate and normalise a risk assessment dictionary.

    Used at the boundary of the triage router so a malformed assessment fails
    loudly instead of silently producing a wrong care tier.

    Args:
        risk_assessment: Dict produced by ``assess_clinical_risk`` (or None).
        source: Name used in error messages.

    Returns:
        Dict with all three list fields present and cleaned.

    Raises:
        TypeError: If the input is not a dict or a field has the wrong type.
    """
    if risk_assessment is None:
        risk_assessment = {}
    if not isinstance(risk_assessment, dict):
        raise TypeError(f"{source} must be a dict, got {type(risk_assessment).__name__}")

    normalised: Dict[str, Any] = {}
    for field_name in RISK_ASSESSMENT_FIELDS:
        value = risk_assessment.get(field_name, []) or []
        if isinstance(value, str):
            raise TypeError(
                f"{source}['{field_name}'] must be a list of strings, got a single string"
            )
        if not isinstance(value, (list, tuple)):
            raise TypeError(
                f"{source}['{field_name}'] must be a list of strings, "
                f"got {type(value).__name__}"
            )
        cleaned = []
        for item in value:
            if not isinstance(item, str):
                raise TypeError(
                    f"{source}['{field_name}'] items must be strings, "
                    f"got {type(item).__name__}"
                )
            if item.strip():
                cleaned.append(item.strip())
        normalised[field_name] = cleaned

    return normalised


def assess_checklist_symptoms(
    *,
    age: Optional[int] = None,
    temperature_f: Optional[float] = None,
    heart_rate: Optional[float] = None,
    spo2: Optional[float] = None,
    systolic_bp: Optional[float] = None,
    pain_level: int = 0,
    pain_locations: Optional[Sequence[str]] = None,
    duration_days: int = 0,
    preexisting_conditions: Optional[Sequence[str]] = None,
    emergency_symptoms: Optional[Sequence[str]] = None,
    general_symptoms: Optional[Sequence[str]] = None,
    respiratory_symptoms: Optional[Sequence[str]] = None,
    digestive_symptoms: Optional[Sequence[str]] = None,
    neuro_symptoms: Optional[Sequence[str]] = None,
    skin_symptoms: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Score a structured symptom checklist into a triage label and severity score.

    This is the pure, testable core of the Streamlit checklist UI. Vitals are
    optional: pass ``None`` for anything that was not measured. Unmeasured
    vitals are reported in ``unmeasured_vitals`` and never scored, so the tool
    cannot imply that a value was observed when it was not.

    Args:
        age: Patient age in years.
        temperature_f: Temperature in Fahrenheit, or None if not measured.
        heart_rate: Heart rate in bpm, or None if not measured.
        spo2: Oxygen saturation percent, or None if not measured.
        systolic_bp: Systolic blood pressure in mmHg, or None if not measured.
        pain_level: Worst pain 0-10.
        pain_locations: Selected pain locations.
        duration_days: Days the symptoms have lasted.
        preexisting_conditions: Selected conditions ("None" means no conditions).
        emergency_symptoms: Selected severe/emergency symptoms.
        general_symptoms: Selected general/systemic symptoms.
        respiratory_symptoms: Selected respiratory symptoms.
        digestive_symptoms: Selected digestive symptoms.
        neuro_symptoms: Selected neurological symptoms.
        skin_symptoms: Selected skin/wound symptoms.

    Returns:
        Dict with ``triage_label`` ("NONE" | "HOME CARE" | "NEEDS DOCTOR" |
        "EMERGENCY"), ``is_emergency``, ``needs_doctor``, ``severity_score``
        (0-100), ``red_flags``, ``yellow_flags``, ``has_any_symptom`` and
        ``unmeasured_vitals``.
    """
    validate_vitals(temperature_f, heart_rate, spo2, systolic_bp)

    emergency_sym = list(emergency_symptoms or [])
    general = list(general_symptoms or [])
    respiratory = list(respiratory_symptoms or [])
    digestive = list(digestive_symptoms or [])
    neuro = list(neuro_symptoms or [])
    skin = list(skin_symptoms or [])
    pain_locs = list(pain_locations or [])
    conditions = [c for c in (preexisting_conditions or []) if c and c != "None"]

    all_symptoms = emergency_sym + general + respiratory + digestive + neuro + skin
    has_any_symptom = bool(all_symptoms or pain_level > 0 or pain_locs)

    red_flags: List[str] = []
    yellow_flags: List[str] = []
    is_emergency = False
    needs_doctor = False

    unmeasured_vitals = [
        name
        for name, value in (
            ("temperature", temperature_f),
            ("heart rate", heart_rate),
            ("SpO2", spo2),
            ("systolic blood pressure", systolic_bp),
        )
        if value is None
    ]

    if has_any_symptom:
        if temperature_f is not None:
            if temperature_f >= 103:
                red_flags.append(f"Very high fever ({temperature_f}°F)")
            elif temperature_f >= 100.4:
                yellow_flags.append(f"Elevated temperature ({temperature_f}°F)")

        if heart_rate is not None:
            if heart_rate > 120 or heart_rate < 50:
                red_flags.append(f"Critical heart rate ({heart_rate} bpm)")
            elif heart_rate > 100 or heart_rate < 60:
                yellow_flags.append(f"Abnormal heart rate ({heart_rate} bpm)")

        if spo2 is not None:
            if spo2 < 90:
                red_flags.append(f"Critical oxygen level ({spo2}%)")
            elif spo2 < 95:
                yellow_flags.append(f"Low oxygen saturation ({spo2}%)")

        if systolic_bp is not None:
            if systolic_bp > 180 or systolic_bp < 80:
                red_flags.append(f"Critical blood pressure ({systolic_bp} mmHg)")
            elif systolic_bp > 140 or systolic_bp < 90:
                yellow_flags.append(f"Elevated blood pressure ({systolic_bp} mmHg)")

        if pain_level >= 8:
            red_flags.append(f"Severe pain ({pain_level}/10)")
        elif pain_level >= 5:
            yellow_flags.append(f"Significant pain ({pain_level}/10)")

        if "Fever (feeling hot)" in general and temperature_f is not None and temperature_f >= 102:
            yellow_flags.append("Fever with elevated temperature")
        if duration_days >= 7:
            yellow_flags.append(f"Symptoms persisting {duration_days} days")
        if conditions:
            yellow_flags.append(f"Pre-existing: {', '.join(conditions)}")
        if "Pregnancy" in conditions and any(
            s in emergency_sym
            for s in ["Chest pain or pressure", "Severe shortness of breath", "Severe bleeding"]
        ):
            red_flags.append("Pregnancy with critical symptoms")

        crit_symptoms = {
            "Chest pain or pressure", "Severe shortness of breath",
            "Sudden weakness/numbness (one side)", "Difficulty speaking",
            "Loss of consciousness", "Severe bleeding",
            "Head injury with confusion", "Severe allergic reaction",
            "Suicidal thoughts", "Severe abdominal pain", "Seizure",
        }
        is_emergency = bool(set(emergency_sym) & crit_symptoms) or bool(red_flags) or pain_level >= 9
        if "Fainting" in general and age is not None and age >= 60:
            is_emergency = True

        needs_doctor = bool(temperature_f is not None and temperature_f >= 102)
        needs_doctor = needs_doctor or len(yellow_flags) >= 3 or duration_days >= 7
        needs_doctor = needs_doctor or pain_level >= 5
        needs_doctor = needs_doctor or "Headache (severe)" in neuro
        needs_doctor = needs_doctor or ("Signs of infection (redness, warmth)" in skin)
        needs_doctor = needs_doctor or ("Chest" in pain_locs and pain_level >= 4)
        needs_doctor = needs_doctor or {"Vomiting", "Diarrhea"}.issubset(set(digestive))

    if has_any_symptom and is_emergency:
        triage_label = "EMERGENCY"
    elif has_any_symptom and needs_doctor:
        triage_label = "NEEDS DOCTOR"
    elif has_any_symptom:
        triage_label = "HOME CARE"
    else:
        triage_label = "NONE"

    score = 0.0
    if temperature_f is not None and temperature_f > 99:
        score += min(temperature_f - 97, 15)
    if systolic_bp is not None and (systolic_bp > 140 or systolic_bp < 90):
        score += max(0.0, min((160 - systolic_bp) / 3, 10))
    if heart_rate is not None and (heart_rate > 100 or heart_rate < 60):
        score += max(0.0, min((heart_rate - 70) / 3, 10))
    if spo2 is not None and spo2 < 95:
        score += max(0.0, min((100 - spo2) * 2, 10))
    score += pain_level * 3
    score += len(red_flags) * 8
    score += len(yellow_flags) * 4
    score += len(emergency_sym) * 5
    score += min(duration_days, 14)
    severity_score = max(0, min(int(score), 100))

    return {
        "triage_label": triage_label,
        "is_emergency": is_emergency,
        "needs_doctor": needs_doctor,
        "severity_score": severity_score,
        "red_flags": red_flags,
        "yellow_flags": yellow_flags,
        "has_any_symptom": has_any_symptom,
        "unmeasured_vitals": unmeasured_vitals,
    }


def assess_clinical_risk(extracted_entities: Dict[str, Any],
                        additional_vitals: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Convenience function to assess clinical risk.
    
    Args:
        extracted_entities: Output from MedicalEntityExtractor
        additional_vitals: Optional dict with vital signs
        
    Returns:
        Dictionary with risk assessment results
    """
    engine = ClinicalRiskAssessmentEngine()
    assessment = engine.assess(
        validate_extracted_entities(extracted_entities),
        additional_vitals,
    )
    return assessment.to_dict()


def assess_clinical_risk_json(extracted_entities: Dict[str, Any],
                             additional_vitals: Optional[Dict[str, Any]] = None) -> str:
    """
    Convenience function to assess clinical risk and return as JSON string.
    
    Args:
        extracted_entities: Output from MedicalEntityExtractor
        additional_vitals: Optional dict with vital signs
        
    Returns:
        JSON string with risk assessment results
    """
    engine = ClinicalRiskAssessmentEngine()
    assessment = engine.assess(extracted_entities, additional_vitals)
    return assessment.to_json()


if __name__ == "__main__":
    # Example usage
    sample_entities = {
        "age": 55,
        "sex": "male",
        "chief_complaint": "Acute chest pain for 30 minutes",
        "symptoms_found": ["chest pain", "shortness of breath", "diaphoresis"],
        "timeline_onset": "30 minutes ago",
        "aggravating_or_alleviating_factors": []
    }
    
    sample_vitals = {
        "blood_pressure": "145/90",
        "heart_rate": 105,
        "spo2": 94,
        "temperature": 98.6
    }
    
    result = assess_clinical_risk(sample_entities, sample_vitals)
    print(json.dumps(result, indent=2))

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
import re
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, asdict, field, replace

from medtriage.engine.extractor import validate_extracted_entities
from medtriage.engine.negation import search_asserted
from medtriage.engine.rules import Rule, _flag_rules
from medtriage.engine.text_normalisation import normalise


@dataclass
class ClinicalRiskAssessment:
    """Structured output for clinical risk assessment."""
    red_flags_present: List[str] = field(default_factory=list)
    critical_missing_data_points: List[str] = field(default_factory=list)
    worst_case_scenarios_to_exclude: List[str] = field(default_factory=list)
    #: Tier of each flag in ``red_flags_present``, taken from the rule that
    #: raised it. The triage router reads this instead of matching flag wording
    #: against a second, hand-maintained keyword list, so a rule's tier is the
    #: single source of truth for "is this an emergency?".
    red_flag_tiers: Dict[str, str] = field(default_factory=dict)

    def to_json(self) -> str:
        """Convert to JSON string."""
        return json.dumps(asdict(self), indent=2)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


class ClinicalRiskAssessmentEngine:
    """Assesses clinical risk from extracted medical entities."""

    # MEASURED VITALS outside the adult critical thresholds the retired
    # checklist scorer used. These are numeric, not text, rules: each is
    # registered here so it carries an id, a tier and a description like every
    # other rule, and shows up in the ruleset hash. They are NOT new clinical
    # thresholds - they are the ones the UI has always applied, moved into the
    # shared engine so both front doors get them.
    #
    # Adult ranges only: paediatric thresholds are a known gap (see docs/DIVERGENCES.md).
    VITAL_RED_FLAGS = {
        "risk.vital.temperature_high": Rule(
            id="risk.vital.temperature_high", tier="EMERGENCY", patterns=(),
            description="Measured temperature >= 103 °F",
        ),
        "risk.vital.heart_rate_critical": Rule(
            id="risk.vital.heart_rate_critical", tier="EMERGENCY", patterns=(),
            description="Measured heart rate > 120 or < 50 bpm",
        ),
        "risk.vital.spo2_critical": Rule(
            id="risk.vital.spo2_critical", tier="EMERGENCY", patterns=(),
            description="Measured SpO2 < 90%",
        ),
        "risk.vital.systolic_critical": Rule(
            id="risk.vital.systolic_critical", tier="EMERGENCY", patterns=(),
            description="Measured systolic BP > 180 or < 80 mmHg",
        ),
    }

    # AGE-CONDITIONED RED FLAGS. A rule whose trigger is a symptom *plus* a
    # patient attribute cannot live in a plain text table, so it is evaluated in
    # code - but it is still a Rule with an id and a tier, so it appears in the
    # ruleset hash and in scripts/lint_rules.py like every other rule.
    CONTEXT_RED_FLAGS = {
        "risk.fainting.elderly": Rule(
            id="risk.fainting.elderly",
            tier="EMERGENCY",
            patterns=("fainting", "fainted", "syncope", "passed out"),
            description="Fainting at age 60 or older",
        ),
    }

    # "Altered mental status" is an emergency, not merely "concerning": the
    # retired routing keyword list already treated it as one (it matched the
    # literal words "altered mental"), so promoting the rule keeps that behaviour
    # while making the rule table the only place a tier comes from.
    # Clinician review needed - like every rule here, it is unverified.
    _ALTERED_MENTAL_RULE_ID = "risk.concerning.006"

    # ABSENT NORMAL FUNCTION - matched *without* negation filtering, because the
    # denial is the finding: "no pulse" is an arrest, not a denied pulse.
    # The contracted forms ("isn't breathing", "isn't waking up") are what people
    # actually type, and a missed arrest is the worst failure this table can have,
    # so they are spelled out rather than left to the auxiliary-verb rule.
    ABSENCE_RED_FLAGS = _flag_rules({
        r'\bnot\s+breathing\b'
        r"|\b(?:isn['\u2019]t|aren['\u2019]t|wasn['\u2019]t)\s+breathing\b"
        r'|\b(?:has\s+)?stopped\s+breathing\b': 'Not breathing (respiratory arrest)',
        r'\bno\s+(?:pulse|heartbeat)\b'
        r'|\b(?:has|have|had)\s+no\s+(?:pulse|heartbeat)\b': 'No pulse/heartbeat',
        r'\bnot\s+(?:responding|responsive|rousable|waking\s+up)\b'
        r"|\b(?:isn['\u2019]t|aren['\u2019]t|wasn['\u2019]t)\s+"
        r'(?:responding|responsive|rousable|waking\s+up)\b': 'Unresponsive / not responding',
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
        # `abdominal` is required: without it this rule fired on any severe or
        # acute pain (a knee, a tooth) and raised a AAA/perforation flag.
        r'(?:severe|acute|sudden)\s+(?:abdominal|abdomen|belly)\s+pain': 'Severe abdominal pain (AAA/perforation risk)',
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
    # Promote "Altered mental status" to EMERGENCY (see the note above the flag
    # tables). `replace` keeps the same id and pattern; only the tier changes.
    _altered_mental = CONCERNING_FLAGS[_ALTERED_MENTAL_RULE_ID]
    assert _altered_mental.description == "Altered mental status", (
        "risk.concerning.006 is no longer the altered-mental-status rule; the "
        "tier promotion below would silently apply to the wrong rule"
    )
    CONCERNING_FLAGS[_ALTERED_MENTAL_RULE_ID] = replace(_altered_mental, tier="EMERGENCY")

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
        # Description -> tier of every rule that can raise a flag, so a flag can
        # be routed by the tier of the rule that produced it.
        self._flag_tiers: Dict[str, str] = {}
        for table in (self.ABSENCE_RED_FLAGS, self.CRITICAL_RED_FLAGS,
                      self.CONCERNING_FLAGS, self.VITAL_RED_FLAGS,
                      self.CONTEXT_RED_FLAGS):
            for rule in table.values():
                self._flag_tiers.setdefault(rule.description, rule.tier)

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
        
        # 1. Detect critical red flags: text rules, then age-conditioned rules,
        #    then measured vitals. Each flag keeps the tier of its rule.
        flags = self._detect_red_flags(searchable_text)
        flags += self._detect_context_red_flags(extracted_entities, searchable_text)
        vital_flags = self._detect_vital_red_flags(additional_vitals)
        flags += list(vital_flags)

        assessment.red_flags_present = flags
        assessment.red_flag_tiers = {
            flag: (vital_flags.get(flag) or self._flag_tiers.get(flag, "URGENT"))
            for flag in flags
        }
        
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
        # Same canonical form as the extractor and the router.
        return normalise(' . '.join(text_parts))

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
            if any(search_asserted(p, searchable_text, re.IGNORECASE) for p in rule.patterns):
                if rule.description not in seen:
                    red_flags.append(rule.description)
                    seen.add(rule.description)

        # Then check concerning flags
        for rule in self.CONCERNING_FLAGS.values():
            if any(search_asserted(p, searchable_text, re.IGNORECASE) for p in rule.patterns):
                if rule.description not in seen:
                    red_flags.append(rule.description)
                    seen.add(rule.description)
        
        return red_flags

    def _detect_context_red_flags(self, extracted_entities: Dict[str, Any],
                                  searchable_text: str) -> List[str]:
        """
        Return flags from rules that need a patient attribute as well as text.

        Today that is one rule: fainting in someone aged 60 or over. Denials are
        respected ("no fainting" raises nothing).
        """
        age = extracted_entities.get("age")
        flags: List[str] = []
        if age is None:
            return flags

        for rule in self.CONTEXT_RED_FLAGS.values():
            if "age 60" in rule.description and age < 60:
                continue
            if any(search_asserted(p, searchable_text, re.IGNORECASE) for p in rule.patterns):
                flags.append(rule.description)
        return flags

    def _detect_vital_red_flags(self,
                                additional_vitals: Optional[Dict[str, Any]]
                                ) -> Dict[str, str]:
        """
        Return {flag: tier} for every measured vital outside its critical range.

        A vital that was not measured is skipped: absent is not normal. The tier
        is carried alongside the flag because the flag text contains the value
        ("Critical oxygen level (88%)") and therefore cannot be looked up in the
        rule table by description.
        """
        if not additional_vitals:
            return {}

        flags: Dict[str, str] = {}

        temperature = additional_vitals.get("temperature")
        if temperature is not None and temperature >= 103:
            flags[f"Very high fever ({temperature:g} \u00b0F) - sepsis risk"] = "EMERGENCY"

        heart_rate = additional_vitals.get("heart_rate")
        if heart_rate is not None and (heart_rate > 120 or heart_rate < 50):
            flags[f"Critical heart rate ({heart_rate:g} bpm)"] = "EMERGENCY"

        spo2 = additional_vitals.get("spo2")
        if spo2 is not None and spo2 < 90:
            flags[f"Critical oxygen level ({spo2:g}%)"] = "EMERGENCY"

        systolic = additional_vitals.get("blood_pressure")
        if systolic is not None and str(systolic).strip() != "":
            try:
                systolic_value = float(str(systolic).split("/")[0])
            except (TypeError, ValueError):
                systolic_value = None
            if systolic_value is not None and (systolic_value > 180 or systolic_value < 80):
                flags[f"Critical blood pressure ({systolic_value:g} mmHg)"] = "EMERGENCY"

        return flags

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
            if search_asserted(trigger_pattern, searchable_text, re.IGNORECASE):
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

    # Tier of each flag. A caller that builds a risk dict by hand may omit it;
    # the router then falls back to matching the flag text against the rules.
    tiers = risk_assessment.get("red_flag_tiers") or {}
    if not isinstance(tiers, dict):
        raise TypeError(
            f"{source}['red_flag_tiers'] must be a dict of flag -> tier, "
            f"got {type(tiers).__name__}"
        )
    normalised["red_flag_tiers"] = {str(flag): str(tier) for flag, tier in tiers.items()}

    return normalised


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

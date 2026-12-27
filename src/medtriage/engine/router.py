"""
Conservative Clinical Triage Router

Routes patients to appropriate care tiers based on extracted clinical features
and identified risk factors. Uses conservative decision-making to ensure patient safety.

CARE TIERS:
- EMERGENCY: Imminent threat to life or organ system (911/ER NOW)
- URGENT: Clinical evaluation needed within 4-24 hours
- NON-URGENT: Stable, can schedule outpatient care
- HOME-CARE: Minor, self-limiting issue, can manage at home
- UNDETERMINED: Not enough (or not recognised) information to assign a tier.
  This is deliberately NOT HOME-CARE: absence of a recognised red flag is not
  evidence of a minor illness, and "when in doubt, route up" must never turn
  into "when in doubt, reassure".

PHILOSOPHY: "When in doubt, route up" - Conservative approach prioritizes safety.
"""

import json
import re
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, asdict, field

from medtriage.engine.negation import search_asserted
from medtriage.engine.extractor import validate_extracted_entities
from medtriage.engine.risk import ClinicalRiskAssessmentEngine, validate_risk_assessment
from medtriage.engine.rules import Rule, _criteria_rules
from medtriage.engine.text_normalisation import normalise


# Total order over care tiers, used to resolve competing matches with max().
# UNDETERMINED sits above NON-URGENT/HOME-CARE: "we could not tell" must never
# rank below a reassuring tier.
TIER_RANK = {
    "HOME-CARE": 0,
    "NON-URGENT": 1,
    "UNDETERMINED": 2,
    "URGENT": 3,
    "EMERGENCY": 4,
}


def tier_rank(care_tier: str) -> int:
    """Return the rank of a care tier (raises KeyError for unknown tiers)."""
    return TIER_RANK[care_tier]


@dataclass
class TriageDecision:
    """Structured output for triage routing decision."""
    care_tier: str  # "EMERGENCY" | "URGENT" | "NON-URGENT" | "HOME-CARE" | "UNDETERMINED"
    clinical_justification: str
    immediate_actions: List[str] = field(default_factory=list)
    patient_facing_message: str = ""

    def to_json(self) -> str:
        """Convert to JSON string."""
        return json.dumps(asdict(self), indent=2)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


class ClinicalTriageRouter:
    """Routes patients to appropriate care tiers."""

    # EMERGENCY ROUTING CRITERIA
    # Any of these red flags warrant immediate emergency routing
    EMERGENCY_CRITERIA = _criteria_rules({
        # Absent normal function: the *negation* is the finding, not a denial.
        # "There is no pulse" is a cardiac arrest, not "pulse denied", so these
        # keywords are matched without negation filtering (ignore_negation).
        'absent_normal_function': {
            'keywords': ['not breathing', 'is not breathing', 'stopped breathing',
                         'no pulse', 'no heartbeat', 'not responding', 'not responsive',
                         'not waking up', "won't stop bleeding", 'will not stop bleeding',
                         'bleeding will not stop', 'bleeding won\'t stop'],
            'ignore_negation': True,
            'justification': 'Absence of normal function (breathing/pulse/responsiveness) is a cardiac or respiratory arrest',
            'actions': ['Call emergency services immediately',
                        'Start CPR if the person is unresponsive and not breathing normally',
                        'Put the phone on speaker so the dispatcher can guide you'],
            'patient_message': 'Someone who is not breathing, has no pulse, or cannot be woken up needs '
                               'emergency help right now. Call your emergency number immediately and start '
                               'CPR if you know how. Put the phone on speaker so the dispatcher can guide you.',
        },

        # Cardiovascular emergencies
        'chest_pain': {
            'keywords': ['chest pain', 'chest pressure', 'crushing', 'aortic'],
            'justification': 'Acute chest pain requires immediate cardiac evaluation',
            'actions': ['Call 911 or go to emergency room immediately', 
                       'Do not drive yourself if possible',
                       'Have someone drive you or call ambulance'],
            'patient_message': 'Chest pain needs emergency care right now. Call 911 or have someone drive you to the nearest emergency room immediately. Do not drive yourself.'
        },
        
        # Respiratory emergencies
        'severe_respiratory': {
            'keywords': ['severe respiratory distress', 'unable to breathe',
                         'cannot breathe', "can't breathe", 'can not breathe',
                         'gasping', 'critical respiratory', 'stridor'],
            'justification': 'Severe respiratory compromise requires immediate airway management',
            'actions': ['Call 911 immediately',
                       'Sit upright to ease breathing',
                       'Do not wait for transport approval'],
            'patient_message': 'You\'re having severe trouble breathing and need emergency help right now. Call 911 immediately and sit upright. Do not try to drive yourself.'
        },
        
        # Neurological emergencies
        'stroke_symptoms': {
            'keywords': ['sudden weakness', 'acute focal weakness', 'sudden numbness', 'speech difficulty', 'facial droop'],
            'justification': 'Acute neurological deficit is a stroke emergency (time-critical for intervention)',
            'actions': ['Call 911 immediately - note the time symptoms started',
                       'Do not give anything to eat or drink',
                       'Keep patient lying flat or in recovery position',
                       'Note exact time of symptom onset - this is critical for treatment'],
            'patient_message': 'You\'re showing signs of stroke, which is a medical emergency that needs immediate treatment. Call 911 RIGHT NOW and remember what time your symptoms started. This timing is very important for treatment options.'
        },
        
        # Severe bleeding/trauma
        'severe_bleeding': {
            'keywords': ['severe bleeding', 'active bleeding', 'uncontrolled', 'hemorrhage', 'severe trauma', 'head injury with'],
            'justification': 'Uncontrolled bleeding or traumatic injury requires immediate intervention',
            'actions': ['Call 911',
                       'Apply firm pressure with clean cloth if bleeding',
                       'Elevate injured limb if possible',
                       'Do not remove objects impaled in wounds'],
            'patient_message': 'You have severe bleeding or a serious injury that needs emergency care. Call 911 immediately. If you can, apply firm pressure to stop the bleeding with a clean cloth.'
        },
        
        # Loss of consciousness/severe altered mental status
        'altered_consciousness': {
            'keywords': ['loss of consciousness', 'unconscious', 'unresponsive', 'severely altered mental status'],
            'justification': 'Loss of consciousness requires immediate emergency evaluation',
            'actions': ['Call 911',
                       'Place in recovery position (on side)',
                       'Monitor breathing',
                       'Do not give anything to eat/drink'],
            'patient_message': 'Loss of consciousness or extreme confusion is a medical emergency. Call 911 immediately. If the person is unresponsive, place them on their side and watch their breathing.'
        },
        
        # Severe allergic reaction/anaphylaxis
        'anaphylaxis': {
            'keywords': ['anaphylaxis', 'throat swelling', 'severe allergic', 'airway obstruction'],
            'justification': 'Anaphylaxis can rapidly progress to airway obstruction (life-threatening)',
            'actions': ['Call 911 immediately',
                       'Administer epinephrine if available',
                       'Have person lie flat with legs elevated',
                       'Have second dose of epinephrine ready'],
            'patient_message': 'Severe allergic reaction is a medical emergency requiring immediate care. Call 911 right away. If you have an EpiPen, use it now.'
        },
        
        # Severe infection with shock
        'septic_shock': {
            'keywords': ['septic shock', 'hypotension', 'critical fever', 'fever with hypotension', 'sepsis with'],
            'justification': 'Septic shock requires immediate IV intervention and antibiotics',
            'actions': ['Call 911',
                       'Lie flat with legs elevated',
                       'Keep warm with blankets',
                       'Try to drink small sips of water if able'],
            'patient_message': 'Signs of severe infection with shock require emergency care. Call 911 immediately. Lie flat and keep warm while waiting.'
        },
        
        # Suicidal/homicidal crisis
        'psychiatric_crisis': {
            'keywords': ['suicidal', 'homicidal', 'suicidal ideation', 'homicidal thoughts'],
            'justification': 'Suicidal or homicidal ideation requires immediate crisis intervention',
            'actions': ['Call 911 or crisis hotline',
                       'If person is in immediate danger, call police emergency',
                       'Do not leave person alone',
                       'Remove access to means of self-harm'],
            'patient_message': 'If you\'re thinking about hurting yourself or others, this is a crisis that needs immediate help. Call 911 or the National Suicide Prevention Lifeline at 988 RIGHT NOW. Help is available.'
        },
        
        # Poisoning/overdose
        'toxin_exposure': {
            'keywords': ['poisoning', 'overdose', 'ingestion', 'toxin'],
            'justification': 'Toxin exposure requires immediate poison control and medical intervention',
            'actions': ['Call Poison Control: 1-800-222-1222',
                       'Call 911 if patient is unconscious or severely symptomatic',
                       'Have bottle/container of substance ready for provider',
                       'Do not induce vomiting unless instructed'],
            'patient_message': 'Poisoning or overdose needs emergency help. Call Poison Control immediately at 1-800-222-1222. They will tell you exactly what to do. If you\'re having trouble breathing or are unconscious, call 911.'
        },
    }, prefix="triage.emergency", tier="EMERGENCY")

    # URGENT ROUTING CRITERIA
    # These presentations need medical evaluation within hours
    URGENT_CRITERIA = _criteria_rules({
        'moderate_chest_pain': {
            'keywords': ['chest pain', 'moderate breathing difficulty',
                         'shortness of breath', 'difficulty breathing',
                         'breathlessness', 'abnormal vitals'],
            'require_exclusion': ['chest_pain', 'severe_respiratory'],  # Don't double-count emergencies
            'justification': 'Moderate chest pain or respiratory symptoms require urgent evaluation',
            'actions': ['Go to urgent care or ER within 1-2 hours',
                       'Call your doctor for guidance',
                       'Monitor symptoms closely',
                       'Have someone available in case symptoms worsen'],
            'patient_message': 'Your symptoms need to be evaluated by a healthcare provider today. Go to an urgent care center or emergency room within the next 1-2 hours, or call your doctor for guidance on where to go.'
        },
        
        'high_fever': {
            'keywords': ['high fever', 'fever with altered mental', 'fever with weakness'],
            'require_exclusion': ['septic_shock'],
            'justification': 'High fever with systemic symptoms suggests serious infection',
            'actions': ['See doctor or go to urgent care today',
                       'Do not wait for regular appointment',
                       'Stay hydrated',
                       'Seek immediate care if symptoms worsen'],
            'patient_message': 'Your fever and other symptoms need to be checked by a doctor today. Go to an urgent care center or call your doctor right away for an urgent appointment. Don\'t wait for a regular appointment.'
        },
        
        'severe_headache': {
            'keywords': ['severe headache', 'worst headache', 'headache with fever', 'headache with neck stiffness'],
            'require_exclusion': ['stroke_symptoms'],
            'justification': 'Severe headache may indicate serious condition (SAH/meningitis)',
            'actions': ['Go to ER or urgent care today',
                       'Do not delay evaluation',
                       'Note any neck stiffness, photophobia, or fever',
                       'Call 911 if symptoms worsen dramatically'],
            'patient_message': 'Severe headaches need urgent medical evaluation. Go to an emergency room or urgent care center today. This is not something to wait on.'
        },
        
        'severe_pain': {
            'keywords': ['severe pain', 'acute pain', 'sudden severe'],
            'require_exclusion': ['chest_pain', 'severe_bleeding'],
            'justification': 'Severe acute pain requires urgent evaluation to rule out serious causes',
            'actions': ['Go to urgent care or ER today',
                       'Avoid food and fluids until evaluated',
                       'Take pain medication if appropriate',
                       'Have imaging or lab work ready'],
            'patient_message': 'Your severe pain needs prompt medical attention. Go to an urgent care center or emergency room today. Don\'t wait - this needs to be checked out quickly.'
        },
        
        'altered_mental_status': {
            'keywords': ['confused', 'disoriented', 'altered mental', 'confusion'],
            'require_exclusion': ['loss_of_consciousness'],
            'justification': 'Altered mental status requires urgent evaluation to identify cause',
            'actions': ['Go to urgent care or ER today',
                       'Have someone stay with patient',
                       'Bring list of medications',
                       'Check blood sugar if diabetic'],
            'patient_message': 'Confusion or unusual behavior needs urgent medical evaluation. Go to an urgent care center or emergency room today. Have someone go with you if possible.'
        },
        
        # Restored after the checklist scorer was retired: it used to send "Signs
        # of infection (redness, warmth)" to NEEDS DOCTOR, and no rule matched it
        # afterwards. Tiered URGENT (be seen today) rather than NON-URGENT
        # because a spreading skin infection can become a systemic one quickly;
        # conservative choice, unverified, awaiting clinician review.
        'skin_infection': {
            'keywords': ['signs of infection', 'skin infection', 'wound infection',
                         'infected wound'],
            'justification': 'Signs of a skin or wound infection (spreading redness, warmth, '
                             'pus) need same-day assessment; an untreated skin infection can '
                             'spread quickly.',
            'actions': ['Have the area looked at today at urgent care or your doctor',
                        'Mark the edge of any redness so you can tell whether it is spreading',
                        'Go to the ER if there is fever, red streaks, or severe pain'],
            'patient_message': 'Redness and warmth around a cut or rash can mean an infection is '
                               'starting. Have it looked at today - urgent care or your doctor can '
                               'check it quickly. Go to the emergency department if you develop a '
                               'fever, red streaks spreading from the area, or it becomes very '
                               'painful.'
        },
        'severe_vomiting_diarrhea': {
            'keywords': ['persistent vomiting', 'severe diarrhea', 'unable to keep down', 'bloody vomit'],
            'require_exclusion': ['severe_bleeding'],
            'justification': 'Severe GI symptoms lead to dehydration and require urgent evaluation',
            'actions': ['Go to urgent care or ER today',
                       'Sip small amounts of clear fluids',
                       'Do not eat solid food yet',
                       'Monitor for signs of dehydration'],
            'patient_message': 'Severe vomiting or diarrhea can quickly lead to dehydration. Go to an urgent care center or emergency room today for IV fluids and evaluation.'
        },
    }, prefix="triage.urgent", tier="URGENT")

    # NON-URGENT ROUTING CRITERIA
    # These can be scheduled for routine outpatient care
    NON_URGENT_CRITERIA = _criteria_rules({
        'mild_respiratory': {
            'keywords': ['cough', 'sore throat', 'mild respiratory', 'runny nose', 'congestion'],
            'require_exclusion': ['severe_respiratory', 'high_fever'],
            'justification': 'Mild respiratory symptoms are typically viral and self-limited',
            'actions': ['Schedule routine doctor visit',
                       'Use home remedies (steam, rest, fluids)',
                       'Over-the-counter medications as needed',
                       'Seek care if symptoms worsen'],
            'patient_message': 'Your cold or mild cough is probably viral and will likely get better on its own. Drink plenty of fluids, get rest, and use over-the-counter medications if needed. Schedule a regular doctor visit if symptoms don\'t improve in a week or get worse.'
        },
        
        'mild_gi': {
            'keywords': ['mild nausea', 'mild stomach ache', 'mild diarrhea', 'indigestion'],
            'require_exclusion': ['severe_pain', 'severe_vomiting'],
            'justification': 'Mild GI symptoms are often self-limiting',
            'actions': ['Try dietary modifications',
                       'Rest and hydration',
                       'Over-the-counter antacids if appropriate',
                       'Schedule routine visit if persistent'],
            'patient_message': 'Your mild stomach symptoms often improve with rest and fluids. Eat bland foods, stay hydrated, and avoid things that irritate your stomach. If symptoms persist beyond a week, schedule a doctor visit.'
        },
        
        'minor_ache_pain': {
            'keywords': ['mild pain', 'ache', 'soreness', 'minor'],
            'require_exclusion': ['severe_pain', 'chest_pain'],
            'justification': 'Minor aches and pains are typically musculoskeletal',
            'actions': ['Rest the affected area',
                       'Ice for first 48 hours, then heat',
                       'Over-the-counter pain relief',
                       'Gentle stretching as tolerated'],
            'patient_message': 'Minor aches and pains often improve with rest and time. Use ice, over-the-counter pain relief, and rest the area. You can usually manage this at home.'
        },
        
        # Restored after the checklist scorer was retired. A first faint warrants
        # an ECG, so this is not HOME-CARE; it is also not URGENT for a young
        # adult who is now well. Age >= 60 is escalated to EMERGENCY by the
        # risk.fainting.elderly rule. Conservative choice, unverified.
        'fainting': {
            'keywords': ['fainting', 'fainted', 'syncope', 'passed out'],
            'justification': 'Fainting (syncope) reported. A first faint needs a clinician to '
                             'check for a heart-rhythm cause even when the person feels normal '
                             'now, but it does not by itself require emergency care under 60.',
            'actions': ['Book an appointment within 3 days',
                        'Do not drive until a clinician has cleared you',
                        'Go to the ER if it happens again, or with chest pain or palpitations'],
            'patient_message': 'Fainting can be harmless, but it can also be the first sign of a '
                               'heart-rhythm problem. Book a routine appointment in the next few '
                               'days and do not drive until a clinician has cleared you. Call '
                               'emergency services if you faint again, have chest pain, or your '
                               'heart races.'
        },
        'skin_issues': {
            'keywords': ['rash', 'itching', 'mild skin', 'wound care'],
            'require_exclusion': ['severe_bleeding', 'anaphylaxis'],
            'justification': 'Minor skin issues can typically be managed outpatient',
            'actions': ['Keep area clean and dry',
                       'Use over-the-counter creams if appropriate',
                       'Monitor for signs of infection',
                       'Schedule routine visit if persists'],
            'patient_message': 'Minor skin issues usually clear up with good hygiene and time. Keep the area clean and dry. Use over-the-counter creams if you need them. Schedule a routine doctor visit if it doesn\'t improve or gets worse.'
        },
    }, prefix="triage.non_urgent", tier="NON-URGENT")

    # HOME-CARE ROUTING CRITERIA
    # Minor, self-limiting issues manageable at home
    HOME_CARE_CRITERIA = _criteria_rules({
        'minor_symptoms': {
            'keywords': ['mild', 'minor', 'minimal'],
            'require_exclusion': ['severe', 'acute', 'emergency'],
            'justification': 'Minor symptoms typically resolve with supportive care',
            'actions': ['Rest and hydration',
                       'Monitor symptoms',
                       'Use over-the-counter remedies as needed',
                       'Contact doctor only if symptoms worsen or persist'],
            'patient_message': 'Your symptoms are mild and should improve with rest, fluids, and time. Most viral illnesses resolve on their own. Keep an eye on how you\'re feeling, and call your doctor if things get worse or don\'t improve in a week.'
        },
    }, prefix="triage.home_care", tier="HOME-CARE")

    # A match rejected by ``require_exclusion`` is evidence of *higher* acuity,
    # so a veto must never leave the patient in a lower tier.
    EXCLUSION_FLOOR_CRITERIA = _criteria_rules({
        'vetoed_match': {
            'keywords': [],
            'justification': 'The only matching criteria were vetoed by higher-severity terms '
                             'in the same text, so this cannot be treated as a minor complaint',
            'actions': [
                'Treat as needing urgent evaluation today',
                'Go to urgent care or call your doctor now; call emergency services '
                'if symptoms are severe or worsening',
            ],
            'patient_message': 'Your description contains terms that conflict with a low-risk '
                               'assessment, so we are not treating this as minor. Please arrange '
                               'urgent medical evaluation today, or call emergency services if you '
                               'feel very unwell.',
        },
    }, prefix="triage.floor", tier="URGENT")

    # UNDETERMINED ROUTING CRITERIA
    # Used when no criteria match, including empty input. Never silently
    # downgrade to HOME-CARE: "not recognised" is not "not serious".
    UNDETERMINED_CRITERIA = _criteria_rules({
        'no_criteria_match': {
            'keywords': [],
            'justification': 'No red flag or triage criterion matched the available information; '
                             'a care tier cannot be assigned from this input',
            'actions': [
                'Do not treat this as reassurance - contact a clinician today',
                'Collect a fuller history (onset, duration, severity, associated symptoms) '
                'and vitals before you call',
                'Call emergency services now if any red flag develops (chest pain, '
                'breathlessness, fainting, heavy bleeding, one-sided weakness)',
            ],
            'patient_message': 'We could not work out a safe care recommendation from what was entered. '
                               'That is not the same as "nothing is wrong". Please contact a healthcare '
                               'professional today, and call emergency services immediately if you feel '
                               'very unwell or your symptoms get worse.',
        },
    }, prefix="triage.undetermined", tier="UNDETERMINED")

    # Rule ids used by the fallback paths (see ``rules.py`` for the schema).
    UNDETERMINED_RULE_ID = "triage.undetermined.no_criteria_match"
    EXCLUSION_FLOOR_RULE_ID = "triage.floor.vetoed_match"

    def __init__(self):
        """Initialize the triage router."""
        # Merged view of every criteria table, used to resolve the category names
        # that appear in ``require_exclusion``.
        self._exclusion_vetoed = False
        # Keyed by the historical category name, i.e. the last segment of the
        # rule id ("triage.urgent.high_fever" -> "high_fever"), because
        # ``require_exclusion`` refers to categories by that name.
        self._all_criteria: Dict[str, Rule] = {}
        for table in (self.EMERGENCY_CRITERIA, self.URGENT_CRITERIA,
                      self.NON_URGENT_CRITERIA, self.HOME_CARE_CRITERIA):
            for rule in table.values():
                self._all_criteria[rule.id.rsplit(".", 1)[-1]] = rule

    def route(self, extracted_entities: Dict[str, Any],
              risk_assessment: Dict[str, Any],
              additional_vitals: Optional[Dict[str, Any]] = None) -> TriageDecision:
        """
        Route patient to appropriate care tier.
        
        Args:
            extracted_entities: Output from MedicalEntityExtractor
            risk_assessment: Output from ClinicalRiskAssessmentEngine
            additional_vitals: Optional vital signs dict
            
        Returns:
            TriageDecision with care tier assignment
        """
        # CONSERVATIVE ROUTING: Check emergency first, then urgent, etc.
        # "When in doubt, route up"

        # Step 0: Validate inputs so malformed data fails loudly instead of
        # silently routing (e.g. symptoms_found as a bare string used to be
        # iterated character by character and returned HOME-CARE).
        extracted_entities = validate_extracted_entities(extracted_entities)
        risk_assessment = validate_risk_assessment(risk_assessment)

        # Keep only measured values; a None must not read as "temperature None".
        additional_vitals = {
            key: value
            for key, value in (additional_vitals or {}).items()
            if value is not None and str(value).strip() != ""
        }

        self._exclusion_vetoed = False

        # Searchable text is needed by every step below, including the red-flag
        # fallback (a non-critical flag must not cap the tier below what the
        # EMERGENCY rules say).
        searchable_text = self._prepare_searchable_text(
            extracted_entities, risk_assessment, additional_vitals
        )

        # Step 1: Check for RED FLAGS from risk assessment (strongest signal).
        #
        # The tier of a flag comes from the rule that raised it, so there is no
        # second keyword list here to drift out of step with the rule tables.
        # That duplicate list is why a critical "Seizure activity" flag used to
        # floor at URGENT while "chest pain" went to EMERGENCY.
        if risk_assessment.get('red_flags_present') and len(risk_assessment['red_flags_present']) > 0:
            red_flags = risk_assessment['red_flags_present']
            flag_tiers = self._resolve_flag_tiers(
                red_flags, risk_assessment.get('red_flag_tiers') or {}
            )

            for flag in red_flags:
                if flag_tiers.get(flag) == 'EMERGENCY':
                    return self._create_decision_from_red_flag(
                        'EMERGENCY', flag, extracted_entities, risk_assessment
                    )

            # A flag below EMERGENCY tier must not *cap* the tier: if the same
            # text (the flag wording is part of the searchable text) matches an
            # EMERGENCY rule, the patient gets EMERGENCY. This is also what
            # serves callers that hand-build a risk dict without tiers.
            emergency_match = self._check_criteria_match(
                searchable_text, self.EMERGENCY_CRITERIA
            )
            if emergency_match is not None:
                return self._create_decision(
                    'EMERGENCY', emergency_match, extracted_entities, risk_assessment
                )

            # If we have red flags but they're not EMERGENCY-level
            # They should go to URGENT at minimum
            return self._create_decision_from_red_flag(
                'URGENT', red_flags[0], extracted_entities, risk_assessment
            )

        # Step 3: Collect *every* matching tier, then take the highest-ranked one.
        # Resolving with max(TIER_RANK) means no table ordering or veto can quietly
        # downgrade a patient who matched a more severe tier.
        matches = {}
        for care_tier, criteria_table in (
            ('EMERGENCY', self.EMERGENCY_CRITERIA),
            ('URGENT', self.URGENT_CRITERIA),
            ('NON-URGENT', self.NON_URGENT_CRITERIA),
            ('HOME-CARE', self.HOME_CARE_CRITERIA),
        ):
            criteria = self._check_criteria_match(searchable_text, criteria_table)
            if criteria:
                matches[care_tier] = criteria

        if matches:
            care_tier = max(matches, key=tier_rank)
            criteria = matches[care_tier]
        else:
            care_tier = 'UNDETERMINED'
            criteria = self.UNDETERMINED_CRITERIA[self.UNDETERMINED_RULE_ID]

        # Step 4: A vetoed match is evidence of *higher* acuity, so a failed
        # exclusion floors the result at URGENT instead of letting the patient
        # land in a reassuring tier.
        if self._exclusion_vetoed and tier_rank(care_tier) < TIER_RANK['URGENT']:
            care_tier = 'URGENT'
            criteria = self.EXCLUSION_FLOOR_CRITERIA[self.EXCLUSION_FLOOR_RULE_ID]

        return self._create_decision(
            care_tier,
            criteria,
            extracted_entities,
            risk_assessment
        )

    def _prepare_searchable_text(self, extracted_entities: Dict[str, Any],
                                 risk_assessment: Dict[str, Any],
                                 additional_vitals: Optional[Dict[str, Any]] = None) -> str:
        """Prepare combined searchable text from all inputs."""
        text_parts = []
        
        # Add extracted entities
        if extracted_entities.get('chief_complaint'):
            text_parts.append(extracted_entities['chief_complaint'])
        
        if extracted_entities.get('symptoms_found'):
            text_parts.append(', '.join(extracted_entities['symptoms_found']))
        
        # Add red flags from risk assessment
        if risk_assessment.get('red_flags_present'):
            text_parts.append(', '.join(risk_assessment['red_flags_present']))
        
        # Add vital signs
        if additional_vitals:
            if additional_vitals.get('blood_pressure'):
                text_parts.append(f"blood pressure {additional_vitals['blood_pressure']}")
            if additional_vitals.get('temperature'):
                text_parts.append(f"temperature {additional_vitals['temperature']}")
            if additional_vitals.get('heart_rate'):
                text_parts.append(f"heart rate {additional_vitals['heart_rate']}")
            if additional_vitals.get('spo2'):
                text_parts.append(f"SpO2 {additional_vitals['spo2']}")
        
        # Fields are separated by a clause boundary: otherwise a denial in the
        # chief complaint ("no fever") would negate symptoms extracted from a
        # later sentence ("I have a bad cough").
        # Same canonical form as the extractor and the risk engine, so a
        # pattern cannot match in one engine and miss in another.
        return normalise(' . '.join(text_parts))

    def _check_criteria_match(self, searchable_text: str,
                              criteria_dict: Dict[str, Rule]) -> Optional[Rule]:
        """
        Return the first rule whose pattern appears in the text.

        Matching is word-bounded, negation-aware ("no chest pain" does not match
        the "chest pain" pattern) and honours ``require_exclusion``: if any
        exclusion term is present, the hit is discarded and remembered, because a
        vetoed low-tier match is evidence of *higher* acuity.
        """
        for rule in criteria_dict.values():
            for pattern_text in rule.patterns:
                # Word boundaries avoid partial matches (e.g. "pain" in "painting").
                pattern = r'\b' + re.escape(pattern_text.lower()) + r'\b'
                matched = (re.search(pattern, searchable_text)
                           if rule.ignore_negation
                           else search_asserted(pattern, searchable_text))
                if not matched:
                    continue

                if rule.require_exclusion and self._has_exclusion_term(
                    searchable_text, rule.require_exclusion
                ):
                    # e.g. HOME-CARE "mild" must not win when "severe" is present.
                    self._exclusion_vetoed = True
                    continue

                return rule

        return None

    def _resolve_flag_tiers(self, red_flags: List[str],
                            known_tiers: Dict[str, str]) -> Dict[str, str]:
        """
        Return a tier for every flag, derived from the rule tables if necessary.

        Flags produced by this repository's risk engine already carry their tier.
        A hand-built risk dict (the JSON box, a caller outside this repo, an older
        export) does not, and rather than falling back to a second hand-written
        keyword list - which is how "Seizure activity" used to be treated as
        URGENT - the flag text is matched against the rules themselves and the
        most severe matching rule wins.
        """
        resolved = dict(known_tiers)
        engine = ClinicalRiskAssessmentEngine()
        tables = (
            engine.ABSENCE_RED_FLAGS, engine.CRITICAL_RED_FLAGS,
            engine.CONCERNING_FLAGS, engine.VITAL_RED_FLAGS,
            engine.CONTEXT_RED_FLAGS,
        )

        for flag in red_flags:
            if flag in resolved:
                continue
            text = normalise(flag)
            best = None
            for table in tables:
                for rule in table.values():
                    if normalise(rule.description) == text:
                        matched = True
                    else:
                        matched = any(
                            re.search(pattern, text, re.IGNORECASE)
                            for pattern in rule.patterns
                        )
                    if not matched:
                        continue
                    if best is None or tier_rank(rule.tier) > tier_rank(best):
                        best = rule.tier
            # Unknown wording keeps the conservative default: a flag we cannot
            # attribute is treated as at least urgent.
            resolved[flag] = best or 'URGENT'

        return resolved

    def _has_exclusion_term(self, searchable_text: str, exclusions: List[str]) -> bool:
        """
        Return True when any exclusion term is asserted in the text.

        ``require_exclusion`` entries are either other criteria *category names*
        ("severe_respiratory", "chest_pain") or plain words ("severe", "acute").
        Category names are resolved to that category's keywords; plain words are
        matched literally. Previously the whole block was a no-op, so a
        HOME-CARE "mild" hit could win even when "severe" was also present.
        """
        for exclusion in exclusions:
            referenced = self._all_criteria.get(exclusion)
            terms = list(referenced.patterns) if referenced else [exclusion.replace('_', ' ')]
            if not terms:
                continue
            alternation = '|'.join(re.escape(term.lower()) for term in terms)
            pattern = r'\b(?:' + alternation + r')\b'
            if search_asserted(pattern, searchable_text):
                return True
        return False

    def _create_decision(self, care_tier: str, rule: Rule,
                        extracted_entities: Dict[str, Any],
                        risk_assessment: Dict[str, Any]) -> TriageDecision:
        """Create a triage decision from a rule."""
        return TriageDecision(
            care_tier=care_tier,
            clinical_justification=rule.justification or 'Clinical evaluation required',
            immediate_actions=list(rule.actions),
            patient_facing_message=rule.patient_message,
        )

    def _create_decision_from_red_flag(self, care_tier: str, red_flag: str,
                                      extracted_entities: Dict[str, Any],
                                      risk_assessment: Dict[str, Any]) -> TriageDecision:
        """Create a triage decision based on a red flag."""
        # Map red flag to appropriate template
        templates = {
            'EMERGENCY': {
                'justification': f'Critical red flag detected: {red_flag}',
                'actions': [
                    'Call 911 immediately',
                    'Do not delay seeking emergency care',
                    'Inform provider of this concern'
                ],
                'patient_message': 'This is a medical emergency. Call 911 immediately. Do not wait or drive yourself to the hospital.'
            },
            'URGENT': {
                'justification': f'Red flag identified requiring urgent evaluation: {red_flag}',
                'actions': [
                    'Go to emergency room or urgent care immediately',
                    'Do not delay',
                    'Bring list of current medications'
                ],
                'patient_message': 'Your symptoms need urgent medical evaluation. Go to an emergency room or urgent care center right away.'
            }
        }
        
        template = templates.get(care_tier, templates['URGENT'])
        return TriageDecision(
            care_tier=care_tier,
            clinical_justification=template['justification'],
            immediate_actions=template['actions'],
            patient_facing_message=template['patient_message']
        )


def route_patient(extracted_entities: Dict[str, Any],
                 risk_assessment: Dict[str, Any],
                 additional_vitals: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Convenience function to route patient to care tier.
    
    Args:
        extracted_entities: Output from MedicalEntityExtractor
        risk_assessment: Output from ClinicalRiskAssessmentEngine
        additional_vitals: Optional vital signs dict
        
    Returns:
        Dictionary with triage decision
    """
    router = ClinicalTriageRouter()
    decision = router.route(extracted_entities, risk_assessment, additional_vitals)
    return decision.to_dict()


def route_patient_json(extracted_entities: Dict[str, Any],
                      risk_assessment: Dict[str, Any],
                      additional_vitals: Optional[Dict[str, Any]] = None) -> str:
    """
    Convenience function to route patient and return JSON.
    
    Args:
        extracted_entities: Output from MedicalEntityExtractor
        risk_assessment: Output from ClinicalRiskAssessmentEngine
        additional_vitals: Optional vital signs dict
        
    Returns:
        JSON string with triage decision
    """
    router = ClinicalTriageRouter()
    decision = router.route(extracted_entities, risk_assessment, additional_vitals)
    return decision.to_json()


if __name__ == "__main__":
    # Example usage
    sample_entities = {
        "age": 55,
        "sex": "male",
        "chief_complaint": "Acute chest pain",
        "symptoms_found": ["chest pain", "shortness of breath"],
        "timeline_onset": "30 minutes ago",
        "aggravating_or_alleviating_factors": []
    }
    
    sample_risk = {
        "red_flags_present": ["Chest pain/pressure (ACS/MI risk)"],
        "critical_missing_data_points": [],
        "worst_case_scenarios_to_exclude": ["Acute Myocardial Infarction"]
    }
    
    sample_vitals = {
        "blood_pressure": "145/90",
        "heart_rate": 105,
        "spo2": 94
    }
    
    result = route_patient(sample_entities, sample_risk, sample_vitals)
    print(json.dumps(result, indent=2))

"""
Expert Medical Entity Extractor

Analyzes raw, messy narrative from patients/caregivers and extracts:
- Demographics (age, sex)
- Chief complaint
- Symptoms
- Timeline/onset
- Aggravating/alleviating factors

GUARDRAIL: Extracts ONLY what is explicitly stated. 
Does NOT interpret, diagnose, or assign severity.

Denied symptoms are extracted separately (``negated_symptoms``) so that
downstream risk/triage code never treats "no chest pain" as chest pain.
"""

import re
import json
from typing import Dict, List, Match, Optional, Any, Tuple
from dataclasses import dataclass, asdict

from medtriage.engine.negation import (
    TAG_HYPOTHETICAL,
    TAG_OTHER,
    TAG_PAST,
    context,
    document_experiencer,
    is_negated,
    looks_hypothetical,
)
from medtriage.engine.text_normalisation import normalise, tidy


@dataclass
class MedicalEntity:
    """Structured output for extracted medical entities."""
    age: Optional[int] = None
    sex: Optional[str] = None
    chief_complaint: str = ""
    symptoms_found: List[str] = None
    timeline_onset: str = ""
    aggravating_or_alleviating_factors: List[str] = None
    negated_symptoms: List[str] = None
    #: Pre-existing conditions (diabetes, pregnancy, ...). The free-text
    #: extractor does not recognise these yet, so it always returns an empty
    #: list; the checklist front door fills them in. Recorded, never used as a
    #: symptom.
    risk_factors: List[str] = None
    #: The words this extraction came from, kept verbatim. Corrections happen to
    #: ``symptoms_found``; the original wording must survive so the clinician
    #: handoff can show what was actually said. Never matched against rules.
    raw_narrative: str = ""
    #: Findings recorded as history ("I had a seizure as a child"). Shown and
    #: handed off, never scored as an active emergency.
    historical_symptoms: List[str] = None
    #: Findings that were asked about rather than reported ("could this be a
    #: stroke?"). Never scored, but never silent either.
    hypothetical_symptoms: List[str] = None
    #: Non-default ConText tags per finding, e.g. ``{"chest pain": ["family/other"]}``.
    context_tags: Dict[str, List[str]] = None
    #: "patient" or "other" - who the advice should be addressed to.
    experiencer: str = "patient"
    #: True when the message was a question about a possibility.
    hypothetical_question: bool = False

    def __post_init__(self):
        if self.symptoms_found is None:
            self.symptoms_found = []
        if self.aggravating_or_alleviating_factors is None:
            self.aggravating_or_alleviating_factors = []
        if self.negated_symptoms is None:
            self.negated_symptoms = []
        if self.risk_factors is None:
            self.risk_factors = []
        if self.historical_symptoms is None:
            self.historical_symptoms = []
        if self.hypothetical_symptoms is None:
            self.hypothetical_symptoms = []
        if self.context_tags is None:
            self.context_tags = {}

    def to_json(self) -> str:
        """Convert to JSON string."""
        return json.dumps(asdict(self), indent=2)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


class MedicalEntityExtractor:
    """Extracts medical entities from raw narrative text."""

    # Common symptom keywords (mapped to normalized forms)
    SYMPTOMS_KEYWORDS = {
        # Respiratory
        r'\bcough(?:ing)?\b': 'cough',
        r'\bsore\s+throat\b': 'sore throat',
        r'\bshortn?ess\s+of\s+breath\b': 'shortness of breath',
        r'\bwheezing?\b': 'wheezing',
        r'\bsneezing?\b': 'sneezing',
        r'\bstuffed?\s+up\b': 'congestion',
        r'\bcongestion\b': 'congestion',
        r'\brunny?\s+nose\b': 'runny nose',
        r'\bnasal\s+congestion\b': 'nasal congestion',
        
        # Digestive
        r'\bnausea\b': 'nausea',
        r'\bvomiting?\b': 'vomiting',
        r'\bdiarrhea\b': 'diarrhea',
        r'\bconstipation\b': 'constipation',
        r'\bstomach\s+ache\b': 'stomach ache',
        r'\babdominal\s+pain\b': 'abdominal pain',
        r'\bheartburn\b': 'heartburn',
        r'\blose\s+appetite\b': 'loss of appetite',
        r'\bloss\s+of\s+appetite\b': 'loss of appetite',
        
        # General/Systemic
        r'\bfever\b': 'fever',
        r'\bfeeling\s+hot\b': 'fever',
        r'\bchills\b': 'chills',
        r'\bfatigue\b': 'fatigue',
        r'\btired(?:ness)?\b': 'fatigue',
        r'\bweak(?:ness)?\b': 'weakness',
        r'\bbody\s+aches?\b': 'body aches',
        r'\bache(?:s)?\b': 'aches',
        r'\bnight\s+sweats\b': 'night sweats',
        r'\bsweating\b': 'sweating',
        r'\bweight\s+loss\b': 'weight loss',
        
        # Neurological
        r'\bheadache\b': 'headache',
        r'\bmigraine\b': 'migraine',
        r'\b(?:blurred?|blurry)\s+vision\b': 'blurred vision',
        r'\bnumb(?:ness)?\b': 'numbness',
        r'\btingling\b': 'tingling',
        r'\bdizziness?\b': 'dizziness',
        r'\bvertig[oe]\b': 'vertigo',
        r'\bconfusion\b': 'confusion',
        r'\bconfused\b': 'confusion',
        r'\bseizure\b': 'seizure',
        r'\bfainting\b': 'fainting',
        r'\b(?:lose|loss\s+of)\s+consciousness\b': 'loss of consciousness',
        r'\btremor(?:s)?\b': 'tremors',
        
        # Pain/Chest
        r'\b(?:chest|thoracic)\s+(?:pain|pressure|tightness|discomfort|ache)\b': 'chest pain',
        r'\bpain\s+(?:\w+\s+)*(?:in\s+)?(?:the\s+)?chest\b': 'chest pain',
        r'\bpressure\s+(?:\w+\s+)*(?:in\s+)?(?:the\s+)?chest\b': 'chest pressure',
        
        # Skin
        r'\brash\b': 'rash',
        r'\bitching?\b': 'itching',
        r'\bswelling\b': 'swelling',
        r'\bswollen\b': 'swelling',
        r'\brunis(?:h)?\b': 'bruising',
        r'\bbruise(?:s|d)?\b': 'bruising',
        r'\bcut\b': 'cut',
        r'\bwound\b': 'wound',
        r'\bburn(?:ing)?\b': 'burn',
        r'\bredness?\b': 'redness',
        r'\bwarmth\b': 'warmth',
        r'\binfection\b': 'infection',
        r'\binfected\b': 'infection',
        r'\bskin\s+discoloration\b': 'skin discoloration',
        
        # Other
        r'\ballerg(?:y|ic)\b': 'allergic reaction',
        r'\bhives\b': 'hives',
    }

    # Timeline keywords
    TIMELINE_KEYWORDS = {
        r'\b(\d+)\s*(?:days?|d)\b': '{} days',
        r'\b(\d+)\s*(?:weeks?|w)\b': '{} weeks',
        r'\b(\d+)\s*(?:months?|m)\b': '{} months',
        r'\byesterday\b': 'yesterday',
        r'\btoday\b': 'today',
        r'\bthis\s+morning\b': 'this morning',
        r'\blast\s+night\b': 'last night',
        r'\bsince\s+yesterday\b': 'since yesterday',
        r'\bsince\s+([a-zA-Z]+\s+\d+)\b': 'since {}',
        r'\b(2\d{3})\b': '{}',  # Year
        r'\b(january|february|march|april|may|june|july|august|september|october|november|december)\b': '{}',
        r'\baround\s+(\d+)\s*(?:days?|d|weeks?|w|months?|m)\b': 'around {}',
        r'\babout\s+(\d+)\s*(?:days?|d|weeks?|w|months?|m)\b': 'about {}',
    }

    # Aggravating/Alleviating factor keywords
    FACTOR_KEYWORDS = {
        # Alleviating first (more specific)
        r'\b(?:pain|symptoms?|feeling|ache)\s+(?:improves?|better|eases?|relieved?|helps?|reduced?)\s+(?:with|when|after|by)\s+([^,.\n;]+)': 'improves with {}',
        r'\b(?:improves?|better|eases?|helps?|relieved?)\s+(?:with|when|after|by)\s+([^,.\n;]+)': 'improves with {}',
        r'\brelieves?\s+(?:the\s+)?(?:pain|symptoms?|ache)\b': 'provides relief',
        r'\b(rest|sleep|ice|heat|massage|medication)\s+(?:helps?|improves?|eases?)': 'improves with {}',
        r'\b(?:when\s+)?(?:i|taking|took|uses?)\s+(rest|sleep|medication|ibuprofen|aspirin|tylenol)': 'improves with {}',
        r'\b(rest|sleep|lying\s+down|sitting|elevation)\s+(?:makes?|its?)\s+(?:better|improves?)': 'improves with {}',
        
        # Aggravating
        r'\b(?:symptoms?|pain|ache)\s+(?:worsens?|worse|aggravates?|flares?)\s+(?:when|after|with|during)\s+([^,.\n;]+)': 'worsens when {}',
        r'\b(?:worsens?|worse|aggravates?|flares?)\s+(?:when|after|with|during)\s+([^,.\n;]+)': 'worsens when {}',
        r'\b(?:when|if|after)\s+([^,.\n;]{5,30}?)\s+(?:it\s+)?(?:worsens?|gets?\s+worse|hurts?\s+more)': 'worsens when {}',
        r'\b(?:walking|climbing|stairs|exercise|movement|activity|touching|pressure)\s+(?:makes?|worsens?|aggravates?)': 'worsens with {}',
    }

    # Demographics keywords
    AGE_PATTERN = r'(?:age\s+)?(\d{1,3})\s*(?:years?|yo|y\.o\.|yrs?|old)'
    SEX_PATTERN = r'\b(male|female|man|woman|boy|girl|he|she|son|daughter)\b'

    def __init__(self):
        """Initialize the extractor with compiled regex patterns."""
        self.symptom_patterns = {
            re.compile(pattern, re.IGNORECASE): normalized
            for pattern, normalized in self.SYMPTOMS_KEYWORDS.items()
        }

    def extract(self, narrative: str) -> MedicalEntity:
        """
        Extract medical entities from raw narrative text.
        
        Args:
            narrative: Raw text from patient/caregiver
            
        Returns:
            MedicalEntity object with extracted information
        """
        # normalise() collapses whitespace, newlines included - but a newline is a
        # clause boundary for negation and ConText, so it is re-inserted as one
        # before matching. Without this, "no chest pain\nchest pain" denied both
        # mentions and "as a child\nfever" filed a live fever as history.
        narrative_lower = " . ".join(
            normalise(line) for line in str(narrative or "").splitlines() if line.strip()
        )

        entity = MedicalEntity()

        # Keep the words the patient actually used. Corrections edit
        # ``symptoms_found``; this field is never matched against rules, so a
        # removed finding cannot keep firing through it.
        entity.raw_narrative = str(narrative or "")

        # Extract age
        entity.age = self._extract_age(narrative_lower)
        
        # Extract sex/gender
        entity.sex = self._extract_sex(narrative_lower)
        
        # Extract chief complaint (first sentence or opening clause)
        # Show the complaint back with its own casing, but with typographic
        # quotes/whitespace tidied so it does not look corrupted.
        entity.chief_complaint = self._extract_chief_complaint(tidy(narrative))
        
        # Extract symptoms, split by negation and by ConText
        (entity.symptoms_found, entity.negated_symptoms, entity.historical_symptoms,
         entity.hypothetical_symptoms, entity.context_tags) = self._split_symptoms(narrative_lower)

        # Who the advice should be addressed to. Findings decide first: if any
        # scored finding is the typist's own ("my dad had a stroke in 2018, and
        # now I have chest pain"), the advice is about "you". Only when every
        # scored finding belongs to someone else - or when nothing was scored at
        # all, as with "my child is not breathing" - is it about that person.
        other_findings = {
            finding for finding, tags in entity.context_tags.items()
            if TAG_OTHER in tags
        }
        own_findings = [
            finding for finding in entity.symptoms_found
            if finding not in other_findings
        ]
        if own_findings:
            entity.experiencer = "patient"
        elif other_findings:
            entity.experiencer = "other"
        else:
            entity.experiencer = document_experiencer(narrative_lower)
        entity.hypothetical_question = looks_hypothetical(narrative_lower)
        
        # Extract timeline/onset
        entity.timeline_onset = self._extract_timeline(narrative_lower)
        
        # Extract aggravating/alleviating factors
        entity.aggravating_or_alleviating_factors = self._extract_factors(narrative_lower)
        
        return entity

    def _extract_age(self, text: str) -> Optional[int]:
        """Extract age from text. Returns first valid age found."""
        # Try different age patterns (with negative lookbehind to avoid leading dash)
        patterns = [
            r'(?<![-\d])(?:age\s+)?(\d{1,3})\s*(?:-\s*)?(?:years?|yo|y\.o\.|yrs?|old)',  # no leading dash or digit
            r'(?:is|am|are|was|were)\s+(\d{1,3})(?:\s+years?)?(?:\s+old)?',  # "is 68" or "is 68 years old"
            r'(?:^|\s)age\s+(\d{1,3})',
            r'(?:^|\s)(\d{1,3})\s+(?:years?\s+)?old\b',  # "68 years old"
        ]
        
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                try:
                    age_str = match.group(1).strip()
                    age = int(age_str)
                    # Validate reasonable age range
                    if 0 <= age <= 150:
                        return age
                except (ValueError, IndexError):
                    pass
        return None

    def _extract_sex(self, text: str) -> Optional[str]:
        """Extract sex/gender from text."""
        # Look for explicit sex mentions
        female_patterns = [
            r'\bfemale\b', 
            r'\bwoman\b', 
            r'\bgirl\b', 
            r'\bdaughter\b',
            r'\b(?:she|her)\b'
        ]
        male_patterns = [
            r'\bmale\b', 
            r'\bman\b', 
            r'\bboy\b', 
            r'\bson\b',
            r'\b(?:he|him)\b'
        ]
        
        for pattern in female_patterns:
            if re.search(pattern, text, re.IGNORECASE):
                return "female"
        
        for pattern in male_patterns:
            if re.search(pattern, text, re.IGNORECASE):
                return "male"
        
        return None

    def _extract_chief_complaint(self, text: str) -> str:
        """
        Extract chief complaint - typically the first statement.
        Returns the first 1-2 sentences.
        """
        sentences = re.split(r'[.!?]\s+', text)
        if sentences:
            # Clean and return first sentence, max 200 chars
            chief = sentences[0].strip()
            return chief[:200] if len(chief) > 200 else chief
        return ""

    def _extract_symptoms(self, text: str) -> List[str]:
        """Extract all asserted (non-negated, current) symptoms."""
        asserted, _, _, _, _ = self._split_symptoms(text)
        return asserted

    def _split_symptoms(self, text: str) -> Tuple[List[str], List[str], List[str],
                                                  List[str], Dict[str, List[str]]]:
        """
        Split symptom mentions into active, denied, historical and hypothetical.

        A mention is denied when it falls inside a negation scope ("no chest
        pain"), historical when a time expression makes it past ("a seizure as a
        child", "history of stroke"), and hypothetical when it is asked about
        rather than reported ("could this be a stroke?").

        Precedence is denial > historical > hypothetical > active, so one mention
        lands in exactly one bucket and a finding is never both active and denied.

        Returns:
            ``(active, denied, historical, hypothetical, tags)`` - the four lists
            sorted and de-duplicated, and ``tags`` mapping a finding to its
            non-default ConText tags (``family/other``, ``past``,
            ``hypothetical``).
        """
        active: set = set()
        denied: set = set()
        historical: set = set()
        hypothetical: set = set()
        tags: Dict[str, List[str]] = {}

        for pattern, normalized in self.symptom_patterns.items():
            for match in pattern.finditer(text):
                found = context(text, match.start(), match.end())
                if is_negated(text, match.start(), match.end()):
                    denied.add(normalized)
                elif found.temporality == "historical":
                    historical.add(normalized)
                elif found.certainty == "hypothetical":
                    hypothetical.add(normalized)
                else:
                    active.add(normalized)

                found_tags = tags.setdefault(normalized, [])
                for tag in found.tags():
                    if tag not in found_tags:
                        found_tags.append(tag)

        # A symptom that is both asserted and denied somewhere in the narrative
        # is treated as asserted: never silently drop a reported symptom. The
        # same holds for a finding that is active in one clause and historical in
        # another - active wins.
        denied -= active | historical | hypothetical
        historical -= active
        hypothetical -= active | historical

        tags = {finding: sorted(values) for finding, values in tags.items() if values}
        return (sorted(active), sorted(denied), sorted(historical),
                sorted(hypothetical), tags)

    def _extract_timeline(self, text: str) -> str:
        """Extract timeline/onset information."""
        timelines = []
        
        # Check for explicit onset patterns
        onset_patterns = [
            r'\b(?:started?|began?|onset)\s+([^,.\n]+?)\s+(?:ago|when)\b',
            r'\b(?:for|since)\s+([^,.\n]+?)\s+(?:now|ago)?\b',
            r'\b(\d+)\s+(?:days?|weeks?|months?)\s+ago\b',
        ]
        
        for pattern in onset_patterns:
            matches = re.finditer(pattern, text, re.IGNORECASE)
            for match in matches:
                if match.group(1):
                    timelines.append(match.group(1).strip())
        
        if timelines:
            return timelines[0][:100]
        
        return ""

    def _extract_factors(self, text: str) -> List[str]:
        """Extract aggravating and alleviating factors."""
        factors = []
        
        for pattern, template in self.FACTOR_KEYWORDS.items():
            matches = re.finditer(pattern, text, re.IGNORECASE)
            for match in matches:
                try:
                    if match.lastindex and match.lastindex > 0:
                        # Has captured group
                        factor_text = match.group(1).strip()
                        # Clean up - remove trailing punctuation/conjunctions
                        factor_text = re.sub(r'[,.\n;]+$', '', factor_text)
                        factor_text = re.sub(r'\s+(?:and|or)\s+.*$', '', factor_text)
                        if len(factor_text) > 2:  # Only add if meaningful
                            factors.append(factor_text[:80])
                    else:
                        # No captured group, use template as-is
                        if template not in factors and len(template) > 2:
                            factors.append(template[:80])
                except (IndexError, AttributeError):
                    pass
        
        # Remove duplicates while preserving order
        seen = set()
        unique_factors = []
        for f in factors:
            normalized = f.lower().strip()
            if normalized not in seen and len(f) > 0:
                seen.add(normalized)
                unique_factors.append(f)
        
        return unique_factors[:10]  # Limit to 10 factors


ENTITY_LIST_FIELDS = (
    "symptoms_found",
    "aggravating_or_alleviating_factors",
    "negated_symptoms",
    "risk_factors",
    "historical_symptoms",
    "hypothetical_symptoms",
)

ENTITY_TEXT_FIELDS = ("chief_complaint", "timeline_onset", "raw_narrative")

#: Accepted values for the non-default ConText tags a finding may carry.
TAG_VALUES = frozenset({TAG_OTHER, TAG_PAST, TAG_HYPOTHETICAL})

#: Accepted values for ``MedicalEntity.experiencer``.
EXPERIENCER_VALUES = frozenset({"patient", "other"})


# ---------------------------------------------------------------------------
# Free-text vitals: "bp is 180 over 110", "o2 sat 88", "temp 39"
# ---------------------------------------------------------------------------

#: Measurements this module can read out of a narrative.
FREE_TEXT_VITALS = ("temperature", "heart_rate", "spo2", "systolic_bp")

#: Human label and unit suffix for each reading, used in patient-facing text.
#: Written the way a person writes them ("98%", "118 bpm"), never as the engine's
#: key - "heart_rate 118" is a log line, not something to show a patient.
VITAL_LABELS = {
    "temperature": ("Temperature", " \u00b0F"),
    "heart_rate": ("Heart rate", " bpm"),
    "spo2": ("SpO2", "%"),
    "systolic_bp": ("Systolic BP", " mmHg"),
}

_TEMP_PATTERN = re.compile(
    r"\b(?:temp(?:erature)?|fever)\b[^\d\n]{0,12}(?P<value>\d{2,3}(?:\.\d+)?)"
    r"\s*(?P<unit>°\s*[cf]|degrees?\s*[cf]|deg(?:rees?)?\s*(?:celsius|centigrade|fahrenheit)"
    r"|(?:celsius|centigrade|fahrenheit)|\b[cf]\b)?",
    re.IGNORECASE,
)

_BP_PATTERN = re.compile(
    r"\b(?:bp|b/p|blood\s+pressure)\b[^\d\n]{0,12}"
    r"(?P<sbp>\d{2,3})\s*(?:/|\bover\b|\bby\b)\s*(?P<dbp>\d{2,3})"
    r"|(?P<sbp2>\d{2,3})\s*/\s*(?P<dbp2>\d{2,3})",
    re.IGNORECASE,
)

#: A bare systolic reading with no diastolic: "sbp 400", "systolic was 85", and
#: also "bp 400" / "blood pressure 20". The last two used to be invisible: the
#: patient typed a number that cannot be a real reading and got no warning at all,
#: because only the ``120/80`` shape was recognised. A trailing dose ("bp 400 mg")
#: is not a reading, so units are excluded.
_SBP_PATTERN = re.compile(
    r"\b(?:sbp|systolic(?:\s+(?:bp|pressure|blood\s+pressure))?|bp|b/p|blood\s+pressure)\b"
    r"[^\d\n]{0,12}(?P<value>(?>\d{2,3}))(?!\s*(?:mg|mcg|ml|kg|g|%|x)\b)",
    re.IGNORECASE,
)

#: A bare "39.4 °C" / "102°F" with no label at all. The degree sign makes this
#: unambiguous, so it is accepted even when the value is implausible (that is a
#: real typo worth warning about).
_BARE_TEMP_PATTERN = re.compile(
    r"\b(?P<value>\d{2,3}(?:\.\d+)?)\s*°\s*(?P<unit>[cf])\b",
    re.IGNORECASE,
)

#: A bare "39.4 C" / "102 F" without even a degree sign. Ambiguous ("68 F" is
#: someone's age and sex), so it is only read when the number is plausible as a
#: temperature in the unit it names.
_BARE_TEMP_LETTER_PATTERN = re.compile(
    r"\b(?P<value>\d{2,3}(?:\.\d+)?)\s*(?P<unit>[cf])\b",
    re.IGNORECASE,
)

#: Plausible ranges used to disambiguate a bare letter-unit temperature.
_TEMPERATURE_PLAUSIBLE = {
    "c": (26.0, 46.0),
    "f": (80.0, 115.0),
}


def _bare_temperature(text: str) -> Optional[Match[str]]:
    """Return the first unambiguous bare temperature mention in ``text``."""
    match = _BARE_TEMP_PATTERN.search(text)
    if match:
        return match
    for candidate in _BARE_TEMP_LETTER_PATTERN.finditer(text):
        low, high = _TEMPERATURE_PLAUSIBLE[candidate.group("unit").lower()]
        if low <= float(candidate.group("value")) <= high:
            return candidate
    return None

_HR_PATTERN = re.compile(
    r"\b(?:hr|heart\s+rate|heart\s+beat|pulse(?:\s+rate)?)\b[^\d\n]{0,12}"
    r"(?P<value>\d{2,3})\s*(?:bpm|beats?)?",
    re.IGNORECASE,
)

_SPO2_PATTERN = re.compile(
    r"\b(?:spo2|sp02|o2\s+sat(?:uration)?|oxygen\s+sat(?:uration)?|oxygen|sats?)\b"
    r"[^\d\n]{0,12}(?P<value>\d{2,3})\s*%?",
    re.IGNORECASE,
)


@dataclass
class VitalsRead:
    """What was read out of a narrative, plus what could not be scored."""

    #: Engine-ready values: only what passed ``build_vitals``.
    values: Dict[str, Any] = None
    #: Patient-facing notes for anything refused (never silently dropped).
    warnings: List[str] = None
    #: A temperature given without a unit. Never guessed into °C or °F.
    unknown_temperature: Optional[float] = None
    #: The words each value came from, for display.
    raw: Dict[str, str] = None

    def __post_init__(self):
        if self.values is None:
            self.values = {}
        if self.warnings is None:
            self.warnings = []
        if self.raw is None:
            self.raw = {}

    def to_dict(self) -> Dict[str, Any]:
        """Return a plain dict for JSON/export."""
        return {
            "values": dict(self.values),
            "warnings": list(self.warnings),
            "unknown_temperature": self.unknown_temperature,
            "raw": dict(self.raw),
        }


def _celsius_to_fahrenheit(value: float) -> float:
    return round(value * 9.0 / 5.0 + 32.0, 1)


def _temperature_from(value: float, unit: Optional[str]) -> Tuple[Optional[float], Optional[str]]:
    """
    Turn a temperature mention into Fahrenheit, refusing to guess a unit.

    Returns:
        ``(fahrenheit, warning)``. ``fahrenheit`` is None when the unit is
        missing, and the warning asks the patient for it.
    """
    if unit is None:
        return None, (
            f"temperature {value:g} has no unit - say °C or °F and it will be scored. "
            "It is not guessed, because 39 °C and 39 °F are different emergencies"
        )
    cleaned = unit.lower().replace(" ", "")
    if cleaned.startswith("°"):
        cleaned = cleaned[1:]
    if cleaned in ("c", "centigrade", "celsius", "degc", "degreec", "degreesc",
                   "degcelsius", "degreescelsius"):
        return _celsius_to_fahrenheit(value), None
    return float(value), None


def extract_vitals(narrative: str) -> VitalsRead:
    """
    Read vital signs out of free text.

    Deterministic and narrow: a value is only accepted when it sits next to a
    label ("bp", "pulse", "o2 sat", "temp") or in the ``180/110`` shape, and only
    after ``build_vitals`` has accepted it, so free text gets the same
    plausibility checks as the checklist. Nothing is guessed:

    * a temperature without a unit is returned in ``unknown_temperature`` with a
      warning instead of being scored as °C or °F;
    * an implausible value ("HR 400") is refused with a warning naming it, not
      dropped silently and not passed to the engine.

    Args:
        narrative: Raw patient text.

    Returns:
        A :class:`VitalsRead` with accepted ``values``, patient-facing
        ``warnings``, ``unknown_temperature`` and the ``raw`` wording.
    """
    from medtriage.engine.risk import build_vitals

    text = str(narrative or "")
    read = VitalsRead()

    def accept(name: str, value: Optional[float], wording: str) -> None:
        """Score one value if the engine accepts it; warn (never drop) if not."""
        if value is None:
            return
        # 180.0 reads worse than 180 on a handoff card, so whole numbers stay ints.
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        label, suffix = VITAL_LABELS[name]
        try:
            built = build_vitals(**{name: value})
        except (TypeError, ValueError):
            # One plain sentence with a human label. The engine's exception text
            # repeats the advice in its own words and names the field
            # ("heart_rate"), which is a log line rather than something to show.
            # The one thing worth keeping from it is the likely unit slip: "39 F"
            # is a real temperature in Celsius.
            unit_hint = ""
            if name == "temperature" and 26.0 <= value <= 46.0:
                unit_hint = " Did you mean \u00b0C?"
            read.warnings.append(
                f"{label} {value:g}{suffix} is outside the range this form can check."
                f"{unit_hint} Double-check the number and the unit. "
                "It has not been added to the card."
            )
            return
        read.values.update(built)
        read.raw[name] = wording.strip()

    match = _TEMP_PATTERN.search(text) or _bare_temperature(text)
    if match:
        value = float(match.group("value"))
        fahrenheit, warning = _temperature_from(value, match.group("unit"))
        if warning:
            read.unknown_temperature = value
            read.warnings.append(warning)
        else:
            accept("temperature", fahrenheit, match.group(0))

    match = _BP_PATTERN.search(text)
    if match:
        systolic = int(match.group("sbp") or match.group("sbp2"))
        accept("systolic_bp", systolic, match.group(0))
    else:
        match = _SBP_PATTERN.search(text)
        if match:
            accept("systolic_bp", float(match.group("value")), match.group(0))

    match = _HR_PATTERN.search(text)
    if match:
        accept("heart_rate", float(match.group("value")), match.group(0))

    match = _SPO2_PATTERN.search(text)
    if match:
        accept("spo2", float(match.group("value")), match.group(0))

    return read


def validate_extracted_entities(extracted_entities: Dict[str, Any],
                                source: str = "extracted_entities") -> Dict[str, Any]:
    """
    Validate and normalise an extracted-entities dictionary.

    Every module boundary (risk assessment, triage routing, the UI's
    "paste JSON" box) calls this so a malformed payload raises a clear error
    instead of silently producing a wrong care tier. For example
    ``{"symptoms_found": "chest pain"}`` used to be iterated character by
    character and routed as HOME-CARE.

    Args:
        extracted_entities: Dict shaped like ``MedicalEntity.to_dict()``.
        source: Name used in error messages.

    Returns:
        Dict with all known fields present, list fields cleaned (blank entries
        removed), ``age`` coerced to int, ``sex`` lower-cased.
        Unknown keys are preserved untouched.

    Raises:
        TypeError: If the payload or a field has the wrong type.
        ValueError: If ``age`` is outside 0-150.
    """
    if not isinstance(extracted_entities, dict):
        raise TypeError(
            f"{source} must be a dict, got {type(extracted_entities).__name__}"
        )

    normalised: Dict[str, Any] = {}

    for field_name in ENTITY_LIST_FIELDS:
        value = extracted_entities.get(field_name, [])
        if value is None:
            value = []
        if isinstance(value, str):
            raise TypeError(
                f"{source}['{field_name}'] must be a list of strings, "
                "got a single string"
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

    for field_name in ENTITY_TEXT_FIELDS:
        value = extracted_entities.get(field_name, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise TypeError(
                f"{source}['{field_name}'] must be a string, "
                f"got {type(value).__name__}"
            )
        normalised[field_name] = value.strip()

    age = extracted_entities.get("age")
    if age is not None:
        if isinstance(age, bool) or not isinstance(age, (int, float)):
            raise TypeError(
                f"{source}['age'] must be an int or None, got {type(age).__name__}"
            )
        age = int(age)
        if not 0 <= age <= 150:
            raise ValueError(f"{source}['age'] must be between 0 and 150, got {age}")
    normalised["age"] = age

    tags = extracted_entities.get("context_tags") or {}
    if not isinstance(tags, dict):
        raise TypeError(
            f"{source}['context_tags'] must be a dict of lists, got {type(tags).__name__}"
        )
    clean_tags: Dict[str, List[str]] = {}
    for finding, values in tags.items():
        if not isinstance(finding, str) or not finding.strip():
            raise TypeError(f"{source}['context_tags'] keys must be non-empty strings")
        if isinstance(values, str) or not isinstance(values, (list, tuple)):
            raise TypeError(
                f"{source}['context_tags'][{finding!r}] must be a list of tags"
            )
        for tag in values:
            if tag not in TAG_VALUES:
                raise ValueError(
                    f"{source}['context_tags'][{finding!r}] has unknown tag {tag!r}; "
                    f"known tags are {sorted(TAG_VALUES)}"
                )
        clean_tags[finding.strip()] = [str(tag) for tag in values]
    normalised["context_tags"] = clean_tags

    experiencer = extracted_entities.get("experiencer", "patient")
    if experiencer is None:
        experiencer = "patient"
    if not isinstance(experiencer, str):
        raise TypeError(
            f"{source}['experiencer'] must be a string, got {type(experiencer).__name__}"
        )
    experiencer = experiencer.strip().lower()
    if experiencer not in EXPERIENCER_VALUES:
        raise ValueError(
            f"{source}['experiencer'] must be one of {sorted(EXPERIENCER_VALUES)}, "
            f"got {experiencer!r}"
        )
    normalised["experiencer"] = experiencer

    hypothetical_question = extracted_entities.get("hypothetical_question", False)
    if hypothetical_question is None:
        hypothetical_question = False
    if not isinstance(hypothetical_question, bool):
        raise TypeError(
            f"{source}['hypothetical_question'] must be a bool, "
            f"got {type(hypothetical_question).__name__}"
        )
    normalised["hypothetical_question"] = hypothetical_question

    sex = extracted_entities.get("sex")
    if sex is not None and not isinstance(sex, str):
        raise TypeError(
            f"{source}['sex'] must be a string or None, got {type(sex).__name__}"
        )
    normalised["sex"] = sex.strip().lower() if isinstance(sex, str) and sex.strip() else None

    return normalised


def extract_medical_entities(narrative: str) -> Dict[str, Any]:
    """
    Convenience function to extract medical entities from narrative.
    
    Args:
        narrative: Raw text from patient/caregiver
        
    Returns:
        Dictionary with extracted entities
    """
    extractor = MedicalEntityExtractor()
    entity = extractor.extract(narrative)
    return entity.to_dict()


def extract_medical_entities_json(narrative: str) -> str:
    """
    Convenience function to extract medical entities and return as JSON string.
    
    Args:
        narrative: Raw text from patient/caregiver
        
    Returns:
        JSON string with extracted entities
    """
    extractor = MedicalEntityExtractor()
    entity = extractor.extract(narrative)
    return entity.to_json()


if __name__ == "__main__":
    # Example usage
    sample_narrative = """
    I'm a 42-year-old woman experiencing severe headaches for the past 3 days.
    It started after a stressful day at work. The pain is worse when I look at screens
    and better when I rest in a dark room. I also have some nausea and sensitivity to light.
    I've been taking ibuprofen which helps a bit.
    """
    
    result = extract_medical_entities(sample_narrative)
    print(json.dumps(result, indent=2))

"""
Negation and denial scoping for clinical text.

Keyword/regex extraction alone cannot tell "chest pain" from "no chest pain",
so every module that turns text into a care decision uses this helper to check
whether a match sits inside a negated (denied) clause.

The approach is a lightweight approximation of NegEx:

* A negation cue ("no", "denies", "without", "negative for", ...) negates any
  match that appears *after* it in the same clause.
* Clause boundaries are punctuation (``,`` ``;`` ``:`` ``.`` ``!`` ``?`` and
  newline), a space-delimited hyphen / en dash / em dash ("no fever - now
  confused"), and adversative conjunctions ("but", "however", "although", ...).
* A cue only reaches back ``NEGATION_WINDOW`` characters.
* Pseudo-negation ("not sure", "maybe", "rule out", "r/o") does *not* count
  as negation, because those phrasings usually describe a real concern.
* Contractions such as "can't" / "cannot" are deliberately **not** cues:
  "I can't breathe" is a red flag, not a denial.

The same module carries the three ConText dimensions that decide *how* a finding
was reported, not just whether it was denied:

* **experiencer** - "my mother has chest pain" is tagged ``family/other``. A third
  party never lowers the tier; it changes the wording (advice for "the person
  you're describing", not "you").
* **temporality** - "I had a seizure as a child" is ``historical``: reported, shown
  as history, never scored as an active emergency. Recent time ("10 minutes ago",
  "now", "today") wins, and only *time* expressions look forward from a finding,
  so "chest pain and history of asthma" stays an active chest pain.
* **certainty** - "could this be a stroke?" is ``hypothetical``: not asserted, but
  not silence either - the UI asks whether it is happening now.

``search_asserted`` is the matcher for everything that can be scored; it skips
denied, historical and hypothetical mentions and keeps third-party ones. The
absent-normal-function table ("not breathing", "no pulse") is matched with
context and negation ignored entirely, so no cue can de-escalate an arrest.

Known limitations, all of which err towards reporting the symptom:

* A denial that lists several symptoms with commas ("no nausea, vomiting or
  diarrhea") only negates the first item.
* A bare "not" negates any later symptom in the same clause, including when it
  belongs to a verb rather than a finding. One exception is spelled out: a
  functional-impact verb ("couldn't sleep", "unable to walk") followed by a
  causal connector ("because of", "due to") ends the denial, so "I could not
  sleep because of chest pain" reports the chest pain. Any other "not <verb>"
  ("he did not rest and has chest pain") still denies the later finding -
  tracked as an xfail in ``test_negation.py`` and recorded in ``docs/DIVERGENCES.md``.

Dependency-free (standard library only).
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Match, Optional, Pattern, Tuple, Union

# How many characters before a match a negation cue may reach.
NEGATION_WINDOW = 60

# Characters/phrases that end a negation scope.
#
# Dashes are in the list because typed narratives use them as sentence breaks
# ("no fever - now he is confused"). Without them the earlier denial swallowed the
# later complaint and the tier went *down*; a space-delimited hyphen, en dash or em
# dash is never a word character, so this can only ever narrow a denial's reach.
_CLAUSE_BOUNDARY = re.compile(
    r"[,;:.!?\n]"
    r"|(?<=\s)[-\u2013\u2014](?=\s)"
    r"|\b(?:but|however|although|though|except|apart\s+from|other\s+than"
    r"|besides|yet|instead)\b",
    re.IGNORECASE,
)

# Words/phrases that negate what follows in the same clause.
_NEGATION_CUE = re.compile(
    r"\b(?:"
    r"no|not|never|none|nobody|nothing|neither|nor"
    r"|den(?:y|ies|ied)"
    r"|without|absent|negative\s+for|free\s+of|ruled\s+out"
    r"|no\s+evidence\s+of|no\s+signs?\s+of"
    r"|(?:do|does|did|is|was|are|were|has|have|had)\s*n['\u2019]t"
    r"|(?:do|does|did|is|was|are|were|has|have|had)\s+not"
    r")\b",
    re.IGNORECASE,
)

# Phrasings that look like negation but describe uncertainty about a real symptom.
_PSEUDO_NEGATION = re.compile(
    r"\b(?:"
    r"not\s+sure|not\s+certain|unsure|unclear|can['\u2019]?t\s+(?:tell|say)"
    r"|maybe|possibly|might|rule\s+out|r/o|question\s+of"
    r")\b",
    re.IGNORECASE,
)

# "I couldn't sleep because of chest pain" is about the chest pain, not a denial
# of it. The cue belongs to a functional-impact verb, and a causal connector
# separates that clause from the finding, so the denial stops there.
_FUNCTIONAL_IMPACT = re.compile(
    r"\b(?:can(?:no|')?t|cannot|could(?:n['\u2019]t|\s+not)|unable\s+to"
    r"|not\s+able\s+to|did(?:n['\u2019]t|\s+not)|do(?:n['\u2019]t|\s+not)"
    r"|does(?:n['\u2019]t|\s+not))\s+"
    r"(?:sleep|eat|drink|walk|work|breathe|lie\s+flat|stand|sit|move)\b",
    re.IGNORECASE,
)

#: The connectors that end a functional-impact denial ("because of", "due to").
_CAUSAL_CONNECTOR = re.compile(
    r"\b(?:because\s+of|because|due\s+to|from|as\s+a\s+result\s+of)\b",
    re.IGNORECASE,
)

# Denial that follows the matched phrase, e.g. "chest pain is absent".
_POSTFIX_DENIAL = re.compile(
    r"\A\s*(?:is\s+|was\s+|are\s+|were\s+)?(?:absent|negative|none"
    r"|not\s+present|denied)\b",
    re.IGNORECASE,
)


def _scope_window(text: str, start: int) -> str:
    """Return the part of ``text`` before ``start`` inside the current clause."""
    window = text[max(0, start - NEGATION_WINDOW):start]
    boundaries = list(_CLAUSE_BOUNDARY.finditer(window))
    if boundaries:
        window = window[boundaries[-1].end():]
    return window


def _functional_impact_denial(window: str) -> bool:
    """
    True when the clause denies a *function*, then explains the finding.

    "I could not sleep because of chest pain" must not deny the chest pain, and
    the cheap fix - treating "because"/"since" as clause breaks - would re-assert
    real denials such as "no fever because I took paracetamol". So the escape
    hatch is deliberately narrow: the cue has to belong to a functional-impact
    verb from ``_FUNCTIONAL_IMPACT`` *and* a causal connector has to follow it
    inside the same window.
    """
    impact = _FUNCTIONAL_IMPACT.search(window)
    if not impact:
        return False
    return _CAUSAL_CONNECTOR.search(window[impact.end():]) is not None


def is_negated(text: str, start: int, end: Optional[int] = None) -> bool:
    """
    Return True when the text at ``start`` (to ``end``) is denied rather than asserted.

    Args:
        text: Full text the match was found in.
        start: Match start index.
        end: Optional match end index, used to detect trailing denials
            ("chest pain is absent").

    Returns:
        True if the match appears inside a negated clause.
    """
    if not text:
        return False

    window = _scope_window(text, start)
    if _PSEUDO_NEGATION.search(window):
        return False

    cue = _NEGATION_CUE.search(window)
    if cue and _functional_impact_denial(window):
        # "I couldn't sleep because of chest pain" - the denial belongs to the
        # functional-impact verb, and the causal connector ends its reach.
        cue = None
    if cue:
        return True

    if end is not None:
        tail = text[end:end + 25]
        if _POSTFIX_DENIAL.match(tail):
            return True

    return False


def search_unnegated(
    pattern: Union[str, Pattern[str]],
    text: str,
    flags: int = 0,
) -> Optional[Match[str]]:
    """
    Return the first asserted (non-negated) match of ``pattern``, or None.

    Args:
        pattern: Compiled pattern or pattern string.
        text: Text to search.
        flags: Regex flags, only used when ``pattern`` is a string.
    """
    if not text:
        return None
    regex = re.compile(pattern, flags) if isinstance(pattern, str) else pattern
    for match in regex.finditer(text):
        if not is_negated(text, match.start(), match.end()):
            return match
    return None


# ---------------------------------------------------------------------------
# ConText: who is described, when it happened, how sure the speaker is
# ---------------------------------------------------------------------------

EXPERIENCER_PATIENT = "patient"
EXPERIENCER_OTHER = "other"

TEMPORALITY_CURRENT = "current"
TEMPORALITY_HISTORICAL = "historical"

CERTAINTY_AFFIRMED = "affirmed"
CERTAINTY_HYPOTHETICAL = "hypothetical"

#: The tags surfaces put on a finding in ``context_tags``.
TAG_OTHER = "family/other"
TAG_PAST = "past"
TAG_HYPOTHETICAL = "hypothetical"

CONTEXT_TAG_VALUES: Tuple[str, ...] = (TAG_OTHER, TAG_PAST, TAG_HYPOTHETICAL)


@dataclass(frozen=True)
class Context:
    """The ConText dimensions of one mention."""

    experiencer: str = EXPERIENCER_PATIENT
    temporality: str = TEMPORALITY_CURRENT
    certainty: str = CERTAINTY_AFFIRMED

    @property
    def is_active(self) -> bool:
        """
        True when the mention describes something happening now.

        The experiencer is deliberately not part of this: "my mother has chest
        pain" is an emergency *now*, whoever is typing.
        """
        return (self.temporality == TEMPORALITY_CURRENT
                and self.certainty == CERTAINTY_AFFIRMED)

    def tags(self) -> List[str]:
        """Return the non-default tags for display, in a stable order."""
        tags: List[str] = []
        if self.experiencer == EXPERIENCER_OTHER:
            tags.append(TAG_OTHER)
        if self.temporality == TEMPORALITY_HISTORICAL:
            tags.append(TAG_PAST)
        if self.certainty == CERTAINTY_HYPOTHETICAL:
            tags.append(TAG_HYPOTHETICAL)
        return tags

    def to_dict(self) -> Dict[str, str]:
        """Return the three dimensions as a plain dict."""
        return {
            "experiencer": self.experiencer,
            "temporality": self.temporality,
            "certainty": self.certainty,
        }


_RELATION_NOUN = (
    r"(?:mother|mom|mum|mam|father|dad|papa|son|daughter|child|kid|baby|infant"
    r"|toddler|wife|husband|partner|spouse|boyfriend|girlfriend|brother|sister"
    r"|sibling|friend|grandmother|grandma|grandfather|grandpa|grandson"
    r"|granddaughter|aunt|uncle|cousin|nephew|niece|neighbour|neighbor|roommate"
    r"|flatmate|carer|caregiver|patient|colleague|coworker|co-worker)"
)

#: A relation ("my mother") or a possessed body part ("his lips") means the
#: clause is about someone else. "my chest" is not here on purpose: that is the
#: person typing.
_OTHER_PERSON = re.compile(
    r"\b(?:my|his|her|their|our)\s+" + _RELATION_NOUN + r"\b"
    r"|\b(?:his|her|their)\s+(?:lips?|chest|belly|stomach|throat|arm|leg|face"
    r"|skin|body|eyes?|head|back|breathing)\b",
    re.IGNORECASE,
)

#: A bare pronoun only counts when an earlier clause introduced someone else;
#: otherwise "she is not breathing" as the first clause would be read as the
#: patient, which is a wording bug we accept (the tier is the same).
_OTHER_PRONOUN = re.compile(r"\b(?:he|she|him|her|they|them|his|their)\b", re.IGNORECASE)

#: Cues that make what follows (or, for time expressions, what precedes) history.
#: "history of" looks backwards only: "chest pain and history of asthma" is an
#: active chest pain.
_HISTORICAL_LEADING = re.compile(
    r"\b(?:history\s+of|past\s+(?:medical\s+)?history|previous(?:ly)?|prior"
    r"|in\s+the\s+past|used\s+to\s+have|as\s+a\s+(?:child|kid|baby)"
    r"|when\s+i\s+was\s+(?:a\s+)?(?:child|kid|young|younger|a\s+baby)"
    r"|childhood|back\s+in)\b",
    re.IGNORECASE,
)

#: Time expressions that follow the finding ("a seizure as a child").
_HISTORICAL_TIME = re.compile(
    r"\b(?:as\s+a\s+(?:child|kid|baby)"
    r"|when\s+i\s+was\s+(?:a\s+)?(?:child|kid|young|younger)"
    r"|childhood|(?:years?|months?|weeks?|decades?)\s+ago"
    r"|in\s+(?:19|20)\d\d|last\s+(?:year|decade))\b",
    re.IGNORECASE,
)

#: Minutes and hours stay current: "chest pain 10 minutes ago" is an emergency.
_RECENT = re.compile(
    r"\b(?:now|right\s+now|currently|today|tonight"
    r"|this\s+(?:morning|afternoon|evening)|just\s+now"
    r"|(?:minutes?|mins?|hours?|hrs?)\s+ago|an?\s+hour\s+ago"
    r"|since\s+(?:this\s+)?(?:morning|last\s+night|yesterday)"
    r"|started\s+(?:today|now|this))\b",
    re.IGNORECASE,
)

#: Phrasings that ask about a possibility instead of reporting it.
_HYPOTHETICAL = re.compile(
    r"\b(?:should\s+i\s+worry|what\s+if|could\s+(?:this|it|that)\s+be"
    r"|might\s+(?:this|it|that)\s+be|can\s+(?:this|it)\s+be"
    r"|is\s+(?:this|it)\s+(?:possibly|likely)|do\s+i\s+have"
    r"|am\s+i\s+(?:having|getting)|worried\s+(?:about|that)"
    r"|scared\s+(?:of|that|about)|afraid\s+(?:of|that)"
    r"|asking\s+for\s+a\s+friend|asked\s+for\s+a\s+friend"
    r"|hypothetically|just\s+wondering)\b",
    re.IGNORECASE,
)

_FIRST_PERSON = re.compile(r"\b(?:i|me|my|mine|myself)\b", re.IGNORECASE)

#: Someone else introduced *after* the finding: "chest pain in my mother",
#: "a cough for my son". "chest pain in my chest" is not here - "my chest" is the
#: person typing.
_POSTFIX_OTHER = re.compile(
    r"\b(?:in|for|of|on|with)\s+(?:my|his|her|their|our)\s+" + _RELATION_NOUN + r"\b",
    re.IGNORECASE,
)


def _scope_window_after(text: str, end: int, limit: int = 60) -> str:
    """Return the part of ``text`` after ``end`` inside the current clause."""
    tail = text[end:end + limit]
    boundaries = list(_CLAUSE_BOUNDARY.finditer(tail))
    if boundaries:
        tail = tail[:boundaries[0].start()]
    return tail


def _other_person_in(clause: str, earlier_text: str) -> bool:
    """
    Say whether the clause describes someone other than the person typing.

    A relation noun or a third-person possessive ("my mother", "his lips") is
    enough on its own. A bare pronoun ("she") needs someone else introduced
    earlier in the message, so "she is not breathing" as an opening line is read
    as the patient - the tier is the same, only the wording is off.
    """
    if not clause:
        return False
    if _OTHER_PERSON.search(clause):
        return True
    if _OTHER_PRONOUN.search(clause) and _OTHER_PERSON.search(earlier_text or ""):
        return True
    return False


def context(text: str, start: int, end: Optional[int] = None) -> Context:
    """
    Return the ConText dimensions of the finding at ``start`` (to ``end``).

    Args:
        text: Full text the finding was found in.
        start: Index where the finding starts.
        end: Optional index where it ends. Without it the finding's own words
            are not included in the experiencer probe, which is why every
            internal caller passes both.

    Returns:
        A frozen :class:`Context`. ``is_active`` is False for historical and
        hypothetical mentions.
    """
    if not text:
        return Context()

    before = _scope_window(text, start)
    # Time expressions follow the finding far more often than they precede it
    # ("a seizure as a child", "a heart attack 5 years ago"), so the same clause
    # is read forwards too - stopping at the next clause boundary.
    after = _scope_window_after(text, start if end is None else end)
    if not before.strip() and not after.strip():
        return Context()

    if _RECENT.search(before) or _RECENT.search(after):
        temporality = TEMPORALITY_CURRENT
    elif _HISTORICAL_LEADING.search(before) or _HISTORICAL_TIME.search(before + " " + after):
        temporality = TEMPORALITY_HISTORICAL
    else:
        temporality = TEMPORALITY_CURRENT

    certainty = (CERTAINTY_HYPOTHETICAL if _HYPOTHETICAL.search(before)
                 else CERTAINTY_AFFIRMED)

    # The matched phrase itself counts for the experiencer check: in "his lips
    # are blue" the possessive sits immediately before the finding, and in
    # "my mother" the relation noun is the phrase.
    probe = before + " " + (text[start:end] if end is not None else "")

    other_person = (
        _other_person_in(probe, text[:start]) or _POSTFIX_OTHER.search(after) is not None
    )
    return Context(
        experiencer=(EXPERIENCER_OTHER if other_person else EXPERIENCER_PATIENT),
        temporality=temporality,
        certainty=certainty,
    )


def document_experiencer(text: str) -> str:
    """
    Return who a whole narrative is about: ``"patient"`` or ``"other"``.

    Used for wording, never for triage - a third party does not change the tier.
    The rule is "who is mentioned first": "my child is not breathing" is about
    the child even though the finding itself (an absent vital function) carries
    no symptom tag, while "I have chest pain and my mother has a cough" is about
    the person typing.
    """
    if not text:
        return EXPERIENCER_PATIENT
    other = _OTHER_PERSON.search(text)
    if not other:
        return EXPERIENCER_PATIENT
    if _FIRST_PERSON.search(text[:other.start()]):
        return EXPERIENCER_PATIENT
    return EXPERIENCER_OTHER


def looks_hypothetical(text: str) -> bool:
    """True when the message asks about a possibility rather than reporting it."""
    return bool(text) and _HYPOTHETICAL.search(text) is not None


def search_asserted(
    pattern: Union[str, Pattern[str]],
    text: str,
    flags: int = 0,
) -> Optional[Match[str]]:
    """
    Return the first match that is asserted *and* happening now.

    This is :func:`search_unnegated` plus the two ConText dimensions that decide
    whether a finding is present at all:

    * historical matches are skipped ("I had a seizure as a child" is not an
      active seizure);
    * hypothetical matches are skipped ("could this be a stroke?" is a question,
      not a symptom);
    * **third-party matches are kept** - "my mother has chest pain" is an
      emergency now, whoever is typing.

    Callers that need the raw match regardless of context (the
    absent-normal-function table) keep using plain ``re.search`` or
    :func:`search_unnegated`.

    Args:
        pattern: Compiled pattern or pattern string.
        text: Text to search.
        flags: Regex flags, only used when ``pattern`` is a string.
    """
    if not text:
        return None
    regex = re.compile(pattern, flags) if isinstance(pattern, str) else pattern
    for match in regex.finditer(text):
        if is_negated(text, match.start(), match.end()):
            continue
        if not context(text, match.start(), match.end()).is_active:
            continue
        return match
    return None

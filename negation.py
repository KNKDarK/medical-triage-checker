"""
Negation and denial scoping for clinical text.

Keyword/regex extraction alone cannot tell "chest pain" from "no chest pain",
so every module that turns text into a care decision uses this helper to check
whether a match sits inside a negated (denied) clause.

The approach is a lightweight approximation of NegEx:

* A negation cue ("no", "denies", "without", "negative for", ...) negates any
  match that appears *after* it in the same clause.
* Clause boundaries are punctuation (``,`` ``;`` ``:`` ``.`` ``!`` ``?`` and
  newline) and adversative conjunctions ("but", "however", "although", ...).
* A cue only reaches back ``NEGATION_WINDOW`` characters.
* Pseudo-negation ("not sure", "maybe", "rule out", "worried about") does *not*
  count as negation, because those phrasings usually describe a real concern.
* Contractions such as "can't" / "cannot" are deliberately **not** cues:
  "I can't breathe" is a red flag, not a denial.

Known limitation: a denial that lists several symptoms with commas
("no nausea, vomiting or diarrhea") only negates the first item. That errs
towards reporting the symptom, which routes the patient *up* a tier, never down.

Dependency-free (standard library only).
"""

import re
from typing import Iterator, Match, Optional, Pattern, Union

# How many characters before a match a negation cue may reach.
NEGATION_WINDOW = 60

# Characters/phrases that end a negation scope.
_CLAUSE_BOUNDARY = re.compile(
    r"[,;:.!?\n]"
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
    r"|maybe|possibly|might|could\s+be|rule\s+out|r/o|question\s+of"
    r"|afraid|worried|concerned|suspect(?:ed)?|history\s+of"
    r")\b",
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
    if _NEGATION_CUE.search(window):
        return True

    if end is not None:
        tail = text[end:end + 25]
        if _POSTFIX_DENIAL.match(tail):
            return True

    return False


def iter_unnegated(
    pattern: Union[str, Pattern[str]],
    text: str,
    flags: int = 0,
) -> Iterator[Match[str]]:
    """
    Yield every match of ``pattern`` in ``text`` that is not negated.

    Args:
        pattern: Compiled pattern or pattern string.
        text: Text to search.
        flags: Regex flags, only used when ``pattern`` is a string.

    Yields:
        ``re.Match`` objects for asserted (non-negated) occurrences only.
    """
    if not text:
        return
    regex = re.compile(pattern, flags) if isinstance(pattern, str) else pattern
    for match in regex.finditer(text):
        if not is_negated(text, match.start(), match.end()):
            yield match


def search_unnegated(
    pattern: Union[str, Pattern[str]],
    text: str,
    flags: int = 0,
) -> Optional[Match[str]]:
    """Return the first non-negated match of ``pattern``, or None."""
    return next(iter_unnegated(pattern, text, flags), None)


def contains_unnegated(
    pattern: Union[str, Pattern[str]],
    text: str,
    flags: int = 0,
) -> bool:
    """Return True when ``pattern`` matches at least once outside a negation scope."""
    return search_unnegated(pattern, text, flags) is not None

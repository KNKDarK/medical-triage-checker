"""
One definition of "the same text", shared by every engine module.

The three engines (entity extractor, risk assessment, triage router) all match
plain-text patterns against patient-authored narrative. Before this module each
one did its own ``.lower()``, which meant the same sentence reached the three
engines in three slightly different shapes: a curly apostrophe in
"don’t have chest pain" survived into one matcher but not another, a double
space broke a pattern written with a single space, and a non-breaking space from
a copy-pasted paragraph matched nothing at all.

:func:`normalise` fixes that by defining a single canonical form:

* typographic quotes, apostrophes and dashes are mapped to ASCII (a patient
  typing on iOS produces "don’t", "chest pain" patterns are written "don't");
* text is lower-cased;
* runs of whitespace (including non-breaking and zero-width characters) collapse
  to one space;
* leading/trailing whitespace is stripped.

:func:`tidy` applies the typography and whitespace steps only, preserving case,
for strings that are shown back to the user (e.g. a chief complaint).
"""

import re
from typing import Iterable, List, Optional

__all__ = ["normalise", "tidy", "normalise_terms"]

# Typographic characters that mean the same thing as an ASCII character but do
# not compare equal to it. Keys are single code points, values their ASCII form.
_TYPOGRAPHY = {
    # apostrophes / single quotes
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u2032": "'", "\u00b4": "'", "\u02bc": "'", "`": "'",
    # double quotes
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
    "\u2033": '"', "\u00ab": '"', "\u00bb": '"',
    # dashes and minus signs
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
    "\u2014": "-", "\u2015": "-", "\u2212": "-",
    # spaces that look like a space but are not " "
    "\u00a0": " ", "\u2007": " ", "\u2009": " ", "\u202f": " ",
    "\u200b": "", "\u200c": "", "\u200d": "", "\ufeff": "",
    # ellipsis
    "\u2026": "...",
}

_TRANSLATION = str.maketrans(_TYPOGRAPHY)
_WHITESPACE = re.compile(r"\s+")


def tidy(text: Optional[str]) -> str:
    """
    Normalise typography and whitespace, keeping the original casing.

    Use for text that is displayed back to the patient rather than matched.
    """
    if text is None:
        return ""
    return _WHITESPACE.sub(" ", str(text).translate(_TRANSLATION)).strip()


def normalise(text: Optional[str]) -> str:
    """
    Return the canonical matching form of ``text``.

    Idempotent: ``normalise(normalise(x)) == normalise(x)``. ``None`` becomes an
    empty string so a missing narrative can never raise, and callers can rely on
    getting a ``str`` back.
    """
    return tidy(text).lower()


def normalise_terms(values: Optional[Iterable[str]]) -> List[str]:
    """
    Normalise a list of terms, dropping blanks and duplicates (order preserved).

    Used where a caller supplies synonyms or labels that are matched as plain
    text, so "Severe  Shortness of breath" and "severe shortness of breath" are
    the same term.
    """
    seen = set()
    result: List[str] = []
    for value in values or []:
        term = normalise(value)
        if term and term not in seen:
            seen.add(term)
            result.append(term)
    return result

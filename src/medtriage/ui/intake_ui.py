"""
The patient-facing intake form (``APP_MODE=intake``).

Layout, left to right, because a card on its own is not an explanation:

* **1. Symptoms & vitals** - the narrative box and the numbers the patient
  happens to know, blanks meaning "not measured".
* **2. Here's what I understood** - every finding, denial, tag, reading and
  warning, editable, so a misread can be fixed instead of quietly changing the
  handoff.
* **3. Card to show a clinician** - the copyable handoff: original words,
  structured findings, denials, vitals and what was **not** measured.

What it does not show: a care tier, a severity score, or any statement about how
urgent this is. The engine still runs - the card needs the missing-data list - but
its tier is not rendered here, because an unreviewed rule table must not tell a
patient how urgent they are.

Two behaviours in this file are safety-critical rather than cosmetic:

* **Freshness.** A card describing the *previous* inputs is worse than no card: it
  is a clinician-facing artefact that disagrees with the screen above it. The
  stored read-back keeps a signature of the inputs it was built from, and anything
  that changes afterwards marks the card as outdated.
* **No bleed between entries.** One patient's symptoms, readings and edits must
  not ride along into the next submission or the next person's session. Every
  write goes through :func:`reset_intake_state` and the ``intake`` key prefix.
"""

import html
from typing import Any, Dict, Optional, Tuple

import streamlit as st

from medtriage.engine.assessment import build_assessment
from medtriage.config import EMERGENCY_NOTICE
from medtriage.intake.audit_hooks import record_transition
from medtriage.intake.handoff import build_handoff
from medtriage.engine.extractor import extract_medical_entities, extract_vitals
from medtriage.intake.understanding import (
    absence_phrases,
    correct_entities,
    entity_signature,
    extreme_reading_warnings,
    format_findings,
    parse_terms,
    understanding_summary,
)

__all__ = [
    "render_intake",
    "reset_intake_state",
    "INTAKE_CAPTION",
    "STALE_WARNING",
    "OUTDATED_CARD_MARKER",
    "EMPTY_SUBMIT_NOTICE",
    "CLEARED_NOTICE",
    "NO_MATCH_NOTICE",
    "EMPTY_STATE_HINT",
]

#: Said once, plainly, above the form.
INTAKE_CAPTION = (
    "This form does not rate how urgent your symptoms are. It records what you "
    "describe in a structured form you can hand to a clinician."
)

#: Shown above a card whose inputs have moved on since it was generated.
STALE_WARNING = (
    "Inputs changed since this card was generated — click \"Read this back to me\" "
    "to refresh"
)

#: Prepended to a card that no longer matches the form, so the copy/download
#: cannot be read as if it described what is on screen now.
OUTDATED_CARD_MARKER = (
    "OUTDATED — the details above changed after this card was generated; "
    "press \"Read this back to me\" before showing or downloading it."
)

#: Pressing "read back" with nothing typed.
EMPTY_SUBMIT_NOTICE = (
    "Nothing typed yet, so there is nothing to read back. The previous card has "
    "been cleared."
)

#: Pressing "Start new intake".
CLEARED_NOTICE = "Cleared. Nothing from the previous entry is kept."

#: Nothing in the phrase list matched. Distinct from "nothing typed": the words
#: are still on the card, so the patient needs to know the difference.
NO_MATCH_NOTICE = (
    "No specific symptom keywords were recognised — your original wording is still "
    "included verbatim on the card below. You can also type key symptoms here."
)

#: Right-hand column before anything has been read back.
EMPTY_STATE_HINT = (
    "Nothing read back yet. Describe what is happening on the left and press "
    "\"Read this back to me\" - you will see exactly what was understood, and can "
    "correct it, before anything is handed over."
)

#: Every session key this screen owns shares this prefix. The prefix is the
#: contract: logout, mode changes and the Clear button all wipe ``intake*`` and
#: nothing else in the session.
_INTAKE_PREFIX = "intake"

#: The keys Streamlit binds to widgets, with the value a reset restores. Assigning
#: them is only legal before the widget exists in the run, which is why the reset
#: happens inside a callback (callbacks run before the page is built).
_WIDGET_DEFAULTS: Dict[str, Any] = {
    "intake_narrative": "",
    "intake_temp": None,
    "intake_hr": None,
    "intake_spo2": None,
    "intake_sbp": None,
    "intake_age": None,
    "intake_findings": "",
    "intake_denials": "",
}

_FORM_KEYS = ("intake_narrative", "intake_temp", "intake_hr", "intake_spo2",
              "intake_sbp", "intake_age")


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def reset_intake_state() -> None:
    """Forget what this screen stored: text, vitals, edits, the card.

    Called by the Clear button, by logout/exit-guest, and when another mode takes
    over. Every widget key is put back to its default and every derived key is
    deleted, so nothing from one entry can be read by the next.
    """
    for key, default in _WIDGET_DEFAULTS.items():
        st.session_state[key] = default
    for key in [k for k in list(st.session_state) if k.startswith(_INTAKE_PREFIX)]:
        if key not in _WIDGET_DEFAULTS:
            del st.session_state[key]


def _collect(narrative: str,
             temperature: Optional[float],
             heart_rate: Optional[float],
             spo2: Optional[float],
             systolic: Optional[float],
             age: Optional[int]) -> Tuple[Dict[str, Any], Dict[str, Any], Any]:
    """Extract entities and merge the typed numbers.

    Used for the submission *and* for the freshness comparison, so both sides
    agree on what "the same inputs" means.
    """
    entities = extract_medical_entities(narrative or "")
    if age is not None:
        entities = dict(entities, age=int(age))

    read = extract_vitals(narrative or "")
    vitals: Dict[str, Any] = {}
    if temperature is not None:
        vitals["temperature"] = float(temperature)
    if heart_rate is not None:
        vitals["heart_rate"] = int(heart_rate)
    if spo2 is not None:
        vitals["spo2"] = int(spo2)
    if systolic is not None:
        vitals["blood_pressure"] = str(int(systolic))
    for key, value in read.values.items():
        vitals.setdefault(key, value)
    return entities, vitals, read


def _form_values() -> Dict[str, Any]:
    """What the form holds right now, read from the widget state.

    Read from ``session_state`` rather than from the widgets' return values so the
    freshness check can run *before* the page is built: after a callback the state
    is already the new value.
    """
    return {key: st.session_state.get(key) for key in _FORM_KEYS}


def _current_signature() -> str:
    values = _form_values()
    entities, vitals, _ = _collect(
        values["intake_narrative"],
        values["intake_temp"],
        values["intake_hr"],
        values["intake_spo2"],
        values["intake_sbp"],
        values["intake_age"],
    )
    return entity_signature(entities, vitals)


def render_intake() -> None:
    """Render the whole intake page. The caller should ``st.stop()`` after it."""
    st.title("🏥 Symptom intake")
    st.error(EMERGENCY_NOTICE)

    notice = st.session_state.pop("intake_notice", None)
    if notice:
        st.info(notice)

    st.caption(INTAKE_CAPTION)
    current = _current_signature()

    col_form, col_readback = st.columns([1, 1.15], gap="large")
    with col_form:
        _render_form()
    with col_readback:
        _render_readback(current)


def _render_form() -> None:
    st.markdown("### 1. Symptoms & vitals")
    st.text_area(
        "Describe what is happening, in your own words",
        key="intake_narrative",
        height=150,
        placeholder="Example: my mother has had chest pain for 30 minutes and is sweating.",
    )

    st.caption("Blank means not measured. Nothing is assumed to be normal.")
    col_a, col_b = st.columns(2)
    with col_a:
        st.number_input("Temperature (°F)", 80.0, 115.0, value=None, step=0.1,
                        key="intake_temp", placeholder="Not measured")
        st.number_input("SpO2 (%)", 50, 100, value=None, step=1,
                        key="intake_spo2", placeholder="Not measured")
    with col_b:
        st.number_input("Heart rate (bpm)", 20, 300, value=None, step=1,
                        key="intake_hr", placeholder="Not measured")
        st.number_input("Systolic BP (mmHg)", 40, 300, value=None, step=1,
                        key="intake_sbp", placeholder="Not measured",
                        help="Top (systolic) number only — e.g. 120 from 120/80.")

    st.number_input("Age in years (optional)", 0, 120, value=None, step=1,
                    key="intake_age", placeholder="Not stated")

    col_read, col_clear = st.columns(2)
    with col_read:
        st.button("Read this back to me", type="primary", width="content",
                  icon=":material/refresh:", key="intake_read",
                  on_click=_handle_read_back)
    with col_clear:
        st.button("Start new intake", width="content",
                  icon=":material/restart_alt:", key="intake_clear",
                  on_click=_handle_clear)


def _handle_clear() -> None:
    """Clear button callback: runs before the page is built, which is the only
    moment a widget's stored value may be reset."""
    reset_intake_state()
    st.session_state["intake_notice"] = CLEARED_NOTICE
    record_transition("intake.clear", mode="intake")


def _handle_read_back() -> None:
    """Read-back button callback.

    Callbacks run at the start of the run they trigger, before any widget is
    instantiated. That is what lets the editable boxes be *assigned* the new
    extraction (a plain button handler could not, and leaving the old text in
    place is how one entry's edits used to survive into the next).
    """
    values = _form_values()
    if not str(values["intake_narrative"] or "").strip():
        # A blank resubmit must not leave the previous patient's card sitting
        # under a "nothing typed" message.
        reset_intake_state()
        st.session_state["intake_notice"] = EMPTY_SUBMIT_NOTICE
        return
    _read_back(
        values["intake_narrative"],
        values["intake_temp"],
        values["intake_hr"],
        values["intake_spo2"],
        values["intake_sbp"],
        values["intake_age"],
    )


def _read_back(narrative: str,
               temperature: Optional[float],
               heart_rate: Optional[float],
               spo2: Optional[float],
               systolic: Optional[float],
               age: Optional[int]) -> None:
    """Extract, merge with the typed numbers, and store the result.

    The editable boxes are assigned here too, so the next render shows the new
    extraction instead of whatever the previous entry left in them.
    """
    entities, vitals, read = _collect(
        narrative, temperature, heart_rate, spo2, systolic, age
    )
    summary = understanding_summary(entities, vitals, read.warnings)
    findings_text = format_findings(summary["findings"])
    denials_text = format_findings(summary["denials"])

    st.session_state["intake_entities"] = entities
    st.session_state["intake_vitals"] = vitals
    st.session_state["intake_warnings"] = list(read.warnings)
    st.session_state["intake_unknown_temperature"] = read.unknown_temperature
    st.session_state["intake_signature"] = entity_signature(entities, vitals)
    st.session_state["intake_baseline_findings"] = parse_terms(findings_text)
    st.session_state["intake_baseline_denials"] = parse_terms(denials_text)
    st.session_state["intake_findings"] = findings_text
    st.session_state["intake_denials"] = denials_text
    record_transition("intake.readback", mode="intake")


def _handle_export() -> None:
    """Download callback. Nothing about the patient is recorded, only that the
    card left the app."""
    record_transition("intake.export", mode="intake")


def _render_readback(current_signature: str) -> None:
    """Render "here's what I understood" and the card, or the empty state."""
    entities = st.session_state.get("intake_entities")
    if not entities:
        st.markdown("### 2. Here's what I understood")
        st.info(EMPTY_STATE_HINT)
        return

    vitals = st.session_state.get("intake_vitals") or {}
    warnings = st.session_state.get("intake_warnings") or []
    unknown_temperature = st.session_state.get("intake_unknown_temperature")
    summary = understanding_summary(entities, vitals, warnings)

    stale = current_signature != st.session_state.get(
        "intake_signature", current_signature
    )

    st.markdown("### 2. Here's what I understood")
    st.caption("This is what will be on the card below. Change anything that is wrong.")

    findings_text = st.text_area(
        "Symptoms I understood", key="intake_findings", height=90,
        help="Comma separated. Add what is missing.",
    )
    denials_text = st.text_area(
        "Symptoms you said are NOT happening", key="intake_denials", height=90,
        help="Kept separate: a denial is never scored as a finding.",
    )

    if not parse_terms(findings_text) and not parse_terms(denials_text):
        st.info(NO_MATCH_NOTICE)

    # The patient's own words for an absent function ("not breathing"), quoted and
    # labelled. The card carries the same line; nothing here names a diagnosis.
    absent = absence_phrases(entities.get("raw_narrative"))
    if absent:
        st.markdown(
            "**In your words:** "
            + _escape("; ".join(f'"{phrase}"' for phrase in absent))
            + " — quoted, not interpreted."
        )

    if summary["history"]:
        st.markdown("**Past history** (recorded, not part of what is happening now): "
                    + _escape(", ".join(summary["history"])))
    if summary["hypothetical"]:
        st.markdown("**Asked about, not reported as happening**: "
                    + _escape(", ".join(summary["hypothetical"])))
    if summary["context_tags"]:
        st.caption("Tags: " + _escape("; ".join(
            f"{finding} = {', '.join(tags)}"
            for finding, tags in sorted(summary["context_tags"].items())
        )))
    if summary["question_prompt"]:
        st.info(summary["question_prompt"])

    if unknown_temperature is not None:
        st.warning(
            f"Temperature read as {unknown_temperature:g} with no unit. Add °C or °F "
            "above or in your words - it is not guessed, because 39 °C and 39 °F are "
            "different."
        )
    for warning in warnings:
        st.warning(warning)
    # Input sanity, not triage: the intake screen shows no tier, so an extreme
    # reading would otherwise sit there with no comment at all.
    for warning in extreme_reading_warnings(vitals):
        st.warning(warning)
    if summary["warning"]:
        st.warning(summary["warning"])

    measured = summary["measured_vitals"]
    st.markdown(
        "**Measured:** "
        + (_escape(", ".join(f"{name} {value}" for name, value in measured.items()))
           if measured else "nothing yet")
    )
    if summary["unmeasured_vitals"]:
        st.caption("Not measured (never assumed normal): "
                   + _escape(", ".join(summary["unmeasured_vitals"])))

    corrected = correct_entities(
        entities,
        findings=findings_text,
        denials=denials_text,
    )
    assessment = build_assessment(corrected, vitals, vitals_warnings=warnings)

    # Honest disclosure: the card says so when the patient changed the extraction,
    # exactly as the prototype does. Compared against the extraction baseline, not
    # against the box, so re-formatting whitespace is not "an edit".
    edited = (
        parse_terms(findings_text) != st.session_state.get("intake_baseline_findings", [])
        or parse_terms(denials_text) != st.session_state.get("intake_baseline_denials", [])
    )
    card = build_handoff(corrected, vitals, assessment, corrected=edited,
                         include_tier=False)
    if stale:
        card = OUTDATED_CARD_MARKER + "\n\n" + card

    st.markdown("### 3. Card to show a clinician")
    st.caption("Copy this, or download it. It contains what you told me and what was "
               "not measured - no diagnosis and no urgency rating.")
    if stale:
        st.warning(STALE_WARNING)
    st.code(card, language="")
    st.download_button(
        "Download the card (.txt)",
        data=card,
        file_name="symptom_intake_card.txt",
        mime="text/plain",
        width="content",
        icon=":material/download:",
        key="intake_download",
        on_click=_handle_export,
    )

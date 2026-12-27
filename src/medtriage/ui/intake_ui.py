"""
The patient-facing intake form (``APP_MODE=intake``).

What it shows, in this order:

1. the emergency notice, before the patient types anything;
2. the narrative box and the vitals the patient happens to know;
3. "Here's what I understood" - every finding, denial, ConText tag, reading and
   warning, editable, so a misread can be fixed instead of quietly changing the
   handoff;
4. the copyable clinician handoff card, with the original words, the structured
   findings, the denials, the vitals and what was **not** measured.

What it does not show: a care tier, a severity score, "safe to wait" phrasing, or
any other statement about how urgent this is. The engine still runs - the handoff
card needs the missing-data list - but its tier is not rendered here, because an
unreviewed rule table must not tell a patient how urgent they are.

The module is deliberately separate from ``streamlit_app.py``: one import and one
call site, so the intake surface cannot pick up a tier widget by accident.
"""

import html
from typing import Any, Dict, Optional

import streamlit as st

from medtriage.engine.assessment import build_assessment
from medtriage.config import EMERGENCY_NOTICE
from medtriage.intake.handoff import build_handoff
from medtriage.engine.extractor import extract_medical_entities, extract_vitals
from medtriage.intake.understanding import (
    correct_entities,
    entity_signature,
    format_findings,
    understanding_summary,
)

__all__ = ["render_intake", "INTAKE_CAPTION"]


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


#: Said once, plainly, above the form.
INTAKE_CAPTION = (
    "This form does not rate how urgent your symptoms are. It records what you "
    "describe in a structured form you can hand to a clinician."
)


def render_intake() -> None:
    """Render the whole intake page. Returns nothing; call ``st.stop()`` after."""
    st.title("🏥 Symptom intake")
    st.error(EMERGENCY_NOTICE)
    st.caption(INTAKE_CAPTION)

    narrative = st.text_area(
        "Describe what is happening, in your own words",
        key="intake_narrative",
        height=160,
        placeholder="Example: my mother has had chest pain for 30 minutes and is sweating.",
    )

    st.markdown("**Numbers, if you have them**")
    st.caption("Blank means not measured. Nothing is assumed to be normal.")
    col_a, col_b, col_c, col_d = st.columns(4)
    with col_a:
        temperature = st.number_input("Temperature (°F)", 80.0, 115.0, value=None,
                                      step=0.1, key="intake_temp",
                                      placeholder="Not measured")
    with col_b:
        heart_rate = st.number_input("Heart rate (bpm)", 20, 300, value=None, step=1,
                                     key="intake_hr", placeholder="Not measured")
    with col_c:
        spo2 = st.number_input("SpO2 (%)", 50, 100, value=None, step=1,
                               key="intake_spo2", placeholder="Not measured")
    with col_d:
        systolic = st.number_input("Systolic BP (mmHg)", 40, 300, value=None, step=1,
                                   key="intake_sbp", placeholder="Not measured")

    age = st.number_input("Age in years (optional)", 0, 120, value=None, step=1,
                          key="intake_age", placeholder="Not stated")

    if not st.button("Read this back to me", type="primary", use_container_width=True,
                     key="intake_read"):
        _render_remembered()
        return

    _read_back(narrative, temperature, heart_rate, spo2, systolic, age)
    _render_remembered()


def _read_back(narrative: str,
               temperature: Optional[float],
               heart_rate: Optional[float],
               spo2: Optional[float],
               systolic: Optional[float],
               age: Optional[int]) -> None:
    """Extract, merge with the typed numbers, and store the result."""
    if not (narrative or "").strip():
        st.info("Nothing typed yet, so there is nothing to read back.")
        return

    entities = extract_medical_entities(narrative)
    if age is not None:
        entities = dict(entities, age=int(age))

    read = extract_vitals(narrative)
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

    st.session_state["intake_entities"] = entities
    st.session_state["intake_vitals"] = vitals
    st.session_state["intake_warnings"] = list(read.warnings)
    st.session_state["intake_unknown_temperature"] = read.unknown_temperature
    st.session_state["intake_signature"] = entity_signature(entities, vitals)


def _render_remembered() -> None:
    """Render the stored read-back, if there is one."""
    entities = st.session_state.get("intake_entities")
    if not entities:
        return

    vitals = st.session_state.get("intake_vitals") or {}
    warnings = st.session_state.get("intake_warnings") or []
    unknown_temperature = st.session_state.get("intake_unknown_temperature")
    summary = understanding_summary(entities, vitals, warnings)

    st.divider()
    st.subheader("📝 Here's what I understood")
    st.caption("This is what will be on the card below. Change anything that is wrong.")

    col_findings, col_denials = st.columns(2)
    with col_findings:
        findings_text = st.text_area(
            "Symptoms I understood", key="intake_findings", height=90,
            value=format_findings(summary["findings"]),
            help="Comma separated. Add what is missing.",
        )
    with col_denials:
        denials_text = st.text_area(
            "Symptoms you said are NOT happening", key="intake_denials", height=90,
            value=format_findings(summary["denials"]),
            help="Kept separate: a denial is never scored as a finding.",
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
    card = build_handoff(corrected, vitals, assessment, include_tier=False)

    st.divider()
    st.subheader("🧾 Card to show a clinician")
    st.caption("Copy this, or download it. It contains what you told me and what was "
               "not measured - no diagnosis and no urgency rating.")
    st.code(card, language="")
    st.download_button(
        "📥 Download the card (.txt)",
        data=card,
        file_name="symptom_intake_card.txt",
        mime="text/plain",
        use_container_width=True,
        key="intake_download",
    )

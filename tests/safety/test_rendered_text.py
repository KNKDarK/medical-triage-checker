"""
Scan what the intake page actually renders, for every class of string it must not.

``test_app_modes.py`` checks a happy path with one narrative. This file sweeps the
awkward ones - an arrest phrase, an unmatched phrase, an implausible reading, a
denial-only message, a question, a typo - because the strings that leaked in the
audit were exactly the ones the happy path never reached: ``heart_rate 118`` in
"Measured", ``- heart_rate not measured`` on the card, ``(respiratory arrest)``
next to a patient's own words.

Run: ``python -m pytest -q tests/safety/test_rendered_text.py``
"""

import os

import pytest

from medtriage.config import APP_MODE_ENV, APP_MODE_INTAKE

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APP_PATH = os.path.join(REPO_ROOT, "streamlit_app.py")

#: Tier labels and scores: intake mode never rates urgency.
FORBIDDEN_TIER_WORDS = (
    "EMERGENCY", "URGENT", "NON-URGENT", "HOME-CARE", "UNDETERMINED",
    "Care tier", "care tier", "Severity", "severity score", "safe to wait",
    "Safe to wait", "Ordinal severity",
)

#: The engine's own vocabulary - a log line, not a sentence for a patient.
FORBIDDEN_KEYS = (
    "heart_rate", "blood_pressure", "systolic_bp", "unknown_temperature",
    "symptoms_found", "negated_symptoms", "VitalsRead", "None recorded",
)

#: Rule descriptions that name a diagnosis. The absence rules carry them; the card
#: must quote the patient instead.
FORBIDDEN_DIAGNOSES = (
    "respiratory arrest", "cardiac arrest", "myocardial infarction", "sepsis",
)

NARRATIVES = (
    "chest pain for 30 minutes and sweating",
    "my father is not breathing",
    "tooth pain",
    "HR 400 and chest pain",
    "bp 400",
    "I do not have chest pain but my arm feels heavy",
    "could this be a heart attack?",
    "chest pian",
    "",
)


def _all_text(app):
    parts = []
    for attribute in ("markdown", "caption", "title", "subheader", "text",
                      "warning", "error", "info", "success", "code"):
        for element in getattr(app, attribute, []):
            parts.append(str(getattr(element, "value", "") or ""))
    for area in app.text_area:
        parts.append(str(area.value or ""))
    for number in getattr(app, "number_input", []):
        parts.append(str(number.label or ""))
    return "\n".join(parts)


def _run(monkeypatch, tmp_path, narrative):
    streamlit_testing = pytest.importorskip(
        "streamlit.testing.v1", reason="AppTest is needed for rendered-text checks"
    )
    monkeypatch.setenv(APP_MODE_ENV, APP_MODE_INTAKE)
    monkeypatch.setenv("MEDTRIAGE_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("MEDTRIAGE_DB", str(tmp_path / "accounts.db"))
    app = streamlit_testing.AppTest.from_file(APP_PATH, default_timeout=90)
    app.run()
    for button in app.button:
        if button.label == "👤 Continue without an account":
            button.click()
            app.run()
            break
    if narrative:
        app.text_area(key="intake_narrative").set_value(narrative).run()
        app.number_input(key="intake_spo2").set_value(60).run()
        app.button(key="intake_read").click().run()
    return app


@pytest.mark.parametrize("narrative", NARRATIVES, ids=[n[:28] or "blank" for n in NARRATIVES])
def test_intake_renders_no_tier_no_score_no_diagnosis(monkeypatch, tmp_path, narrative):
    app = _run(monkeypatch, tmp_path, narrative)
    assert not list(app.exception), [error.value for error in app.exception]
    text = _all_text(app)
    for forbidden in FORBIDDEN_TIER_WORDS:
        assert forbidden not in text, f"{forbidden!r} must not be rendered in intake"
    for forbidden in FORBIDDEN_KEYS:
        assert forbidden not in text, f"{forbidden!r} is an engine key, not a sentence"
    for forbidden in FORBIDDEN_DIAGNOSES:
        assert forbidden not in text, f"{forbidden!r} is a diagnosis this tool may not make"


def test_measured_vitals_are_written_with_labels_and_units(monkeypatch, tmp_path):
    app = _run(monkeypatch, tmp_path, "chest pain for 30 minutes")
    text = _all_text(app)
    assert "SpO2 60%" in text          # label + value + unit, no engine key
    card = "\n".join(code.value or "" for code in app.code)
    assert "Heart rate: not measured" in card
    assert "Temperature: not measured" in card


def test_original_words_are_escaped_on_markdown_and_inert_in_the_card(monkeypatch,
                                                                     tmp_path):
    """Two surfaces, two rules - both deliberate.

    Markdown is HTML: anything user-typed that reaches it is escaped. The card is
    ``st.code``, which renders text, not HTML, so it keeps the words verbatim - an
    alterable "original words" section would not be original words.
    """
    app = _run(monkeypatch, tmp_path, "<script>alert(1)</script> chest pain")
    markdown = "\n".join(str(getattr(element, "value", "")) for element in app.markdown)
    assert "<script>" not in markdown
    card = "\n".join(code.value or "" for code in app.code)
    assert "<script>alert(1)</script>" in card

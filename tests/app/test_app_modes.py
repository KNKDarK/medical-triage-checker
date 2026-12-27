"""
The ``APP_MODE`` seam: prototype, intake, shadow.

The property that matters here is negative: in ``intake`` mode the app must not
render a care tier, a score, or "safe to wait" phrasing. An unreviewed rule table
may not tell a patient how urgent they are, and a UI regression that reintroduces
the tier must fail a test rather than a patient.

Run: ``python -m pytest -q test_app_modes.py``
"""

import os

import pytest

from medtriage.config import (
    APP_MODE_ENV,
    APP_MODE_INTAKE,
    APP_MODE_PROTOTYPE,
    APP_MODE_SHADOW,
    APP_MODES,
    DEFAULT_APP_MODE,
    EMERGENCY_NOTICE,
    app_mode,
    is_intake,
    is_shadow,
    shows_dynamic_tier,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APP_PATH = os.path.join(REPO_ROOT, "streamlit_app.py")

#: Strings that must never reach an intake screen.
FORBIDDEN_IN_INTAKE = (
    "EMERGENCY",
    "URGENT",
    "NON-URGENT",
    "HOME-CARE",
    "UNDETERMINED",
    "Care tier",
    "Severity Score",
    "safe to wait",
    "Safe to wait",
)


def _run_app(monkeypatch, mode=None, narrative=None):
    """Render the app with a given mode, bypassing the login gate."""
    element_tree = pytest.importorskip("streamlit.testing.v1")
    if mode is None:
        monkeypatch.delenv(APP_MODE_ENV, raising=False)
    else:
        monkeypatch.setenv(APP_MODE_ENV, mode)

    app = element_tree.AppTest.from_file(APP_PATH, default_timeout=90)
    app.run()
    for button in app.button:
        if button.label == "👤 Continue without an account":
            button.click()
    app.run()

    if narrative is not None:
        for area in app.text_area:
            if "Describe what is happening" in area.label:
                area.input(narrative)
        for button in app.button:
            if button.label == "Read this back to me":
                button.click()
        app.run()

    return app


def _all_text(app):
    parts = []
    for attribute in ("markdown", "caption", "title", "subheader", "text",
                      "warning", "error", "info", "success", "code"):
        for element in getattr(app, attribute, []):
            value = getattr(element, "value", "") or ""
            parts.append(str(value))
    for area in app.text_area:
        parts.append(str(area.value or ""))
    return "\n".join(parts)


class TestConfig:
    def test_default_is_the_prototype(self):
        assert app_mode({}) == DEFAULT_APP_MODE == APP_MODE_PROTOTYPE
        assert shows_dynamic_tier({}) is True

    @pytest.mark.parametrize("mode", APP_MODES)
    def test_every_documented_mode_is_accepted(self, mode):
        assert app_mode({APP_MODE_ENV: mode}) == mode

    def test_intake_and_shadow_hide_the_tier(self):
        assert is_intake({APP_MODE_ENV: APP_MODE_INTAKE}) is True
        assert is_shadow({APP_MODE_ENV: APP_MODE_SHADOW}) is True
        assert shows_dynamic_tier({APP_MODE_ENV: APP_MODE_INTAKE}) is False
        assert shows_dynamic_tier({APP_MODE_ENV: APP_MODE_SHADOW}) is False

    def test_a_typo_is_not_silently_ignored(self):
        with pytest.raises(ValueError):
            app_mode({APP_MODE_ENV: "intak"})
        with pytest.raises(ValueError):
            app_mode({APP_MODE_ENV: "shadow"})

    def test_blank_falls_back_to_the_default(self):
        assert app_mode({APP_MODE_ENV: "   "}) == DEFAULT_APP_MODE


class TestIntakeMode:
    def test_the_emergency_notice_comes_before_anything_else(self, monkeypatch):
        app = _run_app(monkeypatch, APP_MODE_INTAKE)
        assert not list(app.exception), [e.value for e in app.exception]
        assert EMERGENCY_NOTICE in _all_text(app)
        assert any(notice.value == EMERGENCY_NOTICE for notice in app.error)

    def test_no_dynamic_tier_is_rendered(self, monkeypatch):
        app = _run_app(monkeypatch, APP_MODE_INTAKE,
                       narrative="chest pain for 30 minutes and sweating")
        assert not list(app.exception), [e.value for e in app.exception]
        text = _all_text(app)
        for forbidden in FORBIDDEN_IN_INTAKE:
            assert forbidden not in text, f"{forbidden!r} must not be shown in intake mode"

    def test_the_read_back_and_the_card_are_rendered(self, monkeypatch):
        app = _run_app(monkeypatch, APP_MODE_INTAKE,
                       narrative="chest pain for 30 minutes and sweating")
        text = _all_text(app)
        assert "Here's what I understood" in text
        assert "Card to show a clinician" in text
        # The card itself: structured findings plus what was not measured.
        assert any("WHAT TO TELL THE CLINICIAN" in (code.value or "") for code in app.code)
        assert any("not measured" in (code.value or "") for code in app.code)

    def test_the_card_carries_no_tier(self, monkeypatch):
        app = _run_app(monkeypatch, APP_MODE_INTAKE, narrative="chest pain right now")
        card = "\n".join(code.value or "" for code in app.code)
        assert "THIS TOOL'S TIER" not in card
        for forbidden in FORBIDDEN_IN_INTAKE:
            assert forbidden not in card


class TestShadowMode:
    def test_shadow_says_it_is_shadow_and_shows_no_tier(self, monkeypatch):
        app = _run_app(monkeypatch, APP_MODE_SHADOW, narrative="chest pain right now")
        assert not list(app.exception)
        text = _all_text(app)
        assert "Shadow mode" in text
        for forbidden in FORBIDDEN_IN_INTAKE:
            assert forbidden not in text


class TestPrototypeMode:
    def test_the_default_still_renders_the_tabs(self, monkeypatch):
        app = _run_app(monkeypatch)
        assert not list(app.exception)
        labels = [tab.label for tab in app.tabs]
        assert any("Triage" in label for label in labels)
        # The prototype is the only mode that keeps the full surface; the intake
        # page must not be what a prototype deployment shows.
        assert "Symptom intake" not in _all_text(app)

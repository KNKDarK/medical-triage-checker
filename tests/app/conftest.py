"""
Shared fixtures for the app-level tests.

Two things every app test needs and no app test should have to remember:

* ``MEDTRIAGE_AUDIT_LOG`` pointed into ``tmp_path``. The intake screen writes an
  audit line on read-back/clear/export, and a test run must not scribble into
  ``logs/audit.jsonl`` (or worse, depend on state left there by a previous test).
* a rendered app in ``intake`` mode with the guest gate already passed, because
  the login screen is not what most of these tests are about.
"""

import os

import pytest

from medtriage.config import APP_MODE_ENV, APP_MODE_INTAKE

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APP_PATH = os.path.join(REPO_ROOT, "streamlit_app.py")

GUEST_LABEL = "👤 Continue without an account"


def _all_text(app):
    """Every piece of text the page rendered, for forbidden-string scans."""
    parts = []
    for attribute in ("markdown", "caption", "title", "subheader", "text",
                      "warning", "error", "info", "success", "code"):
        for element in getattr(app, attribute, []):
            parts.append(str(getattr(element, "value", "") or ""))
    for area in app.text_area:
        parts.append(str(area.value or ""))
    return "\n".join(parts)


def _card(app):
    """The handoff card: the last ``st.code`` on the page."""
    codes = [code.value or "" for code in app.code]
    return codes[-1] if codes else ""


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Keep the audit file and the account database out of the repo."""
    monkeypatch.setenv("MEDTRIAGE_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("MEDTRIAGE_DB", str(tmp_path / "accounts.db"))
    return {"audit_log": str(tmp_path / "audit.jsonl")}


@pytest.fixture
def make_app(monkeypatch):
    """Return a factory that renders the app in a given mode, logged in as guest."""
    streamlit_testing = pytest.importorskip(
        "streamlit.testing.v1", reason="AppTest is needed for UI behaviour"
    )

    def factory(mode=APP_MODE_INTAKE):
        if mode is None:
            monkeypatch.delenv(APP_MODE_ENV, raising=False)
        else:
            monkeypatch.setenv(APP_MODE_ENV, mode)
        app = streamlit_testing.AppTest.from_file(APP_PATH, default_timeout=90)
        app.run()
        for button in app.button:
            if button.label == GUEST_LABEL:
                button.click()
                app.run()
                break
        return app

    return factory


@pytest.fixture
def intake_app(make_app):
    """A rendered intake page, guest login done, nothing read back yet."""
    return make_app(APP_MODE_INTAKE)

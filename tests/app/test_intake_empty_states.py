"""
Empty states, clearing, and the audit trail (QA-03, QA-06, QA-18, QA-23).

The failure that made these tests necessary: guest A typed an age and a narrative,
pressed "Exit Guest", and guest B's intake form arrived pre-filled - the card
rendered ``WHO: 44 years old`` and ``ORIGINAL WORDS: my leg is bleeding`` for
someone who had typed nothing. ``clear_session()`` wiped the login keys and left
the patient's symptoms in place.

Run: ``python -m pytest -q tests/app/test_intake_empty_states.py``
"""

import json
import os

from medtriage.config import APP_MODE_PROTOTYPE
from medtriage.intake.audit_hooks import EVENTS
from medtriage.ui.intake_ui import CLEARED_NOTICE, EMPTY_STATE_HINT

PHI_CANARY = "QA-PHI-CANARY john.doe@example.com 9876543210"


def _card(app):
    codes = [code.value or "" for code in app.code]
    return codes[-1] if codes else ""


def _read_back(app, narrative, age=None):
    app.text_area(key="intake_narrative").set_value(narrative).run()
    if age is not None:
        app.number_input(key="intake_age").set_value(age).run()
    app.button(key="intake_read").click().run()
    return app


def _intake_keys(app):
    return sorted(key for key in app.session_state
                  if str(key).startswith("intake") and not str(key).startswith("intake_read")
                  and not str(key).startswith("intake_clear"))


class TestEmptyStates:
    def test_nothing_is_read_back_before_the_button(self, intake_app):
        app = intake_app
        assert _card(app) == ""
        assert any(EMPTY_STATE_HINT == info.value for info in app.info)

    def test_clearing_removes_the_card_and_the_state(self, intake_app):
        app = _read_back(intake_app, "chest pain", age=44)
        assert _card(app)
        assert any("WHO: 44 years old" in _card(app) for _ in [0])

        app.button(key="intake_clear").click().run()
        assert _card(app) == ""
        assert any(CLEARED_NOTICE == info.value for info in app.info)
        # Derived state is gone...
        for key in ("intake_entities", "intake_vitals", "intake_signature",
                    "intake_warnings", "intake_baseline_findings"):
            assert key not in app.session_state, key
        # ...and the widget keys are back to their defaults rather than deleted,
        # so the next entry starts from an empty form, not from this one's text.
        assert app.session_state["intake_narrative"] == ""
        assert app.session_state["intake_age"] is None
        assert app.session_state["intake_spo2"] is None
        assert app.session_state["intake_findings"] == ""
        assert app.session_state["intake_denials"] == ""

    def test_clearing_resets_the_editable_boxes(self, intake_app):
        app = _read_back(intake_app, "chest pain and sweating")
        app.text_area(key="intake_findings").set_value("chest pain").run()
        assert app.session_state["intake_findings"] == "chest pain"
        app.button(key="intake_clear").click().run()
        # No card is rendered after a clear, so the boxes are gone from the page;
        # what matters is that their stored text is empty for the next entry.
        assert app.session_state["intake_findings"] == ""
        assert app.session_state["intake_denials"] == ""


class TestGridNoBleedBetweenSessions:
    def test_logout_wipes_the_intake_state(self, make_app):
        """QA-03: the next guest must not inherit this one's symptoms."""
        app = make_app(APP_MODE_PROTOTYPE)
        # A prototype page cannot create intake state through the UI, so plant it:
        # this is exactly what a mode switch used to leave behind (QA-23).
        app.session_state["intake_entities"] = {
            "raw_narrative": "my leg is bleeding",
            "symptoms_found": ["bleeding"],
            "age": 44,
        }
        app.session_state["intake_vitals"] = {"spo2": 88}
        app.session_state["intake_signature"] = "stale"
        app.run()
        left = [key for key in app.session_state if str(key).startswith("intake_entities")]
        assert left == []
        assert "intake_signature" not in app.session_state

        for button in app.button:
            if button.label.endswith("Exit Guest") or button.label.endswith("Logout"):
                button.click()
                app.run()
                break
        assert [key for key in app.session_state
                if str(key).startswith("intake") and "entities" in str(key)] == []


class TestAuditTrail:
    def test_read_back_and_clear_are_recorded_without_patient_data(self, intake_app,
                                                                  isolated_state):
        app = _read_back(intake_app, PHI_CANARY)
        app.button(key="intake_clear").click().run()

        path = isolated_state["audit_log"]
        assert os.path.exists(path)
        events = []
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        for line in text.splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            events.append(record["event"])
            assert sorted(record) == ["event", "mode", "rule_ids", "ruleset_version",
                                      "timestamp_utc"]
            assert record["mode"] == "intake"
            assert len(record["ruleset_version"]) == 64
        assert events[:2] == ["intake.readback", "intake.clear"]

        # The closed schema plus the redaction pass: no contact detail, no narrative.
        for canary in ("QA-PHI-CANARY", "john.doe@example.com", "9876543210",
                       "chest", "narrative"):
            assert canary not in text

    def test_every_event_name_is_known(self):
        assert set(EVENTS) == {"intake.readback", "intake.clear", "intake.export"}

    def test_export_is_wired_and_records_only_the_transition(self, intake_app,
                                                             isolated_state):
        """AppTest cannot fire a download, so the wiring is checked at the seam."""
        import inspect

        from medtriage.ui import intake_ui

        source = inspect.getsource(intake_ui._render_readback)
        assert "on_click=_handle_export" in source
        assert "Download the card (.txt)" in source

        _read_back(intake_app, "chest pain")
        intake_ui._handle_export()  # what the download button calls
        with open(isolated_state["audit_log"], encoding="utf-8") as handle:
            records = [json.loads(line) for line in handle if line.strip()]
        assert records[-1]["event"] == "intake.export"
        assert "intake.readback" in [record["event"] for record in records]

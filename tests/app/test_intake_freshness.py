"""
A card must describe the inputs that are on the screen (QA-01, QA-02, QA-06, QA-17).

The failure this pins down: type "my leg is bleeding", read it back, then change
SpO2 from 98 to 60. The card kept saying ``SpO2: 98%`` - a clinician-facing
artefact disagreeing with the form above it, with nothing on the page to say so.
The second failure: edits in "Symptoms I understood" survived onto the *next*
submission, so a sore throat card carried "leg bleeding" because the text box was
never re-seeded.

Run: ``python -m pytest -q tests/app/test_intake_freshness.py``
"""

from medtriage.ui.intake_ui import OUTDATED_CARD_MARKER, STALE_WARNING


def _card(app):
    codes = [code.value or "" for code in app.code]
    return codes[-1] if codes else ""


def _read_back(app, narrative):
    app.text_area(key="intake_narrative").set_value(narrative).run()
    app.button(key="intake_read").click().run()
    return app


def _stale_warnings(app):
    return [warning.value for warning in app.warning]


class TestFreshness:
    def test_a_fresh_card_is_not_marked_outdated(self, intake_app):
        app = intake_app
        _read_back(app, "chest pain and sweating")
        assert not any(STALE_WARNING in text for text in _stale_warnings(app))
        assert not _card(app).startswith(OUTDATED_CARD_MARKER)

    def test_changing_a_vital_after_read_back_marks_the_card_outdated(self, intake_app):
        app = intake_app
        _read_back(app, "my leg is bleeding")
        app.number_input(key="intake_spo2").set_value(98).run()
        app.button(key="intake_read").click().run()
        assert "SpO2: 98%" in _card(app)

        # The number the patient can see is now 60; the card still says 98.
        app.number_input(key="intake_spo2").set_value(60).run()
        assert any(STALE_WARNING in text for text in _stale_warnings(app))
        assert _card(app).startswith(OUTDATED_CARD_MARKER)
        # Still there to read, still carrying the old reading - but flagged, and
        # the downloaded copy is the same flagged string.
        assert "SpO2: 98%" in _card(app)

    def test_changing_the_age_after_read_back_marks_the_card_outdated(self, intake_app):
        app = intake_app
        _read_back(app, "chest pain")
        app.number_input(key="intake_age").set_value(44).run()
        assert any(STALE_WARNING in text for text in _stale_warnings(app))

    def test_typing_a_new_narrative_after_read_back_marks_the_card_outdated(self, intake_app):
        app = intake_app
        _read_back(app, "chest pain")
        app.text_area(key="intake_narrative").set_value("sore throat").run()
        assert any(STALE_WARNING in text for text in _stale_warnings(app))

    def test_the_signature_is_stored_and_compared(self, intake_app):
        """QA-17: the signature used to be written and never read."""
        app = intake_app
        _read_back(app, "chest pain")
        assert "intake_signature" in app.session_state
        stored = app.session_state["intake_signature"]
        app.number_input(key="intake_hr").set_value(120).run()
        assert app.session_state["intake_signature"] == stored  # not silently rewritten


class TestNoBleedBetweenEntries:
    def test_edits_do_not_survive_the_next_submission(self, intake_app):
        """QA-02: the boxes are re-seeded from the new extraction, every time."""
        app = intake_app
        _read_back(app, "chest pain and sweating")
        app.text_area(key="intake_findings").set_value(
            "chest pain, sweating, dizziness").run()
        assert "dizziness" in _card(app)

        _read_back(app, "sore throat")
        box = app.text_area(key="intake_findings").value
        assert box == "sore throat"
        for gone in ("dizziness", "chest pain", "sweating"):
            assert gone not in box
            assert gone not in _card(app)

    def test_a_blank_resubmit_clears_the_previous_card(self, intake_app):
        """QA-06: no old card under a 'nothing typed yet' line."""
        app = intake_app
        _read_back(app, "chest pain")
        assert _card(app)

        app.text_area(key="intake_narrative").set_value("").run()
        app.button(key="intake_read").click().run()
        assert _card(app) == ""
        assert "intake_entities" not in app.session_state
        assert any("Nothing typed yet" in info.value for info in app.info)

"""
What the card and the warnings are allowed to say (QA-04, QA-05, QA-15).

Three separate promises:

* the card discloses an edit ("I edited the findings below after reading them
  back") only when the patient actually changed something - it was never passed
  from intake, so it never appeared;
* the patient's own words for an absent function ("not breathing") are on the
  card, because the phrase list extracts nothing from them and the card otherwise
  read "Findings: none recorded";
* an extreme typed reading gets a neutral double-check warning that makes no
  clinical claim - intake mode has no tier to fall back on, but it also must not
  grow one.

Run: ``python -m pytest -q tests/app/test_intake_card_flags.py``
"""

from medtriage.intake.understanding import EXTREME_READING_NOTE
from medtriage.ui.intake_ui import NO_MATCH_NOTICE

FORBIDDEN_IN_INTAKE = (
    "EMERGENCY", "URGENT", "NON-URGENT", "HOME-CARE", "UNDETERMINED",
    "Care tier", "Severity Score", "safe to wait", "Safe to wait",
)

EDIT_DISCLOSURE = "I edited the findings below after reading them back"


def _card(app):
    codes = [code.value or "" for code in app.code]
    return codes[-1] if codes else ""


def _read_back(app, narrative):
    app.text_area(key="intake_narrative").set_value(narrative).run()
    app.button(key="intake_read").click().run()
    return app


class TestEditDisclosure:
    def test_an_unedited_card_does_not_claim_an_edit(self, intake_app):
        app = _read_back(intake_app, "chest pain and sweating")
        assert EDIT_DISCLOSURE not in _card(app)

    def test_adding_a_finding_is_disclosed(self, intake_app):
        app = _read_back(intake_app, "chest pain and sweating")
        app.text_area(key="intake_findings").set_value(
            "chest pain, sweating, dizziness").run()
        assert EDIT_DISCLOSURE in _card(app)

    def test_reformatting_whitespace_is_not_an_edit(self, intake_app):
        app = _read_back(intake_app, "chest pain and sweating")
        app.text_area(key="intake_findings").set_value("chest pain,   sweating").run()
        assert EDIT_DISCLOSURE not in _card(app)

    def test_a_denial_edit_is_disclosed(self, intake_app):
        app = _read_back(intake_app, "chest pain")
        app.text_area(key="intake_denials").set_value("fever").run()
        assert EDIT_DISCLOSURE in _card(app)


class TestAbsentFunctionIsQuoted:
    def test_not_breathing_is_on_the_card_in_the_patients_words(self, intake_app):
        """QA-04: this used to render 'Findings: none recorded' and nothing else."""
        app = _read_back(intake_app, "my father is not breathing")
        card = _card(app)
        assert "In the patient's own words" in card
        assert '"not breathing"' in card
        # The rule's own description is a diagnostic label, and stays out.
        assert "respiratory arrest" not in card
        assert "In your words:" in "\n".join(
            markdown.value for markdown in app.markdown
        )

    def test_no_pulse_is_quoted(self, intake_app):
        app = _read_back(intake_app, "no pulse and he is not responding")
        card = _card(app)
        assert '"no pulse"' in card
        assert '"not responding"' in card


class TestExtremeReadingWarning:
    def test_a_low_oxygen_reading_gets_a_neutral_warning(self, intake_app):
        app = intake_app
        app.text_area(key="intake_narrative").set_value("feeling unwell").run()
        app.number_input(key="intake_spo2").set_value(60).run()
        app.button(key="intake_read").click().run()
        warnings = "\n".join(warning.value for warning in app.warning)
        assert "SpO2 60%" in warnings
        assert "Double-check the device, the number and the unit" in warnings
        assert "call 112 or 108" in warnings
        assert EXTREME_READING_NOTE in warnings
        for forbidden in FORBIDDEN_IN_INTAKE:
            assert forbidden not in warnings

    def test_a_normal_reading_gets_no_warning(self, intake_app):
        app = intake_app
        app.text_area(key="intake_narrative").set_value("feeling unwell").run()
        app.number_input(key="intake_spo2").set_value(97).run()
        app.number_input(key="intake_hr").set_value(78).run()
        app.button(key="intake_read").click().run()
        warnings = "\n".join(warning.value for warning in app.warning)
        assert "unusual reading to type" not in warnings


class TestZeroMatch:
    def test_an_unmatched_phrasing_says_so_and_keeps_the_words(self, intake_app):
        """QA-07: 'no match' must not look like 'nothing typed'."""
        app = _read_back(intake_app, "tooth pain")
        assert any(NO_MATCH_NOTICE == info.value for info in app.info)
        assert "tooth pain" in _card(app)

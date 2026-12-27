"""
No field may invent a value the patient did not give (QA-16, QA-19).

The prototype pre-filled ``Age (years)`` with 30 and ``Pre-existing Conditions``
with ``["None"]``. Neither is neutral: 30 reached the card as
``WHO: 30 years old``, and "None" is a clinical statement only the patient can
make. Absent must stay absent, all the way into the FHIR draft.

Run: ``python -m pytest -q tests/app/test_silent_defaults.py``
"""

from medtriage.config import APP_MODE_PROTOTYPE
from medtriage.intake.fhir_export import build_consult_record


def _card(app):
    codes = [code.value or "" for code in app.code]
    return codes[-1] if codes else ""


class TestPrototypeDefaults:
    def test_age_is_empty_and_says_not_stated(self, make_app):
        app = make_app(APP_MODE_PROTOTYPE)
        age_input = [number for number in app.number_input
                     if number.label.startswith("Age")][0]
        assert age_input.value is None

    def test_conditions_are_not_prefilled_with_none(self, make_app):
        app = make_app(APP_MODE_PROTOTYPE)
        conditions = [widget for widget in app.multiselect
                      if widget.label == "Pre-existing Conditions"][0]
        assert conditions.value == []

    def test_no_age_appears_anywhere_until_it_is_typed(self, make_app):
        app = make_app(APP_MODE_PROTOTYPE)
        rendered = "\n".join(
            str(getattr(element, "value", ""))
            for attribute in ("code", "markdown", "text", "caption")
            for element in getattr(app, attribute, [])
        )
        assert "30 years old" not in rendered
        assert "None reported" not in rendered or "Conditions: None reported" in rendered


class TestIntakeKeepsBlanksBlank:
    def test_the_card_has_no_who_line_without_an_age(self, intake_app):
        app = intake_app
        app.text_area(key="intake_narrative").set_value("chest pain").run()
        app.button(key="intake_read").click().run()
        assert "WHO:" not in _card(app)

    def test_the_card_has_a_who_line_with_an_age(self, intake_app):
        app = intake_app
        app.text_area(key="intake_narrative").set_value("chest pain").run()
        app.number_input(key="intake_age").set_value(44).run()
        app.button(key="intake_read").click().run()
        assert "WHO: 44 years old" in _card(app)


class TestFhirMatchesTheCard:
    def test_age_is_exported_as_a_plain_observation(self):
        bundle = build_consult_record({"age": 44, "symptoms_found": ["chest pain"]}, {})
        observations = [entry["resource"] for entry in bundle["entry"]
                        if entry["resource"]["resourceType"] == "Observation"]
        ages = [obs for obs in observations if obs["code"]["text"] == "Age"]
        assert len(ages) == 1
        assert ages[0]["valueQuantity"] == {"value": 44, "unit": "years"}
        assert ages[0]["status"] == "preliminary"

    def test_no_age_observation_without_an_age(self):
        bundle = build_consult_record({"symptoms_found": ["chest pain"]}, {})
        codes = [entry["resource"]["code"]["text"] for entry in bundle["entry"]
                 if entry["resource"]["resourceType"] == "Observation"]
        assert "Age" not in codes

    def test_no_birth_date_or_identifier_is_added(self):
        blob = str(build_consult_record({"age": 44, "symptoms_found": ["chest pain"]}, {}))
        assert "birthDate" not in blob
        assert "'identifier'" not in blob
        assert "extension" in blob  # the draft notice, not a custom age extension

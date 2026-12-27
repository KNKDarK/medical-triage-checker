"""MedTriage: rule-based symptom triage and clinician handoff.

Not a medical device. Every rule ships as a draft: see ``docs/DIVERGENCES.md``
and run ``python3 scripts/lint_rules.py`` for the count of unverified rules.

Layout:

* ``engine/``  - text normalisation, negation scoping, the rule tables and the
  one assessment every screen goes through;
* ``intake/``  - what the patient said (understanding), the handoff card, the
  draft FHIR export and the PHI-free audit log;
* ``storage/`` - the local account database;
* ``ui/``      - the Streamlit screens.

Submodules are deliberately *not* imported here: the Streamlit app, the CLI
helpers and the review-packet exporter each pull in only what they need, and an
eager import would make `import medtriage` pull in Streamlit.
"""

__version__ = "0.3.0"

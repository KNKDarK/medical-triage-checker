# Divergences and known gaps

This file records what the two front doors of the UI do **not** have in common,
what changed when the second scorer was deleted, and which gaps are deliberately
left for a follow-up branch. It is a safety document, not a feature list: if
something here is wrong, the tool can give worse advice than it appears to.

Two standing facts apply to everything below:

* **Every rule is unverified.** `source`, `reviewer` and `verified` are unset on
  all 69 rules (`python3 scripts/lint_rules.py`). Nothing here has been reviewed
  by a clinician, and no citation has been invented to make a rule look sourced.
* **The tier comes from the rule tables, never from the score.** `Assessment.score`
  is an ordinal UI indicator (0-100) that weights measured vitals, red flags, the
  tier itself and symptom duration. It is not a validated severity score and must
  not be read as a probability.

## 1. One engine, two front doors

Both the free-text box and the symptom checklist now produce the same canonical
entities and run through `build_assessment` (see `assessment.py`, `checklist.py`).
The checklist's private scorer (`assess_checklist_symptoms`) was deleted, so
there is no second threshold table to drift from `clinical_triage_router.py`.

### Behaviour that changed as a result

Escalations (safer, intended):

| Input | Retired scorer | Now | Why |
| --- | --- | --- | --- |
| "Seizure" selected | HOME CARE | URGENT | Seizure raised a critical red flag that the old scorer's `crit_symptoms` set never saw, because the label lived in the neurological group. |
| "Severe abdominal pain" | HOME CARE | URGENT | Same bug: the label was in the digestive group. |
| "Confusion" | HOME CARE | URGENT | Matches the altered-mental-status rule. |
| "Mild shortness of breath" | HOME CARE | URGENT | Matches the URGENT shortness-of-breath rule; the free-text door already did this. |
| Pain 4/10 in the chest | NEEDS DOCTOR | EMERGENCY | Any chest pain is EMERGENCY by rule; the doors now agree. |
| Cough / sore throat / rash / itching / nausea | HOME CARE | NON-URGENT | These match explicit NON-URGENT rules rather than the generic "mild" rule. |
| Any measured vital in a critical range | EMERGENCY (checklist only) | EMERGENCY (both doors) | The vital thresholds moved from the retired scorer into the risk engine as `risk.vital.*` rules. |

De-escalations (each one is a deliberate, recorded change):

| Input | Retired scorer | Now | Why |
| --- | --- | --- | --- |
| Pain 8-9/10 | EMERGENCY | URGENT | The 8/10 emergency cut-off existed only in the retired scorer. No triage rule fires EMERGENCY for pain alone, and "severe pain" in the free-text box has always routed URGENT. If 8+ pain should be EMERGENCY, that needs a rule — with a clinician's sign-off. |
| Fainting at age >= 60 | EMERGENCY | UNDETERMINED | Age-aware routing is deferred (see section 3). UNDETERMINED is not a reassuring tier, but it is not EMERGENCY either. |
| "Signs of infection (redness, warmth)" | NEEDS DOCTOR | UNDETERMINED | No rule in the tables matches a skin infection. Needs a rule, not a UI patch. |

Everything else kept its tier; `test_checklist_front_door.py` asserts that for
all 48 labels, and skips only the three de-escalations listed above.

## 2. Divergences that still exist between the doors

These are real and not fixed yet. They are the reason the two doors can disagree
even though they share an engine.

1. **Free-text vitals are not extracted.** Only the checklist turns typed numbers
   into `build_vitals`. "My temperature is 103" in the narrative is matched only
   if the wording happens to hit a text rule; the numeric vital rules cannot see
   it. Deferred: free-text vitals extraction feeding `build_vitals()`, plus a
   unitless-temperature prompt (103 in Celsius is not 103 in Fahrenheit).
2. **Pediatric ranges.** `VITAL_RANGES` and the `risk.vital.*` thresholds are
   adult values. A heart rate of 130 is critical in an adult and normal in an
   infant, so a paediatric patient can be over-triaged (never under-triaged by
   these checks). Deferred: age-specific vital ranges.
3. **Age, sex and onset do not influence routing.** Age is extracted and shown,
   but no rule uses it; onset is only a text field and a score term. Deferred:
   age/sex/onset-aware routing.
4. **Pre-existing conditions.** The checklist records them as `risk_factors`; the
   free-text extractor always returns an empty list. They are reported, never
   scored.
5. **Pain intensity.** Only the checklist has a 0-10 pain input. Free text has no
   pain scale at all.
6. **Third-party narratives.** `negation.py` has no ConText dimensions
   (`experiencer`, `temporality`, `certainty`). "My father is unresponsive" is
   handled, but the advice is still phrased for the person typing, and
   "no chest pain" in a *history* sentence is not distinguished from a denial
   today. Deferred to a follow-up branch; until then, the wording for a
   third-party emergency should say "the person you're describing".

## 3. Known gaps in the rules themselves

These are recorded in `cases.yaml` with `tags: [known-gap]` so a fix shows up as
a diff rather than a silent change.

| Case | Today | Gap |
| --- | --- | --- |
| Seizure | URGENT | The critical red flag fires, but the router's emergency keyword list has no seizure term, so it floors at URGENT. |
| Fainting | UNDETERMINED at any age | No rule matches fainting; the retired scorer's age >= 60 emergency rule is gone until age-aware routing exists. |
| Signs of infection | UNDETERMINED | No rule matches a skin or wound infection. |
| Generic "severe pain" / "acute pain" | URGENT | `risk.critical.022` ("Severe abdominal pain (AAA/perforation risk)") matches any severe/acute pain because the `abdominal` group is optional. The pattern is broader than its description; tightening it is a clinical-content change and needs review. |
| Vomiting or diarrhea alone | UNDETERMINED | Only the combination escalates (explicit `COMBINATION_PHRASES` entry), so "cannot keep fluids down" is not lost. |
| Wording of routes | — | Routing escalates EMERGENCY by keyword list *and* by EMERGENCY-criteria match. Routing by the `tier` field of every rule is the obvious next step, but it needs the pattern above fixed first. |

## 4. What the UI does with all of this

* The computed tier is shown together with emergency call actions.
* Every result carries the persistent banner
  "Not a medical device - clinical rules are unreviewed - not medical advice"
  plus the `ruleset_version` hash, and every export repeats both.
* UNDETERMINED is presented as "not a clean bill of health", never as self-care.
* Unmeasured vitals are listed as missing data; they are never scored as normal.
* "Here's what I understood" is rendered **before** the tier and is editable, so a
  patient can add a symptom the phrase list missed (or delete one it invented)
  and see the tier change. Corrections are re-matched by the same rules, so a
  corrected phrase no rule knows about lands in UNDETERMINED - visibly - rather
  than being silently accepted.
* Return precautions are generated per tier with explicit time bounds ("12
  hours", "3 days", "7 days", "now"), and the emergency-override list inside them
  is derived from the red-flag tables (`precautions.emergency_phrases()`), so it
  cannot fall behind the rules.
* The clinician handoff card (`handoff.build_handoff`) is plain text, available to
  guests too, and repeats the ruleset hash and the disclaimer. It lists what was
  measured *and* what was not, because "not measured" is the thing a clinician
  most needs to notice.

**Correction loop, remaining divergence:** corrections edit `symptoms_found` and
`negated_symptoms` as free text, so they are matched by the same phrase list that
limited the extractor in the first place. A patient who writes "heart feels
funny" gets no rule match; the card and the tier both say UNDETERMINED, which is
honest but not helpful. Extending the vocabulary is a clinical-content change and
is out of scope for this phase.

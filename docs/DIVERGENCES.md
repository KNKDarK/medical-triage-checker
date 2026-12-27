# Divergences and known gaps

This file records what the two front doors of the UI do **not** have in common,
what changed when the second scorer was deleted, and which gaps are deliberately
left for a follow-up branch. It is a safety document, not a feature list: if
something here is wrong, the tool can give worse advice than it appears to.

Two standing facts apply to everything below:

* **Every rule is unverified.** `source`, `reviewer` and `verified` are unset on
  all 72 rules (`python3 scripts/lint_rules.py`). Nothing here has been reviewed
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
| Seizure selected | HOME CARE | EMERGENCY | Seizure raised a critical red flag that the old scorer's `crit_symptoms` set never saw, because the label lived in the neurological group. |
| Severe abdominal pain | HOME CARE | EMERGENCY | Same bug: the label was in the digestive group. |
| Confusion | HOME CARE | URGENT | Matches `risk.concerning.*` altered-mental-status rules. |
| "Mild shortness of breath" | HOME CARE | URGENT | Matches the URGENT shortness-of-breath rule; the free-text door already did this. |
| Pain 4/10 in the chest | NEEDS DOCTOR | EMERGENCY | Any chest pain is EMERGENCY by rule; the doors now agree. |
| Cough / sore throat / rash / itching / nausea | HOME CARE | NON-URGENT | These match explicit NON-URGENT rules rather than the generic "mild" rule. |
| Any measured vital in a critical range | EMERGENCY (checklist only) | EMERGENCY (both doors) | The vital thresholds moved from the retired scorer into the risk engine as `risk.vital.*` rules. |

De-escalations (each one is a deliberate, recorded change):

| Input | Retired scorer | Now | Why |
| --- | --- | --- | --- |
| Pain 8-9/10 | EMERGENCY | URGENT | **Intentional, awaiting clinician review.** The 8/10 cut-off existed only in the retired scorer. No triage rule fires EMERGENCY for pain alone, and severe pain in the free-text box has always routed URGENT. Pinned by `test_pain_policy_is_unchanged_and_intentional`. If 8+ pain should be EMERGENCY, that needs a rule and a clinician's sign-off - not a silent UI threshold. |

Everything else kept its tier; `test_checklist_front_door.py` asserts that for
all 48 labels, and runs with **no exemptions and no skips**.

### Restored in commit 4

Two labels were de-escalations in commit 2 because nothing in the rule tables
matched them. Both are explicit rules again, so the rule table is still the only
place a tier comes from - no second keyword list was reintroduced:

| Input | Retired scorer | After commit 2 | Now | Rule |
| --- | --- | --- | --- | --- |
| Fainting, age 30 | NEEDS DOCTOR | UNDETERMINED | NON-URGENT | `triage.non_urgent.fainting` |
| Fainting, age >= 60 | EMERGENCY | UNDETERMINED | EMERGENCY | `risk.fainting.elderly` (age-conditioned) |
| Signs of infection (redness, warmth) | NEEDS DOCTOR | UNDETERMINED | URGENT | `triage.urgent.skin_infection` |
| Seizure | HOME CARE | URGENT | EMERGENCY | routes on the tier of `risk.concerning.*` |

Why the infection rule is URGENT and not NON-URGENT: the retired scorer called it
NEEDS DOCTOR, which sat between "see someone today" and "book this week". Fainting
is the case where waiting days is clearly safe (an ECG at a routine appointment);
untreated cellulitis is the case where it is not, because a spreading skin
infection can become systemic within a day or two. Both are unverified guesses
until a clinician reviews them; each rule carries its own `patient_message`
telling the patient what to watch for in the meantime.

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
   infant, so a paediatric patient can be over-triaged - and, in the other
   direction, a rate that is abnormal for a child can sit inside the adult range
   and not be flagged at all. Commit 4 does not fix the ranges; it makes the gap
   **visible**: when the age is under 18 and any vital was measured, both the
   "what I understood" step and the clinician handoff card carry
   `understanding.PEDIATRIC_VITALS_WARNING` (adult ranges only, ask a clinician to
   interpret). Deferred: age-specific vital ranges.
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

Closed in commit 4 (recorded here because each was a recorded gap, and a fix is a
diff, not a silent change):

| Case | Was | Now | How |
| --- | --- | --- | --- |
| Seizure | URGENT | EMERGENCY | Routing reads `rule.tier`; the duplicate `emergency_keywords` list is gone. |
| Fainting | UNDETERMINED at any age | NON-URGENT, EMERGENCY from 60 | `triage.non_urgent.fainting` + the age-conditioned `risk.fainting.elderly`. |
| Signs of infection | UNDETERMINED | URGENT | `triage.urgent.skin_infection`. |
| Generic severe pain | EMERGENCY through a mis-scoped rule | UNDETERMINED | `risk.critical.022` now requires an abdominal term, so it means what its description says. Pinned by a near-miss test ("severe knee pain" raises no AAA flag). |
| Routing wording | Two sources of truth | One | EMERGENCY comes from the flag's rule tier, then from the EMERGENCY criteria, then URGENT. |

Still open:

| Case | Today | Gap |
| --- | --- | --- |
| Severe pain outside the abdomen | UNDETERMINED | Tightening `risk.critical.022` removed an accidental safety net: "severe knee pain" now matches nothing, because `triage.urgent.severe_pain` only matches the literal phrases "severe pain" / "acute pain" / "sudden severe". UNDETERMINED is not reassurance, but severe non-abdominal pain should reach URGENT. Needs a reviewed concept for "severe pain, site not covered by the rules", not a wider regex. |
| Vomiting or diarrhea alone | UNDETERMINED | Only the combination escalates (explicit `COMBINATION_PHRASES` entry), so "cannot keep fluids down" is not lost. |
| Altered mental status tier | EMERGENCY | `risk.concerning.006` was promoted from URGENT to EMERGENCY so that routing kept the tier the retired keyword list had been giving it. Unreviewed clinical content (section 5). |
| Hand-written risk dicts | Tier derived from the flag text | A caller that supplies `red_flags_present` without `red_flag_tiers` (the JSON box, an older export) has its tiers recovered by matching the flag wording against the rule patterns; unmatched wording is treated as URGENT. A fallback, not a contract - `red_flag_tiers` is the field to supply. |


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
  most needs to notice. It is rendered with `st.code` (Streamlit escapes the
  content) and downloaded as `.txt`; nothing on that path uses
  `unsafe_allow_html`, so patient text can never become markup.
* **The original words survive every correction.** `raw_narrative` is set once by
  the front door (the typed text, or the checklist selections) and is never
  rewritten. Corrections change `symptoms_found` / `negated_symptoms` /
  `timeline_onset`, which is what the rules score; `raw_narrative` is never
  matched against a rule, so deleting "not breathing" really does stop it firing.
  The handoff card shows both: "ORIGINAL WORDS (as given, before any correction)"
  and, when the patient edited the extraction, "(I edited the findings below
  after reading them back.)" - an edit is reported as an edit, never presented as
  what the patient said.

**Correction loop, remaining divergence:** corrections edit `symptoms_found` and
`negated_symptoms` as free text, so they are matched by the same phrase list that
limited the extractor in the first place. A patient who writes "heart feels
funny" gets no rule match; the card and the tier both say UNDETERMINED, which is
honest but not helpful. Extending the vocabulary is a clinical-content change and
is out of scope for this phase.

## 5. Awaiting clinician review

Nothing here has been signed off. These are the specific items where a reviewer's
decision would change behaviour, most consequential first:

1. **`triage.urgent.skin_infection`** - is "signs of infection (redness, warmth)"
   URGENT (today) or NON-URGENT? Chosen URGENT conservatively (section 1).
2. **`triage.non_urgent.fainting`** and **`risk.fainting.elderly`** - is a first
   syncope NON-URGENT under 60 and EMERGENCY from 60, or should the cut-off differ?
3. **`risk.concerning.006` promoted to EMERGENCY** - "altered mental status" now
   escalates like a critical flag. Promoted to preserve prior behaviour, not on
   evidence.
4. **Pain 8-9/10 stays URGENT** (section 1) - the one deliberate de-escalation from
   the retired scorer that was *not* reverted.
5. **`risk.critical.022` narrowed to abdominal pain** (section 3) - confirm the
   description matches the intent, and decide whether severe non-abdominal pain
   needs its own URGENT rule.
6. **All 72 rules** carry `source: null`, `reviewer: null`, `verified: false`. None
   may be described as evidence-based until a named reviewer fills those in from
   real citations.

## 6. Negation scoping: mutation-testing findings

`negation.py` is the module where a wrong answer changes a denial into a symptom
(or the reverse), so it gets targeted mutation testing (`mutmut run`, configured
in `pyproject.toml`). It is a manual check, not a CI gate.

What the run actually covers: mutmut 3.10 produces **48 mutants, all inside the
three functions** (`_scope_window`, `is_negated`, `search_unnegated`). The module
level regex vocabularies - which cues exist, which characters end a clause, the
window size - are **not** mutated, so mutation score says nothing about them.
That is why `test_negation.py` pins each cue, each boundary and the window
arithmetic directly with parametrized cases and two Hypothesis properties.

Results: 41/48 killed before `test_negation.py` existed, 47/48 after. What the
seven survivors turned out to be:

| Survivor | Classification | Outcome |
| --- | --- | --- |
| `is_negated` early return `False` -> `True` for empty text | Real test gap | Empty text must not be "denied": test added. |
| `is_negated` postfix window `end + 25` -> `end + 26` | **Equivalent** | See below; no test added. |
| `search_unnegated` default `flags=0` -> `1` | Real test gap | Default is plain `re` (case-sensitive) semantics: test added. |
| `search_unnegated` string-pattern branch forced on (`... or True`) | Real test gap | Passing `flags` with an already-compiled pattern must be a no-op, not a `ValueError`: test added. |
| `search_unnegated` drops `flags` when compiling | Real test gap | Same test kills both; plus an explicit flag-honoured test. |
| `search_unnegated` passes `end=None` to `is_negated` (x2) | Real test gap | Postfix denials ("chest pain is absent") through `search_unnegated` were untested: tests added. |

The one equivalent mutant, in detail: the postfix denial window is `end + 25`.
The denial match needs at most `\s*` + `(is|was|are|were) ` + `absent` - the
longest realistic tail, `"   are   absent"`, is 15 characters, and the shortest
("absent") is 6. Reaching 26 characters therefore needs at least 19 characters of
pure whitespace padding, i.e. input no person writes. No test was added and no
pragma was used; the constant stays at 25.

### Finding A (fixed): a dash did not end a denial's scope

`_CLAUSE_BOUNDARY` listed punctuation and adversative conjunctions but not
dashes, and typed narratives use dashes as sentence breaks constantly. The
result was a **de-escalation**:

```
"no fever - now he is confused"   before: UNDETERMINED, no flags
                                  after:  URGENT, "Confusion/altered consciousness"
```

A space-delimited `-`, `–` (en dash) or `—` (em dash) now ends the scope. The rule
requires whitespace on both sides, so "follow-up" and "short-of-breath" stay
whole words, and it can only ever *narrow* a denial's reach - the safe direction.
Covered by `test_negation.py::test_boundary_ends_the_negation_scope`, the
`test_dash_separated_emergency_is_not_swallowed_by_an_earlier_denial` integration
test and a Hypothesis property. This is the only production change the exercise
made.

### Finding B (partly fixed, one variant open): bare "not" denies the clause

```
"I could not sleep because of chest pain"   -> chest pain NEGATED, EMERGENCY -> UNDETERMINED
"he did not rest and has chest pain"        -> chest pain NEGATED
```

The cue list contains a bare "not", so it also matches when the "not" belongs to
a *verb* ("could not sleep") rather than to a finding ("no chest pain"). This is
a de-escalation, so it matters more than Finding A. It is **not** patched here:

* Telling "not <verb>" from "not <finding>" needs part-of-speech knowledge; a
  regex cannot do it without guessing.
* The cheap fix - treating causal connectors ("because", "since", "due to") as
  clause breaks - would flip real denials into symptoms ("no fever because I
  took paracetamol" would assert fever). That trades a rare de-escalation for a
  common false escalation, which is a clinical-content decision, not a cleanup.
* The existing contract already says the module errs towards *reporting* the
  symptom; the "can't"/"cannot" exclusion covers the phrasing that matters most
  for breathing, and the absent-normal-function table is matched with negation
  disabled entirely, so "not breathing" still escalates.

**Fixed for the functional-impact case.** A functional-impact verb
("can't / couldn't / didn't / unable to" + "sleep / eat / drink / walk / work /
breathe / lie flat / stand / sit / move") followed by a causal connector
("because of", "because", "due to", "from") now ends the denial, so
`"I could not sleep because of chest pain"` reports the chest pain and routes
EMERGENCY. The escape hatch is deliberately narrow - the cue has to belong to one
of those verbs *and* a connector has to follow it in the same clause - so real
denials survive: `"no chest pain because of the fall"`,
`"no fever because I took paracetamol"` and `"couldn't sleep, no chest pain"` all
stay denied (negative controls in `test_negation.py`).

**Still open:** the general case, `"he did not rest and has chest pain"`, where
the "not" belongs to a verb but the connector is not causal. It stays a strict
`xfail` in `test_negation.py`, so fixing it fails the suite until the marker and
this section are removed. Recommended fix: a reviewed list of ability/cognition
verbs whose clause is treated as asserted, or a proper finding-level negation
scope.


## 7. Free-text vitals and ConText: implemented, not clinically verified

Both features are in the tree and covered by tests, and neither is evidence.
Every rule behind them still carries `source: null`, `reviewer: null`,
`verified: false`; no threshold, cue list or wording template in this section has
been read by a clinician.

**What is implemented.**

* Free-text vitals: `"bp is 180 over 110"`, `"pulse is 45"`, `"o2 sat 88"`,
  `"temp 39"`, `"fever 102"`, `"39.4 C"` are parsed in
  `medical_entity_extractor.py` and fed through the *existing* `build_vitals()` /
  `validate_vitals()`, so free text gets the same plausibility checks as the
  checklist - there is no second copy of the thresholds.
* A **unitless temperature is never guessed**. `"temp 39"` comes back in
  `VitalsRead.unknown_temperature` with a warning, so it cannot be scored as
  39 °C (hypothermia) or as 39 °F; the UI asks for °C or °F instead.
* An implausible free-text value does not crash and is not dropped: it becomes a
  warning in "Here's what I understood" and in the handoff
  (`"Heart rate 400 bpm is outside the range this form can check. Double-check the
  number and the unit. It has not been added to the card."`). The same now holds
  for a bare systolic reading with no diastolic - `"bp 400"` and `"bp 20"` used to
  be invisible, because only the `120/80` shape was matched. The warning is one
  sentence with a human label and unit; it no longer reproduces the engine's
  exception text (which named the field `heart_rate` and repeated the advice).
* The **absence phrases** (`"not breathing"`, `"no pulse"`, `"not responding"`,
  `"bleeding won't stop"`) are quoted verbatim on the handoff card under
  `In the patient's own words (verbatim, not interpreted)`, because the phrase
  list extracts nothing from them and the card otherwise read
  `Findings: none recorded`. Quoting is not a diagnosis: the absence rules still
  decide the tier, the symptom lists are untouched, and the words are only shown.
* **Extreme-reading check (intake only).** A typed reading outside a loose range
  (`< 95 °F` or `>= 104 °F`, `< 45` or `> 140` bpm, `SpO2 < 90%`, systolic
  `< 90` or `> 180 mmHg`) gets a neutral "double-check the device, the number and
  the unit" warning plus the static reminder to call 112/108 if the number really
  is what was entered, labelled `This is a typing check, not a diagnosis.` It sets
  no tier and is not in `rules.py`; intake mode shows no tier at all, so without
  it a typed SpO2 of 60 sat there with no comment. The bands are unverified by a
  clinician and are a plausibility screen, not clinical thresholds.
* The paediatric guardrail survives both doors: for `age < 18` the adult-range
  warning is raised whether the numbers came from the checklist or from prose.
* ConText in `negation.py`: `experiencer` (`patient` / `other`), `temporality`
  (`current` / `historical`), `certainty` (`affirmed` / `hypothetical`),
  clause-bounded, with recent time beating distant history and the
  absent-normal-function table matched with context and negation ignored.
* Tags are shown to the patient, and a "Treat past or hypothetical mentions as
  happening right now" checkbox lets them overturn a wrong tag before scoring.

**Open, and deliberately not guessed.**

1. **Paediatric vital ranges.** `age < 18` only *warns* that adult ranges are
   applied. Real thresholds vary by age band (neonate, infant, toddler, school
   age): a 3-year-old with HR 130 is normal and an adult range calls it
   tachycardic. Age-banded tables need a named source and a reviewer.
2. **Age, sex and onset routing.** Nothing in the rules routes on age except the
   fainting rule, and nothing routes on sex or onset at all. `temporality =
   "historical"` is recorded and shown, but it never changes a score; the
   clinician, not the engine, decides what the history means.
3. **Cue vocabularies.** `_OTHER_PERSON`, `_HISTORICAL_LEADING`,
   `_HISTORICAL_TIME`, `_RECENT` and `_HYPOTHETICAL` are hand-written English
   lists. They miss dialect, idiom and non-English input, and nobody has reviewed
   the terms for fairness.
4. **Documented blind spots.**
   * `"stroke"`, `"heart attack"` and `"dizzy"` are not symptom keywords, so
     `"past stroke"` and `"history of heart attack 5 years ago"` produce no
     finding at all - free text can only reason about the 52 phrases the
     extractor knows. Both phrasings currently stay below EMERGENCY only because
     `"heart attack"` and `"stroke"` are matched by separate red-flag patterns
     for the *acute* wording.
   * A bare `he`/`she`/`they` counts as another person only when an earlier
     clause introduced someone; `"she has chest pain"` as the first clause is read
     as the patient. The tier is unaffected; only the wording is wrong.
   * A bare `"past"` is not a history cue, because `"for the past 2 hours"` is an
     active complaint. Only `"history of"`, `"previous(ly)"` and time expressions
     mark history, so `"past chest pain"` is (safely) read as current.
   * `"could not sleep because of chest pain"` is still negated (§6 Finding B).
   * Free-text vitals are read one mention per measurement: a narrative that
     mentions a temperature twice uses the first.
5. **The flag list itself.** `pain 8-9/10 -> URGENT` remains the one deliberate
   de-escalation recorded in section 5, and it now also applies to free text.

### Third run: the ConText layer (181 mutants)

`negation.py` grew from three functions to seven (`_scope_window`,
`_scope_window_after`, `context`, `document_experiencer`, `_other_person_in`,
`is_negated`, `search_asserted`), and the functional-impact exception added one
more branch. mutmut produces **181 mutants**; the run kills **169** and leaves
**12**, every one of them equivalent:

| Survivor(s) | Why it is equivalent |
| --- | --- |
| `is_negated` postfix window `end + 25` -> `26` | The longest realistic tail is `" are absent"`; reaching 26 needs 19 characters of whitespace padding. Known from the first run. |
| `_scope_window_after` forward window `60` -> `61` | Same argument: a clause boundary or the end of the text always arrives first. |
| `is_negated` `cue = None` -> `""` | Both are falsy; the branch below is `if cue:`. |
| `_other_person_in` `if not clause: return False` -> `True` | Unreachable: `context()` always builds the probe as `before + " " + phrase`, so it is never empty. |
| `_other_person_in` `earlier_text or ""` -> `"XXXX"` | A placeholder with no cue in it. |
| `context` forward window from `start` instead of `end` | Only differs if a time or certainty cue sits *inside* the matched phrase, and no symptom or red-flag pattern contains one. |
| `context` joins before/after with `"XX XX"` | Only breaks a cue that straddles the finding itself. |
| `context` probe placeholder `""` -> `"XXXX"` when `end` is missing | Neither carries a cue. |
| `search_asserted` default `flags=0` -> `1` | `1` is `re.TEMPLATE`, not `re.IGNORECASE`; no matching difference for any pattern here. |
| `search_asserted` drops `end` from its `context()` call (x3) | Every other-person cue used in the repo sits *before* the finding (`"his lips"`, `"in my mother"`), so the phrase itself never decides the tag. |

Four real gaps this run exposed, each now pinned:

* `Context.to_dict()` and the default `Context()` were untested, so mutants
  survived on the object whose output reaches the UI and the handoff.
* A finding in the **first** word position lost its time expression
  (`"seizure as a child"`): nothing asserted that a cue after the first word
  counts.
* `context()` / `search_asserted()` with a like-for-like second mention: a
  historical first match must not stop the scan (`continue` vs `break`).
* `"his chest pain"` - the possessive *inside* the matched phrase - was untested,
  so a mutant that dropped the phrase from the experiencer probe survived.

## 8. Deployment modes: who is allowed to speak

`config.py` reads `APP_MODE` at call time. The default is `prototype_triage`, so
every existing test and demo keeps its behaviour.

| Mode | Sees | Does not see |
| --- | --- | --- |
| `prototype_triage` (default) | everything: both front doors, tier, score, audit tabs | - |
| `intake` | emergency notice, "Here's what I understood", clinician handoff card | any care tier, score, "safe to wait" phrasing |
| `shadow_triage` | the same as `intake`, labelled shadow | the tier as advice |

The point of the seam is that an **unreviewed rule table must not tell a patient
how urgent they are**. All 72 rules carry `verified: false`; until a clinician
signs them off, the tier is a prototype artefact, not advice. `intake` and
`shadow_triage` still run the engine (the handoff card needs the missing-data
list) but render no tier - pinned by an AppTest that fails if any of
`EMERGENCY`, `URGENT`, `NON-URGENT`, `HOME-CARE`, `UNDETERMINED`, `Care tier`,
`Severity Score` or `safe to wait` appears in intake mode.

An unrecognised `APP_MODE` raises instead of falling back: a typo must not
silently put tiers in front of patients.

### 8.1 The FHIR export is a draft and says so

`fhir_export.py` builds a Bundle shaped like an NRCeS ABDM `OPConsultRecord`
(Composition + Patient placeholder + Observations + Conditions). It is **not**
ABDM-certified, not NRCeS-validated, and not clinically reviewed. Every resource
carries `meta.tag` = `draft`, the Bundle carries the notice in an `extension`, and
no SNOMED/LOINC coding is invented - CodeableConcepts are text-only, because a
made-up code is worse than an absent one. Open: real code mapping, a certified
validator run, and an ABDM sandbox submission, all of which are review tasks.

No PHI is exported by construction: the Patient resource has no name, identifier,
telecom, address or birth date, the raw narrative is never copied in, and a chief
complaint is only exported when the extractor produced a short phrase
(<= 60 characters) rather than a paragraph of narration.

### 8.2 The audit log cannot hold patient data

`audit_log.py` writes exactly `{event, mode, ruleset_version, rule_ids,
timestamp_utc}`. Forbidden keys (narrative, name, email, phone, address, MRN,
message, notes, ...) are **refused** by `build_record` and **stripped** by
`redact`, unknown keys are refused because the schema is closed, and any string
value that contains an email or phone number is replaced with `[redacted]` on the
way out. There is no parameter for free text, on purpose.

## 9. The review packet is how "verified" stops being false

`scripts/export_review_packet.py` writes `review_packet/`: one row per rule
(`rules_review.csv`), every case with the answers blank (`cases_blind_review.csv`),
the engine's current answers in a **separate** file with the ruleset version
(`cases_engine_reference.csv`), the open questions from this document
(`open_questions.csv`), and a one-page `REVIEWER_GUIDE.md`.

The split is deliberate. A reviewer who sees the engine's answer first reviews the
engine; a reviewer who answers first reviews the *case*. The packet therefore
keeps them in different files, and `test_review_packet.py` fails if the blind
sheet ever gains a tier column.

Two rules stay absolute:

1. A row is only `verified` once `source_citation` **and**
   `reviewer_name_reg_no` are filled in from something the reviewer could check.
   `scripts/lint_rules.py` enforces the same invariant on the rule tables.
2. The packet is regenerated, not edited: run the script after any rule change.
   `review_packet/*.xlsx` is ignored because it is a binary copy of the CSVs; the
   CSVs and the guide are committed so a reviewer can read them from the repo.


## 10. Vocabulary gaps the audit measured (recorded, not patched)

A read-only audit on 2026-12-27 ran realistic patient phrasings through the
extractor. Seventeen of twenty produced **no findings at all**, which the card
reports as `Findings: none recorded` - a true statement about the phrase list and
a false one about the patient. Each is now a case in `tests/cases.yaml`
(tag `vocabulary-gap`, tag `clinician-review`), so the behaviour is frozen and
visible rather than accidental.

The ones that matter most:

| Phrase | Today | What a reviewer needs to decide |
| --- | --- | --- |
| `"tooth pain"`, `"my tooth hurts"` | no findings, `UNDETERMINED` | Is dental pain in scope? |
| `"my leg is bleeding"`, `"my finger is bleeding"`, `"bleeding from my finger"` | no findings, `UNDETERMINED` | Only qualified/critical bleeding is in the table; unqualified `bleeding` matches nothing |
| `"having a heart attack"` | `EMERGENCY` via a red flag, **no** symptom extracted | Add the synonym, or accept tier-without-findings? |
| `"ear ache since morning"` | `aches` (`NON-URGENT`) | Loses the site: needs a site-bearing finding, not the generic ache |
| `"burning when I pee"` | `burn` | Dysuria framing lost |
| `"chest pian"`, `"shortnes of breath"` | no findings | Typo tolerance: fuzzy match, or a "did you mean?" prompt? |
| `"sir dard"`, `"pet mein dard"`, `"bukhar"` (Hinglish) | no findings | A whole language gets zero coverage - including the cue lists (negation, experiencer, temporality) |

**Why nothing was added.** A synonym is clinical content. It ships
`verified: false`, `source: null`, `reviewer: null`, and it moves
`ruleset_version`; none of that is allowed to happen quietly inside an
infrastructure fix. `ruleset_version` is
`6f9847a3b93006688118c510479bac8fde036efb42a93733c84bde47418147bd` before and
after this work, and no rule, pattern or keyword table was touched.

**Extreme numeric readings (QA-22)** are recorded the same way: `temp 90 °F` and
`SBP 80 mmHg` score `UNDETERMINED` in the engine, because no rule escalates on a
single extreme number. Intake now adds a neutral *input-sanity* warning (see
section 7) which is not a tier and does not claim to be one. Whether a
hypothermic temperature or a systolic of 80 should raise the tier is a clinical
decision, and it needs a source.

**The intake screen's own gaps** are handled outside the rules: an unmatched
phrasing gets the explicit "no specific symptom keywords were recognised" notice,
the patient's own words stay verbatim on the card, and absence phrases
(`"not breathing"`, `"no pulse"`, …) are quoted rather than silently dropped.

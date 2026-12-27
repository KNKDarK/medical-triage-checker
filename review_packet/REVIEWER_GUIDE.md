# Clinician review packet

Thank you for reviewing this. You do **not** need to read code, run anything, or
know what a "ruleset hash" is. Everything you need is in this folder.

**Time needed: 30–45 minutes.** Two passes, and you can stop between them.

## Please know this first

Every rule in this packet is a **draft**. Nothing here has been reviewed by a
clinician, and nothing here is evidence-based yet: all 72 rules carry
`verified: false` with no citation. The tool says so on every screen. Your job is
to decide which of these rules you are willing to sign your name and registration
number against — not to make the tool look finished.

This packet contains **no patient data**. The cases are synthetic test sentences
written for this review.

## Pass 1 — the rules (about 25 minutes)

Open `rules_review.csv`.

| Column | What to do |
| --- | --- |
| `rule_id`, `table`, `tier` | Read only. The id is stable; the tier is what the tool does today. |
| `description` | The plain-language rule. |
| `example_patterns` | The actual text patterns. These are what the tool matches, so judge them literally. |
| `exclusions` | Things that must already be excluded before this rule applies (often blank). |
| `verified` | `no` for every row. |
| `clinician_verdict` | **Your call.** Use `agree`, `agree-with-change`, `disagree` or `unsure`. |
| `proposed_tier` | If you would change the tier, write the tier you want. Otherwise leave blank. |
| `source_citation` | Only if you are citing something real you can point to. A guideline name and year is enough. **Do not** fill this in from memory if you cannot check it. |
| `reviewer_notes` | Anything the next reviewer or a developer should know, in your words. |
| `reviewer_name_reg_no` | Your name and registration number, once per row you are signing off. |

Three things worth your attention:

1. **Denials.** "not breathing" and "no pulse" are matched with negation switched
   off, because the denial *is* the emergency. Everywhere else a denial lowers
   the tier.
2. **A third party.** "my mother has chest pain" is scored exactly like the
   patient's own chest pain; only the wording changes. Say if you disagree.
3. **Thresholds.** Vital-sign cut-offs are adult values only. Children are
   flagged as "adult ranges" and not adjusted (see `open_questions.csv`).

## Pass 2 — the cases (about 15 minutes)

Open `cases_blind_review.csv`. For each case you get the input (the narrative,
and any age, sex or vitals) and two empty columns:

* `clinician_expected_tier` — EMERGENCY, URGENT, NON-URGENT, HOME-CARE, or
  "not enough information".
* `clinician_red_flags` — the concerns you would want a colleague to know about.

Fill those in **before** opening `cases_engine_reference.csv`, which holds what
the engine currently answers for the same 55 cases. Then compare. Every
disagreement is useful: it is either a rule to change or a case to add.

The reference sheet also carries the `ruleset_version` (6f9847a3b9300668…), which
identifies exactly which rule tables produced those answers. If the rules change,
the version changes with them.

## Pass 3 — the open questions (about 5 minutes)

Open `open_questions.csv`. Six decisions are waiting on a clinician, and each row
points at the section of `docs/DIVERGENCES.md` where the question is written up. A
one-line answer is enough to unblock them.

## When you are done

Send the filled-in sheets back. Every rule you mark `agree` gets a citation and
your name against it in the repository; nothing is marked `verified` without
both. Rules you mark `disagree` or `unsure` keep the tool's current behaviour
until a developer changes them — the tool never claims more certainty than the
review supports.

## What this tool is not

Not a medical device, not a diagnosis, and not a triage authority. It is a
structured symptom record with a conservative rule-of-thumb tier attached, and
every screen says so.

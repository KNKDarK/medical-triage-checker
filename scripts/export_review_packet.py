#!/usr/bin/env python3
"""
Export the clinician-review packet.

This script exists so a clinician can review the rules **without touching code**
and without being anchored by what the engine currently answers:

* ``rules_review.csv`` - one row per rule, with the verdict columns left blank.
  Every rule is ``verified: false`` today; the sheet is how that changes.
* ``cases_blind_review.csv`` - every case from ``cases.yaml`` with the *expected*
  tier and red flags blank, so the reviewer writes their own answer first.
* ``cases_engine_reference.csv`` - the engine's current answer for the same
  cases, in a **separate file**, plus the ruleset version it came from. Kept
  apart on purpose: these are the answers the reviewer must not see first.
* ``open_questions.csv`` - the questions ``DIVERGENCES.md`` already records, so
  they are asked once, with a pointer to the section.
* ``REVIEWER_GUIDE.md`` - one page of plain-language instructions.

Writes CSV + Markdown with the standard library. If ``openpyxl`` is installed it
also writes ``review_packet.xlsx`` (one workbook, one tab per sheet); the CSV
files are always written, so the packet works with no third-party package.

Usage::

    python3 scripts/export_review_packet.py [--out review_packet]

Nothing here contacts a network, and no patient data is involved: the cases are
synthetic test narratives and the rules are patterns.
"""

import argparse
import csv
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ROOT = os.path.join(REPO_ROOT, "src")
if SRC_ROOT not in sys.path:
    sys.path.insert(0, SRC_ROOT)

from medtriage.engine.assessment import assess_narrative, build_assessment  # noqa: E402
from medtriage.engine.checklist import entities_from_checklist, vitals_from_checklist  # noqa: E402
from medtriage.engine.rules import all_rules, ruleset_version  # noqa: E402

DEFAULT_OUT = os.path.join(REPO_ROOT, "review_packet")
CASES_PATH = os.path.join(REPO_ROOT, "tests", "cases.yaml")
DIVERGENCES_PATH = os.path.join(REPO_ROOT, "docs", "DIVERGENCES.md")

#: Columns a reviewer fills in. They are blank in every export: a pre-filled
#: verdict is not a review.
VERDICT_COLUMNS = (
    "source_citation",
    "clinician_verdict",
    "proposed_tier",
    "reviewer_notes",
    "reviewer_name_reg_no",
)

RULE_HEADERS: Tuple[str, ...] = (
    "rule_id",
    "table",
    "tier",
    "description",
    "example_patterns",
    "exclusions",
    "verified",
) + VERDICT_COLUMNS

BLIND_HEADERS: Tuple[str, ...] = (
    "case_name",
    "kind",
    "narrative",
    "age",
    "sex",
    "temperature_f",
    "heart_rate",
    "spo2",
    "systolic_bp",
    "other_input",
    "clinician_expected_tier",
    "clinician_red_flags",
)

REFERENCE_HEADERS: Tuple[str, ...] = (
    "case_name",
    "kind",
    "engine_tier",
    "engine_score",
    "red_flags",
    "ruleset_version",
    "reasons",
    "missing_data",
)

OPEN_QUESTION_HEADERS: Tuple[str, ...] = (
    "id",
    "question",
    "where_it_is_recorded",
    "why_it_matters",
)

#: The open questions the packet must carry. Each one is checked against
#: DIVERGENCES.md, so the packet cannot drift from the written record.
OPEN_QUESTIONS: Tuple[Tuple[str, str, str, str], ...] = (
    (
        "skin_infection",
        "Does a skin infection need its own tier, and at what wording "
        "(cellulitis, spreading redness, hot swollen area)?",
        "docs/DIVERGENCES.md section 3",
        "It is currently folded into the generic infection wording, so spreading "
        "cellulitis may not escalate.",
    ),
    (
        "fainting_age_cutoff",
        "Is 60 the right age cut-off for fainting (risk.fainting.elderly), and "
        "should younger fainting be URGENT rather than unscored?",
        "docs/DIVERGENCES.md sections 3 and 5",
        "The rule was set to preserve prior behaviour, not on evidence.",
    ),
    (
        "risk.concerning.006",
        "Should 'altered mental status' stay EMERGENCY rather than merely "
        "concerning?",
        "docs/DIVERGENCES.md section 5",
        "It was promoted to keep the retired scorer's behaviour; the promotion "
        "itself has not been reviewed.",
    ),
    (
        "pain_8_9_urgent",
        "Is severe pain (8-9/10) URGENT and never EMERGENCY on its own?",
        "docs/DIVERGENCES.md section 5",
        "It is the one deliberate de-escalation carried over from the retired "
        "scorer.",
    ),
    (
        "severe_knee_pain",
        "After narrowing risk.critical.022 to abdominal pain, should severe "
        "non-abdominal pain get its own rule? 'Severe knee pain' currently ends "
        "UNDETERMINED.",
        "docs/DIVERGENCES.md sections 3 and 5",
        "UNDETERMINED is not reassurance, but a plausible injury falling through "
        "every rule is a coverage gap.",
    ),
    (
        "paediatric_vitals_source",
        "Which paediatric vital-sign ranges should replace the adult-only "
        "thresholds, and by which age bands?",
        "docs/DIVERGENCES.md section 7",
        "age < 18 only warns today: an adult range can flag a normal child and "
        "miss an abnormal one.",
    ),
)


# ---------------------------------------------------------------------------
# Rules sheet
# ---------------------------------------------------------------------------
def _table_of(rule_id: str) -> str:
    """Return the table a rule id belongs to, for grouping in the sheet."""
    parts = rule_id.split(".")
    if len(parts) >= 3:
        return ".".join(parts[:2])
    return parts[0]


def rule_rows() -> List[Dict[str, Any]]:
    """One row per rule, with every verdict column blank."""
    rows: List[Dict[str, Any]] = []
    for rule in all_rules():
        row: Dict[str, Any] = {
            "rule_id": rule.id,
            "table": _table_of(rule.id),
            "tier": rule.tier,
            "description": rule.description,
            "example_patterns": " | ".join(rule.patterns),
            "exclusions": " | ".join(rule.require_exclusion),
            "verified": "yes" if rule.verified else "no",
        }
        for column in VERDICT_COLUMNS:
            row[column] = ""
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Cases sheets
# ---------------------------------------------------------------------------
def load_cases(path: str = CASES_PATH) -> List[Dict[str, Any]]:
    """Read cases.yaml (PyYAML is a test dependency, not a runtime one)."""
    try:
        import yaml
    except ImportError:  # pragma: no cover - the repo installs PyYAML for tests
        raise SystemExit(
            "case export needs PyYAML (pip install -r requirements-dev.txt)"
        )
    with open(path, encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    return document.get("cases", [])


def _flatten_case(case: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten one case's input into the blind-review columns."""
    inputs = dict(case.get("input") or {})
    vitals = dict(inputs.pop("vitals", None) or {})
    other = {
        key: value for key, value in inputs.items()
        if key not in ("narrative", "age", "sex")
    }
    return {
        "case_name": case.get("name", ""),
        "kind": case.get("kind", ""),
        "narrative": inputs.get("narrative", "") or "",
        "age": "" if inputs.get("age") is None else inputs.get("age"),
        "sex": inputs.get("sex") or "",
        "temperature_f": "" if vitals.get("temperature_f") is None else vitals["temperature_f"],
        "heart_rate": "" if vitals.get("heart_rate") is None else vitals["heart_rate"],
        "spo2": "" if vitals.get("spo2") is None else vitals["spo2"],
        "systolic_bp": "" if vitals.get("systolic_bp") is None else vitals["systolic_bp"],
        "other_input": "; ".join(f"{key}={value}" for key, value in sorted(other.items())),
    }


def blind_rows(cases: Optional[Sequence[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Every case, with the two clinician columns left blank."""
    rows: List[Dict[str, Any]] = []
    for case in cases if cases is not None else load_cases():
        row = _flatten_case(case)
        row["clinician_expected_tier"] = ""
        row["clinician_red_flags"] = ""
        rows.append(row)
    return rows


def _run_case(case: Dict[str, Any]):
    """Run one case through the engine, mirroring test_cases_yaml.py."""
    inputs = dict(case.get("input") or {})
    kind = case.get("kind")
    try:
        if kind == "narrative":
            return assess_narrative(inputs.get("narrative", "")), None
        if kind == "checklist":
            vitals = dict(inputs.pop("vitals", None) or {})
            return build_assessment(entities_from_checklist(**inputs),
                                    vitals_from_checklist(**vitals)), None
        if kind == "correction":
            from medtriage.intake.understanding import correct_entities

            checklist_inputs = dict(inputs.get("checklist") or {})
            vitals = dict(checklist_inputs.pop("vitals", None) or {})
            corrected = correct_entities(
                entities_from_checklist(**checklist_inputs),
                findings=inputs.get("findings"),
                denials=inputs.get("denials"),
                timeline=inputs.get("timeline"),
            )
            return build_assessment(corrected, vitals_from_checklist(**vitals)), None
        return None, f"unknown kind {kind!r}"
    except Exception as exc:  # noqa: BLE001 - the whole point is to record it
        return None, exc


def reference_rows(cases: Optional[Sequence[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """The engine's current answer for every case, in a separate sheet."""
    version = ruleset_version()
    rows: List[Dict[str, Any]] = []
    for case in cases if cases is not None else load_cases():
        assessment, error = _run_case(case)
        if assessment is not None:
            engine_tier = assessment.tier
        elif (case.get("expect") or {}).get("error"):
            # The corpus asks for this refusal: an implausible vital must raise.
            engine_tier = f"REFUSED ({type(error).__name__ if error else 'ValueError'})"
        else:
            engine_tier = f"ERROR: {error}"
        row = {
            "case_name": case.get("name", ""),
            "kind": case.get("kind", ""),
            "engine_tier": engine_tier,
            "engine_score": assessment.score if assessment else "",
            "red_flags": " | ".join(assessment.red_flags) if assessment else "",
            "ruleset_version": version,
            "reasons": " | ".join(assessment.reasons) if assessment else "",
            "missing_data": " | ".join(assessment.missing_data) if assessment else "",
        }
        rows.append(row)
    return rows


def open_question_rows(divergences_path: str = DIVERGENCES_PATH) -> List[Dict[str, Any]]:
    """
    The open questions, checked against DIVERGENCES.md.

    A question listed here but missing from the written record would be a silent
    change of scope, so the export fails instead.
    """
    with open(divergences_path, encoding="utf-8") as handle:
        text = handle.read()
    markers = {
        "skin_infection": ("skin", "infection"),
        "fainting_age_cutoff": ("fainting",),
        "risk.concerning.006": ("risk.concerning.006",),
        "pain_8_9_urgent": ("8-9/10",),
        "severe_knee_pain": ("severe knee pain",),
        "paediatric_vitals_source": ("paediatric",),
    }
    missing = []
    for question_id, needles in markers.items():
        haystack = text.lower()
        if not all(needle.lower() in haystack for needle in needles):
            missing.append(question_id)
    if missing:
        raise SystemExit(
            "these open questions are no longer recorded in DIVERGENCES.md: "
            + ", ".join(missing)
        )
    return [
        {"id": question_id, "question": question,
         "where_it_is_recorded": where, "why_it_matters": why}
        for question_id, question, where, why in OPEN_QUESTIONS
    ]


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------
def write_csv(path: str, headers: Sequence[str], rows: Sequence[Dict[str, Any]]) -> str:
    """Write one rectangular CSV (UTF-8, no BOM, spreadsheet-friendly)."""
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(headers), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def write_xlsx(out_dir: str, sheets: Sequence[Tuple[str, Sequence[str],
                                                   Sequence[Dict[str, Any]]]]) -> Optional[str]:
    """Write one workbook if openpyxl is available; otherwise return None."""
    try:
        from openpyxl import Workbook
    except ImportError:
        return None

    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, headers, rows in sheets:
        sheet = workbook.create_sheet(title=name)
        sheet.append(list(headers))
        for row in rows:
            sheet.append([row.get(header, "") for header in headers])
        sheet.freeze_panes = "A2"
    path = os.path.join(out_dir, "review_packet.xlsx")
    workbook.save(path)
    return path


def write_guide(out_dir: str, rule_count: int, case_count: int) -> str:
    """Write the one-page reviewer guide."""
    version = ruleset_version()
    guide = f"""# Clinician review packet

Thank you for reviewing this. You do **not** need to read code, run anything, or
know what a "ruleset hash" is. Everything you need is in this folder.

**Time needed: 30–45 minutes.** Two passes, and you can stop between them.

## Please know this first

Every rule in this packet is a **draft**. Nothing here has been reviewed by a
clinician, and nothing here is evidence-based yet: all {rule_count} rules carry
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
the engine currently answers for the same {case_count} cases. Then compare. Every
disagreement is useful: it is either a rule to change or a case to add.

The reference sheet also carries the `ruleset_version` ({version[:16]}…), which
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
"""
    path = os.path.join(out_dir, "REVIEWER_GUIDE.md")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(guide)
    return path


def export(out_dir: str = DEFAULT_OUT, quiet: bool = False) -> Dict[str, Any]:
    """
    Write the whole packet to ``out_dir`` and return what was written.

    Returns:
        ``{"dir", "csv": [...], "xlsx": path or None, "guide": path,
        "rule_count", "case_count"}``.
    """
    os.makedirs(out_dir, exist_ok=True)
    cases = load_cases()

    rules = rule_rows()
    blind = blind_rows(cases)
    reference = reference_rows(cases)
    questions = open_question_rows()

    csv_paths = [
        write_csv(os.path.join(out_dir, "rules_review.csv"), RULE_HEADERS, rules),
        write_csv(os.path.join(out_dir, "cases_blind_review.csv"), BLIND_HEADERS, blind),
        write_csv(os.path.join(out_dir, "cases_engine_reference.csv"),
                  REFERENCE_HEADERS, reference),
        write_csv(os.path.join(out_dir, "open_questions.csv"),
                  OPEN_QUESTION_HEADERS, questions),
    ]

    xlsx = write_xlsx(out_dir, [
        ("rules_review", RULE_HEADERS, rules),
        ("cases_blind_review", BLIND_HEADERS, blind),
        ("cases_engine_reference", REFERENCE_HEADERS, reference),
        ("open_questions", OPEN_QUESTION_HEADERS, questions),
    ])

    guide = write_guide(out_dir, len(rules), len(blind))

    if not quiet:
        print(f"review packet written to {out_dir}")
        for path in csv_paths + [p for p in (xlsx, guide) if p]:
            print(f"  {os.path.relpath(path, REPO_ROOT)}")
        print(f"  rules: {len(rules)}  cases: {len(blind)}  "
              f"open questions: {len(questions)}")
        if xlsx is None:
            print("  (openpyxl not installed: CSV + Markdown only)")

    return {
        "dir": out_dir,
        "csv": csv_paths,
        "xlsx": xlsx,
        "guide": guide,
        "rule_count": len(rules),
        "case_count": len(blind),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else "")
    parser.add_argument("--out", default=DEFAULT_OUT,
                        help=f"output directory (default: {os.path.relpath(DEFAULT_OUT, REPO_ROOT)})")
    parser.add_argument("--quiet", action="store_true", help="do not print the file list")
    args = parser.parse_args(argv)
    export(args.out, quiet=args.quiet)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

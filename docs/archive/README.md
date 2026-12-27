# Archive

These documents predate the `chore/repo-layout` refactor (the move to
`src/medtriage/`, `tests/`, `examples/` and `docs/`, landed after PR #2).

They are kept because they record *why* the engine looks the way it does - the
scoring tables, the checklist front door, the entity extractor's rules - and that
reasoning is easier to follow in prose than in a diff. They are **not**
maintained: module names, paths and file counts in them describe the flat
repository that existed before the move, and some numbers (rule counts, test
counts) have moved on since.

For current behaviour read, instead of this folder:

* [`../DIVERGENCES.md`](../DIVERGENCES.md) - every known gap, deliberate
  deferral and behaviour change, kept up to date;
* the module docstrings under `src/medtriage/`;
* `python3 scripts/lint_rules.py` for the live rule and provenance counts.

If a statement here and the code disagree, the code wins.

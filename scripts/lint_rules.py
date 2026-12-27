#!/usr/bin/env python3
"""
Lint every clinical rule for identity and provenance.

Run from the repository root (CI runs exactly this)::

    python3 scripts/lint_rules.py

Fails (exit code 1) when a rule
  * has a missing or empty ``id``,
  * reuses an ``id`` that is already taken by another rule (which would make
    results irreproducible), or
  * claims ``verified=True`` without a non-empty ``source`` *and* ``reviewer``.

Unverified rules are reported as a count and do **not** fail: every rule in this
repository is deliberately unverified, because no clinician has reviewed it yet.
Filling in ``source`` / ``reviewer`` must come from real, citable sources -
never from a guess.
"""

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

from medtriage.engine.rules import Rule, all_rules, ruleset_version  # noqa: E402


def collect_errors(rules):
    """Return a list of human-readable problems, one per line."""
    errors = []
    seen = {}

    for index, rule in enumerate(rules):
        label = f"rule #{index}"

        if not isinstance(rule, Rule):
            errors.append(f"{label}: not a Rule instance ({type(rule).__name__})")
            continue

        if not rule.id or not str(rule.id).strip():
            errors.append(f"{label}: missing id")
        elif rule.id != rule.id.strip():
            errors.append(f"{rule.id!r}: id has leading/trailing whitespace")
        elif any(ch.isspace() for ch in rule.id):
            errors.append(f"{rule.id!r}: id contains whitespace")
        elif rule.id in seen:
            errors.append(
                f"{rule.id!r}: duplicate id (also used by rule #{seen[rule.id]})"
            )
        else:
            seen[rule.id] = index

        if rule.verified:
            if not (rule.source and rule.source.strip()):
                errors.append(f"{rule.id!r}: verified=True but source is empty")
            if not (rule.reviewer and rule.reviewer.strip()):
                errors.append(f"{rule.id!r}: verified=True but reviewer is empty")

    return errors


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    show_listing = "--list" in argv

    rules = all_rules()
    errors = collect_errors(rules)

    verified = [rule for rule in rules if rule.verified]
    unverified = [rule for rule in rules if not rule.verified]

    if show_listing:
        for rule in rules:
            flag = "verified" if rule.verified else "UNVERIFIED"
            print(f"{rule.id:<46} {rule.tier:<11} {flag:<10} {rule.description}")

    print(f"rules: {len(rules)}")
    print(f"verified: {len(verified)}")
    print(f"unverified: {len(unverified)}")
    print(f"ruleset_version: {ruleset_version()}")

    if verified:
        print(
            "note: verified rules were reviewed against the sources below; "
            "independently confirm before clinical use.",
            file=sys.stderr,
        )
        for rule in verified:
            print(f"  {rule.id}: {rule.source} (reviewer: {rule.reviewer})", file=sys.stderr)

    if errors:
        print(f"\nFAILED: {len(errors)} rule problem(s):", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    print("OK: every rule has a unique id and consistent provenance")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
The one place the UI turns a transition into an audit line.

``audit_log.record_event`` has existed since the first commit and had no caller:
the schema was enforced and never used. This module is that caller, so the wiring
is one function instead of a copy in every screen, and the "no PHI by
construction" property still holds - the signature here accepts an event name, a
mode and rule ids, and nothing else. There is no parameter a narrative could be
passed through.

Where the lines go, and why it is configurable:

* ``MEDTRIAGE_AUDIT_LOG`` names the file (default ``logs/audit.jsonl``).
* ``MEDTRIAGE_AUDIT_LOG=off`` turns writing off, for a demo or a test that only
  wants to check the record shape.

A failure to write must never break an intake, but it must not be silent either:
the last error is kept on the module for the launcher/tests to inspect, and the
caller still gets the record it built.
"""

import os
from typing import Any, Dict, Iterable, Optional

from medtriage.engine.rules import ruleset_version
from medtriage.intake.audit_log import record_event

__all__ = [
    "AUDIT_ENV_VAR",
    "DEFAULT_AUDIT_PATH",
    "audit_path",
    "record_transition",
    "last_error",
    "EVENTS",
]

#: Environment variable that relocates (or disables) the audit file.
AUDIT_ENV_VAR = "MEDTRIAGE_AUDIT_LOG"

#: Where records go when nothing is configured. ``logs/`` is already ignored by
#: git and already holds the launcher's own log.
DEFAULT_AUDIT_PATH = os.path.join("logs", "audit.jsonl")

#: The closed set of transitions worth a line. Anything else is a typo.
EVENTS = (
    "intake.readback",
    "intake.clear",
    "intake.export",
)

#: Last write error, if any. Never raised: an audit failure is reported, not fatal.
_last_error: Optional[str] = None


def last_error() -> Optional[str]:
    """Return the last error raised while writing a record, if there was one."""
    return _last_error


def audit_path() -> Optional[str]:
    """Resolve the audit file, or None when writing is switched off."""
    raw = os.environ.get(AUDIT_ENV_VAR)
    if raw is None:
        return DEFAULT_AUDIT_PATH
    raw = raw.strip()
    if raw.lower() in ("", "off", "none", "0", "false"):
        return None
    return raw


def record_transition(event: str,
                      *,
                      mode: str,
                      rule_ids: Iterable[str] = ()) -> Dict[str, Any]:
    """
    Build (and write, when enabled) one audit record for a UI transition.

    Args:
        event: One of :data:`EVENTS`.
        mode: The app mode the transition happened in (``intake``, ``prototype``).
        rule_ids: Rule ids the transition touched. Ids only - never text.

    Returns:
        The schema-checked record, written or not.
    """
    global _last_error
    if event not in EVENTS:
        raise ValueError(f"unknown audit event {event!r}; known: {', '.join(EVENTS)}")

    kwargs = {
        "mode": mode,
        "ruleset_version": ruleset_version(),
        "rule_ids": tuple(rule_ids),
    }
    path = audit_path()
    if path:
        try:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            return record_event(event, path=path, **kwargs)
        except OSError as exc:  # read-only volume, full disk, bad path
            _last_error = f"{type(exc).__name__}: {exc}"
    return record_event(event, path=None, **kwargs)

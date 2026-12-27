"""
Structured audit records without patient data.

The rule this module exists to enforce: an audit line may say *that* the engine
ran, which mode it ran in, which ruleset version and which rule ids it touched —
and nothing else. No narrative, no name, no email, no phone number, no free text.

Two functions, because there are two failure modes:

* :func:`build_record` **raises** if a caller passes a forbidden field. A
  caller that tries to log a narrative should fail in development, not leak in
  production.
* :func:`redact` **strips** forbidden fields from an arbitrary payload, for the
  places that already have a dict and want a safe copy.

The record shape is fixed (``event``, ``mode``, ``ruleset_version``, ``rule_ids``,
``timestamp_utc``) so downstream tooling can be written against it.
"""

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

__all__ = [
    "AUDIT_FIELDS",
    "FORBIDDEN_FIELDS",
    "ForbiddenFieldError",
    "build_record",
    "PHI_EXEMPT_FIELDS",
    "redact",
    "write_record",
    "record_event",
]

#: The only keys an audit record may contain.
AUDIT_FIELDS = ("event", "mode", "ruleset_version", "rule_ids", "timestamp_utc")

#: Keys that must never reach an audit log. Matched on the normalised key, so
#: "patient_name", "RawNarrative" and "e-mail" are caught too.
FORBIDDEN_FIELDS = frozenset({
    "narrative",
    "raw_narrative",
    "raw_text",
    "text",
    "name",
    "patient_name",
    "first_name",
    "last_name",
    "full_name",
    "email",
    "e_mail",
    "phone",
    "phone_number",
    "mobile",
    "address",
    "dob",
    "date_of_birth",
    "mrn",
    "identifier",
    "message",
    "notes",
})

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?:\+?\d[\s-]?){7,}")

#: Fields whose value is a hash, an id list or a timestamp - never PHI - so the
#: contact-detail regexes must not rewrite them. A 64-hex digest contains ten
#: consecutive digits often enough that the phone pattern used to "redact" the
#: ruleset version itself, which is the one field an audit line exists for.
#: ``event`` and ``mode`` are caller-supplied words and stay scanned.
PHI_EXEMPT_FIELDS = frozenset({"ruleset_version", "rule_ids", "timestamp_utc"})


class ForbiddenFieldError(ValueError):
    """Raised when a caller tries to put patient data into an audit record."""


def _normalise_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")


def _is_forbidden(key: str) -> bool:
    return _normalise_key(key) in FORBIDDEN_FIELDS


def _clean_rule_ids(rule_ids: Iterable[str]) -> List[str]:
    cleaned: List[str] = []
    for rule_id in rule_ids or ():
        text = str(rule_id).strip()
        # A rule id is an identifier ("risk.critical.001"), never free text.
        if not text or len(text) > 64 or _EMAIL.search(text) or _PHONE.search(text):
            continue
        cleaned.append(text)
    return cleaned


def build_record(event: str,
                 *,
                 mode: str,
                 ruleset_version: str,
                 rule_ids: Iterable[str] = (),
                 timestamp_utc: Optional[str] = None,
                 **extra: Any) -> Dict[str, Any]:
    """
    Build one audit record.

    Args:
        event: Short, stable event name ("assessment.run").
        mode: App mode the engine ran in.
        ruleset_version: Hash of the rule tables.
        rule_ids: Rule ids that fired. Not free text.
        timestamp_utc: ISO-8601 timestamp; defaults to now (UTC).
        **extra: Any other key is rejected - the schema is closed.

    Returns:
        A dict with exactly ``AUDIT_FIELDS``.

    Raises:
        ForbiddenFieldError: If a forbidden field is passed (narrative, name,
            email, phone, ...), or if ``event`` looks like free text carrying a
            contact detail.
    """
    forbidden = sorted(key for key in extra if _is_forbidden(key))
    unknown = sorted(key for key in extra if not _is_forbidden(key))
    if forbidden:
        raise ForbiddenFieldError(
            "audit records may not contain patient data; refused keys: "
            + ", ".join(forbidden)
        )
    if unknown:
        raise ForbiddenFieldError(
            "audit records have a closed schema "
            f"({', '.join(AUDIT_FIELDS)}); refused keys: " + ", ".join(unknown)
        )

    event_text = str(event or "").strip()
    if not event_text:
        raise ValueError("audit event name is required")
    if _EMAIL.search(event_text) or _PHONE.search(event_text):
        raise ForbiddenFieldError("audit event name must not contain contact details")

    return {
        "event": event_text[:120],
        "mode": str(mode),
        "ruleset_version": str(ruleset_version),
        "rule_ids": _clean_rule_ids(rule_ids),
        "timestamp_utc": timestamp_utc or datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        ),
    }


def redact(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """
    Return a copy of ``payload`` with everything unsafe removed.

    Used when a caller has a dict it does not control: keys outside
    ``AUDIT_FIELDS`` are dropped, and any string value that contains an email
    address or a phone number is replaced with ``"[redacted]"``.
    """
    safe: Dict[str, Any] = {}
    for key, value in (payload or {}).items():
        if _normalise_key(key) not in AUDIT_FIELDS or _is_forbidden(key):
            continue
        if isinstance(value, str):
            if (_normalise_key(key) not in PHI_EXEMPT_FIELDS
                    and (_EMAIL.search(value) or _PHONE.search(value))):
                safe[key] = "[redacted]"
                continue
            safe[key] = value
        elif isinstance(value, (list, tuple)):
            safe[key] = _clean_rule_ids(value)
        else:
            safe[key] = value
    return safe


def write_record(record: Mapping[str, Any], path: str) -> Dict[str, Any]:
    """
    Append one record to ``path`` as a JSON line, after re-checking it.

    The record is passed through :func:`redact` on the way out, so a hand-built
    dict cannot smuggle a narrative into the file.
    """
    safe = redact(record)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(safe, sort_keys=True) + "\n")
    return safe


def record_event(event: str,
                 *,
                 mode: str,
                 ruleset_version: str,
                 rule_ids: Iterable[str] = (),
                 timestamp_utc: Optional[str] = None,
                 path: Optional[str] = None) -> Dict[str, Any]:
    """
    Build a record, and write it when ``path`` is given.

    No PHI parameter exists on purpose: the signature is the guarantee.
    """
    record = build_record(
        event,
        mode=mode,
        ruleset_version=ruleset_version,
        rule_ids=rule_ids,
        timestamp_utc=timestamp_utc,
    )
    if path:
        write_record(record, path)
    return record

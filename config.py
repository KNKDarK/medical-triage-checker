"""
Which app this process is, read from the environment.

One codebase, three products:

* ``prototype_triage`` (default) - the full prototype: both front doors, the
  tier, the score, the audit tabs. This is what every existing test and demo
  runs against, so the default never changes behaviour for them.
* ``intake`` - a patient-facing intake form. It shows what the tool understood,
  the emergency notice and a clinician handoff card. It does **not** show a
  dynamic care tier, a score, or any "safe to wait" phrasing: an unreviewed rule
  table must not be the thing telling a patient how urgent they are.
* ``shadow_triage`` - the engine still runs (for comparison and audit), but the
  tier is not presented as advice. The UI renders intake plus a clearly-labelled
  internal panel.

The mode is read at call time, not import time, so a test can switch it with
``monkeypatch.setenv`` and a deployment can change it without a code change.

No clinical claim lives here - only which surface is allowed to speak.
"""

import os
from typing import Mapping, Optional

__all__ = [
    "APP_MODE_ENV",
    "APP_MODE_INTAKE",
    "APP_MODE_SHADOW",
    "APP_MODE_PROTOTYPE",
    "APP_MODES",
    "DEFAULT_APP_MODE",
    "EMERGENCY_NOTICE",
    "app_mode",
    "is_intake",
    "is_shadow",
    "shows_dynamic_tier",
]

#: Environment variable that selects the mode.
APP_MODE_ENV = "APP_MODE"

APP_MODE_INTAKE = "intake"
APP_MODE_SHADOW = "shadow_triage"
APP_MODE_PROTOTYPE = "prototype_triage"

APP_MODES = (APP_MODE_PROTOTYPE, APP_MODE_INTAKE, APP_MODE_SHADOW)

#: Default is the prototype: the existing behaviour, and the only mode whose
#: tests predate this module.
DEFAULT_APP_MODE = APP_MODE_PROTOTYPE

#: Shown on every intake screen, above everything else, before the patient types
#: anything. Not conditional on the rules matching: a rule table that has not been
#: reviewed cannot decide whether this is an emergency.
EMERGENCY_NOTICE = (
    "If this feels like an emergency right now, call 112 or 108 immediately "
    "\u2014 do not wait for this form"
)


def app_mode(environ: Optional[Mapping[str, str]] = None) -> str:
    """
    Return the configured app mode.

    Args:
        environ: Mapping to read (defaults to ``os.environ``); handy in tests.

    Returns:
        One of ``APP_MODES``.

    Raises:
        ValueError: If ``APP_MODE`` is set to something unrecognised. A typo must
            not silently fall back to showing tiers to patients.
    """
    source = os.environ if environ is None else environ
    raw = (source.get(APP_MODE_ENV) or "").strip()
    if not raw:
        return DEFAULT_APP_MODE
    if raw not in APP_MODES:
        raise ValueError(
            f"{APP_MODE_ENV}={raw!r} is not a known app mode; "
            f"use one of {', '.join(APP_MODES)}"
        )
    return raw


def is_intake(environ: Optional[Mapping[str, str]] = None) -> bool:
    """True when this process is the patient-facing intake form."""
    return app_mode(environ) == APP_MODE_INTAKE


def is_shadow(environ: Optional[Mapping[str, str]] = None) -> bool:
    """True when the engine runs for comparison but does not advise."""
    return app_mode(environ) == APP_MODE_SHADOW


def shows_dynamic_tier(environ: Optional[Mapping[str, str]] = None) -> bool:
    """
    True only in the prototype, where the tier is presented.

    ``shadow_triage`` computes a tier but labels it internal; ``intake`` never
    shows one. Both return False here so a caller cannot render a tier by
    accident.
    """
    return app_mode(environ) == APP_MODE_PROTOTYPE

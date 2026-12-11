"""Writing the owner's trust dial into his `dream.local.toml`.

`sources.read_dial()` already reads `[operator.gates] dial` out of this file
for the budget poll; this is the other direction, so a click in the cockpit's
trust panel is the same knob `background/trust.py`'s docstring calls "one
owner-facing knob instead of four sliders" — not a second one that can drift
out of step with it.

The tracked `dream.toml` carries the dial a fresh box starts on; a click
writes `[operator.gates] dial` into the owner's gitignored overlay beside it
(`dreamfile.py`, D.59), so turning the dial never dirties the checkout.
"""

from __future__ import annotations

from . import dreamfile
from .sources import unsafe_unlocked

#: Must match `background/trust.py`'s `Dial` enum values. Restated rather than
#: imported: this sidecar's venv does not carry the composition's own package, the same
#: reason `research`'s plugin pins its own copy of a sibling's constants
#: (CLAUDE.md).
DIALS = ("observer", "assistant", "partner", "experimental")

#: `trust.py`'s `approval_bars` per dial: the highest command class the engine
#: approves without asking, per execution context. A dial click sets all four
#: on the engine (`POST /v1/policy/bar`), so turning the dial moves what the
#: agents may run as well as what they may spend. Pinned by
#: `background/test_trust.py`.
BARS: dict[str, dict[str, str]] = {
    "observer": {"interactive": "write", "autonomous": "none",
                 "headless": "none", "sandboxed": "none"},
    "assistant": {"interactive": "write", "autonomous": "read",
                  "headless": "none", "sandboxed": "destructive"},
    "partner": {"interactive": "write", "autonomous": "write",
                "headless": "read", "sandboxed": "destructive"},
    "experimental": {"interactive": "write", "autonomous": "write",
                     "headless": "read", "sandboxed": "destructive"},
}

#: What a refused click tells the person to run, in a terminal on this box.
UNLOCK_COMMAND = "pronis trust unlock-unsafe"


class DialError(ValueError):
    """The requested dial is not one `trust.py`'s table knows, or is the locked unsafe one."""


def write(dream_toml: str, value: object) -> str:
    """Set `[operator.gates] dial` in the owner's overlay. Returns the value written.

    Raises rather than silently ignoring an unknown dial: a rejected click
    must be visible to the caller (the gateway answers it as an error), not a
    click that appears to work and leaves the old dial running.
    """
    if not isinstance(value, str) or value not in DIALS:
        raise DialError(f"dial must be one of {DIALS}, got {value!r}")
    if value == "experimental" and not unsafe_unlocked():
        raise DialError(f"unsafe is locked on this box: run `{UNLOCK_COMMAND}` in a terminal here first")
    dreamfile.write(dream_toml, "operator.gates", "dial", value)
    return value


__all__ = ["DIALS", "DialError", "write"]

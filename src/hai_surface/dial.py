"""Writing the owner's trust dial back into `dream.toml`.

`sources.read_dial()` already reads `[operator.gates] dial` out of this file
for the budget poll; this is the other direction, so a click in the cockpit's
trust panel is the same knob `background/trust.py`'s docstring calls "one
owner-facing knob instead of four sliders" — not a second one that can drift
out of step with it.

`dream.toml` is a hand-authored file, most of it comments explaining each
gate. `tomllib` has no writer, and round-tripping through a generic TOML
serializer would print the file back with every comment gone. The dial is a
single `dial = "..."` line inside `[operator.gates]`, so this replaces only
that line's text and leaves everything else on disk untouched, the same
promise `layout.write()` makes for the cockpit's own layout file.
"""

from __future__ import annotations

import re
from pathlib import Path

#: Must match `background/trust.py`'s `Dial` enum values. Restated rather than
#: imported: this sidecar's venv does not carry hai-os's own package, the same
#: reason `hai-research`'s plugin pins its own copy of a sibling's constants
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

_DIAL_LINE = re.compile(r'^dial = "[^"]*"$', re.MULTILINE)


class DialError(ValueError):
    """The requested dial is not one `trust.py`'s table knows, or the file
    could not be found to hold it."""


def write(dream_toml: str, value: object) -> str:
    """Replace `[operator.gates] dial`'s value in place. Returns the value written.

    Raises rather than silently ignoring an unknown dial: a rejected click
    must be visible to the caller (the gateway answers it as an error), not a
    click that appears to work and leaves the old dial running.
    """
    if not isinstance(value, str) or value not in DIALS:
        raise DialError(f"dial must be one of {DIALS}, got {value!r}")
    target = Path(dream_toml).expanduser()
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise DialError(f"can't read {target}: {exc}") from exc
    replaced, count = _DIAL_LINE.subn(f'dial = "{value}"', text, count=1)
    if count != 1:
        raise DialError(f"{target} has no single `dial = \"...\"` line to replace")
    _save(target, replaced)
    return value


def _save(target: Path, text: str) -> None:
    """Atomic, like `layout.write()`: a half-written `dream.toml` is a dream
    loop that cannot read its own gates."""
    tmp = target.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)


__all__ = ["DIALS", "DialError", "write"]

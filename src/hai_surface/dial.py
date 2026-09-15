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

_DIAL_LINE = re.compile(r'^dial = "[^"]*"$', re.MULTILINE)
_CEILING_LINE = re.compile(r"^cost_ceiling_usd = .*$\n?", re.MULTILINE)

#: `dream.toml`'s own comment above the dial says it: an absent
#: `cost_ceiling_usd` means "use the dial's number", and `dream_tick.py`'s
#: `TickConfig.__post_init__` is what fills it in from `TRUST_TABLE`. So an
#: override is written as a line and cleared by removing it — never by writing
#: the table's own value back, which would freeze the ceiling where the dial
#: happened to be when it was written.
_CEILING_MAX_USD = 1_000.0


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


def write_ceiling(dream_toml: str, value: object) -> float | None:
    """Set `[operator.gates] cost_ceiling_usd`, or clear it with None.

    This is the per-tick spend `dream_tick.py`'s `CostLedger` actually holds
    the loop to, not a display number: `_tick_config` reads the line at
    `dream.toml`'s `[operator.gates]` and only falls back to the dial's
    `TRUST_TABLE` entry when it is absent. Returns what the file now says —
    None when the override was cleared and the dial's own number applies.
    """
    if value is not None:
        value = _ceiling(value)
    target = Path(dream_toml).expanduser()
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise DialError(f"can't read {target}: {exc}") from exc
    stripped, had = _CEILING_LINE.subn("", text, count=1)
    if value is None:
        if not had:
            return None
        _save(target, stripped)
        return None
    # Above the dial rather than at the end of the section: the dial's own
    # comment block explains what this line does, and a reader meeting the
    # override first is a reader who knows the dial below it is not the whole
    # story.
    placed, count = _DIAL_LINE.subn(
        f"cost_ceiling_usd = {value}\n" + r"\g<0>", stripped, count=1
    )
    if count != 1:
        raise DialError(f"{target} has no `[operator.gates] dial` line to write beside")
    _save(target, placed)
    return value


def _ceiling(value: object) -> float:
    """A per-tick dollar ceiling the loop can actually be held to.

    The bound is not a policy about how much the owner may spend — it is his
    box — but a fat-finger guard: a ceiling is a per-tick number in cents, so
    anything near four figures is a decimal point in the wrong place, and the
    thing it would uncap runs unattended while he is asleep.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise DialError(f"cost_ceiling_usd must be a number, got {value!r}")
    value = float(value)
    # NaN and inf fail this comparison too, which is the point of writing it
    # as a range rather than two `>`/`<` checks.
    if not 0 < value <= _CEILING_MAX_USD:
        raise DialError(f"cost_ceiling_usd must be over 0 and at most {_CEILING_MAX_USD}")
    return round(value, 2)


def _save(target: Path, text: str) -> None:
    """Atomic, like `layout.write()`: a half-written `dream.toml` is a dream
    loop that cannot read its own gates."""
    tmp = target.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)


__all__ = ["DIALS", "DialError", "write", "write_ceiling"]

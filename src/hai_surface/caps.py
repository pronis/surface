"""The trust dial's money: three caps per level, preset here and edited by the owner.

The dial is one question — how much does he trust this box to act without him —
and money is part of the answer, so the level sets what may be spent per task,
per day and per month. The presets below are `background/trust.py`'s
`TRUST_TABLE` caps, restated rather than imported for the reason every constant
in this sidecar is (its venv does not carry hai-os; see `dial.py`). Change them
there first, then here.

Two files, one direction. `dream.toml`'s `[operator.budget.<dial>]` holds the
numbers the owner edited, so they survive a restart and the dream tick reads
the same ones. `cloud-caps.json` is what hai-context reads per escalation —
this module writes it on every change, which is what makes moving the dial move
the cap on a running box (`hai_context.cloud.published_caps`, 2026-09-17).
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path

#: The order the panel shows them in, and the only names either file may carry.
FIELDS = ("per_task_usd", "per_day_usd", "per_month_usd")

#: `TRUST_TABLE`'s caps, per dial. A level absent from `dream.toml` runs on these.
PRESETS: dict[str, dict[str, float]] = {
    "observer": {"per_task_usd": 0.05, "per_day_usd": 0.25, "per_month_usd": 2.00},
    "assistant": {"per_task_usd": 0.25, "per_day_usd": 2.00, "per_month_usd": 20.00},
    "partner": {"per_task_usd": 1.00, "per_day_usd": 10.00, "per_month_usd": 100.00},
    "experimental": {"per_task_usd": 2.50, "per_day_usd": 25.00, "per_month_usd": 250.00},
}

#: `trust.MAX_CAP_USD`: a fat-finger guard, not a spending policy.
MAX_CAP_USD = 1_000.0

#: Where hai-context reads the caps in force. Its own `HAI_CLOUD_CAPS_FILE`.
CAPS_FILE = Path(
    os.environ.get("HAI_CLOUD_CAPS_FILE") or Path.home() / ".config/hai/cloud-caps.json"
)

_SECTION = re.compile(r"^\[operator\.budget\.(?P<dial>[a-z]+)\]\n(?P<body>(?:[^\[]*\n)*)", re.M)


class CapError(ValueError):
    """The number is not a cap, or the file could not be written."""


def valid_cap(value: object) -> float:
    """One cap in cents, or `CapError`. NaN and inf fail the range too."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CapError(f"a cap must be a number, got {value!r}")
    value = float(value)
    if not 0 < value <= MAX_CAP_USD:
        raise CapError(f"a cap must be over 0 and at most {MAX_CAP_USD}")
    return round(value, 2)


def read_overrides(dream_toml: str | Path) -> dict[str, dict[str, float]]:
    """`[operator.budget]` as {dial: {field: cap}}, skipping anything unusable.

    Same contract as `trust.read_overrides`: a bad line leaves that field on
    its preset rather than taking the readable ones — or the poll — down.
    """
    try:
        with open(Path(dream_toml).expanduser(), "rb") as handle:
            document = tomllib.load(handle)
    except (OSError, ValueError):
        return {}
    section = document.get("operator", {})
    section = section.get("budget") if isinstance(section, dict) else None
    if not isinstance(section, dict):
        return {}
    found: dict[str, dict[str, float]] = {}
    for dial, entry in section.items():
        if not isinstance(entry, dict):
            continue
        for name, value in entry.items():
            if name not in FIELDS:
                continue
            try:
                found.setdefault(dial, {})[name] = valid_cap(value)
            except CapError:
                continue
    return found


def caps_for(dial: str | None, overrides: dict[str, dict[str, float]] | None = None) -> dict:
    """This level's three caps in force, plus which of them the owner set himself.

    Per field: editing one number must not pin the other two to whatever the
    preset said that day. An unknown dial has no preset to fall back to, and
    says so with None rather than borrowing another level's numbers.
    """
    preset = PRESETS.get(dial or "")
    own = (overrides or {}).get(dial or "") or {}
    if preset is None:
        return {"caps": None, "set_here": sorted(own)}
    return {
        "caps": {name: own.get(name, preset[name]) for name in FIELDS},
        "set_here": sorted(name for name in FIELDS if name in own),
    }


def write_override(dream_toml: str | Path, dial: str, field: str, value: object) -> float | None:
    """Set one cap for one level in `dream.toml`, or clear it with None.

    Cleared by removing the line, never by writing the preset back: a number
    written there would pin that field where the preset happened to be on the
    day it was cleared, which is the bug the old per-tick override had.
    """
    if dial not in PRESETS:
        raise CapError(f"unknown dial {dial!r}")
    if field not in FIELDS:
        raise CapError(f"unknown cap {field!r}")
    cap = None if value is None else valid_cap(value)
    target = Path(dream_toml).expanduser()
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise CapError(f"can't read {target}: {exc}") from exc

    header = f"[operator.budget.{dial}]"
    line = re.compile(rf"^{re.escape(field)} = .*$\n?", re.M)
    match = _SECTION.search(text)
    sections = {m.group("dial"): m for m in _SECTION.finditer(text)}
    if dial in sections:
        block = sections[dial].group(0)
        stripped = line.sub("", block)
        if cap is not None:
            stripped = stripped.rstrip("\n") + f"\n{field} = {cap}\n"
        elif stripped.strip() == header:
            # The last cap of that level went: take the empty section with it,
            # so an untouched level leaves no trace in the file.
            stripped = ""
        text = text.replace(block, stripped, 1)
    elif cap is not None:
        block = f"\n{header}\n{field} = {cap}\n"
        text = text.rstrip("\n") + "\n" + block if match is None else text + block
    _save(target, text)
    return cap


def publish(caps: dict[str, float] | None, path: Path | None = None) -> None:
    """Write the caps in force where hai-context reads them, atomically.

    Called on every dial click and every cap edit — that is what makes the
    change bind the next escalation instead of the next restart. Nothing is
    published for a dial with no preset: an unreadable level must leave the
    proxy on its configured numbers rather than on a guess.
    """
    if caps is None:
        return
    target = path or CAPS_FILE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({name: caps[name] for name in FIELDS}, indent=1) + "\n")
        tmp.replace(target)
    except OSError as exc:
        raise CapError(f"can't publish caps to {target}: {exc}") from exc


def _save(target: Path, text: str) -> None:
    """Atomic, like `dial.write()`: a half-written `dream.toml` is a dream loop
    that cannot read its own gates. The file always ends on one newline, so
    setting a cap and clearing it again leaves it as it was found."""
    tmp = target.with_suffix(".toml.tmp")
    tmp.write_text(text.rstrip("\n") + "\n", encoding="utf-8")
    tmp.replace(target)


__all__ = [
    "CAPS_FILE",
    "FIELDS",
    "MAX_CAP_USD",
    "PRESETS",
    "CapError",
    "caps_for",
    "publish",
    "read_overrides",
    "valid_cap",
    "write_override",
]

"""The owner's Claude subscription as the cockpit chat uses it, and the limit he may set.

A subscription tier answers a chat turn through `coder.py --ask` (llm.py). The subscription
is flat, so there is no money to cap; what runs out is the usage window (five hours, seven
days). Claude's own stream reports the used share of both with every call, as a
`rate_limit_event`, and `coder.py` hands it back as `rate_limits`. There is no other
source here: nothing asks Anthropic for it, so the share is known only as of the last call
this box made, and it counts the owner's interactive Claude Code too (the window is the
account's). A window whose reset time has passed reads as unknown, never as the old figure.

The limit is a percentage the owner may set; off by default. At or above it the chat
refuses the subscription turn and says so. It lives in `dream.local.toml` beside the other
settings he turns (dreamfile.py), never in the tracked `dream.toml`.
"""

from __future__ import annotations

import json
import os
import time
import tomllib
from pathlib import Path

from pronis_surface import dreamfile

TABLE = "operator.subscription"
KEY = "limit_percent"
WINDOWS = ("five_hour", "seven_day")
WINDOW_NAMES = {"five_hour": "5-hour", "seven_day": "7-day"}


class LimitError(ValueError):
    """A limit that is not a percentage from 1 to 100."""


def state_file() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser()
    return base / "hai" / "surface" / "subscription.json"


def keep(windows: object) -> None:
    """Remember the windows the last call reported, merged over the ones before."""
    if not isinstance(windows, dict) or not windows:
        return
    kept = _read_all()
    for name in WINDOWS:
        window = windows.get(name)
        if isinstance(window, dict) and isinstance(window.get("used"), int | float):
            kept[name] = {"used": float(window["used"]), "resets_at": window.get("resets_at")}
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(kept), encoding="utf-8")
    tmp.replace(path)


def _read_all() -> dict:
    try:
        raw = json.loads(state_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"cannot read {state_file()}: {exc}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError(f"{state_file()} is not an object")
    return raw


def windows(now: float | None = None) -> dict:
    """The windows still open: `{name: {used, resets_at}}`, `used` in 0..1."""
    now = time.time() if now is None else now
    return {name: w for name, w in _read_all().items()
            if name in WINDOWS and isinstance(w, dict)
            and isinstance(w.get("resets_at"), int | float) and w["resets_at"] > now}


def limit(dream_toml: str) -> int | None:
    """The owner's limit in percent, or None while it is off."""
    table = dreamfile.load(dream_toml)
    for part in TABLE.split("."):
        table = table.get(part, {}) if isinstance(table, dict) else {}
    value = table.get(KEY) if isinstance(table, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def set_limit(dream_toml: str, value: object) -> int | None:
    """Set the limit in percent; null, 0 or "" turns it off."""
    if value in (None, "", 0):
        dreamfile.write(dream_toml, TABLE, KEY, None)
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or value != int(value) \
            or not 1 <= value <= 100:
        raise LimitError("the subscription limit is a whole percentage from 1 to 100")
    dreamfile.write(dream_toml, TABLE, KEY, int(value))
    return int(value)


def refusal(dream_toml: str, now: float | None = None) -> str | None:
    """Why a subscription turn must not start, or None when it may."""
    cap = limit(dream_toml)
    if cap is None:
        return None
    for name, window in windows(now).items():
        if window["used"] * 100 >= cap:
            at = time.strftime("%a %H:%M", time.localtime(window["resets_at"]))
            return (f"the subscription's {WINDOW_NAMES[name]} window is at "
                    f"{window['used'] * 100:.0f}%, at or over your {cap}% limit; "
                    f"it resets {at}. Pick another model, or change the limit in the Trust panel.")
    return None


def view(dream_toml: str, now: float | None = None) -> dict:
    """What the Trust panel shows: the open windows and the limit."""
    try:
        cap = limit(dream_toml)
    except (OSError, tomllib.TOMLDecodeError):
        cap = None
    try:
        seen = windows(now)
    except RuntimeError:
        seen = {}
    return {"windows": seen, "limit_percent": cap}

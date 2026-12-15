"""The summon key on Cinnamon (Linux Mint): the twin of `hypr.bind` for that desktop.

The window is skip-taskbar, so once minimised only a key, the tray icon or the
timer brings it back. KDE gets its key from `kde.bind` and Hyprland from
`hypr.bind`; Cinnamon had none, so a Mint box waited out the timer. Cinnamon reads
custom keys from GSettings: `org.cinnamon.desktop.keybindings custom-list` names
each entry, and each entry is a relocatable `custom-keybinding` under
`/org/cinnamon/desktop/keybindings/custom-keybindings/<id>/` (name, command,
binding). Cinnamon rebinds only when `custom-list` changes, and unbinds only ids
that contain "custom" (cinnamon `js/ui/keybindings.js`), so the id carries it and
a changed entry is taken out of the list and put back.

stdlib only (the `gsettings` CLI, which ships with GLib), no `gi`, so the module is
importable and testable without a display, like `kwin.py`.
"""

from __future__ import annotations

import ast
import shutil
import subprocess

GSETTINGS = "gsettings"
# Patched by the tests; the same seam as `kwin.DEFAULT_RUN`.
DEFAULT_RUN = subprocess.run
TIMEOUT_S = 3.0
LIST_SCHEMA = "org.cinnamon.desktop.keybindings"
ENTRY_SCHEMA = "org.cinnamon.desktop.keybindings.custom-keybinding"
ENTRY_ID = "custom-pronis-window"
#: What an older window installed; `install` takes it out of the list once.
OLD_ENTRY_ID = "custom-hai-window"
ENTRY_PATH = f"/org/cinnamon/desktop/keybindings/custom-keybindings/{ENTRY_ID}/"
# Hyprland's modifier names, as `--summon-key` is written, to GTK accelerator form.
MODIFIERS = {"SUPER": "<Super>", "CTRL": "<Control>", "CONTROL": "<Control>",
             "ALT": "<Alt>", "SHIFT": "<Shift>"}


class CinnamonError(RuntimeError):
    """gsettings refused a read or a write."""


def _gsettings(run, *args: str) -> str:
    try:
        done = run([GSETTINGS, *args], capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CinnamonError(f"gsettings {args[0]}: {exc}") from exc
    if done.returncode != 0:
        raise CinnamonError(f"gsettings {' '.join(args[:3])}: {done.stderr.strip()}")
    return done.stdout.strip()


def active(run=None) -> bool:
    """True where Cinnamon's keybinding schema is installed: what reads the entry.
    The schema, not `XDG_CURRENT_DESKTOP`, which a user unit may not inherit."""
    if shutil.which(GSETTINGS) is None:
        return False
    try:
        _gsettings(run or DEFAULT_RUN, "writable", LIST_SCHEMA, "custom-list")
    except CinnamonError:
        return False
    return True


def accelerator(key: str) -> str:
    """`SUPER + F10` (Hyprland's form, as `--summon-key` is written) to `<Super>F10`."""
    parts = [p.strip() for p in key.split("+") if p.strip()]
    if not parts:
        raise CinnamonError(f"no key in {key!r}")
    *mods, last = parts
    try:
        return "".join(MODIFIERS[m.upper()] for m in mods) + last
    except KeyError as exc:
        raise CinnamonError(f"unknown modifier {exc.args[0]!r} in {key!r}") from exc


def _strv(text: str) -> list[str]:
    """gsettings prints a string list as `['a', 'b']`, or `@as []` when empty."""
    text = text.removeprefix("@as").strip()
    value = ast.literal_eval(text) if text else []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise CinnamonError(f"custom-list is not a string list: {text!r}")
    return value


def _gvariant(value) -> str:
    """A Python str or list of str as GVariant text; `repr` quotes the way it reads."""
    if isinstance(value, list):
        return "[" + ", ".join(_gvariant(v) for v in value) + "]"
    return repr(value)


def bind(key: str, command: str, name: str, run=None) -> None:
    """Point the entry at *command* on *key* and make Cinnamon bind it now."""
    run = run or DEFAULT_RUN
    entry = f"{ENTRY_SCHEMA}:{ENTRY_PATH}"
    want = {"name": name, "command": command, "binding": [accelerator(key)]}
    changed = False
    for field, value in want.items():
        if _gsettings(run, "get", entry, field) != _gvariant(value):
            _gsettings(run, "set", entry, field, _gvariant(value))
            changed = True
    listed = _strv(_gsettings(run, "get", LIST_SCHEMA, "custom-list"))
    others = [i for i in listed if i not in (ENTRY_ID, OLD_ENTRY_ID)]
    if ENTRY_ID in listed and OLD_ENTRY_ID not in listed and not changed:
        return
    if ENTRY_ID in listed:  # a list without it first: Cinnamon only rereads on a change
        _gsettings(run, "set", LIST_SCHEMA, "custom-list", _gvariant(others))
    _gsettings(run, "set", LIST_SCHEMA, "custom-list", _gvariant(others + [ENTRY_ID]))

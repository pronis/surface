"""The window's global keys on KDE Plasma 6: the twin of `hypr.bind` and `cinnamon.bind`.

Plasma 6 dropped the khotkeys daemon, so a khotkeys entry still holds its key in
kglobalaccel while nothing runs its command: F10 did nothing outside the window
(2026-11-13). A command shortcut on Plasma 6 is a `.desktop` file in the user's
applications directory plus a `_launch` action of a component named after that
file, which kglobalaccel itself launches; this is what System Settings' "Add
Command" writes. The binding goes through kglobalaccel's D-Bus API
(`setForeignShortcutKeys`), which also persists it in `kglobalshortcutsrc`.

stdlib only (the `gdbus` CLI ships with GLib), so the module is importable and
testable without a session bus, like `cinnamon.py`.
"""

from __future__ import annotations

import ast
import os
import pathlib
import re
import shutil
import subprocess
from typing import NamedTuple

GDBUS = "gdbus"
# Patched by the tests; the same seam as `cinnamon.DEFAULT_RUN`.
DEFAULT_RUN = subprocess.run
TIMEOUT_S = 3.0
SERVICE = "org.kde.kglobalaccel"
PATH = "/kglobalaccel"
IFACE = "org.kde.KGlobalAccel"
BUS = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
# A key khotkeys still holds is dead weight on Plasma 6, the one holder freed here.
DEAD_COMPONENT = "khotkeys"
# Qt's modifier bits and function-key base (qnamespace.h).
MODIFIERS = {"SUPER": 0x10000000, "META": 0x10000000, "CTRL": 0x04000000,
             "CONTROL": 0x04000000, "ALT": 0x08000000, "SHIFT": 0x02000000}
KEY_F1 = 0x01000030


class KdeError(RuntimeError):
    """kglobalaccel refused, or the key is someone else's."""


class Retired(NamedTuple):
    """What an older window bound the same key under: its `.desktop` id, the script it ran, its display name.
    Until R7 `bind` moves the key off it and removes the file it wrote, so no start leaves two holders."""

    desktop_id: str
    command: str
    name: str


def _call(run, method: str, *args: str, dest=(SERVICE, PATH, IFACE)) -> str:
    service, path, iface = dest
    argv = [GDBUS, "call", "--session", "--dest", service, "--object-path", path,
            "--method", f"{iface}.{method}", *args]
    try:
        done = run(argv, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise KdeError(f"{service} {method}: {exc}") from exc
    if done.returncode != 0:
        raise KdeError(f"{service} {method}: {done.stderr.strip()}")
    return done.stdout.strip()


KEYBOARD = ("org.kde.KWin", "/VirtualKeyboard", "org.kde.kwin.VirtualKeyboard")


def show_keyboard(run=None) -> bool:
    """Open KWin's on-screen keyboard for the focused field; True when asked to.

    `forceActivate` opens it for the focused field even where KWin would
    not open it by itself. On Plasma the window is a native Wayland client (`gdk_backend`),
    so what the keyboard commits arrives through GTK's input method as text,
    not key presses, and `cockpit/terminal.js` (`softKeys`) turns it into
    what the tab sends. It is asked only
    when `willShowOnActive` is true — the keyboard is enabled and the last input
    was a touch or a pen — which is KWin's own rule for a native window, so a
    mouse click never opens it. False off Plasma or when KWin says no.
    """
    run = run or DEFAULT_RUN
    try:
        if _call(run, "willShowOnActive", dest=KEYBOARD) != "(true,)":
            return False
        _call(run, "forceActivate", dest=KEYBOARD)
    except KdeError:
        return False
    return True


def active(run=None) -> bool:
    """True where kglobalaccel answers on the session bus: Plasma's key daemon.
    The bus, not `XDG_CURRENT_DESKTOP`, which a user unit may not inherit.
    Asked of the bus itself: a call to kglobalaccel would D-Bus-activate it
    wherever its service file is installed, outside Plasma too, and the started
    daemon outlives a private test bus (the window gate hung on it)."""
    if shutil.which(GDBUS) is None:
        return False
    try:
        owned = _call(run or DEFAULT_RUN, "NameHasOwner", SERVICE, dest=BUS)
    except KdeError:
        return False
    return owned == "(true,)"


SESSION = ("org.kde.ksmserver", "/KSMServer", "org.kde.KSMServerInterface")


def logging_out(run=None) -> bool:
    """True while Plasma is ending the session (log out, shut down, restart).

    plasma-shutdown has ksmserver close the session before KWin asks every
    window to close, and KWin then waits two minutes for any that refuses
    (`SessionManager::closeWaylandWindows`), so the window's close-to-orb
    held a shutdown for exactly that long (2026-11-27). ksmserver has no
    D-Bus activation file, so asking it off Plasma starts nothing; any
    failure reads as "not logging out", which keeps the orb.
    """
    try:
        return _call(run or DEFAULT_RUN, "isShuttingDown", dest=SESSION) == "(true,)"
    except KdeError:
        return False


def qt_key(key: str) -> int:
    """`SUPER + F10` (Hyprland's form, as the keys are written) to Qt's int, Meta|F10."""
    parts = [p.strip() for p in key.split("+") if p.strip()]
    if not parts:
        raise KdeError(f"no key in {key!r}")
    *mods, last = parts
    code = 0
    for m in mods:
        if m.upper() not in MODIFIERS:
            raise KdeError(f"unknown modifier {m!r} in {key!r}")
        code |= MODIFIERS[m.upper()]
    if re.fullmatch(r"[Ff]([1-9]|[1-2][0-9]|3[0-5])", last):
        return code | (KEY_F1 + int(last[1:]) - 1)
    if len(last) == 1 and last.isascii() and last.isalnum():
        return code | ord(last.upper())
    raise KdeError(f"unsupported key {last!r} in {key!r}")


def holders(qt: int, run=None) -> list[tuple[str, str]]:
    """(component, action) of every shortcut on *qt*. gdbus prints GVariant text,
    which is Python literal syntax once its type annotations (`@ai`) are dropped."""
    out = _call(run or DEFAULT_RUN, "getGlobalShortcutsByKey", str(qt))
    try:
        (rows,) = ast.literal_eval(re.sub(r"@[a-z()]+ ", "", out))
    except (ValueError, SyntaxError) as exc:
        raise KdeError(f"unreadable kglobalaccel answer {out!r}") from exc
    return [(row[2], row[0]) for row in rows]


def _desktop_text(command: str, name: str) -> str:
    # Exec quoting per the Desktop Entry spec: inside double quotes, escape "`$\.
    quoted = re.sub(r'(["`$\\])', r"\\\1", command)
    return ("[Desktop Entry]\nType=Application\n"
            f"Name={name}\nExec=\"{quoted}\"\nNoDisplay=true\n"
            "X-KDE-GlobalAccel-CommandShortcut=true\n")


def _apps_dir() -> pathlib.Path:
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return pathlib.Path(data) / "applications"


def _exec_of(text: str) -> str | None:
    """The command inside a `.desktop` file's `Exec="..."` line, the escapes `_desktop_text` adds undone."""
    found = re.search(r'^Exec="((?:[^"\\]|\\.)*)"$', text, re.MULTILINE)
    return re.sub(r'\\(["`$\\])', r"\1", found[1]) if found else None


def _drop_retired_file(apps: pathlib.Path, old: Retired) -> None:
    """Remove the old `.desktop` file when it is the one an older window wrote and nothing else: its text is
    exactly what `_desktop_text` makes of its own Exec and the old display name. Someone else's file stays."""
    path = apps / old.desktop_id
    try:
        text = path.read_text()
    except OSError:
        return
    command = _exec_of(text)
    if command is not None and os.path.basename(command) == os.path.basename(old.command) \
            and text == _desktop_text(command, old.name):
        path.unlink(missing_ok=True)


def _take_key(run, qt: int, desktop_id: str, name: str) -> None:
    # kglobalaccel silently ignores keys for an action it does not know: a .desktop file written after it
    # started, or one `unregister` just dropped. Registering first is a no-op for one it knows.
    _call(run, "doRegister", str([desktop_id, "_launch", name, name]))
    _call(run, "setForeignShortcutKeys", str([desktop_id, "_launch", name, name]), f"[([{qt}, 0, 0, 0],)]")


def bind(key: str, command: str, name: str, desktop_id: str, run=None,
         apps_dir: pathlib.Path | None = None, legacy: Retired | None = None) -> None:
    """Run *command* on *key* from anywhere: write `<desktop_id>` and bind its `_launch`.

    A key held by anything but a dead khotkeys entry, this file or the `legacy` component is refused, never
    taken. The legacy component is released only once nothing else holds the key, and handed the key back when
    kglobalaccel does not give it to the new one, so the key works before, during and after the move.
    """
    run = run or DEFAULT_RUN
    qt = qt_key(key)
    apps = apps_dir or _apps_dir()
    path = apps / desktop_id
    text = _desktop_text(command, name)
    if not path.is_file() or path.read_text() != text:
        apps.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text)
        os.replace(tmp, path)
        if shutil.which("kbuildsycoca6"):  # so KService finds the file to launch
            try:
                run(["kbuildsycoca6"], capture_output=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired) as exc:
                # Uncaught, a slow rebuild under load ended the window before it mapped.
                raise KdeError(f"kbuildsycoca6: {exc}") from exc
    held = holders(qt, run)
    old_id = legacy.desktop_id if legacy else None
    for component, action in held:
        if component not in (desktop_id, DEAD_COMPONENT, old_id):
            raise KdeError(f"{key} is already {component}'s {action!r}")
    ours = (desktop_id, "_launch") in held
    released = [h for h in held if h[0] in (DEAD_COMPONENT, old_id)]
    for component, action in released:
        _call(run, "unregister", component, action)
    if not ours:
        _take_key(run, qt, desktop_id, name)
        if (desktop_id, "_launch") not in holders(qt, run):
            if legacy and any(h[0] == old_id for h in released):
                _take_key(run, qt, old_id, legacy.name)
            raise KdeError(f"kglobalaccel did not take {key} for {desktop_id}")
    if legacy:
        _drop_retired_file(apps, legacy)

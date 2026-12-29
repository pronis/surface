"""KWin scripts for the window on KDE: the twin of `hypr.py`.

Two jobs. `focus_nearest` raises a notification's app (below). `Session` places the
window itself, which runs as a native Wayland client on KDE and so, like on
Hyprland, cannot position itself, stay on top or learn where it is: a watcher
script keeps it above, out of the taskbar and the switcher, hands the focus back
when it maps, and reports every frame and each screen's work area to the window
over D-Bus (`callDBus`); `place` moves it, now or when it maps.

On Wayland an app raises its own window only with an xdg-activation token, which
a notification server hands it in the spec's `ActivationToken` signal before
`ActionInvoked`. Ours cannot mint one: the gateway that owns the notifications has
no surface, so a click invokes Thunderbird's action, Thunderbird opens the mail,
and KWin's focus-stealing prevention keeps its window behind. The compositor
itself is not bound by that rule, so a KWin script, loaded over D-Bus
(`org.kde.KWin /Scripting`), activates the window instead.

A KWin script cannot answer the `gdbus` call that ran it, so `focus_nearest`
cannot say whether a window was found; callers use it only for an app that took
the click, which is running and so has one. The watcher answers the only way a
script can: it calls the window's own D-Bus object.

The scripts are built with stdlib only (`gdbus`, which ships with GLib), so they
are testable without a display, like `hypr.py`; only `Session.start` imports `gi`.
`window/kwinfocuscheck.sh` and `window/kwinplacecheck.sh` run them against a real
KWin.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping

GDBUS = "gdbus"
# Patched by the tests; the same seam as `hypr.DEFAULT_RUN`.
DEFAULT_RUN = subprocess.run
TIMEOUT_S = 3.0
PLUGIN = "pronis-focus"


class KWinError(RuntimeError):
    """KWin could not be reached over the session bus, or refused the script."""


def active(env: Mapping[str, str] | None = None) -> bool:
    """True in a Plasma session, where org.kde.KWin answers on the session bus."""
    env = os.environ if env is None else env
    desktops = env.get("XDG_CURRENT_DESKTOP", "").split(":")
    return "KDE" in desktops and shutil.which(GDBUS) is not None


def _focus_js(pids: list[int]) -> str:
    for pid in pids:
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            raise KWinError(f"refusing to build a script from {pid!r}")
    rank = ", ".join(f"{pid}: {i}" for i, pid in enumerate(pids))
    # shortcut: a process with several windows gets whichever KWin lists first,
    # as on Hyprland. normalWindow leaves out panels, the desktop and popups.
    return (
        f"const rank = {{{rank}}}; let best = null, at = Infinity;\n"
        "for (const w of workspace.windowList()) {\n"
        "  const r = rank[w.pid];\n"
        "  if (w.normalWindow && r !== undefined && r < at) { best = w; at = r; }\n"
        "}\n"
        "if (best) { best.minimized = false; workspace.activeWindow = best; }\n"
    )


def _call(run, path: str, method: str, *args: str) -> str:
    try:
        done = run(
            [GDBUS, "call", "--session", "--dest", "org.kde.KWin", "--object-path", path,
             "--method", method, *args],
            capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise KWinError(str(exc)) from exc
    if done.returncode != 0:
        raise KWinError((done.stderr or "").strip() or f"gdbus exited {done.returncode}")
    return (done.stdout or "").strip()


def _run_script(code: str, plugin: str, run, script_dir: str | None) -> None:
    """Load `code` into KWin as `plugin`, replacing the script loaded under that name, and run it."""
    folder = script_dir or os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    path = os.path.join(folder, f"{plugin}.js")
    # KWin reads the file after `run` returns, so it stays; written whole, then renamed.
    with tempfile.NamedTemporaryFile("w", dir=folder, delete=False, suffix=".js") as out:
        out.write(code)
    os.replace(out.name, path)
    # The last call's script is still loaded under the name: loadScript refuses a
    # loaded name with -1, and unloading it right after `run` could beat its run.
    _call(run, "/Scripting", "org.kde.kwin.Scripting.unloadScript", plugin)
    # A script an older window loaded under its `hai-` id is still running in KWin until
    # unloaded; unloading an id nothing holds is a no-op.
    _call(run, "/Scripting", "org.kde.kwin.Scripting.unloadScript", plugin.replace("pronis-", "hai-", 1))
    reply = _call(run, "/Scripting", "org.kde.kwin.Scripting.loadScript", path, plugin)
    number = reply.strip("(),").split(",")[0].strip()
    if not number.lstrip("-").isdigit() or int(number) < 0:
        raise KWinError(f"KWin did not load the {plugin} script: {reply}")
    # `start` runs every loaded script that has not run, never `Script<n>.run`: KWin
    # numbers a script by how many are loaded, so after an unload the new one can be
    # given the number of one still loaded, and `run` reran that one instead (KWin 6.6).
    _call(run, "/Scripting", "org.kde.kwin.Scripting.start")


def focus_nearest(pids: list[int], run=None, script_dir: str | None = None) -> None:
    """Activate the normal window of the nearest process in `pids` (a notification's
    sender and its ancestors, nearest first), if KWin lists one."""
    if not pids:
        return
    _run_script(_focus_js(pids), PLUGIN, run or DEFAULT_RUN, script_dir)


# The window's object the watcher reports to, on the window's own bus connection.
OBJECT_PATH = "/pronis/window/Frames"
INTERFACE = "pronis.window.Frames"
NODE_XML = (f'<node><interface name="{INTERFACE}"><method name="Report">'
            '<arg type="s" name="json" direction="in"/></method></interface></node>')
WATCH_PLUGIN = "pronis-window-watch"
_UNIQUE_NAME = re.compile(r":[0-9]+\.[0-9]+")


def _pid(pid) -> int:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        raise KWinError(f"refusing to build a script from {pid!r}")
    return pid


def _ints(values, count: int) -> list[int]:
    values = list(values)
    if len(values) != count or not all(
            isinstance(v, int) and not isinstance(v, bool) for v in values):
        raise KWinError(f"refusing to build a script from {values!r}")
    return values


def _titles(titles) -> str:
    """`titles` as a JS array literal: JSON is one, and json.dumps escapes every quote."""
    titles = [titles] if isinstance(titles, str) else list(titles)
    if not titles or not all(isinstance(t, str) and t for t in titles):
        raise KWinError(f"refusing to match on the titles {titles!r}")
    return json.dumps(titles)


# A window is ours by pid and by its title's ending, as `hypr._find_lua` matches: the
# avatar's title gains the focused terminal's project in front, and the avatar and
# the notification stack share the pid.
_MINE_JS = (
    "function suffix(w) {\n"
    "  if (!w || w.pid !== pid) return null;\n"
    "  for (const t of titles) if (w.caption.endsWith(t)) return t;\n"
    "  return null;\n"
    "}\n"
    "function rect(r) { return [Math.round(r.x), Math.round(r.y), Math.round(r.width),"
    " Math.round(r.height)]; }\n"
)


def watch_js(pid: int, bus_name: str, titles) -> str:
    """The watcher: keeps `pid`'s windows titled `titles` above and out of the
    taskbar, pager and switcher, gives the focus back when one maps, and reports
    each one's frame and every screen's work area to `bus_name`."""
    if not isinstance(bus_name, str) or not _UNIQUE_NAME.fullmatch(bus_name):
        raise KWinError(f"refusing to report to {bus_name!r}")
    return (
        f"const pid = {_pid(pid)}, me = {json.dumps(bus_name)}, titles = {_titles(titles)};\n"
        + _MINE_JS
        + f"function send(data) {{ callDBus(me, {json.dumps(OBJECT_PATH)},"
        f" {json.dumps(INTERFACE)}, \"Report\", JSON.stringify(data)); }}\n"
        # A JSON string, not numbers: callDBus's numeric arguments never arrived.
        "function report(w) {\n"
        "  const t = suffix(w);\n"
        "  if (t !== null) send({kind: 'frame', title: t, frame: rect(w.frameGeometry)});\n"
        "}\n"
        "let said = '';\n"
        "function areas() {\n"
        "  const screens = workspace.screens.map(s => ({geometry: rect(s.geometry),\n"
        "    area: rect(workspace.clientArea(KWin.MaximizeArea, s, workspace.currentDesktop))}));\n"
        "  const now = JSON.stringify(screens);\n"
        "  if (now !== said) { said = now; send({kind: 'areas', screens: screens}); }\n"
        "}\n"
        # KWin has no work-area signal: a panel (a dock window) appearing on a new
        # screen after it, or moving, changes the area with no screen signal at all.
        "function dock(w) { if (w && w.dock) { w.frameGeometryChanged.connect(areas); areas(); } }\n"
        # KWin activates a native window as it maps, whatever the client asked:
        # an activated keep-above window drops a fullscreen video under it, and a
        # card would take the next sentence typed elsewhere. `before` is the window
        # that had the focus until this one took it.
        "let before = null, current = workspace.activeWindow;\n"
        # Which of these windows the owner is in, null for another app's. The page asks for it:
        # WebKit's `document.hasFocus()` said no while he typed there (2026-12-29).
        "let told;\n"
        "function active() {\n"
        "  const t = suffix(workspace.activeWindow);\n"
        "  if (t !== told) { told = t; send({kind: 'active', title: t}); }\n"
        "}\n"
        "workspace.windowActivated.connect(a => {\n"
        "  if (a !== current) { before = current; current = a; }\n"
        "  active();\n"
        "});\n"
        "function adopt(w, mapping) {\n"
        "  if (!w || w.pid !== pid) return;\n"
        "  const own = () => {\n"
        "    if (suffix(w) === null) return;\n"
        "    w.noBorder = true; w.keepAbove = true; w.skipTaskbar = true; w.skipPager = true;\n"
        "    w.skipSwitcher = true;\n"
        # KWin keeps a new window on the activity it was born on: the orb would
        # stay behind on that one, out of sight on every other (2026-12-11).
        "    w.activities = [];\n"
        "  };\n"
        "  own();\n"
        "  if (mapping && suffix(w) !== null && workspace.activeWindow === w && before && !before.deleted)\n"
        "    workspace.activeWindow = before;\n"
        "  w.frameGeometryChanged.connect(() => report(w));\n"
        "  w.captionChanged.connect(() => { own(); report(w); active(); });\n"
        "  report(w);\n"
        "}\n"
        "workspace.windowAdded.connect(w => { adopt(w, true); dock(w); });\n"
        "workspace.windowRemoved.connect(w => {\n"
        "  if (w.dock) areas();\n"
        "  const t = suffix(w);\n"
        "  if (t !== null) send({kind: 'frame', title: t, frame: null});\n"
        "});\n"
        "workspace.screensChanged.connect(areas);\n"
        "workspace.virtualScreenGeometryChanged.connect(areas);\n"
        "for (const w of workspace.windowList()) { adopt(w, false); dock(w); }\n"
        "areas();\n"
        "active();\n"
    )


def place_js(pid: int, x: int, y: int, size, title: str) -> str:
    """Move `pid`'s window titled `title` to (x, y) at `size`: now if KWin lists it,
    and every time it maps until the next placement replaces this script, since a
    hidden Wayland window is a new one to KWin when it is shown again."""
    x, y = _ints((x, y), 2)
    width, height = _ints(size, 2)
    return (
        f"const pid = {_pid(pid)}, titles = {_titles(title)};\n"
        + _MINE_JS
        + f"function put(w) {{ if (suffix(w) !== null) w.frameGeometry ="
        f" {{x: {x}, y: {y}, width: {width}, height: {height}}}; }}\n"
        "workspace.windowAdded.connect(put);\n"
        "for (const w of workspace.windowList()) put(w);\n"
    )


def parse_report(text: str):
    """The watcher's report as `("frame", title, (x, y, w, h) | None)`,
    `("active", title | None)` or `("areas", [((x, y, w, h) geometry, (x, y, w, h) area), ...])`; KWinError otherwise."""
    try:
        data = json.loads(text)
        if data["kind"] == "frame":
            frame = data["frame"]
            return "frame", str(data["title"]), None if frame is None else tuple(_ints(frame, 4))
        if data["kind"] == "active":
            return "active", None if data["title"] is None else str(data["title"])
        if data["kind"] == "areas":
            return "areas", [(tuple(_ints(s["geometry"], 4)), tuple(_ints(s["area"], 4)))
                             for s in data["screens"]]
    except (ValueError, KeyError, TypeError) as exc:
        raise KWinError(f"unreadable report: {exc}") from exc
    raise KWinError(f"unknown report kind: {data.get('kind')!r}")


class Session:
    """The window's side of the watcher, with `hypr`'s placement calls (`place`,
    `geometry`, `workarea`) answered from what the watcher last reported.

    `on_change(report)` runs on the GLib main loop after each report, with
    `parse_report`'s tuple: ("areas", ...) when a screen's work area is known or
    changed, ("frame", title, frame) when a window moved, mapped or went away,
    ("active", title) when the owner entered one of these windows or left it (None).
    """

    def __init__(self, titles, on_change=None, run=None, script_dir=None):
        self.titles = list(titles)
        self.on_change = on_change or (lambda _kind: None)
        self.run = run or DEFAULT_RUN
        self.script_dir = script_dir
        self.frames: dict[str, tuple[int, ...]] = {}
        self.screens: list[tuple[tuple[int, ...], tuple[int, ...]]] = []
        self.active: str | None = None
        self.locked = False
        self.kwin_owner = None
        self.conn = None

    def start(self) -> None:
        """Export the report object and load the watcher. KWinError if KWin is not there."""
        from gi.repository import Gio, GLib

        try:
            self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            owner = self.conn.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetNameOwner", GLib.Variant("(s)", ("org.kde.KWin",)), None,
                Gio.DBusCallFlags.NONE, int(TIMEOUT_S * 1000), None)
            self.kwin_owner = owner.unpack()[0]
            info = Gio.DBusNodeInfo.new_for_xml(NODE_XML).interfaces[0]
            self.conn.register_object(OBJECT_PATH, info, self._on_call, None, None)
            # A locked screen leaves the window active in KWin. KWin is Plasma's screen locker too.
            self.conn.signal_subscribe(
                self.kwin_owner, "org.freedesktop.ScreenSaver", "ActiveChanged", "/ScreenSaver", None,
                Gio.DBusSignalFlags.NONE, lambda *call: self.lock(call[5].unpack()[0]))
        except GLib.Error as exc:
            raise KWinError(exc.message) from exc
        _run_script(watch_js(os.getpid(), self.conn.get_unique_name(), self.titles),
                    WATCH_PLUGIN, self.run, self.script_dir)

    def _on_call(self, _conn, sender, _path, _iface, _method, params, invocation):
        invocation.return_value(None)
        if sender != self.kwin_owner:  # the session bus is open to every process of the owner's
            return
        try:
            self.on_change(self.take(params.unpack()[0]))
        except KWinError as exc:
            print(f"window: {exc}", file=sys.stderr)

    def take(self, text: str):
        """Fold one report into the cache; the report."""
        report = parse_report(text)
        if report[0] == "frame":
            _kind, title, frame = report
            if frame is None:
                self.frames.pop(title, None)
            else:
                self.frames[title] = frame
        elif report[0] == "active":
            self.active = report[1]
        else:
            self.screens = report[1]
        return report

    def lock(self, locked: bool) -> None:
        self.locked = locked
        self.on_change(("active", self.active))

    def is_in(self, title: str) -> bool:
        """Whether the owner is in the window titled `title` now, at an unlocked screen."""
        return self.active == title and not self.locked

    def place(self, pid: int, x: int, y: int, size, title: str) -> bool:
        """Always True: the script itself waits for the window to map."""
        _run_script(place_js(pid, x, y, size, title), f"pronis-window-place-{self.titles.index(title)}",
                    self.run, self.script_dir)
        return True

    def geometry(self, _pid: int, title: str):
        """(x, y, w, h) of the window titled `title`, or None while it is not mapped."""
        return self.frames.get(title)

    def workarea(self, geometry):
        """The work area of the screen at `geometry` (GDK's monitor, in the same logical
        pixels), or None before the watcher reported one."""
        for screen, area in self.screens:
            if screen == tuple(geometry):
                return area
        return None


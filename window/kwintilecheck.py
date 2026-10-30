"""`Placement.pin` against a real KWin: run by `kwintilecheck.sh` as the session app
of a private virtual kwin_wayland with Xwayland, so this window is the same kind of
X11 client the avatar is on the KDE desktop.

KWin snaps a window dragged to a screen edge into a tile, and maximises one dragged
to the top, only while it reads the window as resizable (`Window::
checkQuickTilingMaximizationZones` is called behind `isResizable()`, KWin 6.6). A
drag cannot be driven in a virtual KWin, so the check reads that predicate itself,
through a KWin script, at each step: pinned, unpinned for the grip, pinned again.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
import kwin  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402
from placement import Placement  # noqa: E402
from shared import MIN_DASHBOARD  # noqa: E402

TITLE = "kwintilecheck"
# A cockpit size, as the grip and fullscreen only unpin a cockpit: below the floor
# `unpin` publishes, KWin grows the window to it once it catches up, which under
# the gate's parallel load it did before the probe read the size.
SIZE = (MIN_DASHBOARD[0] + 80, MIN_DASHBOARD[1] + 60)
LOG = os.environ["KWIN_LOG"]
SETTLE_S = 0.5
PROBE_JS = (
    f"for (const w of workspace.windowList()) if (w.caption == {json.dumps(TITLE)}) "
    "print('TILEPROBE ' + JSON.stringify({resizable: w.resizeable, maximizable: w.maximizable, "
    "size: [w.clientGeometry.width, w.clientGeometry.height]}));\n"
)


def probe(folder):
    """KWin's view of the window, read from the line its script prints to KWin's log."""
    seen = open(LOG).read().count("TILEPROBE")
    path = os.path.join(folder, "probe.js")
    with open(path, "w") as out:
        out.write(PROBE_JS)
    run = kwin.DEFAULT_RUN
    kwin._call(run, "/Scripting", "org.kde.kwin.Scripting.unloadScript", "tileprobe")
    reply = kwin._call(run, "/Scripting", "org.kde.kwin.Scripting.loadScript", path, "tileprobe")
    number = reply.strip("(),").split(",")[0].strip()
    kwin._call(run, f"/Scripting/Script{number}", "org.kde.kwin.Script.run")
    for _ in range(50):
        lines = [ln for ln in open(LOG).read().splitlines() if "TILEPROBE" in ln]
        if len(lines) > seen:
            return json.loads(lines[-1].split("TILEPROBE ", 1)[1])
        time.sleep(0.1)
    raise SystemExit("FAIL: KWin never answered the probe")


def main():
    win = Gtk.Window(title=TITLE)
    win.set_decorated(False)
    win.set_resizable(True)  # as hai_window.main builds the avatar
    win.set_size_request(*SIZE)
    win.set_default_size(*SIZE)
    state = SimpleNamespace(
        args=SimpleNamespace(monitor=-1), cover=None, minimised=None, cinny=None,
        card_metrics=None,
        ui={"level": 1, "inset": (16, 16), "size": SIZE, "full": False, "dragged": False})
    placement = Placement(win, state, False, SIZE)
    folder = tempfile.mkdtemp()
    failures = []

    def step(name, act, resizable):
        act()
        # Hints reach KWin through Xwayland and GTK's own idle, so let both run.
        end = time.monotonic() + SETTLE_S
        while time.monotonic() < end:
            Gtk.main_iteration_do(False)
        seen = probe(folder)
        ok = seen["resizable"] is resizable and (resizable or seen["maximizable"] is False)
        sized = seen["size"] == list(SIZE)
        print(f"{'ok' if ok and sized else 'FAIL'}: {name}: {seen}")
        if not (ok and sized):
            failures.append(name)

    def run(*_):
        step("pinned at placement", placement.anchor, False)
        step("unpinned for the grip", placement.unpin, True)
        step("pinned again on the next press", lambda: placement.pin(SIZE), False)
        Gtk.main_quit()
        return False

    win.connect("map-event", lambda *_: GLib.timeout_add(300, run) and False)
    win.show_all()
    Gtk.main()
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

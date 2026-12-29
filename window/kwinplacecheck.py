"""`Placement` on KDE against a real KWin: run by `kwinplacecheck.sh` as the session
app of a private virtual kwin_wayland, so this window is the same native Wayland
client the avatar is on the KDE desktop, placed by `kwin.Session`'s scripts.

It grades, from KWin's own view of the windows (a probe script prints it to KWin's
log): the window lands at its anchor in the work area's top right although the
placement was asked before it mapped; KWin keeps it above, borderless and out of the
taskbar, and leaves the focus with the window that had it; pinned, KWin reads it as
not resizable, so a drag to a screen edge never tiles it, and unpinned for the grip
it is; a window moved by KWin (a drag) becomes the anchor at the next resize; a hide
and show comes back at the anchor, and so does the orb closed from a fullscreen cockpit;
the notification stack lands beside the orb.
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
from pick_path import program_name  # noqa: E402
from placement import Placement  # noqa: E402
from shared import MIN_DASHBOARD, TITLE, TOAST_TITLE, anchored  # noqa: E402

# A cockpit size, as the grip and fullscreen only unpin a cockpit: below the floor
# `unpin` publishes, KWin grows the window to it once it catches up.
SIZE = (MIN_DASHBOARD[0] + 80, MIN_DASHBOARD[1] + 60)
GROWN = (SIZE[0] + 40, SIZE[1] + 20)
ORB = (120, 188)
INSET = (16, 16)
SCREEN = (1200, 800)  # kwinplacecheck.sh's virtual output
OTHER = "kwinplacecheck other window"
LOG = os.environ["KWIN_LOG"]
SETTLE_S = 0.6
PROBE_JS = (
    "const out = {};\n"
    "for (const w of workspace.windowList()) out[w.caption] = {frame: [w.frameGeometry.x,"
    " w.frameGeometry.y, w.frameGeometry.width, w.frameGeometry.height], resizable: w.resizeable,"
    " above: w.keepAbove, noBorder: w.noBorder, skipTaskbar: w.skipTaskbar,"
    " active: workspace.activeWindow === w};\n"
    "print('PLACEPROBE ' + JSON.stringify(out));\n"
)
MOVE_JS = (
    "for (const w of workspace.windowList()) if (w.caption.endsWith({title})) {{\n"
    "  const f = w.frameGeometry;\n"
    "  w.frameGeometry = {{x: f.x - 200, y: f.y + 50, width: f.width, height: f.height}};\n"
    "}}\n"
)


def kwin_script(folder, name, code):
    kwin._run_script(code, name, kwin.DEFAULT_RUN, folder)


def settle(seconds=SETTLE_S):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        Gtk.main_iteration_do(False)


def probe(folder):
    """Every window as KWin sees it, keyed by title, from the line the probe prints."""
    seen = open(LOG).read().count("PLACEPROBE")
    kwin_script(folder, "placeprobe", PROBE_JS)
    for _ in range(50):
        settle(0.1)
        lines = [ln for ln in open(LOG).read().splitlines() if "PLACEPROBE" in ln]
        if len(lines) > seen:
            return json.loads(lines[-1].split("PLACEPROBE ", 1)[1])
    raise SystemExit("FAIL: KWin never answered the probe")


def probe_until(folder, ok, seconds=20):
    """Probe until `ok(seen)` holds or the deadline passes, and return the last answer: under
    the gate's strace a window shown again was not yet in KWin's list a fixed second later
    (2026-12-02)."""
    end = time.monotonic() + seconds
    seen = probe(folder)
    while not ok(seen) and time.monotonic() < end:
        settle(0.3)
        seen = probe(folder)
    return seen


def main():
    failures = []

    def grade(name, ok, seen):
        print(f"{'ok' if ok else 'FAIL'}: {name}: {seen}")
        if not ok:
            failures.append(name)

    # The window that has the focus when the avatar maps: it must keep it.
    other = Gtk.Window(title=OTHER)
    other.set_default_size(400, 300)
    other.show_all()
    settle(1.0)

    session = kwin.Session((TITLE, TOAST_TITLE))
    session.start()
    win = Gtk.Window(title=TITLE)
    win.set_decorated(False)
    win.set_resizable(True)  # as window.main builds the avatar
    win.set_focus_on_map(False)
    win.set_size_request(*SIZE)
    win.set_default_size(*SIZE)
    state = SimpleNamespace(
        args=SimpleNamespace(monitor=-1), cover={"hidden": False}, minimised=None, cinny=None,
        card_metrics={"width": 320, "gap": 12, "k": 1},
        ui={"level": 1, "inset": INSET, "size": SIZE, "full": False, "dragged": False})
    placement = Placement(win, state, False, SIZE, session)
    folder = tempfile.mkdtemp()
    placement.anchor()  # before the map, as window.main asks
    win.connect("map-event", placement.anchor)
    win.show_all()
    settle(1.5)

    area = placement.workarea()
    grade("the work area came from KWin", session.screens != [] and area is not None, session.screens)
    want = [*anchored(area, SIZE, INSET), *SIZE]

    def avatar(seen):
        return next((v for k, v in seen.items() if k.endswith(TITLE)), None)

    seen = probe_until(folder, lambda s: (avatar(s) or {}).get("frame") == want)
    mine = avatar(seen)
    grade("placed at the anchor though asked before the map",
          mine is not None and mine["frame"] == want, (want, mine))
    grade("above, borderless, out of the taskbar",
          mine is not None and mine["above"] and mine["noBorder"] and mine["skipTaskbar"], mine)
    grade("the focus stayed with the other window",
          mine is not None and not mine["active"] and seen.get(OTHER, {}).get("active"), seen)
    grade("KWin says the owner is not in the window", not session.is_in(TITLE), session.active)
    activate = "for (const w of workspace.windowList()) if (w.caption.endsWith({t})) workspace.activeWindow = w;"
    kwin_script(folder, "enter", activate.format(t=json.dumps(TITLE)))
    settle()
    grade("KWin says he is in it once it has the focus", session.is_in(TITLE), session.active)
    kwin_script(folder, "leave", activate.format(t=json.dumps(OTHER)))
    settle()
    grade("and no longer once he left", not session.is_in(TITLE), session.active)
    grade("pinned: KWin will not tile it", mine is not None and mine["resizable"] is False, mine)
    grade("the frame reported back is KWin's", session.geometry(0, TITLE) == tuple(want),
          session.geometry(0, TITLE))

    placement.unpin()
    settle()
    mine = probe_until(folder, lambda s: (s.get(win.get_title()) or {}).get("resizable") is True)[win.get_title()]
    grade("unpinned for the grip: resizable", mine["resizable"] is True, mine)
    placement.pin(SIZE)
    settle()

    # A drag is KWin moving the window; the next resize keeps the dragged corner.
    kwin_script(folder, "placemove", MOVE_JS.format(title=json.dumps(TITLE)))
    settle()
    dragged = session.geometry(0, TITLE)
    state.ui["dragged"] = True
    placement.resize_to(GROWN)
    settle(1.0)
    want = [dragged[0] + dragged[2] - GROWN[0], dragged[1], *GROWN]
    mine = probe_until(folder, lambda s: (s.get(win.get_title()) or {}).get("frame") == want)[win.get_title()]
    grade("a dragged window is the new anchor at the next resize", mine["frame"] == want,
          (want, mine["frame"]))

    win.hide()
    settle()
    win.show_all()
    settle(1.0)
    mine = probe_until(folder, lambda s: (s.get(win.get_title()) or {}).get("frame") == want).get(win.get_title())
    grade("a hide and show comes back at the anchor", mine is not None and mine["frame"] == want,
          (want, mine))

    # Down from the cockpit to the orb, as closing it does: the live window kept the
    # cockpit's left edge (2026-11-25), KWin holding it to the cockpit's pinned width.
    state.ui["level"] = 0
    placement.resize_to(ORB)
    settle(1.0)
    want = [*anchored(placement.workarea(), ORB, state.ui["inset"]), *ORB]
    mine = probe_until(folder, lambda s: (s.get(win.get_title()) or {}).get("frame") == want)[win.get_title()]
    grade("shrunk to the orb, it stays at the anchor", mine["frame"] == want, (want, mine["frame"]))

    # Closed from a fullscreen cockpit, as the owner's saved F11 opens it: KWin put back
    # the frame it saved before the fullscreen, the cockpit's, after the orb's
    # placement, and the orb kept the cockpit's left edge (2026-12-09).
    placement.zoom = lambda _width: None  # no web views here
    placement.dashboard_target = lambda: GROWN
    state.ui["level"] = 1
    placement.resize_to(GROWN)
    settle(1.0)
    placement.set_full(True)
    settle(1.0)
    placement.set_full(False)
    state.ui["level"] = 0
    placement.resize_to(ORB)
    settle(1.5)
    want = [*anchored(placement.workarea(), ORB, state.ui["inset"]), *ORB]
    mine = probe_until(folder, lambda s: (s.get(win.get_title()) or {}).get("frame") == want)[win.get_title()]
    grade("closed from fullscreen, the orb stays at the anchor", mine["frame"] == want,
          (want, mine["frame"]))

    # Opened from the orb with F11 saved, in `show`'s own order and with no pause
    # between: the resize to the cockpit pins its size, then the fullscreen asks at once.
    state.ui["level"] = 1
    placement.resize_to(GROWN)
    placement.set_full(True)
    settle(2.0)
    screen = [0, 0, *SCREEN]
    mine = probe_until(folder, lambda s: (s.get(win.get_title()) or {}).get("frame") == screen)[win.get_title()]
    grade("opened from the orb with F11 saved, it fills the screen", mine["frame"] == screen,
          (screen, mine["frame"]))
    placement.set_full(False)
    state.ui["level"] = 0
    placement.resize_to(ORB)
    settle(1.5)

    stack = Gtk.Window(title=TOAST_TITLE)
    stack.set_decorated(False)
    stack.set_focus_on_map(False)
    card = Gtk.Box()
    card.set_size_request(320, 120)
    stack.add(card)
    stack.show_all()
    placement.place_beside_compositor(stack)
    settle(1.0)

    def beside(seen):
        toast, orb = seen.get(TOAST_TITLE), seen.get(win.get_title())
        return (toast is not None and orb is not None and toast["frame"][0] + toast["frame"][2] <= orb["frame"][0]
                and toast["frame"][2] == 320 and not toast["active"])

    seen = probe_until(folder, beside)
    grade("the stack sits beside the orb, left of it", beside(seen),
          (seen.get(TOAST_TITLE), seen.get(win.get_title())))

    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    GLib.set_prgname(program_name())
    main()

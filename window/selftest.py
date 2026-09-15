#!/usr/bin/env python3
"""Grades the always-on window on a virtual display, from the outside.

Launched by check.sh with DISPLAY pointing at an Xvfb screen. Everything runs
in this one process — the static server the page loads from, the window, and
the xprop/xdotool probes — because a sandboxed call gets its own network
namespace and cannot reach a server started anywhere else.

Asserted: the window exists, carries _NET_WM_STATE_ABOVE and
_NET_WM_STATE_SKIP_TASKBAR, asks for no decorations, sits margin-in from the
top-right corner of the screen, and paints a non-blank frame of the avatar page.
There is no window manager under Xvfb, so these are the properties the window
sets on itself — which is exactly what a WM would read.
"""

from __future__ import annotations

import functools
import http.server
import importlib.util
import os
import pathlib
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

_SPEC = importlib.util.spec_from_file_location(
    "hai_window", pathlib.Path(__file__).resolve().parent / "hai_window.py"
)
hai_window = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(hai_window)  # imports gi lazily, so this needs no display

TITLE = "HAI OS avatar"
#: The closed window: an orb over its dock, which is the only size it has when
#: it is not the cockpit. `ORB_BOTTOM` is where the canvas ends inside it — the
#: line clicks above and below have to land on opposite sides of.
SIZE = (240, round(240 * hai_window.FACE_RATIO) + hai_window.DOCK_STRIP)
ORB_BOTTOM = SIZE[1] - hai_window.DOCK_STRIP
MARGIN = 24
DASHBOARD_SIZE = (1280, 800)
# A 320x320 PNG of a flat colour lands well under this; the avatar's own shots
# are 11-14 KB.
SHOT_FLOOR = 3000
# Software-rendered WebKit2+Xvfb, not chrome-headless: a real 1280x800 cockpit
# frame here measured ~12KB (2026-09-05), not the hundreds-of-KB a GPU-composited
# browser would produce, so the "big PNG = real render" heuristic doesn't apply.
# Same floor as the avatar shot above, which sits well under both measured sizes.
DASHBOARD_SHOT_FLOOR = SHOT_FLOOR


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def prop(wid, name):
    out = run("xprop", "-id", wid, name).stdout.strip()
    return None if not out or "not found" in out else out


def toplevels():
    """Mapped windows carrying our title *and* an _NET_WM_STATE — the toplevel."""
    ids = run("xdotool", "search", "--onlyvisible", "--name", TITLE).stdout.split()
    return [wid for wid in ids if prop(wid, "_NET_WM_STATE")]


def geometry(wid):
    out = run("xdotool", "getwindowgeometry", "--shell", wid).stdout
    pairs = (line.split("=", 1) for line in out.splitlines() if "=" in line)
    return {k: int(v) for k, v in pairs if v.lstrip("-").isdigit()}


def painted(shot):
    """True once `shot` holds a frame — existing is not the same as written.

    `savev` creates the file and then fills it, so a poll that only asked
    whether it existed graded a 0-byte PNG as a blank render, at random.
    """
    return shot.exists() and shot.stat().st_size > 0


def check(ok, message):
    if not ok:
        raise AssertionError(message)
    print(f"ok {message}")


def start_window_manager():
    """Run KWin on this virtual display, or None where it cannot.

    Without a window manager the X server grants every move and resize
    verbatim, and the placement bugs that matter here are all a window
    manager's clamping: a move is clamped against the size and the minimum-size
    hint the manager currently knows, which is what left the orb at screen
    width minus the cockpit's width after a close. KWin is what this box runs,
    so it is what grades the anchor.
    """
    if not (shutil.which("kwin_x11") and shutil.which("dbus-run-session")):
        return None
    wm = subprocess.Popen(
        ["dbus-run-session", "--", "kwin_x11"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 20
    while time.time() < deadline and wm.poll() is None:
        # _NET_SUPPORTING_WM_CHECK on the root window is the manager saying it
        # has taken the screen; sleeping a fixed few seconds instead raced it.
        if "window id" in run("xprop", "-root", "_NET_SUPPORTING_WM_CHECK").stdout:
            return wm
        time.sleep(0.5)
    wm.terminate()
    return None


def main():
    here = pathlib.Path(__file__).resolve().parent
    shots = here / "shots"
    shots.mkdir(exist_ok=True)
    shot = shots / "window.png"
    dashboard_shot = shots / "window-dashboard.png"
    for f in (shot, dashboard_shot):
        if f.exists():
            f.unlink()

    wm = start_window_manager()
    print(f"ok window manager: {'kwin_x11' if wm else 'none (moves are granted verbatim)'}")

    socketserver.TCPServer.allow_reuse_address = True
    # `cockpit/` as the document root, which is what `hai-cockpit.service`
    # serves — not the repo root. Both resolve `/avatar/index.html` (through
    # the `cockpit/avatar` symlink), but only the repo root also resolves
    # `/cockpit/index.html`, and grading against that layout is what let the
    # window ship deriving a cockpit URL that 404s in the real one.
    handler = functools.partial(QuietHandler, directory=str(here.parent / "cockpit"))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = (f"http://127.0.0.1:{httpd.server_address[1]}/avatar/index.html"
           "?state=speaking&toast=Selftest+notification")

    # The window saves the cockpit's size on every configure-event; point it at
    # this run's own file so the check proves the write without touching
    # ~/.local/state/hai/window.json.
    state_file = pathlib.Path(tempfile.mkdtemp(prefix="hai-window-state-")) / "window.json"
    log = tempfile.TemporaryFile("w+")
    proc = subprocess.Popen(
        [
            sys.executable, str(here / "hai_window.py"),
            "--url", url,
            "--size", f"{SIZE[0]}x{SIZE[1]}",
            "--margin", str(MARGIN),
            "--dashboard-size", f"{DASHBOARD_SIZE[0]}x{DASHBOARD_SIZE[1]}",
            "--screenshot", str(shot),
            "--exit-after", "120",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=dict(
            os.environ,
            GDK_BACKEND="x11",
            WEBKIT_DISABLE_COMPOSITING_MODE="1",
            WEBKIT_DISABLE_DMABUF_RENDERER="1",
            HAI_WINDOW_STATE=str(state_file),
        ),
    )

    def tail():
        log.flush()
        log.seek(0)
        return log.read()[-2000:]

    try:
        wid = None
        deadline = time.time() + 60
        while time.time() < deadline and proc.poll() is None:
            found = toplevels()
            if found:
                wid = found[0]
                break
            time.sleep(0.5)
        check(wid is not None, f"window {TITLE!r} mapped on the virtual display")

        state = prop(wid, "_NET_WM_STATE")
        check("_NET_WM_STATE_ABOVE" in state, f"always on top: {state.split('=', 1)[1].strip()}")
        check("_NET_WM_STATE_SKIP_TASKBAR" in state, "skips the taskbar")

        motif = prop(wid, "_MOTIF_WM_HINTS")
        check(motif is not None, "asks for decorations explicitly (_MOTIF_WM_HINTS set)")
        fields = [int(f, 0) for f in motif.split("=", 1)[1].split(",")]
        check(fields[0] & 0x2 and fields[2] == 0, f"undecorated: {motif.split('=', 1)[1].strip()}")

        screen_w, screen_h = (int(n) for n in run("xdotool", "getdisplaygeometry").stdout.split())

        def check_anchor(size, where, inset=(MARGIN, MARGIN)):
            """The window is where `anchored` says it should be, at `size`.

            Asserted after every transition, not only at startup: the anchor
            held on the first frame and then walked across the screen on each
            resize, because the placement re-derived it from the size GTK
            reported — which is the size the window just *left*. There is no
            window manager here, so the work area is the whole screen.
            """
            g = geometry(wid)
            want = hai_window.anchored((0, 0, screen_w, screen_h), size, inset)
            check(
                (g["X"], g["Y"]) == want,
                f"{where} stayed anchored: {g['WIDTH']}x{g['HEIGHT']}+{g['X']}+{g['Y']} "
                f"(want +{want[0]}+{want[1]})",
            )

        check_anchor(SIZE, f"the closed window on a {screen_w}x{screen_h} screen")

        deadline = time.time() + 60
        while time.time() < deadline and proc.poll() is None and not painted(shot):
            time.sleep(0.5)
        check(shot.exists(), "the page finished loading (screenshot written)")
        size = shot.stat().st_size
        check(size > SHOT_FLOOR, f"window painted a non-blank frame: {shot} {size}B")

        # The page's ?toast= fired one notification at load. It opens beside the
        # window, not over it, on the side with room: the window sits in the
        # top-right corner, so that is its left, its middle on the ring's centre.
        toast_ids = []
        deadline = time.time() + 5
        while time.time() < deadline and not toast_ids:
            toast_ids = run("xdotool", "search", "--onlyvisible", "--name",
                            hai_window.TOAST_TITLE).stdout.split()
            time.sleep(0.2)
        check(bool(toast_ids), "the notification opened a popup of its own")
        t, g = geometry(toast_ids[0]), geometry(wid)
        check(
            t["X"] + t["WIDTH"] + hai_window.TOAST_GAP == g["X"]
            and abs(t["Y"] + t["HEIGHT"] / 2 - (g["Y"] + g["WIDTH"] * hai_window.ORB_CENTRE)) <= 1,
            f"the toast sits on the orb's left, level with its centre: "
            f"{t['WIDTH']}x{t['HEIGHT']}+{t['X']}+{t['Y']} beside +{g['X']}+{g['Y']}",
        )
        if shutil.which("import"):
            run("import", "-window", "root", str(shots / "window-toast.png"))

        # Two states, and the clicks between them. The handler lives on the
        # WebKit view rather than in the page, so a synthetic X click is the
        # only way to exercise it.
        def click(offset):
            g = geometry(wid)
            run("xdotool", "mousemove", "--sync",
                str(g["X"] + g["WIDTH"] // 2), str(g["Y"] + offset), "click", "1")

        def wait_for(size):
            deadline = time.time() + 60
            while time.time() < deadline and proc.poll() is None:
                g = geometry(wid)
                if (g["WIDTH"], g["HEIGHT"]) == size:
                    return g
                time.sleep(0.5)
            return geometry(wid)

        # Below the orb is the dock's own form, and a click there belongs to it.
        # The window used to treat every click at this size as "grow me", which
        # is why the compose box could not be clicked into at all.
        click(ORB_BOTTOM + 30)
        time.sleep(2)
        g = geometry(wid)
        check(
            (g["WIDTH"], g["HEIGHT"]) == SIZE,
            f"a click in the dock stayed in the dock: {g['WIDTH']}x{g['HEIGHT']}",
        )
        check(
            not dashboard_shot.exists(),
            "a click in the dock did not load the cockpit",
        )

        # On the orb: straight to the cockpit, with no size in between.
        click(30)
        g = wait_for(DASHBOARD_SIZE)
        check(
            (g["WIDTH"], g["HEIGHT"]) == DASHBOARD_SIZE,
            f"a click on the orb opened the cockpit: {g['WIDTH']}x{g['HEIGHT']}",
        )
        check_anchor(DASHBOARD_SIZE, "the cockpit")

        deadline = time.time() + 60
        while time.time() < deadline and proc.poll() is None and not painted(dashboard_shot):
            time.sleep(0.5)
        check(
            dashboard_shot.exists(), "the cockpit finished loading (dashboard screenshot written)"
        )
        dsize = dashboard_shot.stat().st_size
        check(
            dsize > DASHBOARD_SHOT_FLOOR,
            f"window painted the cockpit, not a blank frame: {dashboard_shot} {dsize}B",
        )

        # The size the cockpit opened at is the one the grip persists, so this
        # is the resize gesture's storage path end to end minus the pointer
        # grab, which no headless display can drive.
        saved = hai_window.read_window_size(state_file)
        check(
            saved == DASHBOARD_SIZE,
            f"the cockpit's size was saved for next time: {saved}",
        )

        # Escape closes it, and is where the old placement was worst: it
        # re-derived the position from the 1280-wide cockpit and left the small
        # window at mid-screen. One press, one step — WebKitGTK hands the key
        # back to the toplevel, so the window used to see this twice.
        run("xdotool", "windowfocus", wid)
        run("xdotool", "key", "--clearmodifiers", "Escape")
        g = wait_for(SIZE)
        check(
            (g["WIDTH"], g["HEIGHT"]) == SIZE,
            f"Escape closed the cockpit back to the orb and its dock: "
            f"{g['WIDTH']}x{g['HEIGHT']}",
        )
        check_anchor(SIZE, "the window it closed back to")

        # Dropped somewhere else, it comes back to *there*, not to the corner:
        # the orb is a drag handle, and the anchor is wherever it was let go.
        # A window manager clamps a move against the size it currently knows,
        # so this leg is only meaningful with one running — without it the X
        # server grants every move verbatim and the bug it grades cannot
        # happen at all.
        start = geometry(wid)
        run("xdotool", "mousemove", "--sync",
            str(start["X"] + start["WIDTH"] // 2), str(start["Y"] + 30), "mousedown", "1")
        for step in (40, 160, 320, 460):
            run("xdotool", "mousemove", "--sync",
                str(start["X"] + start["WIDTH"] // 2 - step), str(start["Y"] + 30 + step // 2))
            time.sleep(0.1)
        run("xdotool", "mouseup", "1")
        time.sleep(2)
        dropped = geometry(wid)
        check(
            (dropped["X"], dropped["Y"]) != (start["X"], start["Y"]),
            f"the orb is a drag handle: {dropped['X']}+{dropped['Y']} (was "
            f"{start['X']}+{start['Y']})",
        )
        run("xdotool", "mousemove", "--sync",
            str(dropped["X"] + dropped["WIDTH"] // 2), str(dropped["Y"] + 30), "click", "1")
        wait_for(DASHBOARD_SIZE)
        # The drop is the new anchor, and the anchor is still clamped to the
        # screen: a 1280-wide cockpit on a 1280-wide screen has one x it can
        # have, whatever corner it is measured from.
        drop_inset = (screen_w - (dropped["X"] + dropped["WIDTH"]), dropped["Y"])
        check_anchor(DASHBOARD_SIZE, "the cockpit opened from the drop", drop_inset)
        run("xdotool", "windowfocus", wid)
        run("xdotool", "key", "--clearmodifiers", "Escape")
        g = wait_for(SIZE)
        check(
            (g["X"], g["Y"], g["WIDTH"]) == (dropped["X"], dropped["Y"], dropped["WIDTH"]),
            f"it closed back to where it was dropped: {g['WIDTH']}x{g['HEIGHT']}+{g['X']}+{g['Y']} "
            f"(want +{dropped['X']}+{dropped['Y']})",
        )
    except AssertionError as exc:
        print(f"FAIL: {exc}\n--- window log\n{tail()}", file=sys.stderr)
        return 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        httpd.shutdown()
        log.close()
        if wm is not None:
            wm.terminate()
            try:
                wm.wait(timeout=10)
            except subprocess.TimeoutExpired:
                wm.kill()

    print(
        "OK: always-on window — above, undecorated, skip-taskbar, painted, "
        "dock clicks stay in the dock, orb -> cockpit -> orb, "
        "anchored top-right at every size, and back to wherever it was dropped"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

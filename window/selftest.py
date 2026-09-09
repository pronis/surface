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
SIZE = (320, 320)
MARGIN = 24
DOCK_SIZE = (340, 360)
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


def main():
    here = pathlib.Path(__file__).resolve().parent
    shots = here / "shots"
    shots.mkdir(exist_ok=True)
    shot = shots / "window.png"
    dock_shot = shots / "window-dock.png"
    dashboard_shot = shots / "window-dashboard.png"
    for f in (shot, dock_shot, dashboard_shot):
        if f.exists():
            f.unlink()

    socketserver.TCPServer.allow_reuse_address = True
    # `cockpit/` as the document root, which is what `hai-cockpit.service`
    # serves — not the repo root. Both resolve `/avatar/index.html` (through
    # the `cockpit/avatar` symlink), but only the repo root also resolves
    # `/cockpit/index.html`, and grading against that layout is what let the
    # window ship deriving a cockpit URL that 404s in the real one.
    handler = functools.partial(QuietHandler, directory=str(here.parent / "cockpit"))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/avatar/index.html?state=speaking"

    log = tempfile.TemporaryFile("w+")
    proc = subprocess.Popen(
        [
            sys.executable, str(here / "hai_window.py"),
            "--url", url,
            "--size", f"{SIZE[0]}x{SIZE[1]}",
            "--margin", str(MARGIN),
            "--dock-size", f"{DOCK_SIZE[0]}x{DOCK_SIZE[1]}",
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

        def check_anchor(size, where):
            """The window is where `anchored` says it should be, at `size`.

            Asserted after every transition, not only at startup: the anchor
            held on the first frame and then walked across the screen on each
            resize, because the placement re-derived it from the size GTK
            reported — which is the size the window just *left*. There is no
            window manager here, so the work area is the whole screen.
            """
            g = geometry(wid)
            want = hai_window.anchored((0, 0, screen_w, screen_h), size, (MARGIN, MARGIN))
            check(
                (g["X"], g["Y"]) == want,
                f"{where} stayed anchored: {g['WIDTH']}x{g['HEIGHT']}+{g['X']}+{g['Y']} "
                f"(want +{want[0]}+{want[1]})",
            )

        check_anchor(SIZE, f"the idle orb on a {screen_w}x{screen_h} screen")

        deadline = time.time() + 60
        while time.time() < deadline and proc.poll() is None and not painted(shot):
            time.sleep(0.5)
        check(shot.exists(), "the page finished loading (screenshot written)")
        size = shot.stat().st_size
        check(size > SHOT_FLOOR, f"window painted a non-blank frame: {shot} {size}B")

        # Three states, and the clicks that walk between them. The handler
        # lives on the WebKit view rather than in the page, so a synthetic X
        # click is the only way to exercise it.
        #
        # First click: the orb grows into the dock — same page, same socket,
        # no load. A window that reloaded here would drop the conversation.
        def click_orb():
            g = geometry(wid)
            # The top of the window is the orb at every size; the dock's own
            # input sits below it and must keep its own clicks.
            run("xdotool", "mousemove", "--sync",
                str(g["X"] + g["WIDTH"] // 2), str(g["Y"] + 30), "click", "1")

        def wait_for(size):
            deadline = time.time() + 60
            while time.time() < deadline and proc.poll() is None:
                g = geometry(wid)
                if (g["WIDTH"], g["HEIGHT"]) == size:
                    return g
                time.sleep(0.5)
            return geometry(wid)

        click_orb()
        g = wait_for(DOCK_SIZE)
        check(
            (g["WIDTH"], g["HEIGHT"]) == DOCK_SIZE,
            f"a click on the orb opened the dock: {g['WIDTH']}x{g['HEIGHT']}",
        )
        check_anchor(DOCK_SIZE, "the dock")
        check(
            not dashboard_shot.exists(),
            "the dock is the same page grown, not the cockpit loaded early",
        )
        deadline = time.time() + 30
        while time.time() < deadline and proc.poll() is None and not painted(dock_shot):
            time.sleep(0.5)
        check(dock_shot.exists(), f"the dock painted ({dock_shot})")
        check(
            dock_shot.stat().st_size > SHOT_FLOOR,
            f"the dock is a real frame, not a blank one: {dock_shot.stat().st_size}B",
        )

        # Second click, same place: the dock's own button is what the owner
        # would use, and it reaches the window over the same seam this does.
        click_orb()

        deadline = time.time() + 60
        while time.time() < deadline and proc.poll() is None:
            g = geometry(wid)
            if g["WIDTH"] == DASHBOARD_SIZE[0] and g["HEIGHT"] == DASHBOARD_SIZE[1]:
                break
            time.sleep(0.5)
        check(
            g["WIDTH"] == DASHBOARD_SIZE[0] and g["HEIGHT"] == DASHBOARD_SIZE[1],
            f"a second click grew it to the dashboard size: {g['WIDTH']}x{g['HEIGHT']}",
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
        # Escape shrinks back to the dock, and is where the old placement was
        # worst: it re-derived the position from the 1280-wide cockpit and left
        # a 340-wide window at mid-screen.
        run("xdotool", "windowfocus", wid)
        run("xdotool", "key", "--clearmodifiers", "Escape")
        g = wait_for(DOCK_SIZE)
        check(
            (g["WIDTH"], g["HEIGHT"]) == DOCK_SIZE,
            f"Escape shrank the cockpit back to the dock: {g['WIDTH']}x{g['HEIGHT']}",
        )
        check_anchor(DOCK_SIZE, "the dock after Escape")

        run("xdotool", "key", "--clearmodifiers", "Escape")
        g = wait_for(SIZE)
        check(
            (g["WIDTH"], g["HEIGHT"]) == SIZE,
            f"a second Escape closed it back to the orb: {g['WIDTH']}x{g['HEIGHT']}",
        )
        check_anchor(SIZE, "the orb it closed back to")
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

    print(
        "OK: always-on window — above, undecorated, skip-taskbar, painted, "
        "orb -> dock -> cockpit -> dock -> orb, anchored top-right at every size"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

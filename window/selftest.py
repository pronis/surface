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

import base64
import functools
import hashlib
import http.server
import importlib.util
import json
import os
import pathlib
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

_SPEC = importlib.util.spec_from_file_location(
    "window_mod", pathlib.Path(__file__).resolve().parent / "window.py"
)
window_mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(window_mod)  # imports gi lazily, so this needs no display

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from pick_path import CLASSES  # noqa: E402  (the script's own directory)

from surface.name import module_source as name_module  # noqa: E402

TITLE = window_mod.TITLE
#: The closed window: an orb over its dock, which is the only size it has when
#: it is not the cockpit. `ORB_BOTTOM` is where the canvas ends inside it — the
#: line clicks above and below have to land on opposite sides of.
SIZE = (240, round(240 * window_mod.FACE_RATIO) + window_mod.DOCK_STRIP)
ORB_BOTTOM = SIZE[1] - window_mod.DOCK_STRIP


def still_closed(g):
    """The closed window, not the cockpit: the dock may have grown it for lines
    the steps before left in it (link.js reportDock)."""
    return g["WIDTH"] == SIZE[0] and (
        SIZE[1] <= g["HEIGHT"] <= window_mod.dock_height(SIZE[1], window_mod.DOCK_MAX))
MARGIN = 24
# The window's token in this run, distinct enough that finding it in a URL means a leak.
TOKEN = "selftest-token-4f1c9a"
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
    #: Every path the window asked for, query included: the only outside view
    #: of which cockpit URL a click loaded.
    paths = []

    def do_GET(self):
        QuietHandler.paths.append(self.path)
        if self.path.split("?")[0] == "/name.js":  # the cockpit server's answer, for the page's import
            body = name_module()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *_args):
        pass


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def point(x, y, *then):
    """Move the pointer to x, y and wait until it is there, then the rest of xdotool's words
    (a click). `--sync` waits for a move, so with the pointer already there it sat out 15 s."""
    there = {f"X={x}", f"Y={y}"} <= set(run("xdotool", "getmouselocation", "--shell").stdout.split())
    return run("xdotool", "mousemove", *(() if there else ("--sync",)), str(x), str(y), *then)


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


def sound_streams_of(pid):
    """The media names of the sound server's playback streams owned by `pid`;
    [] where no `pactl` answers (no sound server, nothing could play)."""
    try:
        out = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"],
                             capture_output=True, text=True, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [s["properties"].get("media.name") for s in json.loads(out or "[]")
            if s.get("properties", {}).get("application.process.id") == str(pid)]


def check(ok, message):
    if not ok:
        raise AssertionError(message)
    print(f"ok {message}")


def start_window_manager():
    """Run a window manager on this virtual display, or (None, None) where none is installed.

    Without a window manager the X server grants every move and resize
    verbatim, and the placement bugs that matter here are all a window
    manager's clamping: a move is clamped against the size and the minimum-size
    hint the manager currently knows, which is what left the orb at screen
    width minus the cockpit's width after a close. openbox is what this box
    runs — the owner chose it over kwin_x11, which drags in ~25 KDE packages
    for a WM that is otherwise unused here; kwin_x11 stays as a fallback for a
    box that has it instead.
    """
    if shutil.which("openbox"):
        # openbox writes its session state under XDG_CONFIG_HOME/XDG_CACHE_HOME
        # (mkdir on first run) — a throwaway dir keeps that off the real home.
        home = tempfile.mkdtemp(prefix="pronis-openbox-")
        env = dict(os.environ, XDG_CONFIG_HOME=home, XDG_CACHE_HOME=home)
        wm = subprocess.Popen(
            ["openbox", "--sm-disable"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
        )
        name = "openbox"
    elif shutil.which("kwin_x11") and shutil.which("dbus-run-session"):
        wm = subprocess.Popen(
            ["dbus-run-session", "--", "kwin_x11"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        name = "kwin_x11"
    else:
        return None, None
    deadline = time.time() + 20
    while time.time() < deadline and wm.poll() is None:
        # _NET_SUPPORTING_WM_CHECK on the root window is the manager saying it
        # has taken the screen; sleeping a fixed few seconds instead raced it.
        if "window id" in run("xprop", "-root", "_NET_SUPPORTING_WM_CHECK").stdout:
            return wm, name
        time.sleep(0.5)
    wm.terminate()
    return None, None


class StubGateway:
    """The surface gateway, reduced to what the ask popup needs of it.

    One socket: the page's token frame is swallowed, events are pushed on
    demand, and every answer the page sends is kept — so the check can raise a
    real question and read back the answer the popup produced, with no engine
    anywhere.

    RFC 6455 by hand rather than the `websockets` package, because this file
    runs under whichever interpreter has the GTK typelib — the system python3,
    whose `websockets` is too old for its own sync API.
    """

    GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self):
        self.answers = []
        self.tokens = []  # each page's first frame: how it signed in
        self._client = None
        self._all = []  # every live page: the orb's and the kept cockpit's
        self._server = socket.socket()
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        # A loop, not one connection: a page that reloads opens a socket of its
        # own, and serving only the first would leave the check talking to a
        # page that had been thrown away.
        while True:
            try:
                client, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client):
        request = b""
        while b"\r\n\r\n" not in request:
            chunk = client.recv(4096)
            if not chunk:
                return
            request += chunk
        key = ""
        for line in request.decode("latin-1").splitlines():
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        accept = base64.b64encode(
            hashlib.sha1(key.encode() + self.GUID).digest()
        ).decode()
        client.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept.encode() + b"\r\n\r\n"
        )
        self._client = client
        self._all.append(client)
        self._read(client)
        self._all.remove(client)
        # A page that has gone away is not somebody to send to: the window
        # reloads, and a check that kept the old socket pushed its question at a
        # document already thrown away.
        if self._client is client:
            self._client = None

    def _read(self, client):
        buf = b""
        while True:
            try:
                chunk = client.recv(4096)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while True:
                frame, buf = self._take_frame(buf)
                if frame is None:
                    break
                try:
                    message = json.loads(frame)
                except ValueError:
                    continue
                # Answers only: the page also sends its token and a `setup`
                # query on connect, and a wait for "an answer" that counted
                # those returned before the popup's own had arrived.
                if message.get("type") in ("approval", "voice.hush", "dnd.set"):
                    self.answers.append(message)
                elif list(message) == ["token"]:
                    self.tokens.append(message["token"])

    @staticmethod
    def _take_frame(buf):
        """One unmasked payload off `buf`, or (None, buf) while it is short."""
        if len(buf) < 2:
            return None, buf
        length, at = buf[1] & 0x7F, 2
        if length == 126:
            if len(buf) < 4:
                return None, buf
            length, at = int.from_bytes(buf[2:4], "big"), 4
        masked = bool(buf[1] & 0x80)
        mask, at = (buf[at:at + 4], at + 4) if masked else (b"", at)
        if len(buf) < at + length:
            return None, buf
        payload = bytearray(buf[at:at + length])
        for i in range(length):
            payload[i] ^= mask[i % 4] if masked else 0
        return bytes(payload), buf[at + length:]

    def connected(self, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline and self._client is None:
            time.sleep(0.2)
        return self._client is not None

    def send(self, event):
        payload = json.dumps(event).encode()
        header = b"\x81" + (
            bytes([len(payload)]) if len(payload) < 126
            else b"\x7e" + len(payload).to_bytes(2, "big")
        )
        # Both pages hold a socket to the real gateway and hear every event;
        # the one that toasts is the orb's, so the stub tells them all.
        for client in list(self._all):
            try:
                client.sendall(header + payload)
            except OSError:
                pass

    def close(self):
        self._server.close()
        if self._client is not None:
            self._client.close()


def main():
    here = pathlib.Path(__file__).resolve().parent
    shots = here / "shots"
    shots.mkdir(exist_ok=True)
    shot = shots / "window.png"
    dashboard_shot = shots / "window-dashboard.png"
    for f in (shot, dashboard_shot):
        if f.exists():
            f.unlink()

    wm, wm_name = start_window_manager()
    print(f"ok window manager: {wm_name or 'none (moves are granted verbatim)'}")

    socketserver.TCPServer.allow_reuse_address = True
    # `cockpit/` as the document root, which is what `pronis-cockpit.service`
    # serves — not the repo root. Both resolve `/avatar/index.html` (through
    # the `cockpit/avatar` symlink), but only the repo root also resolves
    # `/cockpit/index.html`, and grading against that layout is what let the
    # window ship deriving a cockpit URL that 404s in the real one.
    handler = functools.partial(QuietHandler, directory=str(here.parent / "cockpit"))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    # A stub gateway so the page has a socket: the ask popup's whole point is
    # that the answer leaves through the page, and without one there is nothing
    # to grade but pixels.
    gateway = StubGateway()
    url = (f"http://127.0.0.1:{httpd.server_address[1]}/avatar/index.html"
           "?state=speaking&toast=Selftest+notification"
           f"&gw=ws://127.0.0.1:{gateway.port}")

    # The window saves the cockpit's size on every configure-event; point it at
    # this run's own file so the check proves the write without touching
    # ~/.local/state/pronis/window.json.
    state_file = pathlib.Path(tempfile.mkdtemp(prefix="window-state-")) / "window.json"
    # The cockpit too: without its own URL the window derives one with no `gw`,
    # adds the owner's real token, and the page attaches the live terminals at
    # this run's size, resizing the owner's Claude Code tabs mid-session.
    token_file = state_file.parent / "token"
    token_file.write_text(TOKEN)
    cockpit_url = (f"http://127.0.0.1:{httpd.server_address[1]}/index.html"
                   f"?gw=ws://127.0.0.1:{gateway.port}")
    # A scaled page, as on a HiDPI X screen: WebKit takes its devicePixelRatio
    # from Xft.dpi there, so a CSS pixel is no longer a window pixel. At 96 the
    # two agree, and a number passed between page and window in the wrong unit
    # goes unnoticed.
    run("xprop", "-root", "-f", "RESOURCE_MANAGER", "8s",
        "-set", "RESOURCE_MANAGER", "Xft.dpi:\t144\n")
    log = tempfile.TemporaryFile("w+")
    proc = subprocess.Popen(
        [
            sys.executable, str(here / "window.py"),
            "--url", url,
            "--cockpit-url", cockpit_url,
            "--token-file", str(token_file),
            "--size", f"{SIZE[0]}x{SIZE[1]}",
            "--margin", str(MARGIN),
            "--dashboard-size", f"{DASHBOARD_SIZE[0]}x{DASHBOARD_SIZE[1]}",
            "--screenshot", str(shot),
            "--exit-after", "240",
            "--mute",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=dict(
            os.environ,
            GDK_BACKEND="x11",
            WEBKIT_DISABLE_COMPOSITING_MODE="1",
            WEBKIT_DISABLE_DMABUF_RENDERER="1",
            PRONIS_WINDOW_STATE=str(state_file),
            # The web store (the cockpit's remembered tab among it), never the owner's.
            XDG_DATA_HOME=str(state_file.parent / "data"),
            XDG_CACHE_HOME=str(state_file.parent / "cache"),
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
        # User time 0 is what tells KWin not to activate the window as it maps:
        # activated, a restarted avatar took a fullscreen video's top layer.
        user_time = prop(wid, "_NET_WM_USER_TIME") or ""
        check(user_time.endswith("= 0"),
              f"maps without taking focus: {user_time or 'no user time'}")
        # KWin window rules match the class, which Gtk freezes at import.
        wm_class = prop(wid, "WM_CLASS") or ""
        check(wm_class.endswith(tuple(f'"{c}", "{c.capitalize()}"' for c in CLASSES)),
              f"class matches a rule: {wm_class}")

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
            reported — which is the size the window just *left*. No panel or
            dock runs on this display, WM or none, so the work area is the
            whole screen.
            """
            g = geometry(wid)
            want = window_mod.anchored((0, 0, screen_w, screen_h), size, inset)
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
                            window_mod.TOAST_TITLE).stdout.split()
            time.sleep(0.2)
        check(bool(toast_ids), "the notification opened a popup of its own")

        def beside():
            t, g = geometry(toast_ids[0]), geometry(wid)
            ok = (t["WIDTH"] == round(window_mod.TOAST_WIDTH * 1.5)  # Xft.dpi 144 / 96
                  and t["X"] + t["WIDTH"] + round(window_mod.TOAST_GAP * 1.5) == g["X"]
                  and abs(t["Y"] + t["HEIGHT"] / 2 - (g["Y"] + g["WIDTH"] * window_mod.ORB_CENTRE)) <= 1)
            return ok, t, g

        # Visible is not yet placed: under load the popup was read mid-move (2026-12-02).
        deadline = time.time() + 15
        while not (placed := beside())[0] and time.time() < deadline:
            time.sleep(0.3)
        ok, t, g = placed
        check(
            ok,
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

        def toasts_gone():
            # Polled rather than slept: a card leaves after at most TOAST_MS, often sooner.
            deadline = time.time() + window_mod.TOAST_MS / 1000 + 1
            while time.time() < deadline and run("xdotool", "search", "--onlyvisible", "--name",
                                                 window_mod.TOAST_TITLE).stdout.split():
                time.sleep(0.2)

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

        # On the orb: straight to the cockpit, with no size in between. Its
        # lowest part, which a boundary read in CSS pixels hands to the dock:
        # reported 2026-09-30, the orb opening only on some clicks.
        click(ORB_BOTTOM - 20)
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

        # Only the grip's drag is saved, which no headless display can drive:
        # opening the cockpit saves nothing (`test_window.py` covers the drag).
        time.sleep(1)  # past the save debounce, which must not have fired
        saved = window_mod.read_window_size(state_file)
        check(saved is None, f"opening the cockpit saved no size: {saved}")

        # F11 fills the screen with the cockpit and F11 gives the window back,
        # without the screen's size being saved as the dashboard's.
        run("xdotool", "windowfocus", wid)
        run("xdotool", "key", "--clearmodifiers", "F11")
        g = wait_for((screen_w, screen_h))
        check(
            (g["WIDTH"], g["HEIGHT"]) == (screen_w, screen_h),
            f"F11 filled the screen with the cockpit: {g['WIDTH']}x{g['HEIGHT']}",
        )
        time.sleep(1)  # past the save debounce, which must not have fired
        saved = window_mod.read_window_size(state_file)
        check(saved is None, f"fullscreen was not saved as the cockpit size: {saved}")
        run("xdotool", "key", "--clearmodifiers", "F11")
        g = wait_for(DASHBOARD_SIZE)
        check(
            (g["WIDTH"], g["HEIGHT"]) == DASHBOARD_SIZE,
            f"F11 again gave the cockpit its own size back: {g['WIDTH']}x{g['HEIGHT']}",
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

        # A notification sent from inside a cockpit terminal leads back to it:
        # its card is the way in, and the click opens the cockpit on that
        # terminal. Re-sent until a card shows.
        check(gateway.connected(), "the page opened a socket to the stub gateway")
        from_terminal = {
            "type": "CUSTOM", "name": "notification",
            "value": {"app": "Claude Code", "summary": "Claude Code is asking you",
                      "body": "Which schema?", "urgency": 2, "terminal": "hai-claude-1"},
        }
        # The page's own `?toast=` card may still be on screen and carries no
        # terminal: wait it out, so the card this clicks can only be this one.
        toasts_gone()
        toast_ids = []
        deadline = time.time() + 20
        while time.time() < deadline and not toast_ids:
            gateway.send(from_terminal)
            time.sleep(1)
            toast_ids = run("xdotool", "search", "--onlyvisible", "--name",
                            window_mod.TOAST_TITLE).stdout.split()
        check(bool(toast_ids), "a notification from a terminal opened a card")
        # The same notice sent again is one card, not a pile of copies.
        one = geometry(toast_ids[0])
        gateway.send(from_terminal)
        gateway.send(from_terminal)
        time.sleep(2)
        t = geometry(toast_ids[0])
        check(t["HEIGHT"] == one["HEIGHT"],
              f"the same notice sent twice more kept one card: {one['HEIGHT']} -> {t['HEIGHT']}")
        # A right click puts the card away and opens nothing, well inside the
        # card's own TOAST_MS: it was sent two seconds ago.
        run("xdotool", "mousemove", "--sync", str(t["X"] + t["WIDTH"] // 2), str(t["Y"] + 20),
            "click", "3")
        deadline = time.time() + 3
        while time.time() < deadline and run("xdotool", "search", "--onlyvisible", "--name",
                                             window_mod.TOAST_TITLE).stdout.split():
            time.sleep(0.2)
        left = run("xdotool", "search", "--onlyvisible", "--name", window_mod.TOAST_TITLE).stdout
        g = geometry(wid)
        check(not left.split() and (g["WIDTH"], g["HEIGHT"]) == SIZE,
              f"a right click dismissed the card and left the orb closed: "
              f"cards {left.split()}, {g['WIDTH']}x{g['HEIGHT']}")
        # Off the stack first: a card mapped under a pointer that never moves
        # gets no enter event under Xvfb, and the next click there is lost.
        run("xdotool", "mousemove", "--sync", "5", "5")
        toast_ids = []
        deadline = time.time() + 20
        while time.time() < deadline and not toast_ids:
            gateway.send(from_terminal)
            time.sleep(1)
            toast_ids = run("xdotool", "search", "--onlyvisible", "--name",
                            window_mod.TOAST_TITLE).stdout.split()
        check(bool(toast_ids), "the notification sent again opened a card again")
        t = geometry(toast_ids[0])
        # Both pages signed in with the token file's token, and no URL the
        # window loaded carried it: WebKit writes a page's load URL into the
        # journal with every console message.
        check(gateway.tokens.count(TOKEN) >= 2 and set(gateway.tokens) == {TOKEN},
              "the orb and the cockpit signed in with the window's token: "
              f"{len(gateway.tokens)} frames")
        check(not [p for p in QuietHandler.paths if TOKEN in p],
              "no page URL carried the token")
        QuietHandler.paths.clear()
        # The top of the stack: newest first.
        run("xdotool", "mousemove", "--sync", str(t["X"] + t["WIDTH"] // 2), str(t["Y"] + 20),
            "click", "1")
        g = wait_for(DASHBOARD_SIZE)
        check(
            (g["WIDTH"], g["HEIGHT"]) == DASHBOARD_SIZE,
            f"clicking the terminal's notification opened the cockpit: {g['WIDTH']}x{g['HEIGHT']}",
        )
        # The cockpit is already loaded (the first click did it) and stays so:
        # the card tells that page to select the tab (keepcheck.py grades the
        # message), so no second load, with or without `?terminal=`, is made.
        time.sleep(2)
        reloaded = [re.sub(r'token=[^&]*', 'token=…', p) for p in QuietHandler.paths
                    if p.startswith("/index.html")]
        check(not reloaded, f"the loaded cockpit was not loaded again: {reloaded}")
        run("xdotool", "windowfocus", wid)
        run("xdotool", "key", "--clearmodifiers", "Escape")
        g = wait_for(SIZE)
        check((g["WIDTH"], g["HEIGHT"]) == SIZE,
              f"Escape closed the terminal's cockpit again: {g['WIDTH']}x{g['HEIGHT']}")
        # The drag below is a press-move-release on the orb and cannot start
        # while that card is still beside it. Slept, not polled: with the toast
        # gone at once the drag still failed (2026-12-07), cause not found.
        time.sleep(window_mod.TOAST_MS / 1000 + 1)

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
        # A question waiting on him, beside the orb and answerable there: it is
        # a card in the notification window, so this is the only place it can
        # be graded — and the answer has to come back out through the page's
        # socket, which is what makes it an answer rather than a button.
        check(gateway.connected(), "the page opened a socket to the stub gateway")
        question = {
            "type": "CUSTOM", "name": "approval.requested",
            "value": {"id": "ask-1", "payload": {"agent": "claude-code", "tool": "Bash",
                                                 "arguments": {"command": "touch hello"},
                                                 "preview": "To Ana:\nthe guide is attached."}},
        }
        ask_ids = []
        deadline = time.time() + 20
        # A plain notification first, so a toast is in the stack under the question.
        gateway.send({"type": "CUSTOM", "name": "notification",
                      "value": {"app": "Selftest", "summary": "pile", "body": "", "urgency": 1}})
        while time.time() < deadline and not ask_ids:
            # Asked again each second rather than once; a repeat is harmless —
            # the same id lands on the same question.
            gateway.send(question)
            time.sleep(1)
            ask_ids = run("xdotool", "search", "--onlyvisible", "--name",
                          window_mod.ASK_TITLE).stdout.split()
        check(bool(ask_ids), "the question raised a card beside the orb")
        # That toast is in the stack under the question right now: they pile up rather
        # than replacing each other, and the toast is the one that leaves on its own.
        piled = geometry(ask_ids[0])
        deadline = time.time() + window_mod.TOAST_MS / 1000 + 1
        while time.time() < deadline and geometry(ask_ids[0])["HEIGHT"] >= piled["HEIGHT"]:
            time.sleep(0.2)
        a, g = geometry(ask_ids[0]), geometry(wid)
        check(
            a["HEIGHT"] < piled["HEIGHT"],
            f"the toast under it left on its own, the question stayed: "
            f"{piled['HEIGHT']} -> {a['HEIGHT']}",
        )
        check(
            a["X"] + a["WIDTH"] <= g["X"] or a["X"] >= g["X"] + g["WIDTH"],
            f"the question sits beside the orb, never over it: "
            f"{a['WIDTH']}x{a['HEIGHT']}+{a['X']}+{a['Y']} beside +{g['X']}+{g['Y']}",
        )
        if shutil.which("import"):
            run("import", "-window", "root", str(shots / "window-ask.png"))
        # Dragged across the desktop, the question travels with the orb: it is
        # anchored to the window, not to the spot on screen where it opened.
        moved_from = (a["X"], a["Y"])
        run("xdotool", "mousemove", "--sync",
            str(g["X"] + g["WIDTH"] // 2), str(g["Y"] + 30), "mousedown", "1")
        for step in (40, 120, 200):
            run("xdotool", "mousemove", "--sync",
                str(g["X"] + g["WIDTH"] // 2 + step), str(g["Y"] + 30 + step // 2))
            time.sleep(0.1)
        run("xdotool", "mouseup", "1")
        time.sleep(2)
        a, g = geometry(ask_ids[0]), geometry(wid)
        check(
            (a["X"], a["Y"]) != moved_from
            and a["X"] + a["WIDTH"] + round(window_mod.TOAST_GAP * 1.5) == g["X"],
            f"the question followed the orb it is beside: {a['X']}+{a['Y']} "
            f"(was {moved_from[0]}+{moved_from[1]}) beside +{g['X']}+{g['Y']}",
        )
        # The message box is the bottom row, the buttons the row above it: a
        # denial that says what to do instead is one gesture from here.
        run("xdotool", "mousemove", "--sync",
            str(a["X"] + a["WIDTH"] // 2), str(a["Y"] + a["HEIGHT"] - 20), "click", "1")
        run("xdotool", "type", "--clearmodifiers", "use the Write tool instead")
        run("xdotool", "key", "--clearmodifiers", "Return")
        deadline = time.time() + 10
        while time.time() < deadline and not gateway.answers:
            time.sleep(0.2)
        check(bool(gateway.answers), "the popup's answer reached the gateway")
        answered = gateway.answers[-1]
        check(
            answered == {"type": "approval", "id": "ask-1", "decision": "deny",
                         "message": "use the Write tool instead"},
            f"typed into the popup, it denied with his own words: {answered}",
        )

        # A second question, answered with the button instead.
        gateway.send({
            "type": "CUSTOM", "name": "approval.resolved", "value": {"id": "ask-1"},
        })
        gateway.send({
            "type": "CUSTOM", "name": "approval.requested",
            "value": {"id": "ask-2", "payload": {"agent": "claude-code", "tool": "Write"}},
        })
        time.sleep(2)
        a = geometry(ask_ids[0])
        run("xdotool", "mousemove", "--sync",
            str(a["X"] + a["WIDTH"] // 4), str(a["Y"] + a["HEIGHT"] - 54), "click", "1")
        deadline = time.time() + 10
        while time.time() < deadline and len(gateway.answers) < 2:
            time.sleep(0.2)
        check(len(gateway.answers) >= 2, "the Approve button sent an answer")
        check(
            gateway.answers[-1] == {"type": "approval", "id": "ask-2",
                                    "decision": "approve", "message": ""},
            f"the Approve button approved the second question: {gateway.answers[-1]}",
        )

        # The stop square above the microphone sits over the orb, where a press
        # is the window's "open the cockpit": its click must stay the page's.
        # Its centre in window pixels at Xft.dpi 144 (1.5 per CSS pixel): 8px
        # in plus half its 30px width from the right, and 4px plus half its
        # 24px height above the status line, which is where the orb ends.
        answered = len(gateway.answers)
        for _ in range(3):
            gateway.send({"type": "CUSTOM", "name": "voice.speaking", "value": {"on": True}})
            time.sleep(1)
        g = geometry(wid)
        run("xdotool", "mousemove", "--sync", str(g["X"] + g["WIDTH"] - round(23 * 1.5)),
            str(g["Y"] + ORB_BOTTOM - round(16 * 1.5)), "click", "1")
        deadline = time.time() + 10
        while time.time() < deadline and len(gateway.answers) == answered:
            time.sleep(0.2)
        check(gateway.answers[answered:] == [{"type": "voice.hush"}],
              f"the stop square sent voice.hush: {gateway.answers[answered:]}")
        time.sleep(2)
        g = geometry(wid)
        check(still_closed(g), f"a click on the stop square left the orb closed: {g['WIDTH']}x{g['HEIGHT']}")

        # The do-not-disturb sign mirrors the stop square in the ring's
        # bottom-left corner, over the orb too: its click is the page's, and
        # it asks the gateway to turn the switch on.
        answered = len(gateway.answers)
        g = geometry(wid)
        run("xdotool", "mousemove", "--sync", str(g["X"] + round(23 * 1.5)),
            str(g["Y"] + ORB_BOTTOM - round(16 * 1.5)), "click", "1")
        deadline = time.time() + 10
        while time.time() < deadline and len(gateway.answers) == answered:
            time.sleep(0.2)
        check(gateway.answers[answered:] == [{"type": "dnd.set", "on": True}],
              f"the do-not-disturb sign sent dnd.set on: {gateway.answers[answered:]}")
        time.sleep(2)
        g = geometry(wid)
        check(still_closed(g), f"a click on the do-not-disturb sign left the orb closed: {g['WIDTH']}x{g['HEIGHT']}")
        if shutil.which("import"):
            run("import", "-window", "root", str(shots / "window-dnd.png"))

        # Before noon the cockpit opened above runs the morning wake, which asks
        # the window to play; a --mute window must open no sound stream at all.
        streams = sound_streams_of(proc.pid)
        check(streams == [], f"the muted window opened no sound stream: {streams}")
    except AssertionError as exc:
        print(f"FAIL: {exc}\n--- window log\n{tail()}", file=sys.stderr)
        return 1
    finally:
        gateway.close()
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
        "anchored top-right at every size, back to wherever it was dropped, "
        "a question answered from its own popup beside the orb, "
        "and the stop square over the orb keeps its click"
    )
    return 0


if __name__ == "__main__":
    # Only xvfb-run's private Xauthority means a virtual screen; anything else is the
    # owner's desktop, where xdotool would move their real mouse and keyboard (2026-10-12).
    if "/xvfb-run." not in os.environ.get("XAUTHORITY", ""):
        sys.exit(f"refusing to run on a real display: start {os.path.basename(__file__)}"
                 " through its xvfb-run launcher")
    sys.exit(main())

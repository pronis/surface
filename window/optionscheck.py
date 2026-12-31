#!/usr/bin/env python3
"""The window's "less available" options, in the real window on a virtual display.

Run by optionscheck.sh (never the real display). Asserts, from X's own view of the
window and the saved state file:

* off by default: the closed orb is the normal size, and a drag moves it;
* "mini orb" saved in window.json: the window starts as small as the cockpit
  header's face (51 CSS px, at Xft.dpi 144), and a message from the page turns it
  on and off live, kept in window.json;
* the orb page wears its mini look (no dock, no corner buttons) when the window
  starts small and after the cockpit closes;
* minimise (a message from the page, then SIGUSR1): the window unmaps, SIGUSR1
  maps it again where it was, and a minimised window returns by itself on the timer.
* the orb's hide and close buttons under a real pointer: hide unmaps, close asks on
  the first press and ends the process with exit 0 on the second;
* the tray icon, on a private session bus (optionscheck.sh starts one): a stub
  StatusNotifierWatcher records the registration while the window is hidden, the
  item's properties are read, a restarted watcher is told of it again, `Activate`
  brings the window back, and the item is gone from the bus.

Pages are served with one injected script that relays commands from this process to
the window's message handler, exactly as the cockpit's menu posts them.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import pathlib
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("window_selftest", HERE / "selftest.py")
st = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(st)

from pronis_env import env as read_env  # noqa: E402
from shared import NAME, SWAP_BLANK_MS  # noqa: E402  (the script's own directory)

DPI_SCALE = 1.5  # Xft.dpi 144, the selftest's own
COMMANDS: list = []
MARK = '<script src="body.js"></script>'  # the avatar page has no <head> to inject into

RELAY = """<script>(() => {
  const poll = async () => {
    try {
      const next = await (await fetch("/__cmd")).json();
      if (next) window.webkit.messageHandlers.pronis.postMessage(next);
    } catch (_) { /* the server is gone */ }
    setTimeout(poll, 200);
  };
  poll();
})();</script>"""

# The cockpit says what its small-orb button shows, so a check can read the page,
# and presses the header button named in CLICKS: the orb page's relay is dropped
# while the cockpit is on screen.
PRESSED: list = []
FULL: list = []
CLICKS: list = []
# A click waits until header.js has wired its button: opening the cockpit can reload
# the page, and a click before its modules run goes to a button with no handler.
# One tick at a time: overlapping ticks (a fetch slower than 200 ms, as under the gate's
# strace) wrote another tick's null over a click still waiting, and it was never pressed.
REPORT = """<script>let pending = null;
(async function tick() {
  const b = document.getElementById("head-mini");
  if (b) fetch("/__mini?" + b.getAttribute("aria-pressed")).catch(() => {});
  const f = document.getElementById("head-full");
  if (f) fetch("/__full?" + f.getAttribute("aria-pressed")).catch(() => {});
  try {
    pending = pending || await (await fetch("/__click")).json();
    const target = pending && document.getElementById(pending);
    if (target && target.onclick) { pending = null; target.click(); }
  } catch (_) { /* the server is gone */ }
  setTimeout(tick, 200);
})();</script>"""

# The orb page says whether it wears its mini look: the window can be mini-sized
# while the page still draws its dock and corner buttons.
ORB_MINI: list = []
# It says too where its hide and close buttons are (centres, device pixels) and whether close asks.
BUTTONS: dict = {}
ORB_REPORT = """<script>setInterval(() => {
  fetch("/__orbmini?" + document.documentElement.classList.contains("mini")).catch(() => {});
  const said = { asking: !document.getElementById("win-say").hidden };
  for (const id of ["win-hide", "win-close"]) {
    const r = document.getElementById(id).getBoundingClientRect();
    if (r.width) said[id] = [(r.left + r.width / 2) * devicePixelRatio, (r.top + r.height / 2) * devicePixelRatio];
  }
  fetch("/__buttons?" + encodeURIComponent(JSON.stringify(said))).catch(() => {});
}, 200);</script>"""


class Handler(st.QuietHandler):
    def do_GET(self):
        if self.path == "/__cmd":
            data = json.dumps(COMMANDS.pop(0) if COMMANDS else None).encode()
        elif self.path == "/__click":
            data = json.dumps(CLICKS.pop(0) if CLICKS else None).encode()
        elif self.path.startswith("/__mini?"):
            PRESSED.append(self.path.split("?", 1)[1])
            data = b"null"
        elif self.path.startswith("/__full?"):
            FULL.append(self.path.split("?", 1)[1])
            data = b"null"
        elif self.path.startswith("/__orbmini?"):
            ORB_MINI.append(self.path.split("?", 1)[1])
            data = b"null"
        elif self.path.startswith("/__buttons?"):
            BUTTONS.update(json.loads(urllib.parse.unquote(self.path.split("?", 1)[1])))
            data = b"null"
        elif self.path.split("?")[0] == "/index.html":
            page = (HERE.parent / "cockpit" / "index.html").read_text()
            assert "</head>" in page, "the cockpit page lost the head the report goes in"
            data = page.replace("</head>", REPORT + "</head>", 1).encode()
        elif self.path.split("?")[0] == "/avatar/index.html":
            page = (HERE.parent / "avatar" / "index.html").read_text()
            assert MARK in page, "the avatar page lost the script the relay is injected before"
            data = page.replace(MARK, RELAY + ORB_REPORT + MARK, 1).encode()
        else:
            return super().do_GET()
        self.send_response(200)
        kind = "text/html" if self.path.split("?")[0].endswith(".html") else "application/json"
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def tray_leg(proc, wid):
    """Hidden window, stub watcher: the icon registers, answers, summons, and goes."""
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    st.check(read_env("PRONIS_CHECK_PRIVATE_BUS") == "1", "the tray leg runs on a private bus")
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    seen = []
    xml = Gio.DBusNodeInfo.new_for_xml(
        '<node><interface name="org.kde.StatusNotifierWatcher">'
        '<method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>'
        '</interface></node>').interfaces[0]

    def on_call(_c, sender, _p, _i, method, params, invocation):
        seen.append(params.unpack()[0])
        invocation.return_value(None)

    bus.register_object("/StatusNotifierWatcher", xml, on_call, None, None)

    def own_watcher():
        return Gio.bus_own_name_on_connection(bus, "org.kde.StatusNotifierWatcher",
                                              Gio.BusNameOwnerFlags.NONE, None, None)

    watcher = own_watcher()
    loop = GLib.MainLoop()
    threading.Thread(target=loop.run, daemon=True).start()

    def call(name, path, iface, method, args=None, kind=None):
        return bus.call_sync(name, path, iface, method, args, kind, Gio.DBusCallFlags.NONE,
                             3000, None)

    def owned(name):
        return call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                    "NameHasOwner", GLib.Variant("(s)", (name,)), None).unpack()[0]

    COMMANDS.append({"window": {"minimise": True}})
    st.check(until(lambda: not st.toplevels(), 10), "tray: the window is hidden")
    item = until(lambda: seen and seen[0], 10)
    st.check(item and item.startswith("org.kde.StatusNotifierItem-"),
             f"tray: the item registered with the watcher as {item}")
    got = call(item, "/StatusNotifierItem", "org.freedesktop.DBus.Properties", "GetAll",
               GLib.Variant("(s)", ("org.kde.StatusNotifierItem",)), None).unpack()[0]
    shown = {k: v for k, v in got.items() if k != "IconPixmap"}
    st.check(got.get("Title") == NAME and got.get("Status") == "Active"
             and got.get("Category") == "ApplicationStatus" and got.get("ItemIsMenu") is False,
             f"tray: the item answers its properties: {shown}")
    pixmaps = got.get("IconPixmap") or [(0, 0, b"")]
    st.check(pixmaps[0][0] > 0 and len(pixmaps[0][2]) > 0, "tray: the item carries an icon")
    # The bar restarts (Omarchy's shell does on an update): its new watcher starts with an empty list.
    seen.clear()
    Gio.bus_unown_name(watcher)
    st.check(until(lambda: not owned("org.kde.StatusNotifierWatcher"), 10), "tray: the watcher is gone")
    own_watcher()
    st.check(until(lambda: seen == [item], 10), f"tray: a restarted watcher is told of the item again: {seen}")
    st.check(proc.poll() is None and not st.toplevels(), "tray: still hidden before the click")
    call(item, "/StatusNotifierItem", "org.kde.StatusNotifierItem", "Activate",
         GLib.Variant("(ii)", (0, 0)), None)
    st.check(until(lambda: st.toplevels(), 10), "tray: Activate brought the window back")
    st.check(until(lambda: not owned(item), 10), "tray: the item left the bus")
    loop.quit()


def launch(state_file, port, gw_port, extra=()):
    token = state_file.parent / "token"
    token.write_text("selftest")
    log = tempfile.TemporaryFile("w+")
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "window.py"),
         "--url", f"http://127.0.0.1:{port}/avatar/index.html?gw=ws://127.0.0.1:{gw_port}&token=x",
         "--cockpit-url", f"http://127.0.0.1:{port}/index.html?gw=ws://127.0.0.1:{gw_port}",
         "--size", f"{st.SIZE[0]}x{st.SIZE[1]}", "--margin", str(st.MARGIN),
         "--dashboard-size", "1000x700", "--exit-after", "120", "--mute",
         "--token-file", str(token), *extra],
        stdout=log, stderr=subprocess.STDOUT,
        env=dict(os.environ, GDK_BACKEND="x11", WEBKIT_DISABLE_COMPOSITING_MODE="1",
                 WEBKIT_DISABLE_DMABUF_RENDERER="1", PRONIS_WINDOW_STATE=str(state_file),
                 XDG_DATA_HOME=str(state_file.parent / "data"),
                 XDG_CACHE_HOME=str(state_file.parent / "cache")))
    return proc, log


def until(fn, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.3)
    return fn()


def main():
    wm, name = st.start_window_manager()
    print(f"ok window manager: {name}")
    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.TCPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(HERE.parent / "cockpit")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    gateway = st.StubGateway()
    st.run("xprop", "-root", "-f", "RESOURCE_MANAGER", "8s",
           "-set", "RESOURCE_MANAGER", "Xft.dpi:\t144\n")
    mini = st.window_mod.mini_size(DPI_SCALE)
    running, logs = [], []

    def start(options, extra=()):
        state = pathlib.Path(tempfile.mkdtemp(prefix="pronis-options-")) / "window.json"
        if options is not None:
            state.write_text(json.dumps({"options": options}))
        proc, log = launch(state, httpd.server_address[1], gateway.port, extra)
        running.append(proc)
        logs.append(log)
        wid = until(lambda: (st.toplevels() or [None])[0], 60)
        st.check(wid is not None, f"window mapped with options {options}")
        return proc, log, wid, state

    def stop(proc):
        proc.terminate()
        proc.wait(timeout=10)
        # the next window has to be the only one on the display
        until(lambda: not st.toplevels(), 10)

    def size(wid):
        g = st.geometry(wid)
        return g["WIDTH"], g["HEIGHT"]

    def drag(wid):
        start_at = st.geometry(wid)
        x, y = start_at["X"] + start_at["WIDTH"] // 2, start_at["Y"] + start_at["HEIGHT"] // 2 - 20
        st.run("xdotool", "mousemove", "--sync", str(x), str(y), "mousedown", "1")
        for step in (40, 160, 320):
            st.run("xdotool", "mousemove", "--sync", str(x - step), str(y + step // 2))
            time.sleep(0.1)
        st.run("xdotool", "mouseup", "1")
        time.sleep(1.5)
        end = st.geometry(wid)
        return (start_at["X"], start_at["Y"]), (end["X"], end["Y"])

    def drag_until_moved(wid):
        # A press drags only once the page has reported the orb (`on_orb` in
        # window.py); a mapped window of the right size can still be loading
        # its page under the gate's load, and that press does nothing.
        last = []

        def attempt():
            last[:] = drag(wid)
            return last[0] != last[1]
        until(attempt, 30)
        return last

    try:
        # Off by default: normal size, and a drag moves it.
        proc, log, wid, state = start(None)
        until(lambda: size(wid) == st.SIZE)
        st.check(size(wid) == st.SIZE, f"default closed size {size(wid)}")
        before, after = drag_until_moved(wid)
        st.check(before != after, f"default: a drag moves the orb {before} to {after}")

        # Live: the page turns the mini orb on, then off, and the file follows.
        COMMANDS.append({"window": {"options": {"mini": True}}})
        st.check(until(lambda: size(wid) == mini), f"mini on live: {size(wid)} want {mini}")
        st.check(json.loads(state.read_text())["options"]["mini"] is True,
                 "mini saved to window.json")
        COMMANDS.append({"window": {"options": {"mini": False}}})
        st.check(until(lambda: size(wid) == st.SIZE), f"mini off live: {size(wid)}")
        st.check(json.loads(state.read_text())["options"]["mini"] is False, "mini off saved")

        # A right click on the closed orb switches it small, and on the small one back.
        def right_click(wid):
            g = st.geometry(wid)
            st.run("xdotool", "mousemove", "--sync", str(g["X"] + g["WIDTH"] // 2),
                   str(g["Y"] + g["HEIGHT"] // 2 - (0 if size(wid) == mini else 20)), "click", "3")
        right_click(wid)
        st.check(until(lambda: size(wid) == mini), f"right click made the orb small: {size(wid)}")
        st.check(json.loads(state.read_text())["options"]["mini"] is True,
                 "the right click's small orb is saved")

        # The cockpit's small-orb button shows what the right click did: pressed when
        # the cockpit opens, and back off after a right click on the orb in between.
        def cockpit_shows(pressed):
            g = st.geometry(wid)
            st.run("xdotool", "mousemove", "--sync", str(g["X"] + g["WIDTH"] // 2),
                   str(g["Y"] + g["HEIGHT"] // 2), "click", "1")
            st.check(until(lambda: size(wid) == (1000, 700)), f"the cockpit opened: {size(wid)}")
            PRESSED.clear()
            seen = until(lambda: PRESSED and PRESSED[-1] == pressed and PRESSED[-1], 20)
            st.check(seen == pressed, f"the cockpit's small-orb button shows "
                     f"{PRESSED[-1:] or 'nothing'}, want {pressed}")
            st.run("xdotool", "windowfocus", str(wid))
            st.run("xdotool", "key", "--clearmodifiers", "Escape")
        cockpit_shows("true")
        st.check(until(lambda: size(wid) == mini), f"closed back to the small orb: {size(wid)}")
        # Back from the cockpit, the orb page still draws small.
        ORB_MINI.clear()
        st.check(until(lambda: ORB_MINI and ORB_MINI[-1] == "true"),
                 f"the orb page is mini after the cockpit: {ORB_MINI[-1:] or 'no report'}")
        right_click(wid)
        st.check(until(lambda: size(wid) == st.SIZE), f"right click made it normal: {size(wid)}")
        cockpit_shows("false")
        st.check(until(lambda: size(wid) == st.SIZE), f"closed back to the orb: {size(wid)}")

        # Minimise: unmapped, and SIGUSR1 puts it back.
        COMMANDS.append({"window": {"minimise": True}})
        st.check(until(lambda: not st.toplevels(), 10), "minimise unmapped the window")
        proc.send_signal(signal.SIGUSR1)
        st.check(until(lambda: st.toplevels(), 10), "SIGUSR1 brought it back")
        stop(proc)

        # The orb's own two buttons, pressed with a real pointer: each sits over the orb, where a
        # press is otherwise the window's "open the cockpit". Hide unmaps; close asks, then ends
        # the process with exit 0, which `Restart=on-failure` leaves ended.
        def press_button(wid, name):
            box = until(lambda: BUTTONS.get(name))
            st.check(box, f"the orb page shows {name}")
            g = st.geometry(wid)
            st.run("xdotool", "mousemove", "--sync", str(g["X"] + round(box[0])),
                   str(g["Y"] + round(box[1])), "click", "1")
        proc, log, wid, state = start(None)
        until(lambda: size(wid) == st.SIZE)
        BUTTONS.clear()
        press_button(wid, "win-hide")
        st.check(until(lambda: not st.toplevels(), 10), "the orb's hide button unmapped the window")
        proc.send_signal(signal.SIGUSR1)
        st.check(until(lambda: st.toplevels(), 10), "SIGUSR1 brought it back from the button's hide")
        # The pointer's press left the focus on hide, so Tab is on close. A held Enter repeats its
        # click: only the first counts, or holding the key would answer the question it asked.
        BUTTONS.clear()
        st.run("xdotool", "windowfocus", str(wid))
        st.run("xdotool", "key", "--clearmodifiers", "Tab")
        st.run("xdotool", "keydown", "Return")
        time.sleep(1.5)
        st.run("xdotool", "keyup", "Return")
        st.check(until(lambda: BUTTONS.get("asking"), 10), "Enter held on close asks, and only asks")
        if shutil.which("import"):
            (HERE / "shots").mkdir(exist_ok=True)
            st.run("import", "-window", "root", str(HERE / "shots" / "window-close-asked.png"))
        st.check(proc.poll() is None and size(wid) == st.SIZE, "asking neither closed nor grew the window")
        press_button(wid, "win-close")
        st.check(until(lambda: proc.poll() is not None, 10) and proc.returncode == 0,
                 f"the second press closed the window with exit 0: {proc.returncode}")

        # The tray icon: only while hidden, a click on it summons the window.
        proc, log, wid, state = start(None, ("--minimise-minutes", "0"))
        tray_leg(proc, wid)
        stop(proc)

        # Saved mini at start: small window, top-right inset kept.
        proc, log, wid, state = start({"mini": True})
        st.check(until(lambda: size(wid) == mini), f"mini at start: {size(wid)} want {mini}")
        g = st.geometry(wid)
        screen_w = int(st.run("xdotool", "getdisplaygeometry").stdout.split()[0])
        st.check(g["X"] + g["WIDTH"] == screen_w - st.MARGIN, f"mini orb in the corner: {g}")
        ORB_MINI.clear()
        st.check(until(lambda: ORB_MINI and ORB_MINI[-1] == "true"),
                 f"the orb page starts in its mini look: {ORB_MINI[-1:] or 'no report'}")
        stop(proc)

        # A window.json from before the retired "stays put" option still loads: ignored.
        proc, log, wid, state = start({"mini": False, "still": True})
        until(lambda: size(wid) == st.SIZE)
        before, after = drag_until_moved(wid)
        st.check(before != after, f"a saved \"still\" is ignored: {before} to {after}")
        stop(proc)

        # F11 fullscreen is saved: the next open, and the next start, are fullscreen too.
        screen = tuple(int(v) for v in st.run("xdotool", "getdisplaygeometry").stdout.split())

        def open_cockpit(wid):
            g = st.geometry(wid)
            st.run("xdotool", "mousemove", "--sync", str(g["X"] + g["WIDTH"] // 2),
                   str(g["Y"] + g["HEIGHT"] // 2 - 20), "click", "1")

        def key(wid, name):
            st.run("xdotool", "windowfocus", str(wid))
            st.run("xdotool", "key", "--clearmodifiers", name)

        def saved_full():
            return json.loads(state.read_text()).get("options", {}).get("full")

        proc, log, wid, state = start(None)
        until(lambda: size(wid) == st.SIZE)
        open_cockpit(wid)
        st.check(until(lambda: size(wid) == (1000, 700)), f"F11 leg: cockpit open {size(wid)}")
        key(wid, "F11")
        st.check(until(lambda: size(wid) == screen), f"F11 filled the screen: {size(wid)}")
        st.check(until(lambda: saved_full() is True), "F11 fullscreen saved")
        key(wid, "Escape")
        st.check(until(lambda: size(wid) == st.SIZE), f"Escape closed to the orb: {size(wid)}")
        st.check(saved_full() is True, "closing keeps the saved fullscreen")
        # Escape blanks the window across the swap; a click inside it lands on nothing.
        time.sleep(SWAP_BLANK_MS / 1000 + 0.5)
        open_cockpit(wid)
        st.check(until(lambda: size(wid) == screen), f"reopened fullscreen: {size(wid)}")
        stop(proc)
        proc, log, wid, state = start({"full": True})
        until(lambda: size(wid) == st.SIZE)
        open_cockpit(wid)
        st.check(until(lambda: size(wid) == screen), f"fullscreen after a restart: {size(wid)}")
        key(wid, "F11")
        st.check(until(lambda: size(wid) == (1000, 700)), f"F11 again left it: {size(wid)}")
        st.check(until(lambda: saved_full() is False), "leaving fullscreen saved")
        # The cockpit's fullscreen button posts the same option F11 sets. The button flips
        # what the page last heard, which arrives after window.json is written: a click in
        # between asked for the state already held, and nothing moved.
        st.check(until(lambda: FULL and FULL[-1] == "false"), f"the page heard F11 leave: {FULL[-1:]}")
        CLICKS.append("head-full")
        st.check(until(lambda: size(wid) == screen), f"the button filled the screen: {size(wid)}")
        st.check(until(lambda: saved_full() is True), "the button's fullscreen saved")
        st.check(until(lambda: FULL and FULL[-1] == "true"), f"the page heard the button: {FULL[-1:]}")
        CLICKS.append("head-full")
        st.check(until(lambda: size(wid) == (1000, 700)), f"the button left it: {size(wid)}")
        stop(proc)

        # A minimised window returns by itself (the KDE no-trap path): seconds here.
        proc, log, wid, state = start(None, ("--minimise-minutes", "0.03"))
        COMMANDS.append({"window": {"minimise": True}})
        st.check(until(lambda: not st.toplevels(), 10), "minimised before the timer")
        st.check(until(lambda: st.toplevels(), 15), "the timer brought it back")
        stop(proc)
        # A handler that raises still lets the resize land, so only the log shows it.
        for lg in logs:
            lg.flush()
            lg.seek(0)
            st.check("Traceback" not in lg.read(), "the window logged no traceback")
        print("OK: mini orb, saved F11 fullscreen, minimise with its ways back, and the tray icon")
        return 0
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        for lg in logs:
            lg.flush()
            lg.seek(0)
            print("--- window log", lg.read()[-1500:], file=sys.stderr)
        return 1
    finally:
        gateway.close()
        for p in running:
            if p.poll() is None:
                p.terminate()
        httpd.shutdown()
        if wm is not None:
            wm.terminate()


if __name__ == "__main__":
    if "/xvfb-run." not in os.environ.get("XAUTHORITY", ""):
        sys.exit(f"refusing to run on a real display: start {os.path.basename(__file__)}"
                 " through its xvfb-run launcher")
    sys.exit(main())

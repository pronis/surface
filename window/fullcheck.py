#!/usr/bin/env python3
"""The F11 cockpit comes back fullscreen after another window took the fullscreen over.

Run by fullcheck.sh, by hand, on a live Hyprland session: the bug lives in the
compositor's own rules, which no virtual display has. Omarchy sets
`misc:on_focus_under_fullscreen = 1`, so a window that takes focus over a
fullscreen one (a browser `xdg-open` raised) takes the fullscreen with it;
`follow_fullscreen` hides the cockpit under it and shows it again when it ends.
The remap meets the `hai-popup` rule, which pins it, and Hyprland ignores a
pinned window's fullscreen request: the cockpit came back 480x320, the GTK floor.

Everything runs on an empty workspace with its own window, state file and pages;
the owner's workspace is put back at the end. Asserts, from `hyprctl clients`:

* a saved fullscreen opens the cockpit filling the monitor;
* a focused window mapping over it takes the fullscreen, and the cockpit hides;
* once that window leaves fullscreen, the cockpit is fullscreen again, unpinned.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import pathlib
import socketserver
import subprocess
import sys
import tempfile
import threading

HERE = pathlib.Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("window_optionscheck", HERE / "optionscheck.py")
oc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(oc)
st = oc.st

TAKEOVER = """import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
w = Gtk.Window(title="pronis fullcheck takeover")
w.set_default_size(400, 300)
w.connect("destroy", Gtk.main_quit)
w.show_all()
Gtk.main()
"""


def hypr_json(what):
    return json.loads(subprocess.run(["hyprctl", "-j", *what.split()], capture_output=True, text=True,
                                     check=True, timeout=5).stdout)


def lua(code):
    return subprocess.run(["hyprctl", "repl", code], capture_output=True, text=True,
                          check=True, timeout=5).stdout.strip()


def client(pid, title=None):
    return next((c for c in hypr_json("clients") if c["pid"] == pid and c["mapped"]
                 and (title is None or c["title"].endswith(title))), None)


def show(c):
    if c is None:
        return "unmapped"
    return f"{c['size'][0]}x{c['size'][1]} fullscreen {c['fullscreen']} pinned {c['pinned']}"


def launch(state_file, port, gw_port):
    token = state_file.parent / "token"
    token.write_text("selftest")
    log = tempfile.TemporaryFile("w+")
    env = dict(os.environ, PRONIS_WINDOW_STATE=str(state_file),
               XDG_DATA_HOME=str(state_file.parent / "data"),
               XDG_CACHE_HOME=str(state_file.parent / "cache"))
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "window.py"),
         "--url", f"http://127.0.0.1:{port}/avatar/index.html?gw=ws://127.0.0.1:{gw_port}&token=x",
         "--cockpit-url", f"http://127.0.0.1:{port}/index.html?gw=ws://127.0.0.1:{gw_port}",
         "--dashboard-size", "1000x700", "--exit-after", "120", "--mute",
         "--token-file", str(token)],
        stdout=log, stderr=subprocess.STDOUT, env=env)
    return proc, log


def main():
    if lua("return 1") != "1":
        print("SKIP: hyprctl repl does not answer Lua (Hyprland older than 0.56)")
        return 0
    option = hypr_json("getoption misc:on_focus_under_fullscreen").get("int")
    if option != 1:
        print(f"SKIP: misc:on_focus_under_fullscreen is {option}, not 1: no takeover to follow")
        return 0
    monitor = next(m for m in hypr_json("monitors") if m["focused"])
    home = monitor["activeWorkspace"]["id"]
    screen = [round(monitor["width"] / monitor["scale"]), round(monitor["height"] / monitor["scale"])]
    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.TCPServer(
        ("127.0.0.1", 0), functools.partial(oc.Handler, directory=str(HERE.parent / "cockpit")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    gateway = st.StubGateway()
    running, logs = [], []
    lua("hl.dispatch(hl.dsp.focus({workspace = 'empty'}))")
    try:
        state = pathlib.Path(tempfile.mkdtemp(prefix="pronis-full-")) / "window.json"
        state.write_text(json.dumps({"options": {"full": True}}))
        proc, log = launch(state, httpd.server_address[1], gateway.port)
        running.append(proc)
        logs.append(log)
        mine = functools.partial(client, proc.pid, "Pronis avatar")
        st.check(oc.until(mine, 60), "the window mapped")
        oc.COMMANDS.append({"open": "cockpit"})

        def full(c):
            return c and c["fullscreen"] == 2 and c["size"] == screen and not c["pinned"]

        st.check(oc.until(lambda: full(mine()), 30),
                 f"saved fullscreen opened the cockpit at {screen}: {show(mine())}")
        other = subprocess.Popen([sys.executable, "-c", TAKEOVER],
                                 env=dict(os.environ, GDK_BACKEND="wayland"))
        running.append(other)
        st.check(oc.until(lambda: (client(other.pid) or {}).get("fullscreen") == 2, 15),
                 f"a focused window took the fullscreen over: {show(client(other.pid))}")
        st.check(oc.until(lambda: mine() is None, 10),
                 f"the cockpit hid under it: {show(mine())}")
        lua(f"for _, c in ipairs(hl.get_windows()) do if c.pid == {other.pid} and c.fullscreen == 2 "
            "then hl.dispatch(hl.dsp.window.fullscreen({mode = 'fullscreen', window = c})) end end")
        st.check(oc.until(lambda: full(mine()), 10),
                 f"the cockpit came back fullscreen at {screen}: {show(mine())}")
        log.flush()
        log.seek(0)
        st.check("Traceback" not in log.read(), "the window logged no traceback")
        print("OK: the F11 cockpit survives another window's fullscreen takeover")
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
                p.wait(timeout=10)
        httpd.shutdown()
        lua(f"hl.dispatch(hl.dsp.focus({{workspace = {int(home)}}}))")


if __name__ == "__main__":
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        sys.exit("SKIP: no Hyprland session: this check runs on the live compositor, by hand")
    sys.exit(main())

#!/usr/bin/env python3
"""The README's picture of the cockpit: the real window (orb in the header) on cockpit/selftest.py's fake gateway.

    cd hai-surface && GDK_BACKEND=x11 WEBKIT_DISABLE_DMABUF_RENDERER=1 \\
      xvfb-run -a -s "-screen 0 1600x900x24 -extension GLX" \\
      sh -c "PYTHONPATH=src:$(ls -d .venv/lib/python3*/site-packages) \\
             python3 window/cockpitshot.py OUT.png"

The orb is clicked open to the cockpit at the screen's size (1600x900: wide enough that every
tab shows its name), on a fresh install's layout and theme, with an ordinary morning's mail and
agenda, a healthy box and the orb listening. Fixture data only, on a virtual display only: the
window gets a throwaway token, state and web store, and never the owner's gateway.
"""
import functools
import http.server
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
COCKPIT = HERE.parent / "cockpit"
OUT = pathlib.Path(sys.argv[1]).resolve()
sys.path.insert(0, str(COCKPIT))
import gi  # noqa: E402
import selftest  # noqa: E402  fake gateway + static whitelist (cockpit/selftest.py)

gi.require_version("Gdk", "3.0")
from gi.repository import Gdk  # noqa: E402

sys.path.insert(0, str(HERE))
import window as window_mod  # noqa: E402  imports gi lazily

# The closed window and where its orb ends, as window/selftest.py sizes and clicks it.
SIZE = (240, round(240 * window_mod.FACE_RATIO) + window_mod.DOCK_STRIP)
ORB_BOTTOM = SIZE[1] - window_mod.DOCK_STRIP

# The gate's fixtures are built to break the page (markup in every name, a failing tool, a risky
# approval, an unfinished setup); the README shows an ordinary morning on a fresh install's layout.
selftest.FRAMES[:] = [f for f in selftest.FRAMES if f[0] == "budget"]
selftest.SETUP_FINISHED.set()
selftest.LAYOUT_ANSWER[:] = [json.loads((COCKPIT / "layout-default.json").read_text())]
selftest.MORNING_VIEW.update(owner="Sam", mail={"profile": True, "calendar_domains": [], "accounts": [
    {"name": "sam@example.org", "offline": True, "synced": selftest._ago(0), "messages": [
        {"from": "Lea Martin", "subject": "Slides for Thursday", "date": selftest._ago(1), "read": False},
        {"from": "Bike shop", "subject": "Your repair is ready", "date": selftest._ago(2), "read": False},
        {"from": "Tom", "subject": "Climbing on Saturday?", "date": selftest._ago(30), "read": True},
    ]}]})
selftest.MORNING_VIEW["today"].update(
    events=[{"title": "Team standup", "all_day": False, "start": "09:30", "end": "09:45"},
            {"title": "Dentist", "all_day": False, "start": "17:00", "end": "17:30"}],
    tasks=[{"text": "Send the slides to Lea", "due": None, "overdue": False}])
selftest.MORNING_VIEW["weather"].update(temp=9, sky="clear", high=11, low=3, rain=10)
selftest.MORNING_VIEW["prospects"] = {"pending": []}
doctor = pathlib.Path(tempfile.mkdtemp(prefix="cockpitshot-doctor-")) / "doctor.json"
report = json.loads((COCKPIT / "fixtures/doctor-last.json").read_text())
doctor.write_text(json.dumps({**report, "parts": [{**p, "status": "up"} for p in report["parts"]]}))
selftest.Handler.static["/data/doctor.json"] = str(doctor)
selftest.BRIEF["dawn"].update(
    text="A quiet morning: Lea wants the slides before Thursday, and the bike is ready to collect.",
    quote={"text": "Well begun is half done.", "author": "Aristotle", "work": "Politics"})

# A window manager, as window/selftest.py runs: without one the orb's click never opens the cockpit.
wm = subprocess.Popen(["openbox", "--sm-disable"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      env=dict(os.environ, XDG_CONFIG_HOME=tempfile.mkdtemp(), XDG_CACHE_HOME=tempfile.mkdtemp()))
os.chdir(COCKPIT)
gateway = http.server.ThreadingHTTPServer(("127.0.0.1", selftest.PORT), selftest.Handler)
threading.Thread(target=gateway.serve_forever, daemon=True).start()
# The orb's page from `cockpit/` (its `avatar` symlink), as pronis-cockpit.service serves it: the fake
# gateway's whitelist does not carry it.
avatar = http.server.ThreadingHTTPServer(
    ("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(COCKPIT)))
threading.Thread(target=avatar.serve_forever, daemon=True).start()

GW = f"ws://127.0.0.1:{selftest.PORT}/ws"
root = Gdk.get_default_root_window()
WIDTH, HEIGHT = root.get_width(), root.get_height()
scratch = pathlib.Path(tempfile.mkdtemp(prefix="cockpitshot-"))
(scratch / "token").write_text("selftest")
cockpit_url = f"http://127.0.0.1:{selftest.PORT}/index.html?gw={GW}&token=selftest&mode=morning"
window = subprocess.Popen(
    [sys.executable, str(HERE / "window.py"),
     "--url", f"http://127.0.0.1:{avatar.server_address[1]}/avatar/index.html?gw={GW}",
     "--cockpit-url", cockpit_url, "--token-file", str(scratch / "token"),
     "--size", f"{SIZE[0]}x{SIZE[1]}", "--dashboard-size", f"{WIDTH}x{HEIGHT}", "--margin", "0",
     "--exit-after", "90", "--mute",
     "--voice-key", "", "--summon-key", ""],
    env=dict(os.environ, WEBKIT_DISABLE_COMPOSITING_MODE="1", PRONIS_WINDOW_STATE=str(scratch / "window.json"),
             XDG_DATA_HOME=str(scratch / "data"), XDG_CACHE_HOME=str(scratch / "cache")))


def xdotool(*argv: str) -> str:
    return subprocess.run(["xdotool", *argv], capture_output=True, text=True, check=False).stdout.strip()


wid = ""
for _ in range(60):
    wid = xdotool("search", "--onlyvisible", "--name", window_mod.TITLE).split("\n")[0]
    if wid:
        break
    time.sleep(0.5)
assert wid, "the window never mapped"
time.sleep(12)  # a click before the orb page has loaded never reaches the window
# Just above the orb's lower edge opens the cockpit (window/selftest.py clicks the same line).
geo = dict(line.split("=") for line in xdotool("getwindowgeometry", "--shell", wid).splitlines())
x, y, w = (int(geo[k]) for k in ("X", "Y", "WIDTH"))
xdotool("mousemove", "--sync", str(x + w // 2), str(y + ORB_BOTTOM - 20), "click", "1")
time.sleep(15)  # the cockpit loads and its panels fill from the fixtures
# The listening face (its smile), as the voice lane turns it on (avatar/state.js); the newest socket is the cockpit's.
selftest.send_frame(selftest.PAGE_SOCKET[0], json.dumps(
    {"type": "CUSTOM", "name": "sense.listening", "value": {"active": True}}).encode(), mask=False)
time.sleep(2)
Gdk.pixbuf_get_from_window(root, 0, 0, WIDTH, HEIGHT).savev(str(OUT), "png", [], [])
print(OUT)
window.terminate()
window.wait(10)
wm.terminate()

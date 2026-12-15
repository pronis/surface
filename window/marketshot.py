#!/usr/bin/env python3
"""Pictures of the Marketplace in real WebKitGTK (the cockpit window's engine), for looking at.

    cd surface && GDK_BACKEND=x11 WEBKIT_DISABLE_DMABUF_RENDERER=1 \\
      xvfb-run -a -s "-screen 0 1440x900x24 -extension GLX" \\
      sh -c "PYTHONPATH=src:$(ls -d .venv/lib/python3*/site-packages) \\
             python3 window/marketshot.py OUT_DIR [PRONIS_OS_ROOT [ART_DIR]]"

PRONIS_OS_ROOT (default: the folder this repo sits in) is a composition checkout: its
`machine/addons/addons.py` gives the addon rows and `addons.py images` their card
pictures, its `machine/install/companions.py read` the companion rows and
`machine/install/companion-images/` their icons, and ART_DIR (default: its
`machine/addons/art/`) each addon's card illustration, all inlined as data URIs. The
rows' state on this box is replaced by fixture state (addons at a fresh install's defaults; companions
some installed, one outdated, one installing, one waiting, one failed), so the pictures show fixture state only.

The page runs on cockpit/selftest.py's fake gateway, never a real one, and on a
virtual display only (never the desktop): xdotool moves the virtual pointer for
the hover picture. Writes PNGs to OUT_DIR, in every theme and mode, at 1440x900 and
390x844: each tab, an addon's details, a keyboard-focused card (an addon's
name, a companion's docs link), a hovered card, an installing companion mid-download and an outdated one,
and a failed install. Prints the empty space above each grid (pane top to first
card) and every element that scrolls, so a regression there shows as a number.
"""
import base64
import json
import os
import pathlib
import subprocess
import sys
import threading

HERE = pathlib.Path(__file__).resolve().parent
COCKPIT = HERE.parent / "cockpit"
OUT = pathlib.Path(sys.argv[1]).resolve()
ROOT = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else HERE.parent.parent).resolve()
# The addons' card illustrations, <id>.webp (default: the checkout's own machine/addons/art).
ART = pathlib.Path(sys.argv[3] if len(sys.argv) > 3 else ROOT / "machine/addons/art").resolve()
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(COCKPIT))
os.chdir(COCKPIT)
from http.server import ThreadingHTTPServer  # noqa: E402

import selftest  # noqa: E402  fake gateway + static whitelist


def data_uri(path: pathlib.Path) -> str:
    kind = {".png": "png", ".webp": "webp", ".jpg": "jpeg", ".jpeg": "jpeg"}[path.suffix.lower()]
    return f"data:image/{kind};base64," + base64.b64encode(path.read_bytes()).decode()


def cli(*argv: str) -> dict:
    return json.loads(subprocess.run([sys.executable, *argv], cwd=ROOT, capture_output=True, text=True,
                                     check=True).stdout)


def addon_rows() -> list[dict]:
    rows = cli("machine/addons/addons.py")["addons"]
    pics = cli("machine/addons/addons.py", "images")
    assert rows and pics, f"no addon rows or pictures under {ROOT}"
    # Fixture state: a fresh install's, so the README picture is what a stranger sees: each addon at its
    # catalogue default (an unpublished one never on), downloaded only when on.
    for row in rows:
        art = ART / f"{row['id']}.webp"
        on = bool(row.get("default")) and not row.get("unpublished")
        row.update(enabled=on, installed=on, new=False, error=None,
                   image=data_uri(pathlib.Path(pics[row["id"]])) if row["id"] in pics else None,
                   art=data_uri(art) if art.exists() else None)
    return rows


def app_rows() -> list[dict]:
    rows = cli("machine/install/companions.py", "read")["companions"]
    assert rows, f"no companion rows under {ROOT}"
    icons = ROOT / "machine/install/companion-images"
    for i, row in enumerate(rows):
        image = icons / pathlib.Path(row["image"]).name if row.get("image") else None
        row.update(installed=i % 3 == 0, outdated=i == 3, chosen=i % 3 == 0,
                   image=data_uri(image) if image and image.exists() else None)
    return rows


ADDONS = addon_rows()
APPS = app_rows()
selftest.current_rows = lambda: ADDONS
selftest.APP_ROWS[:] = APPS
# Held mid-download: the second not-installed app downloads, the next one waits.
missing = [r["id"] for r in APPS if not r["installed"]]
selftest.APP_RUN.update(state="running", step=2, hold=True, queue=[(missing[1], False), (missing[2], False)])
server = ThreadingHTTPServer(("127.0.0.1", selftest.PORT), selftest.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = (f"http://127.0.0.1:{selftest.PORT}/index.html?gw=ws://127.0.0.1:{selftest.PORT}/ws"
       "&token=selftest&mode=board")

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, WebKit2  # noqa: E402

try:
    gi.require_foreign("cairo")
    CAIRO = True
except ImportError:
    CAIRO = False

win = Gtk.Window(title="marketshot")
win.set_default_size(1440, 900)
view = WebKit2.WebView()
view.set_is_muted(True)
win.add(view)
win.connect("destroy", Gtk.main_quit)
win.show_all()
view.load_uri(URL)

# The empty space above the first card: pane top to card top, and what sits between.
GAP = """(() => { const p = [...document.querySelectorAll('.market-pane')].find(p => p.offsetParent);
  const c = p && p.querySelector('.market-card'); const t = document.querySelector('.market-top');
  if (!c) return 'no card';
  const r = (e) => e.getBoundingClientRect();
  return {pane: p.id, tabsBottomToCard: Math.round(r(c).top - r(t).bottom), paneTopToCard: Math.round(r(c).top - r(p).top),
    status: [document.getElementById('market-status').offsetHeight, getComputedStyle(document.getElementById('market-status')).marginBottom],
    run: document.getElementById('market-run').hidden ? 'hidden' : document.getElementById('market-run').offsetHeight,
    scrollers: [...document.querySelectorAll('dialog[open], dialog[open] *')].filter((e) => e.offsetParent !== null || e.tagName === 'DIALOG')
      .filter((e) => /auto|scroll/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight + 1)
      .map((e) => `${e.tagName.toLowerCase()}#${e.id}.${[...e.classList].join('.')}:${e.scrollHeight}/${e.clientHeight}`)}; })()"""


def tab(name):
    return f"document.querySelector('#market-tabs [data-tab={name}]').click()"


def card_of(pane, nth):
    return f"document.querySelectorAll('#market-{pane} .market-card')[{nth}]"


HELD = list(selftest.APP_RUN["queue"])


def fail():
    # The next poll finds the run ended, the app it was downloading recorded failed with companions.sh's reason.
    head = HELD[0][0]
    selftest.APP_RUN.update(state="failed", error=f"companions.sh --only {head} exited 1", queue=[],
                            failed={head: f"download failed: https://example.invalid/{head}.tar.gz"})


def resume():
    # Running again, seen by the page at its next opening (each theme and size reopens it).
    selftest.APP_RUN.update(state="running", error=None, queue=list(HELD), failed={})


# (javascript run first, milliseconds to wait, picture name or None, pointer target or None)
STEPS = [
    ("window.pronisPanels.open('marketplace')", 2500, None, None),
    ("", 300, "addons", None),
    (tab("companions"), 900, "companions", None),
    (f"{card_of('companions', 4)}.querySelector('.market-docs').focus()", 400, "companions-focus", None),
    # Focus scrolled the pane at 390px: back to the top, so the later pictures start from the first card.
    ("document.activeElement.blur(); document.getElementById('market-companions').scrollTop = 0", 200, None, None),
    ("", 500, "companions-hover", ("companions", 1)),
    (tab("addons"), 600, None, None),
    (f"{card_of('addons', 1)}.querySelector('.market-open').focus()", 400, "addons-focus", None),
    ("document.activeElement.blur()", 200, None, None),
    ("", 500, "addons-hover", ("addons", 2)),
    (f"{card_of('addons', 1)}.querySelector('.market-open').click()", 1200, "addon-details", "away"),
    ("document.querySelector('#market-addons .market-back').click()", 300, None, None),
    (tab("companions"), 300, None, None),
    (fail, 2500, "companions-failed", None),
    (resume, 100, None, None),
]

state = {"i": 0, "theme": 0, "size": 0}
THEMES = selftest.LOOKS  # every theme in each mode (model.js), the default dark last
SIZES = [(1440, 900), (390, 844)]


def js(source, done=None):
    def back(v, result):
        try:
            value = v.evaluate_javascript_finish(result)
            text = value.to_json(0) if value else None
        except GLib.Error as exc:
            text = f"error: {exc.message}"
        if done:
            done(text)
    view.evaluate_javascript(source, -1, None, None, None, back)


def pointer(target):
    # The virtual display's pointer only (xvfb-run's DISPLAY): the page answers :hover to it.
    if target == "away":
        subprocess.run(["xdotool", "mousemove", "1", "1"], check=False)
        return
    pane, nth = target

    def go(text):
        box = json.loads(text)
        x, y = win.get_position()
        subprocess.run(["xdotool", "mousemove", str(x + int(box["x"])), str(y + int(box["y"]))], check=False)
    js(f"(() => {{ const r = {card_of(pane, nth)}.getBoundingClientRect();"
       " return {x: r.left + r.width * .6, y: r.top + r.height * .7}; })()", go)


def snap(name):
    w, h = SIZES[state["size"]]
    file = OUT / f"market-{name}-{THEMES[state['theme']]}-{w}.png"

    def done(v, result):
        v.get_snapshot_finish(result).write_to_png(str(file))
        print(file, flush=True)
        GLib.timeout_add(100, step)
    if CAIRO:
        view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE, None, done)
        return
    # Without python3-gi-cairo the snapshot cannot cross into Python: read the same pixels off the window.
    Gdk.pixbuf_get_from_window(win.get_window(), 0, 0, w, h).savev(str(file), "png", [], [])
    print(file, flush=True)
    GLib.timeout_add(100, step)


def step():
    if state["i"] >= len(STEPS):
        state["i"] = 0
        state["theme"] += 1
        if state["theme"] >= len(THEMES):
            state["theme"] = 0
            state["size"] += 1
            if state["size"] >= len(SIZES):
                Gtk.main_quit()
                return False
        w, h = SIZES[state["size"]]
        win.resize(w, h)
        js("window.pronisPanels.close('marketplace')")
        GLib.timeout_add(800, step)
        return False
    if state["i"] == 0:
        js(selftest.look_js(THEMES[state['theme']]))
    source, wait, name, target = STEPS[state["i"]]
    state["i"] += 1
    if callable(source):
        source()
    elif source:
        js(source)
    if target:
        pointer(target)

    def after():
        if name:
            if name in ("addons", "companions", "companions-failed"):
                js(GAP, lambda t: print(f"gap {name} {THEMES[state['theme']]} {SIZES[state['size']][0]}: {t}", flush=True))
            snap(name)
        else:
            step()
        return False
    GLib.timeout_add(wait, after)
    return False


GLib.timeout_add(6000, step)  # the page loads and lays out first
GLib.timeout_add(240000, lambda: (print("timed out", flush=True), Gtk.main_quit(), False)[2])
Gtk.main()

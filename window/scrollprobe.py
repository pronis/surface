#!/usr/bin/env python3
"""Price scrolling the Background (jobs) panel in real WebKitGTK, one CSS or JS
variant at a time: frames presented, the gap between frames (p50/p90/max ms) and
the web process's CPU while the panel scrolls 12px every animation frame.

    cd hai-surface && GDK_BACKEND=x11 WEBKIT_DISABLE_DMABUF_RENDERER=1 \
      PROBE=base,flat xvfb-run -a -s "-screen 0 1440x900x24 -extension GLX" \
      sh -c "PYTHONPATH=src:$(ls -d .venv/lib/python3*/site-packages) \\
             python3 window/scrollprobe.py cockpit 1440 900 30"

The last argument is how many jobs the fake gateway lists (cockpit/selftest.py's
three, repeated). Runs on a virtual display only (never the desktop). Xvfb
renders without the GPU, so read the variants against each other, not as the
live window's numbers. PROBE names the variants (default: all). Found on
2026-11-16 that the body's two live radial gradients, repainted under the
translucent panel each frame, cost about a fifth of the frames (cockpit/bench.py);
the jobs rows' controls and text cost nothing measurable.

PROBE_PAGE=market scrolls the Marketplace's Addons grid instead, filled with each
addon's real card picture (from the checkouts beside this repo) repeated, to price
the pictures and the overlay's blur. Found on 2026-11-24: neither the pictures nor
the blur cost frames; the lifted panel's own layer and inset line over the dialog
took a third of them (p50 34 ms to 21 ms per frame).
"""
import base64
import json
import os
import pathlib
import sys
import threading
import time

COCKPIT = pathlib.Path(sys.argv[1]).resolve()
W, H, JOBS = int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
sys.path.insert(0, str(COCKPIT))
os.chdir(COCKPIT)
from http.server import ThreadingHTTPServer  # noqa: E402

import selftest  # noqa: E402  fake gateway + static whitelist
from renderer_ab import ticks, web_process  # noqa: E402

base = selftest.JOBS_VIEW["jobs"]
selftest.JOBS_VIEW["jobs"] = [dict(base[i % len(base)], id=f"{base[i % len(base)]['id']}-{i}")
                              for i in range(JOBS)]
server = ThreadingHTTPServer(("127.0.0.1", selftest.PORT), selftest.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = (f"http://127.0.0.1:{selftest.PORT}/index.html?gw=ws://127.0.0.1:{selftest.PORT}/ws"
       "&token=selftest&mode=board")

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

HZ = os.sysconf("SC_CLK_TCK")
SECONDS = 6

PAGE = os.environ.get("PROBE_PAGE", "jobs")
TARGET = "#market-addons" if PAGE == "market" else "#jobs-list"


def market_rows() -> list[dict]:
    """Each addon's card picture beside this repo (hai-os/hai-*/docs), inlined, three times over."""
    root = COCKPIT.parent.parent
    pics = sorted(root.glob("hai-*/docs/marketplace-card.png")) + sorted(root.glob("hai-surface/addons/*/docs/marketplace-card.png"))
    assert pics, f"no card pictures under {root}"
    rows = []
    for n in range(3):
        for i, pic in enumerate(pics):
            rows.append({"id": f"a{n}-{i}", "name": pic.parent.parent.name, "tier": "supported", "enabled": True,
                         "installed": True, "default": True, "description": "word " * 40,
                         "image": "data:image/png;base64," + base64.b64encode(pic.read_bytes()).decode()})
    return rows


# Each is CSS laid over the page, or JS run in it when it starts with "JS:".
VARIANTS = {
    "base": "",
    "base-again": "",
    # What the page drew before bench.png: the two lights as live gradients.
    "live-lights": "body{background:radial-gradient(120% 70% at 18% -10%, rgba(var(--teal), .09),"
                   " transparent 60%),radial-gradient(80% 60% at 100% 100%, rgba(var(--violet), .06),"
                   " transparent 60%),var(--bg)!important}",
    "flat-body": "body{background:var(--bg)!important}",
    "no-blur": ".reader,.reader::backdrop{backdrop-filter:none!important}",
    "no-images": ".market-shot img{visibility:hidden!important}",
    "no-radius": "*,*::before,*::after{border-radius:0!important}",
    "no-shadow": "*,*::before,*::after{box-shadow:none!important;text-shadow:none!important}",
    "no-bg": "*,*::before,*::after{background:none!important}html,body{background:#0b1114!important}",
    "lift-plain": ".reader.lift>.panel{background:none!important;box-shadow:none!important}",
    "lift-noshadow": ".reader.lift>.panel{box-shadow:none!important}",
    "lift-nogradient": ".reader.lift>.panel{background:var(--layer-1)!important}",
    "cards-plain": ".market-card{background:none!important}",
    "reader-solid": ".reader{background:#11181c!important;backdrop-filter:none!important}",
    "no-filter": "*,*::before,*::after{backdrop-filter:none!important;filter:none!important}",
    "no-controls": ".jobs select,.jobs input,.jobs button,.jobs .chip{visibility:hidden!important}",
    "flat": "*,*::before,*::after{background:none!important;box-shadow:none!important;"
            "backdrop-filter:none!important;filter:none!important;text-shadow:none!important;"
            "border-radius:0!important}html,body{background:#0b1114!important}",
    # Last: it replaces the rows for good.
    "text-only": "JS:for (const j of document.querySelectorAll('#jobs-list .job'))"
                 "{const p=document.createElement('p');p.style.height=j.offsetHeight+'px';"
                 "p.style.margin='0';p.textContent=j.textContent.slice(0,120);j.replaceWith(p);}",
}

SETUP = """(() => {
  let b = document.querySelector('%s');
  while (b && !(b.scrollHeight > b.clientHeight && /auto|scroll/.test(getComputedStyle(b).overflowY)))
    b = b.parentElement;
  if (!b) { const t = document.querySelector('%s'); document.title = 'NOSCROLL ' + (t ? t.querySelectorAll('img').length + ' imgs, ' + t.scrollHeight + 'px' : 'absent'); return; }
  window.__box = b; b.scrollTop = 0;
  let s = document.getElementById('probe-style');
  if (!s) { s = document.createElement('style'); s.id = 'probe-style'; document.head.append(s); }
  const v = %s;
  if (v.startsWith('JS:')) { (new Function(v.slice(3)))(); s.textContent = ''; } else s.textContent = v;
  window.__range = b.scrollHeight - b.clientHeight;
})()"""
RUN = """(() => {
  const b = window.__box; let dir = 1, last = 0; const gaps = [];
  const t0 = performance.now();
  const step = (t) => {
    if (last) gaps.push(t - last); last = t;
    b.scrollTop += 12 * dir;
    if (b.scrollTop >= window.__range - 1) dir = -1; if (b.scrollTop <= 0) dir = 1;
    if (t - t0 < %d) requestAnimationFrame(step);
    else {
      const l = gaps.slice().sort((a, b) => a - b);
      const q = (p) => l[Math.min(l.length - 1, Math.floor(p * l.length))].toFixed(0);
      document.title = 'R ' + JSON.stringify({frames: l.length + 1, p50: q(.5), p90: q(.9),
        max: q(.999), range: window.__range});
    }
  };
  requestAnimationFrame(step);
})()"""

win = Gtk.Window(title="scrollprobe")
win.set_default_size(W, H)
view = WebKit2.WebView()
view.set_is_muted(True)
win.add(view)
win.connect("destroy", Gtk.main_quit)
win.show_all()
view.load_uri(URL)


def js(source):
    view.run_javascript(source, None, None, None)


wanted = os.environ.get("PROBE", ",".join(VARIANTS)).split(",")
plan = [(k, v) for k, v in VARIANTS.items() if k in wanted]
state = {"i": 0, "pid": None, "mark": 0, "all": 0, "t": 0.0}


def step():
    state["pid"] = state["pid"] or web_process(os.getpid())
    if state["i"] >= len(plan):
        Gtk.main_quit()
        return False
    js(SETUP % (TARGET, TARGET, json.dumps(plan[state["i"]][1])))

    def go():
        pid = state["pid"]
        state["mark"], state["all"], state["t"] = ticks(pid, pid), ticks(pid), time.monotonic()
        js(RUN % (SECONDS * 1000))
        return False

    GLib.timeout_add(1500, go)
    return False


def on_title(v, _):
    t = v.get_title() or ""
    if t.startswith("NOSCROLL"):
        print(f"{TARGET} has nothing to scroll: {t[9:]}", flush=True)
        Gtk.main_quit()
    elif t.startswith("R "):
        took = time.monotonic() - state["t"]
        pid = state["pid"]
        main = (ticks(pid, pid) - state["mark"]) / HZ / took * 100
        every = (ticks(pid) - state["all"]) / HZ / took * 100
        print(f"{plan[state['i']][0]:12s} main {main:4.0f}% all {every:4.0f}%  {t[2:]}", flush=True)
        state["i"] += 1
        js("document.title = ''")
        GLib.timeout_add(500, step)


view.connect("notify::title", on_title)
if PAGE == "market":
    # Opened the way the header's + opens it, then handed the rows the gateway would send.
    # The rows land after the fake gateway's own answer to the opening's ask, which would replace them.
    GLib.timeout_add(6000, lambda: (js("window.haiPanels.open('marketplace')"), False)[1])
    GLib.timeout_add(8000, lambda: (js(f"import('./marketplace.js').then(m => m.marketplaceRead("
                                       f"{{addons: {json.dumps(market_rows())}}}))"), False)[1])
GLib.timeout_add(9000, step)  # the page loads and lays out first
GLib.timeout_add(300000, lambda: (Gtk.main_quit(), False)[1])
Gtk.main()

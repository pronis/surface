#!/usr/bin/env python3
"""Price typing into the Home journal box in real WebKitGTK, one CSS or JS variant
at a time: the web process's CPU (its main thread, and all its threads) idle and while
typing 10 keys a second, each key's input-to-frame latency (p50/p90/max ms), and the
ring's frames in the idle leg.

    cd hai-surface && GDK_BACKEND=x11 WEBKIT_DISABLE_DMABUF_RENDERER=1 \
      PROBE=base,no-ring xvfb-run -a -s "-screen 0 2880x1800x24 -extension GLX" \
      sh -c "PYTHONPATH=src:$(ls -d .venv/lib/python3*/site-packages) \\
             python3 window/typeprobe.py cockpit 2880 1800"

Runs on a virtual display only (never the desktop), serving the page with
cockpit/selftest.py's fake gateway. Xvfb renders without the GPU, so read the
numbers against each other, not as the live window's. PROBE names the variants
(default: all). Found on 2026-10-22 that the ring's canvas, not the box, cost the lag.
"""
import json
import os
import pathlib
import sys
import threading
import time

COCKPIT = pathlib.Path(sys.argv[1]).resolve()
W, H = int(sys.argv[2]), int(sys.argv[3])
sys.path.insert(0, str(COCKPIT))
os.chdir(COCKPIT)
from http.server import ThreadingHTTPServer  # noqa: E402

import selftest  # noqa: E402  fake gateway + static whitelist
from renderer_ab import ticks, web_process  # noqa: E402

server = ThreadingHTTPServer(("127.0.0.1", selftest.PORT), selftest.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = (f"http://127.0.0.1:{selftest.PORT}/index.html?gw=ws://127.0.0.1:{selftest.PORT}/ws"
       "&token=selftest&mode=morning")

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

HZ = os.sysconf("SC_CLK_TCK")
TEXT = ("Today I worked on the cockpit and the journal box. " * 60)[:3000]

# Each is CSS laid over the page, or JS run in it when it starts with "JS:".
VARIANTS = {
    "base": "",
    "no-ring": "#dawn-ring{display:none!important}",
    "no-clock-shadow": ".dawn-clock{text-shadow:none!important}",
    "no-dawn-bg": ".dawn,body[data-phase] .dawn{background:var(--layer-1)!important}",
    "bg-scroll": "main{background-attachment:scroll!important}",
    "no-radius": "body{border-radius:0!important;overflow:visible!important}",
    # The focused journal freezes the ring (morning.js typing()); RING: variants blur it so
    # the idle leg prices the ring's frames, with the CSS after the prefix laid over the page.
    "ring": "RING:",
    "ring-flat": "RING:*,*::before,*::after{background:none!important;box-shadow:none!important;"
                 "backdrop-filter:none!important;filter:none!important;text-shadow:none!important}"
                 "html,body{background:#0b1114!important}",
    "ring-no-glow": "RING:.dawn-clock{text-shadow:none!important}",
    "ring-no-grid": "RING:main{background-image:none!important}",
    "ring-plain-panel": "RING:.dawn,body[data-phase] .dawn{background:#11161c!important}",
    "ring-quiet": "RING:main{background-image:none!important}"
                  "body{background:#090c10!important}.dawn-clock{text-shadow:none!important}"
                  ".dawn,.dawn.playing,body[data-phase] .dawn{background:#11161c!important;"
                  "box-shadow:none!important}",
    "ring-quiet-square": "RING:main{background-image:none!important}"
                         "body{background:#090c10!important}.dawn-clock{text-shadow:none!important}"
                         ".dawn,.dawn.playing,body[data-phase] .dawn{background:#11161c!important;"
                         "box-shadow:none!important}.dawn-stage canvas{left:calc(var(--ring-x)"
                         " - var(--ring-d) / 2)!important;width:var(--ring-d)!important;"
                         "height:var(--ring-d)!important}",
    "ring-square": "RING:.dawn-stage canvas{left:calc(var(--ring-x) - var(--ring-d) / 2)!important;"
                   "width:var(--ring-d)!important;height:var(--ring-d)!important}",
    "small-canvas": "JS:const c=document.getElementById('dawn-ring');c.width=300;c.height=300;",
}

SETUP = """(() => {
  const e = document.getElementById('journal-entry');
  e.value = %s; e.focus(); e.setSelectionRange(e.value.length, e.value.length);
  let s = document.getElementById('probe-style');
  if (!s) {
    s = document.createElement('style'); s.id = 'probe-style'; document.head.append(s);
  }
  const v = %s;
  if (v.startsWith('JS:')) { (new Function(v.slice(3)))(); s.textContent = ''; }
  else if (v.startsWith('RING:')) { document.activeElement.blur(); s.textContent = v.slice(5); }
  else s.textContent = v;
  if (!window.__counted) {  // count the ring's frames: each starts with a clearRect
    window.__counted = true; const c = CanvasRenderingContext2D.prototype, o = c.clearRect;
    c.clearRect = function (...a) {
      if (this.canvas.id === 'dawn-ring') window.__draws++; return o.apply(this, a);
    };
  }
  window.__lat = []; window.__draws = 0; clearInterval(window.__typer);
})()"""
TYPE = """(() => {
  const e = document.getElementById('journal-entry'); e.focus();
  window.__idleDraws = window.__draws;
  window.__typer = setInterval(() => {
    const t0 = performance.now();
    document.execCommand('insertText', false, 'abcdefghij '[window.__lat.length %% 11]);
    requestAnimationFrame(() => setTimeout(() => window.__lat.push(performance.now() - t0), 0));
  }, %d);
})()"""
REPORT = """(() => {
  clearInterval(window.__typer);
  const l = window.__lat.slice().sort((a, b) => a - b);
  const q = (p) => l.length ? l[Math.min(l.length - 1, Math.floor(p * l.length))].toFixed(0) : '-';
  document.title = 'R ' + JSON.stringify(
    {frames: window.__idleDraws, n: l.length, p50: q(.5), p90: q(.9), max: q(.999)});
})()"""
INTERVAL_MS = 100


win = Gtk.Window(title="typeprobe")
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
state = {"i": 0, "pid": None, "mark": 0, "all": 0, "t": 0.0,
         "idle": (0.0, 0.0), "typed": (0.0, 0.0)}


def measure_start():
    pid = state["pid"]
    state["mark"], state["all"], state["t"] = ticks(pid, pid), ticks(pid), time.monotonic()


def measure_end():
    """The web process's main thread and all its threads, in % of a core."""
    took = time.monotonic() - state["t"]
    pid = state["pid"]
    return ((ticks(pid, pid) - state["mark"]) / HZ / took * 100,
            (ticks(pid) - state["all"]) / HZ / took * 100)


def step():
    state["pid"] = state["pid"] or web_process(os.getpid())
    if state["i"] >= len(plan):
        Gtk.main_quit()
        return False
    js(SETUP % (json.dumps(TEXT), json.dumps(plan[state["i"]][1])))

    def idle_start():
        js("window.__draws = 0")
        measure_start()
        GLib.timeout_add(6000, idle_end)
        return False

    def idle_end():
        state["idle"] = measure_end()
        js(TYPE % INTERVAL_MS)
        measure_start()
        GLib.timeout_add(8000, type_end)
        return False

    def type_end():
        state["typed"] = measure_end()
        js(REPORT)
        return False

    GLib.timeout_add(1500, idle_start)
    return False


def on_title(v, _):
    t = v.get_title() or ""
    if t.startswith("R "):
        (im, ia), (tm, ta) = state["idle"], state["typed"]
        print(f"{plan[state['i']][0]:17s} idle main {im:4.0f}% all {ia:4.0f}%  "
              f"typing main {tm:4.0f}% all {ta:4.0f}%  latency ms {t[2:]}", flush=True)
        state["i"] += 1
        GLib.timeout_add(500, step)


view.connect("notify::title", on_title)
GLib.timeout_add(9000, step)  # the page loads and lays out first
GLib.timeout_add(300000, lambda: (Gtk.main_quit(), False)[1])
Gtk.main()

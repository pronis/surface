"""Time how long the cockpit takes to open against the live services.

Loads the served cockpit (pronis-cockpit.service, :18704) in a headless browser
with a throwaway profile, the same URL the window builds, and prints when each
stage landed: the page's scripts, the socket going live, the stored layout
arriving, the panels being placed, and the page's {placed} post the window
waits on before it shows itself (window/window.py's `unblank`), then what
entering and leaving edit mode costs. `--doc handbook` (or `blueprint`) then
times opening that library page in the reader instead: from the request to
the page painted, the frame's load included when the page is framed. One cold load, then warm reloads in the
same profile, since the window keeps its cache between opens.
`--shot PNG` with `--doc` then opens the page once more, prints where its
Share button sits (never pressing it) and saves a screenshot of the reader;
`--hover hands` on the blueprint first rests the pointer on that part, to see its hover card.

    python3 cockpit/loadtime.py [--runs 3] [--url http://127.0.0.1:18704/index.html]
    env -u DISPLAY -u WAYLAND_DISPLAY xvfb-run -a -s "-screen 0 1920x1200x24" /usr/bin/python3 cockpit/loadtime.py --webkit

`--webkit` times the engine the real window uses; it keeps localStorage between runs, so its
"cold" run is cold for the HTTP cache only. :18704 always serves the main checkout: to time a
worktree, serve its `cockpit/` yourself and pass `--url`.

Reads the cockpit's token file itself (window/window.py's default) and
hands it to the page as `window.pronisToken` over devtools, the way the window's
user script does (window/shared.py `token_script`), so the token never reaches
a command line or a URL.
"""
import argparse
import base64
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
# window/ carries its own selftest.py, so cockpit/'s is imported before
# window/ is on the path at all: window puts it back at the front.
sys.path.insert(0, str(HERE))
from selftest import CDP, DIES_WITH_PARENT, chrome_binary, free_port  # noqa: E402

sys.path.insert(0, str(HERE.parent / "window"))
from shared import default_token_file, own_origin, read_token, token_script  # noqa: E402

DEBUG_PORT = free_port()
# Seconds to wait after the layout for late answers; --settle sets it.
SETTLE = 0.3

# Timestamps (ms since navigation start) for each stage the page reports.
RECORDER = """
(() => {
  const t = (window.__lt = {});
  const at = (k) => { if (!(k in t)) t[k] = Math.round(performance.now()); };
  // Summed time spent inside a function, as t["<name>-ms"] and a call count.
  const spent = (owner, name, key) => {
    const fn = owner && owner[name];
    if (typeof fn !== "function") return;
    owner[name] = function (...a) {
      const s = performance.now();
      try { return fn.apply(this, a); } finally {
        const d = performance.now() - s;
        t[key + "-ms"] = Math.round((t[key + "-ms"] || 0) + d);
        // Per element, when the first argument is one: which panel cost what.
        const who = a[0] && a[0].dataset && a[0].dataset.surface;
        if (who && d >= 5) t[key + ":" + who] = Math.round(d);
        t[key + "-n"] = (t[key + "-n"] || 0) + 1;
      }
    };
  };
  document.addEventListener("DOMContentLoaded", () => {
    at("domcontentloaded");
    // Classic scripts have run by now; the render path calls these through
    // their owners, so wrapping them here times every call.
    if (window.GridStack) {
      spent(window.GridStack, "init", "gs-init");
      spent(window.GridStack.prototype, "makeWidget", "gs-makeWidget");
      spent(window.GridStack.prototype, "removeWidget", "gs-removeWidget");
    }
    if (window.CockpitLayout) spent(window.CockpitLayout, "showPage", "showPage");
    // Registered after every script's own listener, so it runs last.
    document.addEventListener("pronis:layout", () => at("layout-listeners-done"), { once: true });
    const grid = document.getElementById("grid");
    if (!grid) return;
    new MutationObserver(() => { if (grid.classList.contains("grid-stack")) at("grid-placed"); })
      .observe(grid, { attributes: true, attributeFilter: ["class"] });
  });
  window.addEventListener("load", () => at("load"));
  // Chrome has no window to post to; stand one in so layout.js's {placed}
  // (what the window now un-hides on) is timed too. WebKit's is timed in Python.
  if (!window.webkit) window.webkit = { messageHandlers: { pronis: { postMessage: (m) => {
    if (m && m.placed) at("placed");
  } } } };
  // Every ask the page sends and the first answer of each name, so a panel's
  // content is timed, not only the layout around it.
  const Socket = window.WebSocket;
  window.WebSocket = class extends Socket {
    constructor(...a) {
      super(...a);
      this.addEventListener("message", (e) => {
        let m = {};
        try { m = JSON.parse(e.data); } catch { /* not JSON */ }
        if (m.name) at("got-" + m.name);
      });
    }
    send(data) {
      try { at("ask-" + JSON.parse(data).type); } catch { /* not JSON */ }
      return super.send(data);
    }
  };
  document.addEventListener("pronis:link", (e) => at("link-" + e.detail.status));
  document.addEventListener("pronis:layout-answer", (e) => at("answer-" + e.detail.name));
  document.addEventListener("pronis:layout", () => at("layout-rendered"));
})();
"""

# Entering and leaving edit mode on the page as it opened, timed from the
# attribute write through edit.js's reaction and the layout it dirtied. The
# layout's save is stubbed: leaving edit mode saves, and this runs against the
# live gateway.
EDIT_TIMING = """
(() => {
  const t = window.__lt, body = document.body;
  window.CockpitLayout.save = () => false;
  let s = performance.now();
  body.dataset.edit = "on";
  // Queued after the attribute write, so after every MutationObserver on it.
  queueMicrotask(() => {
    void body.offsetHeight;
    t["edit-enter-ms"] = Math.round(performance.now() - s);
    s = performance.now();
    delete body.dataset.edit;
    queueMicrotask(() => {
      void body.offsetHeight;
      t["edit-leave-ms"] = Math.round(performance.now() - s);
    });
  });
})()
"""

COLLECT = """
(() => ({
  marks: window.__lt,
  resources: performance.getEntriesByType("resource").map((r) => ({
    name: r.name.replace(location.origin, "").split("?")[0],
    start: Math.round(r.startTime), end: Math.round(r.responseEnd),
    kb: Math.round(r.transferSize / 1024), body: Math.round(r.decodedBodySize / 1024),
  })),
}))()
"""

# Opening a library page in the reader, from the request to the page painted:
# a framed page counts its frame's load, a native one its root element, then
# two frames so the paint itself is in the figure. Closes the reader after.
DOC_TIMING = """
((id) => new Promise((done) => {
  const body = document.getElementById("reader-body");
  const start = performance.now();
  const painted = () => requestAnimationFrame(() => requestAnimationFrame(() => {
    const ms = Math.round(performance.now() - start);
    document.getElementById("reader").close();
    done(ms);
  }));
  const seen = new MutationObserver(() => {
    const frame = body.querySelector("iframe");
    if (body.querySelector(".doc, .blueprint")) { seen.disconnect(); painted(); }
    else if (frame) { seen.disconnect(); frame.addEventListener("load", painted, { once: true }); }
  });
  seen.observe(body, { childList: true, subtree: true });
  document.dispatchEvent(new CustomEvent("pronis:library", { detail: { id, title: id } }));
  setTimeout(() => done(-1), 15000);
}))
"""


def time_doc(cdp, doc, runs):
    """Open library page `doc` once cold and `runs` times warm on the page as it loaded."""
    for run in range(runs + 1):
        ms = cdp.evaluate(f"{DOC_TIMING}({json.dumps(doc)})")
        print(f"== {doc} {'cold' if run == 0 else f'warm {run}'}: open-to-paint={ms}ms")
        time.sleep(0.3)


# The page opened once more and left open, for a screenshot: what the reader
# shows and where its Share sits. Never presses Share, which saves a file.
OPEN_FOR_SHOT = """
((id) => new Promise((done) => {
  const body = document.getElementById("reader-body");
  const seen = () => {
    if (!body.querySelector(".doc, .blueprint")) return false;
    const b = document.querySelector("#reader .share button");
    const r = b && b.getBoundingClientRect();
    done({ share: b ? { text: b.textContent, x: Math.round(r.x), y: Math.round(r.y),
                        w: Math.round(r.width), h: Math.round(r.height), hidden: b.hidden } : null,
           width: Math.round(body.querySelector(".doc, .blueprint").getBoundingClientRect().width) });
    return true;
  };
  const watch = new MutationObserver(() => { if (seen()) watch.disconnect(); });
  watch.observe(body, { childList: true, subtree: true });
  document.dispatchEvent(new CustomEvent("pronis:library", { detail: { id, title: id } }));
  setTimeout(() => done(null), 15000);
}))
"""


def shot_doc(cdp, doc, path, hover=None):
    """Open `doc` once more, print its Share button's text and place, save a PNG to `path`.

    With `hover`, the pointer first rests on that blueprint part, so the shot shows its hover card.
    """
    print(f"== {doc} opened for the shot: {cdp.evaluate(f'{OPEN_FOR_SHOT}({json.dumps(doc)})')}")
    time.sleep(0.5)  # the reader's fonts and images
    if hover:
        # Headless Chrome reports no hover (and ignores an emulated one), and the blueprint shows
        # no card on such a device: the page is told it has a pointer that hovers.
        cdp.evaluate("""(() => { const real = window.matchMedia.bind(window);
          window.matchMedia = (q) => (/hover:\\s*hover/.test(q) ? { matches: true, media: q } : real(q)); })()""")
        # A point that lands on the part itself: a part's box also covers guide lines and gaps.
        box = cdp.evaluate(f"""(() => {{ const id = {json.dumps(hover)};
          for (const g of document.querySelectorAll(`[data-slot="${{id}}"]`)) {{
            const r = g.getBoundingClientRect();
            for (let fx = 0.1; fx < 1; fx += 0.1) for (let fy = 0.2; fy < 1; fy += 0.3) {{
              const x = r.x + r.width * fx, y = r.y + r.height * fy;
              if (document.elementFromPoint(x, y)?.closest("[data-slot]")?.dataset.slot === id) return {{ x, y }};
            }}
          }}
          return null; }})()""")
        if not box:
            raise SystemExit(f"no blueprint part {hover!r} under the pointer anywhere on the page")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=box["x"], y=box["y"])
        time.sleep(0.4)  # the card's fade
        size = cdp.evaluate("document.querySelector('.bp-tip.show')?.innerText.length ?? null")
        print(f"   hover card: {size} chars")
    png = cdp.call("Page.captureScreenshot", format="png")["data"]
    pathlib.Path(path).write_bytes(base64.b64decode(png))
    print(f"   screenshot: {path}")


def target(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
        return next(t["webSocketDebuggerUrl"] for t in json.load(r) if t["type"] == "page")


def measure(cdp, url):
    cdp.call("Page.navigate", url=url)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        got = cdp.evaluate("window.__lt && window.__lt.load && window.__lt['layout-rendered']"
                           " ? 1 : 0")
        if got:
            break
        time.sleep(0.1)
    time.sleep(SETTLE)  # let late marks (a slow socket, a panel's content) land
    cdp.evaluate(EDIT_TIMING)
    return cdp.evaluate(COLLECT)


def webkit(url, runs, hand_token):
    """The same stages in WebKitGTK, the engine the real window runs.

    `finished` is the load-changed FINISHED the window un-hides itself on,
    timed from load_uri; the page's own marks are from its navigation start.
    Needs a display: run it under `env -u WAYLAND_DISPLAY GDK_BACKEND=x11 xvfb-run -a`, never on
    the desktop (with WAYLAND_DISPLAY set, GTK opens its window on the Wayland screen anyway).
    """
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import GLib, Gtk, WebKit2

    content = WebKit2.UserContentManager()
    content.add_script(WebKit2.UserScript(
        hand_token + RECORDER, WebKit2.UserContentInjectedFrames.TOP_FRAME,
        WebKit2.UserScriptInjectionTime.START, None, None))
    view = WebKit2.WebView.new_with_user_content_manager(content)
    win = Gtk.Window()
    win.set_default_size(1440, 900)
    win.add(view)
    win.show_all()
    state = {"run": 0, "t0": 0.0, "finished": None, "placed": None}

    # The page's {placed} post, which the real window un-hides the cockpit on.
    def on_message(_manager, message):
        if '"placed"' in message.get_js_value().to_json(0) and state["placed"] is None:
            state["placed"] = round((time.monotonic() - state["t0"]) * 1000)

    content.register_script_message_handler("pronis")
    content.connect("script-message-received::pronis", on_message)

    def start():
        state["t0"] = time.monotonic()
        state["placed"] = None
        view.load_uri(url)
        return False

    def on_load(_view, ev):
        if ev == WebKit2.LoadEvent.FINISHED:
            state["finished"] = round((time.monotonic() - state["t0"]) * 1000)
            GLib.timeout_add(2500, collect)

    def collect():
        view.evaluate_javascript(EDIT_TIMING, -1, None, None, None, None)
        GLib.timeout_add(300, read)
        return False

    def read():
        view.evaluate_javascript("JSON.stringify(window.__lt || {})", -1, None, None, None, done)
        return False

    def done(_view, result):
        marks = json.loads(view.evaluate_javascript_finish(result).to_string())
        marks = sorted(marks.items(), key=lambda kv: kv[1])
        label = "cold" if state["run"] == 0 else f"warm {state['run']}"
        print(f"== webkit {label}: finished={state['finished']}  placed={state['placed']}  "
              + "  ".join(f"{k}={v}" for k, v in marks), flush=True)
        state["run"] += 1
        if state["run"] > runs:
            Gtk.main_quit()
        else:
            GLib.idle_add(start)

    view.connect("load-changed", on_load)
    GLib.idle_add(start)
    GLib.timeout_add(60_000, Gtk.main_quit)
    Gtk.main()


def main():
    global SETTLE
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url", default="http://127.0.0.1:18704/index.html")
    p.add_argument("--runs", type=int, default=3, help="warm reloads after the cold one")
    p.add_argument("--webkit", action="store_true",
                   help="time WebKitGTK instead of headless Chrome (run under xvfb-run -a, WAYLAND_DISPLAY unset)")
    p.add_argument("--settle", type=float, default=SETTLE,
                   help="seconds to wait after the layout for the panels' content to arrive")
    p.add_argument("--doc", help="time opening this library page (handbook, blueprint) instead")
    p.add_argument("--shot", metavar="PNG",
                   help="with --doc: open the page once more and save a screenshot here")
    p.add_argument("--hover", metavar="PART", help="with --shot on the blueprint: rest the pointer on this part (hands)")
    args = p.parse_args()
    SETTLE = args.settle
    url = args.url
    hand_token = token_script(read_token(default_token_file()), [own_origin(url)]) or ""
    if args.webkit:
        return webkit(url, args.runs, hand_token)

    profile = tempfile.mkdtemp(prefix="cockpit-loadtime-")
    browser = subprocess.Popen(
        [*DIES_WITH_PARENT, chrome_binary(), "--headless=old", "--no-sandbox", "--disable-crash-reporter",
         # A check plays the morning music; it must never reach the speakers.
         "--mute-audio",
         "--ozone-platform=headless", "--window-size=1440,900", f"--user-data-dir={profile}",
         f"--remote-debugging-port={DEBUG_PORT}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                cdp = CDP(target(DEBUG_PORT))
                break
            except (OSError, StopIteration):
                time.sleep(0.1)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source=hand_token + RECORDER)
        if args.doc:
            measure(cdp, url)
            time_doc(cdp, args.doc, args.runs)
            return args.shot and shot_doc(cdp, args.doc, args.shot, args.hover)
        for run in range(args.runs + 1):
            result = measure(cdp, url)
            label = "cold" if run == 0 else f"warm {run}"
            marks = sorted((result["marks"] or {}).items(), key=lambda kv: kv[1])
            print(f"== {label}: " + "  ".join(f"{k}={v}" for k, v in marks))
            if run == 0:
                for r in sorted(result["resources"], key=lambda r: -(r["end"] - r["start"]))[:12]:
                    print(f"   {r['end'] - r['start']:5d}ms  {r['start']:5d}->{r['end']:5d}"
                          f"  {r['kb']:5d}KB sent {r['body']:5d}KB  {r['name']}")
    finally:
        browser.kill()
        browser.wait()
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    main()

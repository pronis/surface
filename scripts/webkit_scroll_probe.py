"""Checks that the Desktop senses panel keeps its scroll place in WebKitGTK, the engine the
cockpit window uses, against the cockpit running on this computer.

Why: WebKitGTK sets a scroll box back to the top when its content is replaced, and headless
Chromium does not, so the selftest cannot see a panel jumping to the top on its 30-second
redraw (2026-12-19, fixed by keepScroll in cockpit/checks.js).

Run, with xvfb installed and the cockpit up on :18704:

    unset WAYLAND_DISPLAY
    rm -rf ~/.cache/webkit_scroll_probe.py ~/.local/share/webkit_scroll_probe.py
    GDK_BACKEND=x11 WEBKIT_DISABLE_DMABUF_RENDERER=1 xvfb-run -a \
      -s "-screen 0 1600x1000x24 -extension GLX" python3 scripts/webkit_scroll_probe.py now

"now" opens a row of the Now tab and waits for a redraw; "watching" only waits on the Watching
tab. It prints, before, after the click (Now only) and 31 s later, the panel's scrollTop (body),
the row's top on screen (head) and the panel's scrollHeight (sh): body and head stay the same
when the place is kept. WebKit caches the page's scripts in the two
folders named after this script, so delete them first or an older checks.js runs. Of what the
page sends over its sockets only the token frame and health.read go out; everything else is
dropped.
"""

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "window"))
import gi  # noqa: E402
from shared import default_token_file, read_token  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

TAB = sys.argv[1]  # now | watching
PRELUDE = (
    "window.pronisToken = "
    + json.dumps(read_token(default_token_file()))
    + """;
const realSend = WebSocket.prototype.send;
WebSocket.prototype.send = function (data) {
  let frame;
  try { frame = JSON.parse(data); } catch (e) { return; }
  const keys = Object.keys(frame || {}).join();
  if (keys === "token" || frame?.type === "health.read") return realSend.call(this, data);
};"""
)
SETUP = """(async () => { const wait=(ms)=>new Promise(r=>setTimeout(r,ms));
 window.CockpitLayout.showPage("setup"); await wait(1500);
 const tab='__TAB__'; if (tab==='watching') { document.querySelector('#checks-tabs [data-tab=watching]').click(); await wait(500); }
 const box=document.getElementById(tab==='now'?'checks-now':'checks-watching'); const b=box.closest('.panel-body'); window.__b=b; window.__box=box;
 const sel = tab==='now' ? '.check-head' : '[data-check] > label b';
 const hs=[...box.querySelectorAll(sel)]; const t=hs[Math.floor(hs.length*0.6)];
 t.scrollIntoView({block:'center'}); await wait(300);
 window.__key = t.closest('[data-check]').dataset.check; window.__sel=sel;
 const st=()=>{ const h=[...window.__box.querySelectorAll(`[data-check="${CSS.escape(window.__key)}"]`)].map(x=>x.querySelector(window.__sel)).find(Boolean); return {body:Math.round(b.scrollTop), head:Math.round(h.getBoundingClientRect().top), sh:b.scrollHeight}; };
 const log=[['before',st()]];
 if (tab==='now') { const h=box.querySelector(`[data-check="${CSS.escape(window.__key)}"] .check-head`); h.focus(); h.click(); await wait(400); log.push(['click',st()]); }
 for (let i=0;i<1;i++){ await wait(31000); log.push(['+'+(31*(i+1))+'s',st()]); }
 document.title='R '+JSON.stringify(log); })()""".replace("__TAB__", TAB)
win = Gtk.Window()
win.set_default_size(1600, 1000)
ucm = WebKit2.UserContentManager()
ucm.add_script(
    WebKit2.UserScript.new(
        PRELUDE,
        WebKit2.UserContentInjectedFrames.TOP_FRAME,
        WebKit2.UserScriptInjectionTime.START,
        None,
        None,
    )
)
view = WebKit2.WebView.new_with_user_content_manager(ucm)
win.add(view)
win.show_all()
view.load_uri("http://127.0.0.1:18704/")


def go():
    view.evaluate_javascript(SETUP, -1, None, None, None, None, None)
    return False


def poll():
    t = view.get_title() or ""
    if t.startswith("R "):
        print(t[2:])
        Gtk.main_quit()
        return False
    return True


GLib.timeout_add(7000, go)
GLib.timeout_add(500, poll)
GLib.timeout_add(140000, Gtk.main_quit)
Gtk.main()

#!/usr/bin/env python3
"""The cockpit terminal's keyboard around a floated approval, in the real window.

window.py (WebKitGTK) under openbox (kwin_x11 fallback) on a virtual display, serving the real
cockpit page from cockpit/selftest.py's fake gateway with one probe script
added. The probe reports where focus is, whether the page holds the keyboard
claim, what is topmost over the Approve button, and every keystroke the page
sends to the terminal socket. Input is real X events (xdotool).

It grades: typing after Approve, clicking the terminal after Approve, the card
over a maximised terminal and under F11, and a sloppy press on the card's text.
Written for the 2026-09-27 report (Approve left the keyboard on <body>, and a
maximised terminal hid the cards); cockpit/selftest.py's notices leg is the gate,
this is what grades the same path in WebKitGTK. Set MOUSE=1 to turn the pane's
mouse reporting on first, as Claude Code does.

Launched by focuscheck.sh under xvfb-run, with the system python3 (GTK).
"""

# ruff: noqa: E501  (the probe is a JavaScript page script, kept readable as one block)
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "cockpit"))
import selftest as st  # noqa: E402
from shared import TITLE  # noqa: E402  (the script's own directory)

PORT = 38751
st.PORT = PORT
PROBES: list = []
STATE: dict = {}

PROBE_JS = r"""
(() => {
  const post = (o) => fetch('/probe', {method: 'POST', body: JSON.stringify(o)}).catch(() => {});
  const desc1 = (e) => !e ? 'null' : e.tagName + (e.id ? '#' + e.id : '') + (e.className && typeof e.className === 'string' ? '.' + e.className.split(' ').join('.') : '');
  const desc = (e) => !e ? 'null' : desc1(e) + (e.parentElement ? ' < ' + desc1(e.parentElement) + (e.parentElement.parentElement ? ' < ' + desc1(e.parentElement.parentElement) : '') : '');
  const send = WebSocket.prototype.send;
  WebSocket.prototype.send = function (d) {
    try { const m = JSON.parse(d); if (m.input !== undefined) post({ev: 'input', input: m.input}); } catch (e) {}
    return send.call(this, d);
  };
  for (const t of ['focusin', 'focusout', 'keydown', 'mousedown']) {
    document.addEventListener(t, (e) => post({ev: t, target: desc(e.target), key: e.key, active: desc(document.activeElement)}), true);
  }
  window.addEventListener('focus', () => post({ev: 'window-focus'}));
  window.addEventListener('blur', () => post({ev: 'window-blur'}));
  const rect = (el) => { if (!el) return null; const r = el.getBoundingClientRect(); return r.width ? {x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height} : null; };
  setInterval(() => {
    const approve = document.querySelector('#approval-notices .approval button.approve:not([disabled])');
    const ar = rect(approve);
    const screen = document.getElementById('terminal-screen');
    const sr = rect(screen);
    const top = (r) => r ? desc(document.elementFromPoint(r.x, r.y)) : null;
    post({ev: 'state', active: desc(document.activeElement), hasFocus: document.hasFocus(),
      claimed: Boolean(document.querySelector('dialog[open]')) || Boolean(screen?.contains(document.activeElement)),
      approve: ar, approveTop: top(ar), approveId: approve?.closest('.approval')?.dataset.approval,
      card: rect(document.querySelector('#approval-notices .approval:not(.answered) h3')),
      screen: sr, screenTop: top(sr), max: rect(document.getElementById('terminal-max')),
      maxOn: Boolean(document.querySelector('.terminal-panel.max')),
      notices: document.querySelectorAll('#approval-notices .approval').length,
      inner: [innerWidth, innerHeight], tabs: document.querySelectorAll('.term-tab').length});
  }, 200);
})();
"""


class H(st.Handler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            body = (
                (REPO / "cockpit/index.html")
                .read_text()
                .replace("</body>", '<script src="/probe.js"></script></body>')
                .encode()
            )
            return self._send(body, "text/html")
        if path == "/probe.js":
            return self._send(PROBE_JS.encode(), "text/javascript")
        if path.startswith("/avatar/"):
            # picked from a listing, so the requested path never reaches the disk
            files = (p for p in (REPO / "avatar").rglob("*") if p.is_file())
            if f := next((p for p in files if f"/{p.relative_to(REPO).as_posix()}" == path), None):
                return self._send(
                    f.read_bytes(),
                    {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}.get(
                        f.suffix, "application/octet-stream"
                    ),
                )
        return super().do_GET()

    def do_POST(self):
        if self.path == "/probe":
            n = int(self.headers.get("Content-Length") or 0)
            msg = json.loads(self.rfile.read(n))
            if msg.get("ev") == "state":
                STATE.clear()
                STATE.update(msg)
            else:
                PROBES.append((time.time(), msg))
            return self._send(b"{}", "application/json")
        return super().do_POST()

    def _send(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()


def until(fn, seconds=15.0):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.2)
    return None


def start_wm():
    """openbox preferred (no KDE deps to pull in), kwin_x11 as a fallback."""
    if shutil.which("openbox"):
        home = tempfile.mkdtemp(prefix="pronis-openbox-")
        env = dict(os.environ, XDG_CONFIG_HOME=home, XDG_CACHE_HOME=home)
        wm = subprocess.Popen(
            ["openbox", "--sm-disable"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env
        )
        name = "openbox"
    else:
        wm = subprocess.Popen(
            ["dbus-run-session", f"--config-file={REPO / 'window' / 'private-bus.conf'}", "--", "kwin_x11"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        name = "kwin_x11"
    until(lambda: "window id" in run("xprop", "-root", "_NET_SUPPORTING_WM_CHECK"), 20)
    return wm, name


def inject_approval(n):
    tr = st.Translator("thread-focus")
    for ev in tr.named(
        "approval_requested",
        {
            "agent": "omp",
            "approval_id": f"f-{n}",
            "tool": "bash",
            "arguments": {"cmd": f"echo {n}"},
        },
    ):
        st.send_frame(st.PAGE_SOCKET[0], json.dumps(ev).encode(), mask=False)


failures = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg, flush=True)
    if not ok:
        failures.append(msg)


def main():
    st.TERMINAL_STATE.append(
        {"name": "hai-cat-1", "key": "cat", "title": "cat", "state": "waiting", "cwd": "/tmp"}
    )
    server = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    wm, wm_name = start_wm()
    print("wm:", wm_name if wm.poll() is None else "none")
    tmp = Path(tempfile.mkdtemp())
    (tmp / "token").write_text("selftest")
    base = f"http://127.0.0.1:{PORT}"
    gw = f"ws://127.0.0.1:{PORT}/ws"
    log = open(tmp / "window.log", "w")
    win = subprocess.Popen(
        [
            "python3",
            str(REPO / "window/window.py"),
            "--url",
            f"{base}/avatar/index.html?gw={gw}",
            "--cockpit-url",
            f"{base}/index.html?gw={gw}&mode=coding&terminal=hai-cat-1",
            "--token-file",
            str(tmp / "token"),
            "--size",
            "240x300",
            "--margin",
            "0",
            "--dashboard-size",
            "1200x800",
            "--exit-after",
            "400",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=dict(
            os.environ,
            GDK_BACKEND="x11",
            WEBKIT_DISABLE_COMPOSITING_MODE="1",
            WEBKIT_DISABLE_DMABUF_RENDERER="1",
            PRONIS_WINDOW_STATE=str(tmp / "w.json"),
            # WebKit keeps page storage under these; the live window's are left alone
            XDG_DATA_HOME=str(tmp / "data"),
            XDG_CACHE_HOME=str(tmp / "cache"),
        ),
    )
    try:
        wid = until(lambda: run("xdotool", "search", "--name", TITLE).split(), 60)[0]

        def geo():
            out = run("xdotool", "getwindowgeometry", "--shell", wid)
            return {k: int(v) for k, v in (kv.split("=") for kv in out.split() if "=" in kv)}

        g = geo()
        run(
            "xdotool",
            "mousemove",
            "--sync",
            str(g["X"] + g["WIDTH"] // 2),
            str(g["Y"] + 30),
            "click",
            "1",
        )
        until(lambda: geo()["WIDTH"] == 1200, 30)
        until(lambda: STATE.get("screen") and STATE.get("tabs"), 30)
        time.sleep(1.5)
        if os.environ.get("MOUSE"):
            with st.TERMINAL_LOCK:
                for c in st.TERMINAL_CLIENTS:
                    st.send_frame(
                        c,
                        json.dumps({"output": "\x1b[?1000h\x1b[?1003h\x1b[?1006h"}).encode(),
                        mask=False,
                    )
            time.sleep(0.5)

        def at(r):
            g = geo()
            s = g["WIDTH"] / STATE["inner"][0]
            return str(int(g["X"] + r["x"] * s)), str(int(g["Y"] + r["y"] * s))

        def focus_name():
            return run("xdotool", "getwindowname", run("xdotool", "getwindowfocus"))

        def typed(text, label):
            PROBES.clear()
            run("xdotool", "type", "--delay", "40", text)
            time.sleep(0.8)
            got = "".join(m["input"] for _, m in PROBES if m["ev"] == "input")
            check(
                got == text,
                f"{label}: typed {text!r}, terminal got {got!r} "
                f"(active={STATE.get('active')}, hasFocus={STATE.get('hasFocus')}, "
                f"claimed={STATE.get('claimed')}, xfocus={focus_name()!r})",
            )
            if got != text:
                for _, m in PROBES:
                    print("      ", m)

        def click_terminal():
            x, y = at(STATE["screen"])
            run("xdotool", "mousemove", "--sync", x, y, "click", "1")
            time.sleep(0.5)

        def approve(label, n):
            inject_approval(n)
            if not until(lambda: STATE.get("approveId") == f"f-{n}", 10):
                check(
                    False,
                    f"{label}: approval f-{n} never showed (notices={STATE.get('notices')}, "
                    f"top={STATE.get('approveTop')})",
                )
                return False
            run("import", "-window", "root", f"{tempfile.gettempdir()}/focuscheck-{n}.png")
            check(
                STATE["approveTop"].startswith("BUTTON"),
                f"{label}: Approve button is topmost at its centre ({STATE['approveTop']})",
            )
            PROBES.clear()
            x, y = at(STATE["approve"])
            run("xdotool", "mousemove", "--sync", x, y, "click", "1")
            time.sleep(1.0)
            print(
                "      after approve:",
                {k: STATE.get(k) for k in ("active", "hasFocus", "claimed", "notices")},
                "xfocus",
                focus_name(),
            )
            for _, m in PROBES:
                if m["ev"] != "input":
                    print("       ", m)
            return True

        # A: baseline
        click_terminal()
        typed("a1", "A baseline, normal size")
        # B: approval, normal size
        if approve("B normal", 1):
            typed("b0", "B right after Approve, no click")
            click_terminal()
            typed("b2", "B after Approve + click on terminal")
        # C: maximised terminal
        x, y = at(STATE["max"])
        run("xdotool", "mousemove", "--sync", x, y, "click", "1")
        time.sleep(0.8)
        check(STATE.get("maxOn"), "C terminal maximised")
        click_terminal()
        typed("c1", "C maximised baseline")
        if approve("C max", 2):
            click_terminal()
            typed("c2", "C maximised, after Approve + click on terminal")
        # D: F11 fullscreen (still maximised)
        click_terminal()
        run("xdotool", "key", "F11")
        time.sleep(2.0)
        click_terminal()
        typed("d1", "D F11 fullscreen baseline")
        if approve("D F11", 3):
            click_terminal()
            typed("d2", "D F11, after Approve + click on terminal")
        run("xdotool", "key", "F11")
        time.sleep(1.5)
        # E: un-max, press on the card's text with a small jitter (a sloppy click)
        x, y = at(STATE["max"])
        run("xdotool", "mousemove", "--sync", x, y, "click", "1")
        time.sleep(0.8)
        for label, full in (("E normal", False), ("E F11", True)):
            if full:
                click_terminal()
                run("xdotool", "key", "F11")
                time.sleep(2.0)
            inject_approval(10 + full)
            until(lambda: STATE.get("card"), 10)
            g0 = geo()
            x, y = at(STATE["card"])
            run("xdotool", "mousemove", "--sync", x, y, "mousedown", "1")
            for dx in (3, 6, 9, 12):
                run("xdotool", "mousemove", "--sync", str(int(x) + dx), y)
                time.sleep(0.05)
            run("xdotool", "mouseup", "1")
            time.sleep(1.0)
            print("      ", label, "geometry before", g0, "after", geo(), "xfocus", focus_name())
            click_terminal()
            typed(
                "e1" if not full else "e2",
                f"{label}: sloppy press on card text, then click terminal",
            )
            if full:
                run("xdotool", "key", "F11")
                time.sleep(1.5)
    finally:
        win.kill()
        wm.terminate()
        print("window log tail:", (tmp / "window.log").read_text()[-800:])
        shutil.rmtree(tmp, ignore_errors=True)
    print("FAILURES:", len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    # Only xvfb-run's private Xauthority means a virtual screen; anything else is the
    # owner's desktop, where xdotool would move their real mouse and keyboard (2026-10-12).
    if "/xvfb-run." not in os.environ.get("XAUTHORITY", ""):
        sys.exit(f"refusing to run on a real display: start {os.path.basename(__file__)}"
                 " through its xvfb-run launcher")
    sys.exit(main())

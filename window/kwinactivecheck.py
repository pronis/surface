#!/usr/bin/env python3
"""The cockpit page knows when the owner is in its window, on KDE, whatever WebKit says.

The real window.py (native Wayland) in kwinplacecheck.sh's private KWin, with a small page that
loads the real cockpit/keyboard.js and posts what `pronisInWindow` answers. The clipboard rule
follows that answer: on 2026-12-29 the page read as out of focus while the owner was in it, and
his image pastes were refused. Here the page always reads so, and only KWin's word can open it.

    sh window/kwinplacecheck.sh kwinactivecheck.py
"""

import http.server
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading

import gi

gi.require_version("Gtk", "3.0")
import kwinplacecheck as place  # noqa: E402
from gi.repository import Gtk  # noqa: E402
from kwinplacecheck import OTHER, TITLE, kwin_script, settle  # noqa: E402

KEYBOARD = pathlib.Path(__file__).resolve().parent.parent / "cockpit" / "keyboard.js"
# The orb page opens the cockpit as a notification's click does.
ORB = b"""<!doctype html><script>onload = () => setTimeout(() =>
  webkit.messageHandlers.pronis.postMessage({terminal: "claude-1"}), 500)</script>"""
COCKPIT = b"""<!doctype html><script>document.hasFocus = () => false</script>
<script src="keyboard.js"></script><script>
webkit.messageHandlers.pronis.postMessage({placed: true});
setInterval(() => fetch("/said", {method: "POST", body: JSON.stringify(window.pronisInWindow())}), 100)
</script>"""
SAID: list[bool] = []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body, kind = {"/avatar/index.html": (ORB, "text/html"), "/cockpit.html": (COCKPIT, "text/html"),
                      "/keyboard.js": (KEYBOARD.read_bytes(), "text/javascript")}.get(
                          self.path.split("?")[0], (b"", "text/plain"))
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        SAID.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


def said(want: bool, tries: int = 40) -> bool:
    """Whether the page comes to answer `want`, and still does a second later."""
    for _ in range(tries):
        settle(0.25)
        if SAID[-3:] == [want] * 3:
            settle(1.0)
            return SAID[-3:] == [want] * 3
    return False


def main() -> None:
    failures = []

    def grade(name, ok):
        print(f"{'ok' if ok else 'FAIL'}: {name}", flush=True)
        if not ok:
            failures.append(name)

    other = Gtk.Window(title=OTHER)
    other.set_default_size(300, 200)
    other.show_all()
    settle(1.0)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    folder = tempfile.mkdtemp()
    token = pathlib.Path(folder, "token")
    token.write_text("check")
    env = dict(os.environ, PRONIS_WINDOW_STATE=f"{folder}/window.json", WEBKIT_DISABLE_COMPOSITING_MODE="1",
               WEBKIT_DISABLE_DMABUF_RENDERER="1")
    proc = subprocess.Popen(
        ["python3", str(pathlib.Path(place.__file__).with_name("window.py")), "--mute", "--voice-key", "",
         "--summon-key", "", "--url", f"{base}/avatar/index.html", "--cockpit-url", f"{base}/cockpit.html",
         "--token-file", str(token), "--dashboard-size", "800x600", "--exit-after", "120"], env=env)
    activate = "for (const w of workspace.windowList()) if (w.caption.endsWith({t})) workspace.activeWindow = w;"

    def go(title):
        kwin_script(folder, "activecheck", activate.format(t=json.dumps(title)))

    try:
        for _ in range(120):
            settle(0.25)
            if SAID:
                break
        grade("the cockpit page opened", bool(SAID))
        go(OTHER)
        grade("another window has the focus: the page says he is not in it", said(False))
        go(TITLE)
        grade("he comes in: the page knows, and keeps knowing", said(True))
        go(OTHER)
        grade("he leaves: the page says so", said(False))
        go(TITLE)
        grade("he comes back: open again", said(True))
    finally:
        proc.terminate()
        proc.wait(10)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

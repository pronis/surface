#!/usr/bin/env python3
"""The cockpit page knows when the owner is in its window, on KDE, whatever WebKit says.

The real window.py (native Wayland) in kwinplacecheck.sh's private KWin, with a small page that
loads the real cockpit/keyboard.js and posts what `pronisInWindow` answers. The clipboard rule
follows that answer: on 2026-12-29 the page read as out of focus while the owner was in it, and
his image pastes were refused. Here the page always reads so, and only KWin's word can open it.
Then the clipboard itself, as the gateway uses it (`clipboard.run`): it never takes the focus.

    sh window/kwinplacecheck.sh kwinactivecheck.py
"""

import base64
import http.server
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import kwinplacecheck as place  # noqa: E402
from gi.repository import Gtk  # noqa: E402
from kwinplacecheck import OTHER, TITLE, kwin_script, settle  # noqa: E402

from surface.terminals import clipboard  # noqa: E402

KEYBOARD = ROOT / "cockpit" / "keyboard.js"
# The orb page opens the cockpit as a notification's click does.
ORB = b"""<!doctype html><script>onload = () => setTimeout(() =>
  webkit.messageHandlers.pronis.postMessage({terminal: "claude-1"}), 500)</script>"""
COCKPIT = b"""<!doctype html><script>document.hasFocus = () => false</script>
<script src="keyboard.js"></script><script>
webkit.messageHandlers.pronis.postMessage({placed: true});
const say = () => fetch("/said", {method: "POST", body: JSON.stringify(window.pronisInWindow())});
setInterval(say, 100);
addEventListener("pronis:active", say); // a loss of a few milliseconds falls between two ticks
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


def said(want: bool, tries: int = 120) -> bool:
    """Whether the page comes to answer `want`, and still does a second later."""
    for _ in range(tries):
        settle(0.25)
        if SAID[-3:] == [want] * 3:
            settle(1.0)
            return SAID[-3:] == [want] * 3
    return False


def paints_on_cpu(window: int) -> bool:
    """Whether every web process of the window was started with WebKit's CPU painting."""
    asked = []
    for proc in pathlib.Path("/proc").glob("[0-9]*"):
        try:
            name, rest = (proc / "stat").read_text().rsplit(")", 1)
            if name.endswith("(WebKitWebProces") and int(rest.split()[1]) == window:
                asked.append(b"WEBKIT_SKIA_ENABLE_CPU_RENDERING=1" in (proc / "environ").read_bytes().split(b"\0"))
        except OSError:  # ended meanwhile
            continue
    return bool(asked) and all(asked)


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
         "--token-file", str(token), "--dashboard-size", "800x600", "--exit-after", "230"], env=env)
    activate = "for (const w of workspace.windowList()) if (w.caption.endsWith({t})) workspace.activeWindow = w;"

    def go(title):
        kwin_script(folder, "activecheck", activate.format(t=json.dumps(title)))

    try:
        for _ in range(360):  # a hang guard: past 30 s beside the gate's other checks (2026-12-29)
            settle(0.25)
            if SAID:
                break
        grade("the cockpit page opened", bool(SAID))
        grade("its pages paint on the CPU, so no graphics cache builds up", paints_on_cpu(proc.pid))
        go(OTHER)
        grade("another window has the focus: the page says he is not in it", said(False))
        go(TITLE)
        grade("he comes in: the page knows, and keeps knowing", said(True))
        go(OTHER)
        grade("he leaves: the page says so", said(False))
        go(TITLE)
        grade("he comes back: open again", said(True))
        # wl-paste opened a window of its own at each read, so a paste's second read was refused (2026-12-29).
        path = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep)
                               if pathlib.Path(d).name != "clipshim")  # a cockpit tab's stand-ins
        clipboard._desktop = lambda: dict(os.environ, PATH=path, PYTHONPATH=str(ROOT / "src"))
        picture = b"\x89PNG\r\n\x1a\n" + os.urandom(3 * 2**20)  # more than a pipe holds at once
        since = len(SAID)

        def ask(op, mime="", data=b""):
            answer: dict = {}
            work = threading.Thread(target=lambda: answer.update(clipboard.run(
                {"op": op, "mime": mime, "data": base64.b64encode(data).decode()})))
            work.start()
            while work.is_alive():
                settle(0.05)
            return base64.b64decode(answer["data"]) if "data" in answer else answer.get("error")

        grade("a picture is copied", ask("write", "image/png", picture) == b"")
        grade("its type is listed", ask("read", "TARGETS").split() == [b"image/png"])
        began = time.perf_counter()
        same = all(ask("read", "image/png") == picture for _ in range(5))
        clipboard.run({"op": "read", "mime": "TARGETS"})  # what a paste asks first
        grade(f"five reads in a row give that exact picture ({(time.perf_counter() - began) * 1000:.0f} ms)", same)
        ask("write", "", "deux\nlignes é\n".encode())
        grade("text comes back exact, its last newline too, whatever type asks",
              all(ask("read", m) == "deux\nlignes é\n".encode() for m in ("", "UTF8_STRING", "text/plain")))
        grade("a type nobody copied is an error in words", "not available" in str(ask("read", "image/png")))
        settle(1.0)
        grade("the cockpit kept the focus through all of it", len(SAID) > since and all(SAID[since:]))
    finally:
        proc.terminate()
        proc.wait(10)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

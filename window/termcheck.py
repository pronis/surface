#!/usr/bin/env python3
"""The cockpit terminal, end to end, as the owner uses it: wheel, copy, paste.

Every layer here is the real one except the program in the pane. The window is
window.py (WebKitGTK), opened from its orb into the cockpit state exactly as
a click does; the page runs cockpit/terminal.js on the vendored xterm; the
socket is `terminal.serve`; the session is tmux with the shipped
terminal.tmux.conf. The program is tests/tui_fixture.py, in the two shapes the
cockpit hosts (Claude Code's fullscreen renderer, and a normal-screen program),
because a real agent cannot be asserted on byte for byte. Input is real X events
(xdotool) and the clipboard is the virtual display's own (xclip).

Every earlier terminal check drove a fake gateway that wrote bytes straight at
xterm, with no tmux between them — so the wheel, the copy and the image paste
all broke on 2026-09-21 on paths no check had ever run. This one asserts on
what the program received and what the clipboard holds, never on what the page
believes it sent.

Launched by termcheck.sh under xvfb-run, with this repo's .venv interpreter
(the socket needs `websockets`); the window runs under the system python3,
which is the one with GTK.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import http.server
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))

import websockets  # noqa: E402

from surface import terminal  # noqa: E402
from surface.name import NAME  # noqa: E402
from surface.name import module_source as name_module  # noqa: E402
from surface.pronis_env import env as read_env  # noqa: E402
from surface.terminals import clipboard as terminal_clipboard  # noqa: E402
from surface.terminals import records as terminal_records  # noqa: E402
from surface.terminals import tmux as terminal_tmux  # noqa: E402

FIXTURE = ROOT / "tests" / "tui_fixture.py"
TOKEN = "termcheck-" + uuid.uuid4().hex[:8]
SIZE = (240, 300)
DASHBOARD = (1000, 640)
#: A PNG small enough to type as base64 here and still a real image: 1x1, red.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
)

#: Only the terminal panel, filling the window, so a pane coordinate is known
#: without a DOM to ask. The ids are the ones terminal.js looks up; the
#: cockpit's own layout is graded by cockpit/selftest.py, not here. It stands in
#: for the cockpit, so it posts the cockpit's {placed} too: the window keeps
#: its view hidden until then, and a wheel on a hidden view reaches nothing.
PAGE = b"""<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="vendor/xterm.css">
<style>html,body{margin:0;height:100%;background:#111}
#terminal-screen{position:fixed;inset:40px 0 0 0}
#terminal-screen .term-tab{height:100%}</style></head><body>
<span id="terminal-status"></span><span id="terminal-here"><span></span></span>
<div id="terminal-launchers"></div>
<div id="terminal-dirs"></div><div id="terminal-tabs"></div>
<button id="terminal-save" hidden>save</button><button id="terminal-stop" hidden>stop</button>
<label hidden><select id="terminal-ask-agent"></select></label><button id="terminal-max" hidden></button>
<div id="terminal-screen"></div>
<script src="vendor/xterm.js"></script><script src="vendor/xterm-addon-fit.js"></script>
<script>/* F8 makes the page read as out of focus while it still gets the keys, as the real window did (2026-12-29).
F9 and F10 stand for the window passing on KWin's word that the owner came in, or left. */
addEventListener("keydown", (e) => {
  if (!["F8", "F9", "F10"].includes(e.key)) return;
  e.stopImmediatePropagation(); e.preventDefault();
  if (e.key !== "F8") { window.pronisActive(e.key === "F9"); return; }
  document.hasFocus = () => false;
  dispatchEvent(new Event("blur"));
}, true)</script>
<script src="keyboard.js"></script><script src="terminal.js"></script>
<script>window.webkit?.messageHandlers?.pronis?.postMessage({ placed: true })</script>
</body></html>"""

failures: list[str] = []


def check(ok: bool, message: str) -> None:
    print(("ok   " if ok else "FAIL ") + message, flush=True)
    if not ok:
        failures.append(message)


def run(*cmd: str, stdin: bytes | None = None) -> str:
    return subprocess.run(cmd, input=stdin, capture_output=True, timeout=10).stdout.decode(
        errors="replace")


def until(fn, seconds: float = 10.0):
    deadline = time.time() + seconds
    value = fn()
    while not value and time.time() < deadline:
        time.sleep(0.1)
        value = fn()
    return value


def clipboard(target: str = "UTF8_STRING") -> bytes:
    return subprocess.run(["xclip", "-selection", "clipboard", "-o", "-t", target],
                          capture_output=True, timeout=5).stdout


def set_clipboard(data: bytes, target: str) -> None:
    # xclip forks a child that owns the selection until someone else takes it.
    subprocess.run(["xclip", "-selection", "clipboard", "-t", target, "-i"],
                   input=data, timeout=5, check=True)


class Page(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the stdlib's name
        if self.path.startswith("/termcheck.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)
            return
        if self.path == "/name.js":  # terminal.js imports it
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            self.end_headers()
            self.wfile.write(name_module())
            return
        super().do_GET()

    def log_message(self, *_args):
        pass


def start_socket(table: dict) -> int:
    """The gateway's `/terminal` path and nothing else: an avatar-page socket
    is accepted and held open so the orb's page has something to talk to."""
    ready: dict = {}

    async def handler(connection):
        if (connection.request.path or "/").rstrip("/") == "/terminal":
            await terminal.serve(connection, TOKEN, table)
        else:
            await connection.wait_closed()

    async def main():
        async with websockets.serve(handler, "127.0.0.1", 0) as server, await terminal_clipboard.serve_shims():
            ready["port"] = server.sockets[0].getsockname()[1]
            await asyncio.Future()

    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()
    return until(lambda: ready.get("port"), 10)


def table_for(logs: pathlib.Path) -> dict:
    rows = []
    for mode in ("fullscreen", "classic"):
        rows.append(f'[terminals.{mode}]\nargv = ["{sys.executable}", "{FIXTURE}", "{mode}"]\n'
                    f'cwd = "/tmp"\nenv = {{ TUI_LOG = "{logs / mode}.log" }}\n')
    path = logs / "terminals.toml"
    path.write_text("\n".join(rows))
    return terminal.load_table(path)


def pane(name: str, fmt: str) -> str:
    return terminal._tmux("display", "-p", "-t", name, fmt).stdout.strip()


def open_window(http_port: int, ws_port: int, session: str, state: pathlib.Path):
    token_file = state / "token"
    token_file.write_text(TOKEN)
    gw = f"ws://127.0.0.1:{ws_port}"
    base = f"http://127.0.0.1:{http_port}"
    log = open(state / f"window-{session}.log", "w")  # noqa: SIM115 - outlives this call
    proc = subprocess.Popen(
        ["python3", str(HERE / "window.py"),
         "--url", f"{base}/avatar/index.html?gw={gw}",
         "--cockpit-url", f"{base}/termcheck.html?gw={gw}&terminal={session}",
         "--token-file", str(token_file),
         "--size", f"{SIZE[0]}x{SIZE[1]}", "--margin", "0",
         "--dashboard-size", f"{DASHBOARD[0]}x{DASHBOARD[1]}",
         "--exit-after", "300"],
        stdout=log, stderr=subprocess.STDOUT,
        env=dict(os.environ, GDK_BACKEND="x11", WEBKIT_DISABLE_COMPOSITING_MODE="1",
                 WEBKIT_DISABLE_DMABUF_RENDERER="1",
                 PRONIS_WINDOW_STATE=str(state / f"window-{session}.json"),
                 # WebKit keeps page storage under these; the live window's are left alone
                 XDG_DATA_HOME=str(state / "data"), XDG_CACHE_HOME=str(state / "cache")),
    )
    # This process's window only: under load the X server still listed the last
    # run's, already full size, and it vanished mid-check (2026-10-23).
    wid = until(lambda: run("xdotool", "search", "--all", "--pid", str(proc.pid),
                            "--name", f"{NAME} avatar").split(), 60)
    if not wid:
        proc.kill()
        log = (state / f"window-{session}.log").read_text()
        raise SystemExit(f"FAIL window never mapped: {log[-1500:]}")
    wid = wid[0]

    def geometry():
        out = run("xdotool", "getwindowgeometry", "--shell", wid)
        return {k: int(v) for k, v in (line.split("=") for line in out.split() if "=" in line)
                if k in ("X", "Y", "WIDTH", "HEIGHT")}

    g = geometry()
    run("xdotool", "mousemove", "--sync", str(g["X"] + g["WIDTH"] // 2), str(g["Y"] + 30),
        "click", "1")
    until(lambda: geometry()["WIDTH"] == DASHBOARD[0], 30)
    # The page attached when tmux lists a client on the session. A busy box took over 30 s to load it
    # (2026-12-29), and the wheel and drag then failed too, sent to a page not there yet.
    attached = until(lambda: terminal._tmux("list-clients", "-t", session).stdout.strip(), 120)
    check(bool(attached), f"the cockpit window opened on {session} and attached to it")
    time.sleep(1.0)  # the first fit and resize round trip
    return proc, geometry()


def real_claude(http_port: int, ws_port: int, state: pathlib.Path, session_id: str) -> None:
    """Opt-in: the real `claude` binary in place of the fixture, resuming a
    finished conversation (`--fork-session`, and nothing is sent, so no model
    call is made). It runs the owner's own install and settings, which is the
    point — the fixture only models what Claude Code did when it was measured,
    and this is how a new release is caught behaving differently."""
    spec = {"argv": ["claude",  # resolved on the tab's PATH, as terminals.toml does
                     "--resume", session_id, "--fork-session"],
            "cwd": str(ROOT.parent), "env": {}, "token_env": None, "title": "claude"}
    name = "hai-claude-1"
    terminal._create_session(name, spec, TOKEN, spec["cwd"], 120, 30, key="claude")
    until(lambda: pane(name, "#{alternate_on}") == "1", 30)
    proc, g = open_window(http_port, ws_port, name, state)
    time.sleep(3)
    screen = lambda: terminal._tmux("capture-pane", "-p", "-t", name).stdout  # noqa: E731
    before = screen()
    check("PgUp/PgDn" not in before and "set -g mouse on" not in before,
          "real Claude Code shows no tmux-mouse hint")
    cx, cy = g["X"] + g["WIDTH"] // 2, g["Y"] + g["HEIGHT"] // 3
    run("xdotool", "mousemove", "--sync", str(cx), str(cy))
    run("xdotool", "click", "--repeat", "10", "--delay", "60", "4")
    check(bool(until(lambda: screen() != before, 5)),
          "the wheel scrolled real Claude Code's conversation")
    set_clipboard(b"sentinel-before-drag", "UTF8_STRING")
    left = g["X"] + 40
    # Focus first, as the owner's pane already is: Claude Code takes the
    # press that focuses its terminal as a click, not as the start of a drag.
    run("xdotool", "mousemove", "--sync", str(left), str(g["Y"] + g["HEIGHT"] - 60), "click", "1")
    time.sleep(0.5)
    # A row that has text on it: an empty stretch of transcript selects
    # nothing, and Claude Code copies nothing for it.
    lines = screen().splitlines()
    rows = int(pane(name, "#{pane_height}"))
    target = next(i for i, line in enumerate(lines) if len(line.strip()) > 40)
    cy = g["Y"] + 40 + int((target + 0.5) * (g["HEIGHT"] - 40) / rows)
    run("xdotool", "mousemove", "--sync", str(left), str(cy))
    time.sleep(0.2)
    run("xdotool", "mousedown", "1")
    for dx in range(20, 301, 40):
        time.sleep(0.08)
        run("xdotool", "mousemove", "--sync", str(left + dx), str(cy))
    time.sleep(0.1)
    run("xdotool", "mouseup", "1")
    got = until(lambda: clipboard() not in (b"", b"sentinel-before-drag") and clipboard(), 5)
    check(bool(got), f"a drag in real Claude Code landed on the clipboard: {clipboard()[:60]!r}")
    proc.terminate()
    proc.wait(10)


def main() -> int:
    # Run from a cockpit tab, the clipboard stand-ins come first on PATH: the check's own xclip would be one.
    os.environ["PATH"] = os.pathsep.join(
        d for d in os.environ["PATH"].split(os.pathsep) if pathlib.Path(d).name != "clipshim")
    for tool in ("xdotool", "xclip", "tmux"):
        if not shutil.which(tool):
            print(f"SKIP: {tool} not installed, terminal check not run")
            return 0
    state = pathlib.Path(tempfile.mkdtemp(prefix="termcheck-"))
    terminal_tmux.TMUX_SOCKET = f"pronis-termcheck-{uuid.uuid4().hex[:8]}"
    terminal_records.STATE_DIR = state / "terminal-state"
    # The pane's display is this run's virtual one, never the owner's: without
    # this, `_desktop_env` reads the user manager and a fixture's xclip writes
    # the real desktop clipboard.
    virtual = {"DISPLAY": os.environ["DISPLAY"]}
    if os.environ.get("XAUTHORITY"):
        virtual["XAUTHORITY"] = os.environ["XAUTHORITY"]
    terminal_tmux._desktop_env = lambda: dict(virtual)
    # A pane reaches this display only through the shim, which the gateway answers while
    # the page reports its window focused (the window under Xvfb has focus once it maps).
    os.environ["PRONIS_CLIPBOARD_SOCKET"] = str(state / "clip.sock")

    table = table_for(state)
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Page, directory=str(ROOT / "cockpit")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    ws_port = start_socket(table)
    for key in ("fullscreen", "classic"):
        terminal._create_session(f"{key}-1", table[key], TOKEN, "/tmp", 120, 30, key=key)
    fs_log, cl_log = state / "fullscreen.log", state / "classic.log"

    try:
        # --- Claude Code's shape: alternate screen, the program owns the mouse.
        proc, g = open_window(httpd.server_address[1], ws_port, "fullscreen-1", state)
        cx, cy = g["X"] + g["WIDTH"] // 2, g["Y"] + g["HEIGHT"] // 2
        env_lines = (state / "fullscreen.log.env").read_text().splitlines()
        env = dict(line.split("=", 1) for line in env_lines)
        check(not env.get("DISPLAY") and env.get("PRONIS_CLIPBOARD_SOCKET") == os.environ["PRONIS_CLIPBOARD_SOCKET"],
              f"the pane has no DISPLAY, only the clipboard shim's socket, so xclip there is the shim: {env}")
        run("xdotool", "mousemove", "--sync", str(cx), str(cy))
        run("xdotool", "click", "--repeat", "3", "--delay", "80", "4")
        got = until(lambda: b"\x1b[<64;" in fs_log.read_bytes() and fs_log.read_bytes(), 5) or b""
        check(b"\x1b[<64;" in got and b"\x1b[A" not in got and b"\x1bOA" not in got,
              "the wheel reached Claude Code's shape as a scroll, never as arrow keys: "
              f"{got[-80:]!r}")

        set_clipboard(b"sentinel-before-drag", "UTF8_STRING")
        run("xdotool", "mousedown", "1")
        for dx in (10, 40, 80):
            run("xdotool", "mousemove", "--sync", str(cx + dx), str(cy))
            time.sleep(0.05)
        run("xdotool", "mouseup", "1")
        copied = until(lambda: clipboard() == b"fixture-selection-text" and clipboard(), 5)
        check(copied == b"fixture-selection-text",
              f"a drag in Claude Code's shape landed on the clipboard: {clipboard()!r}")

        # The shim as a program in a pane runs it (no display, the socket only): the real xclip
        # forks a daemon that holds the stdout it inherited, so a write that waits for it takes
        # the gateway's whole timeout and exits 1 (measured with this xclip on Xvfb).
        shim_env = {"PATH": os.environ["PATH"], "PRONIS_CLIPBOARD_SOCKET": os.environ["PRONIS_CLIPBOARD_SOCKET"]}
        began = time.monotonic()
        done = subprocess.run([str(terminal_clipboard.SHIM_DIR / "xclip"), "-selection", "clipboard", "-i"],
                              input=b"written-by-the-shim", env=shim_env, capture_output=True, timeout=10)
        took = time.monotonic() - began
        check(done.returncode == 0 and took < 3,
              f"a write through the shim exits 0 inside seconds, not the gateway timeout: rc={done.returncode} {took:.2f}s {done.stderr!r}")
        check(clipboard() == b"written-by-the-shim", f"and it reached the clipboard: {clipboard()!r}")

        # Shift+drag is the terminal's own selection past a program that owns
        # the mouse; Ctrl+Shift+C copies it. The fixture's first row reads
        # "FULLSCREEN READY", which is where this drag runs.
        set_clipboard(b"sentinel-before-drag", "UTF8_STRING")
        row = g["Y"] + 40 + 8
        run("xdotool", "keydown", "shift", "mousemove", "--sync", str(g["X"] + 2), str(row),
            "mousedown", "1")
        for dx in (40, 80, 120):
            run("xdotool", "mousemove", "--sync", str(g["X"] + 2 + dx), str(row))
            time.sleep(0.05)
        run("xdotool", "mouseup", "1", "keyup", "shift")
        run("xdotool", "key", "--clearmodifiers", "ctrl+shift+c")
        copied = until(lambda: clipboard().startswith(b"FULL") and clipboard(), 5)
        check(bool(copied),
              f"Shift+drag then Ctrl+Shift+C copied the screen's text: {clipboard()!r}")

        set_clipboard(b"pasted text\n", "UTF8_STRING")
        run("xdotool", "key", "--clearmodifiers", "ctrl+shift+v")
        got = until(lambda: b"pasted text" in fs_log.read_bytes() and fs_log.read_bytes(), 5) or b""
        check(b"\x1b[200~pasted text" in got,
              f"Ctrl+Shift+V pasted the clipboard's text, bracketed: {got[-60:]!r}")

        # Typed keys reach the program once each on the real window, now that
        # terminal.js (`softKeys`) sends what lands in xterm's textarea for an
        # on-screen keyboard. Chrome also puts a key's character there, which
        # cockpit/selftest.py grades; WebKitGTK measured here does not.
        mark = len(fs_log.read_bytes())
        run("xdotool", "type", "--delay", "60", "okay")
        got = until(lambda: fs_log.read_bytes()[mark:].endswith(b"y")
                    and fs_log.read_bytes()[mark:], 5) or b""
        check(got.replace(b"\x1b[I", b"").replace(b"\x1b[O", b"") == b"okay",
              f"typing 'okay' on a real keyboard reached the program once: {got!r}")

        # Claude Code's image paste is its own Ctrl+V: the page passes ^V and
        # the program reads the clipboard itself, through the pane's xclip shim, which
        # the gateway answers while the window is focused. WebKitGTK hands a page nothing but text/plain
        # for a clipboard image (measured here), so there is no page-side path
        # in this window to fall back on.
        set_clipboard(PNG, "image/png")
        before = fs_log.read_bytes()
        run("xdotool", "key", "--clearmodifiers", "ctrl+v")
        got = until(lambda: len(fs_log.read_bytes()) > len(before) and fs_log.read_bytes(),
                    5) or b""
        typed = got[len(before):]
        check(typed == b"\x16",
              f"Ctrl+V reached the program as ^V, Claude Code's image-paste key: {typed!r}")
        image = state / "fullscreen.log.image"
        until(lambda: image.exists() and image.read_bytes() == PNG, 5)
        check(image.exists() and image.read_bytes() == PNG,
              "Ctrl+V with an image on the clipboard: the program read that exact image")

        # The page can read as out of focus while the owner types in it: his key press counts.
        image.unlink(missing_ok=True)
        run("xdotool", "key", "F8")
        check(bool(until(lambda: not terminal_clipboard.is_focused(), 5)),
              "a page that says it is out of focus shuts the clipboard")
        run("xdotool", "key", "--clearmodifiers", "ctrl+v")
        until(lambda: image.exists() and image.read_bytes() == PNG, 5)
        check(image.exists() and image.read_bytes() == PNG,
              "Ctrl+V pasted the image though the page read as out of focus")

        # KWin's word outranks the page's, for as long as the owner is there: no key needed.
        run("xdotool", "key", "F9")
        time.sleep(8)  # past the 5 s a key counts and the gateway's own 6 s
        check(terminal_clipboard.is_focused(), "the clipboard stays open while KWin says the owner is in the window")
        run("xdotool", "key", "F10")
        check(bool(until(lambda: not terminal_clipboard.is_focused(), 1.5)),
              "it shuts at once when KWin says he left")

        # Release the mouse, go straight to the window to paste in: the program's copy comes after
        # he left and was refused (2026-12-31). The release is his, so that one copy still lands.
        slow = state / "fullscreen.log.slow"
        slow.touch()
        set_clipboard(b"sentinel-before-drag", "UTF8_STRING")
        run("xdotool", "mousemove", "--sync", str(cx), str(cy), "mousedown", "1")
        for dx in (10, 40, 80):
            run("xdotool", "mousemove", "--sync", str(cx + dx), str(cy))
            time.sleep(0.05)
        run("xdotool", "mouseup", "1")
        run("xdotool", "key", "F10")
        check(clipboard() == b"sentinel-before-drag", "the window was left before the copy came")
        copied = until(lambda: clipboard() == b"fixture-selection-text" and clipboard(), 5)
        check(bool(copied), f"a copy he made just before leaving the window landed: {clipboard()!r}")
        slow.unlink()
        # That copy only: another one a program sends while he is away changes nothing.
        other = state / "other-copy"
        other.write_text("not-his-copy")
        client = terminal._tmux("list-clients", "-t", "fullscreen-1", "-F", "#{client_name}").stdout.split()[0]
        terminal._tmux("load-buffer", "-w", "-t", client, str(other))
        time.sleep(1.5)
        check(clipboard() == b"fixture-selection-text",
              f"a program's own copy while he is away is still refused: {clipboard()!r}")

        # Either chord is a new line, not a send: xterm alone sends both as CR.
        for chord in ("ctrl+Return", "shift+Return"):
            before = fs_log.read_bytes()
            run("xdotool", "key", "--clearmodifiers", chord)
            got = until(lambda b=before: len(fs_log.read_bytes()) > len(b) and fs_log.read_bytes(),
                        5) or b""
            typed = got[len(before):]
            check(typed == b"\n",
                  f"{chord} reached the program as a line feed, Claude Code's new line: {typed!r}")

        # A middle click pastes, which the owner wants. WebKitGTK pastes the
        # clipboard there, not X's primary selection (measured 2026-09-21:
        # primary held other text and the clipboard's arrived). A right click
        # never pastes: the clipboard used to land in the prompt box on one
        # (window.py swallows button 3). Middle first, because a right
        # click also sends the window back to its orb.
        subprocess.run(["xclip", "-selection", "primary", "-i"],
                       input=b"from-primary", timeout=5, check=True)
        subprocess.run(["xclip", "-selection", "clipboard", "-i"],
                       input=b"from-clipboard", timeout=5, check=True)
        before = fs_log.read_bytes()
        # Moved off the spot first: a click where the pointer already sits
        # never reached the page under Xvfb.
        run("xdotool", "mousemove", str(cx - 5), str(cy), "click", "2")
        until(lambda: b"from-clipboard" in fs_log.read_bytes()[len(before):], 5)
        # WebKitGTK then also inserts the primary selection into xterm's textarea
        # (insertFromPaste, probed 2026-12-02), which the on-screen keyboard path
        # sent on: it came late, under load, as DELs and "from-primary".
        time.sleep(1.5)
        got = fs_log.read_bytes()[len(before):]
        check(b"\x1b[200~from-clipboard\x1b[201~" in got and b"from-primary" not in got,
              f"a middle click pasted the clipboard, and only it, into the program: {got!r}")
        before = fs_log.read_bytes()
        run("xdotool", "mousemove", str(cx + 5), str(cy), "click", "3")
        time.sleep(1.5)
        got = fs_log.read_bytes()[len(before):]
        check(b"from-clipboard" not in got and b"from-primary" not in got,
              f"a right click pasted nothing into the program: {got!r}")

        proc.terminate()
        proc.wait(10)

        # --- A normal-screen program: its history lives in tmux.
        proc, g = open_window(httpd.server_address[1], ws_port, "classic-1", state)
        cx, cy = g["X"] + g["WIDTH"] // 2, g["Y"] + g["HEIGHT"] // 2
        run("xdotool", "mousemove", "--sync", str(cx), str(cy))
        run("xdotool", "click", "--repeat", "3", "--delay", "80", "4")
        pos = until(lambda: pane("classic-1", "#{scroll_position}") not in ("", "0")
                    and pane("classic-1", "#{scroll_position}"), 5)
        check(bool(pos), f"the wheel scrolled back through the pane's history: position {pos!r}")
        run("xdotool", "type", "q")
        left = until(lambda: pane("classic-1", "#{pane_in_mode}") == "0", 5)
        run("xdotool", "type", "typed")
        got = until(lambda: b"typed" in cl_log.read_bytes() and cl_log.read_bytes(), 5) or b""
        check(bool(left) and b"typed" in got and b"\x1b[A" not in got,
              f"a key left the history and the next ones reached the program: {got[-40:]!r}")

        set_clipboard(b"sentinel-before-drag", "UTF8_STRING")
        top = g["Y"] + 60
        run("xdotool", "mousemove", "--sync", str(g["X"] + 4), str(top), "mousedown", "1")
        for dx in (30, 60, 90):
            run("xdotool", "mousemove", "--sync", str(g["X"] + 4 + dx), str(top))
            time.sleep(0.05)
        run("xdotool", "mouseup", "1")
        copied = until(lambda: clipboard().startswith(b"history line") and clipboard(), 5)
        check(bool(copied), f"a drag in a normal pane landed on the clipboard: {clipboard()!r}")

        real = read_env("PRONIS_TERMCHECK_REAL_CLAUDE")
        if real:
            proc.terminate()
            proc.wait(10)
            real_claude(httpd.server_address[1], ws_port, state, real)
            proc, g = None, g

        shot = HERE / "shots" / "termcheck.png"
        shot.parent.mkdir(exist_ok=True)
        if shutil.which("import"):
            run("import", "-window", "root", str(shot))
        if proc:
            proc.terminate()
            proc.wait(10)
    finally:
        terminal._tmux("kill-server")
        tmux_dir = pathlib.Path(os.environ.get("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}"
        (tmux_dir / terminal_tmux.TMUX_SOCKET).unlink(missing_ok=True)
    if failures:
        print(f"FAIL: {len(failures)} terminal check(s) failed")
        return 1
    print("OK: wheel, copy and paste all reached the program and the clipboard")
    return 0


if __name__ == "__main__":
    # Only xvfb-run's private Xauthority means a virtual screen; anything else is the
    # owner's desktop, where xdotool would move their real mouse and keyboard (2026-10-12).
    if "/xvfb-run." not in os.environ.get("XAUTHORITY", ""):
        sys.exit(f"refusing to run on a real display: start {os.path.basename(__file__)}"
                 " through its xvfb-run launcher")
    sys.exit(main())

#!/usr/bin/env python3
"""The cockpit page stays loaded while the window is closed to the orb.

Run by check.sh on a virtual display (never the real one). It opens the real
cockpit page with a probe injected into it, closes to the orb, reopens, and
asserts from the window's own console log and the static server's request list:

* the cockpit document was loaded once, however often the window opened it,
  and a marker the page set on itself survived a close and a reopen;
* the page saw itself hidden while the window was closed and visible again
  after, which is what keeps a notification from dimming unseen;
* a cockpit left stale by a pull (HEAD moved while it was closed) is loaded
  again on the next open, not shown;
* a notification from a terminal told the loaded page to select that tab
  (`window.openTerminal`) instead of loading the cockpit again, and a Messages
  notice told it to open Messages on its message (`window.openMessages`).

It also prints the WebKit processes' proportional memory with the cockpit
closed, the number the owner accepted when this was agreed.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import pathlib
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

from name import NAME
from pronis_env import env as read_env

HERE = pathlib.Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("window_selftest", HERE / "selftest.py")
st = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(st)

#: Runs inside the real cockpit page, first thing. `id` is minted per document,
#: so seeing the same one after a reopen means the document was not replaced.
PROBE = """<script>(() => {
  const id = Math.random().toString(36).slice(2);
  window.__keep = id;
  const say = (m) => console.log("PROBE " + m);
  say("load id=" + id + " vis=" + document.visibilityState);
  // A page zoom changes the page's own width in CSS pixels (Ctrl + / Ctrl -).
  // Polled as well: two zooms in quick succession (Ctrl - then Ctrl 0 under load) fired
  // no resize for the second, though the page was at its width (2026-12-02).
  let lastWidth = innerWidth;
  const width = () => innerWidth !== lastWidth && say("width=" + (lastWidth = innerWidth));
  addEventListener("resize", width);
  setInterval(width, 250);
  document.addEventListener("visibilitychange", () =>
    say("vis=" + document.visibilityState + " keep=" + window.__keep + " id=" + id
        + " active=" + (document.activeElement && (document.activeElement.id
            || document.activeElement.tagName + "." + document.activeElement.className))
        + " dialog=" + Boolean(document.querySelector("dialog[open]"))
        + " inTerm=" + Boolean(document.getElementById("terminal-screen")
            ?.contains(document.activeElement))));
  // terminal.js assigns window.openTerminal after this runs: catch the assignment.
  let real = null;
  Object.defineProperty(window, "openTerminal", { configurable: true,
    get: () => (name) => {
      say("openTerminal " + name + " id=" + id);
      return real ? real(name) : false;
    },
    set: (fn) => { real = fn; } });
  let chat = null;
  Object.defineProperty(window, "openMessages", { configurable: true,
    get: () => (path) => {
      say("openMessages " + path + " id=" + id);
      return chat ? chat(path) : false;
    },
    set: (fn) => { chat = fn; } });
})();</script>"""


class Handler(st.QuietHandler):
    def do_GET(self):
        if self.path.split("?")[0] == "/index.html":
            st.QuietHandler.paths.append(self.path)
            body = (HERE.parent / "cockpit" / "index.html").read_text()
            body = body.replace("</head>", PROBE + "</head>", 1)
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()


def webkit_pss_mb(root_pid):
    """Summed Pss of the WebKit helper processes under `root_pid`, in MB, per process."""
    children = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                stat = pathlib.Path(f"/proc/{entry}/stat").read_text()
                children.setdefault(int(stat.rsplit(")", 1)[1].split()[1]), []).append(int(entry))
            except OSError:
                pass
    found, todo = {}, [root_pid]
    while todo:
        for pid in children.get(todo.pop(), []):
            todo.append(pid)
            try:
                name = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0].decode()
                rollup = pathlib.Path(f"/proc/{pid}/smaps_rollup").read_text()
                pss_kb = int(re.search(r"Pss:\s+(\d+) kB", rollup)[1])
                found[f"{pid} {os.path.basename(name)}"] = pss_kb / 1024
            except (OSError, TypeError):
                pass
    return found


def main():
    wm, wm_name = st.start_window_manager()
    print(f"ok window manager: {wm_name}")
    handler = functools.partial(Handler, directory=str(HERE.parent / "cockpit"))
    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    gateway = st.StubGateway()
    url = (f"http://127.0.0.1:{httpd.server_address[1]}/avatar/index.html"
           f"?gw=ws://127.0.0.1:{gateway.port}&token=keepcheck")
    state_dir = pathlib.Path(tempfile.mkdtemp(prefix="window-state-"))
    state_file = state_dir / "window.json"
    # Never the owner's token or WebKit store: the window reads a token file and
    # keeps page storage under XDG_DATA_HOME, so both point into this run.
    token_file = state_dir / "token"
    token_file.write_text("selftest")
    log = tempfile.TemporaryFile("w+")
    # The window runs from a throwaway git repo of its own files: the stale-page
    # leg commits there to move HEAD, and the real checkout is never touched.
    # Laid out as a box has it (`<root>/surface/window`), so `name.py` finds `<root>/NAME`.
    copy = state_dir / "root" / "surface" / "win"
    copy.mkdir(parents=True)
    (state_dir / "root" / "NAME").write_text(NAME + "\n", encoding="utf-8")
    # Every module, never a list: a list missed kwin.py and the window never mapped.
    for module in HERE.glob("*.py"):
        (copy / module.name).write_bytes(module.read_bytes())
    git = ["git", "-c", "user.name=keepcheck", "-c", "user.email=keepcheck@example.invalid"]
    subprocess.run(["git", "init", "-q"], cwd=copy, check=True)
    subprocess.run(["git", "add", "."], cwd=copy, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "one"], cwd=copy, check=True)
    script = read_env("PRONIS_WINDOW_PY") or str(copy / "window.py")
    proc = subprocess.Popen(
        [sys.executable, script, "--url", url,
         "--cockpit-url", f"http://127.0.0.1:{httpd.server_address[1]}/index.html"
                          f"?gw=ws://127.0.0.1:{gateway.port}",
         "--size", f"{st.SIZE[0]}x{st.SIZE[1]}",
         "--margin", str(st.MARGIN), "--dashboard-size", "1000x700",
         "--exit-after", "150", "--mute", "--token-file", str(token_file)],
        stdout=log, stderr=subprocess.STDOUT,
        env=dict(os.environ, GDK_BACKEND="x11", WEBKIT_DISABLE_COMPOSITING_MODE="1",
                 WEBKIT_DISABLE_DMABUF_RENDERER="1", PRONIS_WINDOW_STATE=str(state_file),
                 XDG_DATA_HOME=str(state_dir / "data"), XDG_CACHE_HOME=str(state_dir / "cache")))

    def probes():
        log.flush()
        log.seek(0)
        return [m for m in re.findall(r"PROBE (.*)", log.read())]

    def tail():
        log.flush()
        log.seek(0)
        return log.read()[-2500:]

    def until(fn, seconds=40):
        end = time.time() + seconds
        while time.time() < end and proc.poll() is None:
            v = fn()
            if v:
                return v
            time.sleep(0.3)
        return fn()

    def loads():
        return [p for p in st.QuietHandler.paths if p.startswith("/index.html")]

    try:
        wid = until(lambda: (st.toplevels() or [None])[0], 60)
        st.check(wid is not None, "window mapped")
        until(lambda: st.geometry(wid).get("WIDTH") == st.SIZE[0], 10)

        def click_orb():
            g = st.geometry(wid)
            st.run("xdotool", "mousemove", "--sync", str(g["X"] + g["WIDTH"] // 2),
                   str(g["Y"] + st.ORB_BOTTOM - 20), "click", "1")

        def escape():
            st.run("xdotool", "windowfocus", wid)
            st.run("xdotool", "key", "--clearmodifiers", "Escape")

        def size_is(size):
            g = st.geometry(wid)
            return (g["WIDTH"], g["HEIGHT"]) == size

        click_orb()
        st.check(until(lambda: size_is((1000, 700))), "the first click opened the cockpit")
        first = until(lambda: next((p for p in probes() if p.startswith("load ")), None))
        st.check(first is not None, f"the cockpit page loaded: {first}")
        marker = re.search(r"id=(\w+)", first)[1]
        until(lambda: any(p.startswith("vis=visible") for p in probes())
              or "vis=visible" in first, 5)
        time.sleep(3)  # past the page's own settling, so the cockpit is as heavy as it gets

        # Ctrl + / Ctrl - / Ctrl 0: the zoom steps, is saved per box, and 0 drops it again.
        def zoom_key(key):
            st.run("xdotool", "windowfocus", wid)
            st.run("xdotool", "key", "--clearmodifiers", key)

        def saved_zoom():
            # Polled before the window's first save on a loaded box: no file yet is "unset".
            try:
                return json.loads(state_file.read_text()).get("zoom", "unset")
            except FileNotFoundError:
                return "unset"

        def widths():
            return [p for p in probes() if p.startswith("width=")]

        zoom_key("ctrl+equal")
        st.check(until(lambda: saved_zoom() == 1.1), f"Ctrl + saved {saved_zoom()}")
        st.check(until(lambda: "width=909" in widths()),
                 f"Ctrl + zoomed the 1000-pixel page to 909 CSS pixels: {widths()}")
        zoom_key("ctrl+minus")
        zoom_key("ctrl+minus")
        st.check(until(lambda: saved_zoom() == 0.9), f"Ctrl - twice saved {saved_zoom()}")
        zoom_key("ctrl+0")
        st.check(until(lambda: saved_zoom() == "unset"),
                 f"Ctrl 0 dropped the saved zoom: {saved_zoom()}")
        st.check(until(lambda: widths()[-1:] == ["width=1000"]),
                 f"Ctrl 0 put the page back at 1000 CSS pixels: {widths()}")

        escape()
        st.check(until(lambda: size_is(st.SIZE)), "Escape closed the window to the orb")
        hidden = until(lambda: next((p for p in probes() if p.startswith("vis=hidden")), None))
        time.sleep(3)
        pss = webkit_pss_mb(proc.pid)
        print("PSS with the cockpit closed (MB): "
              + ", ".join(f"{k}={v:.0f}" for k, v in pss.items())
              + f" total={sum(pss.values()):.0f}")
        st.check(hidden is not None and f"keep={marker}" in hidden,
                 f"the closed cockpit page saw itself hidden, marker intact: {hidden}")

        click_orb()
        st.check(until(lambda: size_is((1000, 700))), "the second click reopened the cockpit")
        shown = until(lambda: next((p for p in probes()[probes().index(hidden):]
                                    if p.startswith("vis=visible")), None))
        st.check(shown is not None and f"keep={marker}" in shown,
                 f"the reopened page saw itself visible, same document: {shown}")
        st.check(len([p for p in probes() if p.startswith("load ")]) == 1 and len(loads()) == 1,
                 f"the cockpit was loaded once across two opens: {loads()}")

        escape()
        st.check(until(lambda: size_is(st.SIZE)), "Escape closed it again")
        # A notification from a terminal, clicked: the loaded page is told to
        # select that tab, and nothing is loaded.
        st.check(gateway.connected(), "the orb page kept its socket across the opens")
        note = {"type": "CUSTOM", "name": "notification",
                "value": {"app": "Claude Code", "summary": "asking", "body": "Which?",
                          "urgency": 2, "terminal": "hai-claude-1"}}

        def toast():
            gateway.send(note)
            time.sleep(1)
            return st.run("xdotool", "search", "--onlyvisible", "--name",
                          st.window_mod.TOAST_TITLE).stdout.split()

        ids = until(toast, 30)
        st.check(bool(ids), "a terminal's notification drew a card beside the orb")
        t = st.geometry(ids[0])
        st.run("xdotool", "mousemove", "--sync", str(t["X"] + t["WIDTH"] // 2), str(t["Y"] + 20),
               "click", "1")
        st.check(until(lambda: size_is((1000, 700))), "the card opened the cockpit")
        said = until(lambda: next(
            (p for p in probes() if p.startswith("openTerminal hai-claude-1")), None))
        st.check(said is not None and f"id={marker}" in said,
                 f"the loaded page was asked to open the tab: {said}")
        st.check(len(loads()) == 1, f"no second cockpit load: {loads()}")
        # A Messages notice, clicked: the loaded page opens Messages on its message.
        escape()
        st.check(until(lambda: size_is(st.SIZE)), "Escape closed the terminal's cockpit")
        route = "/%21sp%3Ab/%21r%3Ab/%24e1/"
        note = {"type": "CUSTOM", "name": "notification",
                "value": {"app": "Messages", "summary": "a friend", "body": "see you at 8",
                          "urgency": 1, "message": True, "cinny": route}}
        ids = until(toast, 30)
        st.check(bool(ids), "a Messages notice drew a card beside the orb")
        t = st.geometry(ids[0])
        # The pointer still rests where the terminal's card was clicked, which is
        # where this card is drawn: move it off first, or no click reaches the card.
        st.run("xdotool", "mousemove", "--sync", "0", "0")
        st.run("xdotool", "mousemove", "--sync", str(t["X"] + t["WIDTH"] // 2), str(t["Y"] + 20),
               "click", "1")
        st.check(until(lambda: size_is((1000, 700))), "the Messages card opened the cockpit")
        said = until(lambda: next(
            (p for p in probes() if p.startswith(f"openMessages {route}")), None))
        st.check(said is not None and f"id={marker}" in said,
                 f"the loaded page was asked to open Messages on that message: {said}")
        st.check(len(loads()) == 1, f"no second cockpit load for Messages: {loads()}")
        # A pull moved HEAD while the cockpit was closed: the kept page is stale,
        # so this open loads it again instead of showing it.
        # Messages is the addon's page, absent from core's index.html: Escape with its Cinny
        # view up (first Escape closes Messages, the next the cockpit) is not driven here.
        escape()
        st.check(until(lambda: size_is(st.SIZE)), "Escape closed it before the pull")
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "two"], cwd=copy, check=True)
        time.sleep(2)  # the card's popup and the window's reveal are over
        click_orb()
        st.check(until(lambda: size_is((1000, 700))), "the open after the pull showed the cockpit")
        st.check(until(lambda: len(loads()) == 2),
                 f"the stale cockpit was loaded again after HEAD moved: {loads()}")
        # A web process ended under the window (a crash, or WebKit over its memory limit):
        # the window is transparent, so a dead view is no orb on screen at all (2026-11-29).
        escape()
        st.check(until(lambda: size_is(st.SIZE)), "Escape closed it before the kill")

        def orbs():
            return [p for p in st.QuietHandler.paths if p.startswith("/avatar/index.html")]

        before = len(orbs())
        webs = [int(k.split()[0]) for k in webkit_pss_mb(proc.pid) if "WebKitWebProcess" in k]
        st.check(len(webs) >= 2, f"the orb's and the cockpit's web processes found: {webs}")
        for pid in webs:
            os.kill(pid, 9)
        st.check(until(lambda: len(orbs()) > before, 15),
                 f"the orb page was loaded again after its web process died: {orbs()}")
        st.check(until(lambda: len(loads()) == 3, 15),
                 f"the cockpit page was loaded again after its web process died: {loads()}")
        st.check("web process ended" in tail(), "the window said why in its log")
        print("probes:", *probes(), sep="\n  ")
        print("OK: the cockpit stays loaded while the window is closed, and sees itself hidden")
        return 0
    except AssertionError as exc:
        print(f"FAIL: {exc}\n--- window log\n{tail()}", file=sys.stderr)
        return 1
    finally:
        gateway.close()
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        httpd.shutdown()
        log.close()
        if wm is not None:
            wm.terminate()


if __name__ == "__main__":
    # Only xvfb-run's private Xauthority means a virtual screen; anything else is the
    # owner's desktop, where xdotool would move their real mouse and keyboard (2026-10-12).
    if "/xvfb-run." not in os.environ.get("XAUTHORITY", ""):
        sys.exit(f"refusing to run on a real display: start {os.path.basename(__file__)}"
                 " through its xvfb-run launcher")
    sys.exit(main())

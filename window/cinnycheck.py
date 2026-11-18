#!/usr/bin/env python3
"""Messages keeps its storage across a window restart (docs/MESSAGING.md B13, D.81).

The real hai_window.py and the real cockpit/chat.js, on a virtual display. Cinny's
origin is a probe server on a port of its own (chat.js's `?cinny=` override) whose
/hai-start.html counts in localStorage and IndexedDB and reports each count back.
The window loads it hidden at start (count 1, before Messages is ever opened), and
reloads it when Messages first opens, since it asked to be signed in while the
cockpit was closed (count 2). Its web processes are then killed, as a crash or
WebKit's memory limit would, and the view must load the start page again (count 3)
and say why in the window's log. The window process is killed and started again on
the same data directory; its start load must count 4. A cross-origin frame in this
WebKitGTK counted 1 then 1.

The second run's cockpit is loaded with `?messages=<route>`, as a clicked Messages
notice loads it (hai_window.py `open_messages`): once signed in, the probe's start page
goes to Cinny's root as the real one does, and that page must report the route as its
hash, which is chat.js asking the window to open it and the window applying it.

Also proved on the same run, because they travel the same seam: typing reaches the
Cinny view (only its length is reported, never the text), and the sign-in hand-off
reaches the start page from the gateway's `/matrix` socket (only whether the token
matched is reported).

B11, the owner's other Matrix account: a second probe on a port of its own (chat.js's
`?cinny_other=`) stands in for the second Cinny, made at start (`--other-file` says yes)
and granted web notifications, which reach the desktop's notification service over
D-Bus (hai-surface's own, on a private bus) and so the gateway: Cinny's login page with
a homeserver field that is editable. The stand-in cockpit says the owner has such an account and
clicks chat.js's real switcher button on command. The check proves the second view is
made only when first asked for, shows that page (typing reaches the field), is never
given the HAI login token and has no `haiCinny` handler to ask for one, and that
switching back lands on the same HAI document (what was typed there is still in it).

Launched by check.sh under xvfb-run and dbus-run-session, with this repo's .venv
interpreter (the gateway socket needs `websockets`, the notification service
`jeepney`); the window runs under the system python3, which is the one with GTK.
"""

from __future__ import annotations

import asyncio
import functools
import http.server
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

import websockets

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("CINNYCHECK_ROOT", HERE.parent))
SIZE = (240, 300)
DASHBOARD = (1000, 640)
LOGIN_TOKEN = "probe-login-token"
ROUTE = "/%21sp%3Ab/%21r%3Ab/%24e1/"

#: Stands in for the cockpit around the real chat.js: the same ids, a toggle in the
#: corner, a dialog with a frame in it. It posts {placed} as the real one does.
COCKPIT = b"""<!doctype html><html><head><meta charset="utf-8">
<style>html,body{margin:0;height:100%;background:#111}
#chat-toggle{position:fixed;left:0;top:0;width:80px;height:50px}
#chat{width:600px;height:360px;padding:0;border:0}
#chat-frame{width:560px;height:280px;border:0}</style></head><body>
<button id="chat-toggle">Messages</button>
<dialog id="chat"><section><button id="chat-close">Close</button>
<button id="chat-connect">Connect</button><div id="connect" hidden></div>
<iframe id="chat-frame"></iframe></section></dialog>
<script src="keyboard.js"></script>
<script type="module">import { initChat } from "./chat.js"; initChat();
window.haiChat.setOther(true);
// Test hook only: the check asks for a click on chat.js's real switcher button.
setInterval(() => fetch("/cmd").then((r) => r.text()).then((c) => {
  if (c === "switch") document.getElementById("chat-account").click();
}), 150);
window.webkit?.messageHandlers?.hai?.postMessage({ placed: true });</script>
</body></html>"""

#: Cinny's origin: counts, asks to be signed in, and reports. Never the typed text
#: and never the token itself.
PROBE = b"""<!doctype html><html><body style="background:#223"><input id="t" autofocus>
<script>
const report = (path) => fetch(path).catch(() => {});
const idb = indexedDB.open("probe", 1);
idb.onupgradeneeded = () => idb.result.createObjectStore("s");
idb.onsuccess = () => {
  const store = () => idb.result.transaction("s", "readwrite").objectStore("s");
  const get = store().get("n");
  get.onsuccess = () => {
    const n = (get.result || 0) + 1;
    store().put(n, "n").onsuccess = () => {
      const ls = Number(localStorage.getItem("n") || 0) + 1;
      localStorage.setItem("n", String(ls));
      report(`/report?ls=${ls}&idb=${n}`);
    };
  };
};
document.getElementById("t").addEventListener("input",
  (e) => report(`/typed?len=${e.target.value.length}`));
const size = () => report(`/size?w=${innerWidth}&h=${innerHeight}`);
size(); addEventListener("resize", size);
window.haiCinnyToken = (t) => report(`/token?ok=${t === "%s"}`)
  .then(() => fetch("/go")).then((r) => r.text())
  .then((go) => { if (go === "yes") location.replace("/"); });
window.haiCinnyOff = () => report("/token?ok=off");
window.webkit?.messageHandlers?.haiCinny?.postMessage({ login: true });
</script></body></html>""" % LOGIN_TOKEN.encode()

#: The other account's Cinny: its login page with a free homeserver field. It would take a
#: HAI token if one were ever handed over, and would ask for one if it could.
OTHER = b"""<!doctype html><html><body style="background:#322">
<input id="hs" value="matrix.org" autofocus>
<script>
const report = (path) => fetch(path).catch(() => {});
const hs = document.getElementById("hs");
report(`/other-report?editable=${!hs.readOnly && !hs.disabled}&value=${hs.value}`);
hs.addEventListener("input", () => report(`/other-typed?len=${hs.value.length}`));
window.haiCinnyToken = () => report("/other-token");
if (window.webkit?.messageHandlers?.haiCinny) {
  report("/other-handler");
  window.webkit.messageHandlers.haiCinny.postMessage({ login: true });
}
report(`/other-perm?p=${window.Notification ? Notification.permission : "none"}`);
// Test hook only: the check asks for a web notification, as Cinny sends on a message,
// and closes the one before it as Cinny does (its zHe keeps one at a time).
let last;
setInterval(() => fetch("/other-cmd").then((r) => r.text()).then((c) => {
  if (c !== "notify") return;
  const n = new Notification("Other room", { body: "hello" });
  n.onclick = () => report("/other-clicked");
  last?.close();
  last = n;
}), 150);
</script></body></html>"""

#: Cinny's root once signed in: reports its hash, as loaded and as the window changes it.
ROOT_PAGE = b"""<!doctype html><html><body><script>
const say = () => fetch(`/hash?h=${encodeURIComponent(location.hash)}`).catch(() => {});
say(); addEventListener("hashchange", say);
</script></body></html>"""

#: Whether the start page goes on to Cinny's root after its token (the second run only:
#: the first types into the start page itself).
GO = {"root": False}
seen: dict = {}
#: The next command the stand-in cockpit page fetches (`switch`: click the switcher).
CMD = {"next": ""}
failures: list[str] = []


def check(ok: bool, message: str) -> None:
    print(("ok   " if ok else "FAIL ") + message, flush=True)
    if not ok:
        failures.append(message)


def run(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, timeout=10).stdout.decode(errors="replace")


def until(fn, seconds: float = 10.0):
    deadline = time.time() + seconds
    value = fn()
    while not value and time.time() < deadline:
        time.sleep(0.1)
        value = fn()
    return value


class Cockpit(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the stdlib's name
        if self.path.startswith("/cinnycheck.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(COCKPIT)
            return
        if self.path == "/cmd":
            body, CMD["next"] = CMD["next"].encode(), ""
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *_args):
        pass


class Probe(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the stdlib's name
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/hai-start.html":
            body, kind = PROBE, "text/html"
        elif url.path == "/":
            body, kind = ROOT_PAGE, "text/html"
        elif url.path == "/go":
            body, kind = b"yes" if GO["root"] else b"no", "text/plain"
        else:
            seen.setdefault(url.path, []).append(dict(urllib.parse.parse_qsl(url.query)))
            body, kind = b"ok", "text/plain"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class OtherProbe(Probe):
    def do_GET(self):  # noqa: N802 - the stdlib's name
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/other-cmd"):
            body = OTHER if path == "/" else CMD.pop("other", "").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if path == "/" else "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


def start_gateway() -> int:
    """The gateway's `/matrix` socket, reduced to minting one login token."""
    ready: dict = {}

    async def handler(connection):
        await connection.recv()  # the page's token frame
        await connection.send(json.dumps({"type": "matrix.ready"}))
        frame = json.loads(await connection.recv())
        await connection.send(json.dumps({"id": frame["id"], "status": 200,
                                          "body": json.dumps({"login_token": LOGIN_TOKEN})}))
        await connection.wait_closed()

    async def main():
        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            ready["port"] = server.sockets[0].getsockname()[1]
            await asyncio.Future()

    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()
    return until(lambda: ready.get("port"), 10)


def open_window(state: pathlib.Path, cockpit: int, probe: int, gw: int, name: str,
                messages: str = "", other: int = 0):
    token_file = state / "token"
    token_file.write_text("cinnycheck")
    (state / "matrix_other").write_text("yes\n")
    base = f"http://127.0.0.1:{cockpit}"
    page = (f"{base}/cinnycheck.html?gw=ws://127.0.0.1:{gw}"
            f"&cinny=http://127.0.0.1:{probe}&cinny_other=http://127.0.0.1:{other}")
    if messages:
        page += "&" + urllib.parse.urlencode({"messages": messages})
    log = open(state / f"{name}.log", "w")  # noqa: SIM115 - outlives this call
    proc = subprocess.Popen(
        ["python3", str(ROOT / "window" / "hai_window.py"),
         "--url", f"{base}/avatar/index.html", "--cockpit-url", page,
         "--token-file", str(token_file), "--other-file", str(state / "matrix_other"),
         "--size", f"{SIZE[0]}x{SIZE[1]}", "--margin", "0", "--mute",
         "--dashboard-size", f"{DASHBOARD[0]}x{DASHBOARD[1]}", "--exit-after", "300"],
        stdout=log, stderr=subprocess.STDOUT,
        env=dict(os.environ, GDK_BACKEND="x11", WEBKIT_DISABLE_COMPOSITING_MODE="1",
                 WEBKIT_DISABLE_DMABUF_RENDERER="1",
                 # The one persistent store both runs share, and never the owner's.
                 XDG_DATA_HOME=str(state / "data"), XDG_CACHE_HOME=str(state / "cache"),
                 HAI_WINDOW_STATE=str(state / "window.json")),
    )
    # This process's window only: under load the X server still listed the last
    # run's, already full size, and it vanished mid-check (2026-10-23).
    wid = until(lambda: run("xdotool", "search", "--all", "--pid", str(proc.pid),
                            "--name", "HAI OS avatar").split(), 60)
    if not wid:
        proc.kill()
        raise SystemExit(f"FAIL window never mapped: {(state / f'{name}.log').read_text()[-1500:]}")
    def geometry():
        out = run("xdotool", "getwindowgeometry", "--shell", wid[0])
        return {k: int(v) for k, v in (line.split("=") for line in out.split() if "=" in line)}

    # Messages loads while the window is still the orb, before the cockpit exists.
    until(lambda: seen.get("/report"), 20)
    g = geometry()
    run("xdotool", "mousemove", "--sync", str(g["X"] + g["WIDTH"] // 2), str(g["Y"] + 30),
        "click", "1")
    until(lambda: geometry()["WIDTH"] == DASHBOARD[0], 30)
    time.sleep(1.5)  # the cockpit page's module has run
    g = geometry()
    return proc, g["X"], g["Y"]


def web_processes(parent: int) -> list[int]:
    """The window's WebKit web processes (its direct children named WebKitWebProcess)."""
    found = []
    for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
        try:
            text = stat.read_text()
        except OSError:
            continue
        comm, rest = text[text.index("(") + 1:text.rindex(")")], text[text.rindex(")") + 2:]
        if comm.startswith("WebKitWebProces") and int(rest.split()[1]) == parent:
            found.append(int(stat.parent.name))
    return found


def open_messages(x: int, y: int) -> None:
    run("xdotool", "mousemove", "--sync", str(x + 40), str(y + 25), "click", "1")


def toast_windows(pid: int) -> list[str]:
    return run("xdotool", "search", "--all", "--onlyvisible", "--pid", str(pid),
               "--name", "HAI OS toast").split()


#: The `Notify` frames hai-surface's notification service received, and its loop.
NOTIFY: dict = {"frames": [], "loop": None, "owned": False}


def start_notifications() -> bool:
    """hai-surface's own D-Bus notification service (`dbus_daemon`), on the private
    session bus check.sh starts, so what the window's WebKit sends lands here. False
    when it cannot own the name."""
    sys.path.insert(0, str(ROOT / "src"))
    from hai_surface import dbus_daemon

    async def main():
        NOTIFY["loop"] = asyncio.get_running_loop()
        async for frame in dbus_daemon.own_notifications(
                on_owned=lambda: NOTIFY.update(owned=True)):
            NOTIFY["frames"].append(frame)

    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()
    return bool(until(lambda: NOTIFY["owned"], 5))


def click_notice(notification_id: int) -> bool:
    """What a click on the notice's card or Activity row does: `invoke_default`."""
    from hai_surface import dbus_daemon
    return asyncio.run_coroutine_threadsafe(
        dbus_daemon.invoke_default(notification_id), NOTIFY["loop"]).result(5)


def check_other_account(pid: int) -> None:
    """Run 1, Messages open on the HAI start page: switch to the other account and back,
    then a web notification from the other account's Cinny, hidden, reaches the
    notification service and a click on it reaches Cinny."""
    check(seen.get("/other-perm") == [{"p": "granted"}],
          f"the other account's view is made at start and may notify: {seen.get('/other-perm')}")
    # Typed into the HAI page now, so that "same document" is visible after the round trip.
    held = int(seen["/typed"][-1]["len"])
    run("xdotool", "type", "--delay", "40", "xy")
    check(bool(until(lambda: seen["/typed"][-1]["len"] == str(held + 2), 5)),
          f"the HAI start page holds what was typed: {seen.get('/typed')}")
    CMD["next"] = "switch"
    first = until(lambda: seen.get("/other-report"), 20)
    check(bool(first) and first[0] == {"editable": "true", "value": "matrix.org"},
          f"switching shows the other Cinny, whose homeserver field is editable: {first}")
    time.sleep(1.5)  # the new view takes the focus
    run("xdotool", "type", "--delay", "40", "abc")
    typed = until(lambda: seen.get("/other-typed") and seen["/other-typed"][-1]["len"] == "13", 5)
    check(bool(typed),
          f"typing reaches the other account's homeserver field: {seen.get('/other-typed')}")
    time.sleep(1)
    check("/other-token" not in seen and "/other-handler" not in seen,
          f"the other origin got no HAI token and has no way to ask for one: "
          f"{[k for k in seen if k.startswith('/other-')]}")
    CMD["next"] = "switch"
    time.sleep(2)
    run("xdotool", "type", "--delay", "40", "z")
    back = until(lambda: seen["/typed"][-1]["len"] == str(held + 3), 5)
    check(bool(back),
          f"switching back lands on the same HAI document, still signed in: {seen['/typed'][-3:]}")
    check(len(seen.get("/other-report", [])) == 1,
          "switching back and forth made the other view once, not again")
    CMD["other"] = "notify"
    # Through the notification service, never a card of the window's own: only the
    # gateway can hold it quiet under do not disturb (2026-10-27).
    sent = until(lambda: [f["data"] for f in NOTIFY["frames"] if f["type"] == "notification"], 10)
    check(bool(sent) and sent[0]["app_name"] == "Other Matrix account"
          and sent[0].get("action") == "default",
          f"the other account's web notification reaches the notification service, "
          f"clickable and named for that account: {sent}")
    check(not toast_windows(pid), "the window draws no card of its own for it")
    # Before the click below, which opens that view and so drops what it sends next.
    CMD["other"] = "notify"
    sent = until(lambda: [f["data"] for f in NOTIFY["frames"]
                          if f["type"] == "notification"][1:], 10)
    time.sleep(1)
    closed = [f for f in NOTIFY["frames"] if f["type"] == "notification_closed"]
    check(bool(sent) and not closed, f"Cinny closing its last notice for the next one is not "
          f"a read, so its Activity line stays unseen: sent {sent}, closed {closed}")
    if sent:
        check(click_notice(sent[0]["id"]), "the notification service owns the name to click it")
        clicked = until(lambda: seen.get("/other-clicked"), 10)
        check(bool(clicked),
              "a click on the notice reaches the notification's own handler in Cinny")


def main() -> int:
    state = pathlib.Path(tempfile.mkdtemp(prefix="cinnycheck-"))
    cockpit = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Cockpit, directory=str(ROOT / "cockpit")))
    probe = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Probe)
    other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), OtherProbe)
    for s in (cockpit, probe, other):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    gw = start_gateway()
    check(start_notifications(),
          "hai-surface's notification service owns the name on the private bus")
    counts = []
    for n in (1, 2):
        seen.clear()
        GO["root"] = n == 2
        proc, x, y = open_window(
            state, cockpit.server_address[1], probe.server_address[1], gw, f"run{n}",
            ROUTE if n == 2 else "", other.server_address[1])
        try:
            got = seen.get("/report")
            counts.append((got[0]["ls"], got[0]["idb"]) if got else None)
            if n == 1:
                check(bool(got), "the window loaded Messages before the cockpit was opened")
                open_messages(x, y)
                again = until(lambda: len(seen.get("/report", [])) > 1, 20)
                check(bool(again) and seen["/report"][1]["ls"] == "2",
                      f"opening Messages reloads the start page that asked too early: "
                      f"{seen.get('/report')}")
                run("xdotool", "type", "--delay", "40", "abc")
                # Each key reports on its own: wait for the third, not the first report.
                typed = until(lambda: seen.get("/typed") and seen["/typed"][-1]["len"] == "3", 5)
                check(bool(typed),
                      f"typing reaches the Cinny view (length only): {(seen.get('/typed') or [None])[-1]}")
                tok = until(lambda: [t for t in seen.get("/token", []) if t["ok"] != "off"], 5)
                check(bool(tok) and tok[0]["ok"] == "true",
                      f"the sign-in hand-off reached the start page with the minted token: {tok}")
                # Laid out full-size while hidden at start, the view kept that size and
                # spilled past the dialog once shown (2026-10-14).
                fits = until(lambda: seen.get("/size", [{}])[-1] == {"w": "560", "h": "280"}, 5)
                # Every report, not the last: once (2026-10-23) the last was the
                # overlay's full size, and whether it had ever fitted is the cause.
                check(bool(fits), f"the Messages view is the frame's size, 560x280: "
                                  f"{seen.get('/size', [])}")
                check_other_account(proc.pid)
                # A dead web process left a black panel until the window restarted.
                killed = web_processes(proc.pid)
                check(bool(killed), f"the window runs WebKit web processes: {killed}")
                for pid in killed:
                    os.kill(pid, signal.SIGKILL)
                back = until(lambda: len(seen.get("/report", [])) > 2, 30)
                check(bool(back) and seen["/report"][2]["ls"] == "3",
                      f"Messages loads again after its web process died: {seen.get('/report')}")
                check("web process ended (crashed)" in (state / "run1.log").read_text(),
                      "the window says in its journal why Messages reloaded")
            if n == 2:
                hashes = until(lambda: [h for h in seen.get("/hash", [])
                                        if h.get("h") == f"#{ROUTE}"], 30)
                check(bool(hashes), f"a cockpit loaded with ?messages= put Cinny on that message: "
                                    f"{seen.get('/hash')}")
            time.sleep(3)  # WebKit flushes localStorage on a timer
        finally:
            proc.terminate()  # by PID, as a service restart does
            proc.wait(15)
    check(counts == [("1", "1"), ("4", "4")],
          f"Cinny's localStorage and IndexedDB count 1 then 4 across a window restart: {counts}")
    print("FAIL" if failures else "ok   Messages check passed", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    # Only xvfb-run's private Xauthority means a virtual screen; anything else is the
    # owner's desktop, where xdotool would move their real mouse and keyboard (2026-10-12).
    if "/xvfb-run." not in os.environ.get("XAUTHORITY", ""):
        sys.exit(f"refusing to run on a real display: start {os.path.basename(__file__)}"
                 " through its xvfb-run launcher")
    # Its own session bus, or the window's test notification lands in the owner's Activity.
    if os.environ.get("CINNYCHECK_BUS") != "private":
        sys.exit(f"refusing to run on the desktop's bus: start {os.path.basename(__file__)}"
                 " through check.sh, which gives it dbus-run-session")
    sys.exit(main())

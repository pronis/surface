#!/usr/bin/env python3
"""Hand-run check of the Messages dialog: Cinny in an iframe, signed in through the gateway.

Not part of the gate. Needs docker, openssl, the nginx + Tuwunel images the federation
probe pins (pulled on first use), network for Cinny's pinned release (hai-texting's
`install_cinny`), and a Chrome that cockpit/selftest.py finds. Run unsandboxed:

    hai-surface/.venv/bin/python hai-surface/integration/cinny_panel.py

What it does (everything throwaway; containers are named `haichat-probe-cinny-*`, so no
other container is touched):
  1. one Tuwunel (hai-texting/scripts/matrix-federation-probe.py's `Server`, imported),
     an owner `alice` and a `bob`;
  2. the real gateway (`hai-surface`) with alice's throwaway token and password;
  3. Cinny installed into a temporary directory, its homeserver pointed at that Tuwunel,
     and served by machine/boot/cockpit_server.py; the cockpit served the same way;
  4. headless Chrome, fresh profile: open the cockpit with `?cinny=`, click Messages.
Checks: (a) a "Cinny Web" device appears on alice's account (the one-time token worked);
(b) in an encrypted room bob made, a message typed into Cinny's composer reaches the
server as m.room.encrypted from alice; (c) a message from bob while the dialog is closed
lights the unread dot on the Messages button; (d) no uncaught exception on the cockpit page.
Every process is killed by PID and the containers, network and tmp dirs removed in a finally.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OS_ROOT = ROOT.parent
TEXTING = OS_ROOT / "hai-texting"
sys.path.insert(0, str(ROOT / "cockpit"))
import selftest as cockpit  # noqa: E402 - CDP client, until(), chrome_binary(), free_port()

spec = importlib.util.spec_from_file_location(
    "probe", TEXTING / "scripts" / "matrix-federation-probe.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
# Our own names: the probe's teardown() removes everything under its prefix.
probe.PREFIX = "haichat-probe-cinny"
probe.NET = f"{probe.PREFIX}-net"

FAILED: list[str] = []
PROCS: list[subprocess.Popen] = []
TEXT = "hello from Cinny"


def check(name: str, ok: bool, detail: object = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILED.append(name)
    return ok


def spawn(argv: list[str], env: dict, log: Path) -> subprocess.Popen:
    p = subprocess.Popen(argv, env=env, stdout=open(log, "w"), stderr=subprocess.STDOUT)
    PROCS.append(p)
    return p


def wait_port(port: int, seconds: float = 30.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


def wait_for_installer(minutes: float = 30.0) -> None:
    path = TEXTING / "src/hai_texting/matrix.py"
    end = time.time() + minutes * 60
    while "def install_cinny" not in path.read_text():
        if time.time() > end:
            raise SystemExit("FAIL: hai_texting.matrix.install_cinny never appeared")
        time.sleep(10)


def install_cinny(tmp: Path, homeserver: str) -> Path:
    wait_for_installer()
    sys.path.insert(0, str(TEXTING / "src"))
    saved = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME")}
    (tmp / "home").mkdir()
    os.environ["HOME"] = str(tmp / "home")  # the installer reads settings under HOME
    os.environ.pop("XDG_CONFIG_HOME", None)
    os.environ.pop("XDG_DATA_HOME", None)
    try:
        from hai_texting.matrix import install_cinny as install
        target = tmp / "cinny"
        print(install(target=target))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    cfg = json.loads((target / "config.json").read_text())
    cfg["homeserverList"] = [homeserver]
    (target / "config.json").write_text(json.dumps(cfg, indent=2))
    return target


def serve(directory: Path, tmp: Path, name: str) -> int:
    port = cockpit.free_port()
    spawn([sys.executable, str(OS_ROOT / "machine/boot/cockpit_server.py"), str(port),
           str(directory)], dict(os.environ), tmp / f"{name}.log")
    wait_port(port)
    return port


class Browser:
    """One headless Chrome (fresh profile) on the cockpit."""

    def __init__(self, tmp: Path, url: str):
        self.debug = cockpit.free_port()
        self.proc = spawn(
            [cockpit.chrome_binary(), "--headless=old", "--no-sandbox", "--mute-audio",
             "--disable-crash-reporter", "--ozone-platform=headless", "--enable-unsafe-swiftshader",
             "--use-angle=swiftshader", "--in-process-gpu", "--window-size=1440,900",
             f"--user-data-dir={tmp / 'profile'}", f"--remote-debugging-port={self.debug}",
             "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
            dict(os.environ), tmp / "chrome.log")
        self.cdp = cockpit.CDP(cockpit.until(lambda: self._target("page"), bool, 20))
        self.cdp.sock.settimeout(120)  # Cinny is busy in WebAssembly on the same process
        self.cdp.call("Page.enable")
        self.cdp.call("Runtime.enable")
        self.cdp.call("Page.navigate", url=url)
        cockpit.until(lambda: self.js("!!document.getElementById('chat-toggle')"), bool, 20)
        time.sleep(1)  # app.js stores the token in localStorage before the panel reads it

    def _target(self, kind: str):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.debug}/json/list", timeout=2) as r:
                found = [t for t in json.load(r) if t.get("type") == kind]
        except OSError:
            return None
        return found[0]["webSocketDebuggerUrl"] if found else None

    def js(self, expr: str):
        return self.cdp.evaluate(expr)

    def frame_js(self, expr: str):
        """Run `expr` inside Cinny's frame (an isolated world on its frame id: the frame
        is same-site with the cockpit, so it is no separate target, and cross-origin)."""
        tree = self.cdp.call("Page.getFrameTree")["frameTree"]
        frame_id = tree["childFrames"][0]["frame"]["id"]
        ctx = self.cdp.call("Page.createIsolatedWorld", frameId=frame_id)["executionContextId"]
        out = self.cdp.call("Runtime.evaluate", expression=expr, contextId=ctx,
                            returnByValue=True, awaitPromise=True)
        return out["result"].get("value")

    def type_and_enter(self, text: str) -> None:
        self.frame_js("document.querySelector('[data-editable-name=\"RoomInput\"]').focus()")
        self.cdp.call("Input.insertText", text=text)
        ev = dict(key="Enter", code="Enter", windowsVirtualKeyCode=13, nativeVirtualKeyCode=13,
                  text="\r")
        self.cdp.call("Input.dispatchKeyEvent", type="keyDown", **ev)
        self.cdp.call("Input.dispatchKeyEvent", type="keyUp", **ev)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="haichat-probe-cinny-"))
    try:
        return run(tmp)
    finally:
        if FAILED:  # the gateway's own words, before the dir that holds them goes
            for log in sorted(tmp.glob("gateway*.log")):
                print(f"--- {log.name} (tail)\n" + "\n".join(log.read_text().splitlines()[-15:]))
        for p in PROCS:
            p.send_signal(signal.SIGTERM)
        for p in PROCS:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        probe.teardown()
        shutil.rmtree(tmp, ignore_errors=True)


def run(tmp: Path) -> int:
    probe.teardown()
    ca = probe.make_certs(str(tmp), "a")
    probe.docker("network", "create", "--subnet", probe.SUBNET, probe.NET)
    A = probe.Server("a", cockpit.free_port(), str(tmp), {}, None)
    A.start(A.write_files(ca))
    A.wait_up()
    A.register("alice")
    A.register("bob")
    alice = A.uid("alice")

    creds = tmp / "creds"
    creds.mkdir()
    (creds / "matrix-owner-token").write_text(A.tokens["alice"])
    (creds / "matrix-owner-password").write_text(probe.PASSWORD)
    tokens = tmp / "tokens"
    tokens.mkdir()
    gate_token = "cinny-check-token"
    (tokens / "cockpit").write_text(gate_token)
    (tokens / "surface").write_text("cinny-check-surface")
    home = tmp / "gwhome"
    home.mkdir()
    env = dict(os.environ, HOME=str(home))
    for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        env.pop(k, None)
    gw = cockpit.free_port()
    spawn([str(ROOT / ".venv/bin/hai-surface")],
          dict(env, HAI_SURFACE_PORT=str(gw), HAI_TOKEN_DIR=str(tokens),
               HAI_TOKEN_FILE=str(tmp / "none"), HAI_SURFACE_NOTIFICATIONS_ROUTE="off",
               HAI_SURFACE_SESSION_LOG=str(tmp / "sessions.db"),
               HAI_SURFACE_UPSTREAM="http://127.0.0.1:9", HAI_MATRIX_URL=A.url,
               HAI_MATRIX_CREDENTIALS=str(creds), HAI_MATRIX_POLL_S="2"),
          tmp / "gateway.log")
    wait_port(gw)

    cinny_port = serve(install_cinny(tmp, A.url), tmp, "cinny-server")
    site_port = serve(ROOT / "cockpit", tmp, "cockpit-server")

    b = Browser(tmp, f"http://127.0.0.1:{site_port}/index.html?gw=ws://127.0.0.1:{gw}"
                f"&token={gate_token}&mode=cockpit&cinny=http://127.0.0.1:{cinny_port}")
    b.js("document.getElementById('chat-toggle').click()")

    # (a) the one-time token signed Cinny in: a new device on alice's account.
    def devices() -> list[str]:
        st, body = A.api("GET", "/devices", user="alice")
        return [d.get("display_name") or "" for d in body.get("devices", [])] if st == 200 else []
    named = cockpit.until(devices, lambda names: any("Cinny" in n for n in names), 90)
    check("a Cinny Web device appears on alice's account", any("Cinny" in n for n in named), named)

    # (b) an encrypted room from bob, alice joins by API; type in Cinny and send.
    room = A.create_room("bob", invite=[alice], encrypted=True)
    st, body = A.join("alice", room, A.server_name)
    check("alice joins bob's encrypted room by API", st == 200, (st, body))
    b.frame_js(f"location.hash = '#/home/{room}/'")
    ready = cockpit.until(
        lambda: b.frame_js("!!document.querySelector('[data-editable-name=\"RoomInput\"]')"),
        bool, 90)
    check("Cinny shows the room composer", bool(ready))
    if ready:
        b.type_and_enter(TEXT)

    def encrypted_from_alice() -> bool:
        st, body = A.api("GET", f"/rooms/{probe.q(room)}/messages?dir=b&limit=50", user="bob")
        return st == 200 and any(
            e.get("sender") == alice and e.get("type") == "m.room.encrypted"
            for e in body.get("chunk", []))
    check("an m.room.encrypted event from alice reaches the server",
          bool(cockpit.until(encrypted_from_alice, bool, 60)))

    # (c) bob writes while the dialog is closed: the Messages button lights its dot.
    b.frame_js("location.hash = '#/home/'")  # no open room, so Cinny sends no read receipt
    time.sleep(2)
    b.js("document.getElementById('chat').close()")
    # The server's own welcome room is unread for alice too; read it by API, as the
    # owner would, so the dot reflects only what bob writes next.
    st, notes = A.api("GET", "/notifications?limit=50", user="alice")
    for n in notes.get("notifications", []):
        if not n.get("read"):
            A.api("POST", f"/rooms/{probe.q(n['room_id'])}/receipt/m.read/"
                  f"{probe.q(n['event']['event_id'])}", {}, "alice")
    dot = "document.getElementById('chat-toggle').hasAttribute('data-unread')"
    check("the dot goes off once alice has read everything (the welcome room, by API)",
          bool(cockpit.until(lambda: not b.js(dot), bool, 30)))
    A.send("bob", room, "ping while closed")
    lit = cockpit.until(lambda: b.js(dot), bool, 30)
    check("the Messages button gets its unread dot", bool(lit))

    # (d) the cockpit page itself stayed clean.
    check("no uncaught exception on the cockpit page", not b.cdp.errors, b.cdp.errors[:2])

    print("PASS" if not FAILED else f"FAIL: {', '.join(FAILED)}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

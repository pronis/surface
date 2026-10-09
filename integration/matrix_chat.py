#!/usr/bin/env python3
"""Hand-run check of the Messages panel's rooms, timeline and composer (P3).

Not part of the gate. Needs docker, openssl, and the nginx + Tuwunel images the
federation probe pins (pulled on first use), plus a Chrome that
cockpit/selftest.py finds. Run from anywhere with hai-surface's interpreter:

    hai-surface/.venv/bin/python hai-surface/integration/matrix_chat.py

What it does (everything throwaway; containers and the network are named
`haichat-probe-chat*`, so no other container is touched):
  1. two federated Tuwunels A and B, set up by hai-texting/scripts/matrix-federation-probe.py's
     own `Server` and `make_certs` (imported, not copied; throwaway CA, TLS terminators);
  2. an owner on each made the probe's way (registration token on a throwaway server),
     not hai_texting.matrix create_owner, which needs a host Tuwunel binary;
  3. two real gateways (`hai-surface`), one per server, with throwaway tokens and
     credential dirs, and two headless Chromium cockpits with fresh profiles;
  4. both pages do the P2 key setup; then A starts a chat with B and sends, B accepts
     the invite and reads it, B replies, A sends two lines with Shift+Enter;
  5. raw `/rooms/{id}/messages` on A's and B's servers: every message is m.room.encrypted
     and no plaintext appears; a room B makes unencrypted shows "This room is not
     encrypted" on A with the composer disabled; no console error on either page.
Every process is killed by PID and the containers, network and tmp dirs removed in a finally.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import matrix_panel as mp  # noqa: E402 - Device, spawn, wait_port, check; shares its PROCS/FAILED

cockpit = mp.cockpit


def _patient(init):
    """The page is busy in WebAssembly making keys; a loaded box misses devtools' 20 s."""
    def make(self, *args, **kw):
        init(self, *args, **kw)
        self.cdp.sock.settimeout(180)
    return make


mp.Device.__init__ = _patient(mp.Device.__init__)
ROOT = mp.ROOT
spec = importlib.util.spec_from_file_location(
    "probe", mp.TEXTING / "scripts" / "matrix-federation-probe.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
# Our own names: the probe's teardown() removes everything under its prefix.
probe.PREFIX = "haichat-probe-chat"
probe.NET = f"{probe.PREFIX}-net"

FIRST, SECOND, REPLY = "hello from A", "hello from B", "hello from A line 2"
TWO_LINES = "first line\nsecond line"
EARLY = "sent before carol had a device"


def type_into(d, text: str) -> None:
    d.js("document.getElementById('chat-input').focus()")
    d.cdp.call("Input.insertText", text=text)


def key(d, shift: bool = False) -> None:
    ev = dict(key="Enter", code="Enter", windowsVirtualKeyCode=13, nativeVirtualKeyCode=13,
              modifiers=8 if shift else 0, text="\r")
    d.cdp.call("Input.dispatchKeyEvent", type="keyDown", **ev)
    d.cdp.call("Input.dispatchKeyEvent", type="keyUp", **ev)


def texts(d) -> list[str]:
    return d.js("[...document.querySelectorAll('#chat-timeline .chat-msg-text')]"
                ".map(e => e.textContent)") or []


def has(d, want: str) -> bool:
    return bool(cockpit.until(lambda: want in texts(d), bool, 60))


def setup_keys(d) -> str:
    d.wait_status(lambda s: "protected" in s or "failed" in s)
    d.press_go()
    return d.wait_status(lambda s: s.startswith("Signed in") or "failed" in s)


def raw_room(server, user, room) -> tuple[list[dict], str]:
    url = f"{server.url}/_matrix/client/v3/rooms/{probe.q(room)}/messages?dir=b&limit=100"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {server.tokens[user]}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode()
    return json.loads(raw).get("chunk", []), raw


def main(body=None) -> int:
    tmp = Path(tempfile.mkdtemp(prefix="haichat-probe-chat-"))
    try:
        return (body or run)(tmp)
    finally:
        if mp.FAILED:
            for log in sorted(tmp.glob("gateway-*.log")):
                print(f"--- {log.name} (tail)\n" + "\n".join(log.read_text().splitlines()[-15:]))
        for p in mp.PROCS:
            p.send_signal(signal.SIGTERM)
        for p in mp.PROCS:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        probe.teardown()
        shutil.rmtree(tmp, ignore_errors=True)


def rig(tmp: Path) -> SimpleNamespace:
    """Two federated servers, with a gateway and a keyed-up cockpit on each."""
    probe.teardown()
    ca = probe.make_certs(str(tmp), "ab")
    probe.docker("network", "create", "--subnet", probe.SUBNET, probe.NET)
    srv = {}
    for L in "ab":
        srv[L] = probe.Server(L, cockpit.free_port(), str(tmp), {}, None)
        srv[L].start(srv[L].write_files(ca))
    for s in srv.values():
        s.wait_up()
    A, B = srv["a"], srv["b"]
    A.register("alice")
    B.register("bob")
    alice, bob = A.uid("alice"), B.uid("bob")

    SimpleHTTPRequestHandler.extensions_map.update({".mjs": "text/javascript",
                                                    ".wasm": "application/wasm"})

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(ROOT / "cockpit")))
    site.daemon_threads = True
    threading.Thread(target=site.serve_forever, daemon=True).start()
    site_port = site.server_address[1]

    gate_token = "chat-check-token"
    tokens = tmp / "tokens"
    tokens.mkdir()
    (tokens / "cockpit").write_text(gate_token)
    (tokens / "surface").write_text("chat-check-surface")
    home = tmp / "home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home))
    for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        env.pop(k, None)

    def gateway(server, user) -> int:
        creds = tmp / f"creds-{user}"
        creds.mkdir()
        (creds / "matrix-owner-token").write_text(server.tokens[user])
        (creds / "matrix-owner-password").write_text(probe.PASSWORD)
        port = cockpit.free_port()
        genv = dict(env, HAI_SURFACE_PORT=str(port), HAI_TOKEN_DIR=str(tokens),
                    HAI_TOKEN_FILE=str(tmp / "none"), HAI_SURFACE_NOTIFICATIONS_ROUTE="off",
                    HAI_SURFACE_SESSION_LOG=str(tmp / f"sessions-{port}.db"),
                    HAI_SURFACE_UPSTREAM="http://127.0.0.1:9", HAI_MATRIX_URL=server.url,
                    HAI_MATRIX_CREDENTIALS=str(creds), HAI_MATRIX_POLL_S="2")
        mp.spawn([str(ROOT / ".venv/bin/hai-surface")], genv, tmp / f"gateway-{user}.log")
        mp.wait_port(port)
        return port

    gwa, gwb = gateway(A, "alice"), gateway(B, "bob")
    da = mp.Device(tmp, "a", site_port, gwa, gate_token)
    db = mp.Device(tmp, "b", site_port, gwb, gate_token)
    for name, d in (("A", da), ("B", db)):
        final = setup_keys(d)
        mp.check(f"{name} finished the key setup", "this device verified" in final, final)

    return SimpleNamespace(A=A, B=B, alice=alice, bob=bob, da=da, db=db, tmp=tmp,
                           gateway=gateway, site_port=site_port, gate_token=gate_token)


def run(tmp: Path) -> int:
    r = rig(tmp)
    A, B, alice, bob, da, db = r.A, r.B, r.alice, r.bob, r.da, r.db

    # A starts a chat with B.
    da.js(f"document.getElementById('chat-friend').value = {json.dumps(bob)}")
    da.js("document.getElementById('chat-new-go').click()")
    cockpit.until(lambda: da.js("document.getElementById('chat-title').textContent"), bool, 30)
    mp.check("A's new chat opens a conversation",
             not da.js("document.getElementById('chat-view').hidden"))
    type_into(da, FIRST)
    key(da)
    mp.check("A sees its own message", has(da, FIRST), texts(da))

    # B sees the invite, accepts, reads.
    got = cockpit.until(
        lambda: db.js("document.querySelectorAll('#chat-rooms .chat-invite').length"), bool, 60)
    mp.check("B sees the invite at the top of its list", bool(got))
    db.js("document.querySelector('#chat-rooms .chat-invite button').click()")
    mp.check("B reads 'hello from A' in plain text", has(db, FIRST), texts(db))
    mp.check("B's message shows the sender and a time",
             bool(db.js("(() => { const m = document.querySelector('#chat-timeline .chat-msg');"
                        " return /^\\S.*\\d\\d:\\d\\d$/.test(m.querySelector('.chat-msg-head')"
                        ".textContent); })()")))
    dm = db.js("document.querySelector('#chat-rooms .chat-room.open')?.textContent") or ""
    mp.check("B's list shows the DM under the friend's name, no invite left",
             "alice" in dm and db.js("document.querySelectorAll('#chat-rooms .chat-invite').length")
             == 0, dm)

    # B replies; A reads.
    type_into(db, SECOND)
    key(db)
    mp.check("A reads 'hello from B'", has(da, SECOND), texts(da))

    # A sends two lines with Shift+Enter.
    type_into(da, "first line")
    key(da, shift=True)
    type_into(da, "second line")
    key(da)
    mp.check("B receives both lines in one message", has(db, TWO_LINES), texts(db))
    mp.check("the composer is empty after sending",
             da.js("document.getElementById('chat-input').value") == "")

    # Server side: ciphertext only, on both stores.
    # Each server also holds its own admin room (the first account gets one);
    # the DM is the shared one.
    rooms_a = A.api("GET", "/joined_rooms", user="alice")[1].get("joined_rooms", [])
    rooms_b = B.api("GET", "/joined_rooms", user="bob")[1].get("joined_rooms", [])
    shared = sorted(set(rooms_a) & set(rooms_b))
    mp.check("the DM is on both servers", len(shared) == 1, (rooms_a, rooms_b))
    rooms_a = shared
    room = rooms_a[0]
    for name, server, user in (("A", A, "alice"), ("B", B, "bob")):
        chunk, raw = raw_room(server, user, room)
        msgs = [e for e in chunk if e["type"] in ("m.room.message", "m.room.encrypted")]
        mp.check(f"{name}'s store: all {len(msgs)} message events are m.room.encrypted",
                 len(msgs) == 3 and all(e["type"] == "m.room.encrypted" for e in msgs),
                 [e["type"] for e in msgs])
        mp.check(f"{name}'s store: no plaintext in the raw response",
                 not any(t in raw for t in (FIRST, SECOND, "first line", "second line")))
    direct = A.api("GET", f"/user/{probe.q(alice)}/account_data/m.direct", user="alice")[1]
    mp.check("A's m.direct names the room under B's id", room in direct.get(bob, []), direct)

    # An unencrypted room made elsewhere: no composer.
    plain = B.create_room("bob", [alice], encrypted=False)
    cockpit.until(lambda: da.js(
        f"!!document.querySelector('#chat-rooms .chat-invite[data-room={json.dumps(plain)}]')"),
        bool, 60)
    da.js("document.querySelector('#chat-rooms .chat-invite"
          f"[data-room={json.dumps(plain)}] button').click()")
    shown = cockpit.until(
        lambda: da.js("document.getElementById('chat-notice').textContent"), bool, 30)
    mp.check("an unencrypted room says so and disables the composer",
             shown == "This room is not encrypted"
             and da.js("document.getElementById('chat-input').disabled")
             and da.js("document.getElementById('chat-send').disabled"), shown)

    # The gateway's unread count (matrix_notify.py) lights B's chat button while
    # its panel is closed; opening it on that chat sends the receipt that clears it.
    # The server's welcome in B's admin room is unread too: read it first, so the
    # dot is dark before A writes.
    dot = "document.getElementById('chat-toggle').hasAttribute('data-unread')"
    for n in B.api("GET", "/notifications", user="bob")[1].get("notifications", []):
        if not n["read"]:
            B.api("POST", f"/rooms/{probe.q(n['room_id'])}/receipt/m.read/"
                  f"{probe.q(n['event']['event_id'])}", {}, user="bob")
    dark = cockpit.until(lambda: not db.js(dot), bool, 30)
    mp.check("B's chat button has no dot once everything is read", bool(dark))
    db.js("document.getElementById('chat').close()")
    da.js(f"document.querySelector('#chat-rooms .chat-room[data-room={json.dumps(room)}]').click()")
    type_into(da, "are you there?")
    key(da)
    lit = cockpit.until(lambda: db.js(dot), bool, 60)
    mp.check("B's chat button shows the unread dot", bool(lit))
    db.js("document.getElementById('chat-toggle').click()")
    mp.check("opening B's panel on that chat clears the dot",
             bool(cockpit.until(lambda: not db.js(dot), bool, 60)))

    # A friend who has never opened Messages has no device: A is warned before sending,
    # and what A sends then stays unreadable on carol's later device, which says why.
    B.register("carol")
    carol = B.uid("carol")
    da.js(f"document.getElementById('chat-friend').value = {json.dumps(carol)}")
    da.js("document.getElementById('chat-new-go').click()")
    warned = cockpit.until(lambda: da.js("document.getElementById('chat-notice').textContent"),
                           lambda t: "opened Messages" in (t or ""), 60) or ""
    mp.check("A is warned that carol has not opened Messages yet",
             "carol" in warned and "hasn't opened Messages yet" in warned, warned)
    type_into(da, EARLY)
    key(da)
    dc = mp.Device(r.tmp, "c", r.site_port, r.gateway(B, "carol"), r.gate_token)
    final = setup_keys(dc)
    mp.check("carol finished the key setup", "this device verified" in final, final)
    cockpit.until(lambda: dc.js("document.querySelectorAll('#chat-rooms .chat-invite').length"),
                  bool, 60)
    dc.js("document.querySelector('#chat-rooms .chat-invite button').click()")
    shown = cockpit.until(lambda: texts(dc), lambda t: bool(t) and t[0] != "Decrypting…", 60) or []
    print(f"carol sees: {shown!r}")
    mp.check("carol's page names why the early message is unreadable",
             len(shown) == 1 and shown[0] not in (EARLY, "This message could not be decrypted."),
             shown)

    for name, d in (("A", da), ("B", db), ("C", dc)):
        mp.check(f"no console error on {name}'s page", not d.cdp.errors, d.cdp.errors[:2])

    print("PASS" if not mp.FAILED else f"FAIL: {', '.join(mp.FAILED)}")
    return 1 if mp.FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

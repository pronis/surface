#!/usr/bin/env python3
"""Hand-run check of the Messages panel (P2) against a real throwaway Tuwunel.

Not part of the gate: it needs the installed Tuwunel binary and ~20s of real
crypto. Run from anywhere with hai-surface's interpreter:

    hai-surface/.venv/bin/python hai-surface/integration/matrix_panel.py

What it does, all under one temporary HOME (never the live server on :18707,
never ~/.config/hai; the binary under ~/.local/share/hai-texting is only
symlinked, read-only):
  1. init + start a Tuwunel on a free port, create a throwaway owner (hai-texting's CLI);
  2. start the real gateway (`hai-surface`) pointed at it with HAI_MATRIX_URL and
     HAI_MATRIX_CREDENTIALS, and serve cockpit/ over HTTP;
  3. headless Chrome, fresh profile: open the panel, read the recovery key from the
     DOM, press "I wrote it down", wait for "this device verified" and "key backup on";
  4. a second fresh profile (= a new device: a second /login token, a second gateway)
     enters a wrong key (must be refused) and then the recovery key (must verify);
  5. as the account over the client API: cross-signing keys and a key backup exist.
Every process is killed by PID and the temporary HOME removed on the way out.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from functools import partial, reduce
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXTING = ROOT.parent / "hai-texting"
sys.path.insert(0, str(ROOT / "cockpit"))
import selftest as cockpit  # noqa: E402 - CDP client, until(), chrome_binary(), free_port()

FAILED: list[str] = []
PROCS: list[subprocess.Popen] = []


def check(name: str, ok: bool, detail: object = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILED.append(name)
    return ok


def wrong_recovery_key() -> str:
    """A well-formed recovery key (base58, 0x8b01 prefix, parity) that is not the account's."""
    raw = bytes([0x8B, 0x01]) + os.urandom(32)
    raw += bytes([reduce(lambda a, b: a ^ b, raw)])
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n, out = int.from_bytes(raw, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = alphabet[r] + out
    return out


def call(url: str, data: dict | None = None, token: str | None = None) -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"} if data is not None else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url, data=None if data is None else json.dumps(data).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def spawn(argv: list[str], env: dict, log: Path) -> subprocess.Popen:
    p = subprocess.Popen(argv, env=env, stdout=open(log, "w"), stderr=subprocess.STDOUT)
    PROCS.append(p)
    return p


def wait_port(port: int, seconds: float = 30.0) -> bool:
    import socket
    end = time.time() + seconds
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


class Device:
    """One headless browser (fresh profile) on one gateway."""

    def __init__(self, tmp: Path, name: str, site_port: int, gw_port: int, token: str):
        self.debug = cockpit.free_port()
        profile = tmp / f"profile-{name}"
        self.proc = spawn(
            [cockpit.chrome_binary(), "--headless=old", "--no-sandbox", "--mute-audio",
             "--disable-crash-reporter", "--ozone-platform=headless", "--enable-unsafe-swiftshader",
             "--use-angle=swiftshader", "--in-process-gpu", "--window-size=1440,900",
             f"--user-data-dir={profile}", f"--remote-debugging-port={self.debug}",
             "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
            dict(os.environ), tmp / f"chrome-{name}.log")
        target = cockpit.until(self._target, bool, 20)
        self.cdp = cockpit.CDP(target)
        self.cdp.call("Page.enable")
        self.cdp.call("Runtime.enable")
        self.cdp.call("Page.navigate", url=f"http://127.0.0.1:{site_port}/index.html"
                      f"?gw=ws://127.0.0.1:{gw_port}&token={token}&mode=cockpit")
        cockpit.until(lambda: self.js("!!document.getElementById('chat-toggle')"), bool, 20)
        time.sleep(1)  # app.js stores the token in localStorage before the panel reads it
        self.js("document.getElementById('chat-toggle').click()")

    def _target(self):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.debug}/json/list", timeout=2) as r:
                pages = [t for t in json.load(r) if t.get("type") == "page"]
        except OSError:
            return None
        return pages[0]["webSocketDebuggerUrl"] if pages else None

    def js(self, expr: str):
        return self.cdp.evaluate(expr)

    def status(self) -> str:
        return self.js("document.getElementById('chat-status').textContent") or ""

    def wait_status(self, want, seconds: float = 90.0) -> str:
        return cockpit.until(self.status, want, seconds)

    def visible(self, id_: str) -> bool:
        return bool(self.js(f"!document.getElementById('{id_}').hidden"))

    def press_go(self, typed: str | None = None) -> None:
        if typed is not None:
            self.js("document.getElementById('chat-key-input').value = " + json.dumps(typed))
        self.js("document.getElementById('chat-key-go').click()")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="hai-matrix-panel-"))
    try:
        return run(tmp)
    finally:
        if FAILED:  # the gateway's own words, before the HOME that holds them goes
            for log in sorted(tmp.glob("gateway-*.log")):
                print(f"--- {log.name} (tail)\n" + "\n".join(log.read_text().splitlines()[-15:]))
        for p in PROCS:
            p.send_signal(signal.SIGTERM)
        for p in PROCS:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        shutil.rmtree(tmp, ignore_errors=True)


def run(tmp: Path) -> int:
    home = tmp / "home"
    fake = tmp / "fakebin"
    fake.mkdir()
    home.mkdir()
    (fake / "tailscale").write_text(
        '#!/bin/sh\necho \'{"Self":{"DNSName":"panel-box.tail-test.ts.net."}}\'\n')
    (fake / "tailscale").chmod(0o755)
    real_bin = Path.home() / ".local/share/hai-texting/tuwunel/bin"
    if not (real_bin / "tuwunel").exists():
        print("FAIL: no Tuwunel binary at", real_bin)
        return 1
    (home / ".local/share/hai-texting/tuwunel").mkdir(parents=True)
    (home / ".local/share/hai-texting/tuwunel/bin").symlink_to(real_bin)
    env = dict(os.environ, HOME=str(home), PATH=f"{fake}:{os.environ['PATH']}",
               PYTHONPATH=str(TEXTING / "src"))
    for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        env.pop(k, None)
    mport = cockpit.free_port()
    cfg = home / ".config/hai/tuwunel"
    cfg.mkdir(parents=True)
    (cfg / "settings.json").write_text(json.dumps({"port": mport, "owner": "panel-owner"}))

    def cli(*a: str) -> int:
        r = subprocess.run([sys.executable, "-m", "hai_texting.cli", "matrix", *a], env=env,
                           capture_output=True, text=True)
        print(f"$ matrix {' '.join(a)} -> {r.returncode}: {(r.stdout + r.stderr).strip()[:200]}")
        return r.returncode

    if cli("init"):
        return 1
    spawn([str(real_bin / "tuwunel"), "-c", str(cfg / "tuwunel.toml")], env, tmp / "tuwunel.log")
    if not wait_port(mport) or cli("owner"):
        print("FAIL: the throwaway Tuwunel did not start or create its owner")
        return 1
    base = f"http://127.0.0.1:{mport}"
    creds = home / ".config/hai/credentials"
    password = (creds / "matrix-owner-password").read_text().strip()
    token1 = (creds / "matrix-owner-token").read_text().strip()
    st, who = call(f"{base}/_matrix/client/v3/account/whoami", token=token1)
    user_id = who.get("user_id", "")

    # A second device: a second login of the same account, in its own credentials dir.
    st, login = call(f"{base}/_matrix/client/v3/login", {
        "type": "m.login.password",
        "identifier": {"type": "m.id.user", "user": "panel-owner"}, "password": password})
    creds2 = tmp / "creds2"
    creds2.mkdir()
    (creds2 / "matrix-owner-token").write_text(login["access_token"])
    (creds2 / "matrix-owner-password").write_text(password)

    # The cockpit over plain HTTP (the page needs nothing from a gateway to be served).
    SimpleHTTPRequestHandler.extensions_map.update({".mjs": "text/javascript",
                                                    ".wasm": "application/wasm"})
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

    handler = partial(Quiet, directory=str(ROOT / "cockpit"))
    site = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    site.daemon_threads = True
    threading.Thread(target=site.serve_forever, daemon=True).start()
    site_port = site.server_address[1]

    gate_token = "panel-check-token"
    tokens = tmp / "tokens"
    tokens.mkdir()
    (tokens / "cockpit").write_text(gate_token)
    (tokens / "surface").write_text("panel-check-surface")  # poll_budget wants it to start
    ports = []

    def gateway(creds_dir: Path) -> int:
        port = cockpit.free_port()
        genv = dict(env, HAI_SURFACE_PORT=str(port), HAI_TOKEN_DIR=str(tokens),
                    HAI_TOKEN_FILE=str(tmp / "none"), HAI_SURFACE_NOTIFICATIONS_ROUTE="off",
                    HAI_SURFACE_SESSION_LOG=str(tmp / f"sessions-{port}.db"),
                    HAI_SURFACE_UPSTREAM="http://127.0.0.1:9", HAI_MATRIX_URL=base,
                    HAI_MATRIX_CREDENTIALS=str(creds_dir))
        spawn([str(ROOT / ".venv/bin/hai-surface")], genv, tmp / f"gateway-{port}.log")
        ports.append(port)
        wait_port(port)
        return port

    gw1 = gateway(creds)
    gw2 = gateway(creds2)

    # -- device 1: first device, new recovery key --------------------------------
    d1 = Device(tmp, "one", site_port, gw1, gate_token)
    d1.wait_status(lambda s: "protected" in s or "failed" in s)
    shown = cockpit.until(lambda: d1.js("document.getElementById('chat-key-code').textContent"),
                          bool, 5) or ""
    check("device 1 shows a recovery key and the write-it-down warning",
          len(shown.split()) >= 6 and "write this" in (
              d1.js("document.getElementById('chat-key-msg').textContent") or "").lower(),
          (d1.status(), shown[:10]))
    recovery_key = shown
    # The window reloads the page on every close: the key copied must survive it.
    d1.cdp.call("Page.reload")
    cockpit.until(lambda: d1.js("!!document.getElementById('chat-toggle') && "
                                "document.getElementById('chat-key').hidden"), bool, 20)
    time.sleep(1)
    d1.js("document.getElementById('chat-toggle').click()")
    again = cockpit.until(lambda: d1.js("document.getElementById('chat-key-code').textContent"),
                          bool, 90) or ""
    check("a reload before confirming shows the same recovery key", again == shown,
          (shown[:10], again[:10]))
    d1.press_go()
    final = d1.wait_status(lambda s: s.startswith("Signed in") or "failed" in s or "400" in s
                           or "Error" in s)
    check("device 1 verified with key backup on",
          user_id in final and "this device verified" in final and "key backup on" in final, final)
    check("the recovery key is gone from the DOM after the button",
          not d1.js("document.getElementById('chat-key-code').textContent"))
    check("the kept recovery key is gone from storage after the button",
          not d1.js("Object.keys(localStorage).some((k) => k.includes('pending-recovery'))"))

    # -- the server's side ---------------------------------------------------------
    st, keys = call(f"{base}/_matrix/client/v3/keys/query", {"device_keys": {user_id: []}}, token1)
    have = [k for k in ("master_keys", "self_signing_keys", "user_signing_keys")
            if keys.get(k, {}).get(user_id)]
    check("server holds the three cross-signing keys", len(have) == 3, (st, have))
    # What the server asks before replacing the keys (the plan's "to verify"): printed, not graded.
    st, uia = call(f"{base}/_matrix/client/v3/keys/device_signing/upload",
                   {"master_key": keys["master_keys"][user_id]}, token1)
    print(f"INFO: a second device_signing upload without auth -> {st} "
          f"flows={uia.get('flows')} errcode={uia.get('errcode')}")
    st, backup = call(f"{base}/_matrix/client/v3/room_keys/version", token=token1)
    check("server holds a key backup version", st == 200 and bool(backup.get("version")),
          (st, backup))
    st, acct = call(f"{base}/_matrix/client/v3/user/{user_id}/account_data/m.cross_signing.master",
                    token=token1)
    check("cross-signing keys are in secret storage", st == 200 and "encrypted" in acct, (st, acct))

    # -- device 2: a new browser, the recovery key ----------------------------------
    d2 = Device(tmp, "two", site_port, gw2, gate_token)
    d2.wait_status(lambda s: "not verified" in s or "failed" in s)
    check("device 2 asks for the recovery key", d2.visible("chat-key-input"), d2.status())
    d2.press_go(wrong_recovery_key())
    wrong = d2.wait_status(lambda s: "recovery key" in s.lower(), 30)
    check("a wrong recovery key is refused and can be retried",
          "recovery key" in wrong.lower() and d2.visible("chat-key-input"), wrong)
    d2.press_go(recovery_key)
    final2 = d2.wait_status(lambda s: s.startswith("Signed in") or "failed" in s)
    check("device 2 verified with key backup on after the recovery key",
          "this device verified" in final2 and "key backup on" in final2, final2)
    st, mine = call(f"{base}/_matrix/client/v3/keys/query", {"device_keys": {user_id: []}}, token1)
    check("both devices are on the account", len(mine.get("device_keys", {}).get(user_id, {})) >= 2,
          sorted(mine.get("device_keys", {}).get(user_id, {})))
    for d in (d1, d2):
        check("no console error on the page", not d.cdp.errors, d.cdp.errors[:2])

    print("PASS" if not FAILED else f"FAIL: {', '.join(FAILED)}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

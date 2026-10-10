#!/usr/bin/env python3
"""Hand-run check of "Connect a network" in the Messages dialog (docs/MESSAGING.md B3).

Not part of the gate. Needs docker, network (GitHub: the pinned WhatsApp bridge and Cinny)
and a Chrome that cockpit/selftest.py finds. Run unsandboxed:

    hai-surface/.venv/bin/python hai-surface/integration/bridges_connect.py

Everything is throwaway; containers are named `haichat-probe-connect-*`, so no other
container is touched, and a bridge started here is killed by the PID it wrote down:
  1. one Tuwunel on the host network (as hai-texting's bridges probe), an owner account;
  2. the real gateway with `HAI_BRIDGES_CLI` pointing at this script's `--cli` mode, which
     is `hai-texting matrix bridges` with systemctl faked: "enable" starts the bridge as a
     host process instead of a user unit;
  3. Cinny installed into a temporary directory and served beside the cockpit;
  4. headless Chrome, fresh profile: Messages, Connect a network, list, high-risk gate,
     WhatsApp: Install, close and reopen the dialog, Open. Nothing is paired with a phone.
"""

# ruff: noqa: E501
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXTING = ROOT.parent / "hai-texting"
PORT = 38873
SERVER = "connect.test"
PREFIX = "haichat-probe-connect"


def cli() -> int:
    """`hai-texting matrix bridges <args>` with the unit manager replaced by a host process."""
    sys.path.insert(0, str(TEXTING / "src"))
    import dataclasses

    from hai_texting import bridge_run as br
    from hai_texting import bridges
    from hai_texting.matrix import MatrixError

    # A box that runs its own bridges holds the catalogue's ports: shift them by 20000.
    real = bridges.catalogue
    bridges.catalogue = lambda: {k: dataclasses.replace(b, port=b.port and b.port + 20000)
                                 for k, b in real().items()}
    home = Path.home()

    def systemctl(*args):
        net = args[-1].split("@")[1].split(".")[0]
        if args[0] == "enable":
            pidfile = home / f"bridge-{net}.pid"
            if not pidfile.is_file():
                d = br.bridge_dir(net)
                p = subprocess.Popen([str(d / f"mautrix-{net}"), "-c", "config.yaml"], cwd=d,
                                     stdout=open(home / f"{net}.log", "wb"),
                                     stderr=subprocess.STDOUT, start_new_session=True)
                pidfile.write_text(str(p.pid))
        return subprocess.CompletedProcess(args, 0, "active\n", "")

    try:
        args = sys.argv[2:]
        if args[:1] == ["enable"]:
            time.sleep(25)  # long enough that the dialog can close and reopen mid-install
        if args[:1] == ["enable"]:
            picked = {a[2:]: v == "true" for a, v in zip(args[1:-1:2], args[2:-1:2], strict=False)}
            print(br.enable(args[-1], systemctl=systemctl, choices=picked or None))
        else:
            print(br.main(args))
        return 0
    except MatrixError as exc:
        print(exc, file=sys.stderr)
        return 1


if len(sys.argv) > 1 and sys.argv[1] == "--cli":
    sys.exit(cli())

sys.path.insert(0, str(ROOT / "integration"))
import cinny_panel as cp  # noqa: E402 - Browser, serve, install_cinny, spawn: the same harness
from cinny_panel import check, cockpit  # noqa: E402

probe = cp.probe
SHOTS = Path(tempfile.gettempdir())


def wait_for(pred, timeout: float, step: float = 0.5):
    return cockpit.until(pred, bool, timeout)


def run(tmp: Path) -> int:
    sys.path.insert(0, str(TEXTING / "src"))
    from hai_texting import matrix

    home, real_home = tmp / "boxhome", os.environ["HOME"]
    os.environ["HOME"] = str(home)  # hai_texting reads Path.home(); restored once the owner exists
    for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        os.environ.pop(k, None)
    cfg = matrix.config_dir()
    cfg.mkdir(parents=True)
    (cfg / "server_name").write_text(SERVER + "\n")
    (cfg / "settings.json").write_text(json.dumps({"port": PORT, "owner": "owner"}))
    (matrix.data_dir() / "db").mkdir(parents=True)
    (cfg / "tuwunel.toml").write_text(matrix.render_config(SERVER, PORT, []))
    teardown()
    probe.docker("run", "-d", "--name", f"{PREFIX}-tuwunel", "--network", "host", "--user",
                 f"{os.getuid()}:{os.getgid()}", "-v", f"{home}:{home}",
                 "-e", f"TUWUNEL_CONFIG={cfg / 'tuwunel.toml'}", probe.TUWUNEL)
    server = f"http://127.0.0.1:{PORT}"
    if not cp.wait_port(PORT, 60):
        print(probe.docker("logs", f"{PREFIX}-tuwunel", check=False).stderr[-300:])
        return 1
    print(matrix.create_owner(30))
    owner = f"@owner:{SERVER}"
    creds = matrix.creds_dir()
    token = (creds / "matrix-owner-token").read_text().strip()
    gw_home = os.environ["HOME"]
    os.environ["HOME"] = real_home  # the browser looks for its binary under the real one

    def api(method, path, data=None):
        return probe.http(f"{server}/_matrix/client/v3{path}", method, data, bearer=token)

    tokens = tmp / "tokens"
    tokens.mkdir()
    gate = "connect-check-token"
    (tokens / "cockpit").write_text(gate)
    (tokens / "surface").write_text("connect-check-surface")
    gw = cockpit.free_port()
    env = dict(os.environ, HOME=gw_home, HAI_SURFACE_PORT=str(gw), HAI_TOKEN_DIR=str(tokens),
               HAI_TOKEN_FILE=str(tmp / "none"), HAI_SURFACE_NOTIFICATIONS_ROUTE="off",
               HAI_SURFACE_SESSION_LOG=str(tmp / "sessions.db"),
               HAI_SURFACE_UPSTREAM="http://127.0.0.1:9", HAI_MATRIX_URL=server,
               HAI_MATRIX_CREDENTIALS=str(creds), HAI_MATRIX_POLL_S="2",
               HAI_BRIDGES_CLI=f"{TEXTING / '.venv/bin/python'} {Path(__file__).resolve()} --cli")
    cp.spawn([str(ROOT / ".venv/bin/hai-surface")], env, tmp / "gateway.log")
    cp.wait_port(gw)

    cinny_port = cp.serve(cp.install_cinny(tmp, server), tmp, "cinny-server")
    site_port = cp.serve(ROOT / "cockpit", tmp, "cockpit-server")
    b = cp.Browser(tmp, f"http://127.0.0.1:{site_port}/index.html?gw=ws://127.0.0.1:{gw}"
                   f"&token={gate}&mode=cockpit&cinny=http://127.0.0.1:{cinny_port}")
    b.js("document.getElementById('chat-toggle').click()")
    def devices():
        return [d.get("display_name") or "" for d in api("GET", "/devices")[1].get("devices", [])]

    signed = cockpit.until(devices, lambda n: any("Cinny" in x for x in n), 90)
    check("Cinny is signed in through the gateway", any("Cinny" in x for x in signed), signed)

    b.js("document.getElementById('chat-connect').click()")
    rows = cockpit.until(lambda: b.js(
        "Object.fromEntries([...document.querySelectorAll('#connect .connect-row')]"
        ".map(r => [r.dataset.net,"
        " [r.disabled, r.querySelector('.risk').textContent, r.textContent]]))"),
        lambda v: bool(v), 30)
    check("the list renders every catalogue entry with a risk badge",
          len(rows or {}) >= 12 and all(v[1] for v in rows.values()), rows)
    check("iMessage is disabled and says why",
          rows["imessage"][0] and "Mac" in rows["imessage"][2], rows.get("imessage"))
    high = [k for k, v in rows.items() if v[1] == "High risk" and not v[0]]
    check("high-risk entries exist and are shown as High risk", bool(high), rows)
    time.sleep(1)
    (SHOTS / "haichat-connect-list.png").write_bytes(__import__("base64").b64decode(
        b.cdp.call("Page.captureScreenshot", format="png")["data"]))

    b.js(f"document.querySelector('#connect [data-net={high[0]}]').click()")
    state = b.js("(() => { const g = document.querySelector('.connect-go'),"
                 " a = document.getElementById('connect-ack'),"
                 " l = document.querySelector('#connect a');"
                 " const before = g.disabled; a.click(); const ticked = g.disabled; a.click();"
                 " return [before, ticked, g.disabled, l.target, l.rel]; })()")
    check("a high-risk Install is disabled until the box is ticked, and off again when unticked",
          state == [True, False, True, "_blank", "noopener"], state)
    notes = b.js("document.querySelector('#connect').textContent")
    check("the warning view says to link only your own account, and what a stranger's QR is",
          all(t in notes for t in ("Link only your own account.", "Never scan a QR code",
                                   "illegal interception", "remove any device you do not recognise")),
          notes)
    (SHOTS / "haichat-connect-warning.png").write_bytes(__import__("base64").b64decode(
        b.cdp.call("Page.captureScreenshot", format="png")["data"]))

    def shot(name):
        (SHOTS / name).write_bytes(__import__("base64").b64decode(
            b.cdp.call("Page.captureScreenshot", format="png")["data"]))

    def act(net):
        return b.js(f"document.querySelector('#connect [data-net={net}]')"
                    f"?.closest('li')?.querySelector('.connect-act')?.textContent")

    def install(net):
        """Back to the list, the row's Install, its warning, then the warning's Install."""
        b.js("document.querySelector('.connect-back')?.click()")
        cockpit.until(lambda: act(net), bool, 10)
        b.js(f"document.querySelector('#connect [data-net={net}]').closest('li')"
             ".querySelector('.connect-act').click()")
        cockpit.until(lambda: b.js("!!document.querySelector('.connect-go')"), bool, 10)
        if net == "whatsapp":
            box = b.js("!!document.querySelector('input[data-choice=auto-request-media]')")
            check("WhatsApp's install view offers the media choice, unticked", box and not b.js(
                "document.querySelector('input[data-choice]').checked"), box)
            b.js("document.querySelector('input[data-choice]').click()")
        b.js("document.querySelector('.connect-go').click()")

    install("signal")
    got = cockpit.until(lambda: act("signal"), lambda t: t == "Open", 240)
    check("Install runs in the background and the row turns into Open", got == "Open", got)
    install("whatsapp")
    busy = cockpit.until(lambda: act("whatsapp"), lambda t: t == "Installing…", 20)
    check("the list shows WhatsApp installing", busy == "Installing…", busy)
    time.sleep(1)
    shot("haichat-connect-installing.png")  # one row installing, one connected

    # The dialog closes mid-install: the job belongs to the gateway, not to the dialog.
    b.js("document.getElementById('chat').close()")
    check("the dialog is closed", b.js("!document.getElementById('chat').open"))
    b.js("document.getElementById('chat-toggle').click()")
    seen = cockpit.until(lambda: act("whatsapp"), lambda t: t == "Installing…", 20)
    check("reopened, the row still says Installing", seen == "Installing…", seen)
    got = cockpit.until(lambda: act("whatsapp"), lambda t: t == "Open", 240)
    check("the install finished without the dialog and the row says Open", got == "Open", got)
    b.js("document.querySelector('#connect [data-net=whatsapp]').closest('li')"
         ".querySelector('.connect-act').click()")
    gate_text = cockpit.until(lambda: b.js("document.querySelector('#connect .connect-go')?.textContent"),
                              bool, 10)
    room_before = b.js("document.getElementById('chat-frame').getAttribute('src')")
    check("the first Open shows the safety notes first and has sent no login yet",
          gate_text == "I understand, show the QR code"
          and "Link only your own account." in b.js("document.getElementById('connect').textContent")
          and "/direct/" not in (room_before or ""), gate_text)
    shot("haichat-connect-before-qr.png")
    b.js("document.querySelector('#connect .connect-go').click()")
    src = cockpit.until(lambda: b.js("document.getElementById('chat-frame').getAttribute('src')"),
                        lambda v: bool(v) and "/direct/" in v, 60)
    status = b.js("document.querySelector('.connect-status')?.textContent")
    check("Open points Cinny at the bot DM",
          bool(src) and "/direct/" in src, f"src={src!r} status={status!r}")
    if not src:
        return 1
    room = urllib.parse.unquote(src.split("/direct/")[1].strip("/"))
    bot = f"@whatsappbot:{SERVER}"
    cfgtext = (home / ".local/share/hai-texting/bridges/whatsapp/config.yaml").read_text()
    check("the ticked choice reached the bridge's config", "auto_request_media: true" in cfgtext)
    check("the bridge is registered and its process was started by the faked unit",
          (home / "bridge-whatsapp.pid").is_file())

    # The bot swaps its QR for a new one and redacts it after about two minutes: look now.
    # (Headless Cinny keeps the timeline above the newest event: press its own "Jump to Latest".)
    shown = cockpit.until(lambda: b.frame_js(
        "(() => { [...document.querySelectorAll('button')].filter(x => x.textContent.includes("
        "'Jump to Latest')).forEach(x => x.click());"
        " return [...document.querySelectorAll('img')].filter(i => i.naturalWidth > 50).length;"
        " })()"),
        bool, 60)
    time.sleep(1)
    (SHOTS / "haichat-connect-qr.png").write_bytes(__import__("base64").b64decode(
        b.cdp.call("Page.captureScreenshot", format="png")["data"]))
    check("Cinny's timeline shows the image", bool(shown), b.frame_js(
        "[...document.querySelectorAll('img')].map(i => [i.src.slice(0, 40), i.naturalWidth])"))

    def qr():
        s, j = api("GET", f"/rooms/{urllib.parse.quote(room, safe='')}/messages?dir=b&limit=30")
        return any(e.get("sender") == bot and e["content"].get("msgtype") == "m.image"
                   for e in j.get("chunk", []) if e.get("type") == "m.room.message")
    check("the bot's m.image (the QR) is in that room on the server", bool(wait_for(qr, 30)))

    b.js("document.getElementById('chat-connect').click()")
    again = cockpit.until(lambda: b.js(
        "document.querySelector('#connect [data-net=whatsapp]')?.textContent"),
        lambda t: bool(t) and "Connected" in t, 20)
    check("the list now shows WhatsApp as Connected, and Sign in again for later", bool(again)
          and b.js("!!document.querySelector('#connect [data-net=whatsapp]')"
                   ".closest('li').querySelector('.connect-act:nth-of-type(3)')"),
          b.js("document.getElementById('connect').textContent"))
    b.js("document.querySelector('#connect [data-net=whatsapp]').closest('li')"
         ".querySelector('[data-focus=\"whatsapp:again\"]').click()")
    relink = b.js("document.getElementById('connect').textContent")
    check("Sign in again warns that re-linking repeatedly can get an account flagged, before sending",
          "flagged" in relink and "logged out" in relink and "Link only your own account." in relink,
          relink)
    shot("haichat-connect-relink.png")
    # Cinny's own notification sound is refused by headless Chrome's autoplay policy.
    # Both are raised inside Cinny's frame by Cinny itself: it plays a sound headless Chrome
    # refuses, and asks Tuwunel for a preview of the QR's wa.me text, which Tuwunel refuses.
    own = [e for e in b.cdp.errors if f":{cinny_port}/assets/" not in e]
    print(f"ignored, Cinny's own: {len(b.cdp.errors) - len(own)} of {len(b.cdp.errors)} errors")
    check("no uncaught exception on the cockpit page", not own, own[:2])
    print(f"owner {owner}; screenshots in {SHOTS}/haichat-connect-*.png")
    print("PASS" if not cp.FAILED else f"FAIL: {', '.join(cp.FAILED)}")
    return 1 if cp.FAILED else 0


def teardown() -> None:
    names = probe.docker("ps", "-a", "--filter", f"name={PREFIX}-", "--format", "{{.Names}}",
                         check=False).stdout.split()
    for n in names:
        if n.startswith(PREFIX + "-"):  # never touch anything else
            probe.docker("rm", "-f", "-v", n, check=False)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix=f"{PREFIX}-"))
    try:
        return run(tmp)
    finally:
        if cp.FAILED:
            for log in sorted(tmp.glob("gateway*.log")) + sorted((tmp / "boxhome").glob("*.log")):
                tail = log.read_text(errors="replace").splitlines()[-15:]
                print(f"--- {log.name} (tail)\n" + "\n".join(tail))
        for pidfile in (tmp / "boxhome").glob("bridge-*.pid"):
            try:
                os.kill(int(pidfile.read_text()), signal.SIGTERM)
            except (OSError, ValueError):
                pass
        for p in cp.PROCS:
            p.send_signal(signal.SIGTERM)
        for p in cp.PROCS:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        teardown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

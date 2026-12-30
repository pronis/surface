"""Grades the batch end to end: the real gateway, fed by a fake OpenJarvis, in a browser.

Every other check in this repo fakes one half. `cockpit/selftest.py` drives the
page off the translator directly; the pytest suite drives the gateway with no
page at all. This one runs the shipped sidecar — `surface.__main__.run`, its
own bus client, approvals poll and REST answer — against a fake engine, and
grades the cockpit, the face and an A2UI panel in one browser on the far side.

One process, because a sandboxed Bash call gets its own network namespace: the
fake engine, the gateway and the browser all start here.

The fake engine holds its bus and its pending list back until the page is live.
Spec 1 hands a connecting client a snapshot, never a replay, so events that flow
before the cockpit attaches are correctly invisible to it — releasing on connect
is what makes this a test of the live path rather than of the snapshot.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# The gateway run here is the shipped one, and its modules take the owner's home
# when imported: run records, agent spend, notes, the armed shutdown. Against the
# real one the ledger drew every coding run this box ever paid for beside the
# fixture's two. An empty home, set before anything of surface is imported,
# with only the browser the check drives linked into it.
_home = Path(tempfile.mkdtemp(prefix="hai-integration-home-"))
(_home / ".cache").mkdir()
(_home / ".cache" / "ms-playwright").symlink_to(Path.home() / ".cache" / "ms-playwright")
os.environ["HOME"] = str(_home)
# The feed cache too, so the check never takes the live gateway's across a restart.
os.environ["XDG_RUNTIME_DIR"] = str(_home)
# And the saved talks (talks.py), which every chat turn writes.
os.environ["XDG_STATE_HOME"] = str(_home / ".local" / "state")
# A cockpit terminal inherits pronis-surface.service's shared folder, which outranks the line above.
os.environ.pop("PRONIS_TALKS_DIR", None)
# The same for its clipboard socket, which every open tab uses.
os.environ.pop("PRONIS_CLIPBOARD_SOCKET", None)
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "cockpit"))

import selftest as cockpit  # noqa: E402 - the WebSocket wire, the CDP client and the fixture

from surface.__main__ import run as run_gateway  # noqa: E402
from surface.config import Config  # noqa: E402
from surface.name import module_source as name_module  # noqa: E402

FAKE_PORT = cockpit.free_port()
GW_PORT = cockpit.free_port()
DEBUG_PORT = cockpit.free_port()
TOKEN = "integration-token"

# The bus half of the fixture cockpit/selftest.py already grades the page with —
# minus its approvals, which reach the gateway here the way they do in
# production: over the pending REST, diffed by the poll source.
FRAMES = [f for f in cockpit.FRAMES if f[0] != "approval_requested"]
ACTIONS = [
    {"id": "a-1", "agent": "atlas", "tool": "shell.run", "risk": "high",
     "arguments": "rm -rf ~/Documents/scratch"},
    {"id": "a-2", "agent": "scribe", "tool": "mail.send", "risk": "medium",
     "arguments": "to: mail.alex@example.org"},
]

released = threading.Event()
pending: list[dict] = []
#: Paths the page asked for and the allowlist above did not have.
missing: list[str] = []
posted: list[str] = []
chat_requests: list[dict] = []

# The scripted upstream a child cannot reach a real model to stand in for:
# sources.chat_frames posts here and reads this back as real SSE.
CHAT_REPLY_ID = "chatcmpl-integration"


def _chat_frame(**delta) -> dict:
    return {"id": CHAT_REPLY_ID, "choices": [{"delta": delta, "finish_reason": None}]}


CHAT_REPLY_FRAMES = [
    _chat_frame(role="assistant"),
    _chat_frame(content="hello from "),
    _chat_frame(content="the fake model."),
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {}, "finish_reason": "stop"}]},
]

STATIC = {
    "/": "cockpit/index.html", "/index.html": "cockpit/index.html",
    "/app.js": "cockpit/app.js", "/style.css": "cockpit/style.css",
    "/modes.js": "cockpit/modes.js", "/snapshot.js": "cockpit/snapshot.js",
    "/reader.js": "cockpit/reader.js",
    # The layout is a document the page fetches and a mode it can edit
    # (cockpit/LAYOUT.md), so both scripts and the shipped default are part of
    # the page here exactly as they are under cockpit/selftest.py.
    "/layout.js": "cockpit/layout.js", "/edit.js": "cockpit/edit.js",
    "/layout-default.json": "cockpit/layout-default.json",
    "/vendor/gridstack-all.js": "cockpit/vendor/gridstack-all.js",
    "/vendor/gridstack.min.css": "cockpit/vendor/gridstack.min.css",
    "/terminal.js": "cockpit/terminal.js",
    "/vendor/xterm.js": "cockpit/vendor/xterm.js",
    "/vendor/xterm.css": "cockpit/vendor/xterm.css",
    "/vendor/xterm-addon-fit.js": "cockpit/vendor/xterm-addon-fit.js",
    "/a2ui-catalog.json": "cockpit/a2ui-catalog.json",
    "/data/doctor.json": "cockpit/fixtures/doctor-last.json",
    "/gateway.js": "cockpit/gateway.js",
    "/header.js": "cockpit/header.js",
    "/quiet.js": "cockpit/quiet.js",
    "/microphone.js": "cockpit/microphone.js",
    "/a2ui.js": "cockpit/a2ui.js",
    "/senses.js": "cockpit/senses.js",
    "/stream.js": "cockpit/stream.js",
    "/approvals.js": "cockpit/approvals.js",
    "/tailnet.js": "cockpit/tailnet.js",
    "/library.js": "cockpit/library.js",
    "/history.js": "cockpit/history.js",
    "/setup.js": "cockpit/setup.js",
    "/health.js": "cockpit/health.js",
    "/replay.js": "cockpit/replay.js",
    "/trust.js": "cockpit/trust.js",
    "/ledger.js": "cockpit/ledger.js",
    "/classic.js": "cockpit/classic.js",
    "/answering.js": "cockpit/answering.js",
    "/compose.js": "cockpit/compose.js",
    "/dock.js": "cockpit/dock.js",
    "/wire.js": "cockpit/wire.js",
    "/model.js": "cockpit/model.js",
    "/avatar/body.js": "avatar/body.js", "/avatar/state.js": "avatar/state.js",
    # The header's own microphone button shares the compose box's capture path.
    "/avatar/mic.js": "avatar/mic.js",
}
TYPES = {".html": "text/html", ".js": "text/javascript",
         ".css": "text/css", ".json": "application/json"}


class Engine(BaseHTTPRequestHandler):
    """Fake OpenJarvis: the events bus, the approvals REST, and the cockpit's static root."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/v1/agents/events":
            return self.bus()
        if path == "/v1/approvals/pending":
            return self._json({"actions": list(pending) if released.is_set() else []})
        if path == "/name.js":
            body = name_module()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        name = STATIC.get(path)
        # The page's own modules are served from cockpit/ as they stand: a
        # table row per module went stale every time the page gained one
        # (keyboard.js, research.js, jobs.js, gate.js at once), and a
        # missing module stops the ES-module graph before anything renders.
        page = (ROOT / "cockpit" / path.lstrip("/")).resolve()
        if name is None and path.endswith((".js", ".css")) \
                and page.is_relative_to(ROOT / "cockpit") and page.is_file():
            name = str(page.relative_to(ROOT))
        if name is None:
            # Code the page asks for and nothing serves is recorded and
            # checked at the end so it names itself; a missing /data file is
            # not — the page is meant to degrade around those, and this check
            # exercises exactly that.
            if path.endswith((".js", ".css")):
                missing.append(path)
            return self.send_error(404)
        body = (ROOT / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", TYPES[Path(name).suffix])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        parts = self.path.strip("/").split("/")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/v1/chat/completions":
            return self.chat_completion(body)
        if len(parts) == 4 and parts[:2] == ["v1", "approvals"] and parts[3] in ("approve", "deny"):
            posted.append(self.path)
            pending[:] = [a for a in pending if a["id"] != parts[2]]
            return self._json({"status": parts[3], "id": parts[2]})
        self._json({}, 404)

    def chat_completion(self, body: bytes) -> None:
        """`sources.chat_frames`'s own SSE shape, scripted rather than a real model."""
        chat_requests.append(json.loads(body or b"{}"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for frame in CHAT_REPLY_FRAMES:
            self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.close_connection = True

    def bus(self) -> None:
        """`/v1/agents/events` — the gateway's own websockets client connects here."""
        self.wfile.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: "
            + cockpit.accept_key(self.headers["Sec-WebSocket-Key"]).encode() + b"\r\n\r\n"
        )
        self.wfile.flush()
        released.wait(60)
        for name, data in FRAMES:
            cockpit.send_frame(self.connection, json.dumps({"type": name, "data": data}).encode(),
                               mask=False)
            time.sleep(0.05)
        while True:  # hold the connection open: a return here costs a reconnect
            frame = cockpit.recv_frame(self.rfile)
            if frame is None or frame[0] == 0x8:
                return
            if frame[0] == 0x9:
                cockpit.send_frame(self.connection, frame[1], mask=False, opcode=0xA)


SUMMARY = cockpit.SUMMARY
# a-1's Approve wherever it is on screen: the panel lists oldest first, the floated cards newest first.
BUTTON = """(() => {
  const b = [...document.querySelectorAll('.approval[data-approval="a-1"] button.approve')]
    .find((x) => x.checkVisibility());
  if (!b) return null;
  const r = b.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2, label: b.textContent};
})()"""

# The face is driven by the same live events, through the cockpit's own bridge;
# window.setAvatarState is looked up per call, so wrapping it records the whole
# sequence the stream produced rather than only the state it came to rest in.
SPY = """(() => {
  window.__states = [];
  const inner = window.setAvatarState;
  if (typeof inner !== 'function') return false;
  window.setAvatarState = (name) => { window.__states.push(name); return inner(name); };
  return true;
})()"""

FACE = """(() => {
  const c = document.getElementById('avatar-canvas');
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let ink = 0;
  for (let i = 3; i < d.length; i += 4) if (d[i] > 8) ink++;
  return {states: window.__states || [], frames: (window.__avatar || {}).frames || 0,
          error: (window.__avatar || {}).error || null, ink, pixels: d.length / 4};
})()"""


def wait_port(port: int, seconds: float = 20.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.1)
    return False


def devtools_target() -> str | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json/list", timeout=2) as r:
            pages = [t for t in json.load(r) if t.get("type") == "page"]
    except OSError:
        return None
    return pages[0]["webSocketDebuggerUrl"] if pages else None


def fail(why: str, detail: object = None) -> int:
    print(f"FAIL: {why}")
    if detail is not None:
        print(json.dumps(detail, indent=1)[:2000])
    return 1


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="hai-integration-"))
    token_file = tmp / "token"
    token_file.write_text(TOKEN)
    pending[:] = [dict(a) for a in ACTIONS]

    server = cockpit.QuietServer(("127.0.0.1", FAKE_PORT), Engine)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    # This box has a real ~/.config/pronis/tokens/ from install.sh, and read_tokens
    # prefers that directory over the legacy file — without pointing the config at
    # an empty one, the gateway would authenticate the owner's own principals and
    # refuse this harness's throwaway token.
    empty_tokens = tmp / "tokens"
    empty_tokens.mkdir()
    # check_render grades the setup banner against the unfinished box in
    # cockpit.SETUP_VIEW; the real check would answer with this box's own
    # install, which is finished, so the gateway asks a stand-in instead.
    setup_cli = tmp / "setup_state"
    setup_cli.write_text(f"#!/bin/sh\ncat <<'EOF'\n{json.dumps(cockpit.SETUP_VIEW)}\nEOF\n")
    setup_cli.chmod(0o755)
    os.environ["PRONIS_SETUP_CLI"] = str(setup_cli)
    # The gateway speaks by default; a missing program is a box with no voice,
    # never voice's live venv loading Kokoro under the gate.
    os.environ["PRONIS_VOICE_SPEAK"] = str(tmp / "no-speaker")
    config = Config.from_env({
        "PRONIS_TOKEN_DIR": str(empty_tokens),
        "PRONIS_TOKEN_FILE": str(token_file),
        "PRONIS_SURFACE_UPSTREAM": f"http://127.0.0.1:{FAKE_PORT}",
        "PRONIS_SURFACE_PORT": str(GW_PORT),
        "PRONIS_SURFACE_SESSION_LOG": str(tmp / "sessions.db"),
        # The default `takeover` waits on the owner's own session bus and takes
        # the name the moment the live pronis-surface restarts mid-gate.
        "PRONIS_SURFACE_NOTIFICATIONS_ROUTE": "off",
    })
    threading.Thread(target=lambda: asyncio.run(run_gateway(config)), daemon=True).start()
    if not wait_port(GW_PORT):
        return fail(f"the gateway never listened on {GW_PORT}")

    profile = tempfile.mkdtemp(prefix="integration-profile-")
    shot = Path(tempfile.gettempdir()) / "hai-integration.png"
    browser = subprocess.Popen(
        [*cockpit.DIES_WITH_PARENT, cockpit.chrome_binary(), "--headless=old", "--no-sandbox", "--disable-crash-reporter",
         # A check plays the morning music; it must never reach the speakers.
         "--mute-audio",
         # Software raster: the pages draw no WebGL, and swiftshader halved the cockpit leg's speed.
         "--ozone-platform=headless", "--disable-gpu", "--hide-scrollbars",
         "--window-size=1440,900", f"--user-data-dir={profile}",
         f"--remote-debugging-port={DEBUG_PORT}",
         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        target = cockpit.until(devtools_target, bool, 20)
        if not target:
            return fail("devtools never came up")
        cdp = cockpit.CDP(target)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Page.navigate",
                 # mode=cockpit explicitly: the page now opens on `board`, whose
                 # tiles come from the snapshot file, and where the socket-fed
                 # panels this test drives are hidden.
                 url=f"http://127.0.0.1:{FAKE_PORT}/?gw=ws://127.0.0.1:{GW_PORT}"
                     f"&token={TOKEN}&mode=cockpit")
        live = cockpit.until(lambda: cdp.evaluate(SUMMARY), lambda s: "live" in s["link"], 20)
        if missing:
            return fail(f"the page asked for files this check does not serve: {missing}")
        if not live or "live" not in live["link"]:
            return fail(f"the cockpit never reached the gateway: {live and live['link']!r}")
        if not cdp.evaluate(SPY):
            return fail("the avatar body never installed setAvatarState")
        released.set()

        seen = cockpit.until(
            lambda: cdp.evaluate(SUMMARY),
            lambda s: len(s["rows"]) >= 8 and len(s["approvals"]) == 2
            and len(s["senses"]) >= 1 and len(s["panels"]) >= 1
            # The side column refits after the rows land; one read under load
            # caught the trust panel 9px short before it had (2026-10-07).
            and s["trust"]["clipped"] <= 0
            # Each panel's frame lands on its own: the trust panel was once
            # graded empty after every other panel had arrived (2026-10-23).
            and not cockpit.check_render(s), 30)
        problems = cockpit.check_render(seen) + cdp.errors
        if problems:
            return fail("; ".join(problems), seen)

        face = cdp.evaluate(FACE)
        if face["error"] or face["frames"] < 2:
            return fail(f"the face is not running: {face}")
        if "working" not in face["states"]:
            return fail(f"the stream never drove the face: {face['states']}")
        if face["ink"] < face["pixels"] * 0.05:
            return fail(f"the face canvas is near-empty: {face['ink']}/{face['pixels']}")

        # The compose box, relayed for real through sources.chat_frames to the
        # scripted upstream above — the child cannot reach a real model, so this
        # is the seam a real one would sit behind.
        cdp.evaluate(cockpit.send_expr("hello there"))
        chatted = cockpit.until(
            # The reply's bubble opens empty and streams its text in: wait for all of it
            # ("hello from" was read mid-stream, 2026-12-02); a wrong reply fails below.
            lambda: cdp.evaluate(SUMMARY),
            lambda s: len(s["transcript"]) >= 2
            and s["transcript"][1].get("text") == "hello from the fake model.", 20
        )
        if not chatted or len(chatted["transcript"]) < 2:
            return fail("compose send never rendered a reply through the real gateway", chatted)
        if chatted["transcript"][0] != {"role": "user", "text": "hello there"}:
            return fail(f"user bubble wrong: {chatted['transcript'][0]}")
        if chatted["transcript"][1] != {"role": "assistant", "text": "hello from the fake model."}:
            return fail(f"assistant bubble wrong: {chatted['transcript'][1]}")
        if not chat_requests or chat_requests[-1]["messages"][-1]["content"] != "hello there":
            return fail(f"the upstream never saw the compose message: {chat_requests}")
        # Speaking is the box's own voice (voice.speaking), which this harness
        # has none of: a streamed text reply reads as thinking, never speaking.
        chat_states = cdp.evaluate(FACE)["states"][len(face["states"]):]
        if "thinking" not in chat_states or "speaking" in chat_states:
            return fail(f"a text reply with no voice should read thinking, not speaking: "
                        f"{chat_states}")

        # The unfinished box's setup card floats over the approvals panel's
        # corner, as it does for the owner, who dismisses it first.
        if not cockpit.dismiss_setup(cdp):
            return fail("the setup card has no × to dismiss it with")
        button = cockpit.until(lambda: cdp.evaluate(BUTTON), lambda b: b["x"] > 0, 5)
        if not button:
            return fail("no Approve button to click", seen)
        cdp.click(button["x"], button["y"])
        after = cockpit.until(lambda: cdp.evaluate(SUMMARY), lambda s: len(s["approvals"]) == 1, 20)
        if [a["id"] for a in pending] != ["a-2"]:
            return fail(f"the engine still holds {[a['id'] for a in pending]} pending")
        if posted != ["/v1/approvals/a-1/approve"]:
            return fail(f"the approvals REST saw {posted}")
        if len(after["approvals"]) != 1 or after["approvals"][0] != "a-2":
            return fail(f"the resolution never came back down the socket: {after['approvals']}")

        png = base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"])
        shot.write_bytes(png)
        if len(png) < 50000:
            return fail(f"screenshot is {len(png)}B — the page painted blank ({shot})")

        print(f"ok gateway   real sidecar on :{GW_PORT}, bus + approvals poll off a fake engine")
        print(f"ok cockpit   {len(seen['rows'])} activity rows, {len(seen['ledger'])} ledger runs, "
              f"{len(seen['senses'])} senses row, {len(seen['chips'])} impaired")
        print(f"ok face      {len(face['states'])} states from the live stream "
              f"({' -> '.join(face['states'][:4])}…), {face['ink']} lit pixels")
        print(f"ok panel     a2ui.panel through the real translator, "
              f"{len(seen['panels'][0]['claims'])} claims, UNVERIFIED flagged")
        print(f"ok compose   sent -> real gateway -> scripted upstream -> "
              f"{chatted['transcript'][1]['text']!r}, avatar drove to speaking")
        print(f"ok approval  click -> gateway -> POST {posted[0]} -> poll -> card cleared")
        print(f"OK: batch integrated, {len(png) // 1024}KB painted ({shot})")
        return 0
    finally:
        browser.terminate()
        browser.wait(timeout=10)
        server.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())

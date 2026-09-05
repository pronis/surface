"""Grades the cockpit page: a real browser, a real click, seven surfaces asserted.

The gate runs this before `uv sync`, so nothing here may import a dependency —
the transport is a stdlib WebSocket server, and the events it serves are the
real `Translator` + `SurfaceState` (both stdlib) fed the fake bus frames the
pytest suite uses. What is faked is OpenJarvis (and, for the senses panel,
Spec 2's ingest contract shape — never senses/'s own code; likewise the a2ui
panel below stands in for R3's research operator, which has not landed),
never the surface's own code.

Drive-by-CDP rather than `--dump-dom`: the page's six surfaces only exist after
a socket round-trip, and `--virtual-time-budget` fast-forwards timers past it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from hai_surface.state import SurfaceState  # noqa: E402
from hai_surface.translate import Translator  # noqa: E402

PORT = 38700
DEBUG_PORT = 39222
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
LONG_RESULT = "the crawler returned " + "x" * 900

# The fake event source: one finished run with a price, one that errors, a tool
# call whose result the surface truncates, a degraded part, two approvals.
FRAMES = [
    ("agent_turn_start", {"agent": "atlas", "agent_name": "atlas", "run_id": "run-alpha"}),
    ("workflow_node_start", {"agent": "atlas", "node": "plan"}),
    ("tool_call_start", {"agent": "atlas", "tool": "web.search",
                         "arguments": {"query": "ag-ui protocol event taxonomy"}}),
    ("tool_call_end", {"agent": "atlas", "tool": "web.search", "success": True,
                       "result": LONG_RESULT, "latency": 0.42}),
    ("workflow_node_end", {"agent": "atlas", "node": "plan"}),
    ("agent_turn_end", {"agent": "atlas", "status": "ok", "duration": 12.4,
                        "cost": 0.0143, "tokens": 18422}),
    ("agent_turn_start", {"agent": "scribe", "agent_name": "scribe", "run_id": "run-beta"}),
    ("tool_timeout", {"agent": "scribe", "tool": "shell.run", "timeout": 30}),
    ("agent_tick_error", {"agent": "scribe", "error": "tool shell.run timed out"}),
    ("approval_requested", {"agent": "atlas", "approval_id": "a-1", "tool": "shell.run",
                            "risk": "high", "arguments": "rm -rf ~/Documents/scratch"}),
    ("approval_requested", {"agent": "scribe", "approval_id": "a-2", "tool": "mail.send",
                            "risk": "medium", "arguments": "to: mail.alex@example.org"}),
    # Spec 2's ingest contract, already triaged by the core: source/kind/payload/
    # urgency/sender plus the fixed table's decision and one-sentence reason.
    ("channel_message_received", {"source": "dbus-notify", "kind": "toast",
                                  "payload": {"title": "battery low"}, "urgency": 0.72,
                                  "sender": "system", "decision": "react",
                                  "reason": "battery below 15% while a run is in flight"}),
    # Spec 1's a2ui.panel channel, first fed a research-note shape: R3 (research
    # operator) is not built yet, so this stands in for its formatter, built to
    # the note shape Spec 5 already commits to — cited claims, unverifiable ones
    # marked UNVERIFIED, confidence attached — over the generic component catalog.
    ("a2ui_panel", {"agent": "atlas", "panel": {
        "component": "panel",
        "children": [
            {"component": "heading", "props": {"text": "local LLM eval frameworks"}},
            {"component": "list", "children": [
                {"component": "listItem", "children": [{"component": "claim",
                    "props": {"confidence": 0.86, "source": "lm-evaluation-harness"},
                    "children": [{"component": "text", "props": {
                        "text": "lm-evaluation-harness is the most cited open eval "
                                "runner for local models."}},
                        {"component": "badge", "props": {"text": "conf 0.86"}}]}]},
                {"component": "listItem", "children": [{"component": "claim",
                    "props": {"unverified": True},
                    "children": [{"component": "text", "props": {
                        "text": "Most teams eval on held-out prompts, not public "
                                "benchmarks."}},
                        {"component": "badge", "props": {"text": "UNVERIFIED"}}]}]},
            ]},
        ],
    }}),
]

posted: list[str] = []

# A scripted reply for the compose box: the same {id, choices:[{delta,
# finish_reason}]} shape sources.chat_frames yields off the real SSE wire, fed
# straight to the real Translator.chat_start/chat_chunk — no upstream needed
# to grade what the page does with it.
CHAT_REPLY_ID = "chatcmpl-selftest"
CHAT_REPLY_FRAMES = [
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {"role": "assistant"}, "finish_reason": None}]},
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {"content": "hai says "}, "finish_reason": None}]},
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {"content": "hi back."}, "finish_reason": None}]},
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {}, "finish_reason": "stop"}]},
]


# -- the stdlib WebSocket wire ----------------------------------------------


def send_frame(sock: socket.socket, payload: bytes, *, mask: bool, opcode: int = 0x1) -> None:
    header = bytearray([0x80 | opcode])
    flag = 0x80 if mask else 0
    n = len(payload)
    if n < 126:
        header.append(flag | n)
    elif n < 65536:
        header.append(flag | 126)
        header += struct.pack("!H", n)
    else:
        header.append(flag | 127)
        header += struct.pack("!Q", n)
    if mask:
        key = os.urandom(4)
        header += key
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + payload)


def recv_frame(stream) -> tuple[int, bytes] | None:
    head = stream.read(2)
    if len(head) < 2:
        return None
    opcode = head[0] & 0x0F
    masked = head[1] & 0x80
    n = head[1] & 0x7F
    if n == 126:
        n = struct.unpack("!H", stream.read(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", stream.read(8))[0]
    key = stream.read(4) if masked else b""
    data = stream.read(n)
    if masked:
        data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
    return opcode, data


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


# -- the fake OpenJarvis + static root --------------------------------------


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    static = {
        "/": "index.html", "/index.html": "index.html",
        "/app.js": "app.js", "/style.css": "style.css",
        "/doctor/last.json": "fixtures/doctor-last.json",
        "/a2ui-catalog.json": "a2ui-catalog.json",
        # The avatar body is embedded from the sibling avatar/ dir (BODY-PLAN.md),
        # reached in production through the cockpit/avatar symlink; served here by
        # path since this handler is a fixed whitelist, not a directory walk.
        "/avatar/body.js": "../avatar/body.js",
        "/avatar/state.js": "../avatar/state.js",
    }
    types = {".html": "text/html", ".js": "text/javascript",
             ".css": "text/css", ".json": "application/json"}

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/ws":
            return self.websocket()
        name = self.static.get(path)
        if name is None:
            return self.send_error(404)
        body = (HERE / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", self.types[Path(name).suffix])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        # The approvals REST the gateway answers on: /v1/approvals/{id}/approve|deny.
        parts = self.path.strip("/").split("/")
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if len(parts) == 4 and parts[:2] == ["v1", "approvals"] and parts[3] in ("approve", "deny"):
            posted.append(self.path)
            body = json.dumps({"status": parts[3], "id": parts[2]}).encode()
            self.send_response(200)
        else:
            body = b"{}"
            self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def websocket(self) -> None:
        self.wfile.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + accept_key(self.headers["Sec-WebSocket-Key"]).encode()
            + b"\r\n\r\n"
        )
        self.wfile.flush()
        translator = Translator("thread-selftest")
        state = SurfaceState()
        out = state.snapshot(translator.session_id)
        for name, data in FRAMES:
            out.extend(translator.named(name, data))
        for ev in out:
            send_frame(self.connection, json.dumps(ev).encode(), mask=False)
        # R8: a fake stand-in for the gateway's session log — one session, the
        # exact sequence just sent, so the replay panel has something real to load.
        session_log = {translator.session_id: out}
        while True:
            frame = recv_frame(self.rfile)
            if frame is None or frame[0] == 0x8:
                return
            if frame[0] == 0x9:
                send_frame(self.connection, frame[1], mask=False, opcode=0xA)
                continue
            try:
                message = json.loads(frame[1])
            except ValueError:
                continue
            if message.get("type") == "chat":
                # Mirrors Gateway.run_chat: chat_start on the first frame, then
                # every frame (including that one) through chat_chunk.
                for i, frame in enumerate(CHAT_REPLY_FRAMES):
                    if i == 0:
                        for ev in translator.chat_start(str(frame["id"])):
                            send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                    for ev in translator.chat_chunk(frame):
                        send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                continue
            if message.get("type") == "sessions":
                reply = {"type": "CUSTOM", "name": "session.list",
                         "value": {"sessions": list(session_log)}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "replay":
                session_id = message.get("sessionId")
                reply = {"type": "CUSTOM", "name": "session.replay",
                         "value": {"sessionId": session_id,
                                   "events": session_log.get(session_id, [])}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") != "approval":
                continue
            # The answer leaves as REST, exactly as the gateway does it, and the
            # resolution comes back as the bus event any other client would see.
            url = f"http://127.0.0.1:{PORT}/v1/approvals/{message['id']}/{message['decision']}"
            urllib.request.urlopen(  # noqa: S310 - loopback, this process
                urllib.request.Request(url, data=b"{}", method="POST"), timeout=5
            ).read()
            for ev in translator.named("approval_resolved", {
                "agent": "atlas", "approval_id": message["id"],
                "decision": message["decision"], "tool": "shell.run",
            }):
                send_frame(self.connection, json.dumps(ev).encode(), mask=False)


# -- the browser, over CDP ---------------------------------------------------


class CDP:
    def __init__(self, url: str) -> None:
        host, _, rest = url.removeprefix("ws://").partition("/")
        hostname, _, port = host.partition(":")
        self.sock = socket.create_connection((hostname, int(port)), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        self.stream = self.sock.makefile("rb")
        while self.stream.readline() not in (b"\r\n", b""):
            pass
        self.next_id = 0
        self.errors: list[str] = []

    def call(self, method: str, **params):
        self.next_id += 1
        send_frame(self.sock, json.dumps(
            {"id": self.next_id, "method": method, "params": params}
        ).encode(), mask=True)
        while True:
            frame = recv_frame(self.stream)
            if frame is None:
                raise RuntimeError(f"devtools closed during {method}")
            opcode, data = frame
            if opcode == 0x9:
                send_frame(self.sock, data, mask=True, opcode=0xA)
                continue
            if opcode not in (0x1, 0x2):
                continue
            message = json.loads(data)
            if message.get("method") == "Runtime.exceptionThrown":
                detail = message["params"]["exceptionDetails"]
                self.errors.append(detail.get("text", "") + " " + detail.get("url", ""))
            if message.get("id") != self.next_id:
                continue
            if "error" in message:
                raise RuntimeError(f"{method}: {message['error']}")
            return message["result"]

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", expression=expression,
                           returnByValue=True, awaitPromise=True)
        return result["result"].get("value")

    def click(self, x: float, y: float) -> None:
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y,
                      button="left", clickCount=1)


SUMMARY = """(() => {
  const rows = [...document.querySelectorAll('#stream .row')].map(r => ({
    kind: r.querySelector('.tag').textContent,
    label: r.querySelector('.label').textContent,
    preview: r.querySelector('.preview').textContent,
  }));
  return {
    link: document.getElementById('link-text').textContent,
    stripClass: document.getElementById('strip').className,
    chips: [...document.querySelectorAll('#strip .chip')].map(c => c.dataset.part || c.textContent),
    rows,
    ledger: [...document.querySelectorAll('#ledger-body tr')].map(tr =>
      [...tr.children].map(td => td.textContent)),
    totals: [document.getElementById('total-tokens').textContent,
             document.getElementById('total-cost').textContent],
    approvals: [...document.querySelectorAll('.approval')].map(a => a.dataset.approval),
    senses: [...document.querySelectorAll('#senses-body tr')].map(tr =>
      [...tr.children].map(td => td.textContent)),
    panels: [...document.querySelectorAll('#panels .a2ui-panel')].map(p => ({
      headings: [...p.querySelectorAll('.a2ui-heading')].map(h => h.textContent),
      claims: [...p.querySelectorAll('.a2ui-claim')].map(c => ({
        unverified: c.dataset.unverified || null,
        confidence: c.dataset.confidence || null,
        text: c.textContent,
      })),
      unknown: p.querySelectorAll('.a2ui-unknown').length,
    })),
    replaySessions: [...document.querySelectorAll('#replay-session option')]
      .map(o => o.value).filter(Boolean),
    replayMax: document.getElementById('replay-scrubber').max,
    replayText: document.getElementById('replay-event').textContent,
    transcript: [...document.querySelectorAll('#transcript .msg')].map(m => ({
      role: m.classList.contains('msg-user') ? 'user' : 'assistant',
      text: m.textContent,
    })),
  };
})()"""

def send_expr(text: str) -> str:
    return f"""(() => {{
      document.getElementById('compose-input').value = {json.dumps(text)};
      document.getElementById('compose-form').requestSubmit();
      return true;
    }})()"""

BUTTON = """(() => {
  const b = document.querySelector('.approval button.approve');
  if (!b) return null;
  const r = b.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2, label: b.textContent};
})()"""

LOAD_REPLAY = "(() => { document.getElementById('replay-load').click(); return true; })()"

SCRUB_TO_START = """(() => {
  const s = document.getElementById('replay-scrubber');
  s.value = 0;
  s.dispatchEvent(new Event('input'));
  return document.getElementById('replay-event').textContent;
})()"""


def until(fn, want, seconds=20.0):
    deadline = time.time() + seconds
    value = None
    while time.time() < deadline:
        value = fn()
        if value is not None and want(value):
            return value
        time.sleep(0.25)
    return value


def chrome_binary() -> str:
    cache = Path.home() / ".cache/ms-playwright"
    found = sorted(cache.glob("chromium_headless_shell-*/chrome-headless-shell-linux64/"
                              "chrome-headless-shell"))
    if not found:
        sys.exit("FAIL: chrome-headless-shell not found under ~/.cache/ms-playwright")
    return str(found[-1])


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    profile = tempfile.mkdtemp(prefix="cockpit-profile-")
    shot = Path(tempfile.gettempdir()) / "cockpit-selftest.png"
    browser = subprocess.Popen(
        [chrome_binary(), "--headless=old", "--no-sandbox", "--disable-crash-reporter",
         "--ozone-platform=headless", "--enable-unsafe-swiftshader",
         "--use-angle=swiftshader", "--in-process-gpu", "--hide-scrollbars",
         "--window-size=1280,900", f"--user-data-dir={profile}",
         f"--remote-debugging-port={DEBUG_PORT}",
         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        target = until(lambda: devtools_target(), lambda v: bool(v), 20)
        if not target:
            return fail("devtools never came up")
        cdp = CDP(target)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/?gw=ws://127.0.0.1:{PORT}/ws&token=selftest")
        before = until(lambda: cdp.evaluate(SUMMARY),
                       lambda s: len(s["approvals"]) == 2 and len(s["rows"]) >= 8
                       and len(s["senses"]) >= 1 and len(s["panels"]) >= 1)
        problems = check_render(before) + cdp.errors
        if problems:
            return fail("; ".join(problems), before)

        # Compose box: send a turn, the streamed reply renders as it arrives.
        cdp.evaluate(send_expr("hello hai"))
        chatted = until(lambda: cdp.evaluate(SUMMARY), lambda s: len(s["transcript"]) >= 2, 10)
        if not chatted or len(chatted["transcript"]) < 2:
            return fail("compose send never rendered a reply", chatted)
        if chatted["transcript"][0] != {"role": "user", "text": "hello hai"}:
            return fail(f"user bubble wrong: {chatted['transcript'][0]}")
        if chatted["transcript"][1] != {"role": "assistant", "text": "hai says hi back."}:
            return fail(f"assistant bubble wrong: {chatted['transcript'][1]}")

        button = until(lambda: cdp.evaluate(BUTTON), lambda b: b["x"] > 0, 5)
        if not button:
            return fail("no Approve button to click", before)
        cdp.click(button["x"], button["y"])
        after = until(lambda: cdp.evaluate(SUMMARY), lambda s: len(s["approvals"]) == 1, 15)
        if len(after["approvals"]) != 1 or after["approvals"][0] != "a-2":
            return fail(f"approval did not clear: {after['approvals']}", after)
        if posted != ["/v1/approvals/a-1/approve"]:
            return fail(f"approvals REST saw {posted}")

        # R8: the replay panel — session auto-picked, Load fetches the logged
        # sequence from the (fake) session log, the scrubber then walks it.
        if not after["replaySessions"]:
            return fail("no session offered to replay", after)
        end_text = after["replayText"]
        cdp.evaluate(LOAD_REPLAY)
        loaded = until(lambda: cdp.evaluate(SUMMARY), lambda s: s["replayMax"] != "0", 5)
        if not loaded or loaded["replayMax"] == "0":
            return fail(f"replay never loaded: {loaded}", loaded)
        start_text = cdp.evaluate(SCRUB_TO_START)
        if start_text == end_text or start_text == loaded["replayText"]:
            return fail("scrubbing the replay slider did not change the shown event")

        png = base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"])
        shot.write_bytes(png)
        if len(png) < 20000:
            return fail(f"screenshot is {len(png)}B — the page painted blank ({shot})")

        print(f"ok strip     {len(before['chips'])} impaired: {', '.join(before['chips'])}")
        print(f"ok activity  {len(before['rows'])} rows, tool preview truncated")
        print(f"ok ledger    {len(before['ledger'])} runs, {before['totals'][0]} tokens, "
              f"{before['totals'][1]}")
        print(f"ok compose   sent, streamed reply rendered: {chatted['transcript'][1]['text']!r}")
        print(f"ok approvals 2 pending, Approve clicked -> POST {posted[0]}, 1 left")
        print(f"ok senses    {len(before['senses'])} row, source/kind/urgency/decision/reason")
        print(f"ok panels    {len(before['panels'])} a2ui.panel, research-note shape, "
              f"UNVERIFIED claim flagged")
        print(f"ok replay    {loaded['replayMax']} events logged, session picked, "
              f"scrubbing changes the shown event")
        print(f"OK: cockpit renders seven surfaces ({len(png) // 1024}KB painted, {shot})")
        return 0
    finally:
        browser.terminate()
        browser.wait(timeout=10)
        server.shutdown()


def devtools_target() -> str | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json/list", timeout=2) as r:
            pages = [t for t in json.load(r) if t.get("type") == "page"]
    except OSError:
        return None
    return pages[0]["webSocketDebuggerUrl"] if pages else None


def check_render(s: dict) -> list[str]:
    bad = []
    if "live" not in s["link"]:
        bad.append(f"socket is {s['link']!r}")
    if "bad" not in s["stripClass"]:
        bad.append("impaired strip is not raised")
    for part in ("tools", "senses", "voice"):
        if part not in s["chips"]:
            bad.append(f"{part} missing from the impaired strip {s['chips']}")
    if "gpu" in s["chips"] or "openjarvis" in s["chips"]:
        bad.append(f"a healthy part is on the strip: {s['chips']}")
    tool = [r for r in s["rows"] if r["kind"] == "tool"]
    if not tool:
        bad.append("no tool call in the activity stream")
    elif not tool[0]["preview"].endswith("…") or len(tool[0]["preview"]) > 141:
        bad.append(f"tool preview not truncated: {tool[0]['preview'][:60]!r}")
    if not any(r["kind"] == "step" for r in s["rows"]):
        bad.append("no step in the activity stream")
    if not any(r["kind"] == "run" for r in s["rows"]):
        bad.append("no run in the activity stream")
    alpha = [r for r in s["ledger"] if r[0] == "alpha"]
    if not alpha:
        bad.append(f"finished run missing from the ledger: {s['ledger']}")
    elif alpha[0][2:] != ["ok", "12.4s", "18,422", "$0.0143"]:
        bad.append(f"ledger row wrong: {alpha[0]}")
    if not any(r[2] == "error" for r in s["ledger"]):
        bad.append(f"errored run not marked in the ledger: {s['ledger']}")
    if s["totals"] != ["18,422", "$0.0143"]:
        bad.append(f"ledger totals wrong: {s['totals']}")
    if s["senses"] != [["dbus-notify", "toast", "0.72", "react",
                        "battery below 15% while a run is in flight"]]:
        bad.append(f"senses feed wrong: {s['senses']}")
    if not s["panels"]:
        bad.append("no a2ui panel rendered")
    else:
        panel = s["panels"][0]
        if panel["headings"] != ["local LLM eval frameworks"]:
            bad.append(f"panel heading wrong: {panel['headings']}")
        if len(panel["claims"]) != 2:
            bad.append(f"panel claims wrong: {panel['claims']}")
        elif panel["claims"][1]["unverified"] != "true":
            bad.append(f"unverified claim not flagged: {panel['claims'][1]}")
        if panel["unknown"]:
            bad.append(f"panel rendered an unknown-component fallback: {panel}")
    return bad


def fail(why: str, summary: dict | None = None) -> int:
    print(f"FAIL: {why}")
    if summary is not None:
        print(json.dumps(summary, indent=1)[:2000])
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

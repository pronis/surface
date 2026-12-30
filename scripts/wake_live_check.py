"""Does the running cockpit light Talk on "hey jarvis" and put it out after the quiet?

Opens the live cockpit (http://127.0.0.1:18704/) in headless Chrome whose microphone is a
WAV, hands the page the cockpit token the way the window does (`window.pronisToken`, read
here in-process, never printed), switches the compose box's "hey jarvis" control to
`--quiet` seconds, and watches the Talk button. The page drops its own outbound `voice`
and `chat` frames, so nothing is transcribed and no turn reaches the owner's Talk; the
`wake.set` frame does go out, so the box keeps the chosen seconds afterwards (pass the
box's current value to leave it as it was).

Make the WAV with voice's Kokoro, as voice's web/check.py does: 4 s of low noise,
"Hey Jarvis.", 0.6 s, a request, 8 s of noise, 16 kHz mono 16-bit. Then:

    .venv/bin/python scripts/wake_live_check.py WAV --speech-end 8.3 --quiet 4 [--shot lit.png]

Exits 1 unless Talk lit once and went out within 1 s of speech end + quiet.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "window"))
from shared import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    default_token_file,
    read_token,
)

COCKPIT = "http://127.0.0.1:18704/"
# Runs before the page's own scripts: the token, a clock started when the wake word opens
# the microphone, and a filter so the recording and the turn never leave the page.
PRELUDE = """
window.pronisToken = %s;
window.__wakeT0 = null;
const realGum = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
navigator.mediaDevices.getUserMedia = async (c) => {
  const s = await realGum(c);
  if (window.__wakeT0 === null) window.__wakeT0 = performance.now();
  return s;
};
const realSend = WebSocket.prototype.send;
WebSocket.prototype.send = function (data) {
  try {
    const type = JSON.parse(data).type;
    if (type === "voice" || type === "chat") return;
  } catch (e) { /* not JSON: the auth frame */ }
  return realSend.call(this, data);
};
"""
PROBE = """(() => {
  const mic = document.getElementById("compose-mic"), wake = document.getElementById("compose-wake");
  return JSON.stringify({
    lit: !!mic && mic.classList.contains("recording"),
    wake: wake ? wake.value : null, state: wake ? wake.dataset.state || "" : null,
    t: window.__wakeT0 === null ? null : (performance.now() - window.__wakeT0) / 1000,
  });
})()"""


def chrome() -> str:
    found = sorted(pathlib.Path("~/.cache/ms-playwright").expanduser().glob(
        "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"))
    if not found:
        sys.exit("chrome-headless-shell not found under ~/.cache/ms-playwright")
    return str(found[-1])


class Page:
    def __init__(self, ws):
        self.ws, self.next_id = ws, 0

    async def call(self, method: str, **params):
        self.next_id += 1
        await self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == self.next_id:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def eval(self, expression: str):
        result = await self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        return result.get("result", {}).get("value")


async def run(args, port: int) -> int:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list") as resp:
        target = next(t for t in json.load(resp) if t["type"] == "page")
    async with websockets.connect(target["webSocketDebuggerUrl"], max_size=None) as ws:
        page = Page(ws)
        await page.call("Page.enable")
        token = read_token(default_token_file())
        await page.call("Page.addScriptToEvaluateOnNewDocument", source=PRELUDE % json.dumps(token))
        del token
        await page.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000,
                        deviceScaleFactor=1, mobile=False)
        await page.call("Page.navigate", url=COCKPIT)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:  # the menu has reached the page: the control holds a value
            probe = json.loads(await page.eval(PROBE) or "{}")
            if probe.get("wake") is not None and await page.eval("document.readyState") == "complete":
                break
            await asyncio.sleep(0.2)
        await asyncio.sleep(2)  # the gateway's menu, which sets the control, arrives after the socket opens
        await page.eval(f"""(() => {{ const w = document.getElementById("compose-wake");
            w.value = "{args.quiet}"; w.dispatchEvent(new Event("change")); }})()""")
        lit_at = out_at = None
        shot = False
        states = []
        end = time.monotonic() + args.speech_end + args.quiet + 25
        while time.monotonic() < end:
            probe = json.loads(await page.eval(PROBE))
            if probe["state"] and (not states or states[-1][0] != probe["state"]):
                states.append((probe["state"], probe["t"]))
            if probe["lit"] and lit_at is None:
                lit_at = probe["t"]
            if probe["lit"] and args.shot and not shot:
                await asyncio.sleep(0.3)
                data = (await page.call("Page.captureScreenshot", format="png"))["data"]
                import base64
                pathlib.Path(args.shot).write_bytes(base64.b64decode(data))
                shot = True
            if lit_at is not None and not probe["lit"]:
                out_at = probe["t"]
                break
            await asyncio.sleep(0.1)
        print(f"wake control states {states}")
        print(f"Talk lit at {lit_at}, out at {out_at} (expected out near {args.speech_end + args.quiet:.1f})")
        ok = lit_at is not None and out_at is not None and abs(out_at - args.speech_end - args.quiet) <= 1.0
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("wav")
    parser.add_argument("--speech-end", type=float, required=True,
                        help="seconds into the WAV where the request's last word ends")
    parser.add_argument("--quiet", type=int, default=4)
    parser.add_argument("--shot", help="write a screenshot of the page with Talk lit here")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as profile:
        browser = subprocess.Popen([
            "setpriv", "--pdeathsig", "KILL", "--",  # dies with this script, even a killed one
            chrome(), "--headless", "--no-sandbox", "--mute-audio", "--no-first-run",
            f"--user-data-dir={profile}", "--remote-debugging-port=0",
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            f"--use-file-for-fake-audio-capture={pathlib.Path(args.wav).resolve()}",
            "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = pathlib.Path(profile) / "DevToolsActivePort"
            for _ in range(100):
                if port_file.exists() and port_file.read_text().strip():
                    break
                time.sleep(0.1)
            port = int(port_file.read_text().splitlines()[0])
            return asyncio.run(run(args, port))
        finally:
            browser.kill()
            browser.wait()


if __name__ == "__main__":
    raise SystemExit(main())

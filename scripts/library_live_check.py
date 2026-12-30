"""Does the running cockpit's library list the hubs, and does a sub page still open from its panel's `?`?

Opens the live cockpit (http://127.0.0.1:18704/) in headless Chrome with a throwaway profile,
hands the page the cockpit token the way the window does (`window.pronisToken`, read here
in-process, never printed), and lets only read frames leave the page: the socket's auth, a
`resync`, and the library's `library`/`library.read`. Nothing is saved, asked or sent.

Then it reads the Documentation tab's rows, opens the Messaging and mail hub, follows its Mail
link inside the reader, goes Back to the hub, and presses the research panel's `?` (a sub page of Talk and models).

    .venv/bin/python scripts/library_live_check.py [--shots DIR]

Exits 1 unless the tab lists the six hubs and no sub page, the hub's link opens Mail and Back returns to the hub, and the
research `?` opens Research.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "window"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from shared import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    default_token_file,
    read_token,
)
from wake_live_check import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    COCKPIT,
    Page,
    chrome,
)

HUBS = ["The box", "Messaging and mail", "Talk and models", "Memory and learning",
        "Agents and coding", "Your day"]
SUB_PAGES = ["Messages", "Mail", "Talk", "Research", "Memory", "The terminal", "The Morning page"]

PRELUDE = """
window.pronisToken = %s;
const realSend = WebSocket.prototype.send;
const READS = new Set(["resync", "library", "library.read"]);
WebSocket.prototype.send = function (data) {
  try {
    const type = JSON.parse(data).type;
    if (type !== undefined && !READS.has(type)) return;  // no type: the auth frame
  } catch (e) { /* not JSON */ }
  return realSend.call(this, data);
};
"""

ROWS = """(() => {
  const pane = [...document.querySelectorAll('#reader .reader-pane')].find((p) => !p.hidden);
  return pane ? [...pane.querySelectorAll('.reader-row-title')].map((r) => r.textContent) : null;
})()"""
BODY = "(() => { const r = document.querySelector('#reader');" \
       " return r && r.open ? document.getElementById('reader-body').textContent : null; })()"


async def until(page: Page, expr: str, ok, seconds: float = 15):
    value = None
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = await page.eval(expr)
        if ok(value):
            return value
        await asyncio.sleep(0.2)
    return value


async def shot(page: Page, shots: pathlib.Path | None, name: str) -> None:
    if shots:
        data = (await page.call("Page.captureScreenshot", format="png"))["data"]
        (shots / name).write_bytes(base64.b64decode(data))


async def run(port: int, shots: pathlib.Path | None) -> int:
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
        research_btn = "document.querySelector('[data-surface=\"research\"] > h2 > .doc-btn')"
        label = await until(page, f"{research_btn}?.getAttribute('aria-label') || ''", bool)
        failures = []

        await page.eval("document.dispatchEvent(new CustomEvent('pronis:library-tab',"
                        " { detail: 'documentation' }))")
        rows = await until(page, ROWS, lambda r: bool(r))
        await shot(page, shots, "library-documentation.png")
        print(f"Documentation rows: {rows}")
        if not rows or rows[:len(HUBS)] != HUBS:
            failures.append("the tab does not open on the six hubs")
        listed = [s for s in SUB_PAGES if s in (rows or [])]
        if listed:
            failures.append(f"sub pages still listed: {listed}")

        await page.eval("[...document.querySelectorAll('#reader .reader-row')]"
                        ".find((r) => r.textContent.startsWith('Messaging and mail'))?.click()")
        hub = await until(page, BODY, lambda t: bool(t) and "Each part has its own page" in t)
        await shot(page, shots, "hub-messaging.png")
        if not hub or "Each part has its own page" not in hub:
            failures.append("the Messaging and mail hub did not open")
        await page.eval("[...document.querySelectorAll('#reader-body a')]"
                        ".find((a) => a.textContent === 'Mail')?.click()")
        mail = await until(page, BODY, lambda t: bool(t) and "Where the mail comes from" in t)
        await shot(page, shots, "sub-mail.png")
        if not mail or "Where the mail comes from" not in mail:
            failures.append("the hub's Mail link did not open the Mail page")
        await page.eval("[...document.querySelectorAll('#reader .reader-back')]"
                        ".find((b) => b.textContent === '‹ Back')?.click()")
        back = await until(page, BODY, lambda t: bool(t) and "Each part has its own page" in t)
        buttons = await page.eval("[...document.querySelectorAll('#reader .reader-back')]"
                                  ".map((b) => b.textContent)")
        await shot(page, shots, "back-to-hub.png")
        if not back or "Each part has its own page" not in back or "‹ All files" not in (buttons or []):
            failures.append(f"Back from Mail did not return to the hub, then offer All files: {buttons}")
        await page.eval("document.querySelector('#reader').close()")

        print(f"research panel's button: {label!r}")
        await page.eval(f"{research_btn}?.click()")
        doc = await until(page, BODY, lambda t: bool(t) and "cited claims" in t)
        await shot(page, shots, "question-mark-research.png")
        if label != "Documentation: Research" or not doc or "cited claims" not in doc:
            failures.append("the research panel's ? did not open Research")

        for f in failures:
            print(f"FAIL {f}")
        print("PASS" if not failures else "FAIL")
        return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--shots", type=pathlib.Path, help="write the screenshots into this directory")
    args = parser.parse_args()
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    # Chrome can still be writing its profile as it dies.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        browser = subprocess.Popen([
            "setpriv", "--pdeathsig", "KILL", "--",  # dies with this script, even a killed one
            chrome(), "--headless", "--no-sandbox", "--mute-audio", "--no-first-run",
            "--disable-gpu", f"--user-data-dir={profile}", "--remote-debugging-port=0", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = pathlib.Path(profile) / "DevToolsActivePort"
            for _ in range(100):
                if port_file.exists() and port_file.read_text().strip():
                    break
                time.sleep(0.1)
            port = int(port_file.read_text().splitlines()[0])
            return asyncio.run(run(port, args.shots))
        finally:
            browser.kill()
            browser.wait()


if __name__ == "__main__":
    raise SystemExit(main())

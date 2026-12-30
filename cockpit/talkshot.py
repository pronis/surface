"""Screenshot the cockpit's Talk panel with a conversation in it, on selftest.py's fake gateway.

For judging the panel's look by eye: the gate grades it, this only draws it. Headless
chrome-headless-shell with a throwaway profile, killed on exit; nothing reaches the desktop.
The page is laid out with the owner's saved layout (~/.config/pronis/cockpit-layout.json) when
there is one, so the panel has the size it really has; --gate-layout uses the check's own, where
Talk is about 345 px wide: the narrow case, where the compose bar wraps.

  python3 cockpit/talkshot.py <out-prefix> [<cockpit dir>] [--gate-layout] [--answering] [--width=N]

--answering shows a turn running and another talk opened during it; --width sets the window's.

writes <prefix>-page.png and <prefix>-talk.png, and prints the panel's rect, the last reply's
bold text and shortWhen's five sample dates.
"""
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

COCKPIT = Path(sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else
               Path(__file__).resolve().parent)
sys.path.insert(0, str(COCKPIT))
import selftest as st  # noqa: E402

REPLY = ("Here is the week as I see it.\n\n"
         "**Monday** is the release follow-up: two people asked about the client's retry "
         "behaviour, and the answer is in the changelog.\n\n"
         "- Tuesday: the demo, 14:00\n- Thursday: a call with your mentor, 10:30\n\n"
         "Want me to draft the follow-up mail?")
# The owner's own saved layout, so the panel is judged at the size it really has.
_own = Path.home() / ".config/pronis/cockpit-layout.json"
if _own.exists() and "--gate-layout" not in sys.argv:
    st.LAYOUT_ANSWER[:] = [json.loads(_own.read_text())]
st.CHAT_REPLY_FRAMES[:] = [
    {"id": st.CHAT_REPLY_ID, "choices": [{"delta": {"role": "assistant"}, "finish_reason": None}]},
    {"id": st.CHAT_REPLY_ID, "choices": [{"delta": {"content": REPLY}, "finish_reason": None}]},
    {"id": st.CHAT_REPLY_ID, "choices": [{"delta": {}, "finish_reason": "stop"}]},
]


def main() -> int:
    out = sys.argv[1]
    server = st.ThreadingHTTPServer(("127.0.0.1", st.PORT), st.Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = tempfile.mkdtemp(prefix="talkshot-")
    browser = subprocess.Popen(
        [*st.DIES_WITH_PARENT, st.chrome_binary(), "--headless=old", "--no-sandbox", "--disable-crash-reporter",
         "--mute-audio", "--ozone-platform=headless", "--enable-unsafe-swiftshader",
         "--use-angle=swiftshader", "--in-process-gpu", "--hide-scrollbars",
         "--window-size=1440,900", f"--user-data-dir={profile}",
         f"--remote-debugging-port={st.DEBUG_PORT}",
         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        target = st.until(lambda: st.devtools_target(), bool, 20)
        cdp = st.CDP(target)
        cdp.call("Page.enable")
        for arg in sys.argv:
            if arg.startswith("--width="):
                cdp.call("Emulation.setDeviceMetricsOverride", width=int(arg[8:]), height=900,
                         deviceScaleFactor=1, mobile=False)
        cdp.call("Runtime.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          try { localStorage.setItem("pronis.dawn", new Date().toDateString()); } catch {}
          try { localStorage.setItem("pronis.phase", "dawn"); } catch {}
          document.addEventListener("DOMContentLoaded", () => {
            const calm = document.createElement("style");
            calm.textContent = "*, *::backdrop { backdrop-filter: none !important; }"
              + " #notify-stack { display: none !important; }";
            document.head.append(calm);
          });""")
        cdp.call("Page.navigate", url=f"http://127.0.0.1:{st.PORT}/?gw=ws://127.0.0.1:{st.PORT}/ws"
                 "&token=selftest&mode=cockpit&answer-timeout=10000")
        st.until(lambda: cdp.evaluate("!!document.querySelector('#grid.grid-stack [data-surface=talk][gs-x]')"),
                 bool, 15)
        time.sleep(1.5)
        for text in ("plan my week", "what's on Thursday?"):
            cdp.evaluate(st.send_expr(text))
            time.sleep(1.5)
        time.sleep(1)
        if "--answering" in sys.argv:
            turn = st.Translator("thread-selftest").flag("chat_turn", True)[0]
            st.send_frame(st.PAGE_SOCKET[0], json.dumps(turn).encode(), mask=False)
            st.TALK_ANSWERING.append(True)
            time.sleep(.5)
            cdp.evaluate("document.querySelectorAll('#talk-list .session')[1].click()")
            time.sleep(1)
        def shot(**kw) -> bytes:
            return base64.b64decode(cdp.call("Page.captureScreenshot", format="png", **kw)["data"])

        Path(f"{out}-page.png").write_bytes(shot())
        r = cdp.evaluate("(() => { const r = document.querySelector('[data-surface=talk]')"
                         ".getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; })()")
        Path(f"{out}-talk.png").write_bytes(shot(clip={"x": r["x"], "y": r["y"], "width": r["w"],
                                                       "height": r["h"], "scale": 1}))
        print(json.dumps(r))
        # The tools menu is a top-layer popover, so it is shot over the whole page.
        cdp.evaluate("document.getElementById('compose-tools').click(); document.querySelector('#compose-tools-list .tools-group').open = true")
        st.until(lambda: cdp.evaluate("document.getElementById('compose-tools-menu').matches(':popover-open')"),
                 bool, 3)
        Path(f"{out}-tools.png").write_bytes(shot())
        cdp.evaluate("document.getElementById('compose-tools-menu').hidePopover()")
        print("bold", cdp.evaluate("[...document.querySelectorAll('#transcript .msg-assistant')].at(-1)"
                                   "?.querySelector('strong')?.textContent"))
        print("dates", cdp.evaluate("""import('./reader.js').then(({shortWhen}) => {
          const now = new Date(2026, 10, 3, 18, 0), at = (...a) => new Date(...a).toISOString();
          return [shortWhen(at(2026, 10, 3, 9, 5), now), shortWhen(at(2026, 10, 2, 23, 0), now),
                  shortWhen(at(2026, 9, 9, 9, 0), now), shortWhen(at(2025, 9, 9, 9, 0), now),
                  shortWhen("", now)]; })"""))
        return 0
    finally:
        browser.kill()
        browser.wait()
        shutil.rmtree(profile, ignore_errors=True)
        server.shutdown()


if __name__ == "__main__":
    sys.exit(main())

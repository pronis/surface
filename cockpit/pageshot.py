"""Screenshot cockpit pages on selftest.py's fake gateway, for judging the look by eye.

Headless chrome-headless-shell with a throwaway profile, killed on exit; nothing reaches the
desktop. Laid out with the owner's saved layout (~/.config/pronis/cockpit-layout.json) when there
is one, the check's own otherwise or with --gate-layout.

  python3 cockpit/pageshot.py <out-prefix> [<page id>...] [--gate-layout] [--theme=<id>] [--mode=light] [--width=N]

writes <prefix>-<page id>.png for each page (default: morning).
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

COCKPIT = Path(__file__).resolve().parent
sys.path.insert(0, str(COCKPIT))
import selftest as st  # noqa: E402

_own = Path.home() / ".config/pronis/cockpit-layout.json"
if _own.exists() and "--gate-layout" not in sys.argv:
    st.LAYOUT_ANSWER[:] = [json.loads(_own.read_text())]


def main() -> int:
    out = sys.argv[1]
    pages = [a for a in sys.argv[2:] if not a.startswith("--")] or ["morning"]
    width = next((int(a[8:]) for a in sys.argv if a.startswith("--width=")), 1440)
    theme = next((a[8:] for a in sys.argv if a.startswith("--theme=")), "")
    mode = next((a[7:] for a in sys.argv if a.startswith("--mode=")), "")
    server = st.ThreadingHTTPServer(("127.0.0.1", st.PORT), st.Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = tempfile.mkdtemp(prefix="pageshot-")
    browser = subprocess.Popen(
        [*st.DIES_WITH_PARENT, st.chrome_binary(), "--headless=old", "--no-sandbox", "--disable-crash-reporter",
         "--mute-audio", "--ozone-platform=headless", "--enable-unsafe-swiftshader",
         "--use-angle=swiftshader", "--in-process-gpu", "--hide-scrollbars",
         f"--window-size={width},900", f"--user-data-dir={profile}",
         f"--remote-debugging-port={st.DEBUG_PORT}",
         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        cdp = st.CDP(st.until(lambda: st.devtools_target(), bool, 20))
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        # The morning sequence already ran today, so the page is at rest, not mid-animation.
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          try { localStorage.setItem("pronis.dawn", new Date().toDateString()); } catch {}
          try { localStorage.setItem("pronis.phase", "dawn"); } catch {}
          document.addEventListener("DOMContentLoaded", () => {
            if (THEME) document.documentElement.dataset.theme = THEME;
            if (MODE === "light") document.documentElement.dataset.mode = "light";
            const calm = document.createElement("style");
            calm.textContent = "#notify-stack { display: none !important; }";
            document.head.append(calm);
          });""".replace("THEME", json.dumps(theme)).replace("MODE", json.dumps(mode)))
        cdp.call("Page.navigate", url=f"http://127.0.0.1:{st.PORT}/?gw=ws://127.0.0.1:{st.PORT}/ws"
                 "&token=selftest&mode=cockpit")
        st.until(lambda: cdp.evaluate("!!document.querySelector('#grid.grid-stack [gs-x]')"), bool, 15)
        time.sleep(2)
        for page in pages:
            cdp.evaluate(f"window.CockpitLayout.showPage({json.dumps(page)})")
            time.sleep(1.5)
            data = cdp.call("Page.captureScreenshot", format="png")["data"]
            Path(f"{out}-{page}.png").write_bytes(base64.b64decode(data))
            print(f"{out}-{page}.png")
        return 0
    finally:
        browser.kill()
        browser.wait()
        shutil.rmtree(profile, ignore_errors=True)
        server.shutdown()


if __name__ == "__main__":
    sys.exit(main())

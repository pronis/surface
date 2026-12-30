"""The README's picture of shaping the cockpit: a page someone added for their thesis, in and out of edit mode.

Fixture data only, on selftest.py's fake gateway, in headless chrome-headless-shell with a throwaway
profile killed on exit; nothing reaches the desktop and the owner's saved layout is never read.

  python3 cockpit/shapeshot.py <out-prefix> [--width=N]

writes <prefix>-edit.png (the page in edit mode, the add-panel picker open on its free columns and
resting on Vault) and <prefix>-page.png (the page once Vault is picked and edit mode left).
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

# The gate's fixtures are built to break the page; this shows an ordinary week on a fresh install's layout.
st.FRAMES[:] = [f for f in st.FRAMES if f[0] == "budget"]
st.SETUP_FINISHED.set()
LAYOUT = json.loads((COCKPIT / "layout-default.json").read_text())
LAYOUT["pages"].insert(1, {
    "id": "thesis", "title": "Thesis", "rows": 12, "cellHeight": 38,
    "description": "The thesis: this week's chapter, the research behind it and the notes it draws on.",
    "items": [
        {"surface": "text-week", "x": 0, "y": 0, "w": 12, "h": 1, "title": "Chapter 3: method",
         "subtitle": "Draft to my supervisor on Friday"},
        {"surface": "research", "x": 0, "y": 1, "w": 4, "h": 11},
        {"surface": "talk", "x": 4, "y": 1, "w": 5, "h": 11},
    ]})
st.LAYOUT_ANSWER[:] = [LAYOUT]
st.RESEARCH_LIST["pages"][:] = [
    {"slug": "sampling-bias", "title": "Sampling bias in online surveys", "updated": st._ago(1),
     "status": "proposal", "claims": 6, "questions": 1},
    {"slug": "likert-scales", "title": "Five or seven points on a Likert scale", "updated": st._ago(26),
     "status": "reviewed", "claims": 4, "questions": 0},
    {"slug": "mixed-methods", "title": "Mixed methods designs in education research",
     "updated": st._ago(74), "status": "reviewed", "claims": 9, "questions": 2},
]
st.RESEARCH_READ.update(
    slug="sampling-bias", title="Sampling bias in online surveys", updated=st._ago(1), panel={
        "component": "panel", "children": [
            {"component": "heading", "props": {"text": "Sampling bias in online surveys"}},
            {"component": "text", "props": {"text": "Volunteers who answer online surveys differ from those who "
                                            "do not: they are younger, more educated and more interested in the topic."}},
            {"component": "text", "props": {"text": "Weighting by known population margins reduces the bias but "
                                            "does not remove it when interest itself drives the answer."}}]},
    markdown="# Sampling bias in online surveys")
# A healthy box: the gate's doctor report has a part down on purpose.
doctor = Path(tempfile.mkdtemp(prefix="shapeshot-doctor-")) / "doctor.json"
_report = json.loads((COCKPIT / "fixtures/doctor-last.json").read_text())
doctor.write_text(json.dumps({**_report, "parts": [{**p, "status": "up"} for p in _report["parts"]]}))
st.Handler.static["/data/doctor.json"] = str(doctor)
# The vault the Vault panel lists, in background/observe.py's shape.
_notes = ["Thesis/Chapter 3 - Method.md", "Thesis/Interview guide.md", "Thesis/Supervisor meetings.md",
          "Reading/Groves 2006 - Nonresponse.md", "Thesis/Chapter 2 - Literature.md"]
snapshot = doctor.with_name("snapshot.json")
snapshot.write_text(json.dumps({"taken_at": st._ago(0), "vault": {
    "vault": "Notes", "notes": 214, "pinned": [],
    "recent": [{"note": n, "at": st._ago(0.75 * i + 0.2), "href": ""} for i, n in enumerate(_notes)]}}))
st.Handler.static["/data/shape-snapshot.json"] = str(snapshot)
REPLY = ("Here is an outline that follows your research question.\n\n"
         "1. **Design**: a mixed methods study, survey first, then interviews\n"
         "2. **Sample**: who you reach online, and the bias that brings\n"
         "3. **Instrument**: the questionnaire, on a seven-point scale\n"
         "4. **Analysis**: weighting, then the themes from the interviews\n\n"
         "Your page on sampling bias covers point 2; want me to draft that section first?")
st.CHAT_REPLY_FRAMES[:] = [
    {"id": st.CHAT_REPLY_ID, "choices": [{"delta": {"role": "assistant"}, "finish_reason": None}]},
    {"id": st.CHAT_REPLY_ID, "choices": [{"delta": {"content": REPLY}, "finish_reason": None}]},
    {"id": st.CHAT_REPLY_ID, "choices": [{"delta": {}, "finish_reason": "stop"}]},
]
# The research tool the turn calls, asked about this thesis rather than the gate's "hello there".
st.TOOL_CALL_START_BUS["data"]["arguments"] = {"question": "sampling bias in online surveys"}
st.TOOL_CALL_END_BUS["data"]["result"] = "Found your page on sampling bias in online surveys."
st.TALK_LIST.update(current="aaaaaaaaaaaa", talks=[
    {"id": "aaaaaaaaaaaa", "title": "Outline of chapter 3", "updated": st._ago(0.3), "count": 6},
    {"id": "bbbbbbbbbbbb", "title": "Which survey tool keeps data in the EU", "updated": st._ago(30),
     "count": 4, "local_only": True},
])


def main() -> int:
    out = sys.argv[1]
    width = next((int(a[8:]) for a in sys.argv if a.startswith("--width=")), 1440)
    server = st.ThreadingHTTPServer(("127.0.0.1", st.PORT), st.Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = tempfile.mkdtemp(prefix="shapeshot-")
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
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          try { localStorage.setItem("pronis.dawn", new Date().toDateString()); } catch {}
          try { localStorage.setItem("pronis.phase", "dawn"); } catch {}
          document.addEventListener("DOMContentLoaded", () => {
            const calm = document.createElement("style");
            calm.textContent = "#notify-stack { display: none !important; }";
            document.head.append(calm);
          });""")
        cdp.call("Page.navigate", url=f"http://127.0.0.1:{st.PORT}/?gw=ws://127.0.0.1:{st.PORT}/ws"
                 "&token=selftest&mode=cockpit&snapshot=data/shape-snapshot.json")
        st.until(lambda: cdp.evaluate("!!document.querySelector('#grid.grid-stack [gs-x]')"), bool, 15)
        time.sleep(2)
        cdp.evaluate("document.querySelector('button[data-mode=thesis]').click()")
        time.sleep(1.5)
        cdp.evaluate(st.send_expr("Outline chapter 3 from my research question"))
        time.sleep(2)
        cdp.evaluate("document.querySelector('#research-list .session').click()")
        time.sleep(1.5)
        cdp.evaluate("document.getElementById('head-edit').click()")
        time.sleep(1.5)
        # The empty columns right of Talk: hovering a free cell shows its "+", which opens the picker.
        x, y = cdp.evaluate("(() => { const r = document.querySelector('[data-surface=talk]').getBoundingClientRect();"
                            " return [Math.round(r.right + 60), Math.round(r.top + 20)]; })()")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        time.sleep(.5)
        cdp.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
        cdp.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)
        time.sleep(1)
        # Resting on a name in the picker puts that panel in the free cells, as picking it would.
        cdp.evaluate("[...document.querySelectorAll('#edit-picker li')].find((li) => li.textContent === 'Vault')"
                     ".scrollIntoView({block: 'center'})")
        vx, vy = cdp.evaluate("(() => { const r = [...document.querySelectorAll('#edit-picker li')]"
                              ".find((li) => li.textContent === 'Vault').getBoundingClientRect();"
                              " return [Math.round(r.x + 30), Math.round(r.y + r.height / 2)]; })()")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=vx, y=vy)
        time.sleep(1.5)
        shot(cdp, f"{out}-edit.png")
        cdp.call("Input.dispatchMouseEvent", type="mousePressed", x=vx, y=vy, button="left", clickCount=1)
        cdp.call("Input.dispatchMouseEvent", type="mouseReleased", x=vx, y=vy, button="left", clickCount=1)
        time.sleep(1)
        cdp.evaluate("document.getElementById('head-edit').click()")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=5, y=890)
        time.sleep(1.5)
        shot(cdp, f"{out}-page.png")
        return 0
    finally:
        browser.kill()
        browser.wait()
        shutil.rmtree(profile, ignore_errors=True)
        server.shutdown()


def shot(cdp, path: str) -> None:
    Path(path).write_bytes(base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
    print(path)


if __name__ == "__main__":
    sys.exit(main())

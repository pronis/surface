"""Check an addon's cockpit panels in a headless cockpit, against the addon's real Python.

    .venv/bin/python cockpit/panelcheck.py <addon folder> [--shot <prefix>] [--json]

For whoever writes a panel (a person, a coding agent, the lane's check, `machine/evals/panel_eval.py`):
it answers "does this panel work" without the box's gateway, its restart or the owner's screen.

It reads the folder's `addon.toml`, imports its `[surface] handlers` modules (so every `@panel`
function is registered, `surface/panels.py`), and serves the cockpit on selftest.py's fake
gateway with the addon's grid panels mounted the way the real cockpit mounts them. A request
`<id>.request` from the page is answered by calling the addon's function in this process, as the
gateway would. Each panel is opened on top of the page, then fails the check on: a script error or
a console error, no answer within the panel's time limit, an error line shown on the panel, an
empty body, an `a2ui-unknown` or `a2ui-error` node (a component the catalogue does not have), or a
`{path}` binding that resolved to nothing. Each button in it is pressed once (twice for a `confirm`
one) and the panel is checked again. Then the socket is dropped while the first button on screen
waits for its answer (a draw, with no button): the panel must draw again within 12 seconds, a cut-off
press must say it may not have happened, and a draw once that note's 10 seconds are up must clear it. A panel that
asks without `Panel.ask` (its own frames) gets only the redraw check. Last, the page is reloaded
and the panel read once more, which is how a value meant to survive a reload is seen to.

A panel keeps its state under `XDG_STATE_HOME`, which points at a throwaway folder here, so a
check never touches the box's own. Headless chrome-headless-shell with a throwaway profile, killed
on exit; nothing reaches the desktop.

Exit 0 when every panel passes, 1 when one fails, 2 when the folder is not an addon. `--json` prints
the whole report (each panel's text before and after each press, and after the reload); otherwise one
line per problem. `--shot <prefix>` writes `<prefix>-<panel>.png`.
"""

from __future__ import annotations

import base64
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path

COCKPIT = Path(__file__).resolve().parent
sys.path.insert(0, str(COCKPIT))
sys.path.insert(0, str(COCKPIT.parent / "src"))
import selftest as st  # noqa: E402

#: How long a panel may take to draw its first answer, and to answer a press.
ANSWER_S = 25

#: What the page is asked about one opened panel: what a person would see in it.
LOOK = """(() => {
  const s = document.querySelector(`section[data-surface="${%(id)s}"]`);
  if (!s) return null;
  const body = s.querySelector(":scope > .panel-body") || s;
  const note = s.querySelector(":scope > .panel-error");
  return {
    text: body.innerText.trim(),
    error: note && !note.hidden ? note.textContent : "",
    unknown: [...s.querySelectorAll(".a2ui-unknown, .a2ui-error")].map((n) => n.dataset.unknownComponent || n.textContent),
    unresolved: [...s.querySelectorAll("[data-unresolved]")].map((n) => n.dataset.unresolved),
    buttons: [...s.querySelectorAll("button[data-action]")].map((b) => ({label: b.textContent, action: b.dataset.action, confirm: b.dataset.confirm === "true"})),
    pending: window.pronisPanel?.all.get(%(id)s)?.pending.size ?? 0,
    busy: !!window.pronisPanel?.all.get(%(id)s)?.busy,
    errors: window.__panelErrors || [],
  };
})()"""

#: A press (or, with no button, a draw) the socket drops before its answer: the panel's answers are swallowed
#: while it asks, then the socket is closed, and the page's reconnect must draw the panel again well before
#: the ask times out, with a cut-off press still saying so. Returns how many asks it held and the action
#: pressed (null: a draw); -1 when no Panel owns the section.
RECONNECT = """(async () => {
  const p = window.pronisPanel.all.get(%(id)s);
  if (!p) return -1;
  const real = p.answered;
  p.answered = () => {};
  // The first button on screen now: an earlier press may have swapped it (Start for Stop, a last row gone).
  const button = document.querySelector(`section[data-surface="${%(id)s}"] button[data-action]`);
  if (button) { button.click(); if (button.dataset.confirm === "true") button.click(); } else p.refresh();
  await new Promise((r) => setTimeout(r, 1500));
  p.answered = real;
  // The fake gateway never finishes a close handshake, so the page is handed the close a dropped link gives.
  for (const s of window.__panelSockets) {
    const closed = s.onclose;
    s.onclose = null;
    s.close();
    closed?.call(s, new CloseEvent("close", { code: 1006 }));
  }
  // Counted after the drop, so a draw of the old socket's finishing during the hold is not taken for the redraw.
  const draws = p.draws;
  return { held: p.pending.size, action: button ? button.dataset.action : null, draws };
})()"""

#: Every console.error and console.warn the page writes, kept for the report; every socket, for RECONNECT.
CATCH = """window.__panelSockets = [];
window.WebSocket = class extends window.WebSocket {
  constructor(...args) { super(...args); window.__panelSockets.push(this); }
};
window.__panelErrors = [];
for (const level of ["error", "warn"]) {
  const real = console[level].bind(console);
  console[level] = (...args) => { window.__panelErrors.push(level + ": " + args.map(String).join(" ")); real(...args); };
}"""


class NotAnAddon(Exception):
    pass


def manifest(folder: Path) -> dict:
    try:
        return tomllib.loads((folder / "addon.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise NotAnAddon(f"{folder}: no readable addon.toml ({exc})") from exc


def load_handlers(folder: Path, data: dict) -> list[str]:
    """Import the addon's `[surface] handlers`, as `addon_seam.load_handlers` does; the names imported."""
    table = data.get("surface") or {}
    for directory in table.get("pythonpath") or ["."]:
        path = str((folder / directory).resolve())
        if path not in sys.path:
            sys.path.append(path)
    names = list(table.get("handlers") or [])
    for name in names:
        importlib.import_module(name)
    return names


def grid_panels(folder: Path, data: dict) -> list[dict]:
    """The `/addons/panels.json` rows for the addon's grid panels, its files served as /addons/<id>/<basename>."""
    rows = []
    for p in data.get("panels") or []:
        if p.get("place", "grid") != "grid":
            continue
        row = {"addon": data.get("id", folder.name), "id": p["id"], "category": p.get("category", ""),
               "title": p.get("title", "")}
        for key in ("html", "js", "css"):
            if p.get(key):
                # Where the box serves it (addon_routes.py): by basename, so two files may not share one.
                served = f"/addons/{row['addon']}/{Path(p[key]).name}"
                if st.EXTRA_FILES.get(served, folder / p[key]) != folder / p[key]:
                    raise NotAnAddon(f"{folder}: two panel files are both served as {served}")
                st.EXTRA_FILES[served] = folder / p[key]
                row[key] = served
        rows.append(row)
    return rows


def answer_requests(message: dict) -> list[dict] | None:
    """The gateway's answer to `<id>.request` for a registered panel, computed in this process."""
    from surface import panels

    kind = str(message.get("type", ""))
    surface = kind.removesuffix(".request")
    if not kind.endswith(".request") or surface not in panels.PANELS:
        return None
    return [{"type": "CUSTOM", "name": f"{surface}.read", "value": panels.answer(surface, message)}]


def settle(cdp, pid: str, since: float) -> dict:
    """The panel's look once it has an answer: nothing pending and no draw running, or the time is up."""
    expr = LOOK % {"id": json.dumps(pid)}
    look = None
    while time.monotonic() - since < ANSWER_S:
        look = cdp.evaluate(expr)
        if look and not look["pending"] and not look["busy"] and (look["text"] or look["error"]):
            return look
        time.sleep(0.2)
    return look or {"text": "", "error": "", "unknown": [], "unresolved": [], "buttons": [], "errors": []}


def problems_in(look: dict, when: str, cut_off: bool = False) -> list[str]:
    """What is wrong with the panel as `look` saw it; `cut_off`: a press the check dropped, whose note is expected."""
    found = []
    if look.get("pending") or look.get("busy"):
        found.append(f"{when}: no answer within {ANSWER_S} s")
    if look["error"] and not (cut_off and "reconnected" in look["error"]):
        found.append(f"{when}: the panel shows an error: {look['error']}")
    elif not look["text"]:
        found.append(f"{when}: the panel shows nothing")
    if look["unknown"]:
        found.append(f"{when}: components the catalogue does not have: {', '.join(map(str, look['unknown']))}")
    if look["unresolved"]:
        found.append(f"{when}: bindings that resolved to nothing: {', '.join(look['unresolved'])}")
    return found


def open_panel(cdp, pid: str) -> None:
    cdp.evaluate(f"window.pronisPanels.open({json.dumps(pid)})")


def check(folder: Path, shot: str | None) -> dict:
    data = manifest(folder)
    report: dict = {"addon": data.get("id", folder.name), "panels": [], "problems": []}
    try:
        report["handlers"] = load_handlers(folder, data)
    except Exception as exc:  # noqa: BLE001 - whatever the addon raises is the finding
        report["problems"].append(f"handlers: the module does not import: {exc.__class__.__name__}: {exc}")
        return report
    rows = grid_panels(folder, data)
    if not rows:
        report["problems"].append("addon.toml has no grid panel ([[panels]] with place = \"grid\")")
        return report
    st.EXTRA_PANELS[:] = rows
    st.EXTRA_ANSWERS[:] = [answer_requests]
    server = st.ThreadingHTTPServer(("127.0.0.1", st.PORT), st.Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = tempfile.mkdtemp(prefix="panelcheck-")
    browser = subprocess.Popen(
        [*st.DIES_WITH_PARENT, st.chrome_binary(), "--headless=old", "--no-sandbox", "--disable-crash-reporter",
         # Software raster, as in selftest.py: swiftshader stalled the page past the 20 s devtools wait.
         "--mute-audio", "--ozone-platform=headless", "--disable-gpu", "--hide-scrollbars",
         "--window-size=1440,900", f"--user-data-dir={profile}",
         f"--remote-debugging-port={st.DEBUG_PORT}",
         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        cdp = st.CDP(st.until(lambda: st.devtools_target(), bool, 20))
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source=CATCH + """
          try { localStorage.setItem("pronis.dawn", new Date().toDateString()); } catch {}
          try { localStorage.setItem("pronis.phase", "dawn"); } catch {}""")
        url = f"http://127.0.0.1:{st.PORT}/?gw=ws://127.0.0.1:{st.PORT}/ws&token=selftest&mode=cockpit"

        def load_page() -> None:
            cdp.call("Page.navigate", url=url)
            wanted = " && ".join(f"!!document.querySelector('section[data-surface=\"{r['id']}\"]')" for r in rows)
            st.until(lambda: cdp.evaluate_across_reload(f"({wanted}) && !!window.pronisPanels"), bool, 20)

        load_page()
        for row in rows:
            pid = row["id"]
            entry: dict = {"id": pid, "presses": []}
            open_panel(cdp, pid)
            look = settle(cdp, pid, time.monotonic())
            entry["text"] = look["text"]
            found = problems_in(look, "opened")
            for button in look["buttons"]:
                at = time.monotonic()
                press = f"""[...document.querySelectorAll('section[data-surface="{pid}"] button[data-action]')]
                  .find((b) => b.dataset.action === {json.dumps(button['action'])})?.click()"""
                cdp.evaluate(press)
                if button["confirm"]:
                    cdp.evaluate(press)
                time.sleep(0.3)
                after = settle(cdp, pid, at)
                entry["presses"].append({"action": button["action"], "text": after["text"]})
                found += problems_in(after, f"after pressing {button['label']!r}")
            at = time.monotonic()
            dropped = cdp.evaluate(RECONNECT % {"id": json.dumps(pid)})
            held, action, draws = ((dropped["held"], dropped["action"], dropped["draws"]) if isinstance(dropped, dict)
                                   else (dropped, None, None))
            if held == -1:
                found.append("no Panel owns this section, so it never draws again on a reconnect")
            # held == 0: the panel asks with its own frames, not Panel.ask; only its redraw is checked below.
            # Well inside the ask's own timeout: the redraw is the reconnect's, not the old ask giving up.
            time.sleep(1)
            again = settle(cdp, pid, at)
            if time.monotonic() - at > 12:
                found.append(f"after a reconnect: drawn again only after {time.monotonic() - at:.0f} s")
            if action and held and "reconnected" not in again["error"]:
                found.append(f"after a reconnect: the cut-off press of {action!r} left no note saying it may not have happened")
            found += problems_in(again, "after a reconnect", cut_off=bool(action))
            if draws is not None:
                # A panel that asks with its own frames holds nothing, so settle cannot wait on it: poll the count.
                drawn = f"window.pronisPanel.all.get({json.dumps(pid)}).draws > {int(draws)}"
                while not cdp.evaluate(drawn) and time.monotonic() - at < 12:
                    time.sleep(0.2)
                if not cdp.evaluate(drawn):
                    found.append("after a reconnect: the panel was never drawn again")
            if action and held:
                # The note stays while it can be read, never for good.
                at = time.monotonic()
                # As if its 10 s had passed: the next draw clears it.
                cdp.evaluate(f"(() => {{ const p = window.pronisPanel.all.get({json.dumps(pid)});"
                             f" p.keptUntil = Date.now(); p.refresh(); }})()")
                later = settle(cdp, pid, at)
                if "reconnected" in later["error"]:
                    found.append("after a reconnect: the cut-off press's note outlived the next redraw")
            if shot:
                rect = cdp.evaluate(f"""(() => {{ const r = document.querySelector('section[data-surface="{pid}"]')
                  .getBoundingClientRect(); return {{x: r.x, y: r.y, w: r.width, h: r.height}}; }})()""")
                png = cdp.call("Page.captureScreenshot", format="png",
                               clip={"x": rect["x"], "y": rect["y"], "width": max(rect["w"], 1),
                                     "height": max(rect["h"], 1), "scale": 1})["data"]
                entry["shot"] = f"{shot}-{pid}.png"
                Path(entry["shot"]).write_bytes(base64.b64decode(png))
            entry["problems"] = found
            report["panels"].append(entry)
        load_page()
        for entry in report["panels"]:
            open_panel(cdp, entry["id"])
            look = settle(cdp, entry["id"], time.monotonic())
            entry["after_reload"] = look["text"]
            entry["problems"] += problems_in(look, "after a reload")
        errors = (cdp.evaluate("window.__panelErrors") or []) + cdp.errors
        # The fake gateway answers only what selftest knows; a core panel's own complaint is not this addon's.
        report["console"] = errors
        report["problems"] += [f"console: {e}" for e in errors if report["addon"] in e or any(r["id"] in e or "panel" in e.lower() for r in rows)]
        for entry in report["panels"]:
            report["problems"] += [f"{entry['id']}: {p}" for p in entry["problems"]]
        return report
    finally:
        browser.kill()
        browser.wait()
        shutil.rmtree(profile, ignore_errors=True)
        server.shutdown()


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    shot = argv[argv.index("--shot") + 1] if "--shot" in argv else None
    if shot in args:
        args.remove(shot)
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    state = tempfile.mkdtemp(prefix="panelcheck-state-")
    os.environ["XDG_STATE_HOME"] = state
    try:
        report = check(Path(args[0]).resolve(), shot)
    except NotAnAddon as exc:
        print(exc, file=sys.stderr)
        return 2
    finally:
        shutil.rmtree(state, ignore_errors=True)
    if "--json" in argv:
        print(json.dumps(report, indent=2))
    else:
        for line in report["problems"]:
            print(line)
        print(f"{report['addon']}: {'FAIL' if report['problems'] else 'ok'}, {len(report['panels'])} panel(s)")
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

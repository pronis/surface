"""The addon-panels leg of selftest.py: an addon's grid panel shows inside its Marketplace details,
and its "Add to dashboard" control, the only thing that puts its panel on a page: switching an addon on never changes the layout.
The control's result (the page, or why nothing moved) is drawn at the control pressed, on the card and in the details, and is
checked in edit mode, on a second press and with the panel lent while GridStack runs. `leg(st, cdp)` is handed selftest's own module
(its fake gateway, `BETA` addon and layout answers) and returns None, or why it failed.

The fake "beta" addon lists a `radar` panel (fixtures/radar); each scenario below loads the page with
a layout document it chose, so the last page has room, is full, or already names the panel.
"""

from __future__ import annotations

import base64
import copy
import json
import tempfile
import time
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "radar"
DESK_DIR = Path(__file__).resolve().parent / "fixtures" / "desk"
DESK = {"addon": "gamma", "id": "desk", "category": "monitor",
        "html": "/addons/gamma/desk.html", "js": "/addons/gamma/desk.js"}
RADAR = {"addon": "beta", "id": "radar", "category": "monitor",
         "html": "/addons/beta/radar.html", "js": "/addons/beta/radar.js"}

#: Where the panel sits before it is lent, to compare with where it is put back.
REMEMBER = """(() => { const s = document.querySelector('section[data-surface="radar"]');
  window.__radar = { s, parent: s.parentNode, before: s.previousSibling, after: s.nextSibling,
    hidden: s.hidden, cls: s.className, style: s.getAttribute("style") }; return !!s.parentNode; })()"""
HOME = """(() => { const r = window.__radar, s = document.querySelector('section[data-surface="radar"]');
  return !!s && s === r.s && s.parentNode === r.parent && s.previousSibling === r.before && s.nextSibling === r.after
    && s.hidden === r.hidden && s.className === r.cls && s.getAttribute("style") === r.style
    && !document.querySelector(".market-own > section"); })()"""
LENT = """(() => { const s = document.querySelector('#market-addons .market-own > section[data-surface="radar"]');
  return s && { opened: s.dataset.opened, shown: !s.hidden && s.getBoundingClientRect().height > 40,
    inDetail: !!s.closest(".market-detail"), above: !!s.closest(".market-own").nextElementSibling?.matches(".market-cols"),
    note: document.querySelector(".market-placed")?.textContent || "" }; })()"""
OFFER = "!!document.querySelector('#market-addons .market-detail .market-add-dashboard')"
#: What the last press said where it was pressed: the line, its role, and whether it holds the focus.
SAID = """(scope) => { const n = document.querySelector(scope + " .market-placed");
  return n && { text: n.textContent, role: n.getAttribute("role"), focused: document.activeElement === n }; }"""
SAID_AT = lambda scope: f"({SAID})({json.dumps(scope)})"  # noqa: E731
CARD, DETAILS = "#market-addons [data-card=beta]", "#market-addons .market-detail"
SHOT = lambda cdp, name: (Path(tempfile.gettempdir()) / f"cockpit-selftest-addon-{name}.png").write_bytes(  # noqa: E731
    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
#: Focus the control, then press it: a click that moved the focus there, as a pointer or Enter does.
PRESS = """(sel) => { const b = document.querySelector(sel); b.focus(); b.click(); }"""
#: A press with no focus() before it: an engine that does not focus a button on click (WebKitGTK on some themes) must still end on the line.
PRESS_COLD = """(sel) => { document.activeElement?.blur(); document.querySelector(sel).click(); }"""
LAST_PAGE = "(() => { const p = window.CockpitLayout.pages.at(-1); return { id: p.id, title: p.title, items: p.items, n: window.CockpitLayout.pages.length }; })()"


def leg(st, cdp) -> str | None:
    url = f"http://127.0.0.1:{st.PORT}/?gw=ws://127.0.0.1:{st.PORT}/ws&token=selftest&mode=cockpit&poll-ms=300"
    st.EXTRA_FILES["/addons/beta/radar.html"] = FIXTURE / "radar.html"
    st.EXTRA_FILES["/addons/beta/radar.js"] = FIXTURE / "radar.js"
    base = st.gate_layout()
    other = next(i["surface"] for i in base["pages"][-1]["items"])  # a surface the page really has

    def with_last(items):
        doc = copy.deepcopy(base)
        doc["pages"][-1]["items"] = items
        return doc

    # A run's progress is watched by the Marketplace leg of selftest.py; here only its end matters,
    # so the fake run finishes on its first poll.
    st.BETA["polls_to_done"] = 1
    room = with_last([{"surface": other, "x": 0, "y": 0, "w": 4, "h": 4}])
    full = with_last([{"surface": other, "x": 0, "y": 0, "w": 12, "h": 12}])
    named = with_last([{"surface": other, "x": 0, "y": 0, "w": 4, "h": 4}, {"surface": "radar", "x": 8, "y": 0, "w": 4, "h": 4}])

    def load(doc, on, served=True) -> str | None:
        st.LAYOUT_ANSWER[0] = doc
        st.BETA.update(on=on, polls=0)
        st.EXTRA_PANELS[:] = [RADAR] if served else []
        cdp.call("Page.navigate", url=url)
        ready = st.until(lambda: cdp.evaluate_across_reload(
            "!!window.pronisPanels && window.CockpitLayout.pages.length > 0 && !!window.CockpitAddons"), bool, 20)
        if not ready:
            return "the page did not load"
        if served and not st.until(lambda: cdp.evaluate("!!document.querySelector('#grid > section[data-surface=radar]')"), bool, 10):
            return "the radar panel was not mounted into the grid"
        # Its script loads after the section: details opened before it listens are never counted as an opening.
        if served and not st.until(lambda: cdp.evaluate("!!document.querySelector('section[data-surface=radar]')?.dataset.opened"), bool, 10):
            return "the radar panel's own script did not run"
        return None

    def open_details() -> None:
        cdp.evaluate("window.pronisPanels.open('marketplace')")
        # The Marketplace opens on the details it was left on: there is no card to press then.
        st.until(lambda: cdp.evaluate(
            "!!document.querySelector('#market-addons .market-detail, #market-addons [data-card=beta] .market-open')"), bool, 10)
        cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-open')?.click()")

    def switch(on: bool) -> str | None:
        """Press the details switch (the warning arms a switch-on first) and wait for the run to finish."""
        del st.addons_change_frames[:]
        st.BETA["polls"] = 0
        for _ in range(2):
            cdp.evaluate("document.querySelector('#market-addons .market-detail .market-switch').click()")
            st.until(lambda: st.addons_change_frames or cdp.evaluate(
                "document.querySelector('#market-addons .market-detail .market-switch')?.title === 'Press again to turn on'"), bool, 5)
            if st.addons_change_frames:
                break
        if not st.addons_change_frames:
            return "the switch sent no addons.change"
        done = st.until(lambda: cdp.evaluate(
            "document.getElementById('market-run').textContent"), lambda v: "done" in v, 20)
        return None if done and "done" in done else f"the run did not finish: {done!r}"

    # -- (a) the details hold the panel, and give it back ------------------------------------------------
    if why := load(named, on=True):
        return why
    # -- freeSpot, the placement rule: each edge a call, no page needed (the page only carries the function)
    cases = [
        ("an empty page takes the corner", [], 12, 4, 4, 12, {"x": 0, "y": 0}),
        ("a hole between two panels", [{"x": 0, "y": 0, "w": 4, "h": 4}, {"x": 8, "y": 0, "w": 4, "h": 4}], 12, 4, 4, 12, {"x": 4, "y": 0}),
        ("a gap too narrow goes below", [{"x": 0, "y": 0, "w": 4, "h": 4}, {"x": 7, "y": 0, "w": 5, "h": 4}], 12, 4, 4, 12, {"x": 0, "y": 4}),
        ("a full fitting page has none", [{"x": 0, "y": 0, "w": 12, "h": 12}], 12, 4, 4, 12, None),
        ("a fitting page too deep to fit has none", [{"x": 0, "y": 0, "w": 12, "h": 10}], 12, 4, 4, 12, None),
        ("a long page always has room below", [{"x": 0, "y": 0, "w": 12, "h": 5}], 12, 4, 4, 0, {"x": 0, "y": 5}),
        ("a long empty page", [], 12, 4, 4, 0, {"x": 0, "y": 0}),
        ("wider than the grid has none", [], 12, 13, 4, 0, None),
    ]
    for words, items, columns, w, h, rows, want in cases:
        got = cdp.evaluate(f"window.CockpitLayout.freeSpot({json.dumps(items)}, {columns}, {w}, {h}, {rows})")
        if got != want:
            return f"freeSpot, {words}: {got} not {want}"

    cdp.evaluate(REMEMBER)
    open_details()
    lent = st.until(lambda: cdp.evaluate(LENT), bool, 10)
    if not lent or lent["opened"] != "1" or not lent["shown"] or not lent["inDetail"] or not lent["above"]:
        return f"opening the addon's details did not show its panel above the page: {lent}"
    cdp.evaluate("""(() => { window.__closes = 0; document.querySelector('section[data-surface="radar"]')
      .addEventListener("pronis:panel-close", () => window.__closes++); })()""")
    # Two catalogue reads redraw the details, as each poll does: the panel must stay, and not be told to open again.
    for _ in range(2):
        cdp.evaluate("window.__detail = document.querySelector('#market-addons .market-detail')")
        st.send_frame(st.PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read",
                      "value": {"addons": st.current_rows()}}).encode(), mask=False)
        if not st.until(lambda: cdp.evaluate(
                "document.querySelector('#market-addons .market-detail') !== window.__detail"), bool, 5):
            return "a catalogue read did not redraw the addon's details, so the redraw check would prove nothing"
    again = cdp.evaluate(LENT)
    if not again or again["opened"] != "1":
        return f"a redraw of the details lost the panel or told it to open again: {again}"
    if closes := cdp.evaluate("window.__closes"):
        return f"a redraw of the details handed the panel back and took it again ({closes} closes)"
    # For the eye: the details with the addon's own panel above its page.
    (Path(tempfile.gettempdir()) / "cockpit-selftest-addon-details.png").write_bytes(
        base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
    cdp.evaluate("document.querySelector('#market-addons .market-back').click()")
    if not st.until(lambda: cdp.evaluate(HOME), bool, 5):
        return "closing the details did not put the panel back in the grid exactly where it was"
    open_details()
    st.until(lambda: cdp.evaluate(LENT), bool, 10)
    cdp.evaluate("window.pronisPanels.close('marketplace')")
    if not st.until(lambda: cdp.evaluate(HOME), bool, 5):
        return "closing the Marketplace did not put the panel back in the grid exactly where it was"
    # A page changed while the panel is lent: it goes back hidden there, and shows again on its own page.
    pages = cdp.evaluate("""(() => { const ps = window.CockpitLayout.pages;
      const home = ps.find((p) => p.items.some((i) => i.surface === "radar"));
      const other = ps.find((p) => p !== home); return home && other && [home.id, other.id]; })()""")
    if not pages:
        return "the layout has no second page to switch to while the panel is lent"
    start = cdp.evaluate("document.body.dataset.mode")
    cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(pages[0])})")  # lent while it shows on its own page
    open_details()
    st.until(lambda: cdp.evaluate(LENT), bool, 10)
    cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(pages[1])})")
    cdp.evaluate("window.pronisPanels.close('marketplace')")
    if not st.until(lambda: cdp.evaluate("document.querySelector('#grid > section[data-surface=radar]')?.hidden"), bool, 5):
        return "a panel lent while the page changed came back showing on a page that does not hold it"
    cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(pages[0])})")
    placed = st.until(lambda: cdp.evaluate("""(() => { const s = document.querySelector('#grid > section[data-surface=radar]');
      return s && !s.hidden && s.getAttribute("gs-x"); })()"""), bool, 5)
    if placed != "8":
        return f"a panel lent while the page changed was not back in its place on its own page: x {placed!r}"
    # On a page without it again: hidden, in its own place in the grid, nothing left in the details.
    cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(pages[1])})")
    back = """(() => { const r = window.__radar, s = document.querySelector('section[data-surface="radar"]');
      return { same: s === r.s, grid: s.parentNode === r.parent, hidden: s.hidden,
        lent: !!document.querySelector(".market-own > section"), mode: document.body.dataset.mode }; })()"""
    ok = lambda v: v and v["same"] and v["grid"] and v["hidden"] and not v["lent"]  # noqa: E731
    if not ok(st.until(lambda: cdp.evaluate(back), ok, 5)):
        return f"a panel lent while the page changed was not hidden in its place on a page without it: {cdp.evaluate(back)}"
    cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(start)})")
    cdp.evaluate(REMEMBER)  # drawn since the first snapshot: its place now is what the switch-off must restore
    open_details()
    st.until(lambda: cdp.evaluate(LENT), bool, 10)
    if why := switch(False):
        return why
    if not st.until(lambda: cdp.evaluate(HOME), bool, 5) or cdp.evaluate("!!document.querySelector('.market-own')"):
        return "switching the addon off left its panel in the details"

    # -- (d) a panel a page already names is not offered, nor placed ----------------------------------------------
    del st.layout_frames[:]
    if why := switch(True):
        return why
    time.sleep(1.0)
    if st.layout_frames or cdp.evaluate("document.querySelector('.market-placed, .market-add-dashboard')"):
        return f"a switch-on changed the layout, or offered a panel a page already names: {st.layout_frames}"
    if not st.until(lambda: cdp.evaluate(LENT), bool, 10):
        return "the switched-on addon's panel did not come back into its details"
    cdp.evaluate("window.pronisPanels.close('marketplace')")
    # A catalogue read landing after the close (a run's last poll) redraws the details, still the shown view
    # inside the closed Marketplace: the panel must stay on the grid.
    cdp.evaluate("window.__detail = document.querySelector('#market-addons .market-detail')")
    st.send_frame(st.PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read",
                  "value": {"addons": st.current_rows()}}).encode(), mask=False)
    st.until(lambda: cdp.evaluate("document.querySelector('#market-addons .market-detail') !== window.__detail"), bool, 5)
    if cdp.evaluate("!!document.querySelector('.market-own > section[data-surface=radar]')"):
        return "a catalogue read after the Marketplace closed took the panel into its hidden details"

    # -- (b) a switch-on leaves the layout alone; "Add to dashboard" places the panel, and it is saved --------
    for words, doc, new_page in (("room", room, False), ("full", full, True)):
        if why := load(doc, on=False, served=False):
            return why
        before = cdp.evaluate(LAST_PAGE)
        buttons = cdp.evaluate("document.querySelectorAll('nav button[data-mode]').length")
        open_details()
        st.until(lambda: cdp.evaluate("!!document.querySelector('#market-addons .market-detail')"), bool, 10)
        st.EXTRA_PANELS[:] = [RADAR]  # the run installs it: the page learns of the panel only now
        del st.layout_frames[:]
        if why := switch(True):
            return f"({words}) {why}"
        if not st.until(lambda: cdp.evaluate(LENT), bool, 10):
            return f"({words}) the switched-on addon's panel did not show in its details"
        time.sleep(1.0)
        if st.layout_frames or cdp.evaluate("window.CockpitLayout.isPlaced('radar')") \
                or cdp.evaluate(LAST_PAGE)["items"] != before["items"]:
            return f"({words}) a switch-on changed the layout on its own: {st.layout_frames}"
        if not cdp.evaluate(OFFER):
            return f"({words}) the details of a switched-on addon with no page for its panel offer no Add to dashboard"
        # For the eye: the details of an addon just switched on, offering to place its panel.
        (Path(tempfile.gettempdir()) / f"cockpit-selftest-addon-offer-{words}.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        # The card offers it too, right after the switch-on.
        cdp.evaluate("document.querySelector('#market-addons .market-back').click()")
        if not st.until(lambda: cdp.evaluate("!!document.querySelector('#market-addons [data-card=beta] .market-add-dashboard')"), bool, 5):
            return f"({words}) the card of the addon just switched on does not offer Add to dashboard"
        if st.layout_frames:
            return f"({words}) the layout was saved before Add to dashboard was pressed: {st.layout_frames}"
        if not new_page:
            # Pressed on the card: its result is drawn there, and the focus moves to it as the button leaves.
            cdp.evaluate(f"({PRESS_COLD})('{CARD} .market-add-dashboard')")
            SHOT(cdp, "card-placed-mouse")
        else:
            cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-open').click()")
            st.until(lambda: cdp.evaluate(LENT), bool, 10)
            cdp.evaluate(f"({PRESS})('#market-addons .market-add-dashboard')")
        saved = st.until(lambda: st.layout_frames[-1:] or None, bool, 10)
        if not saved:
            return f"({words}) Add to dashboard saved no layout"
        last = saved[0]["layout"]["pages"][-1]
        item = next((i for i in last["items"] if i["surface"] == "radar"), None)
        if new_page:
            want = {"surface": "radar", "x": 0, "y": 0, "w": 4, "h": 4}
            if len(saved[0]["layout"]["pages"]) != before["n"] + 1 or item != want or last["title"] != "Beta radar":
                return f"(full) the panel did not get a new last page titled after the addon: {last}"
            strip = cdp.evaluate("[...document.querySelectorAll('nav button[data-mode]')].map((b) => b.textContent.replace(/[0-9]/g, '').trim())")
            if len(strip) != buttons + 1 or "Beta radar" not in strip[-1]:
                return f"(full) the new page has no button on the strip: {strip}"
        else:
            want = {"surface": "radar", "x": 4, "y": 0, "w": 4, "h": 4}
            if len(saved[0]["layout"]["pages"]) != before["n"] or item != want:
                return f"(room) the panel was not put at the first free rectangle of the last page: {item} {last}"
        want = f"Added to the page {last['title']}."
        where = CARD if not new_page else DETAILS
        said = st.until(lambda where=where: cdp.evaluate(SAID_AT(where)), bool, 10)
        if not said or said["text"] != want or said["role"] != "status" or not said["focused"]:
            return f"({words}) the control pressed does not say where the panel went, as a status line holding the focus: {said}"
        if not new_page:  # the details say the same
            cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-open').click()")
            st.until(lambda: cdp.evaluate(LENT), bool, 10)
        note = st.until(lambda: (cdp.evaluate(LENT) or {}).get("note"), bool, 10)
        if note != want:
            return f"({words}) the details do not say where the panel went: {note!r}"
        (Path(tempfile.gettempdir()) / f"cockpit-selftest-addon-placed-{words}.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        if cdp.evaluate(OFFER):
            return f"({words}) the details still offer Add to dashboard for a panel now on a page"
        # -- (e) the saved document, read back after a reload, shows the panel where it was put ----------
        if why := load(saved[0]["layout"], on=True):
            return why
        shown = cdp.evaluate(f"""(() => {{ window.CockpitLayout.switchTo({json.dumps(last["id"])});
          const s = document.querySelector('#grid > section[data-surface="radar"]');
          return s && {{ hidden: s.hidden, x: s.getAttribute("gs-x") || "0", y: s.getAttribute("gs-y") || "0" }}; }})()""")
        if not shown or shown["hidden"] or [int(shown["x"]), int(shown["y"])] != [item["x"], item["y"]]:
            return f"({words}) after a reload the panel is not where it was saved: {shown}"
        cdp.evaluate("window.pronisPanels.close('marketplace')")
        # -- (f) a panel the person took off stays off: a reload with it on no page places nothing and offers it
        del st.layout_frames[:]
        if why := load(doc, on=True):
            return why
        time.sleep(1.0)
        if st.layout_frames or cdp.evaluate("window.CockpitLayout.isPlaced('radar')"):
            return f"({words}) a panel on no page was put back on its own after a reload: {st.layout_frames}"
        open_details()
        if not st.until(lambda: cdp.evaluate(OFFER), bool, 10):
            return f"({words}) a panel the person took off is not offered in the details"
        cdp.evaluate("window.pronisPanels.close('marketplace')")

    # -- (g) the press in edit mode, twice, and with a failed save ---------------------------------------------
    if why := load(room, on=True):
        return why
    open_details()
    if not st.until(lambda: cdp.evaluate(OFFER), bool, 10):
        return "(g) the details of an addon whose panel is on no page offer no Add to dashboard"
    del st.layout_frames[:]
    cdp.evaluate("window.__button = document.querySelector('#market-addons .market-add-dashboard')")
    cdp.evaluate("document.body.dataset.edit = '1'")
    if not st.until(lambda: cdp.evaluate("!!document.getElementById('grid').gridstack"), bool, 5):
        return "(g) edit mode did not start GridStack"
    cdp.evaluate(f"({PRESS})('#market-addons .market-add-dashboard')")
    refusal = "Leave edit mode first, then press Add to dashboard again."
    said = st.until(lambda: cdp.evaluate(SAID_AT(DETAILS)), bool, 5)
    if not said or said["text"] != refusal or said["role"] != "status":
        return f"(g) in edit mode the details do not refuse where the button is: {said}"
    if not cdp.evaluate("document.activeElement?.matches('.market-add-dashboard')"):
        return "(g) the refusal took the focus off the button that was pressed"
    time.sleep(0.5)
    if st.layout_frames or cdp.evaluate("window.CockpitLayout.isPlaced('radar')"):
        return f"(g) a press in edit mode changed the layout: {st.layout_frames}"
    SHOT(cdp, "edit-refusal")
    cdp.evaluate("delete document.body.dataset.edit")
    if not st.until(lambda: cdp.evaluate("!document.querySelector('#grid').gridstack"), bool, 5):
        return "(g) leaving edit mode did not stop GridStack"
    if st.until_none(lambda: cdp.evaluate(SAID_AT(DETAILS)) or None, 5):
        return "(g) the refusal is still drawn after edit mode ended"
    time.sleep(0.6)  # leaving edit mode saves the layout itself (edit.js), apart from the press
    del st.layout_frames[:]
    title = cdp.evaluate(LAST_PAGE)["title"]
    cdp.evaluate(f"({PRESS_COLD})('#market-addons .market-add-dashboard')")
    said = st.until(lambda: cdp.evaluate(SAID_AT(DETAILS)), bool, 5)
    if not said or said["text"] != f"Added to the page {title}." or not said["focused"]:
        return f"(g) the press after edit mode did not say which page: {said}"
    if cdp.evaluate("!!document.querySelector('#market-addons .market-suggest')"):
        return "(g) a lone status line is drawn inside the boxed offer row"
    SHOT(cdp, "details-placed-mouse")
    st.until(lambda: st.layout_frames, bool, 5)  # the save can land after the page has said so
    if len(st.layout_frames) != 1:
        return f"(g) the press after edit mode saved {len(st.layout_frames)} layouts, not one"
    # A press from a button drawn before the panel was placed (a second window, a slow hand): nothing moves, and it says so.
    cdp.evaluate("window.__button.onclick()")
    said = st.until(lambda: cdp.evaluate(SAID_AT(DETAILS)), lambda v: v and v["text"].startswith("Already"), 5)
    if not said or said["text"] != f"Already on the page {title}." or len(st.layout_frames) != 1:
        return f"(g) a second press did not say the panel is already there, or saved again: {said} {len(st.layout_frames)}"
    # The panel taken off its page: the line describing it goes, the button is back.
    cdp.evaluate("""(() => { const p = window.CockpitLayout.pages.at(-1); p.items = p.items.filter((i) => i.surface !== "radar");
      window.CockpitLayout.showPage(document.body.dataset.mode); })()""")
    if not st.until(lambda: cdp.evaluate(OFFER), bool, 5) or cdp.evaluate(SAID_AT(DETAILS)):
        return f"(g) a panel taken off its page kept the line about its placement: {cdp.evaluate(SAID_AT(DETAILS))}"
    # A save the gateway did not take is said, never claimed.
    cdp.evaluate("window.__save = window.CockpitLayout.save; window.CockpitLayout.save = () => false")
    try:
        cdp.evaluate(f"({PRESS})('#market-addons .market-add-dashboard')")
        said = st.until(lambda: cdp.evaluate(SAID_AT(DETAILS)), bool, 5)
        if not said or "could not be sent" not in said["text"] or not said["text"].startswith(f"Added to the page {title}"):
            return f"(g) an unsaved placement was reported as done: {said}"
    finally:
        cdp.evaluate("window.CockpitLayout.save = window.__save")
    # A later save the socket takes makes that line untrue: it goes.
    cdp.evaluate("window.CockpitLayout.save()")
    if st.until_none(lambda: cdp.evaluate(SAID_AT(DETAILS)) or None, 5):
        return "(g) the line about a layout that could not be sent stayed after a later save went out"
    cdp.evaluate("window.pronisPanels.close('marketplace')")

    # -- (i) the other refusals, and the press from the card ----------------------------------------------------
    # The card offers it only right after a switch-on, so the leg switches the addon on as (b) does.
    if why := load(room, on=False, served=False):
        return why
    open_details()
    st.until(lambda: cdp.evaluate("!!document.querySelector('#market-addons .market-detail')"), bool, 10)
    st.EXTRA_PANELS[:] = [RADAR]
    if why := switch(True):
        return f"(i) {why}"
    cdp.evaluate("document.querySelector('#market-addons .market-back').click()")
    if not st.until(lambda: cdp.evaluate(f"!!document.querySelector('{CARD} .market-add-dashboard')"), bool, 10):
        return "(i) the card of an addon just switched on offers no Add to dashboard"
    del st.layout_frames[:]
    cdp.evaluate("document.body.dataset.edit = '1'")
    cdp.evaluate(f"({PRESS_COLD})('{CARD} .market-add-dashboard')")
    said = st.until(lambda: cdp.evaluate(SAID_AT(CARD)), bool, 5)
    if not said or said["text"] != refusal or said["role"] != "status":
        return f"(i) in edit mode the card does not refuse where the button is: {said}"
    if not cdp.evaluate("document.activeElement?.matches('.market-add-dashboard')") or st.layout_frames:
        return f"(i) the card's refusal moved the focus off the button or saved a layout: {st.layout_frames}"
    cdp.evaluate("delete document.body.dataset.edit")
    # Known limit: "no layout read yet" cannot be made real here, as the `doc` placeUnplaced tests is a closure
    # variable of layout.js. Its answer and `CockpitLayout.doc` (read by the note's staleness check) are stubbed,
    # so this checks the words and that the note holds, not placeUnplaced's own branch.
    cdp.evaluate("""(() => { window.__place = window.CockpitLayout.placeUnplaced; window.__doc = window.CockpitLayout.doc;
      window.CockpitLayout.doc = null;
      window.CockpitLayout.placeUnplaced = () => ({ pages: [], sent: false, why: "no-layout", named: [] }); })()""")
    try:
        cdp.evaluate(f"({PRESS_COLD})('{CARD} .market-add-dashboard')")
        said = st.until(lambda: cdp.evaluate(SAID_AT(CARD)), lambda v: v and v["text"].startswith("Your layout"), 5)
        if not said or said["text"] != "Your layout is not loaded yet. Try again in a moment.":
            return f"(i) the card does not say the layout is not loaded: {said}"
    finally:
        cdp.evaluate("window.CockpitLayout.placeUnplaced = window.__place; window.CockpitLayout.doc = window.__doc")
    # The panel's element gone when the button is pressed.
    time.sleep(0.6)  # leaving edit mode saved the layout by itself (edit.js)
    del st.layout_frames[:]
    cdp.evaluate("document.querySelector('#grid > section[data-surface=radar]').remove()")
    cdp.evaluate(f"({PRESS_COLD})('{CARD} .market-add-dashboard')")
    said = st.until(lambda: cdp.evaluate(SAID_AT(CARD)), lambda v: v and v["text"].startswith("Its panel is not loaded"), 5)
    if not said or said["text"] != "Its panel is not loaded yet. Reload the cockpit and try again." or st.layout_frames:
        return f"(i) a press with no panel element does not say so, or saved: {said} {st.layout_frames}"
    # A script's focus after a key (closing the details puts it on the first control) pops no help up.
    cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-open').click()")
    st.until(lambda: cdp.evaluate("!!document.querySelector('#market-addons .market-back')"), bool, 5)
    cdp.key("Tab", "Tab")
    cdp.evaluate("document.querySelector('#market-addons .market-back').click()")
    time.sleep(0.5)
    if cdp.evaluate("!!document.querySelector('#tip.on')"):
        return "(i) closing the details popped a help tip up after a script's focus"
    cdp.evaluate("window.pronisPanels.close('marketplace')")

    # -- (j) two addons just switched on: the notes clear only when they stop being true -----------------------
    if why := load(room, on=False, served=False):
        return why
    st.EXTRA_FILES["/addons/gamma/desk.html"] = DESK_DIR / "desk.html"
    st.EXTRA_FILES["/addons/gamma/desk.js"] = DESK_DIR / "desk.js"
    GAMMA = "#market-addons [data-card=gamma]"
    try:
        for addon, panels in (("beta", [RADAR]), ("gamma", [RADAR, DESK])):
            cdp.evaluate(f"document.querySelector('#market-addons [data-card={addon}] .market-open').click()")
            st.until(lambda: cdp.evaluate("!!document.querySelector('#market-addons .market-detail')"), bool, 10)
            st.EXTRA_PANELS[:] = panels
            if why := switch(True):
                return f"(j) {why}"
            cdp.evaluate("document.querySelector('#market-addons .market-back').click()")
            if not st.until(lambda addon=addon: cdp.evaluate(f"!!document.querySelector('#market-addons [data-card={addon}] .market-add-dashboard')"), bool, 10):
                return f"(j) the card of {addon}, just switched on, offers no Add to dashboard"
        time.sleep(0.6)
        del st.layout_frames[:]
        cdp.evaluate(f"({PRESS_COLD})('{CARD} .market-add-dashboard')")
        first = st.until(lambda: cdp.evaluate(SAID_AT(CARD)), bool, 5)
        if not first or not first["text"].startswith("Added to the page"):
            return f"(j) the first press did not say where the panel went: {first}"
        # A page switch makes the line no less true: it stays, and says the same.
        pages = cdp.evaluate("window.CockpitLayout.pages.map((p) => p.id)")
        cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(pages[0])})")
        time.sleep(0.3)
        kept = cdp.evaluate(SAID_AT(CARD))
        if not kept or kept["text"] != first["text"]:
            return f"(j) a page switch changed or dropped the line about a placed panel: {kept}"
        cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(pages[-1])})")
        # A page switch closes the panel: a person opens it again to press the second addon's button.
        cdp.evaluate("window.pronisPanels.open('marketplace')")
        if not st.until(lambda: cdp.evaluate(f"document.querySelector('{GAMMA} .market-body')?.checkVisibility()"), bool, 5):
            return "(j) the Marketplace did not open again after the page switch"
        # The second press lands its panel on the page shown, and the layout event that fires mid-press must not redraw the first
        # card's line away (dropStaleNotes answers false): focus ends on the second's line, the first stays.
        cdp.evaluate("window.__save = window.CockpitLayout.save; window.CockpitLayout.save = () => false")
        try:
            cdp.evaluate(f"({PRESS_COLD})('{GAMMA} .market-add-dashboard')")
            second = st.until(lambda: cdp.evaluate(SAID_AT(GAMMA)), bool, 5)
            if not second or "could not be sent" not in second["text"] or not second["focused"]:
                return f"(j) the second press did not end on its own unsent line: {second}"
            lost = cdp.evaluate(SAID_AT(CARD))
            if not lost or lost["text"] != first["text"]:
                return f"(j) pressing the second addon dropped the first one's line: {lost}"
            # The unsent line holds across a page switch too.
            cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(pages[0])})")
            time.sleep(0.3)
            if "could not be sent" not in ((cdp.evaluate(SAID_AT(GAMMA)) or {}).get("text") or ""):
                return "(j) a page switch dropped the line about a layout that was not sent"
        finally:
            cdp.evaluate("window.CockpitLayout.save = window.__save")
        cdp.evaluate("window.CockpitLayout.save()")
        if st.until_none(lambda: cdp.evaluate(SAID_AT(GAMMA)) or None, 5):
            return "(j) the unsent line stayed after a later save went out"
        # The focused line is gone: focus goes to its card's open button, not to the page.
        if not cdp.evaluate(f"document.activeElement === document.querySelector('{GAMMA} .market-open')"):
            return "(j) the focused line was dropped and focus did not move to its card's open button"
        if not cdp.evaluate(SAID_AT(CARD)):
            return "(j) a later save dropped the first addon's line, which is still true"
    finally:
        st.GAMMA_ON[0] = False
        st.EXTRA_PANELS[:] = []
    cdp.evaluate("window.pronisPanels.close('marketplace')")

    # -- (h) a panel lent while GridStack runs: edit mode, then out of it, leaves the grid working --------------
    if why := load(named, on=True):
        return why
    home = cdp.evaluate("window.CockpitLayout.pages.find((p) => p.items.some((i) => i.surface === 'radar')).id")
    cdp.evaluate(f"window.CockpitLayout.switchTo({json.dumps(home)})")
    cdp.evaluate("window.__errors = []; addEventListener('error', (e) => window.__errors.push(String(e.message)));"
                 " addEventListener('unhandledrejection', (e) => window.__errors.push(String(e.reason)))")
    cdp.evaluate("document.body.dataset.edit = '1'")
    if not st.until(lambda: cdp.evaluate("!!document.getElementById('grid').gridstack"), bool, 5):
        return "(h) edit mode did not start GridStack"
    open_details()
    if not st.until(lambda: cdp.evaluate(LENT), bool, 10):
        return "(h) the panel was not lent to the details in edit mode"
    cdp.evaluate("delete document.body.dataset.edit")
    cdp.evaluate("document.querySelector('#market-addons .market-back').click()")
    GRID = """(() => { const s = document.querySelector('#grid > section[data-surface=radar]');
      return { grid: !!document.getElementById('grid').gridstack, back: !!s, x: s?.getAttribute('gs-x'), hidden: s?.hidden,
        lent: !!document.querySelector('.market-own > section'), errors: window.__errors }; })()"""
    ok = lambda v: v and not v["grid"] and v["back"] and v["x"] == "8" and not v["hidden"] and not v["lent"] and not v["errors"]  # noqa: E731
    if not ok(st.until(lambda: cdp.evaluate(GRID), ok, 5)):
        return f"(h) after edit mode ended with the panel lent, the grid is not as it was: {cdp.evaluate(GRID)}"
    cdp.evaluate("document.body.dataset.edit = '1'")
    editable = """(() => { const g = document.getElementById('grid').gridstack; const s = document.querySelector('#grid > section[data-surface=radar]');
      return g && { nodes: g.engine.nodes.length, radar: !!g.engine.nodes.find((n) => n.el === s), errors: window.__errors }; })()"""
    ok = lambda v: v and v["radar"] and not v["errors"]  # noqa: E731
    if not ok(st.until(lambda: cdp.evaluate(editable), ok, 5)):
        return f"(h) edit mode entered again does not hold the panel in GridStack: {cdp.evaluate(editable)}"
    cdp.evaluate("delete document.body.dataset.edit")
    cdp.evaluate("window.pronisPanels.close('marketplace')")
    st.until(lambda: cdp.evaluate(GRID), lambda v: v and not v["grid"], 5)

    # -- (k) a redraw gives the focus back to the same chip button, not the card's first chip -------------------
    # The card of a failed run shows the non-focusable "new" chip before its "Log" button, both `chip …`: the focus a redraw restores
    # must be keyed by the button's own class, or it lands on the span (and so on the page) at the next poll.
    if why := load(room, on=True):
        return why
    cdp.evaluate("window.pronisPanels.open('marketplace')")
    st.until(lambda: cdp.evaluate(f"!!document.querySelector('{CARD} .market-switch')"), bool, 10)
    cdp.evaluate(f"({PRESS})('{CARD} .market-switch')")
    if not st.until(lambda: cdp.evaluate("document.getElementById('market-run').textContent"), lambda v: "done" in v, 20):
        return "(k) the switch-off on the card did not finish"
    failed_read = {"addons": st.current_rows(), "run": {"addons": {"state": "failed", "error": "apply exited 1"},
                                                         "companions": {"state": "idle", "error": None}}}
    st.send_frame(st.PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read", "value": failed_read}).encode(), mask=False)
    LOG = f"{CARD} .market-log"
    if not st.until(lambda: cdp.evaluate(f"!!document.querySelector('{LOG}')"), bool, 5):
        return "(k) the card of a failed run shows no Log button"
    if not cdp.evaluate(f"document.querySelector('{CARD} .chip') !== document.querySelector('{LOG}')"
                        f" && !!document.querySelector('{CARD} .market-new')"):
        return "(k) the card does not draw the new chip before Log, so the check would prove nothing"
    for _ in range(2):
        cdp.evaluate(f"document.querySelector('{LOG}').focus(); window.__log = document.querySelector('{LOG}')")
        st.send_frame(st.PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read", "value": failed_read}).encode(), mask=False)
        if not st.until(lambda: cdp.evaluate(f"document.querySelector('{LOG}') !== window.__log"), bool, 5):
            return "(k) a catalogue read did not redraw the card, so the focus check would prove nothing"
        if not cdp.evaluate(f"document.activeElement === document.querySelector('{LOG}')"):
            return ("(k) a redraw took the focus off the Log button: "
                    + str(cdp.evaluate("document.activeElement?.tagName + '.' + document.activeElement?.className")))
    st.BETA.update(on=True, polls=0)
    cdp.evaluate("window.pronisPanels.close('marketplace')")

    # -- (l) real Tab reaches the card's Add to dashboard after a switch-on --------------------------------------
    if why := load(room, on=False):
        return why
    cdp.evaluate("window.pronisPanels.open('marketplace')")
    st.until(lambda: cdp.evaluate(f"!!document.querySelector('{CARD} .market-switch')"), bool, 10)
    del st.addons_change_frames[:]
    for _ in range(2):  # the warning arms the first press
        cdp.evaluate(f"document.querySelector('{CARD} .market-switch').click()")
        if st.until(lambda: list(st.addons_change_frames), bool, 1.5):
            break
    if not st.until(lambda: cdp.evaluate("document.getElementById('market-run').textContent"), lambda v: "done" in v, 20) \
            or not st.until(lambda: cdp.evaluate(f"!!document.querySelector('{CARD} .market-add-dashboard')"), bool, 10):
        return "(l) the switch-on on the card did not finish with an Add to dashboard offer"
    cdp.evaluate(f"document.querySelector('{CARD} .market-switch').focus()")
    path = []
    for _ in range(12):
        for kind in ("rawKeyDown", "keyUp"):
            cdp.call("Input.dispatchKeyEvent", type=kind, key="Tab", code="Tab", windowsVirtualKeyCode=9)
        path.append(cdp.evaluate("document.activeElement?.tagName + '.' + document.activeElement?.className"))
        if "market-add-dashboard" in path[-1]:
            break
    else:
        return f"(l) Tab from the switch never reached Add to dashboard: {path}"
    st.BETA.update(on=True, polls=0)
    cdp.evaluate("window.pronisPanels.close('marketplace')")

    # The fake gateway goes back to what every other leg expects.
    st.LAYOUT_ANSWER[0] = st.TEST_LAYOUT
    st.BETA.update(on=True, polls=0, polls_to_done=3)
    st.EXTRA_PANELS[:] = []
    return None

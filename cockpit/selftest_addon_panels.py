"""The addon-panels leg of selftest.py: an addon's grid panel shows inside its Marketplace details,
and its "Add to dashboard" control, the only thing that puts its panel on a page: switching an addon on never changes the layout. `leg(st, cdp)` is handed selftest's own module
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
LAST_PAGE = "(() => { const p = window.CockpitLayout.pages.at(-1); return { id: p.id, title: p.title, items: p.items, n: window.CockpitLayout.pages.length }; })()"


def leg(st, cdp) -> str | None:
    url = f"http://127.0.0.1:{st.PORT}/?gw=ws://127.0.0.1:{st.PORT}/ws&token=selftest&mode=cockpit"
    st.EXTRA_FILES["/addons/beta/radar.html"] = FIXTURE / "radar.html"
    st.EXTRA_FILES["/addons/beta/radar.js"] = FIXTURE / "radar.js"
    base = st.gate_layout()
    other = next(i["surface"] for i in base["pages"][-1]["items"])  # a surface the page really has

    def with_last(items):
        doc = copy.deepcopy(base)
        doc["pages"][-1]["items"] = items
        return doc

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
        return None

    def open_details() -> None:
        cdp.evaluate("window.pronisPanels.open('marketplace')")
        st.until(lambda: cdp.evaluate("!!document.querySelector('#market-addons [data-card=beta] .market-open')"), bool, 10)
        cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-open').click()")

    def switch(on: bool) -> str | None:
        """Press the details switch (the warning arms a switch-on first) and wait for the run to finish."""
        del st.addons_change_frames[:]
        st.BETA["polls"] = 0
        for _ in range(2):
            cdp.evaluate("document.querySelector('#market-addons .market-detail .market-switch').click()")
            if st.until(lambda: list(st.addons_change_frames), bool, 1.5 if on else 5):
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
        cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-open').click()")
        st.until(lambda: cdp.evaluate(LENT), bool, 10)
        cdp.evaluate("document.querySelector('#market-addons .market-add-dashboard').click()")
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
        note = st.until(lambda: (cdp.evaluate(LENT) or {}).get("note"), bool, 10)
        if note != f"Added to the page {last['title']}.":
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

    # The fake gateway goes back to what every other leg expects.
    st.LAYOUT_ANSWER[0] = st.TEST_LAYOUT
    st.BETA.update(on=True, polls=0)
    st.EXTRA_PANELS[:] = []
    return None

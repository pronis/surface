"""The layout document's contract: what is stored, and what is refused.

The page writes this file, so every case here is something a browser could
send. A rejection has to be a rejection and not a silently clamped value: a
layout that half-arrives is worse than one that never did, because the owner
would be looking at a page that is not the one they arranged.
"""

from __future__ import annotations

import json

import pytest

from surface import layout


def fits() -> dict:
    """A page that fits the window: twelve rows, nothing past them."""
    return {
        "version": 1,
        "columns": 12,
        "pages": [{
            "id": "cockpit", "title": "Cockpit", "rows": 12, "cellHeight": 38,
            "items": [
                {"surface": "talk", "x": 0, "y": 0, "w": 6, "h": 12},
                {"surface": "activity", "x": 6, "y": 0, "w": 6, "h": 12},
            ],
        }],
    }


def long_page() -> dict:
    """A page as long as its content — the Board's shape, and a wanted one."""
    return {
        "version": 1,
        "columns": 12,
        "pages": [{
            "id": "board", "title": "Board", "rows": 0, "cellHeight": 38,
            "items": [
                {"surface": "band-running", "x": 0, "y": 0, "w": 12, "h": 1},
                {"surface": "system", "x": 0, "y": 1, "w": 3, "h": 6},
                {"surface": "trail", "x": 0, "y": 90, "w": 6, "h": 5},
            ],
        }],
    }


def test_a_text_box_keeps_its_words(store):
    """A text box's heading and sentence are the item's, not the markup's."""
    document = long_page()
    document["pages"][0]["items"][0].update(title="Running", subtitle="and whether it is up")
    written = layout.write(document)
    band = written["pages"][0]["items"][0]
    assert (band["title"], band["subtitle"]) == ("Running", "and whether it is up")
    # Every other item stays as it was: the words are optional, not defaulted in.
    assert "title" not in written["pages"][0]["items"][1]
    assert layout.read() == written


def test_descriptions_are_kept_per_surface(store):
    """A panel's description is the document's, keyed by surface; "" is a
    description the owner cleared, kept rather than dropped."""
    document = fits()
    document["descriptions"] = {"talk": "Where you talk to the box", "activity": ""}
    written = layout.write(document)
    assert written["descriptions"] == {"talk": "Where you talk to the box", "activity": ""}
    assert "descriptions" not in layout.validate(fits())
    assert layout.read() == written


def test_page_description_is_kept(store):
    """A page's description rides on the page; absent stays absent."""
    document = fits()
    document["pages"][0]["description"] = "Where the day starts"
    written = layout.write(document)
    assert written["pages"][0]["description"] == "Where the day starts"
    assert "description" not in layout.validate(fits())["pages"][0]
    assert layout.read() == written


def test_page_description_is_refused_past_the_ceiling(store):
    document = fits()
    document["pages"][0]["description"] = "x" * (layout.DESCRIPTION + 1)
    with pytest.raises(layout.LayoutError):
        layout.validate(document)
    document["pages"][0]["description"] = 3
    with pytest.raises(layout.LayoutError):
        layout.validate(document)


@pytest.fixture
def store(tmp_path, monkeypatch):
    target = tmp_path / "cockpit-layout.json"
    monkeypatch.setenv("PRONIS_COCKPIT_LAYOUT", str(target))
    return target


def test_round_trip(store):
    written = layout.write(fits())
    assert store.is_file()
    assert layout.read() == written
    assert written["pages"][0]["items"][0]["surface"] == "talk"


def test_absent_file_is_not_an_error(store):
    assert layout.read() == {}


def test_a_long_page_keeps_its_far_panel(store):
    """rows: 0 means no floor to fall through — the panel at row 90 stays put."""
    written = layout.write(long_page())
    assert written["pages"][0]["rows"] == 0
    assert written["pages"][0]["items"][-1]["y"] == 90


def test_a_fitted_page_keeps_a_panel_below_its_rows(store):
    """rows sizes the cells, never a floor: a panel put below the window scrolls."""
    document = fits()
    document["pages"][0]["items"][0].update(y=11, h=6)
    written = layout.write(document)
    assert written["pages"][0]["rows"] == 12
    assert written["pages"][0]["items"][0]["y"] + written["pages"][0]["items"][0]["h"] == 17


def test_write_is_atomic(store):
    layout.write(fits())
    assert not list(store.parent.glob("*.tmp"))
    assert json.loads(store.read_text())["pages"][0]["id"] == "cockpit"


def broken(mutate) -> dict:
    document = fits()
    mutate(document)
    return document


@pytest.mark.parametrize("mutate, why", [
    (lambda d: d.update(pages=[]), "no pages"),
    (lambda d: d.update(pages="cockpit"), "pages is not a list"),
    (lambda d: d.update(columns=24), "a different grid width"),
    (lambda d: d["pages"][0].update(id="../../etc/passwd"), "an id that is a path"),
    (lambda d: d["pages"][0].update(id=""), "an empty id"),
    (lambda d: d["pages"].append(dict(d["pages"][0])), "two pages with one id"),
    (lambda d: d["pages"][0].update(title=""), "no title"),
    (lambda d: d["pages"][0].update(rows=-1), "a negative row count"),
    (lambda d: d["pages"][0].update(rows=10_000), "more rows than a page can have"),
    (lambda d: d["pages"][0].update(rows=True), "a boolean where a count belongs"),
    (lambda d: d["pages"][0].update(cellHeight=0), "a zero cell height"),
    (lambda d: d["pages"][0].update(items={}), "items that are not a list"),
    (lambda d: d["pages"][0]["items"][0].update(surface="../secret"), "a surface that is a path"),
    (lambda d: d["pages"][0]["items"][1].update(surface="talk"), "one surface placed twice"),
    (lambda d: d["pages"][0]["items"][0].update(x=11, w=6), "a panel off the right edge"),
    (lambda d: d["pages"][0]["items"][0].update(w=0), "a panel with no width"),
    (lambda d: d["pages"][0]["items"][0].update(x=1.5), "a fractional coordinate"),
    (lambda d: d["pages"][0]["items"][0].update(x="0"), "a coordinate as a string"),
    (lambda d: d["pages"][0]["items"].append("talk"), "an item that is not an object"),
    (lambda d: d["pages"][0]["items"][1].update(x=5), "two panels sharing a column"),
    (lambda d: d["pages"][0]["items"].append(
        {"surface": "trust", "x": 0, "y": 0, "w": 1, "h": 1}), "a panel dropped on another"),
    (lambda d: d["pages"][0]["items"][0].update(title=["Running"]), "a title that is not text"),
    (lambda d: d["pages"][0]["items"][0].update(title="x" * 65), "a title past its ceiling"),
    (lambda d: d["pages"][0]["items"][0].update(subtitle="x" * 161), "a sentence past its ceiling"),
    (lambda d: d.update(descriptions=["talk"]), "descriptions that are not a map"),
    (lambda d: d.update(descriptions={"../x": "y"}), "a description keyed by a path"),
    (lambda d: d.update(descriptions={"talk": 3}), "a description that is not text"),
    (lambda d: d.update(descriptions={"talk": "x" * 241}), "a description past its ceiling"),
])
def test_refused(store, mutate, why):
    with pytest.raises(layout.LayoutError):
        layout.write(broken(mutate))
    assert not store.exists(), f"refusing {why} still wrote the file"


def test_too_large_is_refused(store):
    document = fits()
    document["pages"][0]["title"] = "x"  # the bulk goes in items, not one long field
    document["pages"] = [
        {"id": f"page-{i}", "title": f"Page {i}", "rows": 12, "cellHeight": 38,
         "items": [{"surface": f"surface-{j}", "x": 0, "y": 0, "w": 1, "h": 1} for j in range(1)]}
        for i in range(4000)
    ]
    with pytest.raises(layout.LayoutError):
        layout.write(document)


def test_a_stored_file_too_large_is_refused(store):
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("{" + " " * (layout.MAX_BYTES + 1) + "}")
    with pytest.raises(layout.LayoutError):
        layout.read()


def test_a_stored_file_that_is_not_json_is_refused(store):
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("not json")
    with pytest.raises(layout.LayoutError):
        layout.read()


def test_promoting_keeps_band_words_and_every_shipped_surface():
    """cockpit/promote_layout.py copies the owner's arrangement over the shipped
    one; a band's words and a surface the owner never placed must survive it."""
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "promote_layout", Path(__file__).parents[1] / "cockpit" / "promote_layout.py")
    promote = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(promote)
    shipped = {"pages": [{"id": "board", "items": [
        {"surface": "band-x", "title": "Running", "x": 0, "y": 0, "w": 12, "h": 1},
        {"surface": "page", "x": 4, "y": 1, "w": 4, "h": 5}]}]}
    stored = {"pages": [{"id": "board", "items": [
        {"surface": "band-x", "x": 0, "y": 3, "w": 6, "h": 1}]}]}
    items = promote.promote(stored, shipped)["pages"][0]["items"]
    assert items[0] == {"surface": "band-x", "title": "Running", "x": 0, "y": 3, "w": 6, "h": 1}
    assert items[1] == {"surface": "page", "x": 0, "y": 4, "w": 4, "h": 5}


def test_promoting_a_layout_without_a_board_drops_what_it_never_placed():
    """The owner deleted the board: its tiles stay off the shipped layout rather
    than bringing the page back, and a page keeps its shipped description."""
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "promote_layout", Path(__file__).parents[1] / "cockpit" / "promote_layout.py")
    promote = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(promote)
    shipped = {"pages": [
        {"id": "home", "description": "Where the day starts.", "items": [
            {"surface": "dawn", "x": 0, "y": 0, "w": 4, "h": 4}]},
        {"id": "board", "items": [{"surface": "page", "x": 0, "y": 0, "w": 4, "h": 5}]}]}
    stored = {"pages": [{"id": "home", "items": [
        {"surface": "dawn", "x": 0, "y": 0, "w": 6, "h": 4}]}]}
    doc = promote.promote(stored, shipped)
    assert [p["id"] for p in doc["pages"]] == ["home"]
    assert doc["pages"][0]["items"] == [{"surface": "dawn", "x": 0, "y": 0, "w": 6, "h": 4}]
    assert doc["pages"][0]["description"] == "Where the day starts."


@pytest.mark.parametrize("name", ["layout-default.json", "fixtures/layout-gate.json"])
def test_the_shipped_layout_is_valid_and_places_only_real_panels(name):
    """The browser gate serves its own fixture, so this is what grades the
    file every fresh profile actually opens on (and the fixture beside it)."""
    import re
    from pathlib import Path
    cockpit = Path(__file__).parents[1] / "cockpit"
    doc = layout.validate(json.loads((cockpit / name).read_text()))
    placed = {i["surface"] for p in doc["pages"] for i in p["items"]}
    assert placed, "the layout places nothing"
    real = set(re.findall(r'data-surface="([a-z0-9-]+)"', (cockpit / "index.html").read_text()))
    # A `text-<id>` box is built by layout.js, so it has no line in index.html.
    # The gate fixture also places the prospects addon's panel, which addons.js mounts from the addon's own files.
    addon = {"prospects"} if name.endswith("layout-gate.json") else set()
    missing = {s for s in placed if not s.startswith("text-")} - real - addon
    assert not missing, sorted(missing)


def test_every_panel_has_a_category_the_add_picker_lists():
    """The add picker groups panels by their section's `data-category`; one
    without it, or with a name edit.js's CATEGORIES lacks, lands in a stray group.
    Text boxes (`h2.band`) are not panels; the Messages dialog is the messages addon's, not core's."""
    import re
    from pathlib import Path
    cockpit = Path(__file__).parents[1] / "cockpit"
    html = (cockpit / "index.html").read_text()
    tags = re.findall(r'<section\b[^>]*\bdata-surface="([a-z0-9-]+)"[^>]*>', html)
    sections = {s: re.search(rf'<section\b[^>]*\bdata-surface="{s}"[^>]*>', html).group(0) for s in tags}
    assert "messages" not in sections
    assert len(sections) > 30, sorted(sections)
    listed = re.search(r"const CATEGORIES = \[([^\]]*)\]", (cockpit / "edit.js").read_text())
    assert listed, "edit.js has no CATEGORIES list"
    known = set(re.findall(r'"([^"]+)"', listed.group(1)))
    assert len(known) >= 5, known
    category = {s: (re.search(r'data-category="([^"]+)"', tag) or [None, None])[1] for s, tag in sections.items()}
    stray = {s: c for s, c in category.items() if c not in known}
    assert not stray, stray


def test_a_surface_no_page_defines_is_accepted_here():
    """An addon panel placed on a page stays valid whether or not the addon is enabled:
    hiding the disabled one is the cockpit's job (layout.js), never a validation error."""
    document = fits()
    document["pages"][0]["items"][1]["surface"] = "prospects-addon-panel"
    assert layout.validate(document)["pages"][0]["items"][1]["surface"] == "prospects-addon-panel"

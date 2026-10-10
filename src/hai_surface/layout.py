"""The cockpit's layout: which panels are on which page, and where.

The page used to carry this in CSS — five `grid-template-areas` blocks and a
`data-modes` attribute per panel — so changing what a page holds was a code
edit. It is a document now, and the owner rearranges it from the page itself
(`cockpit/LAYOUT.md`). That document has to outlive the browser profile it was
edited in and reach the other box, so it lives on disk here rather than in
`localStorage`, and the page reads and writes it over the socket it already
holds.

It is the owner's own arrangement, not an event: like a vault note and a voice
transcript, it is answered only to the client that asked, is never broadcast,
and never enters the session log.

What arrives from the page is untrusted — the window is the owner's, but the
document is written straight to disk, so every field is checked here rather
than at the call site: the shape, the size, the ids, and every coordinate
inside the grid. The path is fixed in this module and never comes from the
message, so there is nothing to traverse.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

#: Beside the token this sidecar already reads, because the layout is
#: configuration the owner edits and expects to find by hand.
DEFAULT_PATH = "~/.config/hai/cockpit-layout.json"
#: Five pages of a couple of dozen panels is a few KB; past this something is
#: wrong with the caller, not with the layout.
MAX_BYTES = 256 * 1024
#: The page's own grid, and the ceiling every coordinate is checked against.
COLUMNS = 12
#: A page longer than this is a scroll with no end; it is a sanity bound, not a
#: layout opinion — a long page (`rows: 0`) is a wanted shape.
MAX_ROWS = 400
ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
#: A text box's heading and its sentence — the same ceilings a page title has,
#: and one line of prose under it.
TEXT_TITLE = 64
TEXT_SUBTITLE = 160
#: A panel's description: the tooltip on its heading, a sentence or two.
DESCRIPTION = 240


class LayoutError(ValueError):
    """The document is not a layout this page can render."""


def path() -> Path:
    return Path(os.environ.get("HAI_COCKPIT_LAYOUT") or DEFAULT_PATH).expanduser()


def read() -> dict:
    """The stored layout, or `{}` when the owner has never rearranged anything.

    An absent file is the normal case and is not an error: the page falls back
    to `layout-default.json`, which is the arrangement shipped with it.
    """
    target = path()
    if not target.is_file():
        return {}
    if target.stat().st_size > MAX_BYTES:
        raise LayoutError(
            f"{target} is {target.stat().st_size // 1024} KB — too large to be a layout")
    try:
        stored = json.loads(target.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise LayoutError(f"{target} is not JSON: {exc}") from exc
    return validate(stored)


def write(document: object) -> dict:
    """Validate, then replace the file whole.

    Written to a temporary name and moved, the way `observe.py` writes its
    snapshot: the page reads this file on connect, and half of one is a parse
    error in the browser rather than a stale-but-valid layout.
    """
    checked = validate(document)
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(checked, indent=1), encoding="utf-8")
    tmp.replace(target)
    return checked


def validate(document: object) -> dict:
    """The whole contract, in one place, raising on the first thing that is wrong."""
    if not isinstance(document, dict):
        raise LayoutError("a layout is an object")
    encoded = json.dumps(document)
    if len(encoded.encode()) > MAX_BYTES:
        raise LayoutError(f"layout is {len(encoded) // 1024} KB — too large")
    pages = document.get("pages")
    if not isinstance(pages, list) or not pages:
        raise LayoutError("a layout has at least one page")
    columns = document.get("columns", COLUMNS)
    if columns != COLUMNS:
        raise LayoutError(f"the grid is {COLUMNS} columns wide, not {columns!r}")
    seen: set[str] = set()
    checked = {
        "version": 1,
        "columns": COLUMNS,
        "pages": [_page(page, seen) for page in pages],
    }
    descriptions = _descriptions(document.get("descriptions"))
    if descriptions:
        checked["descriptions"] = descriptions
    return checked


def _descriptions(value: object) -> dict:
    """What each panel is for, by surface: per panel, not per placement, so a
    panel reads the same on every page it is put on (cockpit/LAYOUT.md)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise LayoutError("descriptions map a surface to its sentence")
    for surface, text in value.items():
        if not ID.match(surface):
            raise LayoutError(f"description for {surface!r}: not a surface name")
        if not isinstance(text, str) or len(text) > DESCRIPTION:
            raise LayoutError(
                f"description for {surface}: text of {DESCRIPTION} characters or fewer")
    return dict(value)


def _page(page: object, seen: set[str]) -> dict:
    if not isinstance(page, dict):
        raise LayoutError("a page is an object")
    page_id = page.get("id")
    if not isinstance(page_id, str) or not ID.match(page_id):
        raise LayoutError(f"page id {page_id!r} is not a name")
    if page_id in seen:
        raise LayoutError(f"two pages called {page_id!r}")
    seen.add(page_id)
    title = page.get("title", page_id)
    if not isinstance(title, str) or not title.strip() or len(title) > 64:
        raise LayoutError(f"page {page_id}: title is a short line of text")
    # rows 0 is the long page — as tall as its content, scrolled, the Board's
    # shape — and is deliberately as valid as a row count that fits the window.
    rows = page.get("rows", 0)
    if not isinstance(rows, int) or isinstance(rows, bool) or not 0 <= rows <= MAX_ROWS:
        raise LayoutError(f"page {page_id}: rows is 0 (a long page) or up to {MAX_ROWS}")
    cell = page.get("cellHeight", 38)
    if not isinstance(cell, int) or isinstance(cell, bool) or not 8 <= cell <= 400:
        raise LayoutError(f"page {page_id}: cellHeight is a pixel height")
    items = page.get("items")
    if not isinstance(items, list):
        raise LayoutError(f"page {page_id}: items is a list")
    placed: set[str] = set()
    checked = [_item(item, page_id, rows, placed) for item in items]
    # Two panels on the same cell would paint one on top of the other with no
    # way to reach the one underneath, which is a layout nobody can edit their
    # way out of from inside the page that is covering the controls.
    taken: set[tuple[int, int]] = set()
    for item in checked:
        for x in range(item["x"], item["x"] + item["w"]):
            for y in range(item["y"], item["y"] + item["h"]):
                if (x, y) in taken:
                    raise LayoutError(
                        f"page {page_id}/{item['surface']}: sits on top of another panel"
                    )
                taken.add((x, y))
    out = {"id": page_id, "title": title, "rows": rows, "cellHeight": cell, "items": checked}
    # What the page is for, shown on its tab: on the page rather than in
    # `descriptions`, whose keys are surfaces and a page id can be one too.
    description = page.get("description")
    if description is not None:
        if not isinstance(description, str) or len(description) > DESCRIPTION:
            raise LayoutError(
                f"page {page_id}: description is text of {DESCRIPTION} characters or fewer")
        out["description"] = description
    return out


def _item(item: object, page_id: str, rows: int, placed: set[str]) -> dict:
    if not isinstance(item, dict):
        raise LayoutError(f"page {page_id}: an item is an object")
    surface = item.get("surface")
    if not isinstance(surface, str) or not ID.match(surface):
        raise LayoutError(f"page {page_id}: surface {surface!r} is not a name")
    if surface in placed:
        raise LayoutError(f"page {page_id}: {surface} placed twice")
    placed.add(surface)
    box = {}
    for key, ceiling in (("x", COLUMNS), ("y", MAX_ROWS), ("w", COLUMNS), ("h", MAX_ROWS)):
        value = item.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= ceiling:
            raise LayoutError(f"page {page_id}/{surface}: {key} is a whole number of cells")
        box[key] = value
    if box["w"] < 1 or box["h"] < 1:
        raise LayoutError(f"page {page_id}/{surface}: a panel is at least one cell")
    if box["x"] + box["w"] > COLUMNS:
        raise LayoutError(f"page {page_id}/{surface}: runs off the right of the grid")
    # Only a page that fits the window has a floor to fall through; a long page
    # is as tall as whatever was put on it.
    if rows and box["y"] + box["h"] > rows:
        raise LayoutError(f"page {page_id}/{surface}: runs past the page's {rows} rows")
    # A text box's own words (cockpit/LAYOUT.md): optional on every item, since
    # only the `h2.band` surfaces render them, and short — a heading and one
    # sentence, not a place to store a document.
    words = {}
    for key, limit in (("title", TEXT_TITLE), ("subtitle", TEXT_SUBTITLE)):
        value = item.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > limit:
            raise LayoutError(
                f"page {page_id}/{surface}: {key} is text of {limit} characters or fewer")
        words[key] = value
    return {"surface": surface, **box, **words}

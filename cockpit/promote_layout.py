"""Make the owner's own arrangement the one the cockpit ships with.

The page renders ~/.config/hai/cockpit-layout.json (src/pronis_surface/layout.py)
over layout-default.json whenever the owner has saved one, so a rearrangement
reaches the other box and a fresh profile only once it is copied here:

    python cockpit/promote_layout.py && python cockpit/selftest.py

Three things the stored document lacks are kept from the shipped one. A text
box's words: a stored layout may leave them out and fall back to these at
render time (layout.js's shippedWords), so dropping them here would turn
"Running" into "Text". And every surface the shipped document places, while
the owner keeps a board: one the owner's layout never placed goes on the
board's tail rather than falling off the document. A layout with no board
drops them instead, since deleting the board was the owner's choice; they stay
in the add picker. And each panel's and page's description the owner has not
rewritten.
"""

import json
from pathlib import Path

from pronis_surface import layout

DEFAULT = Path(__file__).with_name("layout-default.json")


def promote(stored: dict, shipped: dict) -> dict:
    words = {i["surface"]: {k: i[k] for k in ("title", "subtitle") if k in i}
             for p in shipped["pages"] for i in p["items"]}
    for page in stored["pages"]:
        for item in page["items"]:
            for k, v in words.get(item["surface"], {}).items():
                item.setdefault(k, v)
    # Descriptions likewise: the owner's own win, every other shipped one stays.
    stored["descriptions"] = {**shipped.get("descriptions", {}), **stored.get("descriptions", {})}
    pages = {p["id"]: p for p in shipped["pages"]}
    for page in stored["pages"]:
        if "description" in pages.get(page["id"], {}):
            page.setdefault("description", pages[page["id"]]["description"])
    placed = {i["surface"] for p in stored["pages"] for i in p["items"]}
    board = next((p for p in stored["pages"] if p["id"] == "board"), None)
    if board is None:
        return stored
    for page in shipped["pages"]:
        for item in page["items"]:
            if item["surface"] not in placed:
                deep = max((i["y"] + i["h"] for i in board["items"]), default=0)
                board["items"].append({**item, "x": 0, "y": deep})
                placed.add(item["surface"])
    return stored


if __name__ == "__main__":
    stored = layout.read()
    if not stored:
        raise SystemExit(f"nothing stored at {layout.path()} — nothing to promote")
    doc = promote(stored, json.loads(DEFAULT.read_text()))
    DEFAULT.write_text(json.dumps(doc, indent=2) + "\n")
    print(f"{layout.path()} -> {DEFAULT}")

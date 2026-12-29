"""The fixture panel: a count kept in its state folder, a button that adds one, one that resets it."""

import json

from surface.panels import panel, state_dir


def count() -> int:
    try:
        return json.loads((state_dir("fixture-counter") / "count.json").read_text())["n"]
    except (OSError, ValueError, KeyError):
        return 0


@panel("fixture-counter")
def counter(action, message):
    n = count()
    if action == "add":
        n += int(message.get("by", 1))
    elif action == "reset":
        n = 0
    elif action != "read":
        return {"error": f"unknown action {action}"}
    (state_dir("fixture-counter") / "count.json").write_text(json.dumps({"n": n}))
    return {"data": {"n": n}, "tree": {"component": "panel", "children": [
        {"component": "stat", "props": {"label": "Count", "value": {"path": "/n"}}},
        {"component": "button", "props": {"label": "Add one", "action": "add", "payload": {"by": 1}}},
        {"component": "button", "props": {"label": "Reset", "action": "reset", "confirm": True}},
    ]}}

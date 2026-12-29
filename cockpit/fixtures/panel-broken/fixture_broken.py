"""panelcheck.py must fail this panel twice: `gauge` is no catalogue component, and `add` raises."""

from surface.panels import panel


@panel("fixture-broken")
def broken(action, message):
    if action == "add":
        raise RuntimeError("the disk went away")
    return {"tree": {"component": "panel", "children": [
        {"component": "gauge", "props": {"value": 3}},
        {"component": "button", "props": {"label": "Add", "action": "add"}},
    ]}}

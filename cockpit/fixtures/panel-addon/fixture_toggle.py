"""A panel whose one button swaps for another when pressed (Start, then Stop): panelcheck must press the
button on screen at each step, never one it saw earlier and that is gone."""
from surface.panels import panel

RUNNING = {"on": False}


@panel("fixture-toggle")
def toggle(action, message):
    if action in ("start", "stop"):
        RUNNING["on"] = action == "start"
    on = RUNNING["on"]
    button = {"component": "button", "props": {"label": "Stop" if on else "Start", "action": "stop" if on else "start"}}
    return {"data": {}, "tree": {"component": "panel", "children": [
        {"component": "text", "props": {"text": "running" if on else "idle"}}, button]}}

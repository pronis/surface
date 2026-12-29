"""`@panel`: the reply side of a cockpit panel, in one decorator.

A panel's page half (`cockpit/panel.js`, class `Panel`) asks with
`{"type": "<id>.request", "id": <n>, "action": "<verb>", ...}` and waits for the
private frame `<id>.read` carrying the same `id`. This module turns a plain function
into that handler, so a panel's Python is the function and nothing else:

    from surface.panels import panel

    @panel("uptime")
    def uptime(action, message):
        return {"tree": {"component": "panel", "children": [
            {"component": "heading", "props": {"text": "Uptime"}},
            {"component": "text", "props": {"text": "3 days"}}]}}

The function runs on a worker thread, off the socket's turn, so a slow read never
holds back the page's other requests (2026-12-24's slow page switches). It may return
any dict; `{"tree": <a2ui>}` is what the generic panel shows. A raise, or anything
that is not a dict, is answered as `{"error": ...}` and the panel shows that line.
Only the cockpit's own socket may ask: a coding agent holding the surface token is
refused at dispatch, like every `COCKPIT_ONLY` kind.

A panel that needs the gateway (its config, its tokens for a model call) asks for it:
`@panel("backup", gateway=True)` calls `fn(action, message, gw)`. A check with no
gateway (`panelcheck.py`) passes `None`, so such a function reads `gw` only where it must.

`PANELS` keeps every function by id, so a check (`cockpit/panelcheck.py`) can call
it in-process without a gateway.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from surface.handlers import COCKPIT_ONLY, handles

logger = logging.getLogger(__name__)

#: A panel id is a cockpit surface name (`layout.py`'s pattern).
ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
#: The longest error text sent to the page: a traceback is for the journal.
ERROR_CHARS = 300

Answer = Callable[..., dict]


def state_dir(surface: str) -> Path:
    """Where a panel keeps what it must remember (a count, a choice), created on first use:
    `$XDG_STATE_HOME/pronis/panels/<id>`, `~/.local/state/...` by default. A check points
    `XDG_STATE_HOME` elsewhere, so it never touches the box's own."""
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    folder = base / "pronis" / "panels" / surface
    folder.mkdir(parents=True, exist_ok=True)
    return folder


#: Every `@panel` function, by panel id.
PANELS: dict[str, Answer] = {}
#: The ids registered with `gateway=True`.
WANTS_GATEWAY: set[str] = set()


def answer(surface: str, message: dict, gw: Any = None) -> dict:
    """What `<id>.read` carries for one request: the function's dict and the request's id."""
    fn = PANELS[surface]
    action = str(message.get("action") or "read")
    try:
        value = fn(action, message, gw) if surface in WANTS_GATEWAY else fn(action, message)
        if not isinstance(value, dict):
            raise TypeError(f"the panel answered {type(value).__name__}, not a dict")
    except Exception as exc:  # noqa: BLE001 - a panel's bug is shown on the panel, never kills the socket
        logger.warning("panel %s, action %s failed: %s", surface, action, exc)
        value = {"error": f"{exc.__class__.__name__}: {exc}"[:ERROR_CHARS]}
    if "id" in message:
        value = {**value, "id": message["id"]}
    return value


def panel(surface: str, *, gateway: bool = False) -> Callable[[Answer], Answer]:
    """Register `fn(action, message) -> dict` as the answer to `<surface>.request`;
    with `gateway=True`, `fn(action, message, gw)`."""
    if not ID.fullmatch(surface):
        raise ValueError(f"panel id {surface!r} is not a surface name (lowercase letters, digits, hyphens)")

    def register(fn: Answer) -> Answer:
        # `handles` refuses a kind answered twice, so it goes first and nothing is half registered.
        @handles(f"{surface}.request", principal=COCKPIT_ONLY)
        async def on_request(gw: Any, connection: Any, client: Any, message: dict) -> None:
            gw._background(gw.private(connection, f"{surface}.read", lambda: answer(surface, message, gw)))

        PANELS[surface] = fn
        if gateway:
            WANTS_GATEWAY.add(surface)
        return fn

    return register


def snapshot() -> tuple[dict[str, Answer], set[str]]:
    """The registered panels, for `addon_seam.load_handlers` to take a refused module's back."""
    return dict(PANELS), set(WANTS_GATEWAY)


def restore(saved: tuple[dict[str, Answer], set[str]]) -> None:
    PANELS.clear()
    PANELS.update(saved[0])
    WANTS_GATEWAY.clear()
    WANTS_GATEWAY.update(saved[1])

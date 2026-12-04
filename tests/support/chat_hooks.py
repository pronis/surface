"""A fake of what the Messages addon registers into `pronis_surface.chats`, for core's own tests.

Core never imports the addon; a test of the Inbox or the brief that needs chats puts the
hooks it wants here, and the monkeypatch takes them back out.
"""

from __future__ import annotations

from urllib.parse import unquote

from pronis_surface import chats


def room_of(path: str) -> str:
    """`/direct/<room>/<event>/` -> the room, as the addon's own reader does for a stored route."""
    parts = [p for p in path.split("/") if p]
    return unquote(parts[1]) if len(parts) > 1 else ""


def install(monkeypatch, **hooks) -> None:
    for name, hook in {"room_of": room_of, **hooks}.items():
        monkeypatch.setitem(chats._hooks, name, hook)

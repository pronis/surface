"""Where an addon plugs suggested events into the Morning page, today, the week and the drawer.

Core never imports the addon: the addon's hai-surface handler module calls `register` when
hai-surface imports it (`addon_seam.load_handlers`). With nothing registered every reader here
answers empty, so the page, the agenda and the week draw without suggestions and never fail.

A provider is two callables: `events_on(day)` returns the accepted suggestions of one day in the
agenda's event shape; `section(profile)` returns `{"pending": [...], "accepted": [...]}` for the
Morning page (and may add `error`). Each provider catches its own store's errors; a raise here is a bug.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path

_events: list[Callable[[date], list[dict]]] = []
_sections: list[Callable[[Path | None], dict]] = []


def register(*, events_on: Callable[[date], list[dict]] | None = None,
             section: Callable[[Path | None], dict] | None = None) -> None:
    if events_on:
        _events.append(events_on)
    if section:
        _sections.append(section)


def clear() -> None:
    """Forget every provider (a test's, or a reload)."""
    _events.clear()
    _sections.clear()


def snapshot() -> tuple[list, list]:
    return list(_events), list(_sections)


def restore(saved: tuple[list, list]) -> None:
    """Back to a `snapshot`: `addon_seam.load_handlers` taking back a refused module's providers."""
    _events[:], _sections[:] = saved


def events_on(day: date) -> list[dict]:
    return [e for provider in _events for e in provider(day)]


def section(profile: Path | None) -> dict:
    """The first provider's section; the empty one with none."""
    return _sections[0](profile) if _sections else {"pending": [], "accepted": []}

"""Where the morning addon plugs the Morning page's Important mail in.

Core never imports the addon: its hai-surface handler module calls `register` when
hai-surface imports it (`addon_seam.load_handlers`). With nothing registered `important`
answers the empty shape the page already draws before the first rating, so the page has no
mail section and no error, and `active` tells the library and the brief the addon is off.

The provider is one callable, `important(shown=None)`, returning `{"keys", "picks", "near", "at"}`
(and `error` when its store is unreadable); it catches its own store's errors. It may bring
`dismiss(key)`, the page's done button: the pick leaves the list for good and the press is logged.
"""

from __future__ import annotations

from collections.abc import Callable

_providers: list[Callable[..., dict]] = []
_dismissers: list[Callable[..., dict]] = []


def register(*, important: Callable[..., dict], dismiss: Callable[..., dict] | None = None) -> None:
    _providers.append(important)
    if dismiss is not None:
        _dismissers.append(dismiss)


def clear() -> None:
    """Forget every provider (a test's, or a reload)."""
    _providers.clear()
    _dismissers.clear()


def snapshot() -> tuple[list, list]:
    return list(_providers), list(_dismissers)


def restore(saved: tuple[list, list]) -> None:
    """Back to a `snapshot`: `addon_seam.load_handlers` taking back a refused module's provider."""
    _providers[:], _dismissers[:] = saved


def active() -> bool:
    return bool(_providers)


def important(shown: int | None = None) -> dict:
    """The first provider's picks; the empty shape with none."""
    if _providers:
        return _providers[0](shown=shown)
    return {"keys": [], "picks": [], "near": [], "at": None}


def dismiss(key: str, how: str = "button") -> dict:
    """The first provider's done button; refused with no addon to take it."""
    if not _dismissers:
        raise ValueError("no mail rating is on to take the mail off its list")
    return _dismissers[0](key, how)

"""Where the morning addon plugs the Morning page's Important mail in.

Core never imports the addon: its hai-surface handler module calls `register` when
hai-surface imports it (`addon_seam.load_handlers`). With nothing registered `important`
answers the empty shape the page already draws before the first rating, so the page has no
mail section and no error, and `active` tells the library and the brief the addon is off.

The provider is one callable, `important(shown=None)`, returning `{"keys", "picks", "near", "at"}`
(and `error` when its store is unreadable); it catches its own store's errors.
"""

from __future__ import annotations

from collections.abc import Callable

_providers: list[Callable[..., dict]] = []


def register(*, important: Callable[..., dict]) -> None:
    _providers.append(important)


def clear() -> None:
    """Forget every provider (a test's, or a reload)."""
    _providers.clear()


def snapshot() -> list:
    return list(_providers)


def restore(saved: list) -> None:
    """Back to a `snapshot`: `addon_seam.load_handlers` taking back a refused module's provider."""
    _providers[:] = saved


def active() -> bool:
    return bool(_providers)


def important(shown: int | None = None) -> dict:
    """The first provider's picks; the empty shape with none."""
    if _providers:
        return _providers[0](shown=shown)
    return {"keys": [], "picks": [], "near": [], "at": None}

"""Where the Messages addon plugs into core: chat history, the unread dot, `@jarvis` talks, `/matrix`.

Core never imports the addon (the composition's guard 1). The addon's surface handler module calls
`register` when surface imports it (`addon_seam.load_handlers`), the way `suggestions` works.
With nothing registered every reader here answers as a box with no chats would, so the Inbox,
the brief and the talk panel run and never fail: no history, no room, no `@jarvis` talk running,
no badge, no `/matrix` route.

The hooks, by name (`register(name=callable, ...)`; an unknown name is a bug and raises):

- `room_of(path) -> str`: the room a stored Messages route names, "" for none.
- `history(room, limit) -> list[dict]` (async): the room's newest messages, `{at, text, from_me, who}`.
- `find_chat(network, who) -> str` (async): the route of the chat a desktop notification named.
- `active_rooms(since) -> list[(network, room)]` (async): bridged chats with news since `since`.
- `missed_jarvis(start_ms, end_ms) -> list[(ms, text)]`: `@jarvis` messages left unanswered.
- `jarvis_running(talk_id) -> bool`: a `@jarvis` hit is still writing that talk (`""` asks for any).
- `jarvis_archive(config, agent_id)` (async): retire the talk's managed agent.
- `jarvis_frames(gateway, request)`: the reply stream of a `local_only` talk.
- `jarvis_partial(talk_id) -> dict | None`: the reply a running `@jarvis` hit has written so far.
- `jarvis_stop(config, talk_id) -> bool` (async): end the `@jarvis` hit writing that talk; False when none does.
- `badges(gateway) -> list[dict]`: frames a cockpit that connects owes the page.
- `notice_seen(gateway, keys, key)` (async): notices were seen (`keys` all of them, or one `key`).
- `routes`: `{path: async serve(connection, caller)}` for a websocket path of the gateway.
"""

from __future__ import annotations

from collections.abc import Callable

_NONE = object()


async def _no_history(room: str, limit: int = 30, before: float | None = None) -> list[dict]:
    return []


async def _no_chat(network: str, who: str) -> str:
    return ""


async def _no_rooms(since: float) -> list[tuple[str, str]]:
    return []


async def _no_archive(config, agent_id: str) -> None:
    return None


async def _no_stop(config, talk_id: str) -> bool:
    return False


async def _no_seen(gateway, keys, key) -> None:
    return None


def _no_frames(gateway, request: dict):
    raise RuntimeError("@jarvis talks need the Messages addon, which is off")


_DEFAULTS: dict[str, Callable] = {
    "room_of": lambda path: "",
    "history": _no_history,
    "find_chat": _no_chat,
    "active_rooms": _no_rooms,
    "missed_jarvis": lambda start_ms, end_ms: [],
    "jarvis_running": lambda talk_id="": False,
    "jarvis_partial": lambda talk_id: None,
    "jarvis_stop": _no_stop,
    "jarvis_archive": _no_archive,
    "jarvis_frames": _no_frames,
    "badges": lambda gateway: [],
    "notice_seen": _no_seen,
}
_hooks: dict[str, Callable] = dict(_DEFAULTS)
routes: dict[str, Callable] = {}


def register(*, routes: dict[str, Callable] | None = None, **hooks: Callable) -> None:
    unknown = set(hooks) - set(_DEFAULTS)
    if unknown:
        raise ValueError(f"unknown chats hook {sorted(unknown)[0]!r}")
    _hooks.update(hooks)
    globals()["routes"].update(routes or {})


def clear() -> None:
    """Back to a box with no Messages addon (a test's, or a reload)."""
    _hooks.clear()
    _hooks.update(_DEFAULTS)
    routes.clear()


def snapshot() -> tuple[dict, dict]:
    return dict(_hooks), dict(routes)


def restore(saved: tuple[dict, dict]) -> None:
    """Back to a `snapshot`: `addon_seam.load_handlers` taking back a refused module's hooks."""
    _hooks.clear()
    _hooks.update(saved[0])
    routes.clear()
    routes.update(saved[1])


def room_of(path: str) -> str:
    return _hooks["room_of"](path)


async def history(room: str, limit: int = 30, before: float | None = None) -> list[dict]:
    # `before` only for a past day: a messages addon older than it takes two arguments.
    return await _hooks["history"](room, limit, **({} if before is None else {"before": before}))


async def find_chat(network: str, who: str) -> str:
    return await _hooks["find_chat"](network, who)


async def active_rooms(since: float) -> list[tuple[str, str]]:
    return await _hooks["active_rooms"](since)


def missed_jarvis(start_ms: int, end_ms: int) -> list[tuple[int, str]]:
    return _hooks["missed_jarvis"](start_ms, end_ms)


def jarvis_running(talk_id: str = "") -> bool:
    return _hooks["jarvis_running"](talk_id)


def jarvis_partial(talk_id: str) -> dict | None:
    return _hooks["jarvis_partial"](talk_id)


async def jarvis_stop(config, talk_id: str) -> bool:
    return await _hooks["jarvis_stop"](config, talk_id)


def jarvis_steps(talk_id: str) -> int:
    """How far a running hit's reply is: each tool call started, and each answered, is a step."""
    reply = jarvis_partial(talk_id) or {}
    return sum(1 + (row.get("result") is not None) for row in reply.get("tools") or [])


async def jarvis_archive(config, agent_id: str) -> None:
    await _hooks["jarvis_archive"](config, agent_id)


def jarvis_frames(gateway, request: dict):
    return _hooks["jarvis_frames"](gateway, request)


def badges(gateway) -> list[dict]:
    return _hooks["badges"](gateway)


async def notice_seen(gateway, keys=None, key=None) -> None:
    await _hooks["notice_seen"](gateway, keys, key)

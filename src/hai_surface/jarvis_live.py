"""`@jarvis` mentions, live: the owner's switch, and what happens to each hit the watcher stores.

Plan: `docs/plans/jarvis-mentions.md`. `jarvis_watch` detects, `jarvis_turn` answers into a
talk; this module is the policy between them: which hits may run (network, rate), the context
each gets (read only when a local yes/no says the request needs it), and the one desktop notice
after. The only thing sent into a chat is the answer, into the room the call came from (`reply`).

Owner config, `$XDG_CONFIG_HOME/hai/jarvis.toml`, read at call time:

    enabled  = false        # default off on every box
    networks = []           # bridge names ("whatsapp", "signal"); empty means every bridge
    context  = 10           # earlier messages of the room handed to the turn
    rate     = 6            # turns per hour
    tools    = [...]        # may narrow `jarvis_turn.DEFAULT_TOOLS`, never widen it
    trusted  = []           # Matrix ids (bridge ghosts) whose `@jarvis` calls run too, owner's choice
    trusted_tools = [...]   # their tools: no private store, no `code`; never past `DEFAULT_TOOLS`
    reply    = false        # post the answer into the room of the call, as `Jarvis: <answer>`
    morning_chats = false   # the Morning brief's Chats section (brief.py `chats`); off by default

A missing file is the defaults (disabled). A file that is corrupt, or that lists a tool outside
`DEFAULT_TOOLS`, or has a wrongly typed key, logs once per read and counts as disabled: a
config nobody can trust never turns the feature on, and a widened tool list is refused whole
rather than trimmed, so the owner sees it stop. The watcher starts only if the file enables it
at startup, so a change needs a surface restart.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

from hai_surface import inbox, jarvis_turn, jarvis_watch, llm, matrix_notify, talks
from hai_surface.config import SURFACE, token_for
from hai_surface.matrix_notify import PREFIX, _read, _state, localpart

log = logging.getLogger("hai_surface.jarvis_live")

HOUR_MS = 3600 * 1000
#: One hit's own message in `history()`: its text, and a timestamp within this many ms.
SAME_MS = 2000
#: Statuses of a hit whose turn was started: what the hourly rate counts.
STARTED = ("running", "answered", "failed", "reply-failed")
#: Hit tasks, held so the loop does not drop them mid-turn (a turn may wait on an approval).
TASKS: set[asyncio.Task] = set()


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    networks: tuple[str, ...] = ()
    context: int = 10
    rate: int = 6
    tools: tuple[str, ...] = jarvis_turn.DEFAULT_TOOLS
    morning_chats: bool = False
    reply: bool = False
    trusted: tuple[str, ...] = ()
    trusted_tools: tuple[str, ...] = ("think", "calculator", "today", "system_status")


def path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(base).expanduser() / "hai" / "jarvis.toml"


def settings() -> Settings:
    try:
        raw = tomllib.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except (OSError, ValueError) as exc:
        log.warning("jarvis.toml unreadable, @jarvis stays off: %s", type(exc).__name__)
        return Settings()
    try:
        out = Settings(
            enabled=_typed(raw.get("enabled", False), bool),
            networks=tuple(_names(raw.get("networks", []))),
            context=_count(raw.get("context", 10)),
            rate=_count(raw.get("rate", 6)),
            tools=tuple(_names(raw.get("tools", list(jarvis_turn.DEFAULT_TOOLS)))),
            morning_chats=_typed(raw.get("morning_chats", False), bool),
            reply=_typed(raw.get("reply", False), bool),
            trusted=tuple(_names(raw.get("trusted", []))),
            trusted_tools=tuple(_names(raw.get("trusted_tools", list(Settings.trusted_tools)))))
        if not {*out.tools, *out.trusted_tools} <= set(jarvis_turn.DEFAULT_TOOLS):
            raise ValueError("tools")
    except (ValueError, TypeError) as exc:
        log.warning("jarvis.toml invalid (%s), @jarvis stays off", exc)
        return Settings()
    return out


def _typed(value, kind):
    if not isinstance(value, kind):
        raise TypeError("type")
    return value


def _count(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("count")
    return value


def _names(value) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("names")
    return value


# ---- the room ------------------------------------------------------------


async def room_info(room: str, networks: tuple[str, ...] = ()) -> tuple[str, str] | None:
    """(bridge network, room name) of a bridged room, None for a room no enabled bridge is in.

    A member other than the owner that an enabled bridge owns (`inbox.bridged_sender`: its
    `<network>_…` ghosts or its `<network>bot`) names the network. The bot counts on its own:
    Signal's note-to-self portal holds only the owner and `signalbot`."""
    token = _read("matrix-owner-token")
    if not token:
        return None
    base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=10.0,
                                     headers={"Authorization": f"Bearer {token}"}) as http:
            who = await http.get(f"{base}{PREFIX}v3/account/whoami")
            owner = who.json().get("user_id", "") if who.status_code == 200 else ""
            got = await http.get(f"{base}{PREFIX}v3/rooms/{quote(room, safe='')}/joined_members")
            members = got.json().get("joined") or {} if got.status_code == 200 else {}
            enabled = inbox.enabled_bridges()
            found: dict[str, list[str]] = {}  # network -> its ghosts in the room
            for user in members:
                hit = inbox.bridged_sender(localpart(user), enabled) if user != owner else None
                if hit:
                    found.setdefault(hit[0], []).extend([] if hit[1] else [user])
            network = next((n for n in networks if n in found), "") if networks \
                else min(found, default="")
            if not network:
                return None
            name = await _state(http, base, {}, room, "m.room.name", "", "name")
            if not name and len(found[network]) == 1:
                name = (members.get(found[network][0]) or {}).get("display_name")
            return network, name or ""
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        return None


def _flat(text: str) -> str:
    return " ".join(text.split())


async def context_of(room: str, text: str, ts: int, n: int) -> list[dict]:
    """The room's last `n` messages before the hit. `history()` carries no event ids, so the
    hit is the owner's own line with the same whitespace-folded text within `SAME_MS`."""
    if n <= 0:
        return []
    lines = await matrix_notify.history(room, n + 1)
    mine = [i for i, m in enumerate(lines)
            if m.get("from_me") and m.get("text") == _flat(text)
            and abs(m.get("at", 0) * 1000 - ts) <= SAME_MS]
    if mine:
        del lines[mine[-1]]
    return lines[-n:]


DECIDE = ("Does answering this request need the earlier messages of the chat it was sent in? "
          "Answer with one word, yes or no.")


async def needs_context(token: str, text: str) -> bool:
    """A local yes/no on the caller's line alone, so no one else's chat text can steer it.
    Any failure, a cloud pick included, is no: the earlier messages stay unread."""
    try:
        answer = await asyncio.to_thread(
            llm.complete, token, DECIDE, text, max_tokens=8, timeout=30.0, local_only=True,
            local_extra={"temperature": 0, "chat_template_kwargs": {"enable_thinking": False}})
    except Exception as exc:  # noqa: BLE001 - fail closed on anything, LocalOnly included
        log.warning("@jarvis context decision failed: %s", type(exc).__name__)
        return False
    return answer.strip().lower().startswith("yes")


async def post_reply(room: str, event_id: str, text: str) -> bool:
    """The answer into `room` as the owner; False when it did not go. The txn id is the hit's,
    so a retry of the same hit cannot post twice."""
    token = _read("matrix-owner-token")
    if not token:
        return False
    base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
    txn = "jarvis-" + hashlib.sha256(event_id.encode()).hexdigest()[:24]
    try:
        async with httpx.AsyncClient(timeout=15.0,
                                     headers={"Authorization": f"Bearer {token}"}) as http:
            got = await http.put(
                f"{base}{PREFIX}v3/rooms/{quote(room, safe='')}/send/m.room.message/{txn}",
                json={"msgtype": "m.text", "body": f"Jarvis: {text}"})
        return got.status_code == 200
    except httpx.HTTPError:
        return False


# ---- one hit -------------------------------------------------------------


async def on_hit(gw, event_id: str, room: str, ts: int, text: str, late: bool,
                 sender: str) -> None:
    """Decide one stored hit and run its turn; the status says what happened."""
    cfg = settings()
    own = sender == jarvis_watch.OWNER
    try:
        if not own and sender not in cfg.trusted:  # struck from the list since the sync saw it
            jarvis_watch.mark(event_id, "skipped")
            return
        info = await room_info(room, cfg.networks)
        if info is None:
            jarvis_watch.mark(event_id, "skipped")
            return
        network, name = info
        # No await between the count and the mark: concurrent hits cannot both slip under.
        if jarvis_watch.count_since(int(time.time() * 1000) - HOUR_MS, STARTED) >= cfg.rate:
            jarvis_watch.mark(event_id, "rate-limited")
            return
        jarvis_watch.mark(event_id, "running")
        context = (await context_of(room, text, ts, cfg.context)
                   if cfg.context > 0 and await needs_context(
                       token_for(gw.config.tokens, SURFACE), text) else [])
        talk_id = await jarvis_turn.run_hit(gw.config, text=text, context=context, network=network,
                                            room=name, late=late,
                                            tools=cfg.tools if own else cfg.trusted_tools)
        failed = talks.load(talk_id)["messages"][-1].get("role") == "note"
        status = "failed" if failed else "answered"
        if not failed and cfg.reply:
            messages = talks.load(talk_id)["messages"]
            answer = next((str(m.get("content") or "").strip() for m in reversed(messages)
                           if m.get("role") == "assistant"), "")
            if answer and not await post_reply(room, event_id, answer):
                talks.save(talk_id, [*messages, {"role": "note", "content": "@jarvis reply not sent"}])
                status = "reply-failed"
        jarvis_watch.mark(event_id, status)
        # Never the text, the room or the reply: the notice can show on a screen others see.
        await gw._announce("@jarvis", {"failed": "Failed, see Talk",
                                       "reply-failed": "Reply not sent, see Talk"}.get(
                                           status, "Answered in Talk"))
    except Exception as exc:  # noqa: BLE001 - one hit never takes the watcher down
        log.warning("@jarvis hit failed: %s", type(exc).__name__)
        jarvis_watch.mark(event_id, "failed")


async def watch(gw) -> None:
    """The watcher: each hit is its own task, so the sync loop never waits on a turn."""
    async def spawn(event_id: str, room: str, ts: int, text: str, late: bool, sender: str) -> None:
        task = asyncio.create_task(on_hit(gw, event_id, room, ts, text, late, sender))
        TASKS.add(task)
        task.add_done_callback(TASKS.discard)

    await jarvis_watch.watch(spawn, trusted=lambda: settings().trusted)


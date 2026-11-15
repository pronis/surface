"""Notice the owner's new Matrix messages while no cockpit page is open.

The page stays loaded but hidden whenever the window is closed to the orb, and
before its first open it is not loaded at all, so the page alone cannot tell
the owner a message arrived. The gateway polls the Matrix server's
`GET /_matrix/client/v3/notifications` with the owner's token instead and raises
a HAI notice per new unread message. It never calls `/sync` with that token: a
sync would consume the to-device messages (room keys) the page's encryption
needs. An encrypted message arrives as `m.room.encrypted`. This module cannot
read it, but a bridged one (WhatsApp, Signal) was encrypted to a key the mautrix
bridge holds, so once per poll the new encrypted events go to hai-texting's
`matrix decrypt` (a subprocess, `HAI_DECRYPT_CLI` replaces the command), which
answers with the text of those a bridge can open. A plain `m.room.message` needs
no decrypt. Anything unreadable, and any failure of the subprocess, leaves the
notice at "New message".

A reaction to one of the owner's messages is announced too ("reacted 👍 to your
message"). The server marks reactions "don't notify", so each run first puts the
`hai.reaction_to_owner` push rule (an underride, so a muted room stays silent) and
turns off the server's `.m.rule.reaction`; the rule only matches with Tuwunel's
`msc3664_related_event_match` on (hai-texting `matrix.py` writes it). A room set to
All Messages notifies every reaction before that rule is reached, so the loop also
drops a reaction whose reacted-to message is not the owner's (`to_owner`).

Contract (the cockpit page relies on exactly this):
- Cockpit principal only: `{"type":"matrix.unread","count":N}` is sent to a
  cockpit socket on connect (only while N>0, so a page assumes 0) and again
  whenever N changes. N counts the messages announced this run that the owner
  has not seen yet: one falls off when its notice row is opened, when the server
  reports it read, and all of them when the page sends `{"type":"matrix.opened"}`
  (Messages opened). The gateway keeps N (`Gateway.matrix_unread`). It is not an
  AG-UI event and is never logged.
- A notice (app "Messages") is raised once per message: summary = the room's name
  (the sender's display name for a direct chat), body = the text, cut to 200
  characters and prefixed "<sender>: " in a named room; "New message" when the
  text could not be read. `on_message(who, summary, body, event_id, path, quiet)` gets the sender's
  localpart as well, which is all a socket other than the cockpit's is shown
  (gateway `announce_message`). Each poll hands `on_read` the event ids the server
  now reports read (the owner's receipt from Cinny or a phone), so the gateway lets
  those notices go (`matrix_read`), and `on_rooms` the rooms whose newest message
  from anyone else is read (`read_rooms`), which the Inbox may take as handled.
  The watermark is kept on disk (`watermark_path`), so the first poll after a start
  announces the unread messages that arrived while the box was off or the gateway down,
  and a restart replays none it already told. With no saved watermark (a first run, or
  `HAI_MATRIX_CATCH_UP=0`) the first poll only sets it.
- A message from a group is quiet (`quiet`): its room is not in the owner's `m.direct`
  and has no push rule `global/room/<room>` whose first action is `notify` (Cinny's "All
  Messages", which is how a group is made to pop up again; a muted room's rule has no
  actions). A quiet notice keeps its Activity line and counts for the Messages dot, but
  gets no popup and no orange line. `on_message` gets it as its sixth argument; when the
  server cannot say, it is False, so nothing is silenced by a failed lookup.
- `on_message` also gets `path`: where Cinny shows that message, as its hash route
  (`/<space>/<room>/<event>/`, `/direct/…` or `/home/…`, ids URI-encoded), chosen the
  way Cinny's own `navigateRoom` does: a top-level joined space holding the room, else
  the owner's `m.direct` rooms, else home. A reaction points at the message reacted to.
  Cinny has no route that takes any room, and a wrong prefix shows a "join" card
  instead of the chat. "" when the server could not say.
- Room names and display names are fetched with the owner's token and cached for
  the run. No text, name or key is logged.
Settings, read when called: `HAI_MATRIX_POLL_S` (default 15), `HAI_MATRIX_CATCH_UP`
(default 1; 0 announces nothing that arrived before the start), plus
`matrix_tunnel`'s `HAI_MATRIX_URL` and `HAI_MATRIX_CREDENTIALS`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote

import httpx

from hai_surface import setup
from hai_surface.matrix_tunnel import PREFIX, _read

log = logging.getLogger("hai_surface.matrix_notify")

KINDS = ("m.room.message", "m.room.encrypted", "m.reaction")
UNREAD = "New message"
MAX_CHARS = 200
DECRYPT_COMMAND = "../hai-texting/.venv/bin/python -m hai_texting.cli matrix decrypt"
DECRYPT_TIMEOUT_S = 20.0
REACTION_RULE = "hai.reaction_to_owner"


@dataclass
class State:
    # shortcut: ts only, two messages in the same millisecond as the watermark are
    # not told apart; upgrade to an event-id set if that is ever seen.
    watermark: int | None = None


def watermark_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "hai" / "matrix-watermark.json"


def load_watermark() -> int | None:
    """The last watermark a run saved, or None: catch-up off, a first run, or a file
    that does not parse (which then only costs the catch-up, never a replay)."""
    if os.environ.get("HAI_MATRIX_CATCH_UP", "1") == "0":
        return None
    try:
        mark = json.loads(watermark_path().read_text()).get("ts")
    except (OSError, ValueError, AttributeError):
        return None
    return mark if isinstance(mark, int) and not isinstance(mark, bool) else None


def save_watermark(mark: int) -> None:
    """Temp file, then rename. A disk that refuses costs the next catch-up, never a notice."""
    path = watermark_path()
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"ts": mark}))
        tmp.replace(path)
    except OSError as exc:
        log.warning("matrix watermark not saved: %s", exc)


def step(state: State, owner: str, response: dict) -> list[dict]:
    """The events to announce, oldest first, each with its `room_id`, advancing `state`."""
    items = response.get("notifications") or []
    unread = [n for n in items
              if not n.get("read") and (n.get("event") or {}).get("type") in KINDS
              and (n["event"].get("sender") or "") != owner]
    first = state.watermark is None
    mark = state.watermark or 0
    fresh = [] if first else sorted((n for n in unread if n.get("ts", 0) > mark),
                                    key=lambda n: n.get("ts", 0))
    state.watermark = max([mark] + [n.get("ts", 0) for n in items])
    return [{**n["event"], "room_id": n.get("room_id") or n["event"].get("room_id", "")}
            for n in fresh]


def read_ids(response: dict) -> set[str]:
    """Event ids of the notifications the owner has read since they arrived."""
    return {n["event"].get("event_id", "") for n in response.get("notifications") or []
            if n.get("read") and isinstance(n.get("event"), dict)} - {""}


def read_rooms(response: dict, owner: str = "") -> set[str]:
    """Rooms whose newest message from someone else the owner has read.

    A room absent from the response says nothing, so it is never in the set."""
    newest: dict[str, tuple[int, bool]] = {}
    for n in response.get("notifications") or []:
        ev = n.get("event") if isinstance(n.get("event"), dict) else {}
        room = n.get("room_id") or ev.get("room_id") or ""
        if room and ev.get("type") in KINDS and (ev.get("sender") or "") != owner:
            ts = n.get("ts", 0)
            if room not in newest or ts >= newest[room][0]:
                newest[room] = (ts, bool(n.get("read")))
    return {room for room, (_, read) in newest.items() if read}


def localpart(user_id: str) -> str:
    return user_id.lstrip("@").split(":")[0] or user_id


async def decrypt(events: list[dict]) -> list[dict | None]:
    """hai-texting's answer for each `m.room.encrypted` event: `{"body", "msgtype"}` or None.

    Any failure (not installed, slow, a reply we cannot read) is a list of None."""
    none: list[dict | None] = [None] * len(events)
    if not events:
        return none
    try:
        proc = await asyncio.create_subprocess_exec(
            *setup.command(env="HAI_DECRYPT_CLI", default=DECRYPT_COMMAND),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(json.dumps(events).encode()),
                                            DECRYPT_TIMEOUT_S)
        except TimeoutError:
            proc.kill()  # wait_for stops waiting, never the child
            await proc.wait()
            return none
        got = json.loads(out)
    except (OSError, setup.SetupError, ValueError):
        return none
    if proc.returncode != 0 or not isinstance(got, list) or len(got) != len(events):
        return none
    return [g if isinstance(g, dict) and isinstance(g.get("body"), str) else None for g in got]


def reaction_rule(owner: str) -> dict:
    """Push rule: notify for a reaction to one of the owner's messages, and only those.

    No standard condition can name the reacted-to event's sender, so this needs
    Tuwunel's MSC3664 evaluation on. It is an underride, the last kind evaluated, so
    the room rule a mute writes (`actions: []`) wins over it."""
    return {"conditions": [
        {"kind": "event_match", "key": "type", "pattern": "m.reaction"},
        {"kind": "im.nheko.msc3664.related_event_match", "rel_type": "m.annotation",
         "key": "sender", "pattern": owner}],
        "actions": ["notify"]}


async def to_owner(http: httpx.AsyncClient, base: str, owner: str, event: dict) -> bool:
    """False for a reaction to a message the owner did not send.

    A room set to All Messages has a room rule, which is evaluated before the
    `hai.reaction_to_owner` underride, so with `.m.rule.reaction` off it notifies every
    reaction in that room. No push condition can say "not the owner's", so this asks."""
    rel = (event.get("content") or {}).get("m.relates_to")
    if event.get("type") != "m.reaction" or not isinstance(rel, dict):
        return True
    room, target_id = quote(event.get("room_id") or "", safe=""), rel.get("event_id")
    if not isinstance(target_id, str):
        return False
    got = await http.get(f"{base}{PREFIX}v3/rooms/{room}/event/{quote(target_id, safe='')}")
    return got.status_code == 200 and got.json().get("sender") == owner


def plain_text(content: dict) -> dict | None:
    """The same shape `decrypt` answers with, for an unencrypted `m.room.message`
    or `m.reaction`."""
    rel = content.get("m.relates_to")
    if isinstance(rel, dict) and rel.get("rel_type") == "m.annotation" \
            and isinstance(rel.get("key"), str):
        return {"body": f"reacted {rel['key']} to your message", "msgtype": "m.reaction"}
    kind, body = content.get("msgtype") or "", content.get("body")
    if kind in ("m.text", "m.notice", "m.emote") and isinstance(body, str):
        return {"body": body, "msgtype": kind}
    return {"body": f"[{kind[2:]}]", "msgtype": kind} if kind.startswith("m.") else None


async def _state(http: httpx.AsyncClient, base: str, cache: dict, room: str,
                 kind: str, key: str, field: str) -> str | None:
    """One field of a room state event, cached for the run once the server has answered."""
    path = f"{base}{PREFIX}v3/rooms/{quote(room, safe='')}/state/{kind}"
    path += f"/{quote(key, safe='')}" if key else ""
    if path in cache:
        return cache[path]
    try:
        got = await http.get(path)
        data = got.json() if got.status_code in (200, 404) else None
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    value = data.get(field) if got.status_code == 200 else None
    cache[path] = value if isinstance(value, str) and value else None
    return cache[path]


async def notices(http: httpx.AsyncClient, base: str, events: list[dict],
                  cache: dict) -> list[tuple[str, str, str]]:
    """(sender localpart, summary, body) for each event, in order."""
    encrypted = [e for e in events if e.get("type") == "m.room.encrypted"]
    read = iter(await decrypt(encrypted))
    out = []
    for e in events:
        got = (next(read) if e.get("type") == "m.room.encrypted"
               else plain_text(e.get("content") or {}))
        room, sender = e.get("room_id") or "", e.get("sender") or ""
        who = localpart(sender)
        name = await _state(http, base, cache, room, "m.room.member", sender, "displayname") or who
        title = await _state(http, base, cache, room, "m.room.name", "", "name")
        text = " ".join(got["body"].split()) if got else ""
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS - 1] + "\u2026"
        text = text or UNREAD
        summary, body = (title, f"{name}: {text}") if title and title != name else (name, text)
        out.append((who, summary, body))
    return out


def target(event: dict) -> str:
    """The event a click should land on: a reaction's is the message it reacts to.

    `m.relates_to` stays in the clear on an encrypted event, so this needs no key."""
    rel = (event.get("content") or {}).get("m.relates_to")
    if event.get("type") == "m.reaction" and isinstance(rel, dict) \
            and isinstance(rel.get("event_id"), str):
        return rel["event_id"]
    return event.get("event_id") or ""


def route(room: str, event: str, parents: dict[str, set[str]], direct: set[str]) -> str:
    """Cinny's hash path to `event` in `room` (`navigateRoom`'s order).

    `parents` maps a room or space to the joined spaces listing it as a child."""
    seen, todo, roots = set(), list(parents.get(room, ())), []
    while todo:  # walk up to the spaces nothing contains; a cycle stops at `seen`
        space = todo.pop()
        if space in seen:
            continue
        seen.add(space)
        up = parents.get(space, set()) - seen
        if up:
            todo.extend(up)
        else:
            roots.append(space)
    head = (f"/{quote(min(roots), safe='')}/" if roots
            else "/direct/" if room in direct else "/home/")
    return f"{head}{quote(room, safe='')}/" + (f"{quote(event, safe='')}/" if event else "")


def room_of(path: str) -> str:
    """The room a `route` path names, or "": its head is a space, `direct` or `home`."""
    parts = path.strip("/").split("/")
    return unquote(parts[1]) if len(parts) >= 2 and parts[1] else ""


#: How far back `history` reads a room, in events of every kind: reactions, edits
#: and membership changes are among them, so this is more than the messages wanted.
HISTORY_EVENTS = 100


async def history(room: str, limit: int = 30) -> list[dict]:
    """The room's newest `limit` messages, oldest first, as `{at, text, from_me, who}`:
    both sides of a bridged chat, the owner's replies from his phone included (the
    bridge puppets him), read with his token and decrypted on this box like the
    notices. [] when the server or the keys do not answer; the caller then keeps what
    the notifications gave it."""
    token = _read("matrix-owner-token")
    if not token or not room:
        return []
    base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=10.0,
                                     headers={"Authorization": f"Bearer {token}"}) as http:
            who = await http.get(f"{base}{PREFIX}v3/account/whoami")
            owner = who.json().get("user_id", "") if who.status_code == 200 else ""
            got = await http.get(f"{base}{PREFIX}v3/rooms/{quote(room, safe='')}/messages",
                                 params={"dir": "b", "limit": HISTORY_EVENTS})
            if not owner or got.status_code != 200:
                return []
            events = [e for e in got.json().get("chunk") or []
                      if isinstance(e, dict) and e.get("type") in KINDS[:2]
                      and not _edit(e.get("content") or {})][::-1]
            encrypted = [e for e in events if e["type"] == "m.room.encrypted"]
            read = iter(await decrypt(encrypted))
            out, cache = [], {}
            for e in events:
                got_text = (next(read) if e["type"] == "m.room.encrypted"
                            else plain_text(e.get("content") or {}))
                text = " ".join((got_text or {}).get("body", "").split())
                if not text or (got_text or {}).get("msgtype") == "m.reaction":
                    continue
                sender = e.get("sender") or ""
                name = await _state(http, base, cache, room, "m.room.member", sender,
                                    "displayname") or localpart(sender)
                out.append({"at": (e.get("origin_server_ts") or 0) / 1000, "text": text,
                            "who": name, **({"from_me": True} if sender == owner else {})})
    except (httpx.HTTPError, ValueError, AttributeError):
        return []
    return out[-limit:]


#: Each joined room's newest message only: the server's latest event and its time, no state.
ACTIVE_FILTER = json.dumps({
    "presence": {"types": []}, "account_data": {"types": []},
    "room": {"state": {"types": []}, "ephemeral": {"types": []}, "account_data": {"types": []},
             "timeline": {"limit": 1, "types": list(KINDS[:2])}}})


def bridged_network(members: Collection[str]) -> str:
    """The network a portal room bridges, from its ghosts' localparts (`whatsapp_…`), or ""
    for a room with none: a Matrix-only room, or a bridge bot's own room (`whatsappbot`)."""
    # shortcut: any `_` localpart reads as a ghost, as jarvis_live's `networks` default does;
    # a Matrix-native friend named so would count, upgrade to the bridges' own prefixes then.
    nets = {localpart(u).split("_", 1)[0] for u in members if "_" in localpart(u)}
    return min(nets) if len(nets) == 1 else ""


async def active_rooms(since: float) -> list[tuple[str, str]]:
    """(network, room) of every bridged chat whose newest message is at or after `since`
    (epoch seconds), newest first. One filtered sync reads every joined room's last event
    (its time is readable without decrypting it), then only those rooms' members are asked.
    [] when the server does not answer."""
    token = _read("matrix-owner-token")
    if not token:
        return []
    base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=60.0,
                                     headers={"Authorization": f"Bearer {token}"}) as http:
            got = await http.get(f"{base}{PREFIX}v3/sync",
                                 params={"filter": ACTIVE_FILTER, "timeout": 0})
            if got.status_code != 200:
                return []
            last = {}
            for room, joined in (got.json().get("rooms") or {}).get("join", {}).items():
                events = (joined.get("timeline") or {}).get("events") or []
                ts = max((e.get("origin_server_ts") or 0 for e in events), default=0) / 1000
                if ts >= since:
                    last[room] = ts
            out = []
            for room in sorted(last, key=lambda r: last[r], reverse=True):
                got = await http.get(f"{base}{PREFIX}v3/rooms/{quote(room, safe='')}"
                                     "/joined_members")
                members = (got.json().get("joined") or {}) if got.status_code == 200 else {}
                if network := bridged_network(members):
                    out.append((network, room))
    except (httpx.HTTPError, ValueError, AttributeError):
        return []
    return out


async def quoted(room: str, event_id: str) -> dict | None:
    """The message the event `event_id` replies to, as `{text, who, from_me}` like `history`
    plus its event `id`;
    None when it quotes nothing or the quoted message cannot be read. Read with the owner's
    token and opened on this box; the reply relation stays in the clear on an encrypted event."""
    token = _read("matrix-owner-token")
    if not token or not room:
        return None
    base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
    events = f"{base}{PREFIX}v3/rooms/{quote(room, safe='')}/event/"
    try:
        async with httpx.AsyncClient(timeout=10.0,
                                     headers={"Authorization": f"Bearer {token}"}) as http:
            got = await http.get(events + quote(event_id, safe=""))
            rel = (got.json().get("content") or {}).get("m.relates_to") \
                if got.status_code == 200 else None
            target = ((rel or {}).get("m.in_reply_to") or {}).get("event_id") \
                if isinstance(rel, dict) else None
            if not isinstance(target, str) or not target:
                return None
            got = await http.get(events + quote(target, safe=""))
            if got.status_code != 200:
                return None
            e = got.json()
            opened = ((await decrypt([e]))[0] if e.get("type") == "m.room.encrypted"
                      else plain_text(e.get("content") or {}))
            text = " ".join((opened or {}).get("body", "").split())
            if not text:
                return None
            who = await http.get(f"{base}{PREFIX}v3/account/whoami")
            owner = who.json().get("user_id", "") if who.status_code == 200 else ""
            sender = e.get("sender") or ""
            name = await _state(http, base, {}, room, "m.room.member", sender,
                                "displayname") or localpart(sender)
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        return None
    return {"text": text, "who": name, "id": target,
            **({"from_me": True} if owner and sender == owner else {})}


def _edit(content: dict) -> bool:
    """An edit repeats a message as "* new text"; the message it edits is enough."""
    rel = content.get("m.relates_to")
    return isinstance(rel, dict) and rel.get("rel_type") == "m.replace"


async def find_chat(network: str, who: str) -> str:
    """Messages' route to the chat a desktop notification named, or "".

    A desktop app names a chat by the group's name or, one to one, by the contact's,
    and so does a mautrix bridge: its portal room's name, or its one ghost's display
    name. Only rooms that bridge's ghosts (`<network>_…`) are in are looked at, and
    only an exact, unambiguous match (case aside) counts: two chats answering to one
    name, or none, is "", and the card keeps its desktop app."""
    token = _read("matrix-owner-token")
    want = " ".join(who.split()).casefold()
    if not token or not want:
        return ""
    base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=10.0,
                                     headers={"Authorization": f"Bearer {token}"}) as http:
            got = await http.get(f"{base}{PREFIX}v3/account/whoami")
            owner = got.json().get("user_id", "") if got.status_code == 200 else ""
            rooms = (await http.get(f"{base}{PREFIX}v3/joined_rooms")).json()["joined_rooms"]
            found, cache = [], {}
            for room in rooms:
                got = await http.get(f"{base}{PREFIX}v3/rooms/{quote(room, safe='')}"
                                     "/joined_members")
                members = got.json().get("joined") or {} if got.status_code == 200 else {}
                ghosts = [u for u in members if localpart(u).startswith(f"{network}_")]
                if not ghosts:
                    continue
                names = {await _state(http, base, cache, room, "m.room.name", "", "name")}
                if len(ghosts) == 1:
                    names.add((members[ghosts[0]] or {}).get("display_name"))
                if want in {" ".join(n.split()).casefold() for n in names if isinstance(n, str)}:
                    found.append(room)
            if not owner or len(found) != 1:
                return ""
            (path, _), = await where(http, base, owner, [{"room_id": found[0]}], cache)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    return path


def quiet(room: str, direct: set[str], loud: set[str]) -> bool:
    """A group the owner has not set to All Messages: `loud` holds the rooms whose own
    push rule notifies, `direct` the one-to-one chats."""
    return room not in direct and room not in loud


async def where(http: httpx.AsyncClient, base: str, owner: str,
                events: list[dict], cache: dict) -> list[tuple[str, bool]]:
    """(`route`, `quiet`) for each event, from the owner's joined spaces, `m.direct` and
    room push rules as of now.

    A room's create event never changes, so which rooms are spaces is cached for the
    run; their children, `m.direct` and the push rules are read again on each call. Any
    failure is ("", False) for every event: Messages then opens without choosing a chat
    and nothing is silenced."""
    try:
        joined = (await http.get(f"{base}{PREFIX}v3/joined_rooms")).json()["joined_rooms"]
        spaces = [r for r in joined if await _state(
            http, base, cache, r, "m.room.create", "", "type") == "m.space"]
        parents: dict[str, set[str]] = {}
        for space in spaces:
            got = await http.get(f"{base}{PREFIX}v3/rooms/{quote(space, safe='')}/state")
            for ev in got.json() if got.status_code == 200 else []:
                if ev.get("type") == "m.space.child" and (ev.get("content") or {}).get("via"):
                    parents.setdefault(ev.get("state_key") or "", set()).add(space)
        got = await http.get(f"{base}{PREFIX}v3/user/{quote(owner, safe='')}"
                             "/account_data/m.direct")
        mapping = got.json() if got.status_code == 200 else {}
        direct = {r for rooms in mapping.values() if isinstance(rooms, list) for r in rooms}
        got = await http.get(f"{base}{PREFIX}v3/pushrules/")
        got.raise_for_status()
        loud = {r["rule_id"] for r in got.json()["global"].get("room", [])
                if r.get("enabled", True) and (r.get("actions") or [""])[0] == "notify"}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return [("", False)] * len(events)
    return [(route(e.get("room_id") or "", target(e), parents, direct),
             quiet(e.get("room_id") or "", direct, loud)) for e in events]


async def run(on_message: Callable[[str, str, str, str, str, bool], Awaitable[None]],
              on_read: Callable[[set[str]], Awaitable[None]],
              on_rooms: Callable[[set[str]], Awaitable[None]] | None = None) -> None:
    state, owner, cache, ruled = State(load_watermark()), "", {}, False
    while True:
        await asyncio.sleep(float(os.environ.get("HAI_MATRIX_POLL_S") or 15))
        before = state.watermark
        token = _read("matrix-owner-token")
        if not token:
            continue
        base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with httpx.AsyncClient(timeout=10.0, headers=headers) as http:
                if not owner:
                    who = await http.get(f"{base}{PREFIX}v3/account/whoami")
                    owner = who.json().get("user_id", "") if who.status_code == 200 else ""
                if not owner:
                    continue
                if not ruled:  # once per run, so a box set up before the rule gets it too
                    rules = f"{base}{PREFIX}v3/pushrules/global/"
                    # An earlier version put it as an override, above every mute.
                    await http.delete(f"{rules}override/{REACTION_RULE}")
                    put = await http.put(f"{rules}underride/{REACTION_RULE}",
                                         json=reaction_rule(owner))
                    # The server default silences every reaction before an underride is
                    # reached; with it off, a reaction falls to the room rules, then this.
                    off = await http.put(f"{rules}override/.m.rule.reaction/enabled",
                                         json={"enabled": False})
                    ruled = put.status_code == off.status_code == 200
                got = await http.get(f"{base}{PREFIX}v3/notifications", params={"limit": 50})
                if got.status_code != 200:
                    continue
                response = got.json()
                events = step(state, owner, response)
                fresh = [e for e in events if await to_owner(http, base, owner, e)]
                read = read_ids(response)
                rooms = read_rooms(response, owner)
                told = await notices(http, base, fresh, cache) if fresh else []
                paths = await where(http, base, owner, fresh, cache) if fresh else []
        except (httpx.HTTPError, ValueError, AttributeError):
            state.watermark = before  # the next tick tells what this one could not
            continue  # server down or a reply we cannot read: quiet until the next tick
        for e, (who, summary, body), (path, hush) in zip(fresh, told, paths, strict=True):
            await on_message(who, summary, body, e.get("event_id", ""), path, hush)
        if state.watermark != before:  # only once they are told: a crash replays, never loses
            save_watermark(state.watermark)
        await on_read(read)
        if on_rooms:
            await on_rooms(rooms)

"""Notice the owner's own `@jarvis …` messages in bridged chats, and record them.

Plan: `docs/plans/jarvis-mentions.md`. This module only detects and stores; it acts on
nothing and sends nothing into a chat.

Why a device of its own. `matrix_notify` polls `/notifications` because a `/sync` with the
owner token would consume the to-device messages (room keys) Cinny needs, and the server
never notifies a user of their own messages, so it cannot see `@jarvis`. This reader runs
`/sync` on `matrix-watch-token`, minted by `hai-texting matrix watch-token` as device
`HAI_WATCH`. It uploads no keys, so no friend's client encrypts to it and it owns no room
keys to steal from the others. Bridged messages are opened with `matrix_notify.decrypt`
(hai-texting's `matrix decrypt`, run on this box with the bridge-held keys).

Why `set_presence=offline` on every request. A `/sync` marks its user online by default, and
the WhatsApp bridge reads the Matrix user's online state to decide whether to send active
delivery receipts (`force_active_delivery_receipts` in its config: the two grey ticks, like a
foreground WhatsApp Web tab). A device syncing as online all day would make the owner look
permanently in the foreground. So the reader is passive: it never posts receipts, typing or
presence, and the sync filter turns off presence, account data and ephemeral events.

What is stored. Only events of the owner, or of a trusted sender he listed, that start with
`@jarvis` (after the reply fallback is removed; forwards and edits never count): the raw text, room id, timestamps, the
sender and a status, in `$XDG_STATE_HOME/hai/jarvis/hits.db` (directory 0700, file 0600, 30 days), plus the
sync's `next_batch` beside it so a restart replays nothing. Keeping the source lets a later
step reprocess it. No message text, name or token is logged.

Limit: a bridged chat only. A native Matrix room encrypted with a friend is unreadable here
(the bridge holds no keys for it), and without double puppeting the owner's phone messages
arrive as a bridge ghost and never match. Both are safe failures.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Collection, Iterable
from pathlib import Path

import httpx

from hai_surface.matrix_notify import PREFIX, _read, decrypt

log = logging.getLogger("hai_surface.jarvis_watch")

LATE_MS = 30 * 60 * 1000
KINDS = ["m.room.message", "m.room.encrypted"]
TRIGGER = re.compile(r"\s*@jarvis\b", re.IGNORECASE)
#: The pinned mautrix-whatsapp (v0.2610.0, pkg/msgconv/from-whatsapp.go) marks a forward by
#: writing this into the body and `<p data-mx-forwarded-notice>` into the HTML; it sets no
#: structured key. The structured `com.beeper.forwarded` (mautrix/go#649, mautrix/whatsapp#1003)
#: was proposed and closed unmerged, so the "forward" key match below is a forward guard,
#: not something the pin emits. `fi.mau.forwarded` was not found in any source.
FORWARD_BODY = "↷ Forwarded"
FORWARD_HTML = "data-mx-forwarded-notice"


def _text_of(content: dict) -> str:
    body = content.get("body")
    if isinstance(body, str):
        return body
    formatted = content.get("formatted_body")
    if not isinstance(formatted, str):
        return ""
    formatted = re.sub(r"<mx-reply>.*?</mx-reply>", "", formatted, flags=re.DOTALL)
    return html.unescape(re.sub(r"<[^>]+>", "", formatted))


def strip_fallback(content: dict) -> str:
    """The owner-authored text of an `m.room.message` content, "" for a forward or an edit."""
    rel = content.get("m.relates_to")
    if (isinstance(rel, dict) and rel.get("rel_type") == "m.replace") or "m.new_content" in content:
        return ""
    if any("forward" in str(k).lower() for k in content):
        return ""
    if FORWARD_HTML in str(content.get("formatted_body") or ""):
        return ""
    lines = _text_of(content).split("\n")
    while lines and (lines[0].startswith("> ") or lines[0] == ">"):
        lines.pop(0)
    if lines and lines[0] == "":
        lines.pop(0)  # the blank line that separates the fallback from the reply
    text = "\n".join(lines)
    return "" if text.lstrip().startswith(FORWARD_BODY) else text


#: The owner's mxid once known: `jarvis_live` tells a trusted caller from the owner by it.
OWNER = ""


def is_trigger(event: dict, senders: Collection[str], text: str) -> bool:
    """Only an exact mxid of `senders` (the owner, then the trusted), `@jarvis` as the first word."""
    return event.get("sender") in senders and bool(TRIGGER.match(text))


# ---- hits store ---------------------------------------------------------


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "hai" / "jarvis"


def _connect() -> sqlite3.Connection:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    d.chmod(0o700)
    path = d / "hits.db"
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    path.chmod(0o600)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS hits(event_id TEXT PRIMARY KEY, room_id TEXT, "
               "ts INTEGER, seen_at INTEGER, text TEXT, status TEXT)")
    # Who sent it picks the tools a resumed hit runs with; the talk it ran in and the event id
    # of the answer posted for it let a reply continue that talk. A store from before has none.
    have = {row[1] for row in db.execute("PRAGMA table_info(hits)")}
    for column in ("sender", "talk_id", "answer_id"):
        if column not in have:
            db.execute(f"ALTER TABLE hits ADD COLUMN {column} TEXT")
    return db


def record(event_id: str, room_id: str, ts: int, text: str, status: str = "new",
           sender: str = "") -> bool:
    """Store a hit; False when the event id was already there (a replay)."""
    with contextlib.closing(_connect()) as db, db:
        cur = db.execute("INSERT OR IGNORE INTO hits (event_id, room_id, ts, seen_at, text, status,"
                         " sender) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (event_id, room_id, ts, int(time.time() * 1000), text, status, sender))
        return cur.rowcount == 1


def unfinished(since_ms: int) -> list[tuple[str, str, int, int, str, str]]:
    """Hits first seen at or after `since_ms` whose turn never ended: a restart cut them off.
    (event_id, room_id, ts, seen_at, text, sender), oldest first; a hit with no sender stored
    is left out, since its tools cannot be chosen."""
    with contextlib.closing(_connect()) as db:
        return db.execute(
            "SELECT event_id, room_id, ts, seen_at, text, sender FROM hits WHERE seen_at >= ? "
            "AND status IN ('new', 'running') AND sender <> '' ORDER BY seen_at, rowid",
            (since_ms,)).fetchall()


def mark(event_id: str, status: str) -> None:
    with contextlib.closing(_connect()) as db, db:
        db.execute("UPDATE hits SET status = ? WHERE event_id = ?", (status, event_id))


def link(event_id: str, talk_id: str, answer_id: str = "") -> None:
    """The talk a hit ran in, and the event id of the answer posted into the chat ("" for none)."""
    with contextlib.closing(_connect()) as db, db:
        db.execute("UPDATE hits SET talk_id = ?, answer_id = ? WHERE event_id = ?",
                   (talk_id, answer_id, event_id))


def talk_of(event_id: str, sender: str) -> str:
    """The talk of the hit `event_id` is, or whose posted answer it is, when `sender` sent that
    hit too; "" otherwise. Someone else's talk is never handed over: it ran with their tools."""
    if not event_id:
        return ""
    with contextlib.closing(_connect()) as db:
        row = db.execute("SELECT talk_id FROM hits WHERE (event_id = ? OR answer_id = ?) "
                         "AND sender = ? AND talk_id <> '' ORDER BY seen_at DESC LIMIT 1",
                         (event_id, event_id, sender)).fetchone()
    return row[0] if row else ""


def count_since(ms: int, statuses: tuple[str, ...]) -> int:
    """Hits first seen at or after `ms` (epoch ms) whose status is one of `statuses`."""
    marks = ",".join("?" * len(statuses))
    with contextlib.closing(_connect()) as db:
        return db.execute(f"SELECT COUNT(*) FROM hits WHERE seen_at >= ? AND status IN ({marks})",
                          (ms, *statuses)).fetchone()[0]


def missed_between(start_ms: int, end_ms: int) -> list[tuple[int, str]]:
    """(ts ms, text) of the hits sent in [start, end) that were never answered live: over
    the rate limit, or first seen more than `LATE_MS` after they were sent. Oldest first."""
    with contextlib.closing(_connect()) as db:
        return db.execute(
            "SELECT ts, text FROM hits WHERE ts >= ? AND ts < ? "
            "AND (status = 'rate-limited' OR seen_at - ts > ?) ORDER BY ts",
            (start_ms, end_ms, LATE_MS)).fetchall()


def prune(days: int = 30) -> int:
    cutoff = int((time.time() - days * 86400) * 1000)
    with contextlib.closing(_connect()) as db, db:
        return db.execute("DELETE FROM hits WHERE seen_at < ?", (cutoff,)).rowcount


# ---- sync loop ----------------------------------------------------------


def sync_filter(senders: list[str]) -> str:
    none = {"not_types": ["*"]}
    return json.dumps({
        "presence": none, "account_data": none,
        "room": {"ephemeral": none, "account_data": none, "state": none,
                 "timeline": {"types": KINDS, "senders": senders, "limit": 50}},
    }, separators=(",", ":"))


def _load_batch() -> str:
    try:
        return (state_dir() / "next_batch").read_text().strip()
    except OSError:
        return ""


def _save_batch(token: str) -> None:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = d / "next_batch.tmp"
    tmp.write_text(token)
    tmp.replace(d / "next_batch")


def _events(response: dict) -> list[dict]:
    out = []
    for room, data in ((response.get("rooms") or {}).get("join") or {}).items():
        for e in (data.get("timeline") or {}).get("events") or []:
            if isinstance(e, dict) and e.get("type") in KINDS:
                out.append({**e, "room_id": room})
    return out


async def _texts(events: list[dict]) -> list[str]:
    """The stripped text of each event; "" when it cannot be read."""
    encrypted = [e for e in events if e["type"] == "m.room.encrypted"]
    opened = iter(await decrypt(encrypted))
    out = []
    for e in events:
        content = e.get("content") or {}
        if e["type"] == "m.room.encrypted":
            got = next(opened)
            if got is None:
                out.append("")
                continue
            # the relation stays in the clear on an encrypted event, so an edit is seen
            content = {"body": got["body"], "msgtype": got.get("msgtype"),
                       "m.relates_to": content.get("m.relates_to")}
        out.append(strip_fallback(content))
    return out


async def watch(on_hit: Callable[[str, str, int, str, bool, str], Awaitable[None]], *,
                trusted: Callable[[], Iterable[str]] = lambda: (),
                ready: Callable[[], Awaitable[None]] | None = None,
                poll_timeout_ms: int = 30000, cycles: int | None = None) -> None:
    """Long-poll `/sync` as the watch device; `cycles` bounds the loop for tests and checks.
    `trusted` is read on every sync, so a change in the owner's file applies without a restart
    (a callable: `jarvis_live` imports this module, never the reverse). `ready` is awaited once,
    as soon as `OWNER` is known: a hit decided before that reads as a stranger's."""
    global OWNER
    since, owner, failures, done = _load_batch(), "", 0, 0
    while cycles is None or done < cycles:
        token = _read("matrix-watch-token")
        base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
        try:
            if not token:
                raise httpx.HTTPError("no watch token")
            async with httpx.AsyncClient(
                    timeout=poll_timeout_ms / 1000 + 30,
                    headers={"Authorization": f"Bearer {token}"}) as http:
                if not owner:
                    who = await http.get(f"{base}{PREFIX}v3/account/whoami")
                    who.raise_for_status()
                    owner = who.json().get("user_id", "")
                if not owner:
                    raise httpx.HTTPError("no owner id")
                OWNER = owner
                if ready:
                    await ready()
                    ready = None
                senders = [owner, *(u for u in trusted() if u and u != owner)]
                params = {"set_presence": "offline", "filter": sync_filter(senders),
                          "timeout": poll_timeout_ms if since else 0}
                if since:
                    params["since"] = since
                got = await http.get(f"{base}{PREFIX}v3/sync", params=params)
                if got.status_code == 400 and since:
                    since = ""  # the server forgot our position: start over, replaying nothing
                    continue
                got.raise_for_status()
                response = got.json()
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            failures += 1
            log.warning("jarvis watch: %s", type(exc).__name__)
            await asyncio.sleep(min(60, 2 ** failures))
            continue
        failures = 0
        events = _events(response) if since else []  # the first sync only sets the position
        for e, text in zip(events, await _texts(events), strict=True):
            if not is_trigger(e, senders, text):
                continue
            ts = int(e.get("origin_server_ts") or 0)
            if record(e.get("event_id", ""), e["room_id"], ts, text, sender=e["sender"]):
                await on_hit(e.get("event_id", ""), e["room_id"], ts, text,
                             time.time() * 1000 - ts > LATE_MS, e["sender"])
        nxt = response.get("next_batch")
        if isinstance(nxt, str) and nxt:
            since = nxt
            _save_batch(nxt)  # after the hits are stored: a crash replays into a no-op record
        done += 1

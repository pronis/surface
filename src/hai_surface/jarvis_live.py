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
    trusted_tools = [...]   # their tools: may narrow `TRUSTED_TOOLS`, never widen it
    reply    = false        # post the answer into the room of the call, as `Jarvis: <answer>`
    morning_chats = false   # the Morning brief's Chats section (brief.py `chats`); off by default

A trusted caller never reaches the owner's vault, memory, profile or code: their tools are at
most `TRUSTED_TOOLS` (no `knowledge_search`, `docs`, `recent_commits` or `code`), and their turn's
agent is created `private`, so the engine leaves `MEMORY.md` and `USER.md` out of its prompt.

A missing file is the defaults (disabled). A file that is corrupt, or that lists a tool outside
`DEFAULT_TOOLS` (`TRUSTED_TOOLS` for `trusted_tools`), or has a wrongly typed key, logs once per read and counts as disabled: a
config nobody can trust never turns the feature on, and a widened tool list is refused whole
rather than trimmed, so the owner sees it stop. The watcher starts only if the file enables it
at startup, so a change needs a surface restart.
"""

from __future__ import annotations

import asyncio
import glob
import hashlib
import logging
import mimetypes
import os
import re
import time
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

from hai_surface import inbox, jarvis_turn, jarvis_watch, llm, matrix_notify, talks
from hai_surface.config import SURFACE, token_for
from hai_surface.matrix_notify import PREFIX, _read, _state, localpart

log = logging.getLogger("hai_surface.jarvis_live")

HOUR_MS = 3600 * 1000
#: Everything a trusted caller may be given: nothing that reads the owner's vault, memory or code.
#: `today` is his calendar: the engine asks him before each of their reads (hai-os D.131).
TRUSTED_TOOLS = ("think", "calculator", "today", "system_status")
#: How far back a hit a restart cut off is still run again when the watcher starts.
RESUME_MS = 24 * HOUR_MS
#: One hit's own message in `history()`: its text, and a timestamp within this many ms.
SAME_MS = 2000
#: Statuses of a hit whose turn was started: what the hourly rate counts.
RESUME_ASK = ("Your answer to the request above never reached the chat: the turn was cut off. "
              "Answer it now from what you already found; call a tool only for what is missing.")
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
    trusted_tools: tuple[str, ...] = TRUSTED_TOOLS
    files: tuple[str, ...] = ()
    file_max_mb: int = 25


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
            trusted_tools=tuple(_names(raw.get("trusted_tools", list(Settings.trusted_tools)))),
            files=tuple(_names(raw.get("files", []))),
            file_max_mb=_count(raw.get("file_max_mb", Settings.file_max_mb)))
        if not set(out.tools) <= set(jarvis_turn.DEFAULT_TOOLS):
            raise ValueError("tools")
        if not set(out.trusted_tools) <= set(TRUSTED_TOOLS):
            raise ValueError("trusted_tools")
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


MAX_FILES = 3
FILE_LINE = re.compile(r"^[ \t]*\[file:[ \t]*([^\]\n]*?)[ \t]*\][ \t]*$", re.M)


def split_files(answer: str) -> tuple[str, list[str]]:
    """The answer without its `[file: name]` lines, and those names in order."""
    names = FILE_LINE.findall(answer)
    return FILE_LINE.sub("", answer).strip(), names


def find_file(name: str, folders: Iterable[str], max_bytes: int) -> Path | None:
    """The one file called exactly `name` inside the allowed folders, or None.

    A name is a bare file name: a path or a glob pattern finds nothing, a symlink counts only
    where its target is inside the folder too, and two files of that name are none."""
    if not name or name != Path(name).name or name.startswith(".") or glob.has_magic(name):
        return None
    found: set[Path] = set()
    for folder in folders:
        root = Path(folder).expanduser().resolve()
        if not root.is_dir():
            continue
        for candidate in root.rglob(name):
            real = candidate.resolve()
            if real.is_file() and real.is_relative_to(root):
                found.add(real)
    if len(found) != 1:
        return None
    (one,) = found
    return one if one.stat().st_size <= max_bytes else None


async def post_reply(room: str, event_id: str, text: str,
                     files: Sequence[Path] = ()) -> str | None:
    """The answer into `room` as the owner, each file first; the text's event id ("" with no
    text), None when any part did not go. The txn ids are the hit's, so a retry of the same hit
    cannot post twice."""
    token = _read("matrix-owner-token")
    if not token:
        return None
    base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
    txn = "jarvis-" + hashlib.sha256(event_id.encode()).hexdigest()[:24]
    send = f"{base}{PREFIX}v3/rooms/{quote(room, safe='')}/send/m.room.message/"
    try:
        async with httpx.AsyncClient(timeout=60.0,
                                     headers={"Authorization": f"Bearer {token}"}) as http:
            for i, file in enumerate(files):
                data = file.read_bytes()
                mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                up = await http.post(f"{base}/_matrix/media/v3/upload", content=data,
                                     params={"filename": file.name},
                                     headers={"Content-Type": mime})
                if up.status_code != 200:
                    return None
                got = await http.put(f"{send}{txn}-f{i}", json={
                    "msgtype": "m.file", "body": file.name, "filename": file.name,
                    "url": up.json()["content_uri"], "info": {"mimetype": mime, "size": len(data)}})
                if got.status_code != 200:
                    return None
            if not text:
                return ""
            got = await http.put(f"{send}{txn}",
                                 json={"msgtype": "m.text", "body": f"Jarvis: {text}"})
            return str(got.json().get("event_id") or "") if got.status_code == 200 else None
    except (httpx.HTTPError, OSError, KeyError, ValueError, AttributeError):
        return None


def continued(gw, quoted: dict | None, sender: str, late: bool) -> str:
    """The talk a reply continues: the quoted message is an earlier hit of the same sender, or
    the answer posted for one. "" (a fresh talk) for a late hit, whose turn runs with no tools
    the agent could match, for a talk running or open in the cockpit (two writers), or gone."""
    if late or not quoted:
        return ""
    talk_id = jarvis_watch.talk_of(str(quoted.get("id") or ""), sender)
    if not talk_id or talk_id in jarvis_turn.RUNNING or talk_id == gw._talk_id:
        return ""
    try:
        return talk_id if talks.load(talk_id).get("agent_id") else ""
    except (OSError, ValueError):
        return ""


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
        if cfg.rate and jarvis_watch.count_since(
                int(time.time() * 1000) - HOUR_MS, STARTED) >= cfg.rate:  # 0: no limit
            jarvis_watch.mark(event_id, "rate-limited")
            await gw._announce("@jarvis", "Over the hourly limit, not answered")
            return
        jarvis_watch.mark(event_id, "running")
        context = (await context_of(room, text, ts, cfg.context)
                   if cfg.context > 0 and await needs_context(
                       token_for(gw.config.tokens, SURFACE), text) else [])
        quoted = await matrix_notify.quoted(room, event_id)
        # A hit a restart cut off continues its own talk: the agent kept what it gathered, so it
        # is asked for the answer, never to start over (2026-11-15: a rerun redid 20 tool calls).
        cut_off = continued(gw, {"id": event_id}, sender, late)
        # A reply to an earlier call or its answer continues that talk, which already holds it.
        same = cut_off or continued(gw, quoted, sender, late)
        talk_id = await jarvis_turn.run_hit(gw.config, text=RESUME_ASK if cut_off else text,
                                            context=[] if cut_off else context, network=network,
                                            room=name, late=late, quoted=None if same else quoted,
                                            talk_id=same,
                                            tools=cfg.tools if own else cfg.trusted_tools,
                                            private=not own,
                                            on_talk=lambda t: jarvis_watch.link(event_id, t))
        answer_id = ""
        failed = talks.load(talk_id)["messages"][-1].get("role") == "note"
        status = "failed" if failed else "answered"
        if not failed and cfg.reply:
            messages = talks.load(talk_id)["messages"]
            answer = next((str(m.get("content") or "").strip() for m in reversed(messages)
                           if m.get("role") == "assistant"), "")
            body, names = split_files(answer)
            # Files only for the owner's own call, only from the folders he listed; the walk
            # runs off the event loop, since a listed folder can be large.
            found = [await asyncio.to_thread(find_file, n, cfg.files, cfg.file_max_mb << 20)
                     if own else None for n in names[:MAX_FILES]]
            missing = [n for n, f in zip(names[:MAX_FILES], found, strict=True) if f is None]
            missing += names[MAX_FILES:]
            if missing:
                body = f"{body}\n(not sent: {', '.join(missing)})".strip()
            files = [f for f in found if f is not None]
            sent = await post_reply(room, event_id, body, files) if body or files else ""
            if not body and not files:  # an empty turn is not an answer: say so, never "answered"
                talks.save(talk_id, [*messages, {"role": "note",
                                                 "content": "@jarvis wrote no answer, nothing was sent"}])
                status = "failed"
            elif sent is None:
                talks.save(talk_id, [*messages, {"role": "note", "content": "@jarvis reply not sent"}])
                status = "reply-failed"
            answer_id = sent or ""
        jarvis_watch.link(event_id, talk_id, answer_id)
        jarvis_watch.mark(event_id, status)
        # Never the text, the room or the reply: the notice can show on a screen others see.
        await gw._announce("@jarvis", {"failed": "Failed, see Talk",
                                       "reply-failed": "Reply not sent, see Talk"}.get(
                                           status, "Answered in Talk"),
                           opens={"surface": "talk", "talk": talk_id})
    except Exception as exc:  # noqa: BLE001 - one hit never takes the watcher down
        log.warning("@jarvis hit failed: %s", type(exc).__name__)
        jarvis_watch.mark(event_id, "failed")


async def watch(gw) -> None:
    """The watcher: each hit is its own task, so the sync loop never waits on a turn."""
    async def spawn(event_id: str, room: str, ts: int, text: str, late: bool, sender: str) -> None:
        task = asyncio.create_task(on_hit(gw, event_id, room, ts, text, late, sender))
        TASKS.add(task)
        task.add_done_callback(TASKS.discard)

    # A hit a restart cut off (still new or running) is run again, once per start, as late or
    # on time as it was when first seen; a day bounds how far back, and so a crash loop. Only once
    # the owner's id is known: before it, his own resumed hits were all marked skipped (2026-11-12).
    async def resume() -> None:
        for event_id, room, ts, seen_at, text, sender in jarvis_watch.unfinished(
                int(time.time() * 1000) - RESUME_MS):
            await spawn(event_id, room, ts, text, seen_at - ts > jarvis_watch.LATE_MS, sender)

    await jarvis_watch.watch(spawn, trusted=lambda: settings().trusted, ready=resume)


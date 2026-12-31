"""The Morning and Evening pages, mail, the calendar drawer and the journal: reads off disk and saves."""

from __future__ import annotations

import sqlite3
import time
from typing import TYPE_CHECKING

import httpx
from websockets.asyncio.server import ServerConnection

from surface import (
    brief,
    calendars,
    day,
    drawer_calendar,
    facts,
    jobs,
    mail_picks,
    morning,
    proposals,
    sources,
    tailnet,
    week,
)
from surface.config import SURFACE, token_for
from surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from surface.gateway import _Client


@handles("morning", principal=COCKPIT_ONLY)
async def on_morning(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The Morning page's greeting and mail (morning.py), read off
    # Thunderbird's offline store for the cockpit alone. ~2 s of mbox
    # parsing, so beside the socket's other messages, not ahead of them.
    gw._background(gw.private(
        connection, "morning.read", lambda: read_morning(gw, client, message.get("date"))))


@handles("calendars.add", "calendars.remove", "calendars.copy")
async def on_calendars_change(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    kind = message.get("type")
    # The calendars the composition keeps (calendars.py), cockpit only; an add fetches its
    # address (up to 10 s), so in the background like the morning's.
    def change() -> list[dict]:
        if kind == "calendars.remove":
            return calendars.remove(client.principal, message.get("id"))
        if kind == "calendars.copy":
            return calendars.copy(client.principal, message.get("id"), message.get("account"),
                                  message.get("calendar"))
        if message.get("server") or message.get("account"):
            return calendars.add_caldav(client.principal, message.get("name"),
                                        message.get("server"), message.get("account"))
        return calendars.add(client.principal, message.get("name"), message.get("address"))

    gw._background(gw.private(connection, "calendars.list", lambda: {"calendars": change()}))


@handles("mail.connect", principal=COCKPIT_ONLY)
async def on_mail_connect(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # One more account for the mail panel, connected through the engine
    # (sources.connect_mail); its login takes seconds, so in the background.
    gw._background(gw.private(
        connection, "mail.connected", lambda: connect_mail(gw, client, message)))


@handles("mail.seen", principal=COCKPIT_ONLY)
async def on_mail_seen(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # An opened message marked read on its server (sources.mark_seen).
    gw._background(gw.private(
        connection, "mail.marked", lambda: mark_seen(gw, client, message)))


@handles("mail.dismiss", principal=COCKPIT_ONLY)
async def on_mail_dismiss(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The done button on an Important row: off the list for good, logged, and read on its server.
    gw._background(gw.private(
        connection, "mail.dismissed", lambda: dismiss_mail(gw, client, message)))


@handles("mail.rank", principal=COCKPIT_ONLY)
async def on_mail_rank(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The mail the morning addon's job rated Important and is still unread (mail_picks.important).
    gw._background(gw.private(
        connection, "mail.ranked", lambda: rank_mail(gw, client)))


@handles("prospects.calendar")
async def on_calendar_read(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The drawer's Calendar tab (drawer_calendar.py), answered to the asker only. The kind keeps
    # its old name: the prospects addon's Events and News tabs share the drawer and its socket.
    await gw.private(connection, "prospects.calendar", drawer_calendar.read)


@handles("day", principal=COCKPIT_ONLY)
async def on_day(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The evening half of that page (day.py): commits, desk time, runs.
    # ~2 s of git subprocesses: in the background like the morning's.
    gw._background(gw.private(
        connection, "day.read", lambda: read_day(gw, client, message.get("date"))))


@handles("journal.read", principal=COCKPIT_ONLY)
async def on_journal_read(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Today's objective and journal alone, read again when the Morning page comes
    # on screen: an edit made in Obsidian shows without the whole day's read.
    await gw.private(connection, "journal.read", lambda: read_journal(gw, client))


@handles("memory.review", principal=COCKPIT_ONLY)
async def on_memory_review(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The evening's look at what the fact store adds to every prompt.
    await gw.private(connection, "memory.reviewed",
                       lambda: review_memory(gw, client, message.get("date")))


@handles("memory.archive", principal=COCKPIT_ONLY)
async def on_memory_archive(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "memory.archived", lambda: archive_memory(
        gw, client, message.get("texts"), message.get("restore") is True,
        message.get("seen")))


@handles("proposals.list", "proposals.act", principal=COCKPIT_ONLY)
async def on_proposals(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The evening's look at what the machine changed or proposes (proposals.py).
    # An act can run git or pronis-memory: in the background, off the socket's loop.
    gw._background(gw.private(
        connection, "proposals.listed", lambda: review_proposals(gw, client, message)))


@handles("brief", principal=COCKPIT_ONLY)
async def on_brief(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The local model's start-of-day direction or evening reflection
    # (brief.py). Slow, so it runs beside the socket's other messages.
    gw._background(gw.private(
        connection, "brief.read",
        lambda: read_brief(gw, client, message.get("part"), message.get("force"),
                                message.get("date"))))


@handles("brief.switch", principal=COCKPIT_ONLY)
async def on_brief_switch(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # A chat part's tick on the Morning page (brief.switch); answered as the part, read
    # again, so ticking it on starts the reading and ticking it off shows it off.
    gw._background(gw.private(
        connection, "brief.read",
        lambda: switch_brief(gw, client, message.get("part"), message.get("on"),
                             message.get("chats"), message.get("date"))))


@handles("brief.edit", principal=COCKPIT_ONLY)
async def on_brief_edit(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The owner's rewrite of that text, today's or a past day's; answered as the text itself.
    await gw.private(connection, "brief.read", lambda: edit_brief(
        gw, client, message.get("part"), message.get("text"), message.get("date")))


@handles("work", principal=COCKPIT_ONLY)
async def on_work(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # One local-model summary per repository committed to today (brief.work).
    gw._background(gw.private(
        connection, "work.read", lambda: read_work(gw, client, message.get("date"))))


@handles("journal.save", principal=COCKPIT_ONLY)
async def on_journal_save(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Writes into the owner's vault, so the cockpit's alone too.
    await gw.private(connection, "journal.saved",
                       lambda: save_journal(gw, client, message.get("text"),
                                                         message.get("base", ""),
                                                         message.get("section"),
                                                         message.get("date")))


@handles("tailnet")
async def on_tailnet(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The dots under the face: the server node and anyone else online.
    gw._background(gw.private_async(connection, "tailnet.read", tailnet.read))


def read_morning(gw, client: _Client, when=None) -> dict:
    # Every coding agent's child holds the surface token and reaches this
    # socket: the owner's inbox is not theirs to read.
    past = day.parse_date(when)
    if past:
        # Mail has no history: a past day never asks the engine for it.
        return morning.read(past=past)
    try:
        engine = sources.engine_mail(gw.config)
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        # The engine down or refusing leaves Thunderbird's accounts on the page.
        engine = {"error": str(exc)}
    try:
        waiting = gw.inbox.morning()
    except (OSError, sqlite3.Error) as exc:
        waiting = {"error": str(exc), "waiting": 0, "threads": []}
    return {**morning.read(engine), "inbox": waiting, "objective": day.objective()}


def connect_mail(gw, client: _Client, message: dict) -> dict:
    # The same principal as the read: an agent holding the surface token must
    # not attach a mailbox of its choosing to the owner's page and index.
    return sources.connect_mail(gw.config, message)


def mark_seen(gw, client: _Client, message: dict) -> dict:
    return sources.mark_seen(gw.config, message)


def dismiss_mail(gw, client: _Client, message: dict) -> dict:
    done = mail_picks.dismiss(message.get("key"), message.get("how", "button"))
    marks = done.pop("marks", None) or []
    if marks:
        # Hidden and logged already: a server that refuses the mark leaves it unread there only.
        try:
            for mark in marks:
                sources.mark_seen(gw.config, mark)
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            return {**done, "seen": False, "seen_error": str(exc)[:200]}
        return {**done, "seen": True}
    return done


def read_day(gw, client, when=None):
    past = day.parse_date(when)
    return day.read(day.noon(past) if past else None)


def read_journal(gw, client):
    return {"date": f"{day.midnight():%Y-%m-%d}", "journal": day.journal(),
            "objective": day.objective()}


def review_memory(gw, client, when=None):
    past = day.parse_date(when)
    if past:
        return {"date": past.isoformat(), **facts.review(day.noon(past).timestamp())}
    return facts.review()


def archive_memory(gw, client, texts, restore, seen=None):
    # Moves the owner's remembered facts out of every prompt: the cockpit's alone.
    # `seen` is every text the review listed; acting on the panel marks them all
    # reviewed, so `texts` may be empty ("keep all") when something was seen.
    seen = [] if seen is None else seen
    if (not isinstance(texts, list) or len(texts) > facts.MAX_PICK
            or not isinstance(seen, list) or len(seen) > facts.MAX_SEEN
            or not 0 < len(texts) + len(seen)
            or not all(isinstance(t, str) for t in texts + seen)):
        raise ValueError(f"memory.archive needs 1 to {facts.MAX_PICK} fact texts")
    moved = (facts.restore if restore else facts.archive)(texts) if texts else 0
    if seen and not restore:
        facts.mark_reviewed(seen)
    return {"moved": moved, "restored": restore, **facts.review()}


def review_proposals(gw, client, message):
    # Approving puts code and repositories into force: the cockpit's alone.
    if message.get("type") == "proposals.list":
        return proposals.listing()
    return proposals.act(message.get("id"), message.get("action"))


def read_brief(gw, client, part, force, when=None):
    # The model reads the owner's private files and mail: the cockpit alone.
    job = brief.WRITTEN_BY.get(part)
    job_off = False
    if job:
        job_off = not jobs.enabled(gw.config.jobs_toml, job)
    if part == "week":
        # The last finished work week, or a past day's own week, read from its journal notes (week.py).
        return week.read(token_for(gw.config.tokens, SURFACE), force is True,
                         seen=day.parse_date(when), job_off=job_off)
    past = day.parse_date(when)
    if past and part not in brief.CHAT_PARTS:
        # A day that is over is read from the cache and never written: no model call.
        return brief.past(part, day.noon(past))
    # A chat part reads that day's chats as they stood, kept like today's once read.
    return brief.read(token_for(gw.config.tokens, SURFACE), part, force is True,
                      now=brief.as_of(part, past) if past else None, job_off=job_off)


def switch_brief(gw, client, part, on, count=None, when=None):
    # Reads the owner's chats once on: the cockpit alone.
    if not isinstance(on, bool):
        raise ValueError("brief.switch needs on: true or false")
    brief.switch(part, on, count)
    return read_brief(gw, client, part, None, when)


def edit_brief(gw, client, part, text, when=None):
    # It becomes the day's note section (the week's, for the week): the cockpit alone.
    past = day.parse_date(when)
    if part == "week":
        return week.edit(text, seen=past)
    return brief.edit(part, text, now=day.noon(past) if past else None, past=bool(past))


def read_work(gw, client, when=None):
    # Commit text is the owner's: the cockpit alone. Summaries come from the work-summary job.
    if past := day.parse_date(when):
        # The summaries a past day kept; the model is not asked for the rest.
        kept = brief.work_cached(day.noon(past)) or {}
        repos = kept.get("repos") or {}
        return {"date": past.isoformat(), "repos": repos, "overall": kept.get("overall") or "",
                "places": brief.places(list(repos), now=False)}
    kept = brief.work_cached() or {}
    repos = kept.get("repos") or {}
    return {"date": time.strftime("%Y-%m-%d"), "repos": repos, "overall": kept.get("overall") or "",
            "places": brief.places(list(repos))}


def rank_mail(gw, client):
    # Mail is the owner's and strangers' text: the cockpit alone.
    # Every pick: the page shows ten mails, or grouped by person, ten senders.
    return mail_picks.important(shown=None)


def save_journal(gw, client, text, base="", section=None, date=None):
    if not isinstance(text, str) or not isinstance(base, str):
        raise ValueError("journal.save needs a text and its base")
    if past := day.parse_date(date):
        # An earlier day's journal: that note alone, with that day's facts and
        # never today's reflection; its objective was the morning's and stays.
        if section not in (None, "journal"):
            raise ValueError("only an earlier day's journal can be edited, not its objective")
        return day.save(text, base, now=day.noon(past))
    if section == "objective":
        return day.save_objective(text, base)
    if section not in (None, "journal"):
        raise ValueError(f"no journal section {section!r}")
    return day.save(text, base, reflection=brief.reflection(), work=brief.work_cached())

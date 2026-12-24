"""The Inbox panel and the Messages notices: what Matrix and the composition raise on the owner's screen."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import TYPE_CHECKING

import httpx
from websockets.asyncio.server import ServerConnection

from surface import chats, dbus_daemon, health, inbox
from surface.agui import EventType as AG
from surface.agui import event
from surface.config import CLAUDE_CODE, COCKPIT, SURFACE, token_for
from surface.handlers import ANY, COCKPIT_ONLY, handles
from surface.name import NAME
from surface.pronis_env import env as read_env

if TYPE_CHECKING:
    from surface.gateway import _Client

logger = logging.getLogger(__name__)

# What the Inbox panel may ask; each is answered with the panel's whole view.
INBOX_ACTIONS = ("inbox", "inbox.prefs", "inbox.draft", "inbox.redraft", "inbox.done",
                 "inbox.reopen", "inbox.about")
# How long a conversation must stay quiet before its reply is drafted, so a burst
# of messages is answered once rather than once per message. A draft is several model
# calls, so one wasted on a message the next second replaced costs the owner a wait.
INBOX_SETTLE_S = float(read_env("PRONIS_INBOX_SETTLE_S") or 15.0)
def _capped(value: object, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


# `notify` is open to every agent token: what it may put on the owner's screen is bounded.
NOTIFY_SUMMARY_MAX, NOTIFY_BODY_MAX, NOTIFY_APP_MAX = 200, 2000, 100
# Claude Code's question notices are named `question-<session>` (claude_permission_hook.question_ref).
QUESTION_REF = "question-"


@handles(*INBOX_ACTIONS, principal=COCKPIT_ONLY)
async def on_inbox(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    kind = message.get("type")
    # The owner's conversations and his replies to them: the cockpit's alone,
    # answered privately, and never an event, so never in the session log.
    if kind == "inbox":
        # A plain read changes nothing, so it answers off the socket's turn (it took up to 4.8 s).
        gw._background(gw.private(connection, "inbox.read",
                                  lambda: inbox_act(gw, client, message)))
        return
    await gw.private(connection, "inbox.read",
                       lambda: inbox_act(gw, client, message))
    # A plain read changes nothing: pushing after it made the page read again, forever.
    if kind != "inbox":
        await _inbox_push(gw)
        _inbox_kick(gw)


@handles("inbox.open", principal=COCKPIT_ONLY)
async def on_inbox_open(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "inbox.opened",
                             lambda: gw.inbox_open(client, message.get("id")))


@handles("notification.seen", "notification.open", principal=COCKPIT_ONLY)
async def on_notification(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.notice_seen(client, message)


@handles("notify", principal=ANY)
async def on_notify(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The composition's own notices (machine/notify.py) come in here rather than
    # through `notify-send`, so on Omarchy — where the shell owns the
    # desktop name and route `off` leaves it alone — they show on the
    # avatar once instead of on both. No `terminal` is taken from the
    # message: the sending process is walked to its pane as a bus
    # caller is, so the row dims when that tab is shown. The sender is
    # still alive here: its close waits for this loop to read the frame.
    urgency = message.get("urgency")
    sent_from = await asyncio.to_thread(
        dbus_daemon.socket_terminal,
        connection.remote_address[1], connection.local_address[1],
    )
    ref = _ref(client, message)
    if ref and ref[0] == CLAUDE_CODE and ref[1].startswith(QUESTION_REF):
        # Only the terminal's name: the phone's lock screen must not carry the question.
        gw.question_open(ref[1], f"{sent_from or 'Claude Code'} asks you a question")
    key = _capped(message.get("key"), NOTIFY_APP_MAX)
    body = _capped(message.get("body"), NOTIFY_BODY_MAX)
    fault = None
    if key.startswith(health.NOTICE_KEY):
        # An alert about this computer names the tab behind it, if one is.
        if fault := await asyncio.to_thread(health.notice_tab, gw.config, key):
            body = f"{body}. {fault['tab']} uses the most: {fault['uses']}."
    await gw._announce(
        _capped(message.get("summary"), NOTIFY_SUMMARY_MAX),
        body,
        urgency=urgency if urgency in (0, 1, 2) else 1,
        app_name=_capped(message.get("app_name"), NOTIFY_APP_MAX) or NAME,
        terminal=sent_from,
        quiet=message.get("quiet") is True,
        key=key,
        tab=fault["tab"] if fault else "",
        ref=ref,
    )


def _ref(client: _Client, message: dict) -> tuple[str, str] | None:
    ref = message.get("ref")
    return (str(client.principal), ref[:NOTIFY_APP_MAX]) if isinstance(ref, str) and ref else None


@handles("notify.done", principal=ANY)
async def on_notify_done(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Its sender says the notice is answered (a Claude Code question, in the terminal):
    # the row dims as if clicked. Keyed by principal, so one agent token never clears
    # what another put on the owner's screen.
    ref = _ref(client, message)
    if ref and ref[0] == CLAUDE_CODE and ref[1].startswith(QUESTION_REF):
        gw.question_closed(ref[1])
    key = gw._notice_refs.pop(ref, None) if ref else None
    if key is not None:
        await gw.emit([event(AG.CUSTOM, gw.translator.session_id,
                             name="notification.seen", value={"key": key})])


async def _inbox_take(gw, data: dict) -> None:
    """File one notification in the Inbox, if its app or sender is chosen. A
    broken store must never cost the notification itself, which already went out."""
    try:
        thread = await asyncio.to_thread(gw.inbox.take, data)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("inbox: notification not filed: %s", exc)
        return
    if thread is not None:
        await _inbox_route(gw, thread)
        await _inbox_push(gw)
        _inbox_kick(gw)


async def _inbox_route(gw, thread: object) -> str:
    """Give a card a desktop app raised its chat in Messages, when that app's
    network is bridged: the owner answers there, without leaving the cockpit."""
    try:
        want = await asyncio.to_thread(gw.inbox.route_wanted, thread)
        path = await chats.find_chat(*want) if want else ""
        if path:
            await asyncio.to_thread(gw.inbox.set_route, thread, path)
        return path
    except (OSError, sqlite3.Error, LookupError) as exc:
        logger.warning("inbox: no Messages chat looked up: %s", exc)
        return ""


async def _inbox_frame(gw) -> dict:
    try:
        waiting = await asyncio.to_thread(gw.inbox.waiting_count)
    except (OSError, sqlite3.Error):
        waiting = 0
    return {"type": "inbox.changed", "waiting": waiting}


async def _inbox_push(gw) -> None:
    """The waiting count to every cockpit socket. Not `emit`: a badge, not something
    that happened, and the conversations it counts stay out of the log."""
    frame = await _inbox_frame(gw)
    for client in gw._clients:
        if client.principal == COCKPIT:
            client.offer(frame)


def _inbox_kick(gw) -> None:
    gw._inbox_more = True
    if gw._inbox_task is None or gw._inbox_task.done():
        gw._inbox_task = asyncio.create_task(_inbox_drafts(gw))


async def _inbox_drafts(gw) -> None:
    """Draft every reply that is due, one at a time, then stop. A conversation
    still moving is waited out first, so a burst is answered once. A kick that
    lands while this runs is seen before it returns: nothing between the last
    look and the return yields to the loop."""
    while True:
        gw._inbox_more = False
        try:
            job = await asyncio.to_thread(gw.inbox.next_draft)
            if job is not None and job["quiet_s"] < INBOX_SETTLE_S:
                await asyncio.sleep(INBOX_SETTLE_S - job["quiet_s"])
                gw._inbox_more = True
            elif job is not None:
                await inbox.draft_thread(
                    gw.inbox, job, token_for(gw.config.tokens, SURFACE))
                await _inbox_push(gw)
                gw._inbox_more = True
        except (OSError, sqlite3.Error, LookupError, ValueError, RuntimeError,
                TypeError, httpx.HTTPError) as exc:
            logger.warning("inbox: drafting stopped: %s", exc)
            return
        except Exception:  # noqa: BLE001 - this task is the loop's outermost boundary
            logger.exception("inbox: drafting stopped")
            return
        if not gw._inbox_more:
            return


async def inbox_replies_once(gw) -> int:
    """Close each waiting bridged thread whose room's newest message is the owner's
    own and newer than the thread's last incoming one (he answered on his phone or
    in Messages), with that message as its reply. A thread reading dismissed first
    (opening a chat to answer reads it) becomes a reply the same way. Each look also
    keeps the room's newest messages for the card, so his answer shows on his side.
    Pushes only when something changed: a push on a plain look would make the
    cockpit read again, which is the loop 860afc4 ended."""
    closed, changed = 0, False
    try:
        waiting = await asyncio.to_thread(gw.inbox.waiting_rooms)
        dismissed = await asyncio.to_thread(gw.inbox.dismissed_rooms)
        for (thread, path, last_at), close in [
                *((r, gw.inbox.replied_elsewhere) for r in waiting),
                *((r, gw.inbox.replied_after_reading) for r in dismissed)]:
            room = chats.room_of(path)
            told = await chats.history(room, inbox.CONTEXT_MESSAGES) if room else []
            if not told:
                continue
            changed |= await asyncio.to_thread(gw.inbox.save_history, thread, told)
            newest = told[-1]
            if (newest.get("from_me") and newest.get("at", 0) > last_at
                    and await asyncio.to_thread(close, thread, last_at, newest["text"])):
                closed += 1
    except (OSError, sqlite3.Error) as exc:
        logger.warning("inbox: reply check stopped: %s", exc)
    if closed or changed:
        await _inbox_push(gw)
    return closed


def inbox_act(gw, client: _Client, message: dict) -> dict:
    # A coding agent holds the surface token and reaches this socket: the owner's
    # conversations, and what he answers in them, are not its to read or write.
    kind, thread = message.get("type"), message.get("id")
    if kind == "inbox.prefs":
        gw.inbox.save_prefs(message.get("apps"), message.get("people"),
                              message.get("read_clears"), message.get("tab_count"))
    elif kind == "inbox.draft":
        gw.inbox.edit(thread, message.get("text"))
    elif kind == "inbox.redraft":
        gw.inbox.redraft(thread)
    elif kind == "inbox.done":
        gw.inbox.done(thread, message.get("how"), message.get("text"))
    elif kind == "inbox.reopen":
        gw.inbox.reopen(thread)
    elif kind == "inbox.about":
        gw.inbox.save_about(message.get("who"), message.get("text"))
    return gw.inbox.view()


async def watch_inbox_replies(gw) -> None:
    while True:
        await asyncio.sleep(inbox.reply_check_s())
        try:
            await inbox_replies_once(gw)
        except Exception as exc:  # noqa: BLE001 - one bad room must not end the gateway's gather
            logger.warning("inbox: reply check failed: %s", type(exc).__name__)

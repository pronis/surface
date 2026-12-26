"""The chat page's own kinds: resync, a chat turn, approvals, held answers, talks, and the
session list and replay."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from surface import chats, talks, terminal
from surface.agui import EventType as AG
from surface.agui import event
from surface.config import COCKPIT, PHONE
from surface.handlers import ANY, COCKPIT_ONLY, TALK, handles

if TYPE_CHECKING:
    from surface.gateway import _Client

logger = logging.getLogger(__name__)


@handles("resync", principal=ANY)
async def on_resync(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    client.desynced = True
    client.offer({"type": "RESYNC"})


@handles("chat", principal=TALK)
async def on_chat(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    if gw._chat is None:
        return
    kind = message.get("type")
    # A task, not an await: an approval sent on this socket during the turn
    # is read by this loop, and the turn may run until it is answered.
    if client.turn is not None and not client.turn.done():
        await connection.send(json.dumps(gw.stamp(event(
            AG.CUSTOM, gw.translator.session_id, name="refused",
            value={"type": kind, "error": "a reply is still coming; ask once it ends"},
        ))))
    else:
        client.turn = asyncio.create_task(gw._chat_turn(message))
        gw._brief_tasks.add(client.turn)
        client.turn.add_done_callback(gw._brief_tasks.discard)


#: The page's own context rules (cockpit/model.js `MAX_CHAT`, `STOPPED_REPLY`): a turn
#: asked with no page behind it carries the context a page would have sent.
MAX_CHAT = 40
STOPPED_REPLY = "(stopped before answering)"


async def ask_in_talk(gw, connection: ServerConnection, client: _Client, text: str) -> None:
    """`text` as the live talk's next question, its context taken from the gateway's
    own transcript: how the wake word's service, which has no page, asks."""
    said = [m for m in gw.state.messages
            if (m.get("content") or m.get("stopped")) and m.get("role") != "note"][-MAX_CHAT:]
    history = [{"role": m["role"], "content": m.get("content") or STOPPED_REPLY} for m in said]
    await on_chat(gw, connection, client,
                  {"type": "chat", "messages": [*history, {"role": "user", "content": text}]})


@handles("chat.regenerate", principal=TALK)
async def on_chat_regenerate(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """Ask the last question again: the thread goes back to before it, and the page's
    `messages` (its context, ending on that question, as for `chat`) are asked again, so
    the question is said once and the answer it had is gone."""
    asked = [i for i, m in enumerate(gw.state.messages) if m.get("role") == "user"]
    history = message.get("messages") or []
    busy = gw.state.replying() or gw._turn is not None
    if busy or not asked or not history or history[-1].get("role") != "user":
        error = "a reply is still coming; ask once it ends" if busy else "nothing asked yet"
        await connection.send(json.dumps(gw.stamp(event(
            AG.CUSTOM, gw.translator.session_id, name="refused",
            value={"type": "chat.regenerate", "error": error},
        ))))
        return
    gw.state.replace_messages(gw.state.messages[:asked[-1]])
    # The discarded answer's model must not hold the new one in place (best.resolve's `last`).
    gw._best_last.pop(gw._talk_id, None)
    await gw.emit([event(AG.MESSAGES_SNAPSHOT, gw.translator.session_id,
                         messages=list(gw.state.messages))])
    await on_chat(gw, connection, client, {"type": "chat", "messages": history})


@handles("chat.stop", principal=TALK)
async def on_chat_stop(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # A `talk` names an @jarvis turn the Messages addon runs; without one it is the cockpit's own.
    talk = message.get("talk")
    if isinstance(talk, str) and talk:
        if chats.jarvis_running(talk):
            await chats.jarvis_stop(gw.config, talk)
        return
    await gw.stop_turn()


@handles("approval", principal=TALK)
async def on_approval(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The phone answers this one call only: "always" writes a standing rule, the owner's
    # desk's to write (DECISIONS D.21, D.128).
    if not gw.owner(client.principal):
        message = {**message, "always": False}
    await resolve_approval(gw, message)


@handles("held.read", principal=COCKPIT_ONLY)
async def on_held_read(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Private, like the rest of what a pane shows: never broadcast, never in the session log.
    name = str(message.get("terminal") or "")
    await gw.private(connection, "held.message",
                       lambda: {"terminal": name, **terminal.read_held_message(name)})


@handles("held.answer", principal=COCKPIT_ONLY)
async def on_held_answer(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "held.answered",
                       lambda: gw.answer_held(client, message))


@handles("sessions")
async def on_sessions(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await connection.send(json.dumps(_session_list(gw)))


@handles("replay")
async def on_replay(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await connection.send(json.dumps(_session_replay(gw, message.get("sessionId"))))


@handles("talk.list", principal=TALK)
async def on_talk_list(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    gw._background(gw.private(connection, "talk.list", lambda: gw.talk_listing(client)))


@handles("talk.new", "talk.open", principal=TALK)
async def on_talk_switch(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "talk.list",
                             lambda: switch_talk(gw, client, message))


@handles("talk.delete", principal=TALK)
async def on_talk_delete(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "talk.list", lambda: delete_talk(gw, client, message))


async def delete_talk(gw, client: _Client, message: dict) -> dict:
    """Throw a talk away. The one on screen is first replaced by a new empty talk on
    every page, the way talk.new does, so it is refused while a reply is still being
    written into it. An @jarvis talk's agent is archived too."""
    talk_id = str(message.get("id") or "")
    if talk_id == gw._talk_id:
        await switch_talk(gw, client, {"type": "talk.new"})
    try:
        agent_id = (await asyncio.to_thread(talks.load, talk_id)).get("agent_id") or ""
    except (OSError, ValueError, AttributeError):
        agent_id = ""  # trash below says what is wrong with the file
    await asyncio.to_thread(talks.trash, talk_id)
    if agent_id:
        try:
            await chats.jarvis_archive(gw.config, agent_id)
        except Exception as exc:  # noqa: BLE001 - the talk is already gone; an agent is only clutter
            logger.warning("@jarvis agent not archived: %s", type(exc).__name__)
    return gw.talk_listing(client)


def _session_list(gw) -> dict:
    """R8: which past sessions the cockpit's replay view can pick from."""
    return event(AG.CUSTOM, gw.translator.session_id, name="session.list",
                 value={"sessions": gw.log.sessions()})


def _session_replay(gw, session_id: str | None) -> dict:
    """R8: one session's full logged sequence, for deterministic scrubbing."""
    events = gw.log.replay(session_id) if session_id else []
    return event(AG.CUSTOM, gw.translator.session_id, name="session.replay",
                 value={"sessionId": session_id, "events": events})


async def switch_talk(gw, client: _Client, message: dict) -> dict:
    """Put the live thread away and start a new one, or bring a saved one back.

    Every attached body is handed the new thread as a `MESSAGES_SNAPSHOT`,
    the same event a connecting page resumes from, so the orb and a second
    cockpit agree with the page that asked.

    During an answer the live thread stays where it is, since the reply is being written
    into it. A talk opened then goes to the page that asked, to read; that page makes
    it the live one when the answer ends (talk.js).
    """
    opening = message.get("type") == "talk.open"
    talk_id = str(message.get("id") or "") if opening else talks.new_id()
    saved = await asyncio.to_thread(talks.load, talk_id) if opening else {}
    messages = saved.get("messages", [])
    # `_turn` too: until its first chunk, which can take a minute, a turn holds no open message.
    # A talk whose @jarvis hit is still being written is read-only too: our save would race its.
    if gw.state.replying() or gw._turn is not None or chats.jarvis_running(talk_id):
        if not opening:
            raise RuntimeError("a reply is still coming; try again once it ends")
        partial = chats.jarvis_partial(talk_id)  # its tool calls so far, never written beside it
        view = [*messages, partial] if partial else messages
        return {**gw.talk_listing(client), "view": {"id": talk_id, "messages": view}}
    _save_talk(gw)
    gw._talk_id = talk_id
    gw._talk_meta = {k: v for k, v in saved.items()
                     if k not in ("id", "title", "updated", "messages", "unread")}
    if saved.get("unread"):  # opened: read. The file is cleared before the live meta can write it back.
        await asyncio.to_thread(talks.save, talk_id, messages, {"unread": False})
    gw.state.replace_messages(messages)
    gw._talk_at = time.monotonic()  # a talk just opened gets its whole quiet time
    await gw.emit([event(AG.MESSAGES_SNAPSHOT, gw.translator.session_id,
                           messages=list(gw.state.messages))])
    return {**gw.talk_listing(client), "opened": talk_id}  # `current` may have moved on during the await


async def note_talk(gw, talk_id: str, text: str) -> None:
    """A line in a talk that is not a message: the page draws it, the model never sees it,
    since a turn carries the roles the page keeps. The talk may no longer be the live one."""
    if talk_id == gw._talk_id:
        await gw.emit([event(AG.CUSTOM, gw.translator.session_id, name="talk.note",
                             value={"text": text})])
        _save_talk(gw)
        return
    _append_saved(talk_id, {"role": "note", "content": text})


#: The id prefix of a lane run's report said into a talk (`say_in_talk`), so a reader can tell
#: it from the model's own replies.
REPORT_PREFIX = "code-"


async def say_in_talk(gw, talk_id: str, message_id: str, text: str, meta: dict | None = None,
                        create: bool = False) -> None:
    """A whole assistant message added to a talk outside any turn (a coding run's result),
    so the next turn carries it to the model. A talk no longer live is marked unread.
    `meta` is kept with the talk it is said in, live or not, never with whichever is live now.
    `create` writes a talk that was opened and left live before anything was said in it (an empty
    talk has no file yet, so none can have been trashed); without it a missing file drops the
    line, as `_append_saved` logs."""
    if talk_id == gw._talk_id:
        gw._talk_meta.update(meta or {})
        thread = gw.translator.session_id
        # One `emit`: the three land under one lock, so no turn's frame falls between them.
        await gw.emit([event(AG.TEXT_MESSAGE_START, thread, messageId=message_id, role="assistant"),
                       event(AG.TEXT_MESSAGE_CONTENT, thread, messageId=message_id, delta=text),
                       event(AG.TEXT_MESSAGE_END, thread, messageId=message_id)])
        gw._talk_at = time.monotonic()
        _save_talk(gw)
        return
    message = {"id": message_id, "role": "assistant", "content": text}
    if create and not talks._path(talk_id).exists():
        talks.save(talk_id, [message], {"unread": True, **(meta or {})})
        return
    _append_saved(talk_id, message, {"unread": True, **(meta or {})})


def _append_saved(talk_id: str, message: dict, meta: dict | None = None) -> None:
    try:
        # In the loop, for `_save_talk`'s reason and so opening this talk cannot land between
        # the read and the write and lose the line on its next save.
        talks.save(talk_id, [*talks.load(talk_id)["messages"], message], meta)
    except (OSError, ValueError, KeyError) as exc:  # thrown away since: nothing to mark
        logger.warning("talk %s took no %s: %s", talk_id, message["role"], exc)


def _save_talk(gw) -> None:
    # In the loop, not a thread: one small file, and awaiting here would let
    # the turn's speaker task run ahead of `run_chat` returning.
    talks.save(gw._talk_id, list(gw.state.messages), gw._talk_meta)


async def resolve_approval(gw, message: dict) -> None:
    """One approval answer: POST to the existing REST, no event on success.

    A failed POST still can't kill the socket, but the operator's card must
    not sit "answered" while nothing actually happened upstream — so failure
    gets a CUSTOM event the cockpit can use to unstick it.
    """
    if gw._approvals is None:
        return
    action_id = message.get("id")
    decision = message.get("decision")
    if not action_id or decision not in ("approve", "deny"):
        return
    try:
        await gw._approvals(
            str(action_id),
            decision,
            always=bool(message.get("always")),
            message=str(message.get("message") or "").strip(),
        )
    except Exception as exc:  # noqa: BLE001 - a failed POST must not kill the socket
        logger.warning("approval %s %s failed: %s", action_id, decision, exc)
        await gw.emit([
            event(
                AG.CUSTOM,
                gw.translator.session_id,
                name="approval.failed",
                value={"id": str(action_id), "decision": decision, "reason": str(exc)},
            )
        ])


#: The Talk heading's "new talk after" choices, in minutes; 0 is off.
FRESH_CHOICES = (0, 5, 10, 30, 60)
#: Until the owner picks, a talk quiet this long gives way to a new one.
FRESH_DEFAULT_MIN = 10
#: How often the watch looks; a switch can come this much after the quiet time.
FRESH_TICK_S = 15


def fresh_minutes(gw) -> int:
    return int(gw._fresh) if gw._fresh.isdigit() else FRESH_DEFAULT_MIN


async def fresh_once(gw, now: float | None = None) -> bool:
    """Start a new talk once the live one has had nothing said in it for the owner's
    minutes, so the next question reaches the model without the old conversation. The
    old one stays listed. Never during an answer, and never over an empty talk."""
    minutes = fresh_minutes(gw)
    if not minutes or not gw.state.messages:
        return False
    if gw.state.replying() or gw._turn is not None:
        return False
    if (time.monotonic() if now is None else now) - gw._talk_at < minutes * 60:
        return False
    listing = await switch_talk(gw, _Owner(), {"type": "talk.new"})
    # A page's own talk.new answers that page alone; here no page asked, so all hear.
    _tell_pages(gw, listing)
    return True


def _tell_pages(gw, listing: dict) -> None:
    frame = gw.stamp(event(AG.CUSTOM, gw.translator.session_id, name="talk.list", value=listing))
    for client in list(gw._clients):
        if client.principal in (COCKPIT, PHONE):
            client.offer(frame)


#: How often the talks a `@jarvis` hit is writing are looked at, so a turn shows soon.
ANSWERING_TICK_S = 3


async def answering_once(gw, was: frozenset) -> frozenset:
    """Every page gets the Talk list when the talks a `@jarvis` hit is writing change, so a
    chat's turn (which can wait minutes on an approval) reads as answering until it ends. The
    folder is read only while a hit runs or just after; a turn's next tool call is a change
    too. Returns the answering talks' ids with their steps."""
    if not was and not chats.jarvis_running():
        return was
    listing = gw.talk_listing(_Owner())
    now = frozenset((t["id"], t["steps"]) for t in listing["talks"] if t.get("answering"))
    if now != was:
        _tell_pages(gw, listing)
    return now


class _Owner:
    """The gateway acting for the owner, for `switch_talk`'s listing."""
    principal = COCKPIT


async def watch_fresh(gw) -> None:
    while True:
        await asyncio.sleep(FRESH_TICK_S)
        await fresh_once(gw)


async def watch_answering(gw) -> None:
    seen: frozenset = frozenset()
    while True:
        await asyncio.sleep(ANSWERING_TICK_S)
        try:
            seen = await answering_once(gw, seen)
        except (OSError, ValueError) as exc:  # one bad read must not end the watch
            logger.warning("talks: answering check failed: %r", exc)

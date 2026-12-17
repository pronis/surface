"""The truth the stream is only an optimization of (Spec 1, reliability).

Every AG-UI event the gateway emits is folded in here first. On a client
connect — first or after a reconnect — the client is handed `STATE_SNAPSHOT` and
`MESSAGES_SNAPSHOT` built from this, and the live stream resumes from there.
Nothing is replayed out of the log, so a dropped event costs a client nothing
but latency. The one thing the two snapshots cannot express is the activity
feed — rows the cockpit draws from the events themselves — so a bounded ring of
those is kept here too and handed over with the snapshots.

That ring is the one thing carried across a restart (`save_feed` on SIGTERM,
`load_feed` at start), so the Activity panel survives `pronis restart` and
git_sync's restarts. It goes to `$XDG_RUNTIME_DIR`: a tmpfs the reboot empties,
so notification text never lands on the disk.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from surface.agui import EventType as AG
from surface.agui import apply_patch, event
from surface.translate import is_message, is_work

MAX_MESSAGES = 200
# The feed a reconnecting client is handed back. The two snapshots carry the
# state and the transcript, but the activity stream is drawn from the events
# themselves, so a body that swapped its document — the always-on window going
# from avatar to cockpit — used to come back to an empty panel. Bounded to a
# little more than the panel's own 300-row cap (cockpit/app.js).
MAX_FEED = 400
# Only what a client that missed it can still use. Voice, layout and terminal
# frames are a live exchange with the one client that asked for them: replaying
# a partial transcript would refill a compose box, and a layout answer would
# answer a question nobody asked.
REPLAYED = frozenset({
    AG.RUN_STARTED, AG.RUN_FINISHED, AG.RUN_ERROR,
    AG.STEP_STARTED, AG.STEP_FINISHED,
    AG.TOOL_CALL_START, AG.TOOL_CALL_ARGS, AG.TOOL_CALL_RESULT,
})
REPLAYED_CUSTOM = frozenset({
    "approval.requested", "approval.resolved", "security.event",
    "sense.message", "a2ui.panel", "a2ui.page", "notification", "notification.seen",
})


def feed_cache() -> Path | None:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return Path(runtime) / "pronis-surface-feed.json" if runtime else None


def drop_narration(reply: dict) -> str:
    """The text a reply wrote before a tool call is the model narrating its step, not the
    answer (EvolveJarvis f272c6db, 2026-11-12): a small model there echoed the retrieved
    context it was handed ("[docs/surface.md, ...]", "[tool_call:system_status]") and,
    kept in the history, taught itself to do it again. The answer is the text after the
    last tool call; the tool rows stay, all before it. The narration is returned for the row
    it led to (`said`): the voice has read it aloud by then, so the page shows it, dimmed,
    while no history built from `content` carries it (2026-11-18)."""
    said, reply["content"] = reply["content"], ""
    for row in reply.get("tools") or []:
        row["at"] = 0
    return said


class SurfaceState:
    def __init__(self) -> None:
        self.state: dict = {"avatar": {"mode": "idle"}, "impaired": {}, "activity": {}}
        self.messages: list[dict] = []
        self.feed: list[dict] = []
        self._open: dict[str, dict] = {}
        self._running: dict[str, dict] = {}  # toolCallId -> its row on a message

    def apply(self, ev: dict) -> None:
        type_ = ev.get("type")
        if type_ in REPLAYED or (type_ == AG.CUSTOM and ev.get("name") in REPLAYED_CUSTOM):
            self.feed.append(ev)
            del self.feed[:-MAX_FEED]
        if type_ == AG.STATE_DELTA:
            apply_patch(self.state, ev.get("delta") or [])
        elif type_ == AG.ACTIVITY_SNAPSHOT:
            row = {"activityType": ev.get("activityType"), **(ev.get("content") or {})}
            self.state["activity"][ev.get("messageId")] = row
        elif type_ == AG.ACTIVITY_DELTA:
            row = self.state["activity"].setdefault(ev.get("messageId"), {})
            apply_patch(row, ev.get("patch") or [])
        elif type_ == AG.MESSAGES_SNAPSHOT:
            self.replace_messages(ev.get("messages") or [])
        elif type_ == AG.TEXT_MESSAGE_START:
            self._open[ev.get("messageId")] = {
                "id": ev.get("messageId"),
                "role": ev.get("role", "assistant"),
                "content": "",
            }
        elif type_ == AG.TEXT_MESSAGE_CONTENT:
            message = self._open.get(ev.get("messageId"))
            if message is not None:
                message["content"] += ev.get("delta") or ""
        elif type_ == AG.TEXT_MESSAGE_END:
            message = self._open.pop(ev.get("messageId"), None)
            if message is not None:
                self._append(message)
        elif type_ == AG.TOOL_CALL_START:
            # The tools run while the reply is open, and the bus names no run: the open
            # reply is the turn that called them, and they stay on it in the talk file.
            reply = self._open_reply()
            if reply is not None:
                said = drop_narration(reply)
                # `at`: how much of the reply was written when the call began, so the
                # page draws the text after it below the row, as it happened.
                row = {"id": ev.get("toolCallId"), "name": ev.get("toolCallName"),
                       "args": "", "result": None, "at": len(reply["content"])}
                if said.strip():
                    row["said"] = said
                reply.setdefault("tools", []).append(row)
                self._running[row["id"]] = row
        elif type_ == AG.TOOL_CALL_ARGS:
            row = self._running.get(ev.get("toolCallId"))
            if row is not None:
                row["args"] += ev.get("delta") or ""
        elif type_ == AG.TOOL_CALL_RESULT:
            row = self._running.pop(ev.get("toolCallId"), None)
            if row is not None:
                row["result"] = ev.get("content") or ""
        elif type_ == AG.CUSTOM and ev.get("name") == "talk.thinking":
            self._think(ev.get("value") or {})
        elif type_ == AG.CUSTOM and ev.get("name") == "talk.note":
            self._append({"role": "note", "content": (ev.get("value") or {}).get("text", "")})
        elif type_ == AG.CUSTOM and ev.get("name") in ("talk.routed", "talk.meter"):
            # Which model "best" sent the turn to, and why (surface best.py), and what the
            # answer took (translate.py `meter`): sent once the answer has closed, so they
            # belong to the last one.
            reply = next((m for m in reversed(self.messages) if m["role"] == "assistant"), None)
            if reply is not None:
                reply[ev["name"].removeprefix("talk.")] = ev.get("value") or {}
        elif type_ == AG.CUSTOM and ev.get("name") == "talk.stopped":
            reply = self._open.get((ev.get("value") or {}).get("id"))
            if reply is not None:
                reply["stopped"] = True
            # A tool that could not be cut still reports; the reply it was for is over.
            self._running.clear()

    def _open_reply(self) -> dict | None:
        return next((m for m in reversed(self._open.values()) if m["role"] == "assistant"), None)

    def _think(self, value: dict) -> None:
        """One model call's reasoning is one row, written into as it arrives."""
        reply = self._open_reply()
        if reply is None:
            return
        rows = reply.setdefault("tools", [])
        row_id = f"thinking-{value.get('exchange')}"
        if not rows or rows[-1]["id"] != row_id:
            rows.append({"id": row_id, "kind": "thinking", "name": "thinking", "args": "",
                         "result": "", "at": len(reply["content"])})
        rows[-1]["result"] += value.get("delta") or ""

    def save_feed(self, path: Path) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.feed))
        tmp.rename(path)

    def load_feed(self, path: Path) -> None:
        """Takes the ring a stopped gateway left, once: the file is removed."""
        try:
            feed = json.loads(path.read_text())
        except FileNotFoundError:
            return
        except ValueError:
            logging.getLogger(__name__).warning("unreadable feed cache %s, dropped", path)
            feed = []
        path.unlink()
        self.feed = [ev for ev in feed if isinstance(ev, dict)][-MAX_FEED:]
        # A notice saved before translate flagged a messenger's carries no
        # `message`, and the cockpit's messages filter would skip it on every replay.
        # One saved before `work` is told the same way; a bridged message's sender
        # is its redacted twin's summary (gateway `announce_message`).
        for ev in self.feed:
            value = ev.get("value") if ev.get("name") == "notification" else None
            if not isinstance(value, dict):
                continue
            app, body = str(value.get("app", "")), str(value.get("body", ""))
            if "message" not in value and is_message(app, body):
                value["message"] = True
            twin = ev.get("redacted")
            if not isinstance(twin, dict):
                twin = value
            sender = str(twin.get("summary", "")) if app == "Messages" else ""
            if "work" not in value and is_work(app, body, sender):
                value["work"] = twin["work"] = True

    def _append(self, message: dict) -> None:
        self.messages.append(message)
        del self.messages[:-MAX_MESSAGES]

    def replying(self) -> bool:
        return bool(self._open)

    def replace_messages(self, messages: list[dict]) -> None:
        """Swap the whole thread: the Talk panel opened another conversation."""
        self.messages = list(messages)[-MAX_MESSAGES:]

    def snapshot(self, thread_id: str) -> list[dict]:
        """The two events every client gets before any live one."""
        in_flight = [{**m, "open": True} for m in self._open.values()]
        return [
            event(AG.STATE_SNAPSHOT, thread_id, snapshot=self.state),
            event(AG.MESSAGES_SNAPSHOT, thread_id, messages=self.messages + in_flight),
        ]

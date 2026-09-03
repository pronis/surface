"""The truth the stream is only an optimization of (Spec 1, reliability).

Every AG-UI event the gateway emits is folded in here first. On a client
connect — first or after a reconnect — the client is handed `STATE_SNAPSHOT` and
`MESSAGES_SNAPSHOT` built from this, and the live stream resumes from there.
Nothing is replayed, so a dropped event costs a client nothing but latency.
"""

from __future__ import annotations

from hai_surface.agui import EventType as AG
from hai_surface.agui import apply_patch, event

MAX_MESSAGES = 200


class SurfaceState:
    def __init__(self) -> None:
        self.state: dict = {"avatar": {"mode": "idle"}, "impaired": {}, "activity": {}}
        self.messages: list[dict] = []
        self._open: dict[str, dict] = {}

    def apply(self, ev: dict) -> None:
        type_ = ev.get("type")
        if type_ == AG.STATE_DELTA:
            apply_patch(self.state, ev.get("delta") or [])
        elif type_ == AG.ACTIVITY_SNAPSHOT:
            row = {"activityType": ev.get("activityType"), **(ev.get("content") or {})}
            self.state["activity"][ev.get("messageId")] = row
        elif type_ == AG.ACTIVITY_DELTA:
            row = self.state["activity"].setdefault(ev.get("messageId"), {})
            apply_patch(row, ev.get("patch") or [])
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

    def add_user_message(self, content: str, message_id: str) -> None:
        self._append({"id": message_id, "role": "user", "content": content})

    def _append(self, message: dict) -> None:
        self.messages.append(message)
        del self.messages[:-MAX_MESSAGES]

    def snapshot(self, thread_id: str) -> list[dict]:
        """The two events every client gets before any live one."""
        in_flight = [dict(m) for m in self._open.values()]
        return [
            event(AG.STATE_SNAPSHOT, thread_id, snapshot=self.state),
            event(AG.MESSAGES_SNAPSHOT, thread_id, messages=self.messages + in_flight),
        ]

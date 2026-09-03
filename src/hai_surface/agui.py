"""The AG-UI event vocabulary and the per-thread numbering the surface adds.

Names are the official protocol taxonomy (ag-ui-protocol/ag-ui, TypeScript SDK
``events.ts``); nothing here is invented. The one addition is ``seq``: the
adapter numbers its events per thread so a consumer can tell a gap from a pause.
"""

from __future__ import annotations

import time
from collections import defaultdict


class EventType:
    RUN_STARTED = "RUN_STARTED"
    RUN_FINISHED = "RUN_FINISHED"
    RUN_ERROR = "RUN_ERROR"
    STEP_STARTED = "STEP_STARTED"
    STEP_FINISHED = "STEP_FINISHED"
    TEXT_MESSAGE_START = "TEXT_MESSAGE_START"
    TEXT_MESSAGE_CONTENT = "TEXT_MESSAGE_CONTENT"
    TEXT_MESSAGE_END = "TEXT_MESSAGE_END"
    TOOL_CALL_START = "TOOL_CALL_START"
    TOOL_CALL_ARGS = "TOOL_CALL_ARGS"
    TOOL_CALL_END = "TOOL_CALL_END"
    TOOL_CALL_RESULT = "TOOL_CALL_RESULT"
    STATE_SNAPSHOT = "STATE_SNAPSHOT"
    STATE_DELTA = "STATE_DELTA"
    MESSAGES_SNAPSHOT = "MESSAGES_SNAPSHOT"
    ACTIVITY_SNAPSHOT = "ACTIVITY_SNAPSHOT"
    ACTIVITY_DELTA = "ACTIVITY_DELTA"
    CUSTOM = "CUSTOM"
    RAW = "RAW"


class Sequencer:
    """One monotonic counter per thread, stamped onto every outgoing event."""

    def __init__(self) -> None:
        self._counters: dict[str, int] = defaultdict(int)

    def stamp(self, event: dict) -> dict:
        thread_id = event.get("threadId") or ""
        self._counters[thread_id] += 1
        event["seq"] = self._counters[thread_id]
        return event

    def seen(self, thread_id: str) -> int:
        return self._counters[thread_id]


def event(type_: str, thread_id: str, **fields) -> dict:
    """An AG-UI event before numbering: type, thread, timestamp, payload fields."""
    payload = {"type": type_, "threadId": thread_id, "timestamp": time.time()}
    payload.update({k: v for k, v in fields.items() if v is not None})
    return payload


def apply_patch(target: dict, patch: list[dict]) -> None:
    """Apply a JSON Patch (RFC 6902) subset — add/replace/remove — in place.

    STATE_DELTA and ACTIVITY_DELTA both carry JSON Patch. The surface folds every
    delta it emits back into its own state so the next snapshot is the truth.
    """
    for op in patch:
        path = op.get("path", "")
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/")[1:]]
        if not parts:
            continue
        node = target
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                break
        if not isinstance(node, dict):
            continue
        key = parts[-1]
        if op.get("op") == "remove":
            node.pop(key, None)
        else:
            node[key] = op.get("value")

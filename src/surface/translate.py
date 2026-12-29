"""Spec 1's mapping table, as code: OpenJarvis bus + chat frames → AG-UI events.

Two feeds arrive here — the event bus (`/v1/agents/events`, state) and the chat
SSE path (content) — and leave as one AG-UI stream. Neither feed carries a
`threadId`, a `runId` or a tool-call id, so this module mints all three:

* `threadId` — the managed-agent uuid, which rides under `agent_id` on tick
  events and `agent` on turn/tool events; the sidecar's own session id for
  agentless chat.
* `runId` — the `chatcmpl-<hex12>` for a chat run; an id assigned on
  `agent_tick_start`/`agent_turn_start` and closed on the matching end for a bus
  run. Single-flight per agent is safe: `start_tick` rejects a concurrent tick.
* tool-call id — synthesised on start, paired start→end FIFO per `(agent, tool)`.

The named lifecycle frames of the chat path (`server/stream_bridge.py`, mounted
at `routes.py:713` behind `server.stream_events`, and the hand-rolled ones of
`agent_manager_routes._stream_managed_agent`) carry the same payloads as the bus
events of the same name, so both feeds share one translation path. A run already
open on a thread does not get a second `RUN_STARTED` when both feeds report it.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict, deque
from typing import Any

from surface.agui import EventType as AG
from surface.agui import event
from surface.pronis_env import env as read_env

# R10: the surface gets a preview of a tool result, never the payload.
TOOL_RESULT_PREVIEW = 4000

_STEP_EVENTS = {
    "workflow_node_start": ("STARTED", "node"),
    "workflow_node_end": ("FINISHED", "node"),
    "skill_execute_start": ("STARTED", "skill"),
    "skill_execute_end": ("FINISHED", "skill"),
    "operator_tick_start": ("STARTED", "operator"),
    "operator_tick_end": ("FINISHED", "operator"),
}

# R12: the cockpit shows which part is degraded, never silently answers worse.
_IMPAIRED_EVENTS = {
    "security_alert": "security",
    "security_block": "security",
    "capability_denied": "capability",
    "taint_violation": "taint",
    "loop_guard_triggered": "loop_guard",
    "tool_timeout": "tools",
    "agent_budget_exceeded": "budget",
    "agent_stall_detected": "liveness",
}

# Telemetry, not state: the avatar needs neither. A debug consumer opts in to RAW.
_DROPPED = {
    "memory_store", "memory_retrieve", "trace_step", "trace_complete",
    "telemetry_record", "session_start", "session_end", "batch_start", "batch_end",
    "a2a_task_received", "a2a_task_completed", "optimize_run_start",
    "optimize_trial_start", "optimize_trial_end", "optimize_run_end",
    "scheduler_task_start", "scheduler_task_end", "agent_learning_started",
    "agent_learning_completed", "chat_exchange_completed", "feedback_received",
    "agent_message_received", "agent_checkpoint_saved", "security_scan",
    "workflow_start", "workflow_end",
}


def _preview(value: Any) -> str:
    text = value if isinstance(value, str) else repr(value)
    return text if len(text) <= TOOL_RESULT_PREVIEW else text[:TOOL_RESULT_PREVIEW] + "…"


# A messenger, by its app name or, for a web app in a browser, the origin the
# browser puts at the top of the body. PRONIS_MESSAGING_APPS replaces the list.
MESSAGING = ("whatsapp", "signal", "telegram", "zapzap", "element", "discord",
             "messenger", "messages", "slack", "teams")
# Work, matched the same way, and by the sender a Matrix bridge gives a message:
# the cockpit lists it apart from the rest, and the owner's favourites file can let
# it through do not disturb (favorites.passes). PRONIS_WORK_APPS replaces the list.
WORK = ("slack",)
# A mail client, matched the same way. Its notices get only their Activity line
# (`quiet`). PRONIS_MAIL_APPS replaces the list.
MAIL = ("thunderbird", "mail.google.com", "gmail", "outlook", "evolution", "kmail",
        "geary", "proton")
# A group chat names its sender in front of the text ("Ana: call at 4?"); a
# one-to-one chat puts the sender in the summary and the text alone in the body.
_SENDER = re.compile(r"^[^:\n]{1,40}: ")
_ORIGIN = re.compile(r"^(?:<a [^>]*>)?([\w.-]+\.\w+)(?:</a>)?\n\n")


def importance(app: str, summary: str, body: str, urgency: int) -> int:
    """How much a notification is for the owner personally, 0-3, by rule alone.

    3 a critical one or a message sent to the owner alone, 2 a message to a group
    they are in, 1 anything else, 0 one its sender marked low. The cockpit keeps
    the highest of the day in its notice line, so a direct message is not pushed
    out by the next build finishing. No model reads it: a first sort, meant to
    be replaced by a better one.
    """
    if urgency >= 2:
        return 3
    if urgency <= 0:
        return 0
    if not is_message(app, body):
        return 1
    origin = _ORIGIN.match(body or "")
    text = (body or "")[origin.end():] if origin else body or ""
    return 2 if _SENDER.match(text) else 3


def _apps(env: str, default: tuple[str, ...]) -> list[str] | tuple[str, ...]:
    names = read_env(env)
    return [a.strip().lower() for a in names.split(",") if a.strip()] if names else default


def _matches(app: str, body: str, env: str, default: tuple[str, ...]) -> bool:
    origin = _ORIGIN.match(body or "")
    where = f"{app} {origin.group(1) if origin else ''}".lower()
    return any(a in where for a in _apps(env, default))


def is_message(app: str, body: str) -> bool:
    """Whether a notification comes from a messenger (MESSAGING), by app or web origin."""
    return _matches(app, body, "PRONIS_MESSAGING_APPS", MESSAGING)


def is_work(app: str, body: str, sender: str = "") -> bool:
    """Whether a notification is work (WORK): the app's own notice or web origin, or
    a message its Matrix bridge relayed, whose sender's localpart starts with the
    network (`slack_…`, gateway `announce_message`)."""
    return (_matches(app, body, "PRONIS_WORK_APPS", WORK)
            or any(sender.startswith(f"{a}_") for a in _apps("PRONIS_WORK_APPS", WORK)))


def is_mail(app: str, body: str) -> bool:
    """Whether a notification comes from a mail client (MAIL), by app or web origin."""
    return _matches(app, body, "PRONIS_MAIL_APPS", MAIL)


class Translator:
    """Stateful because the wire is not: ids, pairing and avatar mode live here."""

    def __init__(self, session_id: str | None = None, *, raw: bool = False) -> None:
        self.session_id = session_id or f"session-{uuid.uuid4().hex[:12]}"
        self.raw = raw
        self._runs: dict[str, str] = {}
        self._tool_calls: dict[tuple[str, str], deque[tuple[str, str | None]]] = defaultdict(deque)
        self._messages: dict[str, str] = {}
        self._avatar_mode = "idle"
        self._speaking = False
        # A research run outlives the turn that started it: `research ask`
        # takes minutes and the engine's tool call returns as soon as the run
        # is accepted, so without this the orb falls back to idle while the
        # box is still reading.
        self._researching = False
        # True while a terminal this surface launched is producing output. The
        # engine's own events say nothing about a coding agent in a terminal —
        # it runs beside the engine, not through it — so without this the orb
        # reads "idle" through an entire coding session.
        self._terminal_busy = False

    # -- threading ----------------------------------------------------------

    def _thread(self, data: dict) -> str:
        return data.get("agent_id") or data.get("agent") or self.session_id

    def _mode(self, mode: str, thread_id: str) -> list[dict]:
        """`avatar.mode` is global — INFERENCE_START carries no agent key."""
        if mode == self._avatar_mode:
            return []
        # The voice outlasts the turn it reads by tens of seconds: until
        # `speaking(False)` the mode stays put, since a page connecting in that
        # gap reads its stop button off this mode (`avatar/link.js`).
        if self._speaking and mode != "speaking":
            return []
        self._avatar_mode = mode
        return [
            event(
                AG.STATE_DELTA,
                thread_id,
                delta=[{"op": "replace", "path": "/avatar/mode", "value": mode}],
            )
        ]

    def _rest(self) -> str:
        """The mode to fall back to once whatever was transient has finished.

        Anything long-running the orb should keep showing lives here, so every
        "and now what" branch agrees instead of each one naming "idle".
        """
        if self._researching:
            return "research"
        if self._tool_open():
            return "working"
        # Another agent's run still open: this one finishing says nothing about
        # it. A background lane (observe, dream) ending its turn used to drop
        # the orb to idle with everything else still going.
        if self._runs:
            return "thinking"
        # A coding agent in a terminal outlives the engine turn beside it, so a
        # turn ending must not lower the orb under it: `_terminal` only fires on
        # a change and would have nothing left to re-raise with.
        if self._terminal_busy:
            return "working"
        return "idle"

    def _terminal(self, thread_id: str, busy: bool) -> list[dict]:
        """Raise the orb to `working` while a terminal is busy, and only lower
        what this raised: an engine turn that is thinking or speaking owns the
        mode, and a terminal going quiet under it must not overwrite that.
        """
        if busy == self._terminal_busy:
            return []
        self._terminal_busy = busy
        if busy:
            return self._mode("working", thread_id) if self._avatar_mode == "idle" else []
        if self._avatar_mode != "working" or self._tool_open():
            return []
        return self._mode(self._rest(), thread_id)

    # -- the bus ------------------------------------------------------------

    def bus(self, payload: dict) -> list[dict]:
        """One `{type, timestamp, data}` frame from `/v1/agents/events`."""
        return self.named(payload.get("type", ""), payload.get("data") or {})

    def named(self, name: str, data: dict) -> list[dict]:
        """One named event, from the bus or from a chat frame's `event:` field."""
        thread = self._thread(data)
        if name in ("agent_turn_start", "agent_tick_start"):
            return self._run_started(thread, data)
        if name in ("agent_turn_end", "agent_tick_end"):
            return self._run_finished(thread, data)
        if name == "agent_tick_error":
            return self._run_error(thread, data)
        if name in _STEP_EVENTS:
            phase, kind = _STEP_EVENTS[name]
            step = data.get("node") or data.get("skill") or data.get("operator") or kind
            type_ = AG.STEP_STARTED if phase == "STARTED" else AG.STEP_FINISHED
            return [event(type_, thread, stepName=str(step))]
        if name == "tool_call_start":
            # The text before a tool call is narration (state.py drop_narration), not the answer.
            self._messages = dict.fromkeys(self._messages, "")
            return self._tool_start(thread, data)
        if name == "tool_call_end":
            return self._tool_end(thread, data)
        if name == "terminal_activity":
            return self._terminal(thread, bool(data.get("busy")))
        if name == "inference_start":
            return self._mode("thinking", thread)
        if name == "inference_end":
            return self._mode(self._rest(), thread)
        if name in _IMPAIRED_EVENTS:
            return self._impaired(name, thread, data)
        if name == "sense_triage_decided":
            # senses' decision, not the message: the engine keeps channel text
            # off its socket, and the Senses table shows only these fields.
            return [event(AG.CUSTOM, thread, name="sense.message", value={
                "source": data.get("source"), "subject": data.get("subject"),
                "kind": data.get("kind"), "urgency": data.get("score"), "decision": data.get("action"),
                "reason": data.get("reason"),
            })]
        if name in ("approval_requested", "approval_resolved"):
            return self._approval(name, thread, data)
        if name == "chat_reasoning":
            kind = "talk.reading" if "reading" in data else "talk.thinking"
            return [event(AG.CUSTOM, thread, name=kind, value=dict(data))]
        if name == "notification":
            # Display only (V2-5a): every notification the surface receives
            # rides straight through, never suppressed; `importance` only
            # decides which one the cockpit's notice line keeps.
            value = {
                "app": data.get("app_name") or data.get("app") or "",
                "summary": data.get("summary", ""),
                "body": data.get("body", ""),
                "urgency": data.get("urgency", 1),
            }
            value["importance"] = importance(
                value["app"], value["summary"], value["body"], value["urgency"])
            # A messenger's notice: the cockpit marks it with a bubble and can list it alone.
            if is_message(value["app"], value["body"]):
                value["message"] = True
            # Work (WORK), listed on its own and able to lift do not disturb.
            if is_work(value["app"], value["body"], str(data.get("sender") or "")):
                value["work"] = True
            # Mail, and where it was read: a mail client's notice ("app"), or
            # new mail in the dashboard's own accounts ("dashboard", gateway
            # `_announce(mail=True)`, only from inside this process).
            if data.get("mail") is True:
                value["mail"] = "dashboard"
            elif is_mail(value["app"], value["body"]):
                value["mail"] = "app"
            # No popup and no orange line, only the Activity row: mail, and a
            # Messages notice the gateway marked (a group, `announce_message`).
            if data.get("quiet") or "mail" in value:
                value["quiet"] = True
            # The cockpit terminal it came from, when the daemon could tell
            # (dbus_daemon.py): what a click on the notification opens.
            if data.get("terminal"):
                value["terminal"] = data["terminal"]
            # Otherwise the sender and its ancestors: the window focuses the
            # nearest one that owns a window (`hypr.focus_nearest`).
            pids = data.get("pids")
            if isinstance(pids, list) and pids and all(
                    isinstance(p, int) and not isinstance(p, bool) and p > 1 for p in pids):
                value["pids"] = pids
            # A Messages notice (gateway `announce_message`): the Cinny route a
            # click opens, so it lands on that message.
            if data.get("cinny"):
                value["cinny"] = data["cinny"]
            # The cockpit panel it leads to (gateway `_announce`), only from
            # inside this process: the bus carries no such field.
            opens = data.get("open")
            if isinstance(opens, dict) and isinstance(opens.get("surface"), str):
                value["open"] = {k: v for k, v in opens.items()
                                 if k in ("surface", "slug", "talk") and isinstance(v, str) and v}
            # A job's notice key (machine/notify.py through gateway `_announce`): it names
            # the job to the Claude a row with nowhere else to lead opens (stream.js).
            if isinstance(data.get("key"), str) and data["key"]:
                value["key"] = data["key"]
            # The terminal tab an alert about this computer is about (handlers/inbox.py `on_notify`),
            # only from inside this process: a double-click types a message into it.
            if isinstance(data.get("tab"), str) and data["tab"]:
                value["tab"] = data["tab"]
            # A sender's own name for it (gateway `_announce`, "principal/name"): its next notice
            # under that name replaces this row, as an update's "done" replaces its "started" (stream.js).
            if isinstance(data.get("ref"), str) and data["ref"]:
                value["ref"] = data["ref"]
            # A web link a click opens (a calendar reminder's meeting or map, reminders.py),
            # only from inside this process like `open`, and only http(s).
            url = data.get("url")
            if isinstance(url, str) and url.lower().startswith(("https://", "http://")):
                value["url"] = url
            # The daemon's id for it, and whether its app takes a click
            # (dbus_daemon.invoke_default): what a click on its card does.
            for key in ("id", "action"):
                if data.get(key):
                    value[key] = data[key]
            return [event(AG.CUSTOM, thread, name="notification", value=value)]
        if name == "notification_closed":
            # Its app closed the card (dbus_daemon.py): read there, so seen.
            nid = data.get("id")
            if not isinstance(nid, int) or isinstance(nid, bool) or nid <= 0:
                return []
            return [event(AG.CUSTOM, thread, name="notification.seen", value={"id": nid})]
        if name == "run_record":
            # A run the engine never saw (`runs.py`): a ledger row, not a run on
            # this thread, so no RUN_STARTED and no change to the avatar's mode.
            return [
                event(
                    AG.ACTIVITY_SNAPSHOT,
                    thread,
                    messageId=data.get("id"),
                    activityType="run",
                    content={
                        "agent": data.get("label"),
                        "status": data.get("status"),
                        "duration": data.get("seconds"),
                        "cost": data.get("cost_usd"),
                        "lane": data.get("lane"),
                        "at": data.get("at"),
                    },
                )
            ]
        if name == "budget":
            # State, not an event: a client that reconnects must see today's
            # spend, and a missed frame would show it none.
            return [
                event(
                    AG.STATE_DELTA,
                    thread,
                    delta=[{"op": "add", "path": "/budget", "value": dict(data)}],
                )
            ]
        if name == "a2ui_panel":
            return [event(AG.CUSTOM, thread, name="a2ui.panel", value=data.get("panel", data))]
        if name == "a2ui_page":
            # A whole custom dashboard page (PAGE_FORMAT.md), authored once and
            # rewritten wholesale — never merged with the previous page client-side.
            return [event(AG.CUSTOM, thread, name="a2ui.page", value=data.get("page", data))]
        if self.raw and name in _DROPPED:
            return [event(AG.RAW, thread, event={"type": name, "data": dict(data)})]
        return []

    # -- runs ---------------------------------------------------------------

    def _run_started(self, thread: str, data: dict) -> list[dict]:
        if thread in self._runs:
            # Bus and chat both reported the same turn; one run, one RUN_STARTED.
            return []
        run_id = data.get("run_id") or f"run-{uuid.uuid4().hex[:12]}"
        self._runs[thread] = run_id
        out = [event(AG.RUN_STARTED, thread, runId=run_id)]
        out.append(
            event(
                AG.ACTIVITY_SNAPSHOT,
                thread,
                messageId=run_id,
                activityType="run",
                content={"status": "running", "agent": data.get("agent_name") or thread},
            )
        )
        out.extend(self._mode("thinking", thread))
        return out

    def _run_finished(self, thread: str, data: dict) -> list[dict]:
        run_id = self._runs.pop(thread, None)
        if run_id is None:
            return []
        result = {
            k: data[k]
            for k in ("status", "duration", "cost", "tokens", "usage")
            if k in data
        }
        out = [event(AG.RUN_FINISHED, thread, runId=run_id, result=result or None)]
        out.append(
            event(
                AG.ACTIVITY_DELTA,
                thread,
                messageId=run_id,
                activityType="run",
                patch=[{"op": "replace", "path": "/status", "value": data.get("status", "done")}]
                + [{"op": "add", "path": f"/{k}", "value": v} for k, v in result.items()],
            )
        )
        out.extend(self._mode(self._rest(), thread))
        return out

    def _run_error(self, thread: str, data: dict) -> list[dict]:
        run_id = self._runs.pop(thread, None)
        out = [
            event(
                AG.RUN_ERROR,
                thread,
                runId=run_id,
                message=str(data.get("error") or data.get("message") or "agent tick failed"),
                code=data.get("code"),
            )
        ]
        if run_id:
            out.append(
                event(
                    AG.ACTIVITY_DELTA,
                    thread,
                    messageId=run_id,
                    activityType="run",
                    patch=[{"op": "replace", "path": "/status", "value": "error"}],
                )
            )
        out.extend(self._mode(self._rest(), thread))
        return out

    # -- tools --------------------------------------------------------------

    def _tool_open(self) -> bool:
        return any(self._tool_calls.values())

    def _tool_start(self, thread: str, data: dict) -> list[dict]:
        tool = str(data.get("tool", "tool"))
        call_id = f"call-{uuid.uuid4().hex[:12]}"
        # The engine's id is kept beside ours, never used as ours: a backend may number
        # every turn's calls from zero.
        self._tool_calls[(thread, tool)].append((call_id, data.get("tool_call_id")))
        out = [
            event(
                AG.TOOL_CALL_START,
                thread,
                toolCallId=call_id,
                toolCallName=tool,
                parentMessageId=self._runs.get(thread),
            ),
            event(AG.TOOL_CALL_ARGS, thread, toolCallId=call_id, delta=_preview(
                data.get("arguments", "")
            )),
            event(
                AG.ACTIVITY_SNAPSHOT,
                thread,
                messageId=call_id,
                activityType="tool",
                content={"tool": tool, "status": "running", "runId": self._runs.get(thread)},
            ),
        ]
        if not self._speaking:
            out.extend(self._mode("working", thread))
        return out

    def _tool_end(self, thread: str, data: dict) -> list[dict]:
        tool = str(data.get("tool", "tool"))
        queue = self._tool_calls[(thread, tool)]
        # Parallel calls end out of order (a refused one ends at once): the engine's id
        # names the call. Without one, a start and the next end for the same
        # (agent, tool) are the same call.
        own = data.get("tool_call_id")
        match = next((entry for entry in queue if own and entry[1] == own), None)
        if match:
            queue.remove(match)
        elif queue:
            match = queue.popleft()
        call_id = match[0] if match else f"call-{uuid.uuid4().hex[:12]}"
        status = "ok" if data.get("success", True) else "error"
        out = [
            event(AG.TOOL_CALL_END, thread, toolCallId=call_id),
            event(
                AG.TOOL_CALL_RESULT,
                thread,
                toolCallId=call_id,
                messageId=call_id,
                content=_preview(data.get("result", "")),
            ),
            event(
                AG.ACTIVITY_DELTA,
                thread,
                messageId=call_id,
                activityType="tool",
                patch=[
                    {"op": "replace", "path": "/status", "value": status},
                    {"op": "add", "path": "/latency", "value": data.get("latency")},
                ],
            ),
        ]
        if not self._speaking and not self._tool_open():
            out.extend(self._mode(self._rest(), thread))
        return out

    # -- degradation and approvals -----------------------------------------

    def _impaired(self, name: str, thread: str, data: dict) -> list[dict]:
        part = _IMPAIRED_EVENTS[name]
        return [
            event(AG.CUSTOM, thread, name="security.event", value={"event": name, **data}),
            event(
                AG.STATE_DELTA,
                thread,
                delta=[{"op": "add", "path": f"/impaired/{part}", "value": name}],
            ),
            event(
                AG.ACTIVITY_SNAPSHOT,
                thread,
                messageId=f"{part}-{name}",
                activityType="security",
                content={"event": name, "part": part, "detail": _preview(data)},
            ),
        ]

    def _approval(self, name: str, thread: str, data: dict) -> list[dict]:
        approval_id = str(data.get("approval_id") or data.get("id") or uuid.uuid4().hex[:12])
        custom = "approval.requested" if name == "approval_requested" else "approval.resolved"
        return [
            event(AG.CUSTOM, thread, name=custom, value=dict(data)),
            event(
                AG.ACTIVITY_SNAPSHOT,
                thread,
                messageId=f"approval-{approval_id}",
                activityType="approval",
                content={"status": data.get("decision", "pending"), **data},
            ),
        ]

    # -- the chat path ------------------------------------------------------

    def chat_chunk(self, chunk: dict) -> list[dict]:
        """One unnamed `data:` chunk of the OpenAI-compatible SSE stream.

        The agent branch delivers the whole answer in one content chunk, the
        direct-engine branch delivers tokens; both shapes fold into the same
        START / CONTENT* / END triple keyed on the `chatcmpl-` id.
        """
        message_id = str(chunk.get("id") or "")
        thread = chunk.get("threadId") or self.session_id
        choices = chunk.get("choices") or [{}]
        delta = choices[0].get("delta") or {}
        finish = choices[0].get("finish_reason")
        out: list[dict] = []
        if message_id and message_id not in self._messages:
            self._messages[message_id] = ""
            out.append(
                event(AG.TEXT_MESSAGE_START, thread, messageId=message_id, role="assistant")
            )
        content = delta.get("content")
        if content:
            self._messages[message_id] = self._messages.get(message_id, "") + content
            out.append(
                event(AG.TEXT_MESSAGE_CONTENT, thread, messageId=message_id, delta=content)
            )
        if finish:
            out.append(event(AG.TEXT_MESSAGE_END, thread, messageId=message_id))
            # The answer rides on the finish: the feed replays runs, not messages, so after a
            # reload this is the only place the cockpit's Activity row can read it back from.
            result = {"finish_reason": finish, "text": self._messages.pop(message_id, "")}
            usage = chunk.get("usage")
            if usage:
                result["usage"] = usage
            out.append(event(AG.RUN_FINISHED, thread, runId=message_id, result=result))
            self._runs.pop(thread, None)
            out.extend(self._mode(self._rest(), thread))
        return out

    def meter(self, chunk: dict, seconds: float, thread_id: str | None = None) -> list[dict]:
        """What an answer took, off its finish chunk: the tokens the model read and wrote, the
        time, and which model. Nothing when the backend counted nothing or only guessed: an
        answer without numbers shows none, never a zero."""
        usage = chunk.get("usage") or {}
        read, wrote = usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0
        if not read + wrote or usage.get("estimated"):
            return []
        model = (chunk.get("telemetry") or {}).get("model_name") or chunk.get("model") or ""
        return [event(AG.CUSTOM, thread_id or self.session_id, name="talk.meter",
                      value={"read": read, "wrote": wrote, "seconds": round(seconds, 1),
                             "model": str(model).rsplit("/", 1)[-1]})]

    def flag(self, name: str, on: bool, thread_id: str | None = None) -> list[dict]:
        """A fact of the box's a page must find on connect, so a reload keeps its buttons."""
        return [event(AG.STATE_DELTA, thread_id or self.session_id,
                      delta=[{"op": "add", "path": f"/{name}", "value": on}])]

    def chat_failed(self, message: str) -> list[dict]:
        """Close this chat's unfinished tools and run, not a background agent's."""
        self._messages.clear()
        out = []
        for (thread, tool), pending in list(self._tool_calls.items()):
            if thread == self.session_id:
                while pending:
                    out.extend(self._tool_end(thread, {"tool": tool, "success": False}))
        return out + self._run_error(self.session_id, {"error": message})

    def chat_stopped(self, thread_id: str | None = None) -> list[dict]:
        """The turn was cut: no finish chunk will ever close its run."""
        thread = thread_id or self.session_id
        self._messages.clear()
        run_id = self._runs.pop(thread, None)
        out = [event(AG.RUN_FINISHED, thread, runId=run_id,
                     result={"finish_reason": "stopped"})] if run_id else []
        return out + self._mode(self._rest(), thread)

    def chat_start(self, message_id: str, thread_id: str | None = None) -> list[dict]:
        """A chat request began: the `chatcmpl-` id is the run id (Spec 1)."""
        thread = thread_id or self.session_id
        self._runs[thread] = message_id
        return [event(AG.RUN_STARTED, thread, runId=message_id)] + self._mode("thinking", thread)

    def speaking(self, on: bool, thread_id: str | None = None) -> list[dict]:
        """TTS start/stop from the voice lane drives `speaking` in the state machine."""
        self._speaking = on
        thread = thread_id or self.session_id
        if on:
            return self._mode("speaking", thread)
        return self._mode(self._rest(), thread)

    def research(self, on: bool, thread_id: str | None = None) -> list[dict]:
        """A research run started or finished: its own mode, not `working`.

        Asked for by name — "it should show research instead of thinking if it
        is doing that" — and it is the mode both bodies read, so the orb and
        the cockpit badge cannot disagree about it.
        """
        self._researching = on
        thread = thread_id or self.session_id
        flag = self.flag("researching", on, thread)
        if on:
            return flag + self._mode("research", thread)
        return flag + self._mode(self._rest(), thread)

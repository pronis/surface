"""The surface's own WebSocket on :18700 — AG-UI out, authenticated, snapshot-first."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import re
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable

import httpx
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from surface import (
    addon_seam,
    best,
    boxes,
    ceiling,
    chats,
    choices,
    dbus_daemon,
    dnd,
    favorites,
    focus,
    gpu,
    inbox,
    models,
    runs,
    shutdown,
    sources,
    subscription,
    talks,
    terminal,
    voice,
)
from surface.agui import EventType as AG
from surface.agui import Sequencer, event
from surface.config import COCKPIT, GATEWAY, OMP, PHONE, Config
from surface.handlers import (  # noqa: F401
    ANY,
    COCKPIT_ONLY,
    GATEWAY_OR_COCKPIT,
    HANDLERS,
    OWNER,
    TALK,
    Handler,
    handles,
)
from surface.handlers import chat as chat_area
from surface.handlers import inbox as inbox_area
from surface.handlers import models as models_area
from surface.handlers import sharing as sharing_area
from surface.handlers import speech as speech_area
from surface.name import NAME
from surface.sessionlog import SessionLog
from surface.state import SurfaceState
from surface.translate import Translator

logger = logging.getLogger(__name__)

#: Bus events a running Talk turn's own stream already carries.
TURN_TOOL_EVENTS = frozenset({"tool_call_start", "tool_call_end", "tool_call_progress"})
#: Tools whose output is the owner's own data: notes, day, past talks, mail, chats, contacts,
#: Google account, or the store that indexes them. One that ran marks its talk secret for good.
#: `knowledge_search` and its kin also hold this system's own docs, but a call does not say which it read.
#: pronis's `machine/system/test_private_tools.py` fails when the engine gains a Google reader
#: missing here.
SECRET_TOOLS = frozenset({
    "vault_read", "today", "past_talks", "mail", "chat_messages", "digest_collect",
    "gmail_search_emails", "gmail_get_thread", "gmail_list_unread",
    "gdrive_search_files", "gdrive_get_document", "gdrive_list_recent",
    "contacts_find", "contacts_get_info",
    "calendar_get_events_today", "calendar_search_events", "calendar_next_meeting",
    "calendar_upcoming", "calendar_search",
    "knowledge_search", "knowledge_sql", "scan_chunks", "retrieval",
})
KEPT_HOME_NOTE = ("This talk read your notes, mail, chats or other private data, so it stays on this computer: the picked model "
                  "would have sent them off it, and the local model answers instead.")


async def _leaves_box(model: str, config: Config) -> bool:
    """Whether a turn under this pick goes further than a talk that read the owner's notes may
    go: a cloud route always, a friend's model unless Sharing's `private_talks` is `friends`
    (another of the owner's own boxes is him, so never), a tier that is not local. A tier no
    longer listed, a shared model context cannot place, or a sharing file that cannot be
    read counts as leaving."""
    if model.startswith(models.CLOUD_PREFIX):
        return True
    if model.startswith(choices.SHARED):
        try:
            reach = (await asyncio.to_thread(
                lambda: sharing_area.normalized(sharing_area.read())))["private_talks"]
            listed = {m["id"]: m.get("pronis_shared") or {} for m in await sources.shared_models(config)}
        except (httpx.HTTPError, ValueError):
            return True
        if model not in listed:
            return True
        return reach != "friends" and not listed[model].get("own")
    if not model.startswith(choices.TIER):
        return False
    from surface import coding  # coding -> terminal -> sources: a cycle at import time
    name = model.removeprefix(choices.TIER)
    listed = next((t for t in await asyncio.to_thread(coding.tiers) if t.get("name") == name), {})
    return choices.tier_kind(listed) != "local"

# An OpenAI-shaped client sends its token as a bearer; a body sends the header.
CREDENTIAL_HEADERS = ("authorization", "x-pronis-token", "x-api-key")
AUTH_TIMEOUT = 5.0
#: Seconds a socket message, or the engine taking a stop, may take before the log names it.
SLOW_MESSAGE_S = 0.5
#: Talk's tools menu: a tool name as the engine registers them, and how many may be off.
TOOL_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
MAX_TOOLS_OFF = 256
#: Tools a box's owner opts into: off in Talk's tools menu until a tools choice is first saved.
#: Bluetooth control reaches devices in the room, so it is not handed to the model unasked.
TOOLS_OFF_AT_FIRST = ("bluetooth",)
# A client this far behind is resynced from the snapshot rather than replayed.
CLIENT_QUEUE = 256
# The "hey jarvis" control's choices: 0 is off, the rest are seconds of quiet that end a
# woken recording. voice/web/wake.js offers the same seconds (QUIET_CHOICES).
WAKE_QUIET_CHOICES = (0, 2, 3, 4, 6, 8)
# The wake phrase when the owner never set one: voice's `sherpa_kws.DEFAULT_PHRASE`.
WAKE_PHRASE_DEFAULT = "hey jarvis"
# The spotter is an English model spelling words in A-Z pieces, so a phrase is plain
# English words; any such phrase works without training (voice `engines/sherpa_kws.py`).
WAKE_PHRASE = re.compile(r"[a-z']+( [a-z']+){0,4}")
WAKE_PHRASE_MAX = 40
ChatRunner = Callable[..., AsyncIterator[dict]]
ApprovalResolver = Callable[..., Awaitable[dict]]


def presented_token(headers) -> str | None:
    for name in CREDENTIAL_HEADERS:
        value = headers.get(name)
        if not value:
            continue
        if name == "authorization":
            scheme, _, rest = value.partition(" ")
            if scheme.lower() != "bearer":
                continue
            value = rest
        value = value.strip()
        if value:
            return value
    return None


def reply_text(chunk: dict) -> str:
    """The assistant text in one SSE chunk — "" for a chunk that carries none.

    The same shape `Translator.chat_chunk` folds into the transcript: the agent
    branch delivers a whole answer in one chunk, the direct-engine branch a
    token at a time, and both arrive here as `choices[0].delta.content`.
    """
    choices = chunk.get("choices") or [{}]
    return str((choices[0].get("delta") or {}).get("content") or "")


def _approval_id(ev: dict) -> str:
    """The id an approval event names, read in the order `approvalId` reads it (cockpit/approvals.js)."""
    value = ev.get("value") or {}
    return str(value.get("approval_id") or value.get("id") or value.get("action_id") or "")







class _Client:
    __slots__ = ("queue", "desynced", "voice", "principal", "turn", "voice_cut")

    def __init__(self, principal: str | None = None) -> None:
        # Whose token opened this socket; a policy write is the cockpit's alone.
        self.principal = principal
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=CLIENT_QUEUE)
        self.desynced = False
        # The one live utterance this connection is mid-recording, if any.
        self.voice: speech_area._VoiceUtterance | None = None
        # The chat turn this connection started and has not seen end.
        self.turn: asyncio.Task | None = None
        # A page ended this connection's wake recording: its remaining frames and end are dropped.
        self.voice_cut = False

    def offer(self, event: dict) -> None:
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            # Spec 1: on overflow the surface does not replay, it resnapshots.
            self.desynced = True



#: Notices still linked to a sender's `ref` (`notify.done`): past this the oldest is forgotten.
NOTICE_REFS_MAX = 200
#: Largest websocket frame accepted: the paste limit plus base64 and JSON framing.
MAX_FRAME_BYTES = 16 * 2**20


class Gateway:
    """Fans one translated AG-UI stream out to every attached body."""

    def __init__(
        self,
        config: Config,
        *,
        translator: Translator | None = None,
        chat: ChatRunner | None = None,
        stop: Callable[[str], Awaitable[None]] | None = None,
        approvals: ApprovalResolver | None = None,
        log: SessionLog | None = None,
    ) -> None:
        self.config = config
        self._brief_tasks: set[asyncio.Task] = set()
        self.translator = translator or Translator(raw=config.raw)
        self.state = SurfaceState()
        self._chat = chat
        self._stop = stop
        self._approvals = approvals
        self._seq = Sequencer()
        self.log = log or SessionLog()
        self._clients: set[_Client] = set()
        self._gpu = gpu.Watch()
        # Picker row id -> where it answers (`ceiling.kind_of_option`), as the last menu built
        # it: `_effective_pick` is synchronous and cannot read the tier list.
        self._kinds: dict[str, str] = {}
        self._gpu_frame: dict | None = None
        # The dot's box rows (boxes.summary), refreshed off the poll: context asks the box.
        self._box_rows: list[dict] = []
        self._box_at = 0.0
        # When the pick last changed: a box list asked before it may predate the load it made.
        self._pick_at = 0.0
        self._box_task: asyncio.Task | None = None
        # What an addon keeps per gateway (the Messages addon's unread dot and notice map).
        self.addon_state: dict[str, object] = {}
        # Do not disturb (`dnd.py`): every notification is marked quiet while it is on.
        self.dnd = dnd.read()
        # Focus mode (`focus.py`): None until read, and on a box whose agents have no such switch.
        self.focus: dict | None = None
        # (principal, ref) -> the timestamp of a `notify` that named a `ref`, until its
        # sender says it is done (`notify.done`). In memory: a restart drops the links.
        self._notice_refs: dict[tuple[str, str], float] = {}
        # The first-steps line was sent since this start (handlers/speech.py `first_steps`).
        self._first_steps_offered = False
        # Claude Code questions waiting in a terminal: id -> label. The phone rings from these
        # (`question.open`) and is handed the whole set on every connect (`question.snapshot`).
        self._questions: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._focus_lock = asyncio.Lock()
        # A streaming process loaded ahead of the press that needs it, when
        # `PRONIS_VOICE_PREWARM` is on. A task rather than the process itself, so a
        # press arriving mid-load waits for that load instead of starting a second.
        self._spare: asyncio.Task | None = None
        # The box's own voice: voice's `--speak` process, started on the
        # first reply that needs it rather than at boot, because loading the
        # synthesizer costs seconds and a box nobody talks to should not pay it.
        self._speaker: voice.Speaker | None = None
        self._speaker_task: asyncio.Task | None = None
        self._speaker_pump: asyncio.Task | None = None
        # One future per `say()` still waiting to be heard out or cut off, in
        # the order voice was handed them — `Speaker.finished()` reports in
        # that same order, so this is what lets a caller wait on one utterance
        # among several sharing the one long-lived process.
        self._say_waiters: deque[asyncio.Future[bool]] = deque()
        # The current turn's stop switch: set by `hush()` so the feeder in
        # `run_chat` stops queuing this turn's remaining sentences. Only one
        # turn is ever being spoken at a time, same assumption `_speaker` and
        # the rest of this state already make.
        self._active_speech_hush: asyncio.Event | None = None
        # A reference to the running `_speak_turn`, so asyncio does not garbage
        # collect it mid-turn — never awaited here, same fire-and-forget shape
        # as `_speaker_pump` above.
        self._speak_task: asyncio.Task | None = None
        # The one `research ask` in flight, if any — checked so a second
        # `research.run` while this is running is refused rather than queued
        # or raced against it (both would write into the same wiki slug logic
        # research owns, which this gateway has no business arbitrating).
        self._research_task: asyncio.Task | None = None
        # The turn that started that run, if one did: its Stop cuts the run too, and a
        # run the owner started from the panel stays his.
        self._research_turn: asyncio.Task | None = None
        # A `code` lane run started from a Talk turn -> the talk its report goes back into.
        self._code_talks: dict[str, str] = {}
        # The chat turn running, on the gateway and not the connection that asked,
        # so a reloaded page can stop it.
        self._turn: asyncio.Task | None = None
        self._turn_id = ""
        # The one coding run in flight: a run commits to a branch and spends money
        # for up to hours, and a second would race the first for the same budget.
        self._coding_task: asyncio.Task | None = None
        # "Shut down after last activity": armed from the cockpit's header,
        # watched by `shutdown.run`, which __main__ starts beside the pumps.
        self.shutdown = shutdown.Watch()
        # The `cloud:<purpose>` or `tier:<name>` the owner picked in the cockpit's model
        # menu, or "" for "the local backend answers". Held here rather than per client,
        # because the choice is the box's — a turn spoken at the orb goes to the same model
        # as one typed in the cockpit. Kept in choices.state_file("header"), so a restart
        # answers on the model he left; a local pick keeps nothing, local being the default.
        self._pick = self._saved_pick()
        # How the chat answers on the loaded GGUF: the engine chat (`agent`, tools and
        # memory) or one context completion. The switch beside the compose box; kept
        # beside the pick, so it too survives a restart.
        self._mode = self._saved_pick(key="mode")
        # Whether a reply is spoken aloud: the compose box's speak switch, kept beside the
        # mode. "off" silences replies; anything else leaves it to `config.speak`.
        self._voice = self._saved_pick(key="voice")
        # Tools the owner switched off in Talk's tools menu, comma-joined; every engine turn
        # names them (sources.TOOLS_OFF_HEADER). Kept beside the speak switch.
        self._tools_off = self._saved_pick(key="tools_off", default=",".join(TOOLS_OFF_AT_FIRST))
        # "box" sends the microphone's utterance to the owner's box for its transcript;
        # "" (the default) keeps the local transcribers. Kept beside the speak switch.
        self._stt = self._saved_pick(key="stt")
        # Seconds of quiet that end a recording "hey jarvis" started, as text ("4"); ""
        # (the default, so on every box until someone picks) leaves the wake word off.
        self._wake = self._saved_pick(key="wake")
        # The words that start it, lower case; "" is WAKE_PHRASE_DEFAULT. pronis-wake.service
        # reads this key too and rebuilds its spotter when it changes.
        self._wake_phrase = self._saved_pick(key="wake_phrase")
        # Minutes of quiet after which the live talk gives way to a new one, as text;
        # "" until the owner picks (chat_area.FRESH_DEFAULT_MIN), "0" off.
        self._fresh = self._saved_pick(key="fresh")
        # The Talk panel's live thread, saved under this id after every turn
        # (talks.py); a restart starts a fresh talk, the last one stays listed.
        self._talk_id = talks.new_id()
        # The live talk's file metadata (`local_only`, `agent_id`, `source`), kept across saves.
        self._talk_meta: dict = {}
        # Under "best", each talk's last answer from /v1/route, which its next turn names so
        # the talk stays on that model while it can (best.resolve).
        self._best_last: dict[str, dict] = {}
        # When something was last said in the live talk, or it was opened (monotonic).
        self._talk_at = time.monotonic()
        # The Inbox (inbox.py): the owner's chosen conversations, kept until handled.
        # One drafting task at a time, since the local model serves one slot;
        # `_inbox_more` is a kick that landed while it was finishing.
        self.inbox = inbox.Inbox()
        self._inbox_task: asyncio.Task | None = None
        self._inbox_more = False

    # -- ingest -------------------------------------------------------------

    async def ingest_bus(self, payload: dict) -> list[dict]:
        # A Talk turn's stream carries its own tool calls (both chat routes do); the bus
        # copy of the same call drew it twice in the talk (2026-11-12).
        if payload.get("type") in TURN_TOOL_EVENTS and self._turn is not None:
            return []
        events = await self.emit(self.translator.bus(payload))
        if payload.get("type") == "notification" and isinstance(payload.get("data"), dict):
            await inbox_area._inbox_take(self, payload["data"])
        return events

    async def ingest_chat_chunk(self, chunk: dict) -> list[dict]:
        # Activity names a reply by its talk's title, the owner's own first words, never its chatcmpl- id.
        events = self.translator.chat_chunk(chunk)
        for ev in events:
            if ev["type"] in (AG.TEXT_MESSAGE_START, AG.RUN_FINISHED):
                ev["talk"] = talks.title_of(self.state.messages)
        return await self.emit(events)

    def _set_subscription_limit(self, client: _Client, value: object) -> int | None:
        if client.principal != COCKPIT:
            raise PermissionError(
                f"principal {client.principal!r} may not set the subscription limit")
        return subscription.set_limit(self.config.dream_toml, value)

    async def emit(self, events: list[dict]) -> list[dict]:
        """Number, fold into the state, then fan out — in that order, under one lock.

        The lock is what makes a snapshot handed to a connecting client consistent
        with the events that follow it.
        """
        if not events:
            return []
        async with self._lock:
            for ev in events:
                # Set by `announce_message` for a favourite's notice and by `reminders` for a
                # calendar reminder; never fanned out. A kind of notice the owner's
                # favourites file names (`favorites.passes`, work) gets through too.
                favorite = ev.pop("favorite", False)
                if (self._silent() and ev.get("name") == "notification"
                        and not favorite and not favorites.passes(ev["value"])):
                    ev["value"]["quiet"] = True
                    if "redacted" in ev:
                        ev["redacted"]["quiet"] = True
                self.stamp(ev)
                self.state.apply(ev)
                self.log.append(self.translator.session_id, self._view(ev, None))
                for client in self._clients:
                    client.offer(self._view(ev, client.principal))
        return events

    @staticmethod
    def _view(ev: dict, principal: str | None) -> dict:
        """What one reader of `ev` may see: a message notice carries its text in `value`
        and a text-free twin in `redacted`; only the cockpit gets the former, the log,
        the other sockets (agents' `surface` tokens) and the resync the latter. The phone gets
        neither summary nor body of a notice that has no twin."""
        if "redacted" not in ev:
            if principal == PHONE and ev.get("name") == "notification":
                # A notice with no twin (`_announce`) is the owner's desktop text: the phone is told
                # only that one came, never what it said.
                return {**ev, "value": {**ev["value"], "summary": "", "body": ""}}
            return ev
        rest = {k: v for k, v in ev.items() if k != "redacted"}
        return rest if principal == COCKPIT else {**rest, "value": ev["redacted"]}

    def _resume(self, principal: str | None) -> list[dict]:
        """What a connecting or desynced client is handed: the two snapshots,
        then the activity feed neither of them can carry. Caller holds the lock.

        Only the snapshots are stamped and logged — the feed events already were
        when they were first emitted, and numbering them twice would read as a
        gap to anyone counting.
        """
        events = self.state.snapshot(self.translator.session_id)
        for ev in events:
            self.stamp(ev)
            self.log.append(self.translator.session_id, ev)
        # Marked, because a body reacts to these as well as drawing them: a
        # replayed run must not fire the cue or the toast its live twin did.
        # A page draws each frame as it lands, so a request answered later in this same
        # feed would flash a live card until its resolution arrives: it is marked settled.
        answered = {_approval_id(ev) for ev in self.state.feed if ev.get("name") == "approval.resolved"}
        return events + [
            {**self._view(ev, principal), "replay": True,
             **({"settled": True} if ev.get("name") == "approval.requested"
                and _approval_id(ev) in answered else {})}
            for ev in self.state.feed
        ]

    def owner(self, principal: str | None) -> bool:
        """The owner's page: the cockpit, or anyone on a box still on the one shared
        secret, where every caller is `gateway` and none can be told apart."""
        return principal == COCKPIT or (
            principal == GATEWAY and set(self.config.tokens) == {GATEWAY}
        )

    def stamp(self, ev: dict) -> dict:
        """Per-thread numbering: a consumer can tell a gap from a pause."""
        return self._seq.stamp(ev)

    # -- serving ------------------------------------------------------------

    async def handler(self, connection: ServerConnection) -> None:
        caller = await self.principal(connection)
        if caller is None:
            await connection.close(1008, "unauthorized")
            return
        # One port, two paths. `/terminal` is a PTY restricted to the
        # launcher table (terminal.py); everything else is the AG-UI stream this
        # gateway has always served, and an unknown path lands there rather than
        # being refused, because the page has only ever connected to "/".
        served = chats.routes.get((connection.request.path or "/").rstrip("/"))
        if served:  # an addon's own path (Messages' `/matrix`), the cockpit's alone
            await served(connection, caller)
            return
        if (connection.request.path or "/").rstrip("/") == "/terminal":
            # The cockpit's alone, like `/matrix`: a launch, an attach or a keystroke
            # here reaches the owner's own tabs and the dialogs open in them.
            if not self.owner(caller):
                await connection.close(1008, "terminals are cockpit only")
                return
            await terminal.serve(
                connection,
                self.config.tokens.get(OMP, ""),
                dream_toml=self.config.dream_toml,
                # Logged, not emitted: a launch is accountability, and the
                # AG-UI state has no place to fold it into. The session log is
                # where the composition's snapshot reads the surface's own activity from.
                on_launch=self.log_launch,
            )
            return
        client = _Client(caller)
        async with self._lock:
            snapshot = self._resume(client.principal)
            self._clients.add(client)
        try:
            for ev in snapshot:
                await connection.send(json.dumps(ev))
            await self._push_badges(connection, client)
            if client.principal == COCKPIT:
                inbox_area._inbox_kick(self)
            pump = asyncio.create_task(self._pump(connection, client))
            try:
                async for raw in connection:
                    await self._on_client_message(connection, client, raw)
            finally:
                pump.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pump
        except ConnectionClosed:
            pass
        finally:
            self._clients.discard(client)
            await speech_area._stop_voice(self, client)

    def log_launch(self, key: str) -> None:
        self.log.append(
            self.translator.session_id,
            self.stamp(event(
                AG.CUSTOM,
                self.translator.session_id,
                name="terminal.launched",
                value={"launcher": key},
            )),
        )

    async def principal(self, connection: ServerConnection) -> str | None:
        """The name of the caller whose token was presented, or None for no/unknown token."""
        presented = presented_token(connection.request.headers)
        if presented is None:
            try:
                raw = await asyncio.wait_for(connection.recv(), AUTH_TIMEOUT)
            except (TimeoutError, ConnectionClosed):
                return None
            try:
                presented = (json.loads(raw) or {}).get("token")
            except (ValueError, AttributeError):
                return None
        if not isinstance(presented, str) or not presented:
            return None
        for name, secret in self.config.tokens.items():
            # bytes: compare_digest raises TypeError on a non-ASCII str.
            if hmac.compare_digest(presented.encode(), secret.encode()):
                return name
        return None

    def question_open(self, qid: str, label: str) -> None:
        """A Claude Code question is waiting: the owner's phone is told its label, never its text."""
        # Always told, even for a qid already open: a session's next question after one left
        # open (Esc, a killed session) is a new notify and must ring again.
        self._questions.pop(qid, None)  # re-inserted last: the cap drops the oldest
        self._questions[qid] = label
        while len(self._questions) > NOTICE_REFS_MAX:
            del self._questions[next(iter(self._questions))]  # oldest first
        self._tell_phones("question.open", {"id": qid, "label": label})

    def question_closed(self, qid: str) -> None:
        """Its sender says the question is answered. Sent even when this process never saw it
        open (a restart in between): a phone that still shows it must be told."""
        self._questions.pop(qid, None)
        self._tell_phones("question.closed", {"id": qid})

    def _tell_phones(self, name: str, value: dict) -> None:
        # Not `emit`: no feed, no log and no cockpit, which has the desktop notice already.
        for client in self._clients:
            if client.principal == PHONE:
                client.offer(self.stamp(event(AG.CUSTOM, self.translator.session_id, name=name, value=value)))

    async def _push_badges(self, connection: ServerConnection, client: _Client) -> None:
        """The cockpit's dots and counts that are not events: what a connect and a
        resync both owe a page, since the snapshot carries none of them."""
        if client.principal == PHONE:
            # The whole set, so a phone back from sleep drops a question answered meanwhile.
            await connection.send(json.dumps(self.stamp(event(
                AG.CUSTOM, self.translator.session_id, name="question.snapshot",
                value={"questions": [{"id": i, "label": t} for i, t in self._questions.items()]}))))
        if client.principal != COCKPIT:
            return
        if self.dnd:  # a page assumes off
            await connection.send(json.dumps(self._dnd_frame()))
        if self.focus:  # without it a page's button has no focus step
            await connection.send(json.dumps(self._focus_frame()))
        for frame in chats.badges(self):
            await connection.send(json.dumps(frame))
        if self._gpu_frame:
            await connection.send(json.dumps(self._gpu_frame))
        # Like the Messages dot: only while something waits, so a page assumes 0.
        frame = await inbox_area._inbox_frame(self)
        if frame["waiting"]:
            await connection.send(json.dumps(frame))

    async def _pump(self, connection: ServerConnection, client: _Client) -> None:
        while True:
            ev = await client.queue.get()
            if client.desynced:
                # Drain what is left: the snapshot supersedes it.
                while not client.queue.empty():
                    client.queue.get_nowait()
                client.desynced = False
                async with self._lock:
                    resync = self._resume(client.principal)
                for item in resync:
                    await connection.send(json.dumps(item))
                await self._push_badges(connection, client)
                continue
            await connection.send(json.dumps(ev))

    async def _on_client_message(
        self, connection: ServerConnection, client: _Client, raw: str | bytes
    ) -> None:
        began = time.monotonic()
        try:
            await self._dispatch(connection, client, raw)
        except ConnectionClosed:
            raise
        except Exception as exc:  # noqa: BLE001 - the socket's outermost boundary: one bad message must not close it
            kind = None
            with contextlib.suppress(ValueError, AttributeError):
                kind = json.loads(raw).get("type")
            logger.exception("message %r failed", kind)
            await connection.send(json.dumps(self.stamp(event(
                AG.CUSTOM, self.translator.session_id, name="error",
                value={"type": kind, "error": f"{type(exc).__name__}: {exc}"},
            ))))
        # One socket's messages are read in turn: a slow one holds back the next (a Stop among them).
        if (took := time.monotonic() - began) > SLOW_MESSAGE_S:
            kind = None
            with contextlib.suppress(ValueError, AttributeError):
                kind = json.loads(raw).get("type")
            logger.warning("message %r held its socket for %.1f s", kind, took)

    async def _dispatch(
        self, connection: ServerConnection, client: _Client, raw: str | bytes
    ) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        handler = HANDLERS.get(kind)
        rule = handler.principal if handler else OWNER
        if rule == COCKPIT_ONLY:
            allowed = client.principal == COCKPIT
        elif rule == GATEWAY_OR_COCKPIT:
            allowed = client.principal in (GATEWAY, COCKPIT)
        elif rule == TALK:
            allowed = client.principal == PHONE or self.owner(client.principal)
        else:
            allowed = rule == ANY or self.owner(client.principal)
        if not allowed:
            logger.warning("refused %r from principal %r", kind, client.principal)
            await connection.send(json.dumps(self.stamp(event(
                AG.CUSTOM, self.translator.session_id, name="refused",
                value={
                    "type": kind,
                    "error": f"principal {client.principal!r} may not send {kind!r}",
                },
            ))))
            return
        if handler is not None:
            await handler.fn(self, connection, client, message)


    def set_shutdown(self, client: _Client, armed: bool) -> dict:
        """Arm or cancel the poweroff. The cockpit's principal only: every agent in a
        tab holds the surface token and reaches this socket, and must not be able to
        power the box off, or keep it from being powered off, on its own say."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not arm the shutdown")
        return shutdown.arm(self.shutdown) if armed else shutdown.cancel(self.shutdown)

    async def set_dnd(self, client: _Client, on: object) -> dict:
        """Turn do not disturb on or off and tell every cockpit page. The cockpit's
        principal only: an agent holding the surface token must not be able to silence
        the owner's notifications."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not set do not disturb")
        if not isinstance(on, bool):
            raise ValueError("dnd.set needs on: true or false")
        if on != self.dnd:
            dnd.write(on, focus=self._focused())
            self.dnd = on
            for peer in self._clients:
                if peer.principal == COCKPIT:
                    peer.offer(self._dnd_frame())
        return {"on": self.dnd}

    def _dnd_frame(self) -> dict:
        return {"type": "dnd", "on": self.dnd}

    async def set_focus(self, client: _Client, on: object) -> dict:
        """Turn focus mode on or off where the owner is now. It includes do not disturb, so either way
        the box-wide switch goes off: leaving this activity leaves the quiet behind. The cockpit's
        principal only; the gate's own hook refuses an agent's command that presses it."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not set focus mode")
        if not isinstance(on, bool):
            raise ValueError("focus.set needs on: true or false")
        await self.read_focus(on)
        if self.focus is None:
            raise RuntimeError(f"focus mode is not available: update {NAME}, then restart it")
        await self.set_dnd(client, False)
        return self.focus

    async def read_focus(self, press: bool | None = None) -> None:
        """Ask the gate, after a press if given, and tell every cockpit page what changed."""
        async with self._focus_lock:  # a slow answer from before a press must not land after it
            state = await focus.ask(addon_seam.root_of(self.config.jobs_toml), press)
            if state and state == self.focus:
                return
            self.focus = state
            dnd.write(self.dnd, focus=self._focused())
            if state:
                for peer in self._clients:
                    if peer.principal == COCKPIT:
                        peer.offer(self._focus_frame())

    def _focused(self) -> bool:
        return self.focus is not None and self.focus["on"]

    def _silent(self) -> bool:
        return self.dnd or self._focused()

    def _focus_frame(self) -> dict:
        return {"type": "focus", **self.focus}

    @staticmethod
    def _saved_pick(key: str = "model", default: str = "") -> str:
        try:
            return choices.read_pick("header", key, default)
        except choices.ChoiceError as exc:
            # Loud, and the safe default: an unreadable model pick answers locally, an unreadable
            # tools choice keeps the opt-in tools off.
            logger.warning("the saved %s is unreadable (%s); using its default", key, exc)
            return default

    def _keep_pick(self, pick: str) -> None:
        self._pick = pick
        self._pick_at = time.monotonic()
        choices.write_pick("header", pick)

    def _follow_box(self, asked_at: float) -> None:
        """A picked box that now runs another model (a job, a guest or the box's own app swapped
        it) moves the saved pick onto what is loaded, so the header and the phone's Talk name the
        model that answers (owner, 2026-11-21). A box that reads down or idle keeps the pick, and
        a list asked before the pick last changed is not trusted over it."""
        if not self._pick.startswith(choices.BOX) or asked_at < self._pick_at:
            return
        name, _, model = self._pick.removeprefix(choices.BOX).partition("/")
        row = next((r for r in self._box_rows if r["name"] == name and r["state"] == "running"), None)
        if row and model not in row["models"]:
            logger.info("%s now runs %s; the pick follows it from %s", name, row["models"][0], model)
            self._keep_pick(f"{choices.BOX}{name}/{row['models'][0]}")

    def _effective_pick(self) -> str:
        """The pick that routes a turn and shows in the header. A pick on a box that reads
        "down", or that runs another model now (a job or a guest swapped it), falls back to the
        local model, "whichever is loaded, box first", never to a cloud one; the saved pick
        stays, so it answers again when it is back (a reboot must not lose the owner's choice).
        A swapped box only reads so until the next box poll moves the pick (`_follow_box`).
        An idle box keeps the pick: context starts the picked model there."""
        if self._pick.startswith(choices.BOX):
            name, _, model = self._pick.removeprefix(choices.BOX).partition("/")
            if any(r["name"] == name and (r["state"] == "down" or (
                    r["state"] == "running" and model not in r.get("models", [model])))
                   for r in self._box_rows):
                return ""
        return self._within_limit(self._pick)

    async def _place_pick(self, pick: str) -> None:
        """Learn where a tier answers before a turn reads it under the Talk limit: `_kinds` fills
        when a menu is built, so after a restart a saved tier would read as unplaced until he
        opened the menu. Re-read each turn: the tiers are a local file the owner may edit."""
        if not pick.startswith(choices.TIER) or ceiling.read() == ceiling.NONE:
            return
        try:
            self._kinds[pick] = await sources.talk_kind(pick)
        except (OSError, ValueError) as exc:  # unplaced: the default holds
            logger.debug("the Talk limit could not place %s: %s", pick, exc)

    def _within_limit(self, pick: str) -> str:
        """The pick, or the loaded model ("") when the Talk limit (ceiling.py) puts it out of
        reach. The saved pick stays, so lifting the limit brings it back; the menu's `away`
        says so meanwhile."""
        return "" if ceiling.outside(ceiling.read(), ceiling.kind_of(pick, self._kinds)) else pick

    def _chat_mode(self) -> str:
        """The switch's position, or the one mode the pick has when it cannot chat both ways."""
        modes = choices.chat_modes(self._effective_pick())
        return self._mode if self._mode in modes else modes[0]

    async def select_chat_mode(self, client: _Client, message: dict) -> dict:
        """The compose box's switch: one completion or an agent, answered with the menu."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not choose the chat mode")
        mode = str(message.get("mode") or "")
        if mode not in choices.chat_modes(self._effective_pick()):
            raise ValueError(f"the picked model cannot chat as {mode[:32]!r}")
        self._mode = mode
        choices.write_pick("header", mode, key="mode")
        return await models_area.model_menu(self)

    def tools_off(self) -> list[str]:
        return sorted({n for n in self._tools_off.split(",") if n})

    async def set_tools(self, client: _Client, message: dict) -> dict:
        """Talk's tools menu: the engine tools switched off, answered with the menu."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not switch tools")
        off = message.get("off")
        if not isinstance(off, list) or len(off) > MAX_TOOLS_OFF or not all(
                isinstance(n, str) and TOOL_NAME.fullmatch(n) for n in off):
            raise ValueError("tools.set takes off: a list of tool names")
        self._tools_off = ",".join(sorted(set(off)))
        choices.write_pick("header", self._tools_off, key="tools_off")
        return await models_area.model_menu(self)

    async def set_voice(self, client: _Client, message: dict) -> dict:
        """The compose box's speak switch: replies read aloud or not, answered with the menu."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not switch the voice")
        on = message.get("on")
        if not isinstance(on, bool):
            raise ValueError("voice.set takes on: true or false")
        self._voice = "" if on else "off"
        choices.write_pick("header", self._voice, key="voice")
        return await models_area.model_menu(self)

    async def set_wake(self, client: _Client, message: dict) -> dict:
        """The compose box's "hey jarvis" control: off, or the seconds of quiet that end a
        woken recording (`quiet_s`), and/or the phrase itself (`phrase`, "" for the default),
        answered with the menu. pronis-wake.service does the listening."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not switch the wake word")
        if "quiet_s" not in message and "phrase" not in message:
            raise ValueError("wake.set takes quiet_s, phrase or both")
        quiet = message.get("quiet_s", 0)
        if "quiet_s" in message and (isinstance(quiet, bool) or quiet not in WAKE_QUIET_CHOICES):
            raise ValueError(f"wake.set takes quiet_s: one of {WAKE_QUIET_CHOICES}")
        phrase = message.get("phrase", "")
        if not isinstance(phrase, str):
            raise ValueError("wake.set takes phrase: text")
        phrase = " ".join(phrase.lower().split())
        if phrase == WAKE_PHRASE_DEFAULT:
            phrase = ""
        if phrase and (len(phrase) > WAKE_PHRASE_MAX or not WAKE_PHRASE.fullmatch(phrase)):
            raise ValueError(
                f"the wake phrase is one to five English words, letters only, at most {WAKE_PHRASE_MAX} characters"
            )
        if "quiet_s" in message:
            self._wake = str(quiet) if quiet else ""
            choices.write_pick("header", self._wake, key="wake")
        if "phrase" in message:
            self._wake_phrase = phrase
            choices.write_pick("header", phrase, key="wake_phrase")
        return await models_area.model_menu(self)

    async def set_stt(self, client: _Client, message: dict) -> dict:
        """The microphone's "transcribe on the box" switch, answered with the menu."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not switch the transcriber")
        on = message.get("on")
        if not isinstance(on, bool):
            raise ValueError("voice.stt takes on: true or false")
        self._stt = "box" if on else ""
        choices.write_pick("header", self._stt, key="stt")
        return await models_area.model_menu(self)

    async def select_model(self, client: _Client, message: dict) -> dict:
        """Point the box at one model, answered with the menu as it now stands.

        The cockpit's principal only, same as the agent policy: choosing a local model
        restarts a systemd unit, and the metered terminal's child holds the surface token.
        """
        if client.principal != COCKPIT:
            raise PermissionError(
                f"principal {client.principal!r} may not choose the model"
            )
        choice = str(message.get("model") or "")
        if choice.startswith(models.CLOUD_PREFIX):
            purpose = choice.removeprefix(models.CLOUD_PREFIX)
            options = await sources.cloud_options(self.config)
            known = {str(route["purpose"]) for route in options["routes"]}
            if not options["configured"] or purpose not in known:
                raise ValueError(
                    f"no cloud route {purpose!r} to pick"
                    + ("" if options["configured"] else " (the cloud lane is not configured)")
                )
            self._keep_pick(models.CLOUD_PREFIX + purpose)
        elif choice.startswith(choices.TIER):
            listed = await models_area._tier_named(self, choice, runners=("claude", "ctx"))
            if choices.tier_kind(listed) == "cloud" and not choices.route_for(
                    listed, await sources.cloud_options(self.config)):
                raise ValueError(f"no context route serves {listed.get('model')}")
            # The loaded GGUF's own tier is no pick at all (the switch says how it chats);
            # any other answers by `--ask`.
            self._keep_pick("" if choices.tier_kind(listed) == "local" else choice)
        elif choice == choices.BEST:
            self._keep_pick(choices.BEST)
        elif choice == models.ON_DEMAND:
            # A toggle, not a pick: which model answers stays what it was.
            await models.set_on_demand(not models.on_demand())
        elif choice == choices.SHARING:
            # A toggle like the one above: the pick stays what it was.
            await sharing_area.toggle()
        elif choice.startswith(choices.SHARED):
            listed = {m["id"]: m["pronis_shared"] for m in await sources.shared_models(self.config)}
            if choice not in listed:
                raise ValueError(f"no shared model {choice!r}; the friend's list has changed")
            if not listed[choice].get("available"):
                raise ValueError(listed[choice].get("reason") or "that box shares nothing now")
            # Another of the owner's own boxes: a model on its Tiiny that is not running yet is
            # loaded there first, as for a box plugged in here.
            if listed[choice].get("own") and not listed[choice].get("loaded"):
                await sources.remote_load(self.config, choice)
            self._keep_pick(choice)
        elif choice.startswith(choices.BOX):
            await self.take_box(choice)
            self._keep_pick(choice)
        elif choice == models.NONE:
            await models.select_none()
            sources.forget_engine_model()
            self._keep_pick("")
        elif self._pick and str(models.resolve_local(choice)) == await models.loaded_model():
            # Back from a box, a friend or the cloud to the GGUF already loaded: chat points
            # here again, and a restart would only throw the loaded model away.
            self._keep_pick("")
        else:
            await models.select_local(choice)
            # The backend is a different process on a different GGUF now, and what the
            # engine answers about itself is cached for the life of this one.
            sources.forget_engine_model()
            self._keep_pick("")
        return await models_area.model_menu(self)

    async def take_box(self, choice: str) -> None:
        """A pick of a model on the owner's own box (boxes.py), from any picker: it must be one
        the box lists, and one installed but not running is loaded there, in place of the chat
        model it ran; the laptop's GGUF stays loaded beside it."""
        listed = {m["id"]: m["pronis_box"]
                  for m in await sources.shared_models(self.config, boxes=True)
                  if "pronis_box" in m}
        if choice not in listed or not listed[choice].get("available"):
            raise ValueError(f"no model {choice!r} on your box; its list has changed")
        if not listed[choice].get("loaded"):
            await sources.box_load(self.config, choice)

    async def select_morning_model(self, client: _Client, message: dict) -> dict:
        """The Morning page's model: `local`, a tier or a model on the owner's box, kept for
        its next write (brief.py)."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not choose the model")
        choice = str(message.get("model") or choices.LOCAL)
        if choice.startswith(choices.BOX):
            await self.take_box(choice)
        elif choice != choices.LOCAL:
            if not choice.startswith(choices.TIER):
                raise ValueError(f"{choice!r} is not a model Morning can use")
            listed = await models_area._tier_named(self, choice, runners=("claude", "ctx"))
            if choices.tier_kind(listed) == "cloud":
                raise ValueError("the brief may not escalate, so Morning has no cloud model")
        choices.write_pick("morning", "" if choice == choices.LOCAL else choice)
        return await models_area.model_menu(self)

    async def private(
        self, connection: ServerConnection, name: str, produce: Callable[[], dict]
    ) -> None:
        """Answer one client with something nobody else gets to see.

        A past transcript and a vault note are read *for* the person who asked
        for them. They are not events: nothing happened, and putting them
        through `emit` would broadcast the owner's notes to every open client
        and write them into the log the replay view can scrub — the one place
        a private file must never end up.

        The read runs in a thread because it touches the disk, and a session
        log that reaches tens of megabytes would otherwise stall the socket
        every other client is being served on.
        """
        thread = self.translator.session_id
        try:
            value = await asyncio.to_thread(produce)
        except Exception as exc:  # noqa: BLE001 - a bad request must not kill the socket
            logger.warning("%s failed: %s", name, exc)
            value = {"error": str(exc)}
        await connection.send(json.dumps(
            self.stamp(event(AG.CUSTOM, thread, name=name, value=value))
        ))

    async def private_async(
        self, connection: ServerConnection, name: str, produce: Callable[[], Awaitable[dict]]
    ) -> None:
        """Like `private`, for a producer that is already a coroutine.

        A subprocess spawn does not block the event loop the way a disk read
        does, so there is nothing here for `asyncio.to_thread` to buy — the
        producer is simply awaited instead. Everything `private`'s own
        docstring says about answering one client and never reaching the
        session log holds here too.
        """
        thread = self.translator.session_id
        try:
            value = await produce()
        except Exception as exc:  # noqa: BLE001 - a bad request must not kill the socket
            logger.warning("%s failed: %s", name, exc)
            value = {"error": str(exc)}
        await connection.send(json.dumps(
            self.stamp(event(AG.CUSTOM, thread, name=name, value=value))
        ))

    def talk_listing(self, client: _Client) -> dict:
        # The owner's conversations: not for a coding agent holding the surface token.
        if client.principal not in (COCKPIT, PHONE):
            raise PermissionError(f"principal {client.principal!r} may not read the talks")
        listed = talks.listing()
        for row in listed["talks"]:
            if chats.jarvis_running(row["id"]):  # a chat's turn, saved only when it ends
                row["answering"] = True
                row["steps"] = chats.jarvis_steps(row["id"])  # the page viewing it reads it again
        if not any(t["id"] == self._talk_id for t in listed["talks"]):
            # The live talk has no file until its first reply is saved: listed from
            # memory, on top, so the one just started is where the owner looks.
            messages = list(self.state.messages)
            listed["talks"].insert(0, {"id": self._talk_id, "updated": "", "count": len(messages),
                                       "title": talks.title_of(messages) if messages else "New talk"})
        return {"current": self._talk_id, **listed}

    def _background(self, coro) -> None:
        async def quietly() -> None:
            # The page may have closed while the model was thinking.
            with contextlib.suppress(ConnectionClosed):
                await coro

        task = asyncio.create_task(quietly())
        self._brief_tasks.add(task)
        task.add_done_callback(self._brief_tasks.discard)

    async def notice_seen(self, client: _Client, message: dict) -> None:
        """The owner has seen the notices, or opened one: the orb lets them go.

        `notification.seen` is the cockpit coming on screen, and covers every
        notice before now; `notification.open` is one card clicked, which also
        hands the click to the app that sent it (its popup card, the orb's line or
        an Activity row's double-click), or with `keys` the Activity panel's
        "mark all read", which clicks no app.
        Broadcast, and replayed, so an orb that reconnects later still knows.
        The cockpit's principal only: a terminal's agent must not clear what the
        owner has not read, nor click on his behalf.
        """
        if client.principal != COCKPIT:
            return
        keys = message.get("keys")
        if message.get("type") == "notification.seen":
            value = {"before": time.time()}
        elif isinstance(keys, list):
            value = {"keys": [k for k in keys
                              if isinstance(k, (int, float)) and not isinstance(k, bool)]}
            await chats.notice_seen(self, keys=value["keys"])
            speech_area.first_steps_acted(self, value["keys"])
        else:
            value = {"key": message.get("key")}
            await chats.notice_seen(self, key=value["key"])
            speech_area.first_steps_acted(self, [value["key"]])
            nid = message.get("id")
            if isinstance(nid, int) and not isinstance(nid, bool) and nid > 0:
                await dbus_daemon.invoke_default(nid)
        await self.emit([event(AG.CUSTOM, self.translator.session_id,
                               name="notification.seen", value=value)])

    # -- the Inbox (inbox.py) -----------------------------------------------

    async def gpu_once(self) -> bool:
        """Read the card and tell every cockpit socket when the reading changed.

        Not `emit`: a dot, not something that happened. The unit is asked about only while
        the card is on, so a suspended card costs one sysfs read.
        """
        active = False
        if gpu.card()[0] == "active":
            try:
                active = "ActiveState=active" in await models._systemctl(
                    "show", "-p", "ActiveState", models.UNIT)
            except RuntimeError:
                active = False
        frame = await asyncio.to_thread(self._gpu.read, time.time(), active)
        self._refresh_box()
        if self._box_rows:
            # Asked every tick, unlike the list: a request lasts seconds, the list poll 30 s.
            busy = await boxes.working() if any(
                r["state"] == "running" for r in self._box_rows) else set()
            frame = {**frame, "box": [
                {**r, "busy": True, "text": r["text"] + ", working"} if r["name"] in busy else r
                for r in self._box_rows]}
        if frame == self._gpu_frame:
            return False
        self._gpu_frame = frame
        for client in self._clients:
            if client.principal == COCKPIT:
                client.offer(frame)
        return True

    BOX_EVERY_S = 30.0  # slower than the 2 s dot: context asks the box for its list
    BOX_TIMEOUT_S = 5.0  # owner: a context list under 5 s never reads the box as down
    BOX_RETRY_S = 2.0

    def _refresh_box(self) -> None:
        """Start a refresh of the box rows when due; nothing is fetched with no box configured."""
        if not boxes.names():
            self._box_rows = []
            return
        now = time.monotonic()
        if (self._box_task and not self._box_task.done()) or now - self._box_at < self.BOX_EVERY_S:
            return
        self._box_at = now
        self._box_task = asyncio.create_task(self._fetch_box())

    async def _fetch_box(self) -> None:
        asked_at = time.monotonic()
        listed = None
        for attempt in range(2):  # a passing failure is asked again; only a lasting one reads down
            try:
                listed = await asyncio.wait_for(
                    sources.shared_models(self.config, boxes=True), self.BOX_TIMEOUT_S)
                break
            except (httpx.HTTPError, TimeoutError, ValueError):  # the box reads as not answering
                if attempt == 0:
                    await asyncio.sleep(self.BOX_RETRY_S)
        before = self._effective_pick()
        self._box_rows = boxes.summary(listed)
        self._follow_box(asked_at)
        if self._effective_pick() != before:
            await self._push_menu()

    async def _push_menu(self) -> None:
        """A fresh models.list to every open cockpit: the header repaints without a reload."""
        try:
            menu = await models_area.model_menu(self)
        except Exception as exc:  # noqa: BLE001 - the next poll or a page load asks again
            logger.warning("models.list push failed: %s", exc)
            return
        frame = self.stamp(event(AG.CUSTOM, self.translator.session_id, name="models.list", value=menu))
        for client in self._clients:
            if client.principal == COCKPIT:
                client.offer(frame)

    async def watch_gpu(self) -> None:
        while True:
            try:
                await self.gpu_once()
            except Exception as exc:  # noqa: BLE001 - one bad read must not end the gateway's gather
                logger.warning("gpu: read failed: %s", type(exc).__name__)
            await asyncio.sleep(2)

    async def inbox_open(self, client: _Client, thread: object) -> dict:
        # It starts a program on the owner's desktop: the cockpit's alone.
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not open an app")
        # A bridged network's chat opens in Messages, inside the cockpit; the desktop
        # app only for a network with no bridge. A card from before the bridge is
        # looked up now.
        want = await asyncio.to_thread(self.inbox.route_wanted, thread)
        if want is None:
            where = await asyncio.to_thread(self.inbox.target, thread)
            if where["kind"] == "messages":
                return {"ok": True, "how": "messages", "cinny": where["cinny"]}
            return await asyncio.to_thread(self.inbox.open_app, thread)
        path = await inbox_area._inbox_route(self, thread)
        if path:
            await inbox_area._inbox_push(self)
            return {"ok": True, "how": "messages", "cinny": path}
        return {"ok": False, "how": "messages", "cinny": "/home/",
                "error": f"No chat named {want[1]} was found in Messages, so it opened on "
                         "your chats: pick it there."}

    async def _announce(
        self, summary: str, body: str, *, urgency: int = 1, app_name: str = NAME,
        terminal: str | None = None, quiet: bool = False, opens: dict | None = None,
        key: str = "", mail: bool = False, ref: tuple[str, str] | None = None, tab: str = "",
    ) -> None:
        """One notification from inside this process, exactly as if it had arrived
        on the bus. The composition owns ``org.freedesktop.Notifications``, so there is no
        outside daemon to hand it to and no second notification system to build.
        `quiet` keeps it to its Activity row: no toast, no orange line. `opens` is
        the cockpit panel its Activity row's double-click leads to. `key` is a job's
        notice key (machine/notify.py), which names the job to the Claude a row with
        nowhere to lead opens. `tab` is the terminal tab it is about and did not come from: its
        row opens that tab with a message typed in.
        `mail` marks new mail in the dashboard's own accounts.
        `ref` is a sender's (principal, name) for it, which its `notify.done` marks seen."""
        data = {"app_name": app_name, "summary": summary, "body": body, "urgency": urgency}
        if key:
            data["key"] = key
        if terminal:
            data["terminal"] = terminal
        if tab:
            data["tab"] = tab
        if quiet:
            data["quiet"] = True
        if opens:
            data["open"] = opens
        if mail:
            data["mail"] = True
        if ref:
            data["ref"] = "/".join(ref)  # a later notice with the same ref replaces this one's row
        if not ref:
            await self.ingest_bus({"type": "notification", "data": data})
            return
        # Linked before the Inbox takes it, which can be slow: a `done` sent in that
        # time must still find the row.
        events = await self.emit(self.translator.bus({"type": "notification", "data": data}))
        if events:
            self._notice_refs[ref] = events[0]["timestamp"]
            while len(self._notice_refs) > NOTICE_REFS_MAX:
                del self._notice_refs[next(iter(self._notice_refs))]  # oldest first
        await inbox_area._inbox_take(self, data)

    def answer_held(self, client: _Client, message: dict) -> dict:
        """Answer a Claude Code held-message dialog by typing into its pane.

        Keys into a pane are the owner's hands, so only the cockpit's socket
        may send them: a terminal's child holds the surface token and must never
        let a peer's message in on its own say-so.
        """
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not answer a terminal")
        name = str(message.get("terminal") or "")
        decision = str(message.get("decision") or "")
        return {"terminal": name, "decision": decision,
                "ok": terminal.answer_held_message(name, decision, message.get("shown"))}

    async def _chat_turn(self, request: dict) -> None:
        self._turn, self._turn_id = asyncio.current_task(), uuid.uuid4().hex
        await self.emit(self.translator.flag("chat_turn", True))
        # The sync job holds its restarts while this row is `running` (a restart cut the reply).
        record, status = runs.start(runs.TALK_TURNS, turn=self._turn_id), "failed"
        try:
            if await self.run_chat({**request, "turn": self._turn_id}):
                status = "done"
        except Exception:  # noqa: BLE001 - a task's exception is otherwise read by nobody
            logger.exception("chat turn failed")
        finally:
            runs.finish(runs.TALK_TURNS, record, status)
            self._talk_at = time.monotonic()
            self._turn = None
            if status == "done":
                self._announce_reply(request)
            await self.emit(self.translator.flag("chat_turn", False))

    def _announce_reply(self, request: dict) -> None:
        """The answer as a notice, so it toasts beside the orb, waits unread on its line and in
        Activity, and opens its talk like any other. An @jarvis talk (`local_only`) is someone
        else's room: its notice names no text, as the Messages addon's does. Read now and
        sent from its own task: a question sent the moment the turn ends must not find the
        turn still running and be refused, nor move the thread under this read."""
        last = self.state.messages[-1] if self.state.messages else {}
        answer = str(last.get("content") or "").strip() if last.get("role") == "assistant" else ""
        if not answer:
            return
        asked = str(((request.get("messages") or [{}])[-1]).get("content") or "").strip()
        if self._talk_meta.get("local_only"):
            asked, answer = "@jarvis", "Answered in Talk"
        task = asyncio.create_task(self._announce(
            asked or "Talk", answer, opens={"surface": "talk", "talk": self._talk_id}))
        self._brief_tasks.add(task)
        task.add_done_callback(self._brief_tasks.discard)

    async def stop_turn(self) -> None:
        """The owner pressed Stop: everything the running turn started goes."""
        # Taken first: a second press must not cancel the stopped turn's own closing.
        turn, self._turn = self._turn, None
        if turn is None or turn.done():
            return
        # Send comes back now, not once the engine has taken the stop (~1 s). A question sent
        # on this socket is read only once this returns and the cancelled turn has closed.
        await self.emit(self.translator.flag("chat_turn", False))
        await speech_area.hush(self)
        if self._stop is not None:
            began = time.monotonic()
            await self._stop(self._turn_id)
            if (took := time.monotonic() - began) > SLOW_MESSAGE_S:
                logger.warning("the engine took %.1f s to take a stop", took)
        if self._research_turn is turn and self._research_task is not None:
            self._research_task.cancel()
        turn.cancel()

    async def _close_stopped(self) -> None:
        """A cancelled turn closes like a failed one: an open message keeps `replying()`
        true and `switch_talk` refusing until a restart."""
        thread = self.translator.session_id
        if self.state._open_reply() is None:
            await self.emit([event(AG.TEXT_MESSAGE_START, thread, role="assistant",
                                   messageId=f"stopped-{uuid.uuid4().hex[:12]}")])
        replies = [mid for mid, m in list(self.state._open.items()) if m["role"] == "assistant"]
        await self.emit(
            [event(AG.CUSTOM, thread, name="talk.stopped", value={"id": mid}) for mid in replies]
            + [event(AG.TEXT_MESSAGE_END, thread, messageId=mid) for mid in replies]
            + self.translator.chat_stopped()
        )

    def _reply_frames(self, request: dict):
        """A `local_only` talk answers from its own agent, whatever the pick or mode: a
        `cloud:` pick would otherwise ship the room's history out."""
        if not self._talk_meta.get("local_only"):
            return self._chat(request, agent=self._chat_mode() == choices.AGENT)
        return chats.jarvis_frames(self, request)

    async def run_chat(self, request: dict) -> bool:
        """Relay one chat turn; only a completed turn may announce an answer."""
        # The owner's pick travels as the request's model, which is what `chat_frames`
        # branches on — a `cloud:` name leaves by context's escalation lane, anything
        # else by the engine; `local` is one context completion on the loaded GGUF, the
        # switch's other position. A caller naming its own model still wins.
        if not request.get("model"):
            await self._place_pick(self._pick)
            if pick := self._effective_pick():
                request = {**request, "model": pick}
            elif self._chat_mode() == choices.COMPLETION:
                request = {**request, "model": choices.LOCAL}
        messages = request.get("messages") or []
        if messages:
            last = messages[-1]
            message_id = f"user-{uuid.uuid4().hex[:12]}"
            content = str(last.get("content", ""))
            thread = self.translator.session_id
            await self.emit([
                event(AG.TEXT_MESSAGE_START, thread, messageId=message_id, role="user"),
                event(AG.TEXT_MESSAGE_CONTENT, thread, messageId=message_id, delta=content),
                event(AG.TEXT_MESSAGE_END, thread, messageId=message_id),
            ])
            # Saved now, not only once the reply ends: a restart mid-reply lost the question.
            chat_area._save_talk(self)
        routed = None
        # An @jarvis talk answers from its own agent whatever the pick (`_reply_frames`).
        if request.get("model") == choices.BEST and not self._talk_meta.get("local_only"):
            try:
                pick, routed, memo = await best.resolve(
                    self.config, messages[-1] if messages else {},
                    secret=bool(self._talk_meta.get("secret")),
                    last=self._best_last.get(self._talk_id), limit=ceiling.read())
                await self._place_pick(pick)
            except asyncio.CancelledError:
                # Stop while routing: the question is already shown, so close and save as below.
                await self._close_stopped()
                chat_area._save_talk(self)
                return False
            # `best` must not choose what the limit rules out: the loaded model answers, and
            # the line under the answer names it rather than the model that never ran.
            if pick and not self._within_limit(pick):
                routed = {"model": best.LOADED,
                          "text": f"{routed.get('model') or pick} is outside the Talk limit, so"
                                  " the loaded model answers"}
                pick, memo = "", None
            self._best_last.pop(self._talk_id, None)
            if memo:
                self._best_last[self._talk_id] = memo
            request = {k: v for k, v in request.items() if k != "model"}
            if pick or self._chat_mode() == choices.COMPLETION:
                request["model"] = pick or choices.LOCAL
        # A talk that read the owner's notes stays on this computer: a pick that would carry
        # them off the box is dropped for the engine's own model (the composition's D.129).
        kept_home = bool(self._talk_meta.get("secret")) and await _leaves_box(
            str(request.get("model") or ""), self.config)
        if kept_home:
            request = {k: v for k, v in request.items() if k != "model"}
        request = {**request, "talk": self._talk_id,
                   "talk_secret": bool(self._talk_meta.get("secret")),
                   "tools_off": self.tools_off()}
        if kept_home:
            await chat_area.note_talk(self, self._talk_id, KEPT_HOME_NOTE)
        started = False
        asked_at, finish = time.monotonic(), None
        # Sentences reach the speaker as they complete, not once the whole
        # reply is written — fed to `_speak_turn` as a background task so a
        # slow-to-speak turn never stalls this loop's own text streaming or
        # the connection's read loop (which is what a later barge-in needs
        # free to arrive on).
        splitter = speech_area._SentenceSplitter()
        hushed = asyncio.Event()
        self._active_speech_hush = hushed
        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        # `speak: false`: the phone's assistant reads its own answer out, and the desk would say it twice.
        if request.get("speak") is not False:
            self._speak_task = asyncio.create_task(speech_area._speak_turn(self, sentences, hushed))
        try:
            async for chunk in self._reply_frames(request):
                sources.check_chat_frame(chunk)
                if not started:
                    await self.emit(
                        self.translator.chat_start(str(chunk.get("id") or "chatcmpl-unknown"))
                    )
                    started = True
                if chunk.get("event"):
                    data = chunk.get("data") or {}
                    if (chunk["event"] == "tool_call_end" and data.get("success")
                            and data.get("tool") in SECRET_TOOLS):
                        self._talk_meta["secret"] = True
                    await self.emit(self.translator.named(chunk["event"], chunk.get("data") or {}))
                else:
                    if (chunk.get("choices") or [{}])[0].get("finish_reason"):
                        finish = (chunk, time.monotonic() - asked_at)
                    await self.ingest_chat_chunk(chunk)
                    for sentence in splitter.feed(reply_text(chunk)):
                        sentences.put_nowait(sentence)
            if finish is None:
                raise RuntimeError("The connection ended before the model finished its reply.")
        except Exception as exc:  # noqa: BLE001 - a failed turn is a surface event
            reason = sources.chat_failure_message(exc)
            logger.warning("chat relay failed: %s", reason)
            hushed.set()
            sentences.put_nowait(None)
            # END closes the bubble but folds partial text into the next question.
            # Restore the pre-END transcript on the page and in the replay alike.
            thread = self.translator.session_id
            closing = [event(AG.TEXT_MESSAGE_END, thread, messageId=mid)
                       for mid, m in self.state._open.items() if m["role"] == "assistant"]
            if closing:
                closing.append(event(AG.MESSAGES_SNAPSHOT, thread, messages=list(self.state.messages)))
            await self.emit(closing + self.translator.chat_failed(reason))
            await chat_area.note_talk(self, self._talk_id, reason)
            return False
        except asyncio.CancelledError:
            # Stop comes only from `stop_turn`, or a shutdown that wants the talk saved too.
            sentences.put_nowait(None)
            await self._close_stopped()
            chat_area._save_talk(self)
            return False
        tail = splitter.flush()
        if tail:
            sentences.put_nowait(tail)
        sentences.put_nowait(None)
        if routed:
            # Once the reply has closed: kept on the answer it explains (state.py), so the
            # talk's history shows it too.
            await self.emit([event(AG.CUSTOM, self.translator.session_id, name="talk.routed",
                                   value=routed)])
        if finish:
            await self.emit(self.translator.meter(*finish))
        chat_area._save_talk(self)
        return True

    def serve(self):
        """Async context manager yielding the running server."""
        speech_area._prewarm(self)
        # A pasted image is allowed up to 10 MiB (terminal.py); websockets' default
        # 1 MiB cap closed the socket on an ordinary screenshot, and base64 adds a third.
        return serve(self.handler, self.config.host, self.config.port, max_size=MAX_FRAME_BYTES)


# Each area registers its kinds into HANDLERS on import and never imports this module back.
from surface.handlers import agents as agents_area  # noqa: E402,F401
from surface.handlers import clearance as clearance_area  # noqa: E402,F401
from surface.handlers import health as health_area  # noqa: E402,F401
from surface.handlers import library as library_area  # noqa: E402,F401
from surface.handlers import marketplace as marketplace_area  # noqa: E402,F401
from surface.handlers import pages as pages_area  # noqa: E402,F401
from surface.handlers import policy as policy_area  # noqa: E402,F401
from surface.handlers import setup as setup_area  # noqa: E402,F401
from surface.handlers import shutdown as shutdown_area  # noqa: E402,F401
from surface.handlers import terminals as terminals_area  # noqa: E402,F401

# Every kind a token other than the cockpit's may send.
ANY_PRINCIPAL = frozenset(kind for kind, h in HANDLERS.items() if h.principal == ANY)

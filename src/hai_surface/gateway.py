"""The surface's own WebSocket on :18700 — AG-UI out, authenticated, snapshot-first."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hmac
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import NamedTuple

import httpx
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from hai_surface import (
    brief,
    calendars,
    caps,
    choices,
    coding,
    day,
    dbus_daemon,
    dial,
    dnd,
    facts,
    gpu,
    inbox,
    jobs,
    layout,
    library,
    matrix_notify,
    matrix_tunnel,
    memory_open,
    models,
    morning,
    notes,
    proposals,
    prospects,
    prospects_panel,
    research,
    setup,
    shutdown,
    sources,
    stack,
    subscription,
    tailnet,
    talks,
    terminal,
    transcripts,
    voice,
)
from hai_surface.agui import EventType as AG
from hai_surface.agui import Sequencer, event
from hai_surface.config import COCKPIT, GATEWAY, OMP, SURFACE, Config, token_for
from hai_surface.sessionlog import SessionLog
from hai_surface.state import SurfaceState
from hai_surface.translate import Translator

logger = logging.getLogger(__name__)

# An OpenAI-shaped client sends its token as a bearer; a body sends the header.
CREDENTIAL_HEADERS = ("authorization", "x-hai-token", "x-api-key")
AUTH_TIMEOUT = 5.0
# A client this far behind is resynced from the snapshot rather than replayed.
CLIENT_QUEUE = 256
# How long the streaming process gets to pad its tail and print its closing line
# once the recording stops. It is a fraction of a second of work; past this the
# process is not answering and the batch engine takes the utterance instead.
STREAM_DRAIN_S = 5.0
# Who may send a kind: `ANY` is every token (the stream's own resync, HAI OS's notices
# from machine/notify.py and the omp gate, the engine's research tool), `OWNER` the
# cockpit or a box still on the one shared secret, `COCKPIT_ONLY` the cockpit's own
# socket alone. A kind with no handler is `OWNER`'s to send and is ignored.
OWNER, COCKPIT_ONLY, ANY = "owner", "cockpit", "any"


class Handler(NamedTuple):
    fn: Callable[..., Awaitable[None]]
    principal: str


HANDLERS: dict[str, Handler] = {}


def handles(*kinds: str, principal: str = OWNER):
    """Register a `Gateway` method as the handler of message kinds.

    One table instead of an `if/elif` chain: the principal rule of every kind sits
    beside its handler and `_dispatch` enforces it in one place, so a kind added
    without a rule is the owner's by default, never open to an agent's token (an agent
    can read its own token off its environment), and the whole set can be enumerated
    by a test.
    """

    def register(fn):
        for kind in kinds:
            if kind in HANDLERS:
                raise ValueError(f"message kind {kind!r} is handled twice")
            HANDLERS[kind] = Handler(fn, principal)
        return fn

    return register


# `notify` is open to every agent token: what it may put on the owner's screen is bounded.
NOTIFY_SUMMARY_MAX, NOTIFY_BODY_MAX, NOTIFY_APP_MAX = 200, 2000, 100


def _capped(value: object, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"
# What the Inbox panel may ask; each is answered with the panel's whole view.
INBOX_ACTIONS = ("inbox", "inbox.prefs", "inbox.draft", "inbox.redraft", "inbox.done",
                 "inbox.reopen", "inbox.about")
# How long a conversation must stay quiet before its reply is drafted, so a burst
# of messages is answered once rather than once per message. A draft is several model
# calls, so one wasted on a message the next second replaced costs the owner a wait.
INBOX_SETTLE_S = float(os.environ.get("HAI_INBOX_SETTLE_S") or 15.0)
# The notice map (`Gateway._matrix_notices`) kept across restarts: entries this old
# or beyond this many (oldest first) are dropped.
NOTICE_KEEP_S = 7 * 86400
NOTICE_KEEP = 500

ChatRunner = Callable[[dict], AsyncIterator[dict]]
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


# A period after one of these (case-insensitively) is an abbreviation, not a
# sentence end. Multi-dot ones ("e.g.", "i.e.") are keyed by everything but
# the final dot, since that dot is the one the splitter is deciding about.
_ABBREVIATIONS = {
    "dr", "mr", "mrs", "ms", "prof", "st", "vs", "e.g", "i.e", "etc", "fig", "no",
}
# A terminator not followed by whitespace is either mid-word (an abbreviation
# like "Dr.Smith" has none of this class's exceptions to worry about, since
# there is nothing here to split on yet) or inside a number ("3.14", "v1.2.3")
# — both cases the splitter should leave for the next `feed()` to resolve.
_TERMINATOR_RE = re.compile(r"[.!?]\s+")


class _SentenceSplitter:
    """Turns a stream of text fragments into whole sentences, holding back
    whatever hasn't been confirmed complete yet.

    Speaking a reply as it streams means deciding, from a partial string,
    where one sentence ends and the next begins — and a period alone does not
    say that ("Dr.", "3.14", "v1.2.3" all contain one that isn't a sentence
    end). Requiring the terminator to be followed by whitespace already rules
    out a decimal or a version number, whose internal dots never have space
    after them; only the abbreviation and initial cases need a lookback.
    """

    def __init__(self) -> None:
        self._buffer = ""

    def feed(self, text: str) -> list[str]:
        """Whole sentences newly confirmed by `text`; the rest stays buffered."""
        self._buffer += text
        sentences = []
        pos = 0
        for match in _TERMINATOR_RE.finditer(self._buffer):
            if match.start() < pos or self._is_false_end(match.start()):
                continue
            sentences.append(self._buffer[pos:match.end()])
            pos = match.end()
        self._buffer = self._buffer[pos:]
        return sentences

    def flush(self) -> str:
        """Whatever never reached a confirmed sentence end, once the stream is done."""
        remainder, self._buffer = self._buffer, ""
        return remainder

    def _is_false_end(self, period_index: int) -> bool:
        """True for an abbreviation or an initial — a "." the splitter must not act on."""
        if self._buffer[period_index] != ".":
            return False  # "!" and "?" have no abbreviated form to guard against
        start = period_index
        while start > 0 and not self._buffer[start - 1].isspace():
            start -= 1
        token = self._buffer[start:period_index].strip("\"'()[]{}")
        if token.lower() in _ABBREVIATIONS:
            return True
        return len(token) == 1 and token.isalpha() and token.isupper()


CODER_OPENS = {"surface": "coder"}


def _landed(question: str, result: dict) -> str:
    """The body of the notification a finished research run announces itself with.

    Title and source count, never the page: a toast the owner reads in passing
    says what landed and how well cited it is, and the page itself is already on
    every surface as a panel."""
    title = str(result.get("title") or question)
    sources = result.get("sources")
    count = len(sources) if isinstance(sources, list) else 0
    cited = f"{count} source{'' if count == 1 else 's'}"
    if result.get("unverified"):
        cited += ", some claims unverified"
    return f"{title} ({cited})."


def notices_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "hai" / "matrix-notices.json"


class _Client:
    __slots__ = ("queue", "desynced", "voice", "principal", "turn")

    def __init__(self, principal: str | None = None) -> None:
        # Whose token opened this socket; a policy write is the cockpit's alone.
        self.principal = principal
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=CLIENT_QUEUE)
        self.desynced = False
        # The one live utterance this connection is mid-recording, if any.
        self.voice: _VoiceUtterance | None = None
        # The chat turn this connection started and has not seen end.
        self.turn: asyncio.Task | None = None

    def offer(self, event: dict) -> None:
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            # Spec 1: on overflow the surface does not replay, it resnapshots.
            self.desynced = True


class _VoiceUtterance:
    """One in-progress recording: the live process (if one could start) and the raw PCM for it.

    The PCM is kept only for the length of the utterance, in memory, to hand
    to the accurate one-shot `voice.transcribe()` at `end` — never written to
    disk here, never logged, same rule as the one-shot path.
    """

    __slots__ = ("live", "pcm", "rate", "pump", "over_budget")

    def __init__(self, rate: int) -> None:
        self.live: voice.LiveTranscriber | None = None
        self.pcm = bytearray()
        self.rate = rate
        self.pump: asyncio.Task | None = None
        self.over_budget = False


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
        approvals: ApprovalResolver | None = None,
        log: SessionLog | None = None,
    ) -> None:
        self.config = config
        self._brief_tasks: set[asyncio.Task] = set()
        self.translator = translator or Translator(raw=config.raw)
        self.state = SurfaceState()
        self._chat = chat
        self._approvals = approvals
        self._seq = Sequencer()
        self.log = log or SessionLog()
        self._clients: set[_Client] = set()
        self._gpu = gpu.Watch()
        self._gpu_frame: dict | None = None
        # Messages the owner has not seen here yet, told to every cockpit socket as
        # the dot on the Messages button: a notice raised, until its row is opened,
        # Messages is opened, or the server reports it read.
        self.matrix_unread = 0
        self._matrix_dot: set[str] = set()
        # Do not disturb (`dnd.py`): every notification is marked quiet while it is on.
        self.dnd = dnd.read()
        # Matrix event id -> the timestamp of its Messages notice, until it is read.
        # Kept in a file so a receipt after a restart still dims the row the replayed
        # feed brought back. The dot is not rebuilt: it counts what is unread now.
        self._notices_path = notices_path()
        self._matrix_notices: dict[str, float] = self._load_notices()
        self._lock = asyncio.Lock()
        # A streaming process loaded ahead of the press that needs it, when
        # `HAI_VOICE_PREWARM` is on. A task rather than the process itself, so a
        # press arriving mid-load waits for that load instead of starting a second.
        self._spare: asyncio.Task | None = None
        # The box's own voice: hai-voice's `--speak` process, started on the
        # first reply that needs it rather than at boot, because loading the
        # synthesizer costs seconds and a box nobody talks to should not pay it.
        self._speaker: voice.Speaker | None = None
        self._speaker_task: asyncio.Task | None = None
        self._speaker_pump: asyncio.Task | None = None
        # One future per `say()` still waiting to be heard out or cut off, in
        # the order hai-voice was handed them — `Speaker.finished()` reports in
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
        # The one `hai-research ask` in flight, if any — checked so a second
        # `research.run` while this is running is refused rather than queued
        # or raced against it (both would write into the same wiki slug logic
        # hai-research owns, which this gateway has no business arbitrating).
        self._research_task: asyncio.Task | None = None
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
        # memory) or one hai-context completion. The switch beside the compose box; kept
        # beside the pick, so it too survives a restart.
        self._mode = self._saved_pick(key="mode")
        # The Talk panel's live thread, saved under this id after every turn
        # (talks.py); a restart starts a fresh talk, the last one stays listed.
        self._talk_id = talks.new_id()
        # The Inbox (inbox.py): the owner's chosen conversations, kept until handled.
        # One drafting task at a time, since the local model serves one slot;
        # `_inbox_more` is a kick that landed while it was finishing.
        self.inbox = inbox.Inbox()
        self._inbox_task: asyncio.Task | None = None
        self._inbox_more = False

    # -- ingest -------------------------------------------------------------

    async def ingest_bus(self, payload: dict) -> list[dict]:
        events = await self.emit(self.translator.bus(payload))
        if payload.get("type") == "notification" and isinstance(payload.get("data"), dict):
            await self._inbox_take(payload["data"])
        return events

    async def ingest_chat_chunk(self, chunk: dict) -> list[dict]:
        return await self.emit(self.translator.chat_chunk(chunk))

    def _publish_caps(self, lit: str) -> None:
        """The lit level's three caps, where hai-context reads them."""
        caps.publish(
            caps.caps_for(lit, caps.read_overrides(self.config.dream_toml))["caps"],
            Path(self.config.caps_file).expanduser(),
        )

    def _set_dial(self, value: object) -> str:
        """Write the level, then publish its caps where the proxy reads them.

        In that order and in one step: a level whose money did not move with it
        is a dial that only half-turned, and hai-context would keep judging
        escalations against the level he just left.
        """
        written = dial.write(self.config.dream_toml, value)
        self._publish_caps(written)
        return written

    async def turn_dial(self, client: _Client, value: object) -> dict:
        """Write the dial and its caps, then set the engine's four bars to its own.

        The cockpit's principal only, the same bar as `policy.bar`: the dial
        now loosens what the agents may run, and the metered terminal's child
        holds the surface token and can open this socket too.

        The dial is written first and stays written when a bar is refused: the
        answer then names each context the engine kept, so the panel says the
        turn was half done instead of reading as a click that did nothing.
        An engine older than the `sandboxed` context refuses that one bar.
        """
        written = await asyncio.to_thread(self._set_dial, value)
        kept = []
        for context, bar in dial.BARS[written].items():
            try:
                await sources.write_policy(self.config, "bar", {"context": context, "bar": bar})
            except Exception as exc:  # noqa: BLE001 - one refused bar must not hide the others
                kept.append(f"{context} ({exc})")
        if kept:
            return {"dial": written,
                    "error": f"{written} set, but the engine kept its bar for " + "; ".join(kept)}
        return {"dial": written, "bars": dial.BARS[written]}

    def _set_cap(self, client: _Client, field: object, value: object) -> float | None:
        """Set (or clear) one cap of the lit level, then publish the three.

        The cockpit's principal only: a cap raised by the agent's own token is
        money the agent granted itself.
        """
        lit = sources.read_dial(self.config.dream_toml)
        if lit is None:
            raise caps.CapError(f"no dial set in {self.config.dream_toml}")
        if not isinstance(field, str):
            raise caps.CapError(f"a cap needs a field name, got {field!r}")
        written = caps.write_override(self.config.dream_toml, lit, field, value)
        self._publish_caps(lit)
        return written

    def _set_subscription_limit(self, client: _Client, value: object) -> int | None:
        if client.principal != COCKPIT:
            raise PermissionError(
                f"principal {client.principal!r} may not set the subscription limit")
        return subscription.set_limit(self.config.dream_toml, value)

    async def republish_budget(self) -> list[dict]:
        """The budget frame again, with the dial re-read off disk.

        `poll_budget` runs every `budget_poll_s` (30s), and the dial's own
        allowance is derived from the dial rather than fetched, so without this
        a dial click leaves the panel on the previous position's caps for
        most of a minute and reads as a click that did nothing. Only the dial
        is re-read from `dream.toml`: the spend and the cloud ledger are
        hai-context's, and this reuses whatever the last poll put in the state
        rather than asking for them again on a keystroke.
        """
        budget = self.state.state.get("budget")
        if not budget:
            return []
        return await self.ingest_bus(
            sources.budget_frame(
                {"day": budget.get("day"), "tokens_spent": budget.get("tokens_spent")},
                budget.get("cloud") or {},
                sources.read_dial(self.config.dream_toml),
                caps.read_overrides(self.config.dream_toml),
                usage=subscription.view(self.config.dream_toml),
            )
        )

    async def emit(self, events: list[dict]) -> list[dict]:
        """Number, fold into the state, then fan out — in that order, under one lock.

        The lock is what makes a snapshot handed to a connecting client consistent
        with the events that follow it.
        """
        if not events:
            return []
        async with self._lock:
            for ev in events:
                if self.dnd and ev.get("name") == "notification":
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
        the other sockets (agents' `surface` tokens) and the resync the latter."""
        if "redacted" not in ev:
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
        return events + [{**self._view(ev, principal), "replay": True} for ev in self.state.feed]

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
        if (connection.request.path or "/").rstrip("/") == "/matrix":
            await matrix_tunnel.serve(connection, caller)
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
                # where hai-os's snapshot reads the surface's own activity from.
                on_launch=lambda key: self.log.append(
                    self.translator.session_id,
                    self.stamp(event(
                        AG.CUSTOM,
                        self.translator.session_id,
                        name="terminal.launched",
                        value={"launcher": key},
                    )),
                ),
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
                self._inbox_kick()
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
            await self._stop_voice(client)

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

    async def _push_badges(self, connection: ServerConnection, client: _Client) -> None:
        """The cockpit's dots and counts that are not events: what a connect and a
        resync both owe a page, since the snapshot carries none of them."""
        if client.principal != COCKPIT:
            return
        if self.dnd:  # a page assumes off
            await connection.send(json.dumps(self._dnd_frame()))
        if self.matrix_unread:
            await connection.send(json.dumps(self._unread_frame()))
        if self._gpu_frame:
            await connection.send(json.dumps(self._gpu_frame))
        # Like the Messages dot: only while something waits, so a page assumes 0.
        frame = await self._inbox_frame()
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

    @handles("resync", principal=ANY)
    async def _on_resync(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        client.desynced = True
        client.offer({"type": "RESYNC"})

    @handles("chat")
    async def _on_chat(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        if self._chat is None:
            return
        kind = message.get("type")
        # A task, not an await: an approval sent on this socket during the turn
        # is read by this loop, and the turn may run until it is answered.
        if client.turn is not None and not client.turn.done():
            await connection.send(json.dumps(self.stamp(event(
                AG.CUSTOM, self.translator.session_id, name="refused",
                value={"type": kind, "error": "a reply is still coming; ask once it ends"},
            ))))
        else:
            client.turn = asyncio.create_task(self._chat_turn(message))
            self._brief_tasks.add(client.turn)
            client.turn.add_done_callback(self._brief_tasks.discard)

    @handles(*INBOX_ACTIONS, principal=COCKPIT_ONLY)
    async def _on_inbox(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        kind = message.get("type")
        # The owner's conversations and his replies to them: the cockpit's alone,
        # answered privately, and never an event, so never in the session log.
        await self.private(connection, "inbox.read",
                           lambda: self.inbox_act(client, message))
        # A plain read changes nothing: pushing after it made the page read again, forever.
        if kind != "inbox":
            await self._inbox_push()
            self._inbox_kick()

    @handles("inbox.open", principal=COCKPIT_ONLY)
    async def _on_inbox_open(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private_async(connection, "inbox.opened",
                                 lambda: self.inbox_open(client, message.get("id")))

    @handles("approval")
    async def _on_approval(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.resolve_approval(message)

    @handles("held.answer", principal=COCKPIT_ONLY)
    async def _on_held_answer(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "held.answered",
                           lambda: self.answer_held(client, message))

    @handles("models")
    async def _on_models(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # A page asks for this and the reads below on every load, and the
        # socket takes asks one at a time: off its queue, so the page's
        # other answers, the Morning page's first, do not wait behind them.
        self._background(self.private_async(connection, "models.list", self.model_menu))

    @handles("model.select", principal=COCKPIT_ONLY)
    async def _on_model_select(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private_async(
            connection, "models.list", lambda: self.select_model(client, message)
        )

    @handles("chat.mode", principal=COCKPIT_ONLY)
    async def _on_chat_mode(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private_async(
            connection, "models.list", lambda: self.select_chat_mode(client, message)
        )

    @handles("brief.model", principal=COCKPIT_ONLY)
    async def _on_brief_model(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private_async(
            connection, "models.list", lambda: self.select_morning_model(client, message)
        )

    @handles("sessions")
    async def _on_sessions(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await connection.send(json.dumps(self._session_list()))

    @handles("replay")
    async def _on_replay(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await connection.send(json.dumps(self._session_replay(message.get("sessionId"))))

    @handles("voice.toggle")
    async def _on_voice_toggle(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.voice_toggle(client)

    @handles("voice.hush")
    async def _on_voice_hush(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The orb's stop button: the same cut as talking over the reply, without the mic.
        await self.hush()

    @handles("voice")
    async def _on_voice(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        if message.get("end"):
            await self.voice_end(connection, client)
        elif "chunk" in message:
            await self.voice_chunk(connection, client, message)
        else:
            await self.transcribe(connection, message)

    @handles("transcripts")
    async def _on_transcripts(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # Two lengths only, the panel's two: a page never picks how many logs get opened.
        limit = 100 if message.get("limit") == 100 else 50
        order = "started" if message.get("order") == "started" else "used"
        self._background(self.private(connection, "transcript.list",
                                      lambda: {"sessions": transcripts.sessions(limit, order)}))

    @handles("transcript")
    async def _on_transcript(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "transcript.read", lambda: transcripts.read(
            str(message.get("agent") or ""), str(message.get("id") or "")))

    @handles("transcript.delete", principal=COCKPIT_ONLY)
    async def _on_transcript_delete(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "transcript.deleted", lambda: self.delete_transcript(
            client, str(message.get("agent") or ""), str(message.get("id") or "")))

    @handles("note")
    async def _on_note(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "note.read",
                           lambda: notes.read(str(message.get("path") or "")))

    @handles("memory.open", principal=COCKPIT_ONLY)
    async def _on_memory_open(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # A memory tier opened on the desktop (Obsidian or the file manager):
        # the page names the tier, memory_open.py finds its store.
        await self.private(connection, "memory.opened",
                           lambda: self.open_memory(client, message.get("tier")))

    @handles("library")
    async def _on_library(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # What this box is governed by: the constitution and the user model
        # it runs on, the CLAUDE.md files a coding agent loads, and the
        # documents describing the composition. The index is names only.
        await self.private(connection, "library.index", library.index)

    @handles("library.read")
    async def _on_library_read(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # Answered only to the client that asked: the constitution carries
        # the owner's rulebook, and a file that outranks everything else in
        # a turn is not an event.
        await self.private(connection, "library.file",
                           lambda: library.read(message.get("id")))

    @handles("library.save", principal=COCKPIT_ONLY)
    async def _on_library_save(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # SOUL.md and USER.md outrank everything else in a turn, and a coding
        # agent holds the surface token: only the cockpit may write them.
        await self.private(connection, "library.saved",
                           lambda: self.save_library(
                               client, message.get("id"), message.get("text"),
                               message.get("base")))

    @handles("coding.list")
    async def _on_coding_list(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(
            connection, "coding.list", lambda: {**coding.listing(), "tiers": coding.tiers()}
        )

    @handles("coding.run")
    async def _on_coding_run(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.coding_run(connection, client, message)

    @handles("layout")
    async def _on_layout(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The owner's own arrangement of the page, answered only to the
        # client that asked for it — `private`, not `emit`, for the same
        # reason a note is: nothing happened, and a layout broadcast to
        # every open client would rearrange a window nobody touched.
        await self.private(connection, "layout.read",
                           lambda: {"layout": layout.read()})

    @handles("layout.save")
    async def _on_layout_save(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "layout.saved",
                           lambda: {"layout": layout.write(message.get("layout"))})

    @handles("dial", principal=COCKPIT_ONLY)
    async def _on_dial(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The owner's own trust level, not an event: like a layout save,
        # answered only to the client that clicked it. `sources.read_dial`
        # picks the new value up on its next poll and republishes it as
        # `/budget`'s `dial` field the way every other dial change already
        # reaches the panel; nothing here broadcasts it directly.
        await self.private_async(
            connection, "dial.saved",
            lambda: self.turn_dial(client, message.get("dial")),
        )
        # Unconditional, and off the file rather than off the message: a
        # refused click republishes the dial that is still on disk, which
        # is the truth either way.
        await self.republish_budget()

    @handles("cap", principal=COCKPIT_ONLY)
    async def _on_cap(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # One of the three caps of the level that is lit — what he may
        # spend per task, per day, per month. Written into `dream.toml` so
        # the dream tick reads the same number, and published where
        # hai-context reads it so the next escalation is judged against it.
        # `null` clears it back to the level's preset.
        await self.private(
            connection, "cap.saved",
            lambda: {
                "field": message.get("field"),
                "usd": self._set_cap(client, message.get("field"), message.get("usd")),
            },
        )
        await self.republish_budget()

    @handles("subscription.limit", principal=COCKPIT_ONLY)
    async def _on_subscription_limit(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The usage limit on subscription chat (subscription.py), a number of his
        # own like a cap, so the cockpit's alone.
        await self.private(
            connection, "subscription.saved",
            lambda: {"limit_percent": self._set_subscription_limit(
                client, message.get("percent"))},
        )
        await self.republish_budget()

    @handles("jobs")
    async def _on_jobs(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # hai-os's background jobs, read off disk for the panel that edits
        # them — private for the reason a dial click is.
        await self.private(connection, "jobs.read", lambda: jobs.read(
            self.config.jobs_toml, self.config.dream_toml, self.config.job_runs))

    @handles("jobs.save")
    async def _on_jobs_save(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "jobs.saved", lambda: jobs.save(
            self.config.jobs_toml, self.config.dream_toml, message.get("change"),
            self.config.job_runs))

    @handles("jobs.stop", principal=COCKPIT_ONLY)
    async def _on_jobs_stop(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "jobs.saved", lambda: self.stop_job(client, message))

    @handles("jobs.start", principal=COCKPIT_ONLY)
    async def _on_jobs_start(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "jobs.saved", lambda: self.start_job(client, message))

    @handles("policy")
    async def _on_policy(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # What the metered coding agent's tool calls are judged against —
        # read for the client that asked, like a layout, never broadcast.
        await self.private_async(connection, "policy.read",
                                 lambda: sources.read_policy(self.config))

    @handles("policy.rule", "policy.bar", principal=COCKPIT_ONLY)
    async def _on_policy_write(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        kind = message.get("type")
        await self.private_async(connection, "policy.read",
                                 lambda: self.write_policy(client, kind, message))

    @handles("setup")
    async def _on_setup(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # Has install.sh finished on this box — asked of hai-os's own check,
        # private like a layout: nothing happened, and every open client
        # asks for itself on connect anyway.
        self._background(self.private_async(connection, "setup.read", setup.read))

    @handles("morning", principal=COCKPIT_ONLY)
    async def _on_morning(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The Morning page's greeting and mail (morning.py), read off
        # Thunderbird's offline store for the cockpit alone. ~2 s of mbox
        # parsing, so beside the socket's other messages, not ahead of them.
        self._background(self.private(
            connection, "morning.read", lambda: self.read_morning(client, message.get("date"))))

    @handles("calendars.add", "calendars.remove")
    async def _on_calendars_change(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        kind = message.get("type")
        # The calendars HAI OS keeps (calendars.py), cockpit only; an add fetches its
        # address (up to 10 s), so in the background like the morning's.
        self._background(self.private(connection, "calendars.list", lambda: {
            "calendars": (calendars.add(client.principal, message.get("name"),
                                        message.get("address"))
                          if kind == "calendars.add"
                          else calendars.remove(client.principal, message.get("id")))}))

    @handles("mail.connect", principal=COCKPIT_ONLY)
    async def _on_mail_connect(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # One more account for the mail panel, connected through the engine
        # (sources.connect_mail); its login takes seconds, so in the background.
        self._background(self.private(
            connection, "mail.connected", lambda: self.connect_mail(client, message)))

    @handles("mail.seen", principal=COCKPIT_ONLY)
    async def _on_mail_seen(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # An opened message marked read on its server (sources.mark_seen).
        self._background(self.private(
            connection, "mail.marked", lambda: self.mark_seen(client, message)))

    @handles("prospects.answer", principal=COCKPIT_ONLY)
    async def _on_prospects_answer(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The owner's yes or no to a suggested event (prospects.py): the
        # cockpit's alone, like the mail the same page reads.
        await self.private(connection, "prospects.read", lambda: self.answer_prospect(
            client, message.get("id"), message.get("status")))

    @handles("prospects.sources", "prospects.log", "prospects.news", "prospects.calendar")
    async def _on_prospects_read(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        kind = message.get("type")
        # The Prospects page's reads (prospects_panel.py), answered to the asker only.
        await self.private(connection, kind, getattr(prospects_panel, kind[10:]))

    @handles(*prospects_panel.WRITES)
    async def _on_prospects_write(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        kind = message.get("type")
        # Cockpit only: an add makes the box fetch a URL (prospects_panel.change).
        await self.private_async(
            connection, "prospects.sources",
            lambda: prospects_panel.change(client.principal, kind, message))

    @handles("day", principal=COCKPIT_ONLY)
    async def _on_day(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The evening half of that page (day.py): commits, desk time, runs.
        # ~2 s of git subprocesses: in the background like the morning's.
        self._background(self.private(
            connection, "day.read", lambda: self.read_day(client, message.get("date"))))

    @handles("memory.review", principal=COCKPIT_ONLY)
    async def _on_memory_review(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The evening's look at what the fact store adds to every prompt.
        await self.private(connection, "memory.reviewed",
                           lambda: self.review_memory(client, message.get("date")))

    @handles("memory.archive", principal=COCKPIT_ONLY)
    async def _on_memory_archive(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "memory.archived", lambda: self.archive_memory(
            client, message.get("texts"), message.get("restore") is True,
            message.get("seen")))

    @handles("proposals.list", "proposals.act", principal=COCKPIT_ONLY)
    async def _on_proposals(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The evening's look at what the machine changed or proposes (proposals.py).
        # An act can run git or hai-memory: in the background, off the socket's loop.
        self._background(self.private(
            connection, "proposals.listed", lambda: self.review_proposals(client, message)))

    @handles("brief", principal=COCKPIT_ONLY)
    async def _on_brief(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The local model's start-of-day direction or evening reflection
        # (brief.py). Slow, so it runs beside the socket's other messages.
        self._background(self.private(
            connection, "brief.read",
            lambda: self.read_brief(client, message.get("part"), message.get("force"),
                                    message.get("date"))))

    @handles("brief.edit", principal=COCKPIT_ONLY)
    async def _on_brief_edit(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The owner's rewrite of that text; answered as the text itself.
        await self.private(connection, "brief.read", lambda: self.edit_brief(
            client, message.get("part"), message.get("text")))

    @handles("work", principal=COCKPIT_ONLY)
    async def _on_work(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # One local-model summary per repository committed to today (brief.work).
        self._background(self.private(
            connection, "work.read", lambda: self.read_work(client, message.get("date"))))

    @handles("mail.rank", principal=COCKPIT_ONLY)
    async def _on_mail_rank(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # Which mail the local model would show first (brief.important).
        self._background(self.private(
            connection, "mail.ranked", lambda: self.rank_mail(client)))

    @handles("journal.save", principal=COCKPIT_ONLY)
    async def _on_journal_save(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # Writes into the owner's vault, so the cockpit's alone too.
        await self.private(connection, "journal.saved",
                           lambda: self.save_journal(client, message.get("text"),
                                                             message.get("base", ""),
                                                             message.get("section")))

    @handles("tailnet")
    async def _on_tailnet(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The dots under the face: the server node and anyone else online.
        self._background(self.private_async(connection, "tailnet.read", tailnet.read))

    @handles("setup.apply", principal=COCKPIT_ONLY)
    async def _on_setup_apply(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The engine-config keys the owner ticked on the setup card. It edits
        # the engine's config and restarts it, so only the cockpit's own
        # socket may ask — the same bar as a change to the agent's gate.
        await self.private_async(connection, "setup.read",
                                 lambda: self.apply_setup(client, message.get("keys")))

    @handles("setup.messages", principal=COCKPIT_ONLY)
    async def _on_setup_messages(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The setup card's *Messages* answer (D.76): it decides whether this
        # box runs a server others can reach, so the cockpit's alone.
        await self.private_async(connection, "setup.read",
                                 lambda: self.choose_messages(client, message.get("choice")))

    @handles("setup.other", principal=COCKPIT_ONLY)
    async def _on_setup_other(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # "Do you already have a Matrix account?" (B11); the cockpit's alone, like the rest.
        await self.private_async(connection, "setup.read",
                                 lambda: self.choose_other(client, message.get("choice")))

    @handles("setup.companions", principal=COCKPIT_ONLY)
    async def _on_setup_companions(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # The companion apps ticked on the setup card; installing them runs
        # downloads on this box, so the cockpit's alone, like the rest.
        await self.private_async(connection, "setup.read",
                                 lambda: self.choose_companions(client, message.get("ids")))

    @handles("shutdown")
    async def _on_shutdown(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "shutdown.read",
                           lambda: self.shutdown.status(time.time()))

    @handles("stack.down", principal=COCKPIT_ONLY)
    async def _on_stack_down(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "stack.down", lambda: self.stack_down(client))

    @handles("shutdown.arm", "shutdown.cancel", principal=COCKPIT_ONLY)
    async def _on_shutdown_set(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        kind = message.get("type")
        await self.private(connection, "shutdown.read",
                           lambda: self.set_shutdown(client, kind == "shutdown.arm"))

    @handles("dnd.set", principal=COCKPIT_ONLY)
    async def _on_dnd_set(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private_async(connection, "dnd.read",
                                 lambda: self.set_dnd(client, message.get("on")))

    @handles("research.list")
    async def _on_research_list(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # A CLI spawn, 0.3 s at best: off the queue like `models`.
        self._background(self.private_async(connection, "research.list", research.listing))

    @handles("research.read")
    async def _on_research_read(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private_async(connection, "research.read",
                                 lambda: research.read(str(message.get("slug") or "")))

    @handles("research.run", principal=ANY)
    async def _on_research_run(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.research_run(connection, message, client)

    @handles("talk.list", principal=COCKPIT_ONLY)
    async def _on_talk_list(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private(connection, "talk.list", lambda: self.talk_listing(client))

    @handles("talk.new", "talk.open", principal=COCKPIT_ONLY)
    async def _on_talk_switch(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.private_async(connection, "talk.list",
                                 lambda: self.switch_talk(client, message))

    @handles("notification.seen", "notification.open", principal=COCKPIT_ONLY)
    async def _on_notification(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.notice_seen(client, message)

    @handles("matrix.opened")
    async def _on_matrix_opened(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        await self.matrix_opened(client)

    @handles("notify", principal=ANY)
    async def _on_notify(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        # HAI OS's own notices (machine/notify.py) come in here rather than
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
        await self._announce(
            _capped(message.get("summary"), NOTIFY_SUMMARY_MAX),
            _capped(message.get("body"), NOTIFY_BODY_MAX),
            urgency=urgency if urgency in (0, 1, 2) else 1,
            app_name=_capped(message.get("app_name"), NOTIFY_APP_MAX) or "HAI OS",
            terminal=sent_from,
            quiet=message.get("quiet") is True,
        )


    async def write_policy(self, client: _Client, kind: str, message: dict) -> dict:
        """One change to the coding agent's gate, answered with the policy as it now stands.

        The write reaches the engine under the cockpit's principal, so only a socket
        that authenticated as the cockpit may ask for one: the metered terminal's
        child holds the surface token, can open this socket too, and must never
        borrow the cockpit's right to loosen its own gate.
        """
        if kind == "policy.rule":
            body = {key: message.get(key) for key in ("tool", "class", "decision")}
            await sources.write_policy(self.config, "rules", body)
        else:
            body = {"context": message.get("context"), "bar": message.get("bar")}
            await sources.write_policy(self.config, "bar", body)
        return await sources.read_policy(self.config)

    def stack_down(self, client: _Client) -> dict:
        """Stop the whole interface (`haictl down`). The cockpit's principal only: an
        agent's token reaches this socket and must not be able to switch HAI OS off."""
        stack.down()
        return {"stopping": True}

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
            await asyncio.to_thread(dnd.write, on)
            self.dnd = on
            for peer in self._clients:
                if peer.principal == COCKPIT:
                    peer.offer(self._dnd_frame())
        return {"on": self.dnd}

    def _dnd_frame(self) -> dict:
        return {"type": "dnd", "on": self.dnd}

    async def apply_setup(self, client: _Client, ids: object) -> dict:
        return await setup.apply(ids)

    async def choose_messages(self, client: _Client, value: object) -> dict:
        return await setup.choose_messages(value)

    async def choose_other(self, client: _Client, value: object) -> dict:
        return await setup.choose_other(value)

    async def choose_companions(self, client: _Client, value: object) -> dict:
        return await setup.choose_companions(value)

    @staticmethod
    def _saved_pick(key: str = "model") -> str:
        try:
            return choices.read_pick("header", key)
        except choices.ChoiceError as exc:
            # Loud, and local: a pick that cannot be read must not route a turn anywhere else.
            logger.warning("the saved model pick is unreadable (%s); answering locally", exc)
            return ""

    def _keep_pick(self, pick: str) -> None:
        self._pick = pick
        choices.write_pick("header", pick)

    def _chat_mode(self) -> str:
        """The switch's position, or the one mode the pick has when it cannot chat both ways."""
        modes = choices.chat_modes(self._pick)
        return self._mode if self._mode in modes else modes[0]

    async def select_chat_mode(self, client: _Client, message: dict) -> dict:
        """The compose box's switch: one completion or an agent, answered with the menu."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not choose the chat mode")
        mode = str(message.get("mode") or "")
        if mode not in choices.chat_modes(self._pick):
            raise ValueError(f"the picked model cannot chat as {mode[:32]!r}")
        self._mode = mode
        choices.write_pick("header", mode, key="mode")
        return await self.model_menu()

    async def model_menu(self) -> dict:
        """What may answer this box, and what is answering it now.

        Two lists, because they are two different acts: a local model is the GGUF
        `llama-server` has loaded (choosing another restarts it), a cloud route is one of
        hai-context's pinned purposes (choosing one escalates the next turn instead).
        """
        active = await sources.engine_model(self.config)
        try:
            cloud = await sources.cloud_options(self.config)
        except Exception as exc:  # noqa: BLE001 - hai-context down is "no cloud", not an error page
            logger.info("cloud routes unreadable (%s); offering local only", exc)
            cloud = {"configured": False, "local_only": False, "routes": []}
        # What is loaded is the unit's `LLAMA_MODEL`, not `active`: the engine names itself
        # by llama-server's alias, which matches no path on disk and would mark nothing.
        loaded = await models.loaded_model()
        local = [{**m, "label": choices.short_model(m["name"])}
                 for m in models.local_models(loaded or active)]
        gguf = next((m["id"] for m in local if m["active"]), "")
        tiers = await asyncio.to_thread(coding.tiers)
        # No pick is the loaded GGUF, which the header lists by name.
        if self._pick:
            selected = self._pick
        elif loaded == models.NONE:
            selected = models.NONE
        else:
            selected = gguf
        on_demand = models.on_demand()
        try:
            morning_pick = choices.read_pick("morning")
        except choices.ChoiceError as exc:
            logger.warning("the saved Morning model is unreadable (%s); showing local", exc)
            morning_pick = ""
        if morning_pick in ("", choices.LOCAL):
            morning_pick = choices.local_tier(tiers) or choices.LOCAL
        return {"local": local, "cloud": cloud, "selected": selected, "active": active,
                "gguf": gguf, "on_demand": on_demand,
                "chat": {"mode": self._chat_mode(), "modes": list(choices.chat_modes(self._pick))},
                # Every picker's list, from one place (choices.py); the page keeps what each
                # picker holds itself except the two the gateway holds.
                "choices": {
                    name: {"options": choices.model_options(
                        name, local=local, cloud=cloud, tiers=tiers, on_demand=on_demand),
                        "selected": {"header": selected, "morning": morning_pick}.get(name, "")}
                    for name in choices.CONSUMERS}}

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
            listed = await self._tier_named(choice, runners=("claude", "ctx"))
            if choices.tier_kind(listed) == "cloud" and not choices.route_for(
                    listed, await sources.cloud_options(self.config)):
                raise ValueError(f"no hai-context route serves {listed.get('model')}")
            # The loaded GGUF's own tier is no pick at all (the switch says how it chats);
            # any other answers by `--ask`.
            self._keep_pick("" if choices.tier_kind(listed) == "local" else choice)
        elif choice == models.ON_DEMAND:
            # A toggle, not a pick: which model answers stays what it was.
            await models.set_on_demand(not models.on_demand())
        elif choice == models.NONE:
            await models.select_none()
            sources.forget_engine_model()
            self._keep_pick("")
        else:
            await models.select_local(choice)
            # The backend is a different process on a different GGUF now, and what the
            # engine answers about itself is cached for the life of this one.
            sources.forget_engine_model()
            self._keep_pick("")
        return await self.model_menu()

    async def _tier_named(self, choice: str, *, runners: tuple[str, ...]) -> dict:
        """A `tier:` pick must name a tier the lane lists, run by one of `runners`."""
        name = choice.removeprefix(choices.TIER)
        listed = next((t for t in await asyncio.to_thread(coding.tiers)
                       if t.get("name") == name), None)
        if listed is None or listed.get("runner") not in runners:
            raise ValueError(f"no tier {name!r} that answers here")
        return listed

    async def select_morning_model(self, client: _Client, message: dict) -> dict:
        """The Morning page's model: `local` or a tier, kept for its next write (brief.py)."""
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not choose the model")
        choice = str(message.get("model") or choices.LOCAL)
        if choice != choices.LOCAL:
            if not choice.startswith(choices.TIER):
                raise ValueError(f"{choice!r} is not a model Morning can use")
            listed = await self._tier_named(choice, runners=("claude", "ctx"))
            if choices.tier_kind(listed) == "cloud":
                raise ValueError("the brief may not escalate, so Morning has no cloud model")
        choices.write_pick("morning", "" if choice == choices.LOCAL else choice)
        return await self.model_menu()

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

    def stop_job(self, client: _Client, message: dict) -> dict:
        """End a background job's running child. The cockpit's principal only: an
        agent holding the surface token must not be able to kill the owner's jobs."""
        jobs.stop(message.get("job"), self.config.job_runs)
        return jobs.read(self.config.jobs_toml, self.config.dream_toml, self.config.job_runs)

    def start_job(self, client: _Client, message: dict) -> dict:
        """Run a background job now. The cockpit's principal only, like `stop_job`:
        a job spends money and holds gigabytes, so an agent's token may not start one."""
        jobs.start(message.get("job"), self.config.jobs_toml, self.config.job_runs)
        return jobs.read(self.config.jobs_toml, self.config.dream_toml, self.config.job_runs)

    def talk_listing(self, client: _Client) -> dict:
        # The owner's conversations: not for a coding agent holding the surface token.
        if client.principal != COCKPIT:
            raise PermissionError(f"principal {client.principal!r} may not read the talks")
        return {"current": self._talk_id, **talks.listing()}

    async def switch_talk(self, client: _Client, message: dict) -> dict:
        """Put the live thread away and start a new one, or bring a saved one back.

        Every attached body is handed the new thread as a `MESSAGES_SNAPSHOT`,
        the same event a connecting page resumes from, so the orb and a second
        cockpit agree with the page that asked.
        """
        if self.state.replying():
            raise RuntimeError("a reply is still coming; switch once it ends")
        if message.get("type") == "talk.open":
            talk_id = str(message.get("id") or "")
            messages = (await asyncio.to_thread(talks.load, talk_id))["messages"]
        else:
            talk_id, messages = talks.new_id(), []
        self._save_talk()
        self._talk_id = talk_id
        self.state.replace_messages(messages)
        await self.emit([event(AG.MESSAGES_SNAPSHOT, self.translator.session_id,
                               messages=list(self.state.messages))])
        return self.talk_listing(client)

    def _save_talk(self) -> None:
        # In the loop, not a thread: one small file, and awaiting here would let
        # the turn's speaker task run ahead of `run_chat` returning.
        talks.save(self._talk_id, list(self.state.messages))

    def read_morning(self, client: _Client, when=None) -> dict:
        # Every coding agent's child holds the surface token and reaches this
        # socket: the owner's inbox is not theirs to read.
        past = day.parse_date(when)
        if past:
            # Mail has no history: a past day never asks the engine for it.
            return morning.read(past=past)
        try:
            engine = sources.engine_mail(self.config)
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            # The engine down or refusing leaves Thunderbird's accounts on the page.
            engine = {"error": str(exc)}
        try:
            waiting = self.inbox.morning()
        except (OSError, sqlite3.Error) as exc:
            waiting = {"error": str(exc), "waiting": 0, "threads": []}
        return {**morning.read(engine), "inbox": waiting, "objective": day.objective()}

    def connect_mail(self, client: _Client, message: dict) -> dict:
        # The same principal as the read: an agent holding the surface token must
        # not attach a mailbox of its choosing to the owner's page and index.
        return sources.connect_mail(self.config, message)

    def open_memory(self, client: _Client, tier) -> dict:
        # Every coding agent's child holds the surface token: it has no business
        # throwing windows over the owner's desktop.
        return memory_open.open_tier(str(tier or ""))

    def mark_seen(self, client: _Client, message: dict) -> dict:
        return sources.mark_seen(self.config, message)

    def answer_prospect(self, client, event_id, status):
        return prospects.answer(event_id, status,
                                morning.find_profile(morning.THUNDERBIRD.expanduser()))

    def read_day(self, client, when=None):
        past = day.parse_date(when)
        return day.read(day.noon(past) if past else None)

    def review_memory(self, client, when=None):
        past = day.parse_date(when)
        if past:
            return {"date": past.isoformat(), **facts.review(day.noon(past).timestamp())}
        return facts.review()

    def archive_memory(self, client, texts, restore, seen=None):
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

    def review_proposals(self, client, message):
        # Approving puts code and repositories into force: the cockpit's alone.
        if message.get("type") == "proposals.list":
            return proposals.listing()
        return proposals.act(message.get("id"), message.get("action"))

    def read_brief(self, client, part, force, when=None):
        # The model reads the owner's private files and mail: the cockpit alone.
        if past := day.parse_date(when):
            # A day that is over is read from the cache and never written: no model call.
            return brief.past(part, day.noon(past))
        return brief.read(token_for(self.config.tokens, SURFACE), part, force is True)

    def edit_brief(self, client, part, text):
        # It becomes the journal note's reflection: the cockpit alone.
        return brief.edit(part, text)

    def read_work(self, client, when=None):
        # Commit text is the owner's: the cockpit alone. Summaries come from the work-summary job.
        if past := day.parse_date(when):
            # The summaries a past day kept; the model is not asked for the rest.
            kept = brief.work_cached(day.noon(past)) or {}
            return {"date": past.isoformat(), "repos": kept.get("repos") or {},
                    "overall": kept.get("overall") or ""}
        kept = brief.work_cached() or {}
        return {"date": time.strftime("%Y-%m-%d"), "repos": kept.get("repos") or {},
                "overall": kept.get("overall") or ""}

    def rank_mail(self, client):
        # Mail is the owner's and strangers' text: the cockpit alone.
        return brief.important(token_for(self.config.tokens, SURFACE))

    def _background(self, coro) -> None:
        async def quietly() -> None:
            # The page may have closed while the model was thinking.
            with contextlib.suppress(ConnectionClosed):
                await coro

        task = asyncio.create_task(quietly())
        self._brief_tasks.add(task)
        task.add_done_callback(self._brief_tasks.discard)

    def save_journal(self, client, text, base="", section=None):
        if not isinstance(text, str) or not isinstance(base, str):
            raise ValueError("journal.save needs a text and its base")
        if section == "objective":
            return day.save_objective(text, base)
        if section not in (None, "journal"):
            raise ValueError(f"no journal section {section!r}")
        return day.save(text, base, reflection=brief.reflection(), work=brief.work_cached())

    def delete_transcript(self, client: _Client, agent: str, session_id: str) -> dict:
        # A coding agent holds the surface token too: only the cockpit throws a session away.
        return transcripts.trash(agent, session_id)

    def save_library(
        self, client: _Client, file_id: object, text: object, base: object = None
    ) -> dict:
        return library.write(file_id, text, base)

    async def coding_run(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        """Start one `coder.py --goal` run on a branch of its own, broadcast to every body.

        Only the cockpit may start one: the run spends money and commits, and the
        coding agent inside every run (and the metered terminal's) holds the
        surface token and can open this socket on 127.0.0.1. Everything else a
        run could be refused for is checked before a process exists."""
        async def refuse(error: str) -> None:
            await self._research_frame(connection, "coding.error", {"error": error})

        if client.principal != COCKPIT:
            await refuse(f"principal {client.principal!r} may not start a coding run")
            return
        if self._coding_task is not None and not self._coding_task.done():
            await refuse("a coding run is already going")
            return
        goal = str(message.get("goal") or "").strip()
        check = str(message.get("check") or "").strip()
        planner = str(message.get("planner") or "")
        coder = str(message.get("coder") or "")
        try:
            repo = coding.validate(
                goal, str(message.get("repo") or ""), check, planner=planner, coder=coder
            )
        except coding.CodingError as exc:
            await refuse(str(exc))
            return
        # Claimed before anything awaits, for the reason `research_run` gives.
        self._coding_task = asyncio.create_task(
            self._run_coding(goal, repo, check, planner, coder)
        )
        started = {"goal": goal, "repo": str(repo), "planner": planner, "coder": coder}
        await self.emit([event(AG.CUSTOM, self.translator.session_id, name="coding.started",
                               value=started)])

    async def _run_coding(
        self, goal: str, repo: Path, check: str, planner: str, coder: str
    ) -> None:
        thread = self.translator.session_id
        try:
            result = await coding.run(
                goal, repo, check, token=self.config.tokens.get(OMP, ""), planner=planner,
                coder=coder
            )
        except Exception as exc:  # noqa: BLE001 - a crashed lane must not kill the socket
            logger.warning("coding.run failed: %s", exc)
            await self.emit([event(AG.CUSTOM, thread, name="coding.error",
                                   value={"error": str(exc)})])
            await self._announce("Coding run failed", f"{goal[:120]}\n\n{exc}", urgency=2,
                                 opens=CODER_OPENS)
            return
        summary = coding.summary(result)
        await self.emit([event(AG.CUSTOM, thread, name="coding.done", value=summary)])
        where = f"on {summary['branch']}" if summary["branch"] else "and changed nothing"
        await self._announce(
            "Coding run finished" if summary["ok"] else "Coding run stopped",
            f"{goal[:120]}: {summary['kept']} of {summary['tasks']} tasks kept {where}"
            f" (${summary['cost_usd'] or 0:.2f}).",
            opens=CODER_OPENS,
        )

    async def research_run(
        self, connection: ServerConnection, message: dict, client: _Client
    ) -> None:
        """Start one `hai-research ask`, broadcast to every attached body.

        A refusal below is private — it answers a request only this client
        made — but the run itself is not: the engine starts one through
        hai-research's plugin, whose socket is not the window the owner is
        watching, so a private `research.started` would leave the cockpit's
        research page blank for the whole run.

        Checked and refused here, before anything is spawned: a question that
        cannot succeed (empty, or past hai-research's own cap) and a second
        run while one is already going, which would either race the first
        into the same wiki or double the minutes-long wait for no reason.
        """
        question = str(message.get("question") or "").strip()
        if self._research_task is not None and not self._research_task.done():
            await self._research_frame(
                connection, "research.error", {"error": "a research run is already going"}
            )
            return
        if not question or len(question) > research.MAX_QUESTION:
            await self._research_frame(connection, "research.error", {
                "error": f"a research question must be 1-{research.MAX_QUESTION} characters",
            })
            return
        sources = message.get("sources", research.DEFAULT_SOURCES)
        # A bool is an int to Python; `true` is never a count of pages.
        if (
            isinstance(sources, bool)
            or not isinstance(sources, int)
            or not 1 <= sources <= research.MAX_SOURCES
        ):
            await self._research_frame(connection, "research.error", {
                "error": f"research sources must be a whole number 1-{research.MAX_SOURCES}",
            })
            return
        where = message.get("where", list(research.DEFAULT_WHERE))
        if (
            not isinstance(where, list)
            or not where
            or not all(isinstance(p, str) and p in research.PLACES for p in where)
        ):
            await self._research_frame(connection, "research.error", {
                "error": f"research where must be a non-empty list of {', '.join(research.PLACES)}",
            })
            return
        where = list(dict.fromkeys(where))
        # The research lane's own token reads untrusted pages: it must never start
        # a vault search. The engine's `research_private` asks the owner first and
        # then connects as the gateway.
        if "vault" in where and client.principal not in (COCKPIT, GATEWAY):
            await self._research_frame(connection, "research.error", {
                "error": "the private vault is only searched from the cockpit "
                         "or the engine after approval",
            })
            return
        # The task is created — and so claims the "one run at a time" slot —
        # before anything here awaits. Sending `research.started` first and
        # scheduling the task after would leave a gap where a second
        # `research.run`, arriving while that send is in flight, reads
        # `_research_task` as still empty and starts a race instead of a
        # refusal.
        self._research_task = asyncio.create_task(self._run_research(question, sources, where))
        await self.emit(
            self.translator.research(True)
            + [event(AG.CUSTOM, self.translator.session_id,
                     name="research.started",
                     value={"question": question, "where": where})]
        )

    async def _run_research(self, question: str, sources: int, where: list[str]) -> None:
        """The run itself, off the message handler so the socket stays live for it.

        A crashed or slow CLI ends the run with `research.error` rather than
        raising: the surface stays up and the orb comes back off `research`
        either way, which a raised exception here would not do.
        """
        private = "vault" in where
        try:
            result = await research.run(question, sources=sources, where=where)
        except Exception as exc:  # noqa: BLE001 - a crashed CLI must not kill the socket
            logger.warning("research.run failed: %s", exc)
            failed = event(AG.CUSTOM, self.translator.session_id,
                           name="research.error", value={"error": str(exc)})
            if private:  # an error can quote the vault; only the cockpit reads it
                failed["redacted"] = {"error": "private research failed"}
            await self.emit(self.translator.research(False) + [failed])
            if private:
                await self._announce("Private research failed", question, urgency=2,
                                     opens={"surface": "research"})
            else:
                await self._announce("Research failed", f"{question}\n\n{exc}", urgency=2,
                                     opens={"surface": "research"})
            return
        # Broadcast: the finished panel is the one part every attached body
        # should show, and `state.REPLAYED_CUSTOM` already carries
        # `a2ui.panel`, so a client that reconnects later gets it back free.
        thread = self.translator.session_id
        # Only a panel that is actually there is broadcast. A `null` value would
        # reach every attached body and render as the catalog's unknown-node
        # placeholder — a visible artifact in everyone's window for a run that
        # otherwise succeeded, and the asking client still gets the whole
        # payload below either way.
        panel = result.get("panel")
        # A vault run's text reaches the cockpit alone (`_view` hands everyone else,
        # the log and the replay the `redacted` twin).
        if isinstance(panel, dict):
            shown = event(AG.CUSTOM, thread, name="a2ui.panel", value=panel)
            if private:
                shown["redacted"] = {"type": "panel", "title": "Private research"}
            await self.emit([shown])
        done = event(AG.CUSTOM, thread, name="research.done", value=result)
        if private:
            done["redacted"] = {"private": True}
        await self.emit(self.translator.research(False) + [done])
        # A run takes minutes and outlives the reply that started it, so the
        # owner is somewhere else when it lands. `research.done` reaches an
        # attached body that renders panels and nobody else; a notification is
        # what the avatar actually draws (2026-09-14). Same door a desktop
        # `Notify` comes through, so it replays on reconnect like any other.
        # A double-click on its Activity line opens the page itself; a private
        # run's slug stays off the log, so that line opens the panel alone.
        if private:
            await self._announce("Private research finished", question,
                                 opens={"surface": "research"})
        else:
            await self._announce("Research finished", _landed(question, result),
                                 opens={"surface": "research",
                                        "slug": str(result.get("slug") or "")})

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
            self._matrix_dot -= {e for e, k in self._matrix_notices.items() if k in value["keys"]}
            await self.set_matrix_unread(len(self._matrix_dot))
        else:
            value = {"key": message.get("key")}
            self._matrix_dot -= {e for e, k in self._matrix_notices.items() if k == value["key"]}
            await self.set_matrix_unread(len(self._matrix_dot))
            nid = message.get("id")
            if isinstance(nid, int) and not isinstance(nid, bool) and nid > 0:
                await dbus_daemon.invoke_default(nid)
        await self.emit([event(AG.CUSTOM, self.translator.session_id,
                               name="notification.seen", value=value)])

    def _unread_frame(self) -> dict:
        return {"type": "matrix.unread", "count": self.matrix_unread}

    async def set_matrix_unread(self, count: int) -> None:
        """Tell every cockpit socket the unread count, when it changed. Not `emit`:
        it is a badge, not something that happened, and stays out of the log."""
        if count == self.matrix_unread:
            return
        self.matrix_unread = count
        for client in self._clients:
            if client.principal == COCKPIT:
                client.offer(self._unread_frame())

    async def announce_message(self, who: str, summary: str, body: str,
                               event_id: str = "", path: str = "", quiet: bool = False) -> None:
        """A Messages notice whose text only the cockpit sees (`_view`): every other
        reader, the session log included, gets the sender's localpart and "New message".
        `event_id` is remembered so `matrix_read` can let the notice go; `path` is the
        Cinny route a click opens (`matrix_notify.route`), the cockpit's alone too.
        `quiet` (a group, `matrix_notify.quiet`) leaves it at its Activity row."""
        data = {"app_name": "Messages", "summary": summary, "body": body, "urgency": 1,
                "quiet": quiet}
        if path:
            data["cinny"] = path
        events = self.translator.bus({"type": "notification", "data": data})
        if (summary, body, path) != (who, matrix_notify.UNREAD, ""):
            plain = self.translator.bus({"type": "notification", "data": {
                "app_name": "Messages", "summary": who, "body": matrix_notify.UNREAD,
                "urgency": 1, "quiet": quiet}})[0]["value"]
            for ev in events:
                ev["redacted"] = plain
        await self.emit(events)
        if event_id:
            self._matrix_notices[event_id] = events[0]["timestamp"]
            self._save_notices()
            self._matrix_dot.add(event_id)
            await self.set_matrix_unread(len(self._matrix_dot))
        # `who` is the sender's localpart: a bridge's ghost names its network (inbox.py).
        await self._inbox_take({**data, "summary": summary, "body": body, "sender": who})

    def _load_notices(self) -> dict[str, float]:
        try:
            raw = json.loads(self._notices_path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("matrix notice map unreadable, started empty: %s", exc)
            return {}
        if not isinstance(raw, dict):
            logger.warning("matrix notice map is not an object, started empty")
            return {}
        return {e: float(k) for e, k in raw.items()
                if isinstance(e, str) and isinstance(k, (int, float)) and not isinstance(k, bool)}

    def _save_notices(self) -> None:
        """Prune, then write by temp file and rename. A disk that refuses costs the
        persistence, never the notice."""
        cutoff = time.time() - NOTICE_KEEP_S
        newest = sorted(((k, e) for e, k in self._matrix_notices.items() if k >= cutoff))
        self._matrix_notices = {e: k for k, e in newest[-NOTICE_KEEP:]}
        tmp = self._notices_path.with_suffix(".tmp")
        try:
            self._notices_path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(self._matrix_notices))
            tmp.replace(self._notices_path)
        except OSError as exc:
            logger.warning("matrix notice map not saved: %s", exc)

    async def matrix_opened(self, client: _Client) -> None:
        """The owner opened Messages: everything until now counts as seen for the dot.
        The notices stay undimmed, since opening Messages is not reading every chat."""
        if client.principal == COCKPIT:
            self._matrix_dot.clear()
            await self.set_matrix_unread(0)

    async def matrix_read(self, event_ids: set[str]) -> None:
        """Messages the owner read in another client (Cinny, the phone): their notices
        are seen, by the same `notification.seen` key a click on the row sends."""
        for eid in sorted(event_ids & self._matrix_notices.keys()):
            key = self._matrix_notices.pop(eid)
            self._save_notices()
            await self.emit([event(AG.CUSTOM, self.translator.session_id,
                                   name="notification.seen", value={"key": key})])
        self._matrix_dot -= event_ids
        await self.set_matrix_unread(len(self._matrix_dot))

    async def matrix_rooms_read(self, rooms: set[str]) -> None:
        """Rooms whose newest message the owner read elsewhere: close their waiting
        threads when the Inbox's `read_clears` choice is on. Pushes only when something
        closed, as `inbox_replies_once` does."""
        try:
            if rooms and self.inbox.prefs()["read_clears"] and await asyncio.to_thread(
                    self.inbox.read_elsewhere, rooms):
                await self._inbox_push()
        except (OSError, sqlite3.Error) as exc:
            logger.warning("inbox: read check stopped: %s", exc)

    # -- the Inbox (inbox.py) -----------------------------------------------

    async def _inbox_take(self, data: dict) -> None:
        """File one notification in the Inbox, if its app or sender is chosen. A
        broken store must never cost the notification itself, which already went out."""
        try:
            thread = await asyncio.to_thread(self.inbox.take, data)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("inbox: notification not filed: %s", exc)
            return
        if thread is not None:
            await self._inbox_route(thread)
            await self._inbox_push()
            self._inbox_kick()

    async def _inbox_route(self, thread: object) -> str:
        """Give a card a desktop app raised its chat in Messages, when that app's
        network is bridged: the owner answers there, without leaving the cockpit."""
        try:
            want = await asyncio.to_thread(self.inbox.route_wanted, thread)
            path = await matrix_notify.find_chat(*want) if want else ""
            if path:
                await asyncio.to_thread(self.inbox.set_route, thread, path)
            return path
        except (OSError, sqlite3.Error, LookupError) as exc:
            logger.warning("inbox: no Messages chat looked up: %s", exc)
            return ""

    async def _inbox_frame(self) -> dict:
        try:
            waiting = await asyncio.to_thread(self.inbox.waiting_count)
        except (OSError, sqlite3.Error):
            waiting = 0
        return {"type": "inbox.changed", "waiting": waiting}

    async def _inbox_push(self) -> None:
        """The waiting count to every cockpit socket. Not `emit`: a badge, not something
        that happened, and the conversations it counts stay out of the log."""
        frame = await self._inbox_frame()
        for client in self._clients:
            if client.principal == COCKPIT:
                client.offer(frame)

    def _inbox_kick(self) -> None:
        self._inbox_more = True
        if self._inbox_task is None or self._inbox_task.done():
            self._inbox_task = asyncio.create_task(self._inbox_drafts())

    async def _inbox_drafts(self) -> None:
        """Draft every reply that is due, one at a time, then stop. A conversation
        still moving is waited out first, so a burst is answered once. A kick that
        lands while this runs is seen before it returns: nothing between the last
        look and the return yields to the loop."""
        while True:
            self._inbox_more = False
            try:
                job = await asyncio.to_thread(self.inbox.next_draft)
                if job is not None and job["quiet_s"] < INBOX_SETTLE_S:
                    await asyncio.sleep(INBOX_SETTLE_S - job["quiet_s"])
                    self._inbox_more = True
                elif job is not None:
                    await inbox.draft_thread(
                        self.inbox, job, token_for(self.config.tokens, SURFACE))
                    await self._inbox_push()
                    self._inbox_more = True
            except (OSError, sqlite3.Error, LookupError, ValueError, RuntimeError,
                    TypeError, httpx.HTTPError) as exc:
                logger.warning("inbox: drafting stopped: %s", exc)
                return
            except Exception:  # noqa: BLE001 - this task is the loop's outermost boundary
                logger.exception("inbox: drafting stopped")
                return
            if not self._inbox_more:
                return

    async def inbox_replies_once(self) -> int:
        """Close each waiting bridged thread whose room's newest message is the owner's
        own and newer than the thread's last incoming one (he answered on his phone or
        in Messages), with that message as its reply. A thread reading dismissed first
        (opening a chat to answer reads it) becomes a reply the same way. Each look also
        keeps the room's newest messages for the card, so his answer shows on his side.
        Pushes only when something changed: a push on a plain look would make the
        cockpit read again, which is the loop 860afc4 ended."""
        closed, changed = 0, False
        try:
            waiting = await asyncio.to_thread(self.inbox.waiting_rooms)
            dismissed = await asyncio.to_thread(self.inbox.dismissed_rooms)
            for (thread, path, last_at), close in [
                    *((r, self.inbox.replied_elsewhere) for r in waiting),
                    *((r, self.inbox.replied_after_reading) for r in dismissed)]:
                room = matrix_notify.room_of(path)
                told = await matrix_notify.history(room, inbox.CONTEXT_MESSAGES) if room else []
                if not told:
                    continue
                changed |= await asyncio.to_thread(self.inbox.save_history, thread, told)
                newest = told[-1]
                if (newest.get("from_me") and newest.get("at", 0) > last_at
                        and await asyncio.to_thread(close, thread, last_at, newest["text"])):
                    closed += 1
        except (OSError, sqlite3.Error) as exc:
            logger.warning("inbox: reply check stopped: %s", exc)
        if closed or changed:
            await self._inbox_push()
        return closed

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
        if frame == self._gpu_frame:
            return False
        self._gpu_frame = frame
        for client in self._clients:
            if client.principal == COCKPIT:
                client.offer(frame)
        return True

    async def watch_gpu(self) -> None:
        while True:
            try:
                await self.gpu_once()
            except Exception as exc:  # noqa: BLE001 - one bad read must not end the gateway's gather
                logger.warning("gpu: read failed: %s", type(exc).__name__)
            await asyncio.sleep(2)

    async def watch_inbox_replies(self) -> None:
        while True:
            await asyncio.sleep(inbox.reply_check_s())
            try:
                await self.inbox_replies_once()
            except Exception as exc:  # noqa: BLE001 - one bad room must not end the gateway's gather
                logger.warning("inbox: reply check failed: %s", type(exc).__name__)

    def inbox_act(self, client: _Client, message: dict) -> dict:
        # A coding agent holds the surface token and reaches this socket: the owner's
        # conversations, and what he answers in them, are not its to read or write.
        kind, thread = message.get("type"), message.get("id")
        if kind == "inbox.prefs":
            self.inbox.save_prefs(message.get("apps"), message.get("people"),
                                  message.get("read_clears"), message.get("tab_count"))
        elif kind == "inbox.draft":
            self.inbox.edit(thread, message.get("text"))
        elif kind == "inbox.redraft":
            self.inbox.redraft(thread)
        elif kind == "inbox.done":
            self.inbox.done(thread, message.get("how"), message.get("text"))
        elif kind == "inbox.reopen":
            self.inbox.reopen(thread)
        elif kind == "inbox.about":
            self.inbox.save_about(message.get("who"), message.get("text"))
        return self.inbox.view()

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
        path = await self._inbox_route(thread)
        if path:
            await self._inbox_push()
            return {"ok": True, "how": "messages", "cinny": path}
        return {"ok": False, "how": "messages", "cinny": "/home/",
                "error": f"No chat named {want[1]} was found in Messages, so it opened on "
                         "your chats: pick it there."}

    async def _announce(
        self, summary: str, body: str, *, urgency: int = 1, app_name: str = "HAI OS",
        terminal: str | None = None, quiet: bool = False, opens: dict | None = None,
    ) -> None:
        """One notification from inside this process, exactly as if it had arrived
        on the bus. HAI OS owns ``org.freedesktop.Notifications``, so there is no
        outside daemon to hand it to and no second notification system to build.
        `quiet` keeps it to its Activity row: no toast, no orange line. `opens` is
        the cockpit panel its Activity row's double-click leads to."""
        data = {"app_name": app_name, "summary": summary, "body": body, "urgency": urgency}
        if terminal:
            data["terminal"] = terminal
        if quiet:
            data["quiet"] = True
        if opens:
            data["open"] = opens
        await self.ingest_bus({"type": "notification", "data": data})

    async def _research_frame(self, connection: ServerConnection, name: str, value: dict) -> None:
        """One private CUSTOM frame to the asking client, quiet if it has since disconnected.

        `research.run` can take minutes; the page that asked is free to close
        in the meantime, and a dead socket here is not this gateway's problem
        to raise — same suppression `_pump_partials` uses for the same reason.
        """
        with contextlib.suppress(ConnectionClosed):
            await connection.send(json.dumps(
                self.stamp(event(AG.CUSTOM, self.translator.session_id, name=name, value=value))
            ))

    async def transcribe(self, connection: ServerConnection, message: dict) -> None:
        """Turn the dock's recording into text, and answer only the page that sent it.

        Deliberately not `emit`: a transcript is not something that happened to
        the system, it is a draft in one person's input box. Broadcasting it
        would put the owner's half-formed sentence on every connected client
        and into the session log, before he has decided to say it.
        """
        try:
            pcm = base64.b64decode(message.get("audio") or "", validate=True)
        except (ValueError, binascii.Error) as exc:
            await self._send_voice(connection, {"error": str(exc)})
            return
        value = await self._transcribe(pcm, int(message.get("rate") or voice.RATE))
        await self._send_voice(connection, value)

    async def voice_toggle(self, sender: _Client) -> None:
        """Ask the attached bodies to start or stop recording.

        This is how a key pressed with no hai window focused reaches the
        microphone: the compositor runs `hai-surface --voice-toggle`, which
        connects, sends this, and leaves. Only a page can open a microphone, so
        the gateway can do nothing here but pass the press on.

        Not `emit`: nothing happened to the system, and a toggle in the session
        log would have a replay reach for the owner's microphone. The sender is
        skipped because it is the hotkey's own short-lived connection, which has
        no page and no microphone behind it.
        """
        toggle = self.stamp(
            event(AG.CUSTOM, self.translator.session_id, name="voice.toggle", value={})
        )
        for client in self._clients:
            if client is not sender:
                client.offer(toggle)

    async def voice_chunk(
        self, connection: ServerConnection, client: _Client, message: dict
    ) -> None:
        """One block of live PCM; starts the streaming process on an utterance's first chunk."""
        try:
            pcm = base64.b64decode(message.get("chunk") or "", validate=True)
        except (ValueError, binascii.Error) as exc:
            logger.warning("voice chunk was not base64: %s", exc)
            return
        utt = client.voice
        if utt is None:
            # The barge-in: the owner has started talking, so the box stops. It
            # happens on the recording's first chunk rather than on its
            # transcript, because a reply that keeps going until the sentence
            # interrupting it has been decoded is not an interruption.
            await self.hush()
            utt = client.voice = _VoiceUtterance(int(message.get("rate") or voice.RATE))
            utt.live = await self._take_live()
            if utt.live is not None:
                utt.pump = asyncio.create_task(self._pump_partials(connection, utt.live))
        if len(utt.pcm) + len(pcm) > voice.MAX_BYTES:
            utt.over_budget = True
            await self._stop_voice(client)
            await self._send_voice(connection, {
                "error": f"{len(utt.pcm) + len(pcm)} bytes of audio is more than this accepts",
            })
            return
        utt.pcm.extend(pcm)
        if utt.live is not None:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await utt.live.feed(pcm)

    async def voice_end(self, connection: ServerConnection, client: _Client) -> None:
        """Stop the live process and answer with the transcript of the whole utterance.

        Which process answers is `HAI_VOICE_DOUBLE_SHOT` (`voice.py` says why).
        The batch engine is also the fallback whenever the streaming one never
        started or never reached its closing line, so a transcript still arrives
        when the stream has died rather than nothing at all.
        """
        double_shot = self.config.voice_double_shot
        utt = await self._stop_voice(client, drain=not double_shot)
        if utt is None or utt.over_budget:
            return  # nothing recorded, or the cap already answered with an error
        streamed = utt.live.final if utt.live is not None else None
        if not double_shot and streamed is not None:
            value = {"text": streamed}
        else:
            value = await self._transcribe(bytes(utt.pcm), utt.rate)
        await self._send_voice(connection, value)

    async def _stop_voice(
        self, client: _Client, *, drain: bool = False
    ) -> _VoiceUtterance | None:
        """Tear down whatever live utterance a connection has in progress, closed or not.

        `drain` ends the utterance the way the streaming protocol expects — stdin
        closed, then its reader run to EOF — which is what pads the tail, decodes
        it and fills `live.final`. Without it the process is killed where it
        stands, because the caller is about to re-decode the whole recording.
        """
        utt = client.voice
        client.voice = None
        if utt is None:
            return None
        if drain and utt.live is not None and utt.pump is not None:
            utt.live.close_stdin()
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(utt.pump, STREAM_DRAIN_S)
        if utt.live is not None:
            await utt.live.close()
        if utt.pump is not None:
            utt.pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await utt.pump
        self._prewarm()
        return utt

    def _prewarm(self) -> None:
        """Load the next streaming process now, so the next press does not wait on it.

        Nothing stops it at shutdown and nothing needs to: the process ends its
        own utterance at EOF on stdin, which is what closing the gateway's pipe
        gives it.
        """
        if self.config.voice_prewarm and self._spare is None:
            self._spare = asyncio.create_task(self._start_live())

    async def _start_live(self) -> voice.LiveTranscriber | None:
        """A streaming process, or `None` — a missing one costs partials, not the turn."""
        try:
            return await voice.LiveTranscriber.start()
        except voice.VoiceError as exc:
            logger.warning("live transcriber unavailable, continuing without partials: %s", exc)
            return None

    async def _take_live(self) -> voice.LiveTranscriber | None:
        """The pre-warmed process if one is ready or loading, otherwise a new one."""
        spare, self._spare = self._spare, None
        return await spare if spare is not None else await self._start_live()

    async def _pump_partials(
        self, connection: ServerConnection, live: voice.LiveTranscriber
    ) -> None:
        """Fan the live process's growing hypothesis to the one connection that started it.

        Same private, never-broadcast, never-logged path as `transcribe()` — a
        partial is even more of a half-formed sentence than a final one.
        """
        thread = self.translator.session_id
        try:
            async for partial in live.partials():
                await connection.send(json.dumps(self.stamp(
                    event(AG.CUSTOM, thread, name="voice.partial", value={"text": partial})
                )))
        except ConnectionClosed:
            pass

    async def _transcribe(self, pcm: bytes, rate: int) -> dict:
        try:
            return {"text": await voice.transcribe(pcm, rate)}
        except voice.VoiceError as exc:
            logger.warning("voice transcription failed: %s", exc)
            return {"error": str(exc)}

    async def _send_voice(self, connection: ServerConnection, value: dict) -> None:
        thread = self.translator.session_id
        await connection.send(json.dumps(self.stamp(
            event(AG.CUSTOM, thread, name="voice.transcript", value=value)
        )))

    def _session_list(self) -> dict:
        """R8: which past sessions the cockpit's replay view can pick from."""
        return event(AG.CUSTOM, self.translator.session_id, name="session.list",
                     value={"sessions": self.log.sessions()})

    def _session_replay(self, session_id: str | None) -> dict:
        """R8: one session's full logged sequence, for deterministic scrubbing."""
        events = self.log.replay(session_id) if session_id else []
        return event(AG.CUSTOM, self.translator.session_id, name="session.replay",
                     value={"sessionId": session_id, "events": events})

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
                "ok": terminal.answer_held_message(name, decision)}

    async def resolve_approval(self, message: dict) -> None:
        """One approval answer: POST to the existing REST, no event on success.

        A failed POST still can't kill the socket, but the operator's card must
        not sit "answered" while nothing actually happened upstream — so failure
        gets a CUSTOM event the cockpit can use to unstick it.
        """
        if self._approvals is None:
            return
        action_id = message.get("id")
        decision = message.get("decision")
        if not action_id or decision not in ("approve", "deny"):
            return
        try:
            await self._approvals(
                str(action_id),
                decision,
                always=bool(message.get("always")),
                message=str(message.get("message") or "").strip(),
            )
        except Exception as exc:  # noqa: BLE001 - a failed POST must not kill the socket
            logger.warning("approval %s %s failed: %s", action_id, decision, exc)
            await self.emit([
                event(
                    AG.CUSTOM,
                    self.translator.session_id,
                    name="approval.failed",
                    value={"id": str(action_id), "decision": decision, "reason": str(exc)},
                )
            ])

    async def say(self, text: str) -> asyncio.Future[bool] | None:
        """Queue one piece of a reply to be spoken, if this box speaks at all.

        Returns as soon as it is queued, never when it is heard — same
        contract as `voice.Speaker.say` — but with a future that resolves once
        hai-voice reports this utterance finished (True if a barge-in cut it
        off), so a caller feeding a reply piece by piece can wait for one
        before sending the next. None if the box does not speak, the text is
        blank, or the synthesizer would not take it — never raises at the
        caller, because a synthesizer that will not start is a box that
        answers in text, which is what it did before it could talk, and not a
        failed turn.
        """
        if not self.config.speak or not text.strip():
            return None
        speaker = await self._voice_out()
        if speaker is None:
            return None
        waiter: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._say_waiters.append(waiter)
        try:
            await speaker.say(text)
        except voice.VoiceError as exc:
            logger.warning("the synthesizer would not take the reply: %s", exc)
            self._say_waiters.remove(waiter)
            await self._drop_speaker()
            return None
        return waiter

    async def hush(self) -> None:
        """Cut off whatever is being said, and stop the turn behind it from
        queuing its next sentence. Silent when nothing is being said.

        hai-voice's own `stop` only drops the utterance playing right now
        (hai-voice/src/hai_voice/__main__.py:298-304 kills the speaker and sets
        the cut flag, but never touches what is already sitting in its
        `incoming` queue) — so without the flag below, a barge-in would cut
        one sentence and the next would start immediately anyway.
        """
        if self._active_speech_hush is not None:
            self._active_speech_hush.set()
        if self._speaker is None:
            return
        try:
            await self._speaker.stop()
        except voice.VoiceError as exc:
            logger.warning("the synthesizer would not stop: %s", exc)
            await self._drop_speaker()

    async def _voice_out(self) -> voice.Speaker | None:
        """The speaking process, started once and shared by every later reply."""
        if self._speaker is not None:
            return self._speaker
        if self._speaker_task is None:
            self._speaker_task = asyncio.create_task(voice.Speaker.start())
        try:
            self._speaker = await self._speaker_task
        except voice.VoiceError as exc:
            logger.warning("this box cannot speak: %s", exc)
            self._speaker_task = None
            return None
        self._speaker_pump = asyncio.create_task(self._pump_speaking())
        return self._speaker

    async def _pump_speaking(self) -> None:
        """Resolve each `say()` waiter, in the order hai-voice reports them finished.

        `Speaker.finished()` yields once per queued utterance in queued order,
        and every `say()` appended its waiter to `_say_waiters` in that same
        order, so the leftmost one is always the one this event belongs to.
        """
        speaker = self._speaker
        assert speaker is not None
        async for done in speaker.finished():
            if self._say_waiters:
                waiter = self._say_waiters.popleft()
                if not waiter.done():
                    waiter.set_result(done)

    async def _drop_speaker(self) -> None:
        """Forget a synthesizer that has died, so the next reply starts a new one."""
        speaker, self._speaker, self._speaker_task = self._speaker, None, None
        if self._speaker_pump is not None:
            self._speaker_pump.cancel()
            self._speaker_pump = None
        while self._say_waiters:
            waiter = self._say_waiters.popleft()
            if not waiter.done():
                waiter.cancel()
        if speaker is not None:
            await speaker.close()

    async def _speak_turn(
        self, sentences: asyncio.Queue[str | None], hushed: asyncio.Event
    ) -> None:
        """Feed one turn's sentences to the speaker one at a time.

        Each is only sent once the last has been heard out or cut off, so
        `hush()` setting `hushed` always lands before the next one is queued —
        see `hush()`'s docstring for why that has to be true one at a time
        rather than checked once up front. `voice.speaking` brackets the whole
        turn, once, regardless of how many sentences it took: announcing per
        utterance was the thing worth avoiding here, or the orb would strobe
        between every sentence.
        """
        started = False
        interrupted = False
        while True:
            sentence = await sentences.get()
            if sentence is None or hushed.is_set():
                break
            waiter = await self.say(sentence)
            if waiter is None:
                continue
            if not started:
                started = True
                await self.emit(
                    self.translator.speaking(True)
                    + [event(AG.CUSTOM, self.translator.session_id, name="voice.speaking",
                             value={"on": True, "listen": self.config.open_mic})]
                )
            if await waiter:
                interrupted = True
                hushed.set()
                break
        if started:
            await self.emit(
                self.translator.speaking(False)
                + [event(AG.CUSTOM, self.translator.session_id, name="voice.speaking",
                         value={"on": False, "interrupted": interrupted})]
            )

    async def _chat_turn(self, request: dict) -> None:
        try:
            await self.run_chat(request)
        except Exception:  # noqa: BLE001 - a task's exception is otherwise read by nobody
            logger.exception("chat turn failed")

    async def run_chat(self, request: dict) -> None:
        """Relay one chat turn: the body asks here, never at the engine directly."""
        # The owner's pick travels as the request's model, which is what `chat_frames`
        # branches on — a `cloud:` name leaves by hai-context's escalation lane, anything
        # else by the engine; `local` is one hai-context completion on the loaded GGUF, the
        # switch's other position. A caller naming its own model still wins.
        if not request.get("model"):
            if self._pick:
                request = {**request, "model": self._pick}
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
        started = False
        # Sentences reach the speaker as they complete, not once the whole
        # reply is written — fed to `_speak_turn` as a background task so a
        # slow-to-speak turn never stalls this loop's own text streaming or
        # the connection's read loop (which is what a later barge-in needs
        # free to arrive on).
        splitter = _SentenceSplitter()
        hushed = asyncio.Event()
        self._active_speech_hush = hushed
        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        self._speak_task = asyncio.create_task(self._speak_turn(sentences, hushed))
        try:
            async for chunk in self._chat(request):
                if not started:
                    await self.emit(
                        self.translator.chat_start(str(chunk.get("id") or "chatcmpl-unknown"))
                    )
                    started = True
                if chunk.get("event"):
                    await self.emit(self.translator.named(chunk["event"], chunk.get("data") or {}))
                else:
                    await self.ingest_chat_chunk(chunk)
                    for sentence in splitter.feed(reply_text(chunk)):
                        sentences.put_nowait(sentence)
        except Exception as exc:  # noqa: BLE001 - a failed turn is a surface event
            logger.warning("chat relay failed: %s", exc)
            # Only TEXT_MESSAGE_END closes a message: one left open keeps
            # `replying()` true and `switch_talk` refusing until a restart.
            thread = self.translator.session_id
            await self.emit(
                [event(AG.TEXT_MESSAGE_END, thread, messageId=mid)
                 for mid, m in list(self.state._open.items()) if m["role"] == "assistant"]
                + self.translator.named("agent_tick_error", {"error": str(exc)})
            )
            self.translator._messages.clear()
            # Whatever was already split off and queued still gets said — it
            # is finished text. What was never confirmed complete is not.
            sentences.put_nowait(None)
            self._save_talk()
            return
        tail = splitter.flush()
        if tail:
            sentences.put_nowait(tail)
        sentences.put_nowait(None)
        self._save_talk()

    def serve(self):
        """Async context manager yielding the running server."""
        self._prewarm()
        # A pasted image is allowed up to 10 MiB (terminal.py); websockets' default
        # 1 MiB cap closed the socket on an ordinary screenshot, and base64 adds a third.
        return serve(self.handler, self.config.host, self.config.port, max_size=MAX_FRAME_BYTES)


# Every kind a token other than the cockpit's may send.
ANY_PRINCIPAL = frozenset(kind for kind, h in HANDLERS.items() if h.principal == ANY)

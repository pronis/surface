"""The surface's own WebSocket on :18700 — AG-UI out, authenticated, snapshot-first."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hmac
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from hai_surface import layout, notes, terminal, transcripts, voice
from hai_surface.agui import EventType as AG
from hai_surface.agui import Sequencer, event
from hai_surface.config import SURFACE, Config, token_for
from hai_surface.sessionlog import SessionLog
from hai_surface.state import SurfaceState
from hai_surface.translate import Translator

logger = logging.getLogger(__name__)

# An OpenAI-shaped client sends its token as a bearer; a body sends the header.
CREDENTIAL_HEADERS = ("authorization", "x-hai-token", "x-api-key")
AUTH_TIMEOUT = 5.0
# A client this far behind is resynced from the snapshot rather than replayed.
CLIENT_QUEUE = 256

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


class _Client:
    __slots__ = ("queue", "desynced", "voice")

    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=CLIENT_QUEUE)
        self.desynced = False
        # The one live utterance this connection is mid-recording, if any.
        self.voice: _VoiceUtterance | None = None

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
        self.translator = translator or Translator(raw=config.raw)
        self.state = SurfaceState()
        self._chat = chat
        self._approvals = approvals
        self._seq = Sequencer()
        self.log = log or SessionLog()
        self._clients: set[_Client] = set()
        self._lock = asyncio.Lock()

    # -- ingest -------------------------------------------------------------

    async def ingest_bus(self, payload: dict) -> list[dict]:
        return await self.emit(self.translator.bus(payload))

    async def ingest_chat_chunk(self, chunk: dict) -> list[dict]:
        return await self.emit(self.translator.chat_chunk(chunk))

    async def emit(self, events: list[dict]) -> list[dict]:
        """Number, fold into the state, then fan out — in that order, under one lock.

        The lock is what makes a snapshot handed to a connecting client consistent
        with the events that follow it.
        """
        if not events:
            return []
        async with self._lock:
            for ev in events:
                self.stamp(ev)
                self.state.apply(ev)
                self.log.append(self.translator.session_id, ev)
                for client in self._clients:
                    client.offer(ev)
        return events

    def _resume(self) -> list[dict]:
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
        return events + [{**ev, "replay": True} for ev in self.state.feed]

    def stamp(self, ev: dict) -> dict:
        """Per-thread numbering: a consumer can tell a gap from a pause."""
        return self._seq.stamp(ev)

    # -- serving ------------------------------------------------------------

    async def handler(self, connection: ServerConnection) -> None:
        if await self.principal(connection) is None:
            await connection.close(1008, "unauthorized")
            return
        # One port, two paths. `/terminal` is a PTY restricted to the
        # launcher table (terminal.py); everything else is the AG-UI stream this
        # gateway has always served, and an unknown path lands there rather than
        # being refused, because the page has only ever connected to "/".
        if (connection.request.path or "/").rstrip("/") == "/terminal":
            await terminal.serve(
                connection,
                token_for(self.config.tokens, SURFACE),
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
        client = _Client()
        async with self._lock:
            snapshot = self._resume()
            self._clients.add(client)
        try:
            for ev in snapshot:
                await connection.send(json.dumps(ev))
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
            if hmac.compare_digest(presented, secret):
                return name
        return None

    async def _pump(self, connection: ServerConnection, client: _Client) -> None:
        while True:
            ev = await client.queue.get()
            if client.desynced:
                # Drain what is left: the snapshot supersedes it.
                while not client.queue.empty():
                    client.queue.get_nowait()
                client.desynced = False
                async with self._lock:
                    resync = self._resume()
                for item in resync:
                    await connection.send(json.dumps(item))
                continue
            await connection.send(json.dumps(ev))

    async def _on_client_message(
        self, connection: ServerConnection, client: _Client, raw: str | bytes
    ) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        if kind == "resync":
            client.desynced = True
            client.offer({"type": "RESYNC"})
        elif kind == "chat" and self._chat is not None:
            await self.run_chat(message)
        elif kind == "approval":
            await self.resolve_approval(message)
        elif kind == "sessions":
            await connection.send(json.dumps(self._session_list()))
        elif kind == "replay":
            await connection.send(json.dumps(self._session_replay(message.get("sessionId"))))
        elif kind == "voice" and message.get("end"):
            await self.voice_end(connection, client)
        elif kind == "voice" and "chunk" in message:
            await self.voice_chunk(connection, client, message)
        elif kind == "voice":
            await self.transcribe(connection, message)
        elif kind == "transcripts":
            await self.private(connection, "transcript.list",
                               lambda: {"sessions": transcripts.sessions()})
        elif kind == "transcript":
            await self.private(connection, "transcript.read", lambda: transcripts.read(
                str(message.get("agent") or ""), str(message.get("id") or "")))
        elif kind == "note":
            await self.private(connection, "note.read",
                               lambda: notes.read(str(message.get("path") or "")))
        elif kind == "layout":
            # The owner's own arrangement of the page, answered only to the
            # client that asked for it — `private`, not `emit`, for the same
            # reason a note is: nothing happened, and a layout broadcast to
            # every open client would rearrange a window nobody touched.
            await self.private(connection, "layout.read",
                               lambda: {"layout": layout.read()})
        elif kind == "layout.save":
            await self.private(connection, "layout.saved",
                               lambda: {"layout": layout.write(message.get("layout"))})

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
            utt = client.voice = _VoiceUtterance(int(message.get("rate") or voice.RATE))
            try:
                utt.live = await voice.LiveTranscriber.start()
            except voice.VoiceError as exc:
                # No partials this utterance; the accurate final still arrives at `end`.
                logger.warning("live transcriber unavailable, continuing without partials: %s", exc)
            else:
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
        """Stop the live process and answer with the accurate transcript of the whole utterance."""
        utt = await self._stop_voice(client)
        if utt is None or utt.over_budget:
            return  # nothing recorded, or the cap already answered with an error
        value = await self._transcribe(bytes(utt.pcm), utt.rate)
        await self._send_voice(connection, value)

    async def _stop_voice(self, client: _Client) -> _VoiceUtterance | None:
        """Tear down whatever live utterance a connection has in progress, closed or not."""
        utt = client.voice
        client.voice = None
        if utt is None:
            return None
        if utt.live is not None:
            await utt.live.close()
        if utt.pump is not None:
            utt.pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await utt.pump
        return utt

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
            await self._approvals(str(action_id), decision, always=bool(message.get("always")))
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

    async def run_chat(self, request: dict) -> None:
        """Relay one chat turn: the body asks here, never at the engine directly."""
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
        except Exception as exc:  # noqa: BLE001 - a failed turn is a surface event
            logger.warning("chat relay failed: %s", exc)
            await self.emit(
                self.translator.named("agent_tick_error", {"error": str(exc)})
            )

    def serve(self):
        """Async context manager yielding the running server."""
        return serve(self.handler, self.config.host, self.config.port)

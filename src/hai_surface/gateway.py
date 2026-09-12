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
# How long the streaming process gets to pad its tail and print its closing line
# once the recording stops. It is a fraction of a second of work; past this the
# process is not answering and the batch engine takes the utterance instead.
STREAM_DRAIN_S = 5.0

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
        elif kind == "voice.toggle":
            await self.voice_toggle(client)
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

    async def say(self, text: str) -> None:
        """Say a finished reply out loud, if this box speaks at all.

        Never raises at the caller: a synthesizer that will not start is a box
        that answers in text, which is what it did before it could talk, and not
        a failed turn.
        """
        if not self.config.speak or not text.strip():
            return
        speaker = await self._voice_out()
        if speaker is None:
            return
        try:
            await speaker.say(text)
        except voice.VoiceError as exc:
            logger.warning("the synthesizer would not take the reply: %s", exc)
            await self._drop_speaker()
            return
        await self.emit([
            event(AG.CUSTOM, self.translator.session_id, name="voice.speaking",
                  value={"on": True, "listen": self.config.open_mic}),
        ])

    async def hush(self) -> None:
        """Cut off whatever is being said. Silent when nothing is."""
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
        """Tell the room when the box has stopped talking.

        The page needs the end of a reply, not only its start: an avatar that
        went on mouthing after the sound stopped would be the same lie the
        `speaking` state told when nothing was ever synthesized.
        """
        speaker = self._speaker
        assert speaker is not None
        async for done in speaker.finished():
            await self.emit([
                event(AG.CUSTOM, self.translator.session_id, name="voice.speaking",
                      value={"on": False, "interrupted": done}),
            ])

    async def _drop_speaker(self) -> None:
        """Forget a synthesizer that has died, so the next reply starts a new one."""
        speaker, self._speaker, self._speaker_task = self._speaker, None, None
        if self._speaker_pump is not None:
            self._speaker_pump.cancel()
            self._speaker_pump = None
        if speaker is not None:
            await speaker.close()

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
        # ponytail: the whole reply is spoken once it is finished, so the box is
        # silent while the model is still writing. Speaking sentence by sentence
        # as they arrive is the upgrade, and needs a sentence splitter that does
        # not cut on "Dr." — worth it once replies are long enough to wait for.
        spoken = []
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
                    spoken.append(reply_text(chunk))
                    await self.ingest_chat_chunk(chunk)
        except Exception as exc:  # noqa: BLE001 - a failed turn is a surface event
            logger.warning("chat relay failed: %s", exc)
            await self.emit(
                self.translator.named("agent_tick_error", {"error": str(exc)})
            )
            return
        await self.say("".join(spoken))

    def serve(self):
        """Async context manager yielding the running server."""
        self._prewarm()
        return serve(self.handler, self.config.host, self.config.port)

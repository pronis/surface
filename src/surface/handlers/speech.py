"""The voice channel: the microphone in (streamed or one-shot, live partials) and the
spoken reply out (sentence queue, hush, talk-over)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import os
import re
import tempfile
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from surface import brief, day, sources, voice, week
from surface.agui import EventType as AG
from surface.agui import event
from surface.handlers import COCKPIT_ONLY, OWNER, handles
from surface.handlers.chat import ask_in_talk, say_in_talk, switch_talk
from surface.pronis_env import env as read_env

if TYPE_CHECKING:
    from surface.gateway import _Client

logger = logging.getLogger(__name__)


@handles("voice.toggle")
async def on_voice_toggle(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await voice_toggle(gw, client)


@handles("voice.hush")
async def on_voice_hush(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The orb's stop button: the same cut as talking over the reply, without the mic.
    await hush(gw)


@handles("voice.say")
async def on_voice_say(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # An answer's Speak button: what is being said stops, and this answer is read instead.
    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return
    await say_aloud(gw, text)


#: A tour step's message id: `tour-` and the step's own name, so a reader of the saved talk
#: can tell the tour's lines from the model's replies.
TOUR_ID = re.compile(r"tour-[a-z0-9-]{1,60}")
TOUR_MAX_CHARS = 2000
TALK_NAME_CHARS = 80


@handles("tour.say", principal=COCKPIT_ONLY)
async def on_tour_say(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """A step of the first-run tour (cockpit/tour.js): its fixed words go into the live talk
    as the box's own message, so the next turn carries them to the model, and are read
    aloud when `speak` asks for it and the box speaks. A talk nobody has written in yet takes
    the tour's name (`talk`), or the list shows it as an untitled talk."""
    text, message_id = message.get("text"), message.get("id")
    if not (isinstance(text, str) and text.strip() and len(text) <= TOUR_MAX_CHARS
            and isinstance(message_id, str) and TOUR_ID.fullmatch(message_id)):
        return
    name = message.get("talk")
    if (isinstance(name, str) and name.strip() and len(name) <= TALK_NAME_CHARS
            and "name" not in gw._talk_meta
            and not any(m.get("role") == "user" for m in gw.state.messages)):
        gw._talk_meta["name"] = " ".join(name.split())
    await say_in_talk(gw, gw._talk_id, message_id, text)
    if message.get("speak") is True:
        await say_aloud(gw, text)


#: What the Morning page can open a talk about, and how the talk is named. Each text is one the
#: box wrote or kept itself: the page names the part and the day, never the words.
REVIEW_PARTS = {"dawn": "Morning direction", "dusk": "Evening reflection",
                "week": "The week review", "chats": "Needs you", "conduct": "How you chatted"}


def kept_review(part: object, when: object) -> tuple[str, str, str]:
    """(name, day, text) of a part's kept text, read from the brief's own store (the one the
    owner's edits are written to), never asked of a model. ValueError says what is missing."""
    if not isinstance(part, str) or part not in REVIEW_PARTS:
        raise ValueError(f"there is no review called {part!r} to talk about")
    found = day.parse_date(when)
    now = datetime.now().astimezone()
    if part == "week":
        key = f"week-{week.monday(now, found):%Y-%m-%d}"
        text = (brief.cached(key).get("week") or {}).get("text")
        shown = key.removeprefix("week-")
    else:
        at = day.noon(found) if found else brief._evening(now) if part == "dusk" else now
        shown = f"{at:%Y-%m-%d}"
        if part in brief.CHAT_PARTS:  # the day's note has no section for these
            text = (brief.cached(shown).get(part) or {}).get("text")
        else:
            text = brief.past(part, at).get("text")
    if not (text and text.strip()):
        raise ValueError(f"no {REVIEW_PARTS[part].lower()} was kept for {shown}: nothing to talk about")
    return REVIEW_PARTS[part], shown, text.strip()


@handles("talk.about", principal=COCKPIT_ONLY)
async def on_talk_about(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """The Morning page's "Talk about it" (cockpit/morning.js): a new talk that opens with a
    kept review as the box's own message, so the owner's first line is a question about it and
    nothing reaches a model before he writes it. The page sends `{part, date}` only: the words
    are read here, so no page can put words in the box's mouth. The talk is marked secret (the
    kept-home path): the texts rest on his chats, mail, commits and notes, so a cloud pick
    answers on this computer. Answered as `talk.list`, like `talk.new`, so a refusal (nothing
    kept, a reply still coming) reads in the Talk page's status."""
    openings = gw._review_openings

    async def open_review(part: str, title: str, shown: str, text: str) -> None:
        # `switch_talk` awaits after it sets the live talk: the name, the mark and the message
        # go on the id it returned, never on `gw._talk_id` read afterwards.
        talk_id = (await switch_talk(gw, client, {"type": "talk.new"}))["opened"]
        await say_in_talk(gw, talk_id, f"review-{part}-{shown}-{uuid.uuid4().hex[:6]}",
                          f"{title}\n\n{text}", {"name": title, "secret": True}, create=True)

    about = f"{message.get('part')}:{message.get('date') or ''}"

    async def seed() -> dict:
        # A refusal carries `about` too, so the page ends the wait on its own press's answer only.
        try:
            name, shown, text = kept_review(message.get("part"), message.get("date"))
            part = message["part"]
            key = (part, shown)
            # A second press while the first talk is still opening joins it, never opens another.
            if key not in openings:
                task = openings[key] = asyncio.ensure_future(
                    open_review(part, f"{name}, {shown}", shown, text))
                task.add_done_callback(lambda _: openings.pop(key, None))
            await asyncio.shield(openings[key])
            return {**gw.talk_listing(client), "about": about}
        except Exception as exc:  # noqa: BLE001 - a bad request must not kill the socket
            logger.warning("talk.about failed: %s", exc, exc_info=True)
            return {"error": str(exc), "about": about}

    await gw.private_async(connection, "talk.list", seed)


def tour_marker() -> Path:
    """`PRONIS_TOUR_FILE`, else `~/.config/pronis/tour-done`: its existence means the welcome tour
    was taken or dismissed on this box, in any browser."""
    return Path(read_env("PRONIS_TOUR_FILE") or Path.home() / ".config/pronis/tour-done")


@handles("tour.state", principal=COCKPIT_ONLY)
async def on_tour_state(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """Whether the welcome tour's cue should still light (cockpit/tour.js asks on every
    connect); `done: true` records that it was taken or dismissed. One file per box, so the
    cue lights in every cockpit until the person answers it, whichever page loaded first."""
    async def answer() -> dict:
        marker = tour_marker()
        if message.get("done") is True and not marker.exists():
            marker.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=marker.parent, prefix=".tour-done.")
            os.close(fd)
            os.replace(tmp, marker)
        return {"done": marker.exists()}
    await gw.private_async(connection, "tour.state", answer)


async def say_aloud(gw, text: str) -> None:
    """Stop what is being said and read `text` instead, sentence by sentence."""
    await hush(gw)
    hushed = asyncio.Event()
    gw._active_speech_hush = hushed
    sentences: asyncio.Queue[str | None] = asyncio.Queue()
    splitter = _SentenceSplitter()
    for sentence in [*splitter.feed(text), splitter.flush(), None]:
        sentences.put_nowait(sentence)
    gw._speak_task = asyncio.create_task(_speak_turn(gw, sentences, hushed, asked=True))


@handles("voice")
async def on_voice(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    if client.voice_cut:
        # A page already ended this wake recording; the service records on until its quiet.
        client.voice_cut = not message.get("end")
        return
    if message.get("end"):
        await voice_end(gw, connection, client, ask=message.get("ask") is True)
    elif "chunk" in message:
        await voice_chunk(gw, connection, client, message)
    else:
        await transcribe(gw, connection, message)


@handles("voice.wake.stop", principal=OWNER)
async def on_wake_stop(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """A page's microphone pressed while the wake word's service records: that recording
    ends now and asks its question, as its quiet would have. The service learns nothing
    until its own end, which finds the transcript already waiting on its socket."""
    for other in list(gw._clients):
        utt = other.voice
        if utt is not None and utt.wake is not None:
            other.voice_cut = True
            await voice_end(gw, utt.wake, other, ask=True)


async def voice_toggle(gw, sender: _Client) -> None:
    """Ask the attached bodies to start or stop recording.

    This is how a key pressed with no window of this cockpit focused reaches the
    microphone: the compositor runs `pronis-surface --voice-toggle`, which
    connects, sends this, and leaves. Only a page can open a microphone, so
    the gateway can do nothing here but pass the press on.

    Not `emit`: nothing happened to the system, and a toggle in the session
    log would have a replay reach for the owner's microphone. The sender is
    skipped because it is the hotkey's own short-lived connection, which has
    no page and no microphone behind it.
    """
    toggle = gw.stamp(
        event(AG.CUSTOM, gw.translator.session_id, name="voice.toggle", value={})
    )
    for client in gw._clients:
        if client is not sender:
            client.offer(toggle)
    # The hotkey waits for this before hanging up: closing while the gateway was
    # still sending its greeting dropped the toggle unread (2026-11-13).
    sender.offer(gw.stamp(
        event(AG.CUSTOM, gw.translator.session_id, name="voice.toggle.relayed", value={})
    ))


async def voice_chunk(
    gw, connection: ServerConnection, client: _Client, message: dict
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
        await hush(gw)
        # A spoken question is a chat starting: the voice loads while the owner talks.
        prewarm(gw)
        utt = client.voice = _VoiceUtterance(int(message.get("rate") or voice.RATE))
        # The wake word's service has no box to write in: the owner's pages are its box.
        shown = client if message.get("wake") and gw.owner(client.principal) else None
        if shown is not None:
            utt.wake = connection
        _listening(gw, True)
        utt.live = await _take_live(gw)
        if utt.live is not None:
            utt.pump = asyncio.create_task(_pump_partials(gw, connection, utt.live, shown))
            utt.feeder = asyncio.create_task(_feed_live(utt.live, utt.chunks))
    if len(utt.pcm) + len(pcm) > voice.MAX_BYTES:
        utt.over_budget = True
        await _stop_voice(gw, client)
        await _send_voice(gw, connection, {
            "error": f"{len(utt.pcm) + len(pcm)} bytes of audio is more than this accepts",
        })
        return
    utt.pcm.extend(pcm)
    # Queued, never awaited here: waiting on a live process that reads slowly stopped this
    # socket being read, its pings went unanswered, and the wake word's service dropped the
    # question (2026-11-19). The queue holds no more than `pcm`, which the cap bounds.
    if utt.live is not None:
        utt.chunks.put_nowait(pcm)


async def _feed_live(live: voice.LiveTranscriber, chunks: asyncio.Queue) -> None:
    """The live process's stdin, written at whatever pace it reads; `None` ends it."""
    while (pcm := await chunks.get()) is not None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            await live.feed(pcm)


async def voice_end(
    gw, connection: ServerConnection, client: _Client, *, ask: bool = False
) -> None:
    """Stop the live process and answer with the transcript of the whole utterance.

    `ask` makes the transcript the live talk's next question as well: the wake word's
    service has no compose box to put it in. Nothing heard asks nothing.

    Which process answers is `PRONIS_VOICE_DOUBLE_SHOT` (`voice.py` says why).
    The batch engine is also the fallback whenever the streaming one never
    started or never reached its closing line, so a transcript still arrives
    when the stream has died rather than nothing at all.
    """
    double_shot = gw.config.voice_double_shot
    utt = await _stop_voice(gw, client, drain=not double_shot)
    if utt is None or utt.over_budget:
        return  # nothing recorded, or the cap already answered with an error
    streamed = utt.live.final if utt.live is not None else None
    boxed = await _box_text(gw, bytes(utt.pcm), utt.rate)
    if boxed is not None:
        value = {"text": boxed}
    elif not double_shot and streamed is not None:
        value = {"text": streamed}
    else:
        value = await _transcribe(gw, bytes(utt.pcm), utt.rate)
    await _send_voice(gw, connection, value)
    if ask and (text := str(value.get("text") or "").strip()):
        await ask_in_talk(gw, connection, client, text)


def _listening(gw, on: bool) -> None:
    """The orb's listening mode (avatar/state.js) while an utterance records, on every
    page: the wake word's service records with no page of its own to show it.

    Offered, not `emit`: a replayed `active: true` would leave the orb listening.
    """
    frame = gw.stamp(event(AG.CUSTOM, gw.translator.session_id, name="sense.listening",
                           value={"active": on}))
    for client in gw._clients:
        client.offer(frame)


async def transcribe(gw, connection: ServerConnection, message: dict) -> None:
    """Turn the dock's recording into text, and answer only the page that sent it.

    Deliberately not `emit`: a transcript is not something that happened to
    the system, it is a draft in one person's input box. Broadcasting it
    would put the owner's half-formed sentence on every connected client
    and into the session log, before he has decided to say it.
    """
    try:
        pcm = base64.b64decode(message.get("audio") or "", validate=True)
    except (ValueError, binascii.Error) as exc:
        await _send_voice(gw, connection, {"error": str(exc)})
        return
    rate = int(message.get("rate") or voice.RATE)
    boxed = await _box_text(gw, pcm, rate)
    value = {"text": boxed} if boxed is not None else await _transcribe(gw, pcm, rate)
    await _send_voice(gw, connection, value)


async def _stop_voice(
    gw, client: _Client, *, drain: bool = False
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
    _listening(gw, False)
    if drain and utt.live is not None and utt.pump is not None:
        utt.chunks.put_nowait(None)
        # One budget for both: a process still behind on the queue is not answering either.
        with contextlib.suppress(TimeoutError, asyncio.CancelledError):
            async with asyncio.timeout(STREAM_DRAIN_S):
                if utt.feeder is not None:
                    await utt.feeder
                utt.live.close_stdin()
                await utt.pump
    if utt.feeder is not None:
        utt.feeder.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await utt.feeder
    if utt.live is not None:
        await utt.live.close()
    if utt.pump is not None:
        utt.pump.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await utt.pump
    _prewarm(gw)
    return utt


def _prewarm(gw) -> None:
    """Load the next streaming process now, so the next press does not wait on it.

    Nothing stops it at shutdown and nothing needs to: the process ends its
    own utterance at EOF on stdin, which is what closing the gateway's pipe
    gives it.
    """
    if gw.config.voice_prewarm and gw._spare is None:
        gw._spare = asyncio.create_task(_start_live(gw))


async def _start_live(gw) -> voice.LiveTranscriber | None:
    """A streaming process, or `None` — a missing one costs partials, not the turn."""
    try:
        return await voice.LiveTranscriber.start()
    except voice.VoiceError as exc:
        logger.warning("live transcriber unavailable, continuing without partials: %s", exc)
        return None


async def _take_live(gw) -> voice.LiveTranscriber | None:
    """The pre-warmed process if one is ready or loading, otherwise a new one."""
    spare, gw._spare = gw._spare, None
    return await spare if spare is not None else await _start_live(gw)


async def _pump_partials(
    gw, connection: ServerConnection, live: voice.LiveTranscriber, shown: _Client | None = None
) -> None:
    """Fan the live process's growing hypothesis to the one connection that started it.

    Same private, never-broadcast, never-logged path as `transcribe()` — a
    partial is even more of a half-formed sentence than a final one. The one
    exception is `shown`, the wake word's service: it has no page, so its
    partials go to the owner's pages as well, still never logged.
    """
    thread = gw.translator.session_id
    try:
        async for partial in live.partials():
            frame = gw.stamp(
                event(AG.CUSTOM, thread, name="voice.partial", value={"text": partial})
            )
            await connection.send(json.dumps(frame))
            if shown is not None:
                for peer in gw._clients:
                    if peer is not shown and gw.owner(peer.principal):
                        peer.offer(frame)
    except ConnectionClosed:
        pass


async def _box_text(gw, pcm: bytes, rate: int) -> str | None:
    """The owner's box's transcript when that switch is on, else `None`: also on any failure,
    so the caller does what it always did. Audio and text are never logged, only the reason."""
    if gw._stt != "box" or not pcm or rate != voice.RATE or len(pcm) > voice.MAX_BYTES:
        return None
    try:
        # An empty answer to audio that was sent is a box failure too, not silence.
        return await sources.box_transcribe(gw.config, voice.wav_bytes(pcm, rate)) or None
    except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as exc:
        logger.warning("box transcription failed, using the local one: %s", type(exc).__name__)
        return None


async def _transcribe(gw, pcm: bytes, rate: int) -> dict:
    try:
        return {"text": await voice.transcribe(pcm, rate)}
    except voice.VoiceError as exc:
        logger.warning("voice transcription failed: %s", exc)
        return {"error": str(exc)}


async def _send_voice(gw, connection: ServerConnection, value: dict) -> None:
    thread = gw.translator.session_id
    await connection.send(json.dumps(gw.stamp(
        event(AG.CUSTOM, thread, name="voice.transcript", value=value)
    )))


# A reply is written for the screen: the synthesizer would read its Markdown aloud.
_MARKUP = (
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),  # a link says its words, not its address
    (re.compile(r"(?m)^[ \t]*(?:[-*_]{3,}[ \t]*$|(?:#{1,6}|>|[-*+]|\d+[.)])[ \t]+)"), ""),
    (re.compile(r"[*`~|]+|(?<!\w)_+|_+(?!\w)"), ""),  # snake_case keeps its underscores
)


def spoken(text: str) -> str:
    """`text` without the Markdown a reply carries: emphasis, code ticks, headings, list
    markers, quotes, rules, table bars, and link addresses."""
    for pattern, replacement in _MARKUP:
        text = pattern.sub(replacement, text)
    return text


async def say(gw, text: str, *, asked: bool = False) -> asyncio.Future[bool] | None:
    """Queue one piece of a reply to be spoken, if this box speaks at all.

    Returns as soon as it is queued, never when it is heard — same
    contract as `voice.Speaker.say` — but with a future that resolves once
    voice reports this utterance finished (True if a barge-in cut it
    off), so a caller feeding a reply piece by piece can wait for one
    before sending the next. None if the box does not speak, the text is
    blank, or the synthesizer would not take it — never raises at the
    caller, because a synthesizer that will not start is a box that
    answers in text, which is what it did before it could talk, and not a
    failed turn.
    """
    text = spoken(text)
    # The speak switch is read per sentence, so turning it off quiets the rest of a reply;
    # `asked` (a Speak press) is said with it off, never on a box that does not speak.
    if not gw.config.speak or (gw._voice == "off" and not asked) or not text.strip():
        return None
    speaker = await _voice_out(gw)
    if speaker is None:
        return None
    waiter: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    gw._say_waiters.append(waiter)
    try:
        await speaker.say(text)
    except voice.VoiceError as exc:
        logger.warning("the synthesizer would not take the reply: %s", exc)
        gw._say_waiters.remove(waiter)
        await _drop_speaker(gw)
        return None
    return waiter


async def hush(gw) -> None:
    """Cut off whatever is being said, and stop the turn behind it from
    queuing its next sentence. Silent when nothing is being said.

    voice's own `stop` cuts the line playing and the ones already queued
    behind it (`run_speak`'s stop generation), but not a line sent after it:
    without the flag below, the turn would go on sending the rest of its
    sentences once the cut ones answer.
    """
    if gw._active_speech_hush is not None:
        gw._active_speech_hush.set()
    if gw._speaker is None:
        return
    try:
        await gw._speaker.stop()
    except voice.VoiceError as exc:
        logger.warning("the synthesizer would not stop: %s", exc)
        await _drop_speaker(gw)


def prewarm(gw) -> None:
    """Start loading the synthesizer now, when a chat starts, so the reply's first
    sentence does not wait seconds for Kokoro to load. `_voice_out` adopts the task."""
    if (not gw.config.speak or gw._voice == "off"
            or gw._speaker is not None or gw._speaker_task is not None):
        return
    gw._speaker_task = asyncio.create_task(voice.Speaker.start())
    # Read here so a start no reply awaits is not logged as never retrieved; `_voice_out` still sees it.
    gw._speaker_task.add_done_callback(lambda task: task.cancelled() or task.exception())


async def _voice_out(gw) -> voice.Speaker | None:
    """The speaking process, started once and shared by every later reply."""
    if gw._speaker is not None:
        return gw._speaker
    if gw._speaker_task is None:
        gw._speaker_task = asyncio.create_task(voice.Speaker.start())
    try:
        speaker = await gw._speaker_task
    except voice.VoiceError as exc:
        logger.warning("this box cannot speak: %s", exc)
        gw._speaker_task = None
        return None
    # Several sentences can wait on one start; only the first starts the one reader of its output.
    if gw._speaker is None:
        gw._speaker = speaker
        gw._speaker_pump = asyncio.create_task(_pump_speaking(gw))
    return gw._speaker


async def _pump_speaking(gw) -> None:
    """Resolve each `say()` waiter, in the order voice reports them finished.

    `Speaker.finished()` yields once per queued utterance in queued order,
    and every `say()` appended its waiter to `_say_waiters` in that same
    order, so the leftmost one is always the one this event belongs to.
    """
    speaker = gw._speaker
    assert speaker is not None
    async for done in speaker.finished():
        if gw._say_waiters:
            waiter = gw._say_waiters.popleft()
            if not waiter.done():
                waiter.set_result(done)


async def _drop_speaker(gw) -> None:
    """Forget a synthesizer that has died, so the next reply starts a new one."""
    speaker, gw._speaker, gw._speaker_task = gw._speaker, None, None
    if gw._speaker_pump is not None:
        gw._speaker_pump.cancel()
        gw._speaker_pump = None
    while gw._say_waiters:
        waiter = gw._say_waiters.popleft()
        if not waiter.done():
            waiter.cancel()
    if speaker is not None:
        await speaker.close()


#: Seconds of silence, with every line sent already heard, before the box stops speaking.
QUIET_S = 2.0


async def _speak_turn(
    gw, sentences: asyncio.Queue[str | None], hushed: asyncio.Event, *, asked: bool = False
) -> None:
    """Feed one turn's sentences to the speaker, one ahead of the one being heard.

    voice synthesizes the sentence sent ahead while the current one still
    plays, so a reply runs on without a pause per sentence. Never more than
    one ahead: `hush()` setting `hushed` stops the turn sending a third, and
    voice's stop cuts the one playing and the one queued behind it, each
    answered "stopped". `voice.speaking` brackets each stretch of speech, not
    each utterance, or the orb would strobe between every sentence: it goes off
    only once all that was sent is heard and no line follows for QUIET_S, as
    when the model stops talking to call a tool.
    """
    prewarm(gw)
    started = False
    interrupted = False
    in_flight: deque[asyncio.Future[bool]] = deque()

    async def stopped(interrupted: bool) -> None:
        await gw.emit(
            gw.translator.speaking(False)
            + [event(AG.CUSTOM, gw.translator.session_id, name="voice.speaking",
                     value={"on": False, "interrupted": interrupted})]
        )

    while True:
        get = asyncio.ensure_future(sentences.get())
        # A tool call can hold the next line back for minutes: once everything sent is heard
        # and nothing new comes for QUIET_S, the box is not speaking until it has a line again.
        while started and not get.done():
            playing = [w for w in in_flight if not w.done()]
            await asyncio.wait([get, *playing], timeout=None if playing else QUIET_S,
                               return_when=asyncio.FIRST_COMPLETED)
            if playing or get.done():
                continue
            interrupted = any(not w.cancelled() and w.result() for w in in_flight)
            in_flight.clear()
            started = False
            await stopped(interrupted)
        sentence = await get
        if sentence is None or hushed.is_set():
            break
        waiter = await say(gw, sentence, asked=asked)
        if waiter is None:
            continue
        in_flight.append(waiter)
        if not started:
            started = True
            await gw.emit(
                gw.translator.speaking(True)
                + [event(AG.CUSTOM, gw.translator.session_id, name="voice.speaking",
                         value={"on": True, "listen": gw.config.open_mic})]
            )
        if len(in_flight) > 1 and await in_flight.popleft():
            interrupted = True
            hushed.set()
            break
    # What was sent still answers, heard or cut, before the turn stops speaking.
    for waiter in in_flight:
        if await waiter:
            interrupted = True
    if started:
        await stopped(interrupted)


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


class _VoiceUtterance:
    """One in-progress recording: the live process (if one could start) and the raw PCM for it.

    The PCM is kept only for the length of the utterance, in memory, to hand
    to the accurate one-shot `voice.transcribe()` at `end` — never written to
    disk here, never logged, same rule as the one-shot path.
    """

    __slots__ = ("live", "pcm", "rate", "pump", "over_budget", "chunks", "feeder", "wake")

    def __init__(self, rate: int) -> None:
        self.live: voice.LiveTranscriber | None = None
        self.pcm = bytearray()
        self.rate = rate
        self.pump: asyncio.Task | None = None
        self.over_budget = False
        self.chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.feeder: asyncio.Task | None = None
        # The wake word's service socket, which a page's microphone may end it for.
        self.wake: ServerConnection | None = None


# How long the streaming process gets to pad its tail and print its closing line
# once the recording stops. It is a fraction of a second of work; past this the
# process is not answering and the batch engine takes the utterance instead.
STREAM_DRAIN_S = 5.0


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

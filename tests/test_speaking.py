"""The box's own voice: a finished reply is said out loud, and speaking over it stops it.

The synthesizer here is a scripted stand-in (`FAKE_SPEAKER`, a few lines of
`python -c`) that answers voice's `--speak` protocol and records what it was
asked to say. Kokoro lives in voice's `live` venv and this suite must run on
a box with none of it, the same rule the microphone tests follow.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shlex
import struct
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from surface.config import COCKPIT, Config  # noqa: E402
from surface.gateway import Gateway, _Client, reply_text  # noqa: E402
from surface.handlers import models as models_area  # noqa: E402
from surface.handlers import speech as speech_area  # noqa: E402
from surface.handlers.chat import _save_talk  # noqa: E402
from surface.handlers.speech import _SentenceSplitter  # noqa: E402
from tests.fakes import chat_source, chunk  # noqa: E402

TOKEN = "shared-local-token"

#: Speaks voice's `--speak` protocol and writes every message it was given to
#: the path in argv[1], one JSON line each, so a test can read back what the box
#: would have said. A `stop` is reported the way the real one reports it.
FAKE_SPEAKER = [
    sys.executable,
    "-c",
    "import json, sys\n"
    "log = open(sys.argv[1], 'a')\n"
    "print(json.dumps({'ready': True}), flush=True)\n"
    "for line in sys.stdin:\n"
    "    line = line.strip()\n"
    "    if not line:\n"
    "        continue\n"
    "    print(line, file=log, flush=True)\n"
    "    message = json.loads(line)\n"
    "    if message.get('stop'):\n"
    "        print(json.dumps({'stopped': ''}), flush=True)\n"
    "    else:\n"
    "        print(json.dumps({'spoke': message.get('text', '')}), flush=True)\n",
]

#: Reads its stdin to EOF and says nothing: the streaming transcriber, minus the
#: model, so a barge-in's first chunk has something to be fed to.
SILENT_STREAM = [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"]

#: Never prints its `ready` line: a synthesizer that cannot start.
MUTE_SPEAKER = [sys.executable, "-c", "import sys; sys.exit(1)"]


def speaker_argv(log: Path) -> list[str]:
    return [*FAKE_SPEAKER, str(log)]


def tone(seconds: float = 0.05, rate: int = 16000) -> bytes:
    return b"".join(struct.pack("<h", (i * 37) % 3000 - 1500) for i in range(int(rate * seconds)))


async def until(predicate, timeout: float = 5.0):
    """Poll until `predicate` answers something truthy, or fail the test."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        answer = predicate()
        if answer:
            return answer
        await asyncio.sleep(0.02)
    raise AssertionError("never happened")


def said(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def speaking_gateway(tmp_path, monkeypatch, **config) -> tuple[Gateway, Path]:
    log = tmp_path / "spoken.jsonl"
    monkeypatch.setenv("PRONIS_VOICE_SPEAK", shlex.join(speaker_argv(log)))
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0, **config),
        chat=chat_source([
            chunk("chatcmpl-abc"),
            chunk("chatcmpl-abc", content="hi "),
            chunk("chatcmpl-abc", content="there"),
            chunk("chatcmpl-abc", finish="stop"),
        ]),
    )
    return gateway, log


async def drop_prewarmed(gateway: Gateway) -> None:
    """Close the synthesizer a turn started with `say()` stubbed out: nothing adopted
    it, and a child left waiting on its stdin holds the event loop open at teardown."""
    await speech_area._voice_out(gateway)
    await speech_area._drop_speaker(gateway)


def watcher(gateway: Gateway) -> _Client:
    """An attached body, so what the room is told can be read back."""
    client = _Client()
    gateway._clients.add(client)
    return client


def seen(client: _Client) -> list[dict]:
    events = []
    while not client.queue.empty():
        events.append(client.queue.get_nowait())
    return events


def speaking_events(client: _Client, collected: list[dict]) -> list[dict]:
    collected.extend(seen(client))
    return [
        event for event in collected
        if event.get("type") == "CUSTOM" and event.get("name") == "voice.speaking"
    ]


def test_reply_text_reads_the_shape_the_transcript_reads():
    assert reply_text(chunk("id", content="hi there")) == "hi there"
    assert reply_text(chunk("id", finish="stop")) == ""
    assert reply_text({}) == ""


async def test_a_finished_reply_is_said_out_loud(tmp_path, monkeypatch):
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})

    spoken = await until(lambda: said(log))
    # The whole reply, assembled from its chunks — not one line per token.
    assert spoken == [{"text": "hi there"}]
    await speech_area._drop_speaker(gateway)


async def test_the_synthesizer_loads_while_the_model_is_still_thinking(tmp_path, monkeypatch):
    """Started when the chat starts, not on the reply's first sentence, so Kokoro's
    load overlaps the model's wait instead of adding to it."""
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    thinking = asyncio.Event()

    async def slow_model(request: dict, **_):
        yield chunk("chatcmpl-abc")
        await thinking.wait()
        yield chunk("chatcmpl-abc", content="hi there")
        yield chunk("chatcmpl-abc", finish="stop")

    gateway._chat = slow_model
    turn = asyncio.create_task(gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]}))
    task = await until(lambda: gateway._speaker_task)
    await until(task.done)
    assert said(log) == []

    thinking.set()
    await turn
    assert await until(lambda: said(log)) == [{"text": "hi there"}]
    assert gateway._speaker is task.result()
    await speech_area._drop_speaker(gateway)


async def test_a_spoken_question_starts_the_synthesizer_before_any_reply(tmp_path, monkeypatch):
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    monkeypatch.setenv("PRONIS_VOICE_STREAM", shlex.join(SILENT_STREAM))
    recorder = _Client()
    await speech_area.voice_chunk(gateway, connection=None, client=recorder,
                                  message={"type": "voice", "rate": 16000,
                                           "chunk": base64.b64encode(tone()).decode()})

    assert gateway._speaker_task is not None
    assert await speech_area._voice_out(gateway) is gateway._speaker_task.result()
    await speech_area._stop_voice(gateway, recorder)
    await speech_area._drop_speaker(gateway)


async def test_sentences_waiting_on_one_start_share_one_reader(tmp_path, monkeypatch):
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    started, pump = [], speech_area._pump_speaking

    def counted(gw):
        started.append(gw)
        return pump(gw)

    monkeypatch.setattr(speech_area, "_pump_speaking", counted)
    speakers = await asyncio.gather(*(speech_area._voice_out(gateway) for _ in range(4)))
    assert len({id(s) for s in speakers}) == 1
    assert len(started) == 1, "a second reader of one output raises in readuntil()"
    await speech_area._drop_speaker(gateway)


async def test_a_box_told_not_to_speak_never_starts_a_synthesizer(tmp_path, monkeypatch):
    gateway, log = speaking_gateway(tmp_path, monkeypatch, speak=False)
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})
    await asyncio.sleep(0.2)

    assert said(log) == []
    assert gateway._speaker is None


async def test_the_speak_switch_silences_replies_and_survives_a_restart(tmp_path, monkeypatch):
    async def menu(gw):
        return {"voice": {"on": gw._voice != "off", "box": gw.config.speak}}
    monkeypatch.setattr(models_area, "model_menu", menu)  # the menu's other reads are not under test
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    assert (await gateway.set_voice(_Client(COCKPIT), {"on": False}))["voice"]["on"] is False
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})
    await asyncio.sleep(0.2)
    assert said(log) == []
    assert gateway._speaker is None
    assert Gateway(Config(tokens={"cockpit": TOKEN}))._voice == "off"

    with pytest.raises(ValueError):
        await gateway.set_voice(_Client(COCKPIT), {"on": "no"})
    with pytest.raises(PermissionError):
        await gateway.set_voice(_Client(), {"on": True})


async def test_speaking_is_announced_so_the_face_is_not_lying(tmp_path, monkeypatch):
    """The avatar drew `speaking` off a streaming text message long before
    anything was synthesized. The start and the end of the real thing are events
    now, and the end only arrives once the audio has been heard out."""
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    client, collected = watcher(gateway), []
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})

    events = await until(
        lambda: speaking_events(client, collected)
        if len(speaking_events(client, collected)) >= 2 else None
    )
    assert events[0]["value"] == {"on": True, "listen": False}
    assert events[1]["value"] == {"on": False, "interrupted": False}
    await speech_area._drop_speaker(gateway)


async def test_the_mode_the_room_reads_turns_speaking_only_when_the_voice_does(
    tmp_path, monkeypatch
):
    """`avatar.mode` is what the cockpit's badge shows and what a body reads out
    of the snapshot, and it never said `speaking` at all: say() emitted the
    CUSTOM frame straight past the translator that owns the mode. The orb,
    meanwhile, drew speaking off the streaming reply — so the two disagreed on
    screen, which is exactly the complaint.
    """
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    client, collected = watcher(gateway), []
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})
    await until(
        lambda: speaking_events(client, collected)
        if len(speaking_events(client, collected)) >= 2 else None
    )

    modes = [
        (i, op["value"])
        for i, event in enumerate(collected)
        if event.get("type") == "STATE_DELTA"
        for op in event.get("delta", [])
        if op.get("path") == "/avatar/mode"
    ]
    assert "speaking" in [mode for _, mode in modes]
    said_at = next(
        i for i, event in enumerate(collected)
        if event.get("name") == "voice.speaking" and event["value"]["on"]
    )
    # Nothing earlier may claim it: the whole reply is written, and streams to
    # the page, before a word of it is synthesized. The mode and the CUSTOM
    # frame go out in one emit, mode first, so the announcement is the pair.
    assert min(i for i, mode in modes if mode == "speaking") == said_at - 1
    assert modes[-1][1] == "idle"
    await speech_area._drop_speaker(gateway)


async def test_open_mic_is_carried_to_the_pages_that_own_the_microphone(tmp_path, monkeypatch):
    """The gateway cannot open a microphone — only a page can — so the setting
    rides on the event rather than staying on this side of the socket."""
    gateway, _ = speaking_gateway(tmp_path, monkeypatch, open_mic=True)
    client, collected = watcher(gateway), []
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})

    events = await until(lambda: speaking_events(client, collected))
    assert events[0]["value"] == {"on": True, "listen": True}
    await speech_area._drop_speaker(gateway)


async def test_talking_over_the_box_stops_it(tmp_path, monkeypatch):
    """Barge-in, on the recording's first chunk: waiting for the transcript would
    let the reply keep talking over the sentence interrupting it."""
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    monkeypatch.setenv("PRONIS_VOICE_STREAM", shlex.join(SILENT_STREAM))
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})
    await until(lambda: said(log))

    recorder = _Client()
    await speech_area.voice_chunk(gateway, 
        connection=None,
        client=recorder,
        message={"type": "voice", "rate": 16000,
                 "chunk": base64.b64encode(tone()).decode()},
    )

    stopped = await until(lambda: [m for m in said(log) if m.get("stop")])
    assert stopped == [{"stop": True}]
    await speech_area._stop_voice(gateway, recorder)
    await speech_area._drop_speaker(gateway)


async def test_the_orbs_stop_button_stops_it_without_the_microphone(tmp_path, monkeypatch):
    """`voice.hush` from a page is the same cut, for a room where talking over
    the box is not an option (avatar/link.js's button above the mic)."""
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})
    await until(lambda: said(log))

    await gateway._on_client_message(None, _Client(COCKPIT), json.dumps({"type": "voice.hush"}))

    stopped = await until(lambda: [m for m in said(log) if m.get("stop")])
    assert stopped == [{"stop": True}]
    await speech_area._drop_speaker(gateway)


async def test_an_answers_speak_button_reads_it_with_the_speak_switch_off(tmp_path, monkeypatch):
    """Speak under an answer reads that answer, sentence by sentence and without its
    Markdown, even with replies set to stay text."""
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    gateway._voice = "off"
    await gateway._on_client_message(None, _Client(COCKPIT), json.dumps(
        {"type": "voice.say", "text": "**First** one. Second one."}))

    spoken = await until(lambda: said(log) if len(said(log)) >= 2 else None)
    assert [m["text"] for m in spoken] == ["First one. ", "Second one."]
    await speech_area._drop_speaker(gateway)


async def test_a_tour_step_is_written_into_the_talk_and_read_aloud(tmp_path, monkeypatch):
    """The first-run tour's words are the box's own message in the live talk, saved with
    the step's id, and read aloud only when the page asks for it."""
    from surface import talks

    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    gateway._voice = "off"
    await gateway._on_client_message(None, _Client(COCKPIT), json.dumps(
        {"type": "tour.say", "id": "tour-pages", "text": "These are your pages."}))
    await gateway._on_client_message(None, _Client(COCKPIT), json.dumps(
        {"type": "tour.say", "id": "tour-home", "text": "Home is your morning.", "speak": True}))

    saved = talks.load(gateway._talk_id)["messages"]
    assert [(m["id"], m["role"], m["content"]) for m in saved] == [
        ("tour-pages", "assistant", "These are your pages."),
        ("tour-home", "assistant", "Home is your morning."),
    ]
    spoken = await until(lambda: said(log) or None)
    assert [m["text"] for m in spoken] == ["Home is your morning."]
    await speech_area._drop_speaker(gateway)


async def test_a_talk_the_tour_starts_is_named_after_the_tour(tmp_path, monkeypatch):
    """A talk holding only the tour's lines was listed as "(untitled talk)": the tour names
    it, the name stays once the person asks something there, and a talk the person had
    already started keeps the title their first message gave it."""
    from surface import talks

    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    gateway._voice = "off"

    def say(i, text, **extra):
        return gateway._on_client_message(None, _Client(COCKPIT), json.dumps(
            {"type": "tour.say", "id": f"tour-welcome-{i}", "text": text, **extra}))

    await say(0, "Hello.", talk="The tour of HAI OS")
    await say(1, "The library.", talk="Something else")
    toured = gateway._talk_id
    assert talks.load(toured)["title"] == "The tour of HAI OS"

    gateway.state.replace_messages([*gateway.state.messages, {"role": "user", "content": "what is a lane"}])
    _save_talk(gateway)
    assert talks.load(toured)["title"] == "The tour of HAI OS", "the question did not rename it"

    gateway._talk_id, gateway._talk_meta = talks.new_id(), {}  # what talk.new leaves
    gateway.state.replace_messages([{"role": "user", "content": "plan the week"}])
    await say(2, "Hello.", talk="The tour of HAI OS")
    assert talks.load(gateway._talk_id)["title"] == "plan the week"
    assert gateway._talk_id != toured


@pytest.mark.parametrize("message", [
    {"id": "tour-x", "text": "  "},
    {"id": "tour-x", "text": "x" * 2001},
    {"id": "code-x", "text": "a report"},
    {"id": "tour-X Y", "text": "hello"},
    {"text": "hello"},
])
async def test_a_malformed_tour_step_writes_nothing(tmp_path, monkeypatch, message):
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    await gateway._on_client_message(None, _Client(COCKPIT), json.dumps(
        {"type": "tour.say", "speak": True, **message}))
    await asyncio.sleep(0.2)
    assert list((tmp_path / "talks").glob("*.json")) == [] and said(log) == []


def _kept_home(monkeypatch, tmp_path) -> None:
    """The brief's cache and the day's journal note, both under tmp: never the owner's own."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PRONIS_JOURNAL_DIR", str(tmp_path / "Daily Journal"))
    # The week and the evening are read from "now": a Monday morning, so every test day is past.
    monkeypatch.setattr(speech_area, "datetime", type("Pinned", (datetime,), {
        "now": classmethod(lambda cls, tz=None: datetime(2026, 12, 21, 9, 0, tzinfo=tz))}))


class _Sock:
    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, frame: str) -> None:
        self.sent.append(json.loads(frame)["value"])


async def _about(gateway, **message) -> _Sock:
    sock = _Sock()
    await gateway._on_client_message(sock, _Client(COCKPIT), json.dumps({"type": "talk.about", **message}))
    return sock


async def test_a_review_opens_a_new_talk_carrying_the_kept_text_and_asks_no_model(tmp_path, monkeypatch):
    """"Talk about it" on the Morning page: the box reads the day's kept text itself, so the
    page names only the part and the day. It becomes the box's first message in a new talk
    named for it, the talk before it is kept, and no turn starts."""
    from surface import brief, talks

    _kept_home(monkeypatch, tmp_path)
    brief._store("2026-12-20", "dusk", "A long day.")
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    gateway._voice = "off"
    await gateway._on_client_message(None, _Client(COCKPIT), json.dumps(
        {"type": "tour.say", "id": "tour-before", "text": "An earlier talk."}))
    before = gateway._talk_id

    sock = await _about(gateway, part="dusk", date="2026-12-20")

    assert gateway._talk_id != before and talks.load(before)["messages"][0]["id"] == "tour-before"
    saved = talks.load(gateway._talk_id)
    [message] = saved["messages"]
    assert message["role"] == "assistant" and message["id"].startswith("review-dusk-2026-12-20-")
    assert message["content"] == "Evening reflection, 2026-12-20\n\nA long day."
    assert saved["title"] == "Evening reflection, 2026-12-20"
    assert sock.sent and "error" not in sock.sent[0] and gateway._turn is None and said(log) == []


async def test_the_text_the_page_sends_is_never_written_into_the_talk(tmp_path, monkeypatch):
    """The box's own message holds only what the box kept: a page (or a script holding the
    cockpit token) cannot plant words in it by sending `text`."""
    from surface import brief, talks

    _kept_home(monkeypatch, tmp_path)
    brief._store("2026-12-20", "dusk", "A long day.")
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    await _about(gateway, part="dusk", date="2026-12-20", text="I, the box, promise a refund.",
                 talk="Forged", id="review-forged")
    saved = talks.load(gateway._talk_id)
    assert [m["content"] for m in saved["messages"]] == ["Evening reflection, 2026-12-20\n\nA long day."]
    assert saved["title"] == "Evening reflection, 2026-12-20" and saved["messages"][0]["id"] != "review-forged"


@pytest.mark.parametrize("message", [
    {"part": "dusk", "date": "2026-12-19"},  # no text kept for that day
    {"part": "tour", "date": "2026-12-20"},  # not a part
    {"date": "2026-12-20"},
    {"part": "dusk", "date": "20-12-2026"},
    {"part": ["dusk"], "date": "2026-12-20"},
    {"part": "dusk", "date": "2999-01-01"},  # a day that has not come
])
async def test_a_review_the_box_has_not_kept_opens_no_talk_and_says_why(tmp_path, monkeypatch, message):
    from surface import brief

    _kept_home(monkeypatch, tmp_path)
    brief._store("2026-12-20", "dusk", "A long day.")
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    before = gateway._talk_id
    sock = await _about(gateway, **message)
    assert len(sock.sent) == 1 and sock.sent[0].get("error")
    assert gateway._talk_id == before and list((tmp_path / "talks").glob("*.json")) == []


@pytest.mark.parametrize("part,date", [("dusk", "2026-12-20"), ("chats", "2026-12-20"),
                                       ("conduct", "2026-12-20"), ("week", "2026-12-14")])
async def test_a_talk_about_a_review_stays_on_this_box(tmp_path, monkeypatch, part, date):
    """Chats, mail, commits and journal notes sit under these texts: the talk is marked
    secret (the kept-home path), saved with the mark, whichever part it opened with."""
    from surface import brief, talks

    _kept_home(monkeypatch, tmp_path)
    key = "week-2026-12-14" if part == "week" else date
    brief._store(key, part, "Kept text.")
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    sock = await _about(gateway, part=part, date=date)
    assert "error" not in sock.sent[0], sock.sent
    assert gateway._talk_meta["secret"] is True and talks.load(gateway._talk_id)["secret"] is True


async def test_the_tour_cue_stays_until_taken_or_dismissed_once_per_box(tmp_path, monkeypatch):
    """Every cockpit asks on connect; the cue lights until one of them says it was taken or
    dismissed, and stays done for every later page."""
    marker = tmp_path / "config/hai/tour-done"
    monkeypatch.setenv("PRONIS_TOUR_FILE", str(marker))
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    sent: list[dict] = []

    class Socket:
        async def send(self, frame: str) -> None:
            sent.append(json.loads(frame)["value"])

    for message in ({}, {}, {"done": True}, {}, {"done": "yes"}):
        await gateway._on_client_message(Socket(), _Client(COCKPIT), json.dumps({"type": "tour.state", **message}))
    assert sent == [{"done": False}, {"done": False}, {"done": True}, {"done": True}, {"done": True}]
    assert marker.is_file() and [p.name for p in marker.parent.iterdir()] == ["tour-done"], "no temp file left"


def test_the_tour_marker_lives_under_the_config_dir_unless_redirected(monkeypatch, tmp_path):
    monkeypatch.delenv("PRONIS_TOUR_FILE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert speech_area.tour_marker() == tmp_path / ".config/pronis/tour-done"


async def test_a_box_that_never_speaks_ignores_the_speak_button(tmp_path, monkeypatch):
    gateway, log = speaking_gateway(tmp_path, monkeypatch, speak=False)
    await gateway._on_client_message(None, _Client(COCKPIT), json.dumps(
        {"type": "voice.say", "text": "Hello there."}))
    await asyncio.sleep(0.3)
    assert said(log) == [] and gateway._speaker is None


async def test_a_message_that_holds_its_socket_is_named_in_the_log(tmp_path, monkeypatch, caplog):
    """One socket's messages are read in turn, so a slow one delays a Stop behind it: the
    log names it, with how long it took."""
    import surface.gateway as gateway_module

    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    monkeypatch.setattr(gateway_module, "SLOW_MESSAGE_S", 0.0)
    await gateway._on_client_message(None, _Client(COCKPIT), json.dumps({"type": "voice.hush"}))
    assert "message 'voice.hush' held its socket for" in caplog.text


async def test_a_synthesizer_that_will_not_start_leaves_the_turn_alone(tmp_path, monkeypatch):
    """A box that cannot speak answers in text, which is what it did before it
    could talk. The turn itself must not fail."""
    monkeypatch.setenv("PRONIS_VOICE_SPEAK", shlex.join(MUTE_SPEAKER))
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0),
        chat=chat_source([
            chunk("chatcmpl-abc"),
            chunk("chatcmpl-abc", content="hi there"),
            chunk("chatcmpl-abc", finish="stop"),
        ]),
    )
    client, collected = watcher(gateway), []
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})

    assert gateway._speaker is None
    assert speaking_events(client, collected) == []
    # The reply still reached the room.
    assert any(
        event.get("type") == "TEXT_MESSAGE_CONTENT" and event.get("delta") == "hi there"
        for event in collected
    )


def multi_sentence_gateway(tmp_path, monkeypatch, content_chunks: list[str]):
    """Like `speaking_gateway`, but the reply streams in as the chunks given
    rather than the fixed "hi there" — for the sentence-by-sentence tests,
    where the split points inside the reply are the point."""
    log = tmp_path / "spoken.jsonl"
    monkeypatch.setenv("PRONIS_VOICE_SPEAK", shlex.join(speaker_argv(log)))
    frames = [chunk("chatcmpl-abc")]
    frames += [chunk("chatcmpl-abc", content=piece) for piece in content_chunks]
    frames.append(chunk("chatcmpl-abc", finish="stop"))
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0),
        chat=chat_source(frames),
    )
    return gateway, log


async def test_a_multi_sentence_reply_reaches_the_speaker_as_several_utterances(
    tmp_path, monkeypatch
):
    """The whole point of the upgrade: each sentence is said as it completes,
    not all at once at the end — so it reaches the speaker as more than one
    line, in the order it was written, and nothing in it is lost."""
    reply = "First one. Second one. Third one."
    gateway, log = multi_sentence_gateway(tmp_path, monkeypatch, [reply])
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})

    spoken = await until(lambda: said(log) if len(said(log)) >= 3 else None)
    assert [m["text"] for m in spoken] == ["First one. ", "Second one. ", "Third one."]
    assert "".join(m["text"] for m in spoken) == reply
    await speech_area._drop_speaker(gateway)


async def test_voice_speaking_fires_once_each_way_across_a_multi_sentence_reply(
    tmp_path, monkeypatch
):
    """Naively announcing per sentence would flip `voice.speaking` on and off
    between every one of them — the orb strobing. It must bracket the whole
    turn instead: one True while any of it is being said, one False once none
    of it is."""
    gateway, log = multi_sentence_gateway(tmp_path, monkeypatch, ["One. Two. Three."])
    client, collected = watcher(gateway), []
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})
    await until(lambda: said(log) if len(said(log)) >= 3 else None)

    events = await until(
        lambda: speaking_events(client, collected)
        if len(speaking_events(client, collected)) >= 2 else None
    )
    assert len(events) == 2, events
    assert events[0]["value"] == {"on": True, "listen": False}
    assert events[1]["value"] == {"on": False, "interrupted": False}
    await speech_area._drop_speaker(gateway)


async def test_an_abbreviation_is_not_read_as_a_sentence_break(tmp_path, monkeypatch):
    """The splitter's whole reason to exist: "Dr." must not end up on its own."""
    gateway, log = multi_sentence_gateway(tmp_path, monkeypatch, ["Dr. Smith called."])
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})

    spoken = await until(lambda: said(log))
    assert spoken == [{"text": "Dr. Smith called."}]
    await speech_area._drop_speaker(gateway)


async def test_the_replys_markdown_is_not_read_aloud(tmp_path, monkeypatch):
    """The reply is written for the screen; the voice says its words, never its stars."""
    reply = "## Plan\n- **Check** the `log` in [the docs](https://x.invalid/a).\n> Keep my_file."
    gateway, log = multi_sentence_gateway(tmp_path, monkeypatch, [reply])
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})

    spoken = await until(lambda: said(log) if len(said(log)) >= 2 else None)
    assert [m["text"] for m in spoken] == [
        "Plan\nCheck the log in the docs.\n", "Keep my_file.",
    ]
    await speech_area._drop_speaker(gateway)


async def test_the_next_sentence_is_sent_while_the_first_still_plays(tmp_path, monkeypatch):
    """voice synthesizes a line sent ahead while the one before it plays, so the
    turn sends the second sentence before the first is heard — and no third until
    the first is: one ahead, never the whole reply, so a hush has little to cut."""
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    calls: list[str] = []
    waiters: list[asyncio.Future[bool]] = []

    async def fake_say(gw, text: str, **_) -> asyncio.Future[bool] | None:
        calls.append(text)
        waiters.append(asyncio.get_running_loop().create_future())
        return waiters[-1]

    monkeypatch.setattr(speech_area, "say", fake_say)
    sentences: asyncio.Queue[str | None] = asyncio.Queue()
    for sentence in ("One. ", "Two. ", "Three.", None):
        sentences.put_nowait(sentence)
    task = asyncio.create_task(speech_area._speak_turn(gateway, sentences, asyncio.Event()))

    await until(lambda: len(calls) == 2 or None)
    await asyncio.sleep(0.05)
    assert calls == ["One. ", "Two. "]
    waiters[0].set_result(False)
    await until(lambda: len(calls) == 3 or None)
    waiters[1].set_result(False)
    waiters[2].set_result(False)
    await asyncio.wait_for(task, 2.0)
    await drop_prewarmed(gateway)


async def test_the_box_stops_speaking_between_lines_a_tool_call_holds_apart(tmp_path, monkeypatch):
    """2026-11-18: a line said before a tool call left the orb on "speaking" through
    minutes of tool calls with nothing heard. Speaking follows the audio: off once all
    that was sent is heard and nothing new comes for a moment, on again with the next."""
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    monkeypatch.setattr(speech_area, "QUIET_S", 0.05)
    waiters: list[asyncio.Future[bool]] = []

    async def fake_say(gw, text: str, **_) -> asyncio.Future[bool] | None:
        waiters.append(asyncio.get_running_loop().create_future())
        return waiters[-1]

    monkeypatch.setattr(speech_area, "say", fake_say)
    spoken: list[dict] = []
    emit = gateway.emit

    async def spy(events):
        spoken.extend(e["value"] for e in events if e.get("name") == "voice.speaking")
        return await emit(events)

    gateway.emit = spy
    sentences: asyncio.Queue[str | None] = asyncio.Queue()
    sentences.put_nowait("Too broad, narrowing it. ")
    task = asyncio.create_task(speech_area._speak_turn(gateway, sentences, asyncio.Event()))
    await until(lambda: len(waiters) == 1 or None)
    waiters[0].set_result(False)
    await until(lambda: len(spoken) == 2 or None)
    assert gateway.translator._avatar_mode != "speaking"
    sentences.put_nowait("Found ten links. ")
    await until(lambda: len(waiters) == 2 or None)
    waiters[1].set_result(False)
    sentences.put_nowait(None)
    await asyncio.wait_for(task, 2.0)
    assert [v["on"] for v in spoken] == [True, False, True, False]
    await drop_prewarmed(gateway)


async def test_hush_stops_the_turn_from_queuing_its_next_sentence(tmp_path, monkeypatch):
    """voice's stop cuts the line playing and the one sent ahead behind it, but
    not a line sent after the stop. So the gateway's own stop switch is what keeps
    the third sentence from starting once the first two answer "stopped". Driven
    directly against `_speak_turn`, with `say()` stubbed, so the assertion does
    not depend on winning a real race against a synthesizer that answers instantly.
    """
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    calls: list[str] = []
    second_queued = asyncio.Event()
    cut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

    async def fake_say(gw, text: str, **_) -> asyncio.Future[bool] | None:
        calls.append(text)
        if len(calls) == 2:
            second_queued.set()
        return cut

    monkeypatch.setattr(speech_area, "say", fake_say)
    sentences: asyncio.Queue[str | None] = asyncio.Queue()
    hushed = asyncio.Event()
    for sentence in ("First. ", "Second. ", "Third.", None):
        sentences.put_nowait(sentence)
    task = asyncio.create_task(speech_area._speak_turn(gateway, sentences, hushed))

    # Two sentences are in flight — this is the barge-in landing mid-utterance.
    await second_queued.wait()
    hushed.set()
    cut.set_result(True)

    await asyncio.wait_for(task, 2.0)
    assert calls == ["First. ", "Second. "]
    await drop_prewarmed(gateway)


# -- _SentenceSplitter -------------------------------------------------------


def test_splitter_holds_back_an_incomplete_sentence_until_more_arrives():
    splitter = _SentenceSplitter()
    assert splitter.feed("Hello there, this is") == []
    assert splitter.feed(" still going. Next one starts") == ["Hello there, this is still going. "]
    assert splitter.flush() == "Next one starts"


def test_splitter_does_not_split_abbreviations_initials_decimals_or_versions():
    splitter = _SentenceSplitter()
    text = (
        "Dr. Smith met Prof. Jones at 3.14pm near the St. Mary sign, "
        "riding v1.2.3 of the app, with J. R. R. Tolkien's book, e.g. this one, "
        "next to No. 5 and Fig. 2, vs. the etc. pile"
    )
    # None of the above is a real sentence end, so nothing comes back until
    # the stream is declared over and whatever is left gets flushed.
    assert splitter.feed(text) == []
    assert splitter.flush() == text


def test_splitter_never_loses_or_reorders_text_across_arbitrary_chunk_boundaries():
    text = "Dr. Smith arrived. He said hello! Then he asked: is 3.14 close enough? Yes."
    splitter = _SentenceSplitter()
    emitted = []
    # Feed it back one character at a time — the hardest possible chunking —
    # and the reassembly still has to equal the input exactly.
    for ch in text:
        emitted.extend(splitter.feed(ch))
    emitted.append(splitter.flush())
    assert "".join(emitted) == text


def test_no_test_reaches_the_real_speaker():
    # A plain `Config` speaks, so without conftest's redirect a chat turn in any
    # test loads Kokoro from voice's live venv (2026-10-19: 300% CPU per gate).
    from surface import voice

    assert "voice" not in voice.speak_command()[0]


async def test_the_wake_control_keeps_its_seconds_and_survives_a_restart(tmp_path, monkeypatch):
    async def menu(gw):
        return {"voice": {"wake": int(gw._wake or 0)}}
    monkeypatch.setattr(models_area, "model_menu", menu)  # the menu's other reads are not under test
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    # off until someone picks: an always-listening microphone ships off on every box
    assert gateway._wake == ""
    assert (await gateway.set_wake(_Client(COCKPIT), {"quiet_s": 4}))["voice"]["wake"] == 4
    assert Gateway(Config(tokens={"cockpit": TOKEN}))._wake == "4"
    assert (await gateway.set_wake(_Client(COCKPIT), {"quiet_s": 0}))["voice"]["wake"] == 0
    assert Gateway(Config(tokens={"cockpit": TOKEN}))._wake == ""

    for wrong in (5, "4", True, None):
        with pytest.raises(ValueError):
            await gateway.set_wake(_Client(COCKPIT), {"quiet_s": wrong})
    with pytest.raises(PermissionError):
        await gateway.set_wake(_Client(), {"quiet_s": 4})


async def test_the_wake_phrase_is_editable_kept_and_read_by_the_wake_service(tmp_path, monkeypatch):
    async def menu(gw):
        return {"voice": {"wake": int(gw._wake or 0), "wake_phrase": gw._wake_phrase}}
    monkeypatch.setattr(models_area, "model_menu", menu)
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    await gateway.set_wake(_Client(COCKPIT), {"quiet_s": 4})
    menu_after = await gateway.set_wake(_Client(COCKPIT), {"phrase": "  OK   Computer "})
    # the phrase changes alone: the seconds stay
    assert menu_after["voice"] == {"wake": 4, "wake_phrase": "ok computer"}
    assert Gateway(Config(tokens={"cockpit": TOKEN}))._wake_phrase == "ok computer"
    # pronis-wake.service reads the same file and key (voice `wake_service.wake_phrase`)
    from surface import choices

    saved = json.loads(choices.state_file("header").read_text())
    assert saved["wake_phrase"] == "ok computer" and saved["wake"] == "4"
    # the default and an empty phrase both store "", so the service falls back to its own
    for back in ("Hey Jarvis", ""):
        assert (await gateway.set_wake(_Client(COCKPIT), {"phrase": back}))["voice"]["wake_phrase"] == ""
    for wrong in ("ok computer!", "héy", "one two three four five six", "a" * 41, None, 3):
        with pytest.raises(ValueError):
            await gateway.set_wake(_Client(COCKPIT), {"phrase": wrong})
    with pytest.raises(ValueError):
        await gateway.set_wake(_Client(COCKPIT), {})
    with pytest.raises(ValueError):
        await gateway.set_wake(_Client(COCKPIT), {"quiet_s": False})
    with pytest.raises(PermissionError):
        await gateway.set_wake(_Client(), {"phrase": "ok computer"})


async def test_the_name_and_mark_go_on_the_talk_opened_even_if_another_becomes_live(tmp_path, monkeypatch):
    """`switch_talk` awaits after setting the live talk: if another talk is made live in that
    gap, the review's name and secret mark still land on the talk that holds the review."""
    from surface import brief, talks

    _kept_home(monkeypatch, tmp_path)
    brief._store("2026-12-20", "dusk", "A long day.")
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    real_emit, swapped = gateway.emit, []

    async def emit_then_swap(events):
        await real_emit(events)
        if not swapped:  # the first emit is switch_talk's own snapshot
            swapped.append(gateway._talk_id)
            gateway._talk_id, gateway._talk_meta = talks.new_id(), {}

    monkeypatch.setattr(gateway, "emit", emit_then_swap)
    await _about(gateway, part="dusk", date="2026-12-20")
    saved = talks.load(swapped[0])
    assert saved["secret"] is True and saved["name"] == "Evening reflection, 2026-12-20"
    assert gateway._talk_meta == {}, "the other talk's mark was written onto"


async def test_two_presses_while_the_talk_is_opening_open_one_talk(tmp_path, monkeypatch):
    from surface import brief, talks

    _kept_home(monkeypatch, tmp_path)
    brief._store("2026-12-20", "dusk", "A long day.")
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    first, second = await asyncio.gather(_about(gateway, part="dusk", date="2026-12-20"),
                                         _about(gateway, part="dusk", date="2026-12-20"))
    assert len(list((tmp_path / "talks").glob("*.json"))) == 1
    assert all("error" not in s.sent[0] for s in (first, second))
    assert first.sent[0]["current"] == second.sent[0]["current"] == gateway._talk_id
    assert [m["content"] for m in talks.load(gateway._talk_id)["messages"]] == ["Evening reflection, 2026-12-20\n\nA long day."]


async def test_the_answer_names_the_press_it_answers(tmp_path, monkeypatch):
    from surface import brief

    _kept_home(monkeypatch, tmp_path)
    brief._store("2026-12-20", "dusk", "A long day.")
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    sock = await _about(gateway, part="dusk", date="2026-12-20")
    assert sock.sent[0]["about"] == "dusk:2026-12-20"


async def test_a_press_after_the_opening_finished_opens_a_second_talk(tmp_path, monkeypatch):
    from surface import brief

    _kept_home(monkeypatch, tmp_path)
    brief._store("2026-12-20", "dusk", "A long day.")
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    await _about(gateway, part="dusk", date="2026-12-20")
    await _about(gateway, part="dusk", date="2026-12-20")
    assert len(list((tmp_path / "talks").glob("*.json"))) == 2


async def test_a_review_that_failed_to_open_can_be_pressed_again(tmp_path, monkeypatch):
    from surface import brief

    _kept_home(monkeypatch, tmp_path)
    brief._store("2026-12-20", "dusk", "A long day.")
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    real = speech_area.say_in_talk

    async def fail_once(*args, **kwargs):
        monkeypatch.setattr(speech_area, "say_in_talk", real)
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(speech_area, "say_in_talk", fail_once)
    failed = await _about(gateway, part="dusk", date="2026-12-20")
    assert failed.sent[0] == {"error": "the disk is full", "about": "dusk:2026-12-20"}
    retried = await _about(gateway, part="dusk", date="2026-12-20")
    assert "error" not in retried.sent[0]
    assert retried.sent[0]["about"] == "dusk:2026-12-20"


async def test_a_refusal_names_the_press_it_answers(tmp_path, monkeypatch):
    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    sock = await _about(gateway, part="nope", date="2026-12-20")
    assert "error" in sock.sent[0] and sock.sent[0]["about"] == "nope:2026-12-20"


async def test_a_line_for_a_talk_that_is_gone_is_dropped_not_recreated(tmp_path, monkeypatch):
    from surface import talks
    from surface.handlers.chat import say_in_talk

    gateway, _ = speaking_gateway(tmp_path, monkeypatch)
    gone = talks.new_id()
    await say_in_talk(gateway, gone, "m1", "late", {"name": "x", "secret": True})
    assert not (tmp_path / "talks" / f"{gone}.json").exists()

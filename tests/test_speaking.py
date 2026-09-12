"""The box's own voice: a finished reply is said out loud, and speaking over it stops it.

The synthesizer here is a scripted stand-in (`FAKE_SPEAKER`, a few lines of
`python -c`) that answers hai-voice's `--speak` protocol and records what it was
asked to say. Kokoro lives in hai-voice's `live` venv and this suite must run on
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
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hai_surface.config import Config  # noqa: E402
from hai_surface.gateway import Gateway, _Client, reply_text  # noqa: E402
from tests.fakes import chat_source, chunk  # noqa: E402

TOKEN = "shared-local-token"

#: Speaks hai-voice's `--speak` protocol and writes every message it was given to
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
    monkeypatch.setenv("HAI_VOICE_SPEAK", shlex.join(speaker_argv(log)))
    gateway = Gateway(
        Config(tokens={"gateway": TOKEN}, host="127.0.0.1", port=0, **config),
        chat=chat_source([
            chunk("chatcmpl-abc"),
            chunk("chatcmpl-abc", content="hi "),
            chunk("chatcmpl-abc", content="there"),
            chunk("chatcmpl-abc", finish="stop"),
        ]),
    )
    return gateway, log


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
    await gateway._drop_speaker()


async def test_a_box_told_not_to_speak_never_starts_a_synthesizer(tmp_path, monkeypatch):
    gateway, log = speaking_gateway(tmp_path, monkeypatch, speak=False)
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})
    await asyncio.sleep(0.2)

    assert said(log) == []
    assert gateway._speaker is None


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
    await gateway._drop_speaker()


async def test_open_mic_is_carried_to_the_pages_that_own_the_microphone(tmp_path, monkeypatch):
    """The gateway cannot open a microphone — only a page can — so the setting
    rides on the event rather than staying on this side of the socket."""
    gateway, _ = speaking_gateway(tmp_path, monkeypatch, open_mic=True)
    client, collected = watcher(gateway), []
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})

    events = await until(lambda: speaking_events(client, collected))
    assert events[0]["value"] == {"on": True, "listen": True}
    await gateway._drop_speaker()


async def test_talking_over_the_box_stops_it(tmp_path, monkeypatch):
    """Barge-in, on the recording's first chunk: waiting for the transcript would
    let the reply keep talking over the sentence interrupting it."""
    gateway, log = speaking_gateway(tmp_path, monkeypatch)
    monkeypatch.setenv("HAI_VOICE_STREAM", shlex.join(SILENT_STREAM))
    await gateway.run_chat({"messages": [{"role": "user", "content": "hello"}]})
    await until(lambda: said(log))

    recorder = _Client()
    await gateway.voice_chunk(
        connection=None,
        client=recorder,
        message={"type": "voice", "rate": 16000,
                 "chunk": base64.b64encode(tone()).decode()},
    )

    stopped = await until(lambda: [m for m in said(log) if m.get("stop")])
    assert stopped == [{"stop": True}]
    await gateway._stop_voice(recorder)
    await gateway._drop_speaker()


async def test_a_synthesizer_that_will_not_start_leaves_the_turn_alone(tmp_path, monkeypatch):
    """A box that cannot speak answers in text, which is what it did before it
    could talk. The turn itself must not fail."""
    monkeypatch.setenv("HAI_VOICE_SPEAK", shlex.join(MUTE_SPEAKER))
    gateway = Gateway(
        Config(tokens={"gateway": TOKEN}, host="127.0.0.1", port=0),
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

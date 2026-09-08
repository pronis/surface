"""What the microphone path must keep true: it transcribes, and it keeps nothing.

The audio is the owner's voice and the transcript is a sentence he has not yet
decided to say. Both are handled here, so the tests that matter are the two
about what is *not* kept — the temp file, and the session log.

Every test drives a scripted transcriber (a two-line `python -c`), never
faster-whisper: the engines live in hai-voice's own `live` venv and this suite
must run on a box with none of it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import sys
import wave
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hai_surface import voice  # noqa: E402

# Prints a fixed transcript, so the pipe is what is under test and not a model.
SAYS_HELLO = [sys.executable, "-c", "import sys; print('hello from the microphone')"]
# Reports the WAV it was handed, which is how the format assertions are made.
DESCRIBES_WAV = [
    sys.executable, "-c",
    "import sys, wave;"
    "w = wave.open(sys.argv[1]);"
    "print(w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes())",
]
REFUSES = [
    sys.executable, "-c",
    "import sys; print('cannot decode that', file=sys.stderr); sys.exit(1)",
]


def tone(seconds: float = 0.2, rate: int = voice.RATE) -> bytes:
    """16-bit mono PCM. Any samples will do — nothing here listens to them."""
    return b"".join(struct.pack("<h", (i * 37) % 3000 - 1500) for i in range(int(rate * seconds)))


async def test_an_utterance_comes_back_as_text():
    assert await voice.transcribe(tone(), voice.RATE, SAYS_HELLO) == "hello from the microphone"


async def test_the_transcriber_is_handed_the_format_it_documents():
    """16 kHz mono 16-bit, because hai-voice's CLI refuses anything else."""
    out = await voice.transcribe(tone(0.5), voice.RATE, DESCRIBES_WAV)
    channels, width, rate, frames = out.split()
    assert (channels, width, rate) == ("1", "2", str(voice.RATE))
    assert int(frames) == int(voice.RATE * 0.5)


async def test_the_recording_is_deleted_even_when_the_transcriber_fails(tmp_path, monkeypatch):
    """The owner's voice does not stay on disk — not on the happy path, not on this one."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    with pytest.raises(voice.VoiceError, match="cannot decode that"):
        await voice.transcribe(tone(), voice.RATE, REFUSES)
    assert list(tmp_path.iterdir()) == [], "the recording outlived the call"

    await voice.transcribe(tone(), voice.RATE, SAYS_HELLO)
    assert list(tmp_path.iterdir()) == [], "the recording outlived a successful call"


async def test_audio_that_cannot_be_transcribed_is_refused_before_anything_is_spawned():
    with pytest.raises(voice.VoiceError, match="16000 Hz"):
        await voice.transcribe(tone(), 44100, SAYS_HELLO)
    with pytest.raises(voice.VoiceError, match="more than this accepts"):
        await voice.transcribe(b"\0" * (voice.MAX_BYTES + 2), voice.RATE, SAYS_HELLO)
    # Silence is not an error; it is a button pressed and released.
    assert await voice.transcribe(b"", voice.RATE, SAYS_HELLO) == ""


async def test_a_missing_transcriber_says_so_rather_than_hanging():
    with pytest.raises(voice.VoiceError, match="is hai-voice installed"):
        await voice.transcribe(tone(), voice.RATE, ["/nonexistent/python", "-m", "hai_voice"])


def test_the_default_command_keeps_the_venv_it_names(tmp_path, monkeypatch):
    """A venv's `bin/python` is a symlink; following it loses the venv's packages.

    Resolving that link was a real bug here — it produced the base interpreter,
    which imports none of what the transcriber needs.
    """
    monkeypatch.delenv("HAI_VOICE_TRANSCRIBE", raising=False)
    venv = tmp_path / "hai-voice/.venv-live/bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(sys.executable)

    argv = voice.command(repo_root=tmp_path / "hai-surface")
    assert argv[0] == str(venv / "python"), "the venv's own interpreter was not the one called"
    assert argv[1:] == ["-m", "hai_voice", "--transcribe"]


def test_an_override_is_taken_whole(monkeypatch):
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", "/opt/stt/bin/listen --json")
    assert voice.command() == ["/opt/stt/bin/listen", "--json"]


async def test_the_gateway_transcribes_without_recording_any_of_it(tmp_path, monkeypatch):
    """End to end over the real socket, and the log stays empty of both halves.

    A transcript is a draft in one person's input box: it goes back to the page
    that recorded it, and it is not broadcast, not applied to the shared state,
    and not written to the session log — where it would be replayable by anyone
    who can open the cockpit.
    """
    from websockets.asyncio.client import connect

    from hai_surface.config import Config
    from hai_surface.gateway import Gateway
    from hai_surface.sessionlog import SessionLog

    # A script file rather than `python -c`: the override is shlex-split, and a
    # quoted one-liner would be testing the quoting rather than the path.
    stub = tmp_path / "stt.py"
    stub.write_text("print('hello from the microphone')\n")
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {stub}")
    log = SessionLog(str(tmp_path / "sessions.db"))
    gateway = Gateway(
        Config(tokens={"gateway": "shared-local-token"}, host="127.0.0.1", port=0), log=log
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "shared-local-token"}) as ws:
            while json.loads(await ws.recv())["type"] != "STATE_SNAPSHOT":
                pass
            await ws.send(json.dumps({
                "type": "voice",
                "audio": base64.b64encode(tone()).decode(),
                "rate": voice.RATE,
            }))
            async with asyncio.timeout(30):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("name") == "voice.transcript":
                        break
            assert ev["value"]["text"] == "hello from the microphone"

    logged = [json.loads(row[0]) for row in log._conn.execute("SELECT payload FROM events")]
    assert not [e for e in logged if e.get("name") == "voice.transcript"], (
        "the transcript reached the session log"
    )
    assert not [e for e in logged if "audio" in json.dumps(e)], "audio reached the session log"


async def test_a_broken_recording_answers_with_an_error_rather_than_silence(tmp_path):
    """A refusal the page can print. A socket that says nothing looks like a dead button."""
    from websockets.asyncio.client import connect

    from hai_surface.config import Config
    from hai_surface.gateway import Gateway
    from hai_surface.sessionlog import SessionLog

    gateway = Gateway(
        Config(tokens={"gateway": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as ws:
            while json.loads(await ws.recv())["type"] != "STATE_SNAPSHOT":
                pass
            await ws.send(
                json.dumps({"type": "voice", "audio": "not base64 at all!", "rate": 16000})
            )
            async with asyncio.timeout(20):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("name") == "voice.transcript":
                        break
            assert ev["value"]["error"], f"a broken recording answered with {ev['value']}"


def test_the_wav_written_is_the_one_the_samples_describe(tmp_path):
    """`write_wav` is the only place a format is asserted; prove it round-trips."""
    pcm = tone(0.1)
    path = tmp_path / "clip.wav"
    voice.write_wav(path, pcm, voice.RATE)
    with wave.open(str(path)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, voice.RATE)
        assert w.readframes(w.getnframes()) == pcm
    assert Path(path).stat().st_size == len(pcm) + 44

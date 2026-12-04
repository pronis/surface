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

from pronis_surface import voice  # noqa: E402
from pronis_surface.handlers import speech as speech_area  # noqa: E402
from tests.fakes import assert_grandchild_killed, hangs_with_a_grandchild  # noqa: E402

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
    with pytest.raises(voice.VoiceError, match="tick Voice on the cockpit's setup card"):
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

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    # A script file rather than `python -c`: the override is shlex-split, and a
    # quoted one-liner would be testing the quoting rather than the path.
    stub = tmp_path / "stt.py"
    stub.write_text("print('hello from the microphone')\n")
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {stub}")
    log = SessionLog(str(tmp_path / "sessions.db"))
    gateway = Gateway(
        Config(tokens={"cockpit": "shared-local-token"}, host="127.0.0.1", port=0), log=log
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

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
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


# -- live streaming (partial transcripts) ------------------------------------
#
# Reads raw PCM16 off stdin like the real `--stream` contract and reports how
# much it has heard, so the pipe is what is under test and not a model. Its own
# `{"final": ...}` is the transcript by default and ignored under
# `HAI_VOICE_DOUBLE_SHOT`, so it is worded to tell the two apart.
STREAMS_PARTIALS = (
    "import sys, json\n"
    "print(json.dumps({'ready': True}), flush=True)\n"
    "total = 0\n"
    "while True:\n"
    "    chunk = sys.stdin.buffer.read(4096)\n"
    "    if not chunk:\n"
    "        break\n"
    "    total += len(chunk)\n"
    "    print(json.dumps({'partial': f'heard {total} bytes'}), flush=True)\n"
    "print(json.dumps({'final': 'the streamed transcript'}), flush=True)\n"
)
# Not a real path: `LiveTranscriber.start()` must fail the same way a missing
# `HAI_VOICE_TRANSCRIBE` does, without a model installed anywhere on this box.
NO_STREAMING_ENGINE = "/nonexistent/python -m hai_voice --stream"


def test_the_default_stream_command_keeps_the_venv_it_names(tmp_path, monkeypatch):
    """Same venv-symlink rule as `command()`, for the streaming sibling."""
    monkeypatch.delenv("HAI_VOICE_STREAM", raising=False)
    venv = tmp_path / "hai-voice/.venv-live/bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(sys.executable)

    argv = voice.stream_command(repo_root=tmp_path / "hai-surface")
    assert argv[0] == str(venv / "python"), "the venv's own interpreter was not the one called"
    assert argv[1:] == ["-m", "hai_voice", "--stream"]


def test_a_stream_override_is_taken_whole(monkeypatch):
    monkeypatch.setenv("HAI_VOICE_STREAM", "/opt/stt/bin/listen --json-stream")
    assert voice.stream_command() == ["/opt/stt/bin/listen", "--json-stream"]


async def test_partials_reach_only_the_connection_recording_and_the_final_still_arrives(
    tmp_path, monkeypatch
):
    """He watches his own words grow; a second tab sees none of it, then the accurate text.

    Double-shot on, which is the mode where the batch engine has the last word.
    """
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    stream = tmp_path / "stream.py"
    stream.write_text(STREAMS_PARTIALS)
    final = tmp_path / "final.py"
    final.write_text("print('the accurate transcript')\n")
    monkeypatch.setenv("HAI_VOICE_STREAM", f"{sys.executable} {stream}")
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {final}")

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0, voice_double_shot=True),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as speaker:
            async with connect(url, additional_headers={"x-hai-token": "t"}) as bystander:
                for ws in (speaker, bystander):
                    seen = set()
                    while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                        seen.add(json.loads(await ws.recv())["type"])

                await speaker.send(json.dumps({
                    "type": "voice", "rate": voice.RATE,
                    "chunk": base64.b64encode(tone(0.5)).decode(),
                }))
                async with asyncio.timeout(20):
                    while True:
                        ev = json.loads(await speaker.recv())
                        if ev.get("name") == "voice.partial":
                            break
                assert "heard" in ev["value"]["text"]

                await speaker.send(json.dumps({"type": "voice", "end": True}))
                async with asyncio.timeout(20):
                    while True:
                        ev = json.loads(await speaker.recv())
                        if ev.get("name") == "voice.transcript":
                            break
                assert ev["value"]["text"] == "the accurate transcript"

                # The bystander's socket carries nothing about the other tab's recording.
                with pytest.raises(TimeoutError):
                    async with asyncio.timeout(1):
                        while True:
                            ev = json.loads(await bystander.recv())
                            assert ev.get("name") not in ("voice.partial", "voice.transcript"), (
                                f"a connection that never asked got {ev}"
                            )


async def test_the_wake_words_partials_reach_the_owners_pages_and_no_one_elses(
    tmp_path, monkeypatch
):
    """The wake word's service has no box: its words grow in the owner's pages instead,
    while another token's socket still sees nothing of them."""
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    stream = tmp_path / "stream.py"
    stream.write_text(STREAMS_PARTIALS)
    monkeypatch.setenv("HAI_VOICE_STREAM", f"{sys.executable} {stream}")
    log = SessionLog(str(tmp_path / "s.db"))
    gateway = Gateway(
        Config(tokens={"cockpit": "t", "notes": "n"}, host="127.0.0.1", port=0), log=log
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with (
            connect(url, additional_headers={"x-hai-token": "t"}) as service,
            connect(url, additional_headers={"x-hai-token": "t"}) as page,
            connect(url, additional_headers={"x-hai-token": "n"}) as guest,
        ):
            for ws in (service, page, guest):
                seen = set()
                while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                    seen.add(json.loads(await ws.recv())["type"])
            await service.send(json.dumps(
                {"type": "voice", "rate": voice.RATE, "chunk": "", "wake": True}
            ))
            await service.send(json.dumps({
                "type": "voice", "rate": voice.RATE,
                "chunk": base64.b64encode(tone(0.5)).decode(),
            }))
            async with asyncio.timeout(20):
                while True:
                    ev = json.loads(await page.recv())
                    if ev.get("name") == "voice.partial":
                        break
            assert "heard" in ev["value"]["text"]
            await service.send(json.dumps({"type": "voice", "end": True}))

            with pytest.raises(TimeoutError):
                async with asyncio.timeout(1):
                    while True:
                        ev = json.loads(await guest.recv())
                        assert ev.get("name") != "voice.partial", f"a guest got {ev}"
    logged = [json.loads(row[0]) for row in log._conn.execute("SELECT payload FROM events")]
    assert not [e for e in logged if e.get("name") == "voice.partial"]


async def test_a_pages_mic_button_ends_the_wake_words_recording_instead_of_opening_another(
    tmp_path, monkeypatch
):
    """Pressing the lit microphone while "hey jarvis" records ends that recording at once
    (2026-12-02: it opened a second one and made it longer); the service's own frames and
    end that follow open nothing more and answer nothing twice."""
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    monkeypatch.setenv("HAI_VOICE_STREAM", NO_STREAMING_ENGINE)
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} -c pass")  # hears nothing
    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    chunk = base64.b64encode(tone(0.2)).decode()

    async def until(ws, name):
        async with asyncio.timeout(20):
            while True:
                ev = json.loads(await ws.recv())
                if ev.get("name") == name:
                    return ev

    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with (
            connect(url, additional_headers={"x-hai-token": "t"}) as service,
            connect(url, additional_headers={"x-hai-token": "t"}) as page,
        ):
            for ws in (service, page):
                seen = set()
                while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                    seen.add(json.loads(await ws.recv())["type"])
            await service.send(json.dumps(
                {"type": "voice", "rate": voice.RATE, "chunk": "", "wake": True}))
            await service.send(json.dumps({"type": "voice", "rate": voice.RATE, "chunk": chunk}))
            assert (await until(page, "sense.listening"))["value"] == {"active": True}

            await page.send(json.dumps({"type": "voice.wake.stop"}))
            assert (await until(page, "sense.listening"))["value"] == {"active": False}
            assert "value" in await until(service, "voice.transcript")

            # The service has not heard its quiet yet: it records on, then ends as usual.
            await service.send(json.dumps({"type": "voice", "rate": voice.RATE, "chunk": chunk}))
            await service.send(json.dumps({"type": "voice", "end": True, "ask": True}))
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(1):
                    while True:
                        ev = json.loads(await page.recv())
                        assert ev.get("name") != "sense.listening", f"a second recording: {ev}"
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.5):
                    while True:
                        ev = json.loads(await service.recv())
                        assert ev.get("name") != "voice.transcript", "answered twice"


async def test_an_oversized_streamed_utterance_is_refused(tmp_path, monkeypatch):
    """The cap applies to accumulated PCM the same way it does a one-shot upload."""
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    monkeypatch.setenv("HAI_VOICE_STREAM", NO_STREAMING_ENGINE)
    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as ws:
            seen = set()
            while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                seen.add(json.loads(await ws.recv())["type"])

            # One chunk this big would itself exceed the websocket frame limit;
            # several ordinary ones crossing the cap between them is the real shape.
            block = base64.b64encode(b"\0" * 700_000).decode()
            sent = 0
            while sent <= voice.MAX_BYTES:
                await ws.send(json.dumps({"type": "voice", "rate": voice.RATE, "chunk": block}))
                sent += 700_000
            async with asyncio.timeout(20):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("name") == "voice.transcript":
                        break
            assert "more than this accepts" in ev["value"]["error"]


async def test_a_missing_streaming_engine_still_yields_a_final_transcript(tmp_path, monkeypatch):
    """No `--stream` engine installed: partials never arrive, but the accurate final still does."""
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    stub = tmp_path / "stt.py"
    stub.write_text("print('hello from the microphone')\n")
    monkeypatch.setenv("HAI_VOICE_STREAM", NO_STREAMING_ENGINE)
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {stub}")

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as ws:
            seen = set()
            while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                seen.add(json.loads(await ws.recv())["type"])

            await ws.send(json.dumps({
                "type": "voice", "rate": voice.RATE,
                "chunk": base64.b64encode(tone(0.2)).decode(),
            }))
            await ws.send(json.dumps({"type": "voice", "end": True}))
            async with asyncio.timeout(20):
                while True:
                    ev = json.loads(await ws.recv())
                    assert ev.get("name") != "voice.partial", "a missing engine still produced one"
                    if ev.get("name") == "voice.transcript":
                        break
            assert ev["value"]["text"] == "hello from the microphone"


async def test_the_stream_has_the_last_word_when_double_shot_is_off(tmp_path, monkeypatch):
    """The default: no second decode, and the streaming process's own final is the transcript.

    The batch stub would answer with different words, so the assertion tells the
    two engines apart rather than merely seeing a transcript arrive.
    """
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    stream = tmp_path / "stream.py"
    stream.write_text(STREAMS_PARTIALS)
    batch = tmp_path / "batch.py"
    batch.write_text("print('the batch transcript')\n")
    monkeypatch.setenv("HAI_VOICE_STREAM", f"{sys.executable} {stream}")
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {batch}")

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    assert gateway.config.voice_double_shot is False, "the default under test moved"
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as ws:
            seen = set()
            while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                seen.add(json.loads(await ws.recv())["type"])

            await ws.send(json.dumps({
                "type": "voice", "rate": voice.RATE,
                "chunk": base64.b64encode(tone(0.2)).decode(),
            }))
            await ws.send(json.dumps({"type": "voice", "end": True}))
            async with asyncio.timeout(20):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("name") == "voice.transcript":
                        break
            assert ev["value"]["text"] == "the streamed transcript"


async def test_a_streaming_process_that_falls_behind_never_stops_the_socket(tmp_path, monkeypatch):
    """A live process that reads nothing (loading, or starved by a busy box) must not stop the
    gateway reading the recorder's socket: it stopped answering pings, and the wake word's
    service dropped a 50-second question on its keepalive timeout (2026-11-19). The batch
    engine answers instead."""
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    stalls = tmp_path / "stalls.py"
    stalls.write_text("import time; time.sleep(60)\n")
    batch = tmp_path / "batch.py"
    batch.write_text("print('the batch transcript')\n")
    monkeypatch.setenv("HAI_VOICE_STREAM", f"{sys.executable} {stalls}")
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {batch}")
    monkeypatch.setattr(speech_area, "STREAM_DRAIN_S", 0.5)

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as ws:
            seen = set()
            while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                seen.add(json.loads(await ws.recv())["type"])

            # 20 s of audio: far past what the pipe and the socket's queue hold unread.
            chunk = base64.b64encode(tone(0.5)).decode()
            for _ in range(40):
                await ws.send(json.dumps({"type": "voice", "rate": voice.RATE, "chunk": chunk}))
            pong = await ws.ping()
            await asyncio.wait_for(pong, 5)

            await ws.send(json.dumps({"type": "voice", "end": True}))
            async with asyncio.timeout(20):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("name") == "voice.transcript":
                        break
            assert ev["value"]["text"] == "the batch transcript"


async def test_prewarm_loads_the_next_streaming_process_before_it_is_needed(tmp_path, monkeypatch):
    """On, a process is waiting before the first press and another after it.

    Off is the default and starts nothing until a recording does — which is the
    difference between ~950 MB resident all day and ~950 MB while he is talking.
    """
    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    stream = tmp_path / "stream.py"
    stream.write_text(STREAMS_PARTIALS)
    monkeypatch.setenv("HAI_VOICE_STREAM", f"{sys.executable} {stream}")

    cold = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "cold.db")),
    )
    async with cold.serve():
        assert cold._spare is None, "a process was loaded with prewarm off"

    warm = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0, voice_prewarm=True),
        log=SessionLog(str(tmp_path / "warm.db")),
    )
    async with warm.serve():
        assert warm._spare is not None, "prewarm is on and nothing was loaded"
        live = await speech_area._take_live(warm)
        try:
            assert live is not None
            assert warm._spare is None, "the spare was handed out and not cleared"
        finally:
            if live is not None:
                await live.close()


async def test_the_hotkey_reaches_every_page_but_its_own_connection(tmp_path):
    """`hai-surface --voice-toggle` is a connection with no microphone behind it.

    It asks, the pages act. Its own socket must not be handed the toggle back,
    and the toggle must not reach the session log, where a replay would reach
    for the microphone on its own.
    """
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    log = SessionLog(str(tmp_path / "s.db"))
    gateway = Gateway(Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0), log=log)
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as page:
            async with connect(url, additional_headers={"x-hai-token": "t"}) as hotkey:
                for ws in (page, hotkey):
                    seen = set()
                    while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                        seen.add(json.loads(await ws.recv())["type"])

                await hotkey.send(json.dumps({"type": "voice.toggle"}))
                async with asyncio.timeout(20):
                    while True:
                        ev = json.loads(await page.recv())
                        if ev.get("name") == "voice.toggle":
                            break

                with pytest.raises(TimeoutError):
                    async with asyncio.timeout(1):
                        while True:
                            ev = json.loads(await hotkey.recv())
                            assert ev.get("name") != "voice.toggle", "the hotkey toggled itself"

    logged = [json.loads(row[0]) for row in log._conn.execute("SELECT payload FROM events")]
    assert not [e for e in logged if e.get("name") == "voice.toggle"], (
        "the hotkey press reached the session log"
    )


async def test_a_timed_out_transcription_takes_its_children_with_it(monkeypatch, tmp_path):
    monkeypatch.setattr(voice, "TIMEOUT_S", 0.5)
    pidfile = tmp_path / "pid"
    with pytest.raises(voice.VoiceError, match="timed out"):
        await voice.transcribe(tone(), voice.RATE, hangs_with_a_grandchild(pidfile))
    assert_grandchild_killed(pidfile)


NOISY = [
    sys.executable, "-c",
    "import sys, json\n"
    "sys.stderr.write('x' * 300000); sys.stderr.flush()\n"
    "print(json.dumps({'ready': True}), flush=True)\n"
    "print(json.dumps({'partial': 'hi'}), flush=True)\n"
    "sys.stdin.read()\n",
]


async def test_a_chatty_stderr_does_not_stall_the_speaker():
    speaker = await asyncio.wait_for(voice.Speaker.start(NOISY), 5)
    await speaker.close()


async def test_a_chatty_stderr_does_not_stall_the_transcriber():
    live = await voice.LiveTranscriber.start(NOISY)
    try:
        got = await asyncio.wait_for(anext(live.partials()), 5)
    finally:
        await live.close()
    assert got == "hi"


async def test_a_spoken_ask_starts_one_turn_on_the_gateways_own_history(tmp_path, monkeypatch):
    """The wake word's service has no page and no history: `end` with `ask` makes the
    transcript the next user turn of the live talk, carried with what was said before."""
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog
    from tests.fakes import chunk

    monkeypatch.setenv("HAI_VOICE_STREAM", NO_STREAMING_ENGINE)
    stub = tmp_path / "stt.py"
    stub.write_text("print('hello from the microphone')\n")
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {stub}")
    asked: list[list[dict]] = []

    async def answers(request, **_):
        asked.append(request["messages"])
        yield chunk("chatcmpl-a", content=f"reply {len(asked)}")
        yield chunk("chatcmpl-a", finish="stop")

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    gateway._chat = answers
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as ws:
            seen = set()
            while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                seen.add(json.loads(await ws.recv())["type"])
            await ws.send(json.dumps({"type": "chat", "messages": [
                {"role": "user", "content": "typed first"}]}))
            async with asyncio.timeout(10):
                while len(gateway.state.messages) < 2 or gateway.state.replying():
                    await asyncio.sleep(0.02)

            await ws.send(json.dumps({
                "type": "voice", "rate": voice.RATE,
                "chunk": base64.b64encode(tone(0.2)).decode(),
            }))
            await ws.send(json.dumps({"type": "voice", "end": True, "ask": True}))
            async with asyncio.timeout(20):
                while len(asked) < 2:
                    await asyncio.sleep(0.02)

    assert asked[1] == [
        {"role": "user", "content": "typed first"},
        {"role": "assistant", "content": "reply 1"},
        {"role": "user", "content": "hello from the microphone"},
    ]


async def test_a_spoken_ask_nobody_spoke_into_starts_no_turn(tmp_path, monkeypatch):
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    monkeypatch.setenv("HAI_VOICE_STREAM", NO_STREAMING_ENGINE)
    stub = tmp_path / "stt.py"
    stub.write_text("print()\n")
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {stub}")
    asked: list = []

    async def answers(request, **_):
        asked.append(request)
        yield {}

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    gateway._chat = answers
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as ws:
            seen = set()
            while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                seen.add(json.loads(await ws.recv())["type"])
            await ws.send(json.dumps({
                "type": "voice", "rate": voice.RATE,
                "chunk": base64.b64encode(tone(0.2)).decode(),
            }))
            await ws.send(json.dumps({"type": "voice", "end": True, "ask": True}))
            async with asyncio.timeout(20):
                while json.loads(await ws.recv()).get("name") != "voice.transcript":
                    pass
            await asyncio.sleep(0.3)

    assert asked == [] and gateway.state.messages == []


async def test_every_page_sees_listening_while_an_utterance_records_and_no_replay_keeps_it(
    tmp_path, monkeypatch
):
    """The wake word's service records with no page of its own: the orb's listening mode
    (avatar/state.js `sense.listening`) is how the owner sees the phrase was heard. Kept
    out of the session log: a replayed `active: true` would leave the orb listening."""
    from websockets.asyncio.client import connect

    from pronis_surface.config import Config
    from pronis_surface.gateway import Gateway
    from pronis_surface.sessionlog import SessionLog

    stub = tmp_path / "stt.py"
    stub.write_text("print('hello')\n")
    monkeypatch.setenv("HAI_VOICE_STREAM", NO_STREAMING_ENGINE)
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {stub}")
    log = SessionLog(str(tmp_path / "s.db"))
    gateway = Gateway(Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0), log=log)
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as page:
            async with connect(url, additional_headers={"x-hai-token": "t"}) as service:
                for ws in (page, service):
                    seen = set()
                    while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                        seen.add(json.loads(await ws.recv())["type"])
                chunk = base64.b64encode(tone(0.2)).decode()
                for _ in range(2):
                    await service.send(json.dumps({"type": "voice", "rate": voice.RATE,
                                                   "chunk": chunk}))
                await service.send(json.dumps({"type": "voice", "end": True}))
                states = []
                async with asyncio.timeout(20):
                    while len(states) < 2:
                        ev = json.loads(await page.recv())
                        if ev.get("name") == "sense.listening":
                            states.append(ev["value"]["active"])

    assert states == [True, False], "one on at the first chunk, one off at the end"
    logged = [json.loads(row[0]) for row in log._conn.execute("SELECT payload FROM events")]
    assert not [e for e in logged if e.get("name") == "sense.listening"]

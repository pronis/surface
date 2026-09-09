"""Speech to text for the dock's microphone, over the socket that is already open.

The cockpit could be typed at and not spoken to, which on a box whose whole
point is being talked to is a strange gap. The page captures the microphone
itself — a browser can do that with no help — and the only thing missing was
somewhere to send the samples.

They go over the **existing** gateway socket, as one more client message. That
is the cheap answer and also the right one: the socket is already
authenticated with the shared token, already open, and already the one channel
the page talks to. A second HTTP endpoint would have meant a second port or a
second auth path for exactly the same trust boundary.

The transcription itself is not done here. `hai-voice` owns speech, has the
model and the weights, and sidecars in this composition integrate across a
process boundary rather than by importing each other — so this spawns its CLI
and reads one line of stdout. Nothing about faster-whisper is known here,
which is what keeps hai-surface installable without any of it.

The gateway also feeds a second, long-lived hai-voice process the same PCM
live, chunk by chunk, so the owner can watch a growing hypothesis while he is
still speaking (`LiveTranscriber`, below). Its output is never the accurate
transcript — that stays this module's one-shot `transcribe()`, re-run over
the whole recording once the owner stops — it only makes the wait visible.

Two rules the code carries rather than the docs:

  - **The audio is never kept.** It is written to a private temp file because
    a decoder needs a seekable file, and that file is deleted in a `finally`.
    Nothing about it reaches the session log.
  - **The transcript is not logged either.** It goes back to the page that
    recorded it and nowhere else; it becomes a real message only if the owner
    presses send, at which point the chat path records it like any other turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
import shutil
import tempfile
import wave
from collections.abc import AsyncIterator
from pathlib import Path

logger = logging.getLogger(__name__)

#: hai-voice's `live` dependency group, which is a venv of its own — the plain
#: `.venv` deliberately has none of it, so that hai-voice's own tests and gate
#: run on a machine with no speech engines at all. hai-surface must stay
#: installable without any of it too, which is why this is a command and not an
#: import. Overridden whole with `HAI_VOICE_TRANSCRIBE`, which is also how a
#: test points this at a stand-in that needs no model.
DEFAULT_COMMAND = (
    "../hai-voice/.venv-live/bin/python -m hai_voice --transcribe"
)
#: The long-lived sibling of `DEFAULT_COMMAND`: reads raw PCM16 mono 16 kHz from
#: stdin and writes one JSON object per line (`{"ready": true}`, then a
#: `{"partial": ...}` per growing hypothesis, then one `{"final": ...}` at
#: EOF) instead of taking one file and exiting. Overridden the same way, with
#: `HAI_VOICE_STREAM`.
DEFAULT_STREAM_COMMAND = "../hai-voice/.venv-live/bin/python -m hai_voice --stream"
#: 16 kHz mono 16-bit: a minute of speech is under 2 MB, so anything past this
#: is not a held button and is refused rather than decoded.
MAX_BYTES = 4 * 1024 * 1024
#: distil-small on a CPU is a few seconds for an utterance this size. Past
#: this the answer is "it did not work", never a socket waiting forever.
TIMEOUT_S = 60.0
#: One rate, because the transcriber accepts one: hai-voice's CLI refuses
#: anything but 16 kHz rather than resampling, and the page already downsamples
#: whatever the microphone gives it. Accepting more here would only move the
#: same refusal one process further away from the person who can read it.
RATE = 16000


class VoiceError(RuntimeError):
    """The audio, or the transcriber, could not be used as given."""


def _resolve(env_var: str, default: str, repo_root: Path | None) -> list[str]:
    argv = shlex.split(os.environ.get(env_var) or default)
    if not argv:
        raise VoiceError(f"{env_var} is empty")
    root = repo_root or Path(__file__).resolve().parent.parent.parent
    first = Path(argv[0])
    if not first.is_absolute():
        # Normalised, never `resolve()`d: a venv's `bin/python` is a symlink to
        # the base interpreter, and following it runs that interpreter without
        # the venv's packages — the transcriber would then die on an import
        # that is installed. A name with no separator is a PATH lookup instead.
        candidate = Path(os.path.normpath(root / first))
        argv[0] = str(candidate) if os.sep in argv[0] else (shutil.which(argv[0]) or argv[0])
    return argv


def command(repo_root: Path | None = None) -> list[str]:
    """The transcriber argv, resolved against this repo's own location.

    A relative default is resolved from `hai-surface/`, so the composition
    works from a checkout without anything being configured — and an absolute
    `HAI_VOICE_TRANSCRIBE` overrides it for a deployment laid out differently.
    """
    return _resolve("HAI_VOICE_TRANSCRIBE", DEFAULT_COMMAND, repo_root)


def stream_command(repo_root: Path | None = None) -> list[str]:
    """The streaming transcriber argv, resolved the same way as `command()`."""
    return _resolve("HAI_VOICE_STREAM", DEFAULT_STREAM_COMMAND, repo_root)


def write_wav(path: Path, pcm: bytes, rate: int) -> None:
    """The samples as a 16-bit mono WAV, which is what every decoder wants."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)


async def transcribe(pcm: bytes, rate: int, argv: list[str] | None = None) -> str:
    """One utterance to text. Raises `VoiceError` with something a person can read."""
    if rate != RATE:
        raise VoiceError(f"audio must be {RATE} Hz mono, got {rate}")
    if not pcm:
        return ""
    if len(pcm) > MAX_BYTES:
        raise VoiceError(f"{len(pcm)} bytes of audio is more than this accepts")

    argv = argv or command()
    # mkdtemp, not NamedTemporaryFile: a directory of our own is 0700, so the
    # owner's voice is never briefly world-readable in the shared temp dir.
    workdir = Path(tempfile.mkdtemp(prefix="hai-voice-"))
    clip = workdir / "utterance.wav"
    try:
        write_wav(clip, pcm, rate)
        proc = await asyncio.create_subprocess_exec(
            *argv, str(clip),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # The weights are already on disk and this is the owner speaking:
            # the transcriber has no business reaching the network to decide
            # what he said. Offline also removes a hub round trip per press.
            env={**os.environ, "HF_HUB_OFFLINE": "1"},
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            with contextlib.suppress(ProcessLookupError):
                await proc.wait()
            raise VoiceError(f"transcription timed out after {TIMEOUT_S:.0f}s") from None
        if proc.returncode != 0:
            detail = err.decode(errors="replace").strip().splitlines()
            raise VoiceError(detail[-1] if detail else f"transcriber exited {proc.returncode}")
        return out.decode(errors="replace").strip()
    except FileNotFoundError as exc:
        raise VoiceError(f"no transcriber at {argv[0]} — is hai-voice installed?") from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


class LiveTranscriber:
    """A long-lived process fed PCM as it is captured, for partials only.

    The accurate transcript never comes from here — the caller re-runs the
    one-shot `transcribe()` over the full recording once the utterance ends.
    This process exists only so a growing hypothesis can be shown while the
    owner is still speaking; its own `{"final": ...}` line is never read.
    """

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc

    @classmethod
    async def start(cls, argv: list[str] | None = None) -> LiveTranscriber:
        argv = argv or stream_command()
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "HF_HUB_OFFLINE": "1"},
            )
        except FileNotFoundError as exc:
            raise VoiceError(
                f"no streaming transcriber at {argv[0]} — is hai-voice installed?"
            ) from exc
        return cls(proc)

    async def feed(self, pcm: bytes) -> None:
        """Write one chunk of raw PCM16 to the process's stdin."""
        assert self._proc.stdin is not None
        self._proc.stdin.write(pcm)
        await self._proc.stdin.drain()

    async def partials(self) -> AsyncIterator[str]:
        """Yield each growing `partial` hypothesis until stdout closes."""
        assert self._proc.stdout is not None
        async for line in self._proc.stdout:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and isinstance(obj.get("partial"), str):
                yield obj["partial"]

    async def close(self) -> None:
        """Stop the process. Never waits on its own final line — the caller has one already."""
        if self._proc.stdin is not None and not self._proc.stdin.is_closing():
            with contextlib.suppress(ConnectionResetError, BrokenPipeError):
                self._proc.stdin.close()
        self._proc.kill()
        with contextlib.suppress(ProcessLookupError):
            await self._proc.wait()

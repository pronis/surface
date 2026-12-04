"""The microphone's transcript from the owner's box, and the fall back to today's path.

hai-context is a fake httpx transport swapped in for every client the gateway builds;
the local transcriber is a one-line script, so a fallback is told apart from a box answer
by the words each says.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from pronis_surface import choices, voice  # noqa: E402
from pronis_surface import sources as sources_area  # noqa: E402
from pronis_surface.config import COCKPIT, Config  # noqa: E402
from pronis_surface.gateway import Gateway, _Client  # noqa: E402
from pronis_surface.handlers import HANDLERS  # noqa: E402
from pronis_surface.handlers import models as models_area  # noqa: E402
from pronis_surface.handlers import speech as speech_area  # noqa: E402

LOCAL = "the laptop heard this"


class Wire:
    """The connection a transcript is sent to; the page that recorded it."""

    def __init__(self):
        self.sent = []

    async def send(self, text):
        self.sent.append(json.loads(text))

    def transcripts(self):
        return [e["value"] for e in self.sent if e.get("name") == "voice.transcript"]


def pcm() -> bytes:
    return b"\x01\x02" * (voice.RATE // 10)


@pytest.fixture
def box(monkeypatch, tmp_path):
    """A gateway with the box switch ready, and the requests hai-context was sent."""
    stub = tmp_path / "stt.py"
    stub.write_text(f"print({LOCAL!r})\n")
    monkeypatch.setenv("HAI_VOICE_TRANSCRIBE", f"{sys.executable} {stub}")
    requests: list[httpx.Request] = []
    behaviour = {"answer": lambda request: httpx.Response(200, json={"text": "the box heard this"})}

    def handle(request):
        requests.append(request)
        return behaviour["answer"](request)

    real = httpx.AsyncClient

    def client(**kwargs):  # the code under test passes transport=None: the fake wins
        return real(**{**kwargs, "transport": httpx.MockTransport(handle)})

    monkeypatch.setattr(sources_area.httpx, "AsyncClient", client)
    gateway = Gateway(Config(tokens={"cockpit": "t", "surface": "s"}))
    gateway.requests, gateway.behaviour = requests, behaviour
    return gateway


async def say(gateway) -> dict:
    wire = Wire()
    await speech_area.transcribe(gateway, wire, {"audio": base64.b64encode(pcm()).decode()})
    return wire.transcripts()[0]


async def switch_on(gateway):
    gateway._stt = "box"


async def test_the_box_transcript_is_used_when_the_switch_is_on(box):
    await switch_on(box)
    assert await say(box) == {"text": "the box heard this"}
    (request,) = box.requests
    assert request.url.path == "/v1/audio/transcriptions"
    assert request.headers["authorization"] == "Bearer s"
    assert b"RIFF" in request.content


def refuse(request):
    return httpx.Response(503, json={"error": "locked"})


def time_out(request):
    raise httpx.ReadTimeout("slow", request=request)


def unreachable(request):
    raise httpx.ConnectError("refused", request=request)


def silent(request):
    return httpx.Response(200, json={"text": ""})


@pytest.mark.parametrize("answer", [refuse, time_out, unreachable, silent],
                         ids=["503", "timeout", "refused", "empty"])
async def test_a_failing_box_falls_back_to_the_local_transcriber(box, answer):
    await switch_on(box)
    box.behaviour["answer"] = answer
    assert await say(box) == {"text": LOCAL}
    assert len(box.requests) == 1


async def test_with_the_switch_off_the_box_is_never_asked(box):
    assert await say(box) == {"text": LOCAL}
    assert box.requests == []


async def test_only_the_cockpit_may_switch_it(box):
    assert HANDLERS["voice.stt"].principal == models_area.COCKPIT_ONLY
    with pytest.raises(PermissionError):
        await box.set_stt(_Client(), {"on": True})
    assert box._stt == ""


async def test_the_switch_survives_a_restart(box, monkeypatch):
    async def menu(gw):
        return {"voice": {"stt": gw._stt == "box"}}
    monkeypatch.setattr(models_area, "model_menu", menu)
    assert (await box.set_stt(_Client(COCKPIT), {"on": True}))["voice"]["stt"] is True
    assert choices.read_pick("header", "stt") == "box"
    assert Gateway(Config(tokens={"cockpit": "t"}))._stt == "box"
    await box.set_stt(_Client(COCKPIT), {"on": False})
    assert choices.read_pick("header", "stt") == ""


@pytest.mark.parametrize("answer", [None, refuse], ids=["box", "503"])
async def test_the_microphone_s_end_of_utterance_asks_the_box_first(box, tmp_path, monkeypatch,
                                                                   answer):
    """`voice_end`, the live microphone's path: the box's words when it answers, else the ones
    today's path gives (here the batch stub, since no streaming engine is installed)."""
    from websockets.asyncio.client import connect

    from pronis_surface.sessionlog import SessionLog

    monkeypatch.setenv("HAI_VOICE_STREAM", "/nonexistent/python -m hai_voice --stream")
    if answer is not None:
        box.behaviour["answer"] = answer
    gateway = Gateway(Config(tokens={"cockpit": "t", "surface": "s"}, host="127.0.0.1", port=0),
                      log=SessionLog(str(tmp_path / "s.db")))
    gateway._stt = "box"
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": "t"}) as ws:
            seen = set()
            while seen < {"STATE_SNAPSHOT", "MESSAGES_SNAPSHOT"}:
                seen.add(json.loads(await ws.recv())["type"])
            await ws.send(json.dumps({"type": "voice", "rate": voice.RATE,
                                      "chunk": base64.b64encode(pcm()).decode()}))
            await ws.send(json.dumps({"type": "voice", "end": True}))
            async with asyncio.timeout(20):
                while (ev := json.loads(await ws.recv())).get("name") != "voice.transcript":
                    pass
    assert ev["value"] == {"text": "the box heard this" if answer is None else LOCAL}
    assert len(box.requests) == 1

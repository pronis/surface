"""The face picked in the window gives the cockpit's talk its voice: one system line, tone only,
on every turn; no pick, or a face without a voice of its own, sends nothing new."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from surface import persona
from surface.config import Config
from surface.gateway import Gateway

ASKED = [{"role": "user", "content": "hi"}]
MODEL_JS = Path(__file__).resolve().parents[1] / "cockpit" / "model.js"


def _pick(tmp_path, monkeypatch, state):
    path = tmp_path / "window.json"
    path.write_text(state if isinstance(state, str) else json.dumps(state))
    monkeypatch.setenv("PRONIS_WINDOW_STATE", str(path))


async def _sent(**gateway_kwargs) -> dict:
    sent: list[dict] = []

    async def chat(request, **_):
        sent.append(request)
        return
        yield  # pragma: no cover - an empty async generator

    await Gateway(Config(tokens={"cockpit": "t"}), chat=chat).run_chat({"messages": ASKED})
    return sent[-1]


@pytest.mark.parametrize("face, name", [("classic", "Jarvis"), ("axela", "Axela"),
                                        ("lantern", "Lantern"), ("ape", "AIPS")])
async def test_a_picked_face_leads_every_turn_with_its_voice(tmp_path, monkeypatch, face, name):
    _pick(tmp_path, monkeypatch, {"face": face, "size": [800, 600]})
    sent = await _sent()
    assert sent["messages"][0]["role"] == "system"
    assert f"In this cockpit you go by {name}." in sent["messages"][0]["content"]
    assert sent["messages"][1:] == ASKED


@pytest.mark.parametrize("state", [{"face": "owl"}, {"size": [800, 600]}, {"face": "gone"},
                                   "{not json", None])
async def test_no_pick_or_no_voice_sends_the_thread_as_it_was(tmp_path, monkeypatch, state):
    if state is not None:
        _pick(tmp_path, monkeypatch, state)
    assert (await _sent())["messages"] == ASKED


def test_each_voice_speaks_as_the_name_the_cockpit_shows():
    names = dict(re.findall(r'(\w+): \{ name: "(\w+)"', MODEL_JS.read_text()))
    assert names, "cockpit/model.js PERSONAS not found"
    assert set(persona.VOICES) == set(names)
    for face, voice in persona.VOICES.items():
        assert voice.startswith(f"In this cockpit you go by {names[face]}."), face

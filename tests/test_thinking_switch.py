"""The thinking switch: the writer beside hai-context's reader, and the cockpit's handler."""

from __future__ import annotations

import json

import pytest

from pronis_surface import coding, sources, thinking
from pronis_surface.config import COCKPIT, GATEWAY, SURFACE, Config
from pronis_surface.gateway import Gateway, _Client
from pronis_surface.handlers import HANDLERS
from pronis_surface.handlers import models as models_area


@pytest.fixture
def file(tmp_path, monkeypatch):
    path = tmp_path / "thinking.json"
    monkeypatch.setattr(thinking, "THINKING_FILE", path)
    return path


def test_a_missing_file_reads_both_off(file):
    assert thinking.read() == {"chat": False, "research": False}


def test_a_corrupt_file_raises_and_is_left_alone(file):
    file.write_text("{not json")
    with pytest.raises(thinking.ThinkingError):
        thinking.read()
    with pytest.raises(thinking.ThinkingError):
        thinking.set_lane("chat", True)
    assert file.read_text() == "{not json"


def test_set_lane_keeps_the_other_lane_and_leaves_no_tmp(file):
    assert thinking.set_lane("chat", True) == {"chat": True, "research": False}
    assert thinking.set_lane("research", True) == {"chat": True, "research": True}
    assert thinking.set_lane("chat", False) == {"chat": False, "research": True}
    assert json.loads(file.read_text()) == {"chat": False, "research": True}
    assert [p.name for p in file.parent.iterdir()] == ["thinking.json"]


@pytest.mark.parametrize("lane,on", [("voice", True), (None, True), ("chat", 1), ("chat", "true")])
def test_a_bad_lane_or_a_non_bool_is_refused(file, lane, on):
    with pytest.raises(ValueError):
        thinking.set_lane(lane, on)
    assert not file.exists()


# ---- the handler and the menu ----------------------------------------------------------


def _gateway() -> Gateway:
    return Gateway(Config(tokens={GATEWAY: "g", SURFACE: "s", COCKPIT: "c"},
                          host="127.0.0.1", port=0))


@pytest.fixture
def menu_stubs(monkeypatch):
    async def cloud(_config):
        return {"configured": False, "local_only": False, "routes": []}

    async def engine(_config):
        return "local"

    monkeypatch.setattr(coding, "tiers", lambda argv=None: [])
    monkeypatch.setattr(sources, "cloud_options", cloud)
    monkeypatch.setattr(sources, "engine_model", engine)


def test_the_kind_is_cockpit_only():
    assert HANDLERS["thinking.set"].principal == "cockpit"


async def test_the_cockpit_switches_a_lane_and_gets_the_menu_back(file, menu_stubs):
    menu = await models_area.set_thinking(
        _gateway(), _Client(COCKPIT), {"lane": "research", "on": True})
    assert menu["thinking"] == {"chat": False, "research": True}
    assert json.loads(file.read_text()) == {"chat": False, "research": True}


async def test_another_principal_is_refused_and_writes_nothing(file, menu_stubs):
    for principal in (SURFACE, GATEWAY):
        with pytest.raises(PermissionError):
            await models_area.set_thinking(
                _gateway(), _Client(principal), {"lane": "chat", "on": True})
    assert not file.exists()


async def test_the_menu_carries_the_state_and_names_a_corrupt_file(file, menu_stubs):
    file.write_text('{"chat": true}')
    assert (await models_area.model_menu(_gateway()))["thinking"] == {
        "chat": True, "research": False}
    file.write_text("[")
    menu = await models_area.model_menu(_gateway())
    assert "unreadable" in menu["thinking"]["error"]
    assert "choices" in menu

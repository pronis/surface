"""The first-steps notice: one quiet Activity line per box, sent at the first cockpit start
(every cockpit asks `tour.state` on connect), whose double-click asks the picked agent to follow
the how-to page (cockpit/stream.js). Never twice, also with two cockpits connecting at once, and
never on every connect when its marker cannot be written."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3

from surface.config import COCKPIT
from surface.gateway import Gateway, _Client
from surface.handlers.speech import first_steps_marker
from tests.test_models import config


class Socket:
    """The one connection `private_async` answers on: records what it was sent."""

    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))


def box() -> tuple[Gateway, list[dict]]:
    gw = Gateway(config())
    told: list[dict] = []
    emit = gw.emit

    async def spy(events):
        told.extend(e["value"] for e in events if e.get("name") == "notification")
        return await emit(events)

    gw.emit = spy
    return gw, told


async def connect(gw: Gateway) -> dict:
    socket = Socket()
    await gw._on_client_message(socket, _Client(COCKPIT), json.dumps({"type": "tour.state"}))
    return socket.sent[-1]["value"]


async def test_the_first_cockpit_start_sends_one_quiet_keyed_notice_and_no_more():
    gw, told = box()
    assert await connect(gw) == {"done": False}
    await connect(gw)
    assert len(told) == 1, told
    notice = told[0]
    assert notice["key"] == "first-steps" and notice["quiet"] is True
    assert notice["summary"] == "Put this computer in order"
    assert notice["importance"] > 0  # a low one is never offered to an agent (stream.js)
    # A restart of surface reads the marker, not its memory.
    gw2, told2 = box()
    await connect(gw2)
    assert told2 == []


async def test_two_cockpits_connecting_at_once_send_it_once():
    gw, told = box()
    await asyncio.gather(connect(gw), connect(gw), connect(gw))
    assert len(told) == 1


async def test_a_box_that_already_took_the_tour_still_gets_it_once():
    marker = os.environ["PRONIS_TOUR_FILE"]
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    open(marker, "w").close()
    gw, told = box()
    assert await connect(gw) == {"done": True}
    assert [n["key"] for n in told] == ["first-steps"]


async def test_a_marker_that_cannot_be_written_sends_nothing(tmp_path, monkeypatch):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    monkeypatch.setenv("PRONIS_FIRST_STEPS_FILE", str(locked / "sub" / "first-steps-sent"))
    try:
        gw, told = box()
        assert await connect(gw) == {"done": False}  # the tour's answer is unaffected
        await connect(gw)
        assert told == []
    finally:
        locked.chmod(0o700)


async def test_a_notice_that_fails_to_store_is_offered_again_on_the_next_start():
    gw, told = box()
    real = gw.emit

    async def full_disk(events):
        if any(e.get("name") == "notification" for e in events):
            raise sqlite3.OperationalError("database or disk is full")
        return await real(events)

    gw.emit = full_disk
    assert await connect(gw) == {"done": False}  # the tour still answers
    assert not first_steps_marker().exists()
    gw.emit = real
    gw2, told2 = box()
    await connect(gw2)
    assert [n["key"] for n in told2] == ["first-steps"]

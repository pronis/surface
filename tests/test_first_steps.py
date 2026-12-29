"""The first-steps notice: one quiet Activity line, sent at each cockpit start (every cockpit asks
`tour.state` on connect) until the person acts on it, whose double-click asks the picked agent to
follow the how-to page (cockpit/stream.js). The marker means "acted" (a click, the double-click
included, or mark-all-read reads the line): never twice in one start, also with two cockpits
connecting at once, and never again once acted on. The Activity feed is a ring in memory, lost with
a reboot or a crash, so a start that finds no line in it sends one again."""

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


async def test_a_cockpit_start_sends_one_quiet_keyed_notice_and_no_more():
    gw, told = box()
    assert await connect(gw) == {"done": False}
    await connect(gw)
    assert len(told) == 1, told
    notice = told[0]
    assert notice["key"] == "first-steps" and notice["quiet"] is True
    assert notice["summary"] == "Get to know this computer"
    assert notice["importance"] > 0  # a low one is never offered to an agent (stream.js)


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


def notice_stamp(gw: Gateway) -> float:
    return next(ev["timestamp"] for ev in gw.state.feed
                if ev.get("name") == "notification" and ev["value"].get("key") == "first-steps")


async def read(gw: Gateway, **message) -> None:
    await gw.notice_seen(_Client(COCKPIT), message)


async def test_a_start_that_lost_the_feed_and_no_act_offers_it_again():
    gw, told = box()
    await connect(gw)
    assert len(told) == 1
    assert not first_steps_marker().exists()  # sending marks nothing
    gw2, told2 = box()  # a reboot or a crash: the ring cache is gone
    await connect(gw2)
    await connect(gw2)
    assert [n["key"] for n in told2] == ["first-steps"]


async def test_a_restored_feed_holding_the_line_gets_no_second_copy(tmp_path):
    gw, _ = box()
    await connect(gw)
    cache = tmp_path / "feed.json"
    gw.state.save_feed(cache)
    gw2, told2 = box()
    gw2.state.load_feed(cache)
    await connect(gw2)
    assert told2 == []
    assert sum(1 for ev in gw2.state.feed if ev.get("name") == "notification") == 1


async def test_the_double_click_or_a_dismiss_ends_it_for_good():
    # The row's click, which a double-click starts with, reads one line: `notification.open` with its key.
    gw, _ = box()
    await connect(gw)
    await read(gw, type="notification.open", key=notice_stamp(gw))
    assert first_steps_marker().exists()
    gw2, told2 = box()
    await connect(gw2)
    assert told2 == []


async def test_mark_all_read_dismisses_it_and_the_cockpit_coming_on_screen_does_not():
    gw, _ = box()
    await connect(gw)
    await read(gw, type="notification.seen")  # every cockpit sends this on load
    await read(gw, type="notification.open", key=notice_stamp(gw) + 1)  # another line
    assert not first_steps_marker().exists()
    await read(gw, type="notification.open", keys=[1.0, notice_stamp(gw)])
    assert first_steps_marker().exists()
    gw2, told2 = box()
    await connect(gw2)
    assert told2 == []


async def test_a_marker_that_cannot_be_written_offers_it_once_per_start(tmp_path, monkeypatch):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    monkeypatch.setenv("PRONIS_FIRST_STEPS_FILE", str(locked / "sub" / "first-steps-sent"))
    try:
        gw, told = box()
        assert await connect(gw) == {"done": False}  # the tour's answer is unaffected
        await connect(gw)
        assert len(told) == 1
        await read(gw, type="notification.open", key=notice_stamp(gw))  # logged, never raised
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


async def test_a_box_whose_marker_is_already_there_never_gets_it():
    # A box that acted on it, or ran the earlier release that marked it at send time.
    first_steps_marker().parent.mkdir(parents=True, exist_ok=True)
    first_steps_marker().touch()
    gw, told = box()
    await connect(gw)
    assert told == []


async def test_a_malformed_key_from_the_cockpit_is_ignored_not_raised():
    # Through the real routing: the row's click arrives as `notification.open`.
    gw, _ = box()
    await connect(gw)
    echoed = []
    emit = gw.emit

    async def spy(events):
        echoed.extend(e for e in events if e.get("name") == "notification.seen")
        return await emit(events)

    gw.emit = spy
    socket = Socket()
    bad = ([1, 2], {"a": 1}, None, "first-steps")
    for key in bad:
        await gw._on_client_message(socket, _Client(COCKPIT),
                                    json.dumps({"type": "notification.open", "key": key}))
    assert len(echoed) == len(bad)  # each still reaches the other cockpits, none aborted
    assert not first_steps_marker().exists()
    await gw._on_client_message(socket, _Client(COCKPIT),
                                json.dumps({"type": "notification.open", "key": notice_stamp(gw)}))
    assert first_steps_marker().exists()

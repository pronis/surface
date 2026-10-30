"""Do not disturb: persisted, read back, corrupt fails loudly, cockpit-only, quiets every
notice but a favourite's."""

from __future__ import annotations

import json

import pytest

from hai_surface import dnd, favorites
from hai_surface.config import COCKPIT, SURFACE
from hai_surface.gateway import Gateway, _Client
from hai_surface.handlers import inbox as inbox_area
from tests.test_models import config


def test_off_until_set_then_persisted_and_read_back():
    assert dnd.read() is False
    dnd.write(True)
    assert json.loads(dnd.DND_FILE.read_text()) == {"on": True}
    assert dnd.read() is True
    assert not dnd.DND_FILE.with_suffix(".tmp").exists()  # renamed, not left behind
    dnd.write(False)
    assert dnd.read() is False


@pytest.mark.parametrize("text", ["{not json", "{}", '{"on": "yes"}'])
def test_a_corrupt_file_fails_loudly_never_reads_as_off(text):
    dnd.DND_FILE.parent.mkdir(parents=True)
    dnd.DND_FILE.write_text(text)
    with pytest.raises(ValueError):
        dnd.read()
    with pytest.raises(ValueError):
        Gateway(config())


async def test_only_the_cockpit_sets_it_and_it_survives_a_restart():
    gw = Gateway(config())
    cockpit, surface = _Client(COCKPIT), _Client(SURFACE)
    gw._clients |= {cockpit, surface}
    with pytest.raises(PermissionError):
        await gw.set_dnd(surface, True)
    assert gw.dnd is False and not dnd.DND_FILE.exists()
    with pytest.raises(ValueError):
        await gw.set_dnd(cockpit, "yes")
    assert await gw.set_dnd(cockpit, True) == {"on": True}
    assert cockpit.queue.get_nowait() == {"type": "dnd", "on": True}
    assert surface.queue.empty()
    assert Gateway(config()).dnd is True


async def test_while_on_every_notification_is_quiet_with_its_activity_row_kept():
    gw = Gateway(config())
    cockpit = _Client(COCKPIT)
    gw._clients.add(cockpit)
    await gw._announce("Build done", "ok")
    assert "quiet" not in cockpit.queue.get_nowait()["value"]
    await gw.set_dnd(cockpit, True)
    cockpit.queue.get_nowait()  # the dnd frame
    await gw._announce("Build done", "ok")
    await inbox_area.announce_message(gw, "friend", "a friend D", "hi", "$e1")
    assert cockpit.queue.get_nowait()["value"]["quiet"] is True
    got = cockpit.queue.get_nowait()
    assert got["value"]["quiet"] is True and got["value"]["summary"] == "a friend D"
    await gw.set_dnd(cockpit, False)
    while not cockpit.queue.empty():
        cockpit.queue.get_nowait()
    await gw._announce("Build done", "ok")
    assert "quiet" not in cockpit.queue.get_nowait()["value"]


async def test_a_favourite_still_pops_up_through_it_and_a_group_stays_quiet():
    favorites.path().write_text(json.dumps({"matrix": {"signal_ana": "Ana"}}))
    gw = Gateway(config())
    cockpit = _Client(COCKPIT)
    gw._clients.add(cockpit)
    await gw.set_dnd(cockpit, True)

    async def told(announce) -> dict:
        while not cockpit.queue.empty():
            cockpit.queue.get_nowait()
        await announce
        return cockpit.queue.get_nowait()

    got = await told(inbox_area.announce_message(gw, "signal_ana", "Ana", "hi", "$e1"))
    assert "quiet" not in got["value"] and "favorite" not in got
    got = await told(inbox_area.announce_message(
        gw, "signal_ana", "Team", "Ana: hi", "$e2", "", True))
    assert got["value"]["quiet"] is True
    got = await told(inbox_area.announce_message(gw, "signal_bob", "Bob", "hi", "$e3"))
    assert got["value"]["quiet"] is True
    # A favourite's name on another app's notice is not them.
    assert (await told(gw._announce("Ana", "build done")))["value"]["quiet"] is True


async def test_work_gets_through_only_when_the_favourites_file_names_it():
    gw = Gateway(config())
    cockpit = _Client(COCKPIT)
    gw._clients.add(cockpit)
    await gw.set_dnd(cockpit, True)

    async def told(announce) -> dict:
        while not cockpit.queue.empty():
            cockpit.queue.get_nowait()
        await announce
        return cockpit.queue.get_nowait()

    slack = lambda: inbox_area.announce_message(gw, "slack_u1", "Ana", "hi", "$w1")  # noqa: E731
    got = await told(slack())
    assert got["value"]["work"] is True and got["value"]["quiet"] is True
    favorites.path().write_text(json.dumps({"classes": ["work"]}))
    got = await told(slack())
    assert got["value"]["work"] is True and "quiet" not in got["value"]
    # The Slack app's own notice too; a personal message still waits.
    assert "quiet" not in (await told(gw._announce("Ana", "hi", app_name="Slack")))["value"]
    got = await told(inbox_area.announce_message(gw, "signal_bob", "Bob", "hi", "$w2"))
    assert got["value"]["quiet"] is True and "work" not in got["value"]
    # A work group the owner left on mentions stays quiet, as a favourite's would.
    got = await told(
        inbox_area.announce_message(gw, "slack_u1", "#eng", "Ana: hi", "$w3", "", True))
    assert got["value"]["quiet"] is True


@pytest.mark.parametrize("text", ['{"classes": "work"}', '{"classes": ["fun"]}', "[]"])
def test_a_broken_classes_list_lets_no_kind_through(text, caplog):
    favorites.path().write_text(text)
    assert favorites.classes() == frozenset() and not favorites.passes({"work": True})
    assert any(r.levelname == "ERROR" for r in caplog.records)


# Both keys are optional now (`classes` came later), so "{}" is a valid empty file.
@pytest.mark.parametrize("text", [None, "{not json", '"x"', '{"matrix": ["signal_ana"]}'])
def test_no_file_or_a_broken_one_means_no_favourites(text, caplog):
    if text is not None:
        favorites.path().write_text(text)
    assert favorites.read() == frozenset() and not favorites.favorite("signal_ana")
    assert (text is None) != any(r.levelname == "ERROR" for r in caplog.records)

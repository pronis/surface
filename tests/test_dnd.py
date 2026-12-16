"""Do not disturb: persisted, read back, corrupt fails loudly, cockpit-only, quiets every
notice but a favourite's."""

from __future__ import annotations

import json

import pytest

from surface import dnd, favorites
from surface.config import COCKPIT, SURFACE
from surface.gateway import Gateway, _Client
from tests.test_models import config


def test_off_until_set_then_persisted_and_read_back():
    assert dnd.read() is False
    dnd.write(True)
    assert json.loads(dnd.DND_FILE.read_text()) == {"on": True, "dnd": True}
    assert dnd.read() is True
    assert not dnd.DND_FILE.with_suffix(".tmp").exists()  # renamed, not left behind
    dnd.write(False)
    assert dnd.read() is False


def test_a_file_from_before_focus_mode_keeps_its_switch():
    dnd.DND_FILE.parent.mkdir(parents=True)
    dnd.DND_FILE.write_text('{"on": true}')
    assert dnd.read() is True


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
    assert cockpit.queue.get_nowait()["value"]["quiet"] is True
    await gw.set_dnd(cockpit, False)
    while not cockpit.queue.empty():
        cockpit.queue.get_nowait()
    await gw._announce("Build done", "ok")
    assert "quiet" not in cockpit.queue.get_nowait()["value"]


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

"""Do not disturb: persisted, read back, corrupt fails loudly, cockpit-only, quiets every notice."""

from __future__ import annotations

import json

import pytest

from hai_surface import dnd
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

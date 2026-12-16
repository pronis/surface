"""Focus mode: what the gate says reaches the cockpit, a press reaches the gate, only the cockpit presses,
it silences
what do not disturb does, and a box whose gate has no switch has no such step."""

from __future__ import annotations

import asyncio
import json

import pytest

from surface import dnd, focus
from surface.config import COCKPIT, SURFACE, Config
from surface.gateway import Gateway, _Client
from surface.name import NAME

# Answers as desktop-gate.py does: the state in one JSON line, kept per activity.
GATE = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path(__file__).parent
activity = (here / "activity").read_text()
saved = here / f"{activity}.on"
if sys.argv[2:]:
    saved.write_text(sys.argv[2])
on = saved.read_text() == "on" if saved.exists() else activity == "vlc"
print(json.dumps({"on": on, "activity": activity}))
"""


@pytest.fixture
def box(tmp_path):
    """A composition root with a gate; `box.gw` reads it, `box.activity(name)` moves the user."""
    gate = tmp_path / "root" / focus.GATE
    gate.parent.mkdir(parents=True)

    class Box:
        root = tmp_path / "root"
        gw = Gateway(Config(tokens={"cockpit": "t"}, jobs_toml=str(tmp_path / "root/background/jobs.toml")))

        @staticmethod
        def install(text):
            gate.write_text(text)
            gate.chmod(0o755)

        @staticmethod
        def activity(name):
            (gate.parent / "activity").write_text(name)

    Box.install(GATE)
    Box.activity("Default")
    return Box


def frames(client):
    out = []
    while not client.queue.empty():
        out.append(client.queue.get_nowait())
    return out


async def test_it_follows_the_activity_and_a_press_stays_with_its_activity(box):
    cockpit, agent = _Client(COCKPIT), _Client(SURFACE)
    box.gw._clients |= {cockpit, agent}
    await box.gw.read_focus()
    assert frames(cockpit) == [{"type": "focus", "on": False, "activity": "Default"}]
    box.activity("vlc")
    await box.gw.read_focus()
    await box.gw.read_focus()  # nothing changed: nothing sent
    assert frames(cockpit) == [{"type": "focus", "on": True, "activity": "vlc"}]
    box.activity("Default")
    assert await box.gw.set_focus(cockpit, True) == {"on": True, "activity": "Default"}
    box.activity("vlc")
    assert await box.gw.set_focus(cockpit, False) == {"on": False, "activity": "vlc"}
    box.activity("Default")
    await box.gw.read_focus()
    assert box.gw.focus == {"on": True, "activity": "Default"}
    assert frames(agent) == []


async def test_it_silences_notifications_and_whatever_reads_the_dnd_file(box):
    cockpit = _Client(COCKPIT)
    box.gw._clients.add(cockpit)

    async def quiet():
        frames(cockpit)
        await box.gw._announce("Build done", "ok")
        return frames(cockpit)[0]["value"].get("quiet", False)

    def silent():
        return json.loads(dnd.DND_FILE.read_text())["on"]

    await box.gw.read_focus()
    assert not await quiet() and not silent()
    box.activity("vlc")
    await box.gw.read_focus()
    assert await quiet() and silent()
    assert box.gw.dnd is False and dnd.read() is False  # a restart here does not turn it into the box-wide switch
    box.activity("Default")
    await box.gw.read_focus()
    assert not await quiet() and not silent()


async def test_the_button_s_three_steps_leave_nothing_behind(box):
    cockpit = _Client(COCKPIT)
    await box.gw.read_focus()
    await box.gw.set_dnd(cockpit, True)
    await box.gw.set_focus(cockpit, True)
    assert (box.gw.dnd, box.gw.focus["on"]) == (False, True) and json.loads(dnd.DND_FILE.read_text())["on"]
    await box.gw.set_focus(cockpit, False)
    assert (box.gw.dnd, box.gw.focus["on"]) == (False, False) and not json.loads(dnd.DND_FILE.read_text())["on"]
    # Do not disturb set at home, then off pressed in an activity that was in focus: off means off.
    await box.gw.set_dnd(cockpit, True)
    box.activity("vlc")
    await box.gw.read_focus()
    await box.gw.set_focus(cockpit, False)
    assert box.gw.dnd is False


async def test_only_the_cockpit_sets_it(box):
    with pytest.raises(PermissionError):
        await box.gw.set_focus(_Client(SURFACE), False)
    with pytest.raises(ValueError):
        await box.gw.set_focus(_Client(COCKPIT), "off")
    assert box.gw.focus is None


# Before the switch existed the gate read a hook event from stdin whatever its arguments, and said nothing.
@pytest.mark.parametrize("gate", [None, "#!/bin/sh\ncat >/dev/null\n"])
async def test_a_box_without_the_switch_has_no_button_until_its_gate_updates(box, gate, monkeypatch):
    if gate is None:
        (box.root / focus.GATE).unlink()
    else:
        box.install(gate)
    monkeypatch.setattr(focus, "TIMEOUT_S", 5)
    monkeypatch.setattr(focus, "RECHECK_S", 0.05)
    monkeypatch.setattr(focus.shutil, "which", lambda name: None)  # no Plasma: the watch ends once it has the switch
    watching = asyncio.create_task(focus.watch(box.gw))
    await asyncio.sleep(0.3)
    assert not watching.done() and box.gw.focus is None
    with pytest.raises(RuntimeError, match=f"update {NAME}"):
        await box.gw.set_focus(_Client(COCKPIT), True)
    box.install(GATE)  # the memoryfield's pull lands after surface restarted
    await asyncio.wait_for(watching, 5)
    assert box.gw.focus == {"on": False, "activity": "Default"}


async def test_a_gate_that_fails_or_hangs_is_an_error_not_off(box, monkeypatch):
    await box.gw.read_focus()
    box.install("#!/bin/sh\nexit 3\n")
    with pytest.raises(RuntimeError, match="exited 3"):
        await box.gw.set_focus(_Client(COCKPIT), True)
    box.install("#!/bin/sh\nexec sleep 30\n")
    monkeypatch.setattr(focus, "TIMEOUT_S", 0.2)
    with pytest.raises(TimeoutError):
        await box.gw.read_focus()
    assert box.gw.focus == {"on": False, "activity": "Default"}


async def test_a_change_of_activity_is_read_at_once(box, tmp_path, monkeypatch):
    """The lines are `gdbus monitor`'s own on Plasma 6.6."""
    fake = tmp_path / "bin" / "gdbus"
    fake.parent.mkdir()
    fake.write_text(f"""#!/bin/sh
echo "Monitoring signals on object /ActivityManager/Activities owned by org.kde.ActivityManager"
while [ ! -e {tmp_path}/switched ]; do sleep 0.02; done
echo "/ActivityManager/Activities: org.kde.ActivityManager.Activities.CurrentActivityChanged ('f88d6fbd',)"
exec sleep 30
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:/usr/bin:/bin")
    cockpit = _Client(COCKPIT)
    box.gw._clients.add(cockpit)
    watching = asyncio.create_task(focus.watch(box.gw))
    first = await asyncio.wait_for(cockpit.queue.get(), 5)
    box.activity("vlc")
    (tmp_path / "switched").touch()
    second = await asyncio.wait_for(cockpit.queue.get(), 5)
    watching.cancel()
    assert [first["on"], second["on"], second["activity"]] == [False, True, "vlc"]


async def test_a_page_hears_it_on_connect_only_where_the_box_has_it(box):
    sent = []

    class Connection:
        async def send(self, frame):
            sent.append(json.loads(frame))

    await box.gw._push_badges(Connection(), _Client(COCKPIT))
    assert not [f for f in sent if f["type"] == "focus"]
    await box.gw.read_focus()
    await box.gw._push_badges(Connection(), _Client(COCKPIT))
    assert [f for f in sent if f["type"] == "focus"] == [{"type": "focus", "on": False, "activity": "Default"}]

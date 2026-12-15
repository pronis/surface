"""Shut down after last activity: what is busy, the quiet clock, the minutes, the principal."""

from __future__ import annotations

import asyncio
import logging
import os
import time

import pytest

from surface import shutdown
from surface.config import COCKPIT, SURFACE
from surface.gateway import Gateway, _Client
from tests.test_models import config


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    """Never the owner's real local.env, armed record, schedule, fired day or RTC alarm."""
    monkeypatch.setattr(shutdown, "ENV_FILE", tmp_path / "local.env")
    monkeypatch.setattr(shutdown, "SCHEDULE_FILE", tmp_path / "cfg" / "shutdown.json")
    monkeypatch.setattr(shutdown, "FIRED_FILE", tmp_path / "state" / "fired.json")
    monkeypatch.setattr(shutdown, "WAKEALARM", tmp_path / "wakealarm")
    monkeypatch.setattr(shutdown, "ARMED_FILE", tmp_path / "state" / "shutdown.json")
    monkeypatch.setattr(shutdown, "POWEROFF", ("sh", "-c", f"echo off >> {tmp_path}/poweroff"))
    monkeypatch.setattr(shutdown, "POLL_S", 0.01)
    # Never the live cockpit's panes: the owner's own agents have background work.
    monkeypatch.setattr(shutdown.terminal, "background_sessions", lambda **_: [])


def test_the_minutes_come_from_local_env_and_fall_back_to_five(tmp_path):
    env = tmp_path / "local.env"
    assert shutdown.idle_minutes() == 5
    env.write_text("OPENROUTER_KEY=x\nexport PRONIS_SHUTDOWN_IDLE_MINUTES='12'\n")
    assert shutdown.idle_minutes() == 12
    env.write_text("PRONIS_SHUTDOWN_IDLE_MINUTES=soon\n")
    assert shutdown.idle_minutes() == 5
    env.write_text("PRONIS_SHUTDOWN_IDLE_MINUTES=0\n")
    assert shutdown.idle_minutes() == 5


def test_working_waiting_and_drawing_keep_the_box_up():
    now = 1000.0
    listed = [
        ("hai-claude-1", "working", now - 1),     # mid-turn
        ("hai-claude-2", "waiting", now - 600),   # a question, however long ago
        ("hai-shell-1", "", now - 2),             # no hooks, but drawing
        ("hai-claude-3", "done", now - 1),        # finished, owner scrolling it
        ("hai-claude-4", "working", now - 60),    # a Stop hook that never ran
        ("hai-shell-2", "", now - 600),           # a quiet prompt
        ("hai-omp-1", "", None),                  # no window
    ]
    assert shutdown.busy(listed, now) == ["hai-claude-1", "hai-claude-2", "hai-shell-1"]


def test_a_quiet_setup_run_keeps_the_box_up_and_a_finished_one_does_not():
    now = 1000.0
    listed = [("install-1", "", now - 600), ("install-2", "done", now - 1)]
    assert shutdown.busy(listed, now) == ["install-1"]


def test_a_hooked_agent_never_prompted_does_not_hold_by_redrawing():
    # Tabs restored in the morning and never used read `idle` (`_listed_sessions`) and
    # Claude Code redraws them once a minute: each redraw reset the quiet clock (2026-12-13).
    now = 1000.0
    listed = [("claude-1", "idle", now - 1), ("claude-2", "idle", now - 600)]
    assert shutdown.busy(listed, now) == []


def test_a_waiting_tab_stops_holding_after_the_wait_limit(tmp_path):
    now = 1000.0
    listed = [("hai-claude-1", "waiting", None)]
    waited: dict[str, float] = {}
    assert shutdown.busy(listed, now, waited=waited, wait_limit_s=3600) == ["hai-claude-1"]
    assert waited == {"hai-claude-1": now}
    assert shutdown.busy(listed, now + 3599, waited=waited, wait_limit_s=3600) == ["hai-claude-1"]
    assert shutdown.busy(listed, now + 3600, waited=waited, wait_limit_s=3600) == []
    # Background work under that tab still holds: only the wait itself expires.
    assert shutdown.busy(listed, now + 3600, ["hai-claude-1"], waited, 3600) == ["hai-claude-1"]
    # Answered, then a new prompt: its hour starts again.
    assert shutdown.busy([("hai-claude-1", "working", now + 3601)], now + 3601, waited=waited, wait_limit_s=3600)
    assert waited == {}
    assert shutdown.busy(listed, now + 3700, waited=waited, wait_limit_s=3600) == ["hai-claude-1"]
    # The limit is a setting in local.env, 60 minutes unless set.
    assert shutdown.idle_minutes(key=shutdown.WAIT_KEY, default=shutdown.DEFAULT_WAIT_MINUTES) == 60
    (tmp_path / "local.env").write_text("PRONIS_SHUTDOWN_WAITING_MINUTES=90\n")
    assert shutdown.idle_minutes(key=shutdown.WAIT_KEY, default=shutdown.DEFAULT_WAIT_MINUTES) == 90


def test_background_work_keeps_a_done_terminal_up():
    now = 1000.0
    listed = [("hai-claude-1", "done", now - 600), ("hai-claude-2", "done", now - 600)]
    assert shutdown.busy(listed, now) == []
    assert shutdown.busy(listed, now, ["hai-claude-1"]) == ["hai-claude-1"]


def test_a_subagent_counts_until_its_stop_and_expires(tmp_path):
    from surface import terminal

    (tmp_path / "%3").mkdir()
    marker = tmp_path / "%3" / "agent-1"
    marker.touch()
    now = marker.stat().st_mtime
    assert terminal.has_subagents("%3", now=now, root=tmp_path)
    assert not terminal.has_subagents("%4", now=now, root=tmp_path)
    # Its stop hook never ran: believed for a while, then not.
    assert not terminal.has_subagents("%3", now=now + terminal.SUBAGENT_MAX_S + 1, root=tmp_path)
    marker.unlink()
    assert not terminal.has_subagents("%3", now=now, root=tmp_path)


def test_the_clock_restarts_on_every_busy_reading():
    watch = shutdown.Watch()
    assert not watch.tick(0, [])  # disarmed: never
    watch.arm(0, 5)
    assert not watch.tick(10, [])
    assert not watch.tick(200, ["hai-claude-1"])
    assert not watch.tick(250, [])
    assert not watch.tick(549, [])
    assert watch.status(549)["seconds_left"] == pytest.approx(1)
    assert watch.tick(550, [])
    watch.cancel()
    assert not watch.tick(10_000, [])


def test_being_armed_survives_a_restart():
    shutdown.arm(shutdown.Watch())
    back = shutdown.Watch()
    shutdown.restore(back)
    assert back.armed_at is not None and back.minutes == 5
    shutdown.cancel(back)
    again = shutdown.Watch()
    shutdown.restore(again)
    assert again.armed_at is None


def test_an_arming_from_before_this_boot_is_dropped(monkeypatch):
    shutdown.arm(shutdown.Watch())
    monkeypatch.setattr(shutdown, "booted_at", lambda: time.time() + 60)
    back = shutdown.Watch()
    shutdown.restore(back)
    assert back.armed_at is None and not shutdown.ARMED_FILE.exists()


def test_a_failed_save_leaves_the_armed_record_whole(monkeypatch):
    shutdown.arm(shutdown.Watch())
    before = shutdown.ARMED_FILE.read_text()

    def dies(*_a, **_k):
        raise OSError("disk went away")

    monkeypatch.setattr(os, "replace", dies)
    shutdown.arm(shutdown.Watch())
    assert shutdown.ARMED_FILE.read_text() == before
    assert [p.name for p in shutdown.ARMED_FILE.parent.iterdir()] == ["shutdown.json"]


def test_a_corrupt_armed_record_is_logged_not_silently_ignored(caplog):
    shutdown.ARMED_FILE.parent.mkdir(parents=True)
    shutdown.ARMED_FILE.write_text("{half")
    back = shutdown.Watch()
    with caplog.at_level(logging.WARNING):
        shutdown.restore(back)
    assert back.armed_at is None
    assert "shutdown" in caplog.text and "shutdown.json" in caplog.text


def test_only_the_cockpit_may_arm_or_cancel():
    """Every agent in a tab holds the surface token and reaches this socket."""
    gateway = Gateway(config())
    with pytest.raises(PermissionError):
        gateway.set_shutdown(_Client(SURFACE), True)
    with pytest.raises(PermissionError):
        gateway.set_shutdown(_Client(SURFACE), False)
    assert gateway.set_shutdown(_Client(COCKPIT), True)["armed"] is True
    assert gateway.set_shutdown(_Client(COCKPIT), False)["armed"] is False


async def test_the_loop_powers_off_once_and_only_after_the_quiet(tmp_path, monkeypatch):
    """The real `run`: held while a tab works, one poweroff once all are quiet."""
    tabs = [("hai-claude-1", "working", None)]

    def listed():
        return [(n, st, time.time()) for n, st, _ in tabs]

    monkeypatch.setattr(shutdown.terminal, "_listed_sessions", listed)
    watch = shutdown.Watch()
    announced = []

    async def announce():
        announced.append(True)

    task = asyncio.create_task(shutdown.run(watch, on_poweroff=announce))
    await asyncio.sleep(0.05)
    watch.arm(time.time(), 0.2 / 60)  # 0.2s of quiet
    await asyncio.sleep(0.5)
    assert not (tmp_path / "poweroff").exists(), "powered off under a working tab"
    assert watch.busy == ["hai-claude-1"]

    tabs[:] = [("hai-claude-1", "done", None)]
    for _ in range(100):
        if (tmp_path / "poweroff").exists():
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.3)
    task.cancel()
    assert (tmp_path / "poweroff").read_text() == "off\n", "not exactly one poweroff"
    assert announced == [True]
    assert watch.armed_at is None and not shutdown.ARMED_FILE.exists()


def _times(monkeypatch, tmp_path):
    monkeypatch.setattr(shutdown, "SCHEDULE_FILE", tmp_path / "cfg" / "shutdown.json")
    monkeypatch.setattr(shutdown, "FIRED_FILE", tmp_path / "state" / "fired.json")
    monkeypatch.setattr(shutdown, "WAKEALARM", tmp_path / "wakealarm")


def test_the_scheduled_time_is_off_until_set(monkeypatch, tmp_path):
    # 2026-11-10: a 20:00 default powered off a box whose owner had set no time.
    _times(monkeypatch, tmp_path)
    assert shutdown.schedule() == {"at": None, "wake": None}
    assert shutdown.set_schedule("21:30", "07:15") == {"at": "21:30", "wake": "07:15"}
    assert shutdown.set_schedule("", "") == {"at": None, "wake": None}
    with pytest.raises(ValueError):
        shutdown.set_schedule("25:00", None)
    (tmp_path / "cfg" / "shutdown.json").write_text("{broken")
    assert shutdown.schedule()["at"] is None


def test_due_only_once_a_day_and_never_for_a_box_started_after_it():
    import datetime as dt

    day = dt.datetime(2026, 11, 10, 20, 1)
    morning = dt.datetime(2026, 11, 10, 8, 0).timestamp()
    assert shutdown.due(day, "20:00", morning, None)
    assert not shutdown.due(dt.datetime(2026, 11, 10, 19, 59), "20:00", morning, None)
    assert not shutdown.due(day, "20:00", morning, "2026-11-10")
    assert not shutdown.due(day, None, morning, None)
    assert not shutdown.due(day, "20:00", dt.datetime(2026, 11, 10, 20, 0, 30).timestamp(), None)


def test_wake_alarm_is_written_for_the_next_occurrence(tmp_path):
    import datetime as dt

    alarm = tmp_path / "wakealarm"
    alarm.write_text("")
    now = dt.datetime(2026, 11, 10, 20, 0)
    assert shutdown.set_wake("07:30", now, alarm)
    assert alarm.read_text() == str(int(dt.datetime(2026, 11, 11, 7, 30).timestamp()))
    assert not shutdown.set_wake(None, now, alarm)
    assert not shutdown.set_wake("07:30", now, tmp_path / "missing" / "wakealarm")


def test_the_scheduled_time_goes_through_the_idle_holds_then_the_tiiny_then_poweroff(
        monkeypatch, tmp_path, caplog):
    _times(monkeypatch, tmp_path)
    shutdown.set_schedule("00:00", None)  # already past today
    monkeypatch.setattr(shutdown, "booted_at", lambda: 1.0)
    order = []
    state = {"busy": True}
    monkeypatch.setattr(shutdown.terminal, "_listed_sessions",
                        lambda: [("a", "working", None)] if state["busy"] else [])

    async def off():
        order.append("tiiny")
        return ["tiiny"]

    monkeypatch.setattr(shutdown.boxes, "power_off_attached", off)
    monkeypatch.setattr(shutdown, "POWEROFF", ("sh", "-c", "echo poweroff"))
    watch = shutdown.Watch()
    monkeypatch.setattr(shutdown, "idle_minutes", lambda *_, **__: 0.0001)  # 6 ms of quiet
    caplog.set_level(logging.INFO)

    async def go():
        task = asyncio.create_task(shutdown.run(watch))
        await asyncio.sleep(0.2)
        assert watch.armed_at is not None and not order  # held by the working agent
        state["busy"] = False
        await asyncio.sleep(0.5)
        task.cancel()

    asyncio.run(go())
    assert order == ["tiiny"]
    assert "every terminal quiet" in caplog.text  # the line family's script waits for


async def test_someone_at_the_desk_holds_the_poweroff(tmp_path, monkeypatch):
    """2026-11-10: every tab quiet, the owner streaming the desktop through Moonlight,
    and the box powered off under him. Input on the desktop holds it like a working tab."""
    monkeypatch.setattr(shutdown.terminal, "_listed_sessions", lambda: [])
    monkeypatch.setattr(shutdown.terminal, "background_sessions", lambda **_: [])
    present = [True]
    monkeypatch.setattr(shutdown.desk_idle.Desk, "in_use", lambda self: present[0])
    powered = []

    async def off():
        powered.append("tiiny")
        return []

    monkeypatch.setattr(shutdown.boxes, "power_off_attached", off)
    monkeypatch.setattr(shutdown, "POWEROFF", ("true",))
    monkeypatch.setattr(shutdown, "POLL_S", 0.01)
    watch = shutdown.Watch()
    task = asyncio.create_task(shutdown.run(watch))
    await asyncio.sleep(0.05)
    watch.arm(time.time(), 0.1 / 60)
    await asyncio.sleep(0.4)
    assert not powered, "powered off under someone at the desk"
    assert watch.busy == ["desktop"]
    present[0] = False
    for _ in range(100):
        if powered:
            break
        await asyncio.sleep(0.02)
    task.cancel()
    assert powered == ["tiiny"]


def test_a_restart_drops_an_arming_from_a_schedule_now_off(monkeypatch, tmp_path):
    """2026-11-10: the old 20:00 default armed boxes whose owner set no time; the update
    that removed the default restarts the gateway, which must not re-arm it."""
    import datetime as dt
    import json

    _times(monkeypatch, tmp_path)
    monkeypatch.setattr(shutdown, "ARMED_FILE", tmp_path / "state" / "armed.json")
    monkeypatch.setattr(shutdown, "booted_at", lambda: 1.0)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "armed.json").write_text(json.dumps({"armed_at": time.time(), "minutes": 5}))
    (tmp_path / "state" / "fired.json").write_text(json.dumps({"day": dt.date.today().isoformat()}))
    watch = shutdown.Watch()
    shutdown.restore(watch)
    assert watch.armed_at is None and not (tmp_path / "state" / "armed.json").exists()
    # A box whose owner did set a time keeps the arming across the restart.
    shutdown.set_schedule("20:00", None)
    (tmp_path / "state" / "armed.json").write_text(json.dumps({"armed_at": time.time(), "minutes": 5}))
    shutdown.restore(watch)
    assert watch.armed_at is not None


async def test_what_holds_the_poweroff_is_logged_and_readable_outside(monkeypatch, caplog):
    """2026-11-13: the 20:00 shutdown waited 2.5 h on a tab parked on a permission
    prompt, and nothing on disk or in the log said which. The holders are recorded on
    every change, so `--now` (and the local model's system_status) can name them."""
    rows = [[("hai-claude-1", "waiting", None)]]
    monkeypatch.setattr(shutdown.terminal, "_listed_sessions", lambda: rows[0])
    monkeypatch.setattr(shutdown.desk_idle.Desk, "in_use", lambda self: False)
    monkeypatch.setattr(shutdown, "POWEROFF", ("true",))

    async def off():
        return []

    monkeypatch.setattr(shutdown.boxes, "power_off_attached", off)
    assert shutdown.now_state() == {"armed": False, "at": None}
    watch = shutdown.Watch()
    caplog.set_level(logging.INFO, logger=shutdown.__name__)
    task = asyncio.create_task(shutdown.run(watch))
    shutdown.arm(watch)
    await asyncio.sleep(0.2)
    state = shutdown.now_state()
    assert state["armed"] and state["held"] == ["hai-claude-1"]
    assert 0 <= state["held_for_s"] < 5
    assert [r.getMessage() for r in caplog.records].count("shutdown: held by hai-claude-1") == 1
    rows[0] = []
    await asyncio.sleep(0.2)
    task.cancel()
    assert shutdown.now_state()["held"] == []
    assert any("nothing holds it" in r.getMessage() for r in caplog.records)


async def test_an_unanswered_prompt_holds_the_poweroff_only_for_the_wait_limit(tmp_path, monkeypatch, caplog):
    """2026-11-13: a permission prompt nobody saw kept the 20:00 shutdown waiting until
    22:29. The owner's call (2026-11-14): a waiting tab gives up after an hour, a setting."""
    (tmp_path / "local.env").write_text("PRONIS_SHUTDOWN_WAITING_MINUTES=0.005\n")  # 0.3 s
    monkeypatch.setattr(shutdown.terminal, "_listed_sessions", lambda: [("hai-claude-1", "waiting", None)])
    monkeypatch.setattr(shutdown.desk_idle.Desk, "in_use", lambda self: False)

    async def off():
        return []

    monkeypatch.setattr(shutdown.boxes, "power_off_attached", off)
    caplog.set_level(logging.INFO, logger=shutdown.__name__)
    watch = shutdown.Watch()
    task = asyncio.create_task(shutdown.run(watch))
    watch.arm(time.time(), 0.1 / 60)  # 0.1 s of quiet
    await asyncio.sleep(0.15)
    assert watch.busy == ["hai-claude-1"] and not (tmp_path / "poweroff").exists()
    for _ in range(100):
        # The fake's `>>` creates the file before echo writes to it: wait for the line itself.
        if (tmp_path / "poweroff").exists() and (tmp_path / "poweroff").read_text():
            break
        await asyncio.sleep(0.02)
    task.cancel()
    assert (tmp_path / "poweroff").read_text() == "off\n"
    assert any(r.getMessage() == "shutdown: hai-claude-1 waited 0.005 min on the owner and no longer holds it"
               for r in caplog.records)


async def test_a_tmux_that_does_not_answer_holds_the_poweroff(tmp_path, monkeypatch):
    """2026-11-24: a tmux socket that stopped answering read as "no terminals", the
    reading that restarted every tab; to the idle shutdown it reads as every tab quiet."""
    answering = [False]

    def listed():
        if not answering[0]:
            raise shutdown.terminal.TerminalError("tmux did not answer: tmux: timed out")
        return []

    monkeypatch.setattr(shutdown.terminal, "_listed_sessions", listed)
    monkeypatch.setattr(shutdown.terminal, "background_sessions", lambda **_: [])
    monkeypatch.setattr(shutdown.desk_idle.Desk, "in_use", lambda self: False)
    powered = []

    async def off():
        powered.append("tiiny")
        return []

    monkeypatch.setattr(shutdown.boxes, "power_off_attached", off)
    monkeypatch.setattr(shutdown, "POWEROFF", ("true",))
    monkeypatch.setattr(shutdown, "POLL_S", 0.01)
    watch = shutdown.Watch()
    task = asyncio.create_task(shutdown.run(watch))
    await asyncio.sleep(0.05)
    watch.arm(time.time(), 0.1 / 60)
    await asyncio.sleep(0.4)
    assert not powered, "powered off while tmux could not say what its tabs were doing"
    assert watch.busy == ["terminals"]
    answering[0] = True
    for _ in range(100):
        if powered:
            break
        await asyncio.sleep(0.02)
    task.cancel()
    assert powered == ["tiiny"]

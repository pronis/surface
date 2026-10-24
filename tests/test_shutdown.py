"""Shut down after last activity: what is busy, the quiet clock, the minutes, the principal."""

from __future__ import annotations

import asyncio
import logging
import os
import time

import pytest

from hai_surface import shutdown
from hai_surface.config import COCKPIT, SURFACE
from hai_surface.gateway import Gateway, _Client
from tests.test_models import config


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    """Never the owner's real local.env or armed record."""
    monkeypatch.setattr(shutdown, "ENV_FILE", tmp_path / "local.env")
    monkeypatch.setattr(shutdown, "ARMED_FILE", tmp_path / "state" / "shutdown.json")
    monkeypatch.setattr(shutdown, "POWEROFF", ("sh", "-c", f"echo off >> {tmp_path}/poweroff"))
    monkeypatch.setattr(shutdown, "POLL_S", 0.01)
    # Never the live cockpit's panes: the owner's own agents have background work.
    monkeypatch.setattr(shutdown.terminal, "background_sessions", lambda **_: [])


def test_the_minutes_come_from_local_env_and_fall_back_to_five(tmp_path):
    env = tmp_path / "local.env"
    assert shutdown.idle_minutes() == 5
    env.write_text("OPENROUTER_KEY=x\nexport HAI_SHUTDOWN_IDLE_MINUTES='12'\n")
    assert shutdown.idle_minutes() == 12
    env.write_text("HAI_SHUTDOWN_IDLE_MINUTES=soon\n")
    assert shutdown.idle_minutes() == 5
    env.write_text("HAI_SHUTDOWN_IDLE_MINUTES=0\n")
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


def test_background_work_keeps_a_done_terminal_up():
    now = 1000.0
    listed = [("hai-claude-1", "done", now - 600), ("hai-claude-2", "done", now - 600)]
    assert shutdown.busy(listed, now) == []
    assert shutdown.busy(listed, now, ["hai-claude-1"]) == ["hai-claude-1"]


def test_a_subagent_counts_until_its_stop_and_expires(tmp_path):
    from hai_surface import terminal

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

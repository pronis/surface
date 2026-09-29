"""Shut down after last activity: what is busy, the quiet clock, the minutes, the principal."""

from __future__ import annotations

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


def test_only_the_cockpit_may_arm_or_cancel():
    """Every agent in a tab holds the surface token and reaches this socket."""
    gateway = Gateway(config())
    with pytest.raises(PermissionError):
        gateway.set_shutdown(_Client(SURFACE), True)
    with pytest.raises(PermissionError):
        gateway.set_shutdown(_Client(SURFACE), False)
    assert gateway.set_shutdown(_Client(COCKPIT), True)["armed"] is True
    assert gateway.set_shutdown(_Client(COCKPIT), False)["armed"] is False

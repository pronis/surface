"""An approval left waiting while the desk is idle runs the owner's command once per id."""

import json

import pytest

from surface import away_mail
from surface.name import NAME

ROW = {"activityType": "approval", "status": "pending", "approval_id": "a1",
       "payload": {"tool": "bash", "agent": "coder", "arguments": {"command": "rm -rf /secret-path"}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    return tmp_path


def configure(env, text):
    path = env / "config" / "pronis" / "away.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_off_without_the_owner_config(env):
    assert away_mail.command() is None
    configure(env, "approval_command = []\n")
    assert away_mail.command() is None
    configure(env, "approval_command = [\n")
    assert away_mail.command() is None
    configure(env, 'approval_command = ["/bin/mailer", "--quiet"]\n')
    assert away_mail.command() == ["/bin/mailer", "--quiet"]


def test_pending_reads_only_waiting_approvals():
    rows = {"approval-a1": ROW, "approval-a2": {**ROW, "status": "approve"},
            "run-x": {"activityType": "run", "status": "pending"}}
    assert away_mail.pending(rows) == {"a1": ("bash", "coder")}


def test_idle_desk_runs_the_command_once_after_the_wait(env):
    ran = []
    w = away_mail.Watch(run=ran.append)
    waiting = away_mail.pending({"approval-a1": ROW})
    assert w.step(waiting, True, 1000.0, ["/bin/mailer"]) == []  # just appeared
    assert w.step(waiting, True, 1000.0 + away_mail.WAIT_S - 1, ["/bin/mailer"]) == []
    assert w.step(waiting, True, 1000.0 + away_mail.WAIT_S, ["/bin/mailer"]) == ["a1"]
    assert w.step(waiting, True, 1000.0 + 5 * away_mail.WAIT_S, ["/bin/mailer"]) == []
    assert len(ran) == 1
    argv = ran[0]
    assert argv[0] == "/bin/mailer" and argv[1] == f"{NAME} approval waiting: bash"
    assert "coder" in argv[2] and "secret-path" not in " ".join(argv)
    # A restart forgets the watch, not what was sent.
    again = away_mail.Watch(run=ran.append)
    again.step(waiting, True, 5000.0, ["/bin/mailer"])
    assert again.step(waiting, True, 5000.0 + away_mail.WAIT_S, ["/bin/mailer"]) == []
    assert len(ran) == 1


@pytest.mark.parametrize("idle", [False, None])
def test_a_desk_in_use_or_unknown_runs_nothing(env, idle):
    ran = []
    w = away_mail.Watch(run=ran.append)
    waiting = away_mail.pending({"approval-a1": ROW})
    w.step(waiting, idle, 0.0, ["/bin/mailer"])
    assert w.step(waiting, idle, 10 * away_mail.WAIT_S, ["/bin/mailer"]) == []
    assert ran == []


def test_a_resolved_approval_runs_nothing_and_leaves_the_sent_list(env):
    ran = []
    w = away_mail.Watch(run=ran.append)
    w.step(away_mail.pending({"approval-a1": ROW}), False, 0.0, ["/bin/mailer"])
    assert w.step({}, True, 10 * away_mail.WAIT_S, ["/bin/mailer"]) == []
    assert ran == []
    w.step({"a1": ("bash", "coder")}, True, 0.0, ["/bin/mailer"])
    w.step({"a1": ("bash", "coder")}, True, away_mail.WAIT_S, ["/bin/mailer"])
    w.step({}, True, 2 * away_mail.WAIT_S, ["/bin/mailer"])
    assert json.loads((env / "state" / "pronis" / "away-mailed.json").read_text()) == []


def test_publish_writes_the_desk_verdict(env):
    away_mail.publish(True, 12.5)
    assert json.loads((env / "run" / "pronis" / "desk.json").read_text()) == {"idle": True, "at": 12.5}


def test_away_is_ten_minutes_without_input_not_the_desk_clock(env):
    """2026-11-13: the 60 s desk clock mailed the owner while he read the cockpit."""
    assert away_mail.away(None, away_mail.AWAY_S) is None
    assert away_mail.away(0.0, away_mail.AWAY_S) is False
    assert away_mail.away(120.0, away_mail.away_after_s()) is False  # a reader, not away
    assert away_mail.away(600.0, away_mail.away_after_s()) is True
    configure(env, 'approval_command = ["/bin/mailer"]\naway_after_s = 120\n')
    assert away_mail.away_after_s() == 120.0
    configure(env, 'away_after_s = "soon"\n')
    assert away_mail.away_after_s() == away_mail.AWAY_S

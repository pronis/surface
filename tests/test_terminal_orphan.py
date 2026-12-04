"""A tmux socket that cannot be reached is not an empty server.

2026-11-24: the socket path of the live server vanished, `list-sessions` failed,
that read as "the box was rebooted", and every tab was started again beside the
four agents still running on the orphaned server.
"""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

import pytest

from pronis_surface.terminals import records as terminal_records
from pronis_surface.terminals import table as terminal_table
from pronis_surface.terminals import tmux as terminal_tmux

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")


def _started_by_restore(monkeypatch, table) -> list[str]:
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    started: list[str] = []
    monkeypatch.setattr(terminal_tmux, "_create_session", lambda name, *a, **kw: started.append(name))
    terminal_records.restore_sessions(table, "token")
    return started


def _fake_list(monkeypatch, returncode: int, stderr: str) -> None:
    real = terminal_tmux._tmux

    def fake(*args, **kwargs):
        if args and args[0] == "list-sessions":
            return subprocess.CompletedProcess(args, returncode, "", stderr)
        return real(*args, **kwargs)

    monkeypatch.setattr(terminal_tmux, "_tmux", fake)


def test_a_list_that_failed_for_any_other_reason_restores_nothing(monkeypatch, table, caplog):
    _fake_list(monkeypatch, 124, "tmux: timed out\n")
    assert _started_by_restore(monkeypatch, table) == [], "a timeout was read as a rebooted box"
    assert "unreachable" in caplog.text
    with pytest.raises(terminal_table.TerminalError):
        terminal_tmux._list_sessions()


def test_no_server_on_the_socket_still_restores_the_records(monkeypatch, table):
    _fake_list(monkeypatch, 1, "no server running on /tmp/tmux-1000/hai\n")
    assert _started_by_restore(monkeypatch, table) == ["hai-cat-1"]


def _socket_path() -> Path:
    return Path(os.environ["TMUX_TMPDIR"]) / f"tmux-{os.getuid()}" / terminal_tmux.TMUX_SOCKET


def test_a_server_whose_socket_was_unlinked_is_found_again_not_replaced(monkeypatch, table):
    out = terminal_tmux._tmux("new-session", "-d", "-s", "hai-cat-1", "sleep 300")
    assert out.returncode == 0, out.stderr
    pid = int(terminal_tmux._tmux("display-message", "-p", "#{pid}").stdout)
    try:
        _socket_path().unlink()

        assert "hai-cat-1" in terminal_tmux._list_sessions(), "the live server was not recovered"
        assert int(terminal_tmux._tmux("display-message", "-p", "#{pid}").stdout) == pid
        assert _started_by_restore(monkeypatch, table) == [], "a second server's worth of tabs started"
    finally:
        os.kill(pid, signal.SIGKILL)


def test_a_listing_that_failed_for_another_reason_is_not_an_empty_box(monkeypatch):
    monkeypatch.setattr(terminal_tmux, "_tmux", lambda *a, **k: subprocess.CompletedProcess(a, 124, "", "tmux: timed out\n"))
    with pytest.raises(terminal_tmux.TmuxUnreachable):
        terminal_tmux._listed_sessions()
    monkeypatch.setattr(terminal_tmux, "_tmux", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "no server running on /tmp/x/hai\n"))
    assert terminal_tmux._listed_sessions() == []

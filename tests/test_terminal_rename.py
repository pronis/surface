"""The cockpit's tmux server moves from socket `hai` to `cockpit`, its tabs from `hai-claude-1` to `claude-1` (plan F5).

A box takes this code before its setup run: its gateway must keep reaching the server an
older surface started, with every tab in it, until setup ends that server; then the next
page restores the recorded tabs on the new socket under their plain names.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from surface.terminals import records as terminal_records
from surface.terminals import tmux as terminal_tmux

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")


@pytest.fixture
def old_socket(monkeypatch) -> str:
    """The test's own socket stands for `cockpit`; this one, beside it, for the old `hai`."""
    old = f"{terminal_tmux.TMUX_SOCKET}-old"
    monkeypatch.setattr(terminal_tmux, "OLD_SOCKETS", {terminal_tmux.TMUX_SOCKET: old})
    yield old
    subprocess.run(["tmux", "-L", old, "kill-server"], capture_output=True, timeout=5)


def _old_server(old: str, *names: str) -> None:
    """Sessions an older surface started: the old socket, the old names."""
    for name in names:
        subprocess.run(["tmux", "-L", old, "-f", "/dev/null", "new-session", "-d", "-s", name, "sleep 600"],
                       check=True, timeout=5)


def test_the_default_socket_is_cockpit_and_the_old_one_is_the_older_name():
    assert terminal_tmux.OLD_SOCKETS == {"cockpit": "hai"}


def test_both_spellings_are_ours_and_the_plain_one_is_minted():
    for name, key, n in [("claude-1", "claude", "1"), ("hai-claude-1", "claude", "1"),
                         ("omp-hai-12", "omp-hai", "12"), ("hai-omp-hai-12", "omp-hai", "12"), ("install-3", "install", "3")]:
        m = terminal_tmux.SESSION_RE.match(name)
        assert m and (m["key"], m["n"]) == (key, n), name
    for name in ["claude", "hai-claude", "Claude-1", "claude-1\n", "claude-x"]:
        assert not terminal_tmux.SESSION_RE.match(name), name
    assert terminal_tmux.plain_name("hai-claude-hai-4") == "claude-hai-4"
    assert terminal_tmux.plain_name("claude-4") == "claude-4"
    # A number taken under either spelling is skipped, so restoring `hai-claude-1` as `claude-1` never collides.
    assert terminal_tmux._next_name("claude", {"hai-claude-1": "/", "claude-2": "/", "hai-omp-3": "/"}) == "claude-3"


def test_the_socket_is_the_old_one_only_while_its_server_listens_and_ours_does_not(old_socket):
    folder = Path(os.environ["TMUX_TMPDIR"]) / f"tmux-{os.getuid()}"
    assert terminal_tmux.socket_name() == terminal_tmux.TMUX_SOCKET, "a fresh box starts on the new socket"
    _old_server(old_socket, "hai-claude-1")
    assert (folder / old_socket).exists()
    assert terminal_tmux.socket_name() == old_socket
    subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "-f", "/dev/null", "new-session", "-d", "-s", "x-1", "sleep 600"],
                   check=True, timeout=5)
    assert terminal_tmux.socket_name() == terminal_tmux.TMUX_SOCKET, "once ours is up, the old one is never asked"


def test_a_test_socket_never_falls_back_to_an_old_one(old_socket, monkeypatch):
    _old_server(old_socket, "hai-cat-1")
    monkeypatch.setattr(terminal_tmux, "OLD_SOCKETS", {"cockpit": old_socket})
    assert terminal_tmux.socket_name() == terminal_tmux.TMUX_SOCKET


def test_an_orphaned_old_server_is_still_the_one_asked(old_socket):
    """Its file removed, the old server still listens (2026-11-24): the gateway must revive it, never start ours."""
    _old_server(old_socket, "hai-cat-1")
    (Path(os.environ["TMUX_TMPDIR"]) / f"tmux-{os.getuid()}" / old_socket).unlink()
    assert terminal_tmux.socket_name() == old_socket
    assert list(terminal_tmux._list_sessions()) == ["hai-cat-1"], "revived on the old socket"


def test_the_switch_keeps_the_old_tabs_then_restores_them_under_plain_names(old_socket, table, tmp_path):
    """The journey: code pulled, old server still up; setup ends it; the next page brings the tabs back."""
    _old_server(old_socket, "hai-cat-1", "hai-cat-2")
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    terminal_records._remember("hai-cat-2", {"key": "cat", "cwd": "/tmp"})
    omp = terminal_records.STATE_DIR / "omp" / "hai-cat-2"
    omp.mkdir(parents=True)
    (omp / "kept.jsonl").write_text("{}\n")

    # Before setup: the gateway lists, and so keeps, the tabs on the old server.
    assert sorted(terminal_tmux._list_sessions()) == ["hai-cat-1", "hai-cat-2"]
    assert terminal_records.restore_sessions(table, "token") == [], "a live server is never restored over"
    assert terminal_tmux._next_name("cat", terminal_tmux._list_sessions()) == "cat-3"

    # Setup's switch ends the old server; the records stay.
    subprocess.run(["tmux", "-L", old_socket, "kill-server"], check=True, timeout=5)
    deadline = time.monotonic() + 5  # the server stops listening as it exits, after kill-server returns
    while terminal_tmux.socket_name() != terminal_tmux.TMUX_SOCKET and time.monotonic() < deadline:
        time.sleep(0.02)
    assert terminal_tmux.socket_name() == terminal_tmux.TMUX_SOCKET, "tmux leaves its socket file; no listener is no server"

    assert sorted(terminal_records.restore_sessions(table, "token")) == ["cat-1", "cat-2"]
    assert sorted(terminal_tmux._list_sessions()) == ["cat-1", "cat-2"]
    assert sorted(terminal_records._records()) == ["cat-1", "cat-2"]
    assert (terminal_records.STATE_DIR / "omp" / "cat-2" / "kept.jsonl").exists() and not omp.exists()
    # A second connect finds a live server and does nothing.
    assert terminal_records.restore_sessions(table, "token") == []


def test_an_old_record_whose_plain_name_is_taken_keeps_its_name(table, monkeypatch):
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    terminal_records._remember("cat-1", {"key": "cat", "cwd": "/tmp"})
    started: list[str] = []
    monkeypatch.setattr(terminal_tmux, "_create_session", lambda name, *a, **kw: started.append(name))
    terminal_records.restore_sessions(table, "token")
    assert sorted(started) == ["cat-1", "hai-cat-1"]
    assert sorted(terminal_records._records()) == ["cat-1", "hai-cat-1"]

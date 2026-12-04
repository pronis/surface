"""Opening a folder or a file from the terminal panel: the path the page sends is held to
the home, and the editor is the owner's setting, then Zed, then the desktop default.

No test reaches the desktop: `desktop.launch` is replaced by a recorder, except in the
one that proves the launch leaves through a fake `systemd-run` on a PATH of our own."""

from __future__ import annotations

import asyncio
import os
import time

import pytest

from pronis_surface import desktop
from pronis_surface.terminals import serve as terminal_serve
from tests.support.terminal_kit import FakeConnection

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home with a repo, one file in it, and a launch that only records."""
    root = tmp_path / "home"
    (root / "repo/src").mkdir(parents=True)
    (root / "repo/src/app.py").write_text("print('hi')\n")
    monkeypatch.setattr(terminal_serve, "BROWSE_ROOT", root)
    launched: list[list[str]] = []
    monkeypatch.setattr(desktop, "launch", launched.append)
    monkeypatch.delenv("HAI_EDITOR", raising=False)
    monkeypatch.setattr(desktop, "_path_env", lambda: str(tmp_path / "no-bin"))
    return root, launched


def test_a_folder_under_the_home_opens_in_the_file_manager(home):
    root, launched = home
    answer = terminal_serve._open_on_desktop({"open_dir": str(root / "repo")})
    assert answer == {"opened": str(root / "repo")}
    assert launched == [["xdg-open", str(root / "repo")]]


@pytest.mark.parametrize("msg", [
    {"open_dir": "/etc"},
    {"open_dir": "repo"},                       # relative: never read against the gateway's cwd
    {"open_dir": "~nobody-here"},
    {"open_dir": "{root}/repo/../.."},
    {"open_dir": "{root}/repo/src/app.py"},     # a file is not a folder
    {"open_file": "/etc/passwd"},
    {"open_file": "{root}/repo/src"},           # a folder is not a file
    {"open_file": "{root}/repo/src/gone.py"},
    {"open_file": "{root}/escape"},             # a link out of the home
])
def test_anything_but_the_right_kind_under_the_home_is_refused(home, msg):
    root, launched = home
    (root / "escape").symlink_to("/etc/passwd")
    msg = {k: v.format(root=root) for k, v in msg.items()}
    answer = terminal_serve._open_on_desktop(msg)
    assert set(answer) == {"error"}, answer
    assert launched == []


def test_a_file_opens_at_its_line_in_the_editor_setting(home, monkeypatch):
    root, launched = home
    monkeypatch.setenv("HAI_EDITOR", "kate --line {line} {path}")
    path = root / "repo/src/app.py"
    terminal_serve._open_on_desktop({"open_file": str(path), "line": 12})
    # A line that is no line is dropped, never passed on.
    for line in ("12; rm -rf ~", True, -3, 10**9):
        terminal_serve._open_on_desktop({"open_file": str(path), "line": line})
    assert launched == [["kate", "--line", "12", str(path)]] + [["kate", "--line", "1", str(path)]] * 4


def test_without_a_setting_zed_then_the_desktop_default(home, tmp_path):
    root, launched = home
    path = root / "repo/src/app.py"
    terminal_serve._open_on_desktop({"open_file": str(path), "line": 7})
    assert launched[-1] == ["xdg-open", str(path)]
    bin_dir = tmp_path / "no-bin"
    bin_dir.mkdir()
    (bin_dir / "zed").write_text("#!/bin/sh\n")
    (bin_dir / "zed").chmod(0o755)
    terminal_serve._open_on_desktop({"open_file": str(path), "line": 7})
    terminal_serve._open_on_desktop({"open_file": str(path)})
    assert launched[-2:] == [[str(bin_dir / "zed"), f"{path}:7"], [str(bin_dir / "zed"), str(path)]]


def test_a_braced_name_in_the_path_is_not_substituted(tmp_path, monkeypatch):
    monkeypatch.setenv("HAI_EDITOR", "ed +{line} {path}")
    odd = tmp_path / "{line}.txt"
    assert desktop.editor_argv(odd, 3) == ["ed", "+3", str(odd)]


async def test_the_socket_answers_open_and_refusal(home):
    root, launched = home
    conn = FakeConnection({"open_dir": str(root / "repo")}, {"open_file": "/etc/passwd"})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", {}))
    assert (await conn.wait_for("opened"))["opened"] == str(root / "repo")
    assert "not under the home" in (await conn.wait_for("error"))["error"]
    conn.hang_up()
    await served
    assert launched == [["xdg-open", str(root / "repo")]]


def test_the_launch_leaves_through_a_scope_of_its_own(tmp_path, monkeypatch):
    """Under hai-surface.service's cgroup the editor would die with every restart of the unit."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "argv"
    # Written aside, then renamed: the poll below must never see the file before its lines.
    (bin_dir / "systemd-run").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {record}.part && mv {record}.part {record}\n')
    (bin_dir / "systemd-run").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    desktop.launch(["zed", "/x.py:3"])
    deadline = time.monotonic() + 5
    while not record.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    argv = record.read_text().splitlines()
    assert argv[:2] == ["--user", "--scope"] and argv[-3:] == ["--", "zed", "/x.py:3"]

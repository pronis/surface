"""A cockpit tab started or joined from another terminal (Zed's): the launch goes through
the cockpit's own socket, over a real websocket, and lands in the project folder.

No test reaches the owner's cockpit: the server here is `terminal_serve.serve` on a free
port, behind the same token check as the gateway, on a tmux socket of the test's own."""

from __future__ import annotations

import pytest
import websockets

from pronis_surface.terminals import project_tab
from pronis_surface.terminals import serve as terminal_serve
from pronis_surface.terminals import table as terminal_table
from pronis_surface.terminals import tmux as terminal_tmux
from tests.support.terminal_kit import PWD_TABLE

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")

SECRET = "cockpit-test-secret"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home with two projects, a launcher table, and a cockpit token store of its own."""
    root = tmp_path / "home"
    for name in ("repo/src", "other"):
        (root / name).mkdir(parents=True)
    monkeypatch.setattr(terminal_serve, "BROWSE_ROOT", root)
    monkeypatch.setenv("HAI_CLAUDE_PROJECTS", str(tmp_path / ".claude-projects"))
    monkeypatch.setenv("HAI_OMP_SESSIONS", str(tmp_path / ".omp-sessions"))
    monkeypatch.setattr(terminal_serve, "_usage", (float("-inf"), []))
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / "cockpit").write_text(SECRET + "\n")
    monkeypatch.setenv("HAI_TOKEN_DIR", str(tokens))
    (tmp_path / "terminals.toml").write_text(PWD_TABLE)
    return root, terminal_table.load_table(tmp_path / "terminals.toml")


async def _cockpit(table, monkeypatch):
    """The `/terminal` path with the gateway's refusal of a wrong token."""
    async def handler(connection):
        if connection.request.headers.get("x-hai-token") != SECRET:
            await connection.close(1008, "unauthorized")
            return
        await terminal_serve.serve(connection, "token", table)

    server = await websockets.serve(handler, "127.0.0.1", 0)
    monkeypatch.setenv("HAI_SURFACE_PORT", str(next(iter(server.sockets)).getsockname()[1]))
    return server


async def test_new_starts_the_tab_in_the_project_and_it_outlives_the_client(home, monkeypatch):
    root, table = home
    server = await _cockpit(table, monkeypatch)
    try:
        name = await project_tab._open("pwd", root / "repo")
    finally:
        server.close()
        await server.wait_closed()
    assert name.startswith("hai-pwd-")
    # The socket is gone; the session goes on, in the project, for the cockpit and Zed alike.
    assert name in terminal_tmux._list_sessions()
    assert project_tab.tabs_in(root / "repo") == [(name, str(root / "repo"))]
    assert project_tab.tabs_in(root / "other") == []
    assert project_tab.attach_argv(name)[:3] == ["tmux", "-L", terminal_tmux.TMUX_SOCKET]
    assert project_tab.attach_argv(name)[-2:] == ["-t", f"={name}"]


async def test_a_folder_outside_the_home_and_an_unknown_launcher_are_refused(home, tmp_path, monkeypatch):
    root, table = home
    server = await _cockpit(table, monkeypatch)
    try:
        with pytest.raises(RuntimeError, match="only under the home"):
            await project_tab._open("pwd", tmp_path)
        with pytest.raises(RuntimeError, match="not in terminals.toml"):
            await project_tab._open("rm-everything", root / "repo")
    finally:
        server.close()
        await server.wait_closed()
    assert not terminal_tmux._list_sessions()


async def test_without_the_cockpit_token_nothing_launches(home, monkeypatch, tmp_path):
    root, table = home
    (tmp_path / "tokens" / "cockpit").write_text("wrong\n")
    server = await _cockpit(table, monkeypatch)
    try:
        with pytest.raises(websockets.ConnectionClosed):
            await project_tab._open("pwd", root / "repo")
    finally:
        server.close()
        await server.wait_closed()
    assert not terminal_tmux._list_sessions()


def test_attach_with_no_tab_there_says_so(home, capsys):
    root, _ = home
    assert project_tab.main(["attach", str(root / "other")]) == 1
    assert "No cockpit tab is open" in capsys.readouterr().out


def test_bad_usage_is_refused():
    assert project_tab.main([]) == 2
    assert project_tab.main(["new"]) == 2
    assert project_tab.main(["launch", "claude"]) == 2


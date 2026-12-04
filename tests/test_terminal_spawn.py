"""`terminal.spawn`: a cockpit tab that starts on a task, asked for by the engine.

The launchers are stand-ins that write their own argv to a file, so what these tests
read is what a real agent would have been started with. tmux is real, on a socket of
its own (`_tmux_test_socket`)."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pronis_surface.config import Config
from pronis_surface.gateway import Gateway
from pronis_surface.terminals import records as terminal_records
from pronis_surface.terminals import serve as terminal_serve
from pronis_surface.terminals import spawn as terminal_spawn
from pronis_surface.terminals import table as terminal_table
from pronis_surface.terminals import tmux as terminal_tmux
from tests.fakes import chat_source, dream_toml
from tests.support.terminal_kit import FakeConnection

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")

AGENT = '"/bin/sh", "-c", \'printf "%s\\\\0" "$@" > "$ARGV_OUT"; sleep 30\', "sh"'
HOOK = '"--hook=/somewhere/omp_state_hook.js"'
TASK = "fix the bug\n\x1b[201~ in  parser\x07" + "x" * 5000


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home of our own, with a project in it and a directory outside it."""
    (tmp_path / "home" / "project").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.setattr(terminal_serve, "BROWSE_ROOT", tmp_path / "home")
    return tmp_path / "home"


@pytest.fixture
def table(tmp_path, monkeypatch):
    """Two agents that take a task, and two launchers that never do."""
    rows = []
    for key in ("claude", "omp"):
        out = tmp_path / f"{key}.argv"
        extra = f", {HOOK}" if key == "omp" else ""
        rows.append(f'[terminals.{key}]\ntitle = "{key} title"\nargv = [{AGENT}{extra}]\n'
                    f'cwd = "/tmp"\nenv = {{ ARGV_OUT = "{out}" }}\n')
    for key in ("doctor", "cat"):
        rows.append(f'[terminals.{key}]\nargv = ["/bin/cat"]\ncwd = "/tmp"\n')
    path = tmp_path / "terminals.toml"
    path.write_text("\n".join(rows))
    monkeypatch.setenv("HAI_SURFACE_TERMINALS", str(path))
    return terminal_table.load_table(path)


def argv_of(tmp_path, key) -> list[str]:
    """What the stand-in agent was started with, once it has written it."""
    path = tmp_path / f"{key}.argv"
    for _ in range(100):
        if path.exists() and path.stat().st_size:
            break
        time.sleep(0.05)
    assert path.exists(), f"{key} never wrote its argv"
    return path.read_bytes().decode().split("\0")[:-1]


def ask(table, launcher="claude", cwd="/", task=TASK, **kw):
    kw.setdefault("token", "t")
    kw.setdefault("dream_toml", None)
    kw.setdefault("on_launch", None)
    return terminal_spawn.spawn(table, launcher, cwd, task, **kw)


def nothing_started() -> None:
    assert terminal_tmux._list_sessions() == {}, "a refused spawn started a tab"
    assert terminal_records._records() == {}, "a refused spawn left a record"


@pytest.mark.parametrize("launcher", ["doctor", "cat", "bash", "../claude", ["claude"], None])
def test_a_launcher_that_takes_no_task_is_refused_with_the_allowed_list(table, home, launcher):
    reply = ask(table, launcher, cwd=str(home / "project"))
    assert reply["allowed"] == ["claude", "omp"] == terminal_records.launchers_taking_prefill(table)
    assert "spawn_error" in reply and "spawned" not in reply
    nothing_started()


def test_a_cwd_outside_the_home_or_not_a_directory_is_refused(table, home, tmp_path, monkeypatch):
    monkeypatch.chdir(home)  # "project" would resolve inside home if a relative path were taken
    (home / "link").symlink_to(tmp_path / "elsewhere")
    (home / "file").write_text("x")
    for cwd in (tmp_path / "elsewhere", home / ".." / "elsewhere", home / "link", home / "gone",
                home / "file", "project", "", None, 7):
        reply = ask(table, cwd=str(cwd) if cwd is not None and not isinstance(cwd, int) else cwd)
        assert "spawn_error" in reply, cwd
    nothing_started()


@pytest.mark.parametrize("task", ["", "   \n\t ", "\x1b\x07", None, ["a"]])
def test_an_empty_task_is_refused(table, home, task):
    assert "spawn_error" in ask(table, cwd=str(home / "project"), task=task)
    nothing_started()


@pytest.mark.parametrize("key", ["claude", "omp"])
def test_the_argv_ends_with_the_lead_in_and_the_cleaned_task(table, home, tmp_path, key):
    reply = ask(table, key, cwd=str(home / "project"))
    assert reply == {"spawned": f"hai-{key}-1", "title": f"{key} title"}
    last = argv_of(tmp_path, key)[-1]
    cleaned = terminal_tmux.clean_prefill(TASK, terminal_spawn.SPAWN_TASK_MAX)
    assert last == terminal_spawn.SPAWN_LEAD_IN + cleaned
    assert len(cleaned) == terminal_spawn.SPAWN_TASK_MAX == 4000 and terminal_tmux.PREFILL_MAX == 700
    assert last.startswith(terminal_spawn.SPAWN_LEAD_IN + "fix the bug [201~ in parser x") and last.isprintable()


@pytest.mark.parametrize("task", ["--dangerously-skip-permissions", "@/etc/passwd", "-p x"])
def test_a_task_never_starts_a_flag_or_a_file(table, home, tmp_path, task):
    ask(table, "omp", cwd=str(home / "project"), task=task)
    assert argv_of(tmp_path, "omp")[-1] == terminal_spawn.SPAWN_LEAD_IN + task


def test_the_argv_is_the_clicks_plus_the_task_the_dial_included(table, home, tmp_path, unsafe_unlocked):
    dial = dream_toml(tmp_path / "dream.toml", "experimental")
    ask(table, "claude", cwd=str(home / "project"), task="go", dream_toml=dial)
    argv = argv_of(tmp_path, "claude")
    assert argv[:2] == ["--session-id", terminal_records._records()["hai-claude-1"]["session_id"]]
    assert argv[2:] == [terminal_tmux.SKIP_PERMISSIONS_FLAG, terminal_spawn.SPAWN_LEAD_IN + "go"]


def test_the_stored_record_never_holds_the_task(table, home, tmp_path):
    ask(table, "claude", cwd=str(home / "project"), task="a secret errand")
    ask(table, "omp", cwd=str(home / "project"), task="a secret errand")
    argv_of(tmp_path, "claude")
    stored = terminal_records._records()
    assert sorted(stored) == ["hai-claude-1", "hai-omp-1"]
    assert all(set(r) <= {"key", "cwd", "session_id"} for r in stored.values())
    assert "secret errand" not in terminal_records._host_records_file().read_text()


def test_a_spawn_fires_the_launch_trail(table, home):
    seen: list[str] = []
    ask(table, "omp", cwd=str(home / "project"), on_launch=seen.append)
    ask(table, "doctor", cwd=str(home / "project"), on_launch=seen.append)
    assert seen == ["omp"]


# ---- through the gateway ---------------------------------------------------------------


def gateway(tmp_path) -> Gateway:
    tokens = {"cockpit": "c", "gateway": "g", "omp": "o", "surface": "s", "claude-code": "k"}
    return Gateway(Config(tokens=tokens, session_log=str(tmp_path / "log.sqlite"),
                          dream_toml=dream_toml(tmp_path / "dream.toml", "assistant")),
                   chat=chat_source([]))


async def send_as(tmp_path, principal, **message) -> list[dict]:
    from pronis_surface.gateway import _Client

    conn, gw = FakeConnection(), gateway(tmp_path)
    await gw._dispatch(conn, _Client(principal), json.dumps({"type": "terminal.spawn", **message}))
    send_as.launched = [json.loads(r[0]).get("name") for r in
                        gw.log._conn.execute("SELECT payload FROM events").fetchall()]
    return conn.frames


ASK = {"launcher": "omp", "task": "do it"}


@pytest.mark.parametrize("principal", ["gateway", "cockpit"])
async def test_the_engine_and_the_cockpit_get_a_bare_reply_and_the_tab_row_updates(
        table, home, tmp_path, principal):
    page = FakeConnection()
    terminal_serve._CONNECTIONS.add(page)
    try:
        frames = await send_as(tmp_path, principal, cwd=str(home / "project"), **ASK)
    finally:
        terminal_serve._CONNECTIONS.discard(page)
    assert frames == [{"spawned": "hai-omp-1", "title": "omp title"}]
    assert [s["name"] for s in page.of_type("sessions")[0]["sessions"]] == ["hai-omp-1"]
    assert send_as.launched.count("terminal.launched") == 1, "the launch left no trail"


@pytest.mark.parametrize("principal", ["omp", "surface", "claude-code"])
async def test_an_agents_token_is_refused_and_nothing_launches(table, home, tmp_path, principal):
    frames = await send_as(tmp_path, principal, cwd=str(home / "project"), **ASK)
    assert [(f["name"], f["value"]["type"]) for f in frames] == [("refused", "terminal.spawn")]
    nothing_started()


async def test_a_launcher_refused_over_the_socket_names_the_allowed_ones(table, home, tmp_path):
    (frame,) = await send_as(tmp_path, "gateway", launcher="doctor", cwd=str(home), task="x")
    assert frame["allowed"] == ["claude", "omp"] and "spawn_error" in frame
    nothing_started()


async def test_a_table_that_cannot_load_is_an_error_reply(table, home, tmp_path, monkeypatch):
    monkeypatch.setenv("HAI_SURFACE_TERMINALS", str(tmp_path / "missing.toml"))
    (frame,) = await send_as(tmp_path, "gateway", cwd=str(home), **ASK)
    assert "spawn_error" in frame and frame["allowed"] == []


# ---- the listing the engine reads -----------------------------------------------------------


def listed(env: dict[str, str] | None) -> list[dict]:
    import os

    src = Path(terminal_records.__file__).resolve().parents[2]
    run = subprocess.run(
        [sys.executable, "-m", "pronis_surface.terminals.records", "--launchers"],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, "PYTHONPATH": str(src), **(env or {})},
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_the_places_listing_is_the_folders_the_cockpit_row_pins(tmp_path):
    """The engine's `code` tool offers a tab the folders the owner's folder row pins."""
    import os

    (tmp_path / "proj").mkdir()
    (tmp_path / "favorites.json").write_text(json.dumps(
        {"places": [str(tmp_path / "proj"), str(tmp_path / "gone"), "/etc"]}))
    src = Path(terminal_records.__file__).resolve().parents[2]
    run = subprocess.run(
        [sys.executable, "-m", "pronis_surface.terminals.records", "--places"],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, "PYTHONPATH": str(src), "HOME": str(tmp_path),
             "HAI_FAVORITES_FILE": str(tmp_path / "favorites.json")},
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == [str(tmp_path / "proj")]


def test_the_listing_is_exactly_the_launchers_that_take_a_prefill(table, tmp_path):
    out = listed({"HAI_SURFACE_TERMINALS": str(tmp_path / "terminals.toml")})
    assert out and out == [{"key": "claude", "title": "claude title"},
                           {"key": "omp", "title": "omp title"}]
    assert [o["key"] for o in out] == terminal_records.launchers_taking_prefill(table)


def test_the_shipped_listing_is_the_cockpits_ask_setting(monkeypatch):
    monkeypatch.delenv("HAI_SURFACE_TERMINALS", raising=False)
    shipped = terminal_table.load_table()
    frame = terminal_serve._launchers_frame(shipped, terminal_table.DEFAULT_TABLE)["launchers"]
    want = [f["key"] for f in frame if f["prefill"]]
    assert want, "the shipped table offers no launcher for a task"
    out = listed({"HAI_SURFACE_TERMINALS": str(terminal_table.DEFAULT_TABLE)})
    assert [o["key"] for o in out] == want


# ---- the doctor's row: each agent launcher's program starts -----------------------------------


def launcher_table(tmp_path, programs: dict[str, str | None]) -> dict:
    """claude/omp/omp-hai on stand-in programs: a script body, or None for one not installed."""
    rows = []
    for key, name in (("claude", "fake-claude"), ("omp", "fake-omp"), ("omp-hai", "fake-omp")):
        body = programs[name]
        path = tmp_path / name
        if body is not None:
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
        extra = f", {HOOK}" if key.startswith("omp") else ""
        rows.append(f'[terminals.{key}]\ntitle = "{key}"\nargv = ["{path}"{extra}]\ncwd = "/tmp"\n')
    table_path = tmp_path / "terminals.toml"
    table_path.write_text("\n".join(rows))
    return terminal_table.load_table(table_path)


def test_every_launcher_program_answering_is_one_ok_line(tmp_path):
    table = launcher_table(tmp_path, {"fake-claude": "echo claude 2.1", "fake-omp": "echo omp/18"})
    state, line = terminal_records.check_launchers(table)
    assert state == "up", line
    assert line == (f"{tmp_path}/fake-claude claude 2.1 (claude); "
                    f"{tmp_path}/fake-omp omp/18 (omp, omp-hai)")


def test_a_missing_program_names_every_tab_it_breaks_first(tmp_path):
    table = launcher_table(tmp_path, {"fake-claude": "echo claude 2.1", "fake-omp": None})
    state, line = terminal_records.check_launchers(table)
    assert state == "missing"
    assert line.startswith(f"{tmp_path}/fake-omp: not installed where the cockpit looks, "
                           "so the omp, omp-hai tabs cannot open; "), line
    assert line.endswith("claude 2.1 (claude)")


def test_a_program_that_fails_to_start_is_not_ok_with_its_own_words(tmp_path):
    table = launcher_table(tmp_path, {"fake-claude": "echo 'bun: not found' >&2; exit 127",
                                      "fake-omp": "echo omp/18"})
    state, line = terminal_records.check_launchers(table)
    assert state == "broken"
    assert line.startswith(f"{tmp_path}/fake-claude: {tmp_path}/fake-claude --version exit 127 "
                           "bun: not found, so the claude tabs cannot start"), line


def test_the_check_runs_from_the_command_line_with_its_exit_status(tmp_path):
    import os

    launcher_table(tmp_path, {"fake-claude": "exit 1", "fake-omp": "echo omp/18"})
    src = Path(terminal_records.__file__).resolve().parents[2]
    run = subprocess.run(
        [sys.executable, "-m", "pronis_surface.terminals.records", "--check"],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, "PYTHONPATH": str(src), "HAI_SURFACE_TERMINALS": str(tmp_path / "terminals.toml")},
    )
    assert run.returncode == 1 and run.stdout.count("\n") == 1 and "fake-claude" in run.stdout, run


def test_a_broken_program_outranks_a_missing_one(tmp_path):
    """Missing is an optional companion never added; an installed one failing to start is a fault."""
    table = launcher_table(tmp_path, {"fake-claude": "exit 1", "fake-omp": None})
    state, line = terminal_records.check_launchers(table)
    assert state == "broken"
    assert line.startswith(f"{tmp_path}/fake-claude: "), line


def test_only_missing_programs_exit_3_from_the_command_line(tmp_path):
    import os

    launcher_table(tmp_path, {"fake-claude": None, "fake-omp": "echo omp/18"})
    src = Path(terminal_records.__file__).resolve().parents[2]
    run = subprocess.run(
        [sys.executable, "-m", "pronis_surface.terminals.records", "--check"],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, "PYTHONPATH": str(src), "HAI_SURFACE_TERMINALS": str(tmp_path / "terminals.toml")},
    )
    assert run.returncode == 3 and "fake-claude: not installed" in run.stdout, run

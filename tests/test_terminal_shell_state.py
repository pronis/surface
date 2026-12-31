"""A shell tab's dot: working, waiting or done read from the kernel, against a real shell in a real tmux."""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

import pytest

from surface.terminals import serve as terminal_serve
from surface.terminals import table as terminal_table
from surface.terminals import tmux as terminal_tmux

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")

NAME = "shell-1"


class Shell:
    def __init__(self, table):
        self.table = table
        terminal_tmux._create_session(NAME, table["shell"], "token", "/tmp", 80, 24, key="shell")
        self.until(lambda s: "$" in terminal_tmux._pane_screen(NAME), "a prompt")

    def tab(self):
        [s] = terminal_serve._sessions_frame(self.table)["sessions"]
        return s

    def until(self, want, what):
        deadline = time.monotonic() + 10
        while not want(tab := self.tab()):
            assert time.monotonic() < deadline, f"never {what}: {tab}\n{terminal_tmux._pane_screen(NAME)}"
            time.sleep(0.05)
        return tab

    def state(self, state):
        return self.until(lambda s: s["state"] == state, state or "without a state")

    def keys(self, *keys):
        terminal_tmux._tmux("send-keys", "-t", f"={NAME}:", *keys)

    def run(self, line):
        self.keys("-l", line)
        self.keys("Enter")


@pytest.fixture
def shell(tmp_path, monkeypatch):
    monkeypatch.setenv("PRONIS_TERMINAL_SHELL", "1")
    path = tmp_path / "terminals.toml"
    path.write_text('[terminals.shell]\nargv = ["bash", "--norc", "--noprofile"]\nenv = { PS1 = "$ " }\n')
    return Shell(terminal_table.load_table(path))


def test_a_command_reads_working_then_done_once(shell, monkeypatch):
    fresh = shell.tab()
    assert (fresh["state"], fresh["shells"]) == ("", False), "nothing was run yet"
    shell.run("sleep 30")
    shell.state("working")
    # A command that prints nothing is still running, however long it takes.
    with monkeypatch.context() as quiet:
        quiet.setattr(terminal_tmux, "_stamp", lambda _text: 1.0)
        assert shell.tab()["state"] == "working"
    shell.keys("C-c")
    first = shell.state("done")
    assert first["since"].isdigit() and shell.tab()["since"] == first["since"], "one finish, one stamp"
    shell.run("sleep 30")
    shell.state("working")
    shell.keys("C-c")
    assert int(shell.state("done")["since"]) > int(first["since"]), "a second finish is a new one"


@pytest.mark.parametrize("line", ["sh -c 'read x; sleep 30'", "sh -c 'stty -echo; read x; stty echo; sleep 30'",
                                  "sh -c '(read x < /dev/tty); sleep 30'"])
def test_a_command_asking_for_a_line_or_a_password_waits_until_answered(shell, line):
    shell.run(line)
    shell.state("waiting")
    shell.keys("Enter")
    shell.state("working")


def test_a_pipeline_reading_its_pipe_or_a_socket_is_not_asking(shell):
    shell.run("sleep 30 | cat")
    shell.state("working")
    for _ in range(5):
        assert shell.tab()["state"] == "working"
        time.sleep(0.05)
    shell.keys("C-c")
    shell.state("done")
    shell.run("python3 -c 'import socket; s = socket.create_server((\"127.0.0.1\", 0));"
              " c = socket.create_connection(s.getsockname()); print(\"up\"); c.recv(1)'")
    shell.until(lambda s: "\nup" in terminal_tmux._pane_screen(NAME), "listening")
    time.sleep(0.2)
    assert shell.tab()["state"] == "working"


def test_a_quiet_full_screen_program_has_no_dot(shell, monkeypatch):
    shell.run("sh -c 'stty raw; sleep 30'")
    shell.state("working")
    monkeypatch.setattr(terminal_tmux, "ACTIVE_WITHIN_S", -1.0)
    shell.state("")


def test_a_background_job_is_flagged_and_a_stopped_one_is_not(shell, monkeypatch):
    shell.run("sleep 30 &")
    shell.until(lambda s: "[1]" in terminal_tmux._pane_screen(NAME), "started")
    assert shell.tab()["shells"] is False, "a prompt's own short-lived helper looks the same at first"
    monkeypatch.setattr(terminal_tmux, "JOB_MIN_S", 0.0)
    tab = shell.until(lambda s: s["shells"], "flagged")
    assert tab["state"] == "done"
    shell.run("kill -STOP %1")
    shell.until(lambda s: not s["shells"], "clear of the stopped job")


@pytest.mark.parametrize("line", ["sleep 30; sleep 31", "echo a spec | sleep 30; sleep 31"])
def test_an_agent_in_the_shell_speaks_only_while_it_runs(shell, line):
    def option(name, value):
        terminal_tmux._tmux("set-option", "-p", "-t", f"={NAME}:", name, value)

    def says(state):
        option(terminal_tmux.STATE_AT_OPTION, str(time.time_ns()))
        option(terminal_tmux.STATE_OPTION, state)

    shell.run(line)
    shell.state("working")
    time.sleep(0.05)  # the kernel dates a process to its clock tick
    says("waiting")
    assert shell.state("waiting")["plain"] is False
    # A gateway that never looked at this tab before (an update) believes it too.
    option(terminal_tmux.SHELL_STATE_OPTION, "")
    assert shell.tab()["state"] == "waiting"
    # The next command follows at once, with no look at the prompt between.
    pane = terminal_tmux._tmux("display-message", "-p", "-t", f"={NAME}:", "#{pane_pid}").stdout.strip()
    os.killpg(int(terminal_tmux._stat(pane, Path("/proc"))[1][5]), signal.SIGTERM)
    assert shell.until(lambda s: s["state"] == "working", "past the agent's word")["plain"] is True


def test_a_program_name_cut_inside_a_letter_is_read(shell, tmp_path):
    program = tmp_path / ("\u00e9" * 8)
    # A script of that name, not a renamed `sleep`: Ubuntu's Rust coreutils refuse to run under another name.
    program.write_text("#!/bin/sh\nsleep 30\n")
    program.chmod(0o755)
    shell.run(str(program))
    shell.state("working")


def test_a_wait_is_dated_from_the_question(shell, tmp_path):
    go = tmp_path / "go"
    shell.run(f"sh -c 'until [ -e {go} ]; do sleep 0.05; done; read x'")
    working = shell.state("working")
    go.touch()
    assert int(shell.state("waiting")["since"]) > int(working["since"])


def test_a_script_run_by_a_shell_program_keeps_no_dot(tmp_path, monkeypatch):
    """`sh -c` is a launcher's fixed script, not a prompt anyone types at."""
    path = tmp_path / "terminals.toml"
    path.write_text('[terminals.fixed]\nargv = ["sh", "-c", "sleep 30; true"]\n')
    table = terminal_table.load_table(path)
    terminal_tmux._create_session("fixed-1", table["fixed"], "token", "/tmp", 80, 24, key="fixed")
    [tab] = terminal_serve._sessions_frame(table)["sessions"]
    assert (tab["state"], tab["shells"]) == ("", False)

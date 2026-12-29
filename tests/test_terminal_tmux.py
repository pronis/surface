"""What the tmux layer must keep true: one environment per pane, states read
honestly, held messages answered only in their own pane."""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from pathlib import Path

import pytest

from surface.terminals import clipboard as terminal_clipboard
from surface.terminals import serve as terminal_serve
from surface.terminals import table as terminal_table
from surface.terminals import tmux as terminal_tmux
from tests.support.terminal_kit import (
    HELD_BODY,
    HELD_SCREEN,
    HELD_SCREEN_2,
    FakeConnection,
    _env_file,
    _fixture_table,
    _held_pane,
    _launched,
    _pane,
    _until,
    _wait_for,
)

REAL_DESKTOP_VARS = terminal_tmux.DESKTOP_VARS  # conftest empties it for every test

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")


@pytest.mark.real_scope
def test_the_tmux_server_runs_outside_this_process_cgroup(table):
    """The one thing that keeps a terminal alive across `systemctl restart`.

    A tmux server forked straight from the gateway sits in
    `pronis-surface.service`'s cgroup, and systemd kills that whole cgroup when the
    unit stops — which is how a restart took six live sessions with it on
    2026-09-17. The first session therefore starts inside a systemd scope, and
    what this asserts is the consequence: the server is in a cgroup of its own,
    not in the one this process is in.
    """
    probe = subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet", "true"],
        capture_output=True, timeout=10,
    )
    if probe.returncode != 0:
        pytest.skip("no usable systemd user manager here")
    terminal_tmux._create_session("hai-cat-1", table["cat"], "token", "/tmp", 80, 24, key="cat")
    pid = terminal_tmux._tmux("display-message", "-p", "#{pid}").stdout.strip()
    server = open(f"/proc/{pid}/cgroup").read()
    assert ".scope" in server, f"the server is not in a scope of its own: {server}"
    assert server != open("/proc/self/cgroup").read(), "the server shares this cgroup"


def test_a_launcher_missing_on_this_box_is_refused_with_its_name(table):
    """tmux exec's a multi-word argv itself and keeps the dead pane blank, so a
    program not installed here opened as an empty tab with no message (omp-door
    on a second box, 2026-11-11). The launch is refused, naming the program."""
    spec = {**table["cat"], "argv": ["omp-not-installed-here", "--profile", "door"]}
    with pytest.raises(terminal_table.TerminalError, match="omp-not-installed-here is not installed") as err:
        terminal_tmux._create_session("hai-cat-1", spec, "token", "/tmp", 80, 24, key="cat")
    assert err.value.install is None
    assert "hai-cat-1" not in terminal_tmux._list_sessions()


async def test_a_missing_omp_tab_offers_its_companion_install(table, tmp_path, monkeypatch):
    """omp is a composition companion app, so the refusal frame names it for the tab's
    Install button; the program is looked for in every USER_BIN directory."""
    monkeypatch.setattr(terminal_tmux, "USER_BIN", (tmp_path / "nothing-here",))
    # Not /usr/bin: a box may carry omp there (Omarchy's oh-my-pi package does).
    monkeypatch.setenv("PATH", str(tmp_path / "nothing-here"))
    table["omp"] = {**table["cat"], "argv": ["omp", "--profile", "door"]}
    conn = FakeConnection({"launch": "omp", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    refused = await conn.wait_for("error")
    assert refused["install"] == "omp"
    assert "omp is not installed" in refused["error"]
    conn.hang_up()
    await served
    # Found once it sits in a directory the tabs search (a mise shim on a second box).
    shims = tmp_path / "shims"
    shims.mkdir()
    (shims / "omp").write_text("#!/bin/sh\nsleep 5\n")
    (shims / "omp").chmod(0o755)
    monkeypatch.setattr(terminal_tmux, "USER_BIN", (shims,))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # tmux itself
    conn = FakeConnection({"launch": "omp", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for("started")
    conn.hang_up()
    await served


async def test_a_session_carries_the_title_and_state_its_agent_set(table):
    """A tab is named by what the program inside says it is doing — Claude Code
    titles its pane with the task — and marked by what its hooks say it is
    doing. tmux's own default title is the host name, which names nothing, so
    until a program sets one there is no title at all."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]
    [session] = terminal_serve._sessions_frame(table)["sessions"]
    assert (session["task"], session["state"]) == ("", "")

    # Both are written from inside the pane, never through this socket, and
    # the page still has to hear of them.
    terminal_tmux._tmux("select-pane", "-t", name, "-T", "✳ Fix the tab row")
    terminal_tmux._tmux("set-option", "-p", "-t", name, terminal_tmux.STATE_OPTION, "waiting")
    async with asyncio.timeout(5):
        while not any(s["state"] == "waiting"
                      for f in conn.of_type("sessions") for s in f["sessions"]):
            await asyncio.sleep(0.05)
    [session] = conn.of_type("sessions")[-1]["sessions"]
    assert session["task"] == "✳ Fix the tab row"

    # A value no hook writes is not a state the page is handed.
    terminal_tmux._tmux("set-option", "-p", "-t", name, terminal_tmux.STATE_OPTION, "<b>pwned</b>")
    [session] = terminal_serve._sessions_frame(table)["sessions"]
    assert session["state"] == ""

    conn.hang_up()
    await served


def test_a_done_agent_with_a_command_still_running_is_flagged(tmp_path):
    """A finished agent that left a command in the background (a watch loop, a
    dev server) keeps its tab's unread green. The pane program here stands in
    for the agent: a shell child is such a command, a plain `sleep` child is
    the shape of an MCP server and must not count."""
    table_path = tmp_path / "terminals.toml"
    table_path.write_text(
        '[terminals.bg]\nargv = ["/bin/sh", "-c", '
        '"sh -c \'sleep 31.5; true\' & sleep 32.5 & exec sleep 60"]\ncwd = "/tmp"\n'
    )
    table = terminal_table.load_table(table_path)
    name = "hai-bg-1"
    terminal_tmux._create_session(name, table["bg"], "token", "/tmp", 80, 24, key="bg")

    def session():
        [s] = terminal_serve._sessions_frame(table)["sessions"]
        return s

    pane = terminal_tmux._tmux("display-message", "-p", "-t", name, "#{pane_pid}").stdout.strip()
    deadline = time.time() + 5
    while not terminal_tmux.runs_shell(pane):
        assert time.time() < deadline, "the pane's shell child never appeared"
        time.sleep(0.05)
    # Only a done agent is flagged: a working one runs commands as its job.
    terminal_tmux._tmux("set-option", "-p", "-t", name, terminal_tmux.STATE_OPTION, "working")
    assert session()["shells"] is False
    terminal_tmux._tmux("set-option", "-p", "-t", name, terminal_tmux.STATE_OPTION, "done")
    assert session()["shells"] is True

    # By pid, never `pkill -f`: that pattern matches whatever shell ran pytest.
    [shell] = subprocess.run(["pgrep", "-P", pane, "-x", "sh"], capture_output=True,
                             text=True).stdout.split()
    subprocess.run(["pkill", "-P", shell])
    os.kill(int(shell), 15)
    deadline = time.time() + 5
    while session()["shells"]:
        assert time.time() < deadline, "a finished command still reads as running"
        time.sleep(0.05)
    subprocess.run(["pkill", "-P", pane])


async def test_the_tmux_config_leaves_no_key_that_could_start_a_second_thing(table):
    """The allowlist is only worth what tmux's own keys leave of it: a bound
    prefix opens a new window running a shell, and nothing on the socket would
    ever see it. The shipped config is what closes that, so assert on a server
    started exactly the way `terminal.py` starts one."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]

    # The mouse is bound back gesture by gesture (terminal.tmux.conf). Each
    # binding may only scroll, select or forward: every verb that could start
    # a process — run-shell, a shell `if-shell` without -F, new-window,
    # split-window, respawn, a pipe out of copy mode, a prompt — is absent.
    bound = terminal_tmux._tmux("list-keys").stdout.splitlines()
    assert bound, "the mouse bindings did not load"
    allowed = {"bind-key", "-T", "root", "copy-mode", "if-shell", "-F",
               "send-keys", "-M", "-X", "-N", "3", "-e", "{", "}", "Up", "Down",
               "cancel", "scroll-up", "scroll-down-and-cancel", "begin-selection",
               "copy-selection-and-cancel", ";", "WheelUpPane", "WheelDownPane",
               "MouseDrag1Pane", "MouseDragEnd1Pane", "Any"}
    for line in bound:
        words = [w for w in line.replace(";", " ; ").split() if not w.startswith('"#{')]
        assert set(words) <= allowed, f"a binding can do more than scroll or select: {line}"
    for option in ("prefix", "prefix2"):
        value = terminal_tmux._tmux("show-options", "-g", option).stdout.strip()
        assert value.endswith("None"), f"{option} is set: {value!r}"

    # The session really is up, so the emptiness above is a live server's
    # answer and not a config that failed to load and took the keys with it.
    assert name in terminal_tmux._list_sessions()

    # A one-shot launcher (doctor) is only readable because the
    # pane outlives it: without remain-on-exit the session dies with the
    # program and the tab closes on the last line it printed.
    assert terminal_tmux._tmux(
        "show-options", "-wg", "remain-on-exit"
    ).stdout.strip() == "remain-on-exit on"

    conn.hang_up()
    await served


async def test_every_pane_gets_its_own_environment_and_no_other_panes(tmp_path):
    """tmux builds a pane from the server's environment, which is whatever the
    first session's client had: a variable meant for a later session never
    reached it, and the first one's token reached every session after it. A
    server is started by one launcher here and a second is checked against it."""
    table = _fixture_table(tmp_path)
    table["plain"]["token_env"] = "LEAKED_TOKEN"
    first, first_served, _ = await _launched(table, "plain", token="first-secret")
    second, second_served, _ = await _launched(table, "classic")
    env = await _until(lambda: _env_file(tmp_path, "classic"))
    got = subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "show-environment", "-g"],
                         capture_output=True, text=True).stdout
    assert "first-secret" not in got, "a launcher's token is in the server's environment"
    assert "TUI_LOG" not in got
    assert env, "the second session's table environment never reached its pane"
    for conn, served in ((first, first_served), (second, second_served)):
        conn.hang_up()
        await served


async def test_a_server_older_than_the_rename_hands_its_settings_on_under_the_new_names(tmp_path, monkeypatch):
    """A cockpit server started before the rename holds the gateway's settings as
    `HAI_X` in its own environment, and every pane is built from it; nothing reads
    that name any more. The next pane finds each as `PRONIS_X`, and a `PRONIS_X`
    the server already holds keeps its value."""
    # Run from a cockpit tab, the suite inherits the live values, which the server would keep.
    for name in ("PRONIS_JOURNAL_DIR", "PRONIS_WEATHER_LAT"):
        monkeypatch.delenv(name, raising=False)
    table = _fixture_table(tmp_path)
    first, first_served, _ = await _launched(table, "plain")
    sock = ["tmux", "-L", terminal_tmux.TMUX_SOCKET, "set-environment", "-g"]
    subprocess.run([*sock, "HAI_JOURNAL_DIR", "/old/journal"], check=True)
    subprocess.run([*sock, "HAI_WEATHER_LAT", "1.5"], check=True)
    subprocess.run([*sock, "PRONIS_WEATHER_LAT", "2.5"], check=True)
    conn, served, _ = await _launched(table, "classic")
    shown = subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "show-environment", "-g"],
                           capture_output=True, text=True, check=True).stdout.splitlines()
    assert "PRONIS_JOURNAL_DIR=/old/journal" in shown, shown
    assert "PRONIS_WEATHER_LAT=2.5" in shown and "PRONIS_WEATHER_LAT=1.5" not in shown, shown
    for c, s in ((first, first_served), (conn, served)):
        c.hang_up()
        await s


async def test_a_pane_gets_the_clipboard_shim_and_never_the_display(tmp_path, monkeypatch):
    """A pane that holds DISPLAY can run `xclip -o` on what was copied in another app while
    the cockpit is in the background. It gets the shim first on its PATH and the shim's
    socket instead, on a server started with the display in its own environment too
    (tmux hands a pane the server's global environment, so that is stripped as well)."""
    table = _fixture_table(tmp_path)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"):
        monkeypatch.setenv(name, "leaked-" + name)
    monkeypatch.setattr(terminal_tmux, "DESKTOP_VARS", REAL_DESKTOP_VARS)
    monkeypatch.setattr(terminal_tmux, "_desktop_env", lambda: {"DISPLAY": ":77", "XAUTHORITY": "/tmp/xauth-test"})
    first, first_served, _ = await _launched(table, "plain")
    conn, served, _ = await _launched(table, "classic")
    env = await _until(lambda: _env_file(tmp_path, "classic"))
    assert (env["DISPLAY"], env["XAUTHORITY"], env["WAYLAND_DISPLAY"]) == ("", "", ""), env
    assert env["PRONIS_CLIPBOARD_SOCKET"] == str(terminal_clipboard.socket_path()), env
    # Claude Code refuses a clicked link before running anything when it sees neither a display nor this.
    assert env["BROWSER"] == "xdg-open", env
    path = _pane_path(tmp_path, "classic")
    assert path.split(os.pathsep)[0] == str(terminal_clipboard.SHIM_DIR), path
    for c, s in ((first, first_served), (conn, served)):
        c.hang_up()
        await s


async def test_a_test_pane_never_gets_the_live_clipboard_socket(tmp_path):
    """With no socket named, a pane falls back to the running cockpit's own, which writes the
    fixture's text to the owner's real clipboard whenever the cockpit window is in focus."""
    conn, served, _ = await _launched(_fixture_table(tmp_path), "classic")
    env = await _until(lambda: _env_file(tmp_path, "classic"))
    given = Path(env["PRONIS_CLIPBOARD_SOCKET"])
    live = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/pronis-{os.getuid()}") / "pronis-clipboard.sock"
    assert given.name and given != live and not given.exists(), given
    conn.hang_up()
    await served


async def test_a_display_the_old_server_will_not_drop_is_warned_about(tmp_path, monkeypatch, caplog):
    """A server older than the guard holds DISPLAY globally; if tmux refuses to drop it, the owner's log says so."""
    table = _fixture_table(tmp_path)
    monkeypatch.setattr(terminal_tmux, "DESKTOP_VARS", REAL_DESKTOP_VARS)
    first, first_served, _ = await _launched(table, "plain")
    real = terminal_tmux._tmux

    def refusing(*args, **kwargs):
        if args[:1] == ("set-environment",):
            return subprocess.CompletedProcess(args, 1, "", "unknown variable")
        return real(*args, **kwargs)

    monkeypatch.setattr(terminal_tmux, "_tmux", refusing)
    conn, served, _ = await _launched(table, "classic")
    assert "could not drop DISPLAY from the server's environment: unknown variable" in caplog.text
    for c, s in ((first, first_served), (conn, served)):
        c.hang_up()
        await s


async def test_PRONIS_TAB_DISPLAY_gives_panes_the_desktop_again(tmp_path, monkeypatch):
    """The documented opt-out for a box that launches GUI programs from a pane: the display
    is back, the shim is not, and the clipboard guard no longer covers that pane."""
    table = _fixture_table(tmp_path)
    monkeypatch.setenv("PRONIS_TAB_DISPLAY", "1")
    monkeypatch.delenv("PRONIS_CLIPBOARD_SOCKET")  # the server would hand it on; this pane never copies
    monkeypatch.setattr(terminal_tmux, "_desktop_env", lambda: {"DISPLAY": ":77", "XAUTHORITY": "/tmp/xauth-test"})
    conn, served, _ = await _launched(table, "classic")
    env = await _until(lambda: _env_file(tmp_path, "classic"))
    assert env["DISPLAY"] == ":77" and env["XAUTHORITY"] == "/tmp/xauth-test", env
    assert env["PRONIS_CLIPBOARD_SOCKET"] == "", env
    assert str(terminal_clipboard.SHIM_DIR) not in _pane_path(tmp_path, "classic")
    conn.hang_up()
    await served


def _pane_path(tmp_path, mode) -> str:
    return (tmp_path / f"{mode}.log.env.path").read_text()


def test_the_desktop_is_read_from_the_user_manager_over_the_boot_environment(
    tmp_path, monkeypatch
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "systemctl"
    fake.write_text("#!/bin/sh\necho HOME=/x\necho DISPLAY=:9\necho XAUTHORITY=/tmp/a\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(terminal_tmux, "DESKTOP_VARS", REAL_DESKTOP_VARS)
    monkeypatch.setenv("DISPLAY", ":0-stale")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert terminal_tmux._desktop_env() == {"DISPLAY": ":9", "XAUTHORITY": "/tmp/a"}


async def test_the_wheel_reaches_a_program_that_asked_for_the_mouse(tmp_path):
    """Claude Code's fullscreen renderer scrolls its own conversation, so the
    wheel must arrive as the SGR report the page's xterm sends — and never as
    arrow keys, which Claude Code reads as prompt history."""
    table = _fixture_table(tmp_path)
    conn, served, name = await _launched(table, "fullscreen")
    await conn.wait_for_text("FULLSCREEN READY")
    conn.push({"input": "\x1b[<64;10;10M\x1b[<65;10;10M"})
    log = tmp_path / "fullscreen.log"
    got = await _until(lambda: b"\x1b[<65;" in log.read_bytes() and log.read_bytes())
    assert b"\x1b[<64;" in got and b"\x1b[A" not in got and b"\x1bOA" not in got, got
    assert _pane(name, "#{pane_in_mode}") == "0", "the wheel put a mouse program in copy mode"
    conn.hang_up()
    await served


async def test_a_drag_in_a_mouse_program_is_its_copy_and_reaches_the_page(tmp_path):
    """Claude Code copies its own selection on release and says so with an
    OSC 52; tmux must pass that up to the page, which is the clipboard."""
    table = _fixture_table(tmp_path)
    conn, served, name = await _launched(table, "fullscreen")
    await conn.wait_for_text("FULLSCREEN READY")
    conn.push({"input": "\x1b[<0;3;5M\x1b[<32;9;5M\x1b[<0;9;5m"})
    seen = await conn.wait_for_text("\x1b]52;")
    import base64 as b64
    payload = seen.split("\x1b]52;", 1)[1].split(";", 1)[1].split("\x07", 1)[0].split("\x1b", 1)[0]
    assert b64.b64decode(payload).decode() == "fixture-selection-text"
    conn.hang_up()
    await served


async def test_the_wheel_scrolls_history_on_the_normal_screen_and_typing_leaves_it(tmp_path):
    """A program on the normal screen has its scrollback in tmux: the first
    notch already scrolls, scrolling back down to the bottom leaves history,
    a key leaves it too — and the program never sees an arrow key."""
    table = _fixture_table(tmp_path)
    conn, served, name = await _launched(table, "classic")
    await conn.wait_for_text("CLASSIC READY")
    conn.push({"input": "\x1b[<64;10;10M"})
    assert await _until(lambda: _pane(name, "#{scroll_position}") not in ("", "0"))
    conn.push({"input": "\x1b[<65;10;10M" * 5})
    await _until(lambda: _pane(name, "#{pane_in_mode}") == "0")
    conn.push({"input": "\x1b[<64;10;10M"})
    await _until(lambda: _pane(name, "#{pane_in_mode}") == "1")
    conn.push({"input": "x"})
    await _until(lambda: _pane(name, "#{pane_in_mode}") == "0")
    conn.push({"input": "typed"})
    log = tmp_path / "classic.log"
    got = await _until(lambda: b"typed" in log.read_bytes() and log.read_bytes())
    assert b"\x1b[A" not in got and b"\x1b[<" not in got, got
    conn.hang_up()
    await served


async def test_a_drag_on_the_normal_screen_copies_to_the_page(tmp_path):
    """No program owns the mouse there, so tmux selects, and the release hands
    the text to the page as OSC 52 — the page's only way to the clipboard."""
    table = _fixture_table(tmp_path)
    conn, served, name = await _launched(table, "classic")
    await conn.wait_for_text("CLASSIC READY")
    # One event per write, the way the page's xterm sends a drag: tmux drops
    # the copy's OSC 52 for a client with a redraw still pending, so a whole
    # drag arriving in one read (no human does that) copies to tmux alone.
    for event in ("\x1b[<0;1;3M", "\x1b[<32;6;3M", "\x1b[<32;14;3M", "\x1b[<0;14;3m"):
        conn.push({"input": event})
        await asyncio.sleep(0.15)
    seen = await conn.wait_for_text("\x1b]52;")
    import base64 as b64
    payload = seen.split("\x1b]52;", 1)[1].split(";", 1)[1].split("\x07", 1)[0].split("\x1b", 1)[0]
    assert b64.b64decode(payload).decode().startswith("history line"), payload
    assert _pane(name, "#{pane_in_mode}") == "0", "the copy left the pane in copy mode"
    conn.hang_up()
    await served


def _process(proc, pid, comm, *, children=(), ticks=(0, 0, 0, 0), state="S"):
    (proc / pid / "task" / pid).mkdir(parents=True, exist_ok=True)
    (proc / pid / "task" / pid / "children").write_text(" ".join(children))
    rest = [state] + ["0"] * 10 + [str(t) for t in ticks] + ["0"] * 5
    (proc / pid / "stat").write_text(f"{pid} ({comm}) {' '.join(rest)}\n")


def test_a_command_counts_only_while_it_spends_cpu(tmp_path, monkeypatch):
    """A server left under an agent held an armed shutdown off all day (2026-11-06)."""
    pane = "hai-claude-1\t%1\t10\t0\tdone\n"
    monkeypatch.setattr(
        terminal_tmux, "_tmux", lambda *_: subprocess.CompletedProcess([], 0, stdout=pane, stderr="")
    )
    _process(tmp_path, "10", "claude", children=["20"])
    _process(tmp_path, "20", "zsh", children=["30"], ticks=(1, 1, 0, 0))
    _process(tmp_path, "30", "python3", ticks=(50, 50, 0, 0))
    seen = {}

    def read():
        return terminal_tmux.background_sessions(now=0.0, seen=seen, proc=tmp_path, root=tmp_path)

    assert read() == ["hai-claude-1"], "a command with no reading yet was not counted"
    assert seen == {"%1": 102}
    assert read() == [], "an idle server held the box up"

    _process(tmp_path, "30", "python3", ticks=(52, 53, 0, 0))
    assert read() == ["hai-claude-1"], "a grandchild spending CPU was not seen"

    _process(tmp_path, "30", "python3", ticks=(52, 53, 0, 0), state="Z")
    _process(tmp_path, "20", "zsh", state="Z")
    assert read() == [] and seen == {}, "a finished command stayed"


def test_active_sessions_sees_output_and_not_a_session_sitting_quiet():
    """tmux's own `session_activity` does not move with output (measured
    2026-09-12) — `window_activity` does, and that difference is the whole
    reason the avatar can tell a coding turn from a prompt waiting for input.

    tmux reports that stamp in whole seconds, so up to a second of the window
    is lost to truncation alone: the window here is two seconds, which still
    leaves the quiet session (2.5s old) outside it. A one-second window failed
    whenever the read fell late in a second, and more often on a loaded box.
    """
    terminal_tmux._tmux(
        "new-session", "-d", "-s", "hai-omp-1",
        "sh", "-c", "while true; do echo tick; sleep 0.1; done",
    )
    terminal_tmux._tmux("new-session", "-d", "-s", "hai-omp-2", "sleep", "30")
    time.sleep(2.5)

    active = terminal_tmux.active_sessions(within_s=2.0)

    assert "hai-omp-1" in active, "a window writing output is the busy signal"
    assert "hai-omp-2" not in active, "a quiet session must not pin the orb to working"


def test_a_fresh_agent_tab_drawing_before_its_first_prompt_is_not_working():
    """SessionStart reports only the session id; the first state comes with the
    first prompt. The owner typing into a fresh Claude tab redraws its window,
    and that read as a turn and lit the orb (2026-11-18)."""
    for name in ("hai-claude-1", "hai-claude-2"):
        terminal_tmux._tmux(
            "new-session", "-d", "-s", name,
            "sh", "-c", "while true; do echo tick; sleep 0.1; done",
        )
        terminal_tmux._tmux("set-option", "-p", "-t", name, "@hai_session", "abc")
    terminal_tmux._tmux("set-option", "-p", "-t", "hai-claude-2", "@hai_state", "working")
    time.sleep(0.5)

    assert terminal_tmux.active_sessions(within_s=2.0) == ["hai-claude-2"]


def test_active_sessions_reads_the_stamp_and_ignores_what_is_not_ours(monkeypatch):
    """The parse, with no timing in it: only our own session names count, a
    stamp tmux could not print is skipped rather than raising, and the cutoff
    is exclusive of anything older than the window."""
    listing = "hai-omp-1\t1000\nhai-omp-2\t900\nsomeone-elses\t1000\nhai-omp-3\tnot-a-number\n"
    monkeypatch.setattr(terminal_tmux, "_tmux",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listing, stderr=""),
    )
    assert terminal_tmux.active_sessions(within_s=50, now=1000.0) == ["hai-omp-1"]


def test_active_sessions_is_empty_with_no_server_running():
    assert terminal_tmux.active_sessions() == []


def test_no_tmux_on_the_box_answers_instead_of_raising(monkeypatch):
    """A box with no tmux installed at all. `_tmux` promises its callers a
    `returncode` to read, so the missing binary is answered as 127 — a
    FileNotFoundError here escaped `poll_terminal_activity` into the pump
    `__main__.run` gathers and closed the gateway's own :18700 listener."""
    def no_tmux(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "tmux")

    # Undone inside the test: `subprocess` here is the same module object the
    # socket fixture's teardown calls, and it would inherit the patch.
    with monkeypatch.context() as patched:
        patched.setattr(subprocess, "run", no_tmux)
        assert terminal_tmux._tmux("list-windows").returncode == 127
        assert terminal_tmux.active_sessions() == []
        assert terminal_tmux._list_sessions() == {}


def test_argv_for_appends_the_flag_only_to_claude_at_experimental(tmp_path, monkeypatch, unsafe_unlocked):
    """Both Claude launchers follow the dial; every other launcher, and every
    other dial, gets its argv back unchanged."""
    dream_toml = tmp_path / "dream.toml"
    spec = {"argv": ["~/.local/bin/claude"]}

    dream_toml.write_text('dial = "experimental"\n')
    for key in sorted(terminal_tmux.CLAUDE_KEYS):
        assert terminal_tmux._argv_for(key, spec, str(dream_toml)) == [
            "~/.local/bin/claude", terminal_tmux.SKIP_PERMISSIONS_FLAG,
        ], f"{key} does not follow the dial"
    # Bypass is offered, never started in: the tab opens in the person's own default mode.
    assert terminal_tmux.SKIP_PERMISSIONS_FLAG == "--allow-dangerously-skip-permissions"
    # A different launcher keeps its own gate even at Experimental.
    assert terminal_tmux._argv_for("omp-door", spec, str(dream_toml)) == spec["argv"]

    dream_toml.write_text('dial = "partner"\n')
    assert terminal_tmux._argv_for("claude", spec, str(dream_toml)) == spec["argv"]

    # No dream_toml configured: never touch argv rather than guess.
    assert terminal_tmux._argv_for("claude", spec, None) == spec["argv"]


def test_a_sandboxed_launcher_runs_its_whole_argv_inside_the_tab_sandbox(monkeypatch):
    """`sandbox` names the launcher script: the agent, its resume flags and its first
    message all go after `--`. `PRONIS_TAB_SANDBOX=0` in the cockpit's own environment
    turns it off: a pane never sees that environment, so the script cannot read it."""
    monkeypatch.delenv("PRONIS_TAB_SANDBOX", raising=False)
    spec = {"argv": ["omp", "--profile", "door"], "sandbox": "/root/machine/policy/tab_sandbox.py"}
    assert terminal_tmux._argv_for("omp-door", spec, None, ["--resume", "x"], "fix it") == [
        "python3", "/root/machine/policy/tab_sandbox.py", "--", "omp", "--profile", "door", "--resume", "x", "fix it",
    ]
    assert terminal_tmux._argv_for("omp-door", {"argv": ["omp"]}, None) == ["omp"]
    monkeypatch.setenv("PRONIS_TAB_SANDBOX", "0")
    assert terminal_tmux._argv_for("omp-door", spec, None) == ["omp", "--profile", "door"]


def test_an_omp_tab_starts_the_profile_folder_this_box_holds(tmp_path, monkeypatch):
    """The launcher names `door`, but a box moves its `hai` folder only when its person runs setup:
    until then the tab starts `hai`, or omp would make an empty `door` beside it."""
    profiles = tmp_path / "omp-profiles"
    monkeypatch.setenv("PRONIS_OMP_PROFILES", str(profiles))
    spec = {"argv": ["omp", "--profile", "door", "--profile=door"]}
    (profiles / "hai").mkdir(parents=True)
    assert terminal_tmux._argv_for("omp-door", spec, None) == ["omp", "--profile", "hai", "--profile=hai"]
    (profiles / "door").mkdir()
    assert terminal_tmux._argv_for("omp-door", spec, None) == spec["argv"]
    (profiles / "hai").rmdir()
    (profiles / "hai").symlink_to("door")
    assert terminal_tmux._argv_for("omp-door", spec, None) == spec["argv"]
    assert terminal_tmux._argv_for("cloud", {"argv": ["omp", "--profile", "cloud"]}, None) == [
        "omp", "--profile", "cloud"]


def test_a_pane_left_working_by_a_hook_that_never_ran_stops_being_teal():
    """The hooks are edges: one write when a turn starts, one when it ends. An
    agent killed, or a Stop swallowed behind a background task, leaves the last
    edge unwritten and the tab teal for the rest of the day — so `working` is
    believed only while the pane is still drawing."""
    assert terminal_tmux.effective_state("working", 1000.0, now=1005.0) == "working"
    assert terminal_tmux.effective_state("working", 1000.0, now=1100.0) == "done"
    # The other two are the agent's own word about itself and expire with it:
    # a pane waiting on the owner is quiet by definition.
    assert terminal_tmux.effective_state("waiting", 1000.0, now=1100.0) == "waiting"
    assert terminal_tmux.effective_state("done", 1000.0, now=1100.0) == "done"
    # Unchanged: only what a hook writes is a state, and a pane with no stamp
    # is taken at its word rather than guessed about.
    assert terminal_tmux.effective_state("<b>pwned</b>", 1000.0, now=1000.0) == ""
    assert terminal_tmux.effective_state("working", None, now=1e9) == "working"


def test_a_setup_tab_is_working_until_its_script_ends():
    """install.sh has no hooks and prints nothing through a long download: a quiet
    minute must not turn its tab green while it still runs."""
    for state in ("", "working"):
        assert terminal_tmux.effective_state(state, 1000.0, now=1600.0, name="install-1") == "working"
    assert terminal_tmux.effective_state("waiting", 1000.0, now=1600.0, name="install-1") == "waiting"
    assert terminal_tmux.effective_state("done", 1000.0, now=1001.0, name="install-1") == "done"
    # Only setup: a shell's silence still says nothing, and an agent's still expires.
    assert terminal_tmux.effective_state("", 1000.0, now=1001.0, name="shell-1") == ""
    assert terminal_tmux.effective_state("working", 1000.0, now=1600.0, name="claude-1") == "done"


def test_a_session_that_reported_done_is_not_working_however_much_it_draws(monkeypatch):
    """What the orb is built on: output alone lit it, so the owner scrolling a
    finished agent's screen read as a coding session still going."""
    listing = (
        "hai-omp-1\t1000\tworking\n"
        "hai-omp-2\t1000\tdone\n"
        "hai-omp-3\t1000\twaiting\n"
        "hai-omp-4\t1000\t\n"
        "hai-omp-5\t900\tworking\n"
    )
    monkeypatch.setattr(terminal_tmux, "_tmux",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listing, stderr=""),
    )
    # 4 has no hooks at all — output is all there is to go on, and it counts.
    assert terminal_tmux.active_sessions(within_s=50, now=1000.0) == ["hai-omp-1", "hai-omp-4"]


def test_held_message_keys_walk_the_focus_to_the_asked_option():
    assert terminal_tmux.held_message_keys(HELD_SCREEN, "approve") == ["Down", "Enter"]
    assert terminal_tmux.held_message_keys(HELD_SCREEN, "deny") == ["Enter"]
    moved = HELD_SCREEN.replace("  ❯ Deny", "    Deny").replace("    Deliver", "  ❯ Deliver")
    assert terminal_tmux.held_message_keys(moved, "approve") == ["Enter"]
    assert terminal_tmux.held_message_keys(moved, "deny") == ["Up", "Enter"]
    # Gone from the screen, or no focus to read: nothing is typed.
    assert terminal_tmux.held_message_keys("❯ some prompt", "approve") is None
    assert terminal_tmux.held_message_keys(HELD_SCREEN.replace("❯", " "), "approve") is None
    assert terminal_tmux.held_message_keys(HELD_SCREEN, "always") is None


def test_the_held_message_is_read_off_its_dialog():
    """The card named no sender and no text, so it asked for a blind yes (2026-12-15)."""
    held = {"from": "Image #1 message display", "body": HELD_BODY}
    assert terminal_tmux.held_message(HELD_SCREEN_2) == held
    assert terminal_tmux.held_message_keys(HELD_SCREEN_2, "approve") == ["Down", "Enter"]
    # A sender that gives no name is named by its address.
    unnamed = HELD_SCREEN_2.replace(" (peer claims\n name: Image #1 message display)", "")
    assert terminal_tmux.held_message(unnamed) == {
        "from": "uds:/run/user/1000/cc-socks/1.sock", "body": HELD_BODY}
    # A dialog drawn another way, or none, is never read as an empty message.
    assert terminal_tmux.held_message(HELD_SCREEN) is None
    assert terminal_tmux.held_message("❯ some prompt") is None


#: Claude Code 2.1.311's folder-trust dialog, as `capture-pane` shows it at a tab's start.
TRUST_SCREEN = """\
 /home/someone
 Quick safety check: Is this a project you created or one you trust?
 Claude Code'll be able to read, edit, and execute files here.
 ❯ No, exit
   Yes, I trust this folder
 Enter to confirm · Esc to cancel
"""


def _trust_pane(tmp_path, screen: str) -> tuple[str, Path]:
    name, typed, shown = "hai-claude-1", tmp_path / "typed", tmp_path / "screen"
    shown.write_text(screen)
    terminal_tmux._tmux("new-session", "-d", "-s", name, "-x", "120", "-y", "20",
                        f"cat {shown}; cat > {typed}")
    return name, typed


def test_a_tab_opened_in_the_home_folder_answers_yes_to_the_trust_dialog(tmp_path):
    """Claude Code keeps home-folder trust for one session only, so every restored or
    resumed tab there stopped on this dialog, whose focus starts on "No, exit"."""
    name, typed = _trust_pane(tmp_path, TRUST_SCREEN)
    assert terminal_tmux.accept_home_trust(name, str(Path.home()), timeout=5, poll=0.05) is True
    assert _wait_for(typed) == "\x1b[B\n"


def test_the_trust_dialog_is_left_to_the_owner_outside_the_home_folder(tmp_path):
    name, typed = _trust_pane(tmp_path, TRUST_SCREEN)
    assert terminal_tmux.accept_home_trust(name, str(tmp_path), timeout=0.3, poll=0.05) is False
    name2, typed2 = "hai-claude-2", tmp_path / "typed2"
    terminal_tmux._tmux("new-session", "-d", "-s", name2, "-x", "120", "-y", "20", f"cat > {typed2}")
    assert terminal_tmux.accept_home_trust(name2, str(Path.home()), timeout=0.3, poll=0.05) is False
    time.sleep(0.3)
    assert not typed.exists() or typed.read_text() == ""
    assert not typed2.exists() or typed2.read_text() == ""

def test_approving_a_held_message_types_down_then_enter_into_its_pane(tmp_path):
    name, typed = _held_pane(tmp_path, HELD_SCREEN)
    assert terminal_tmux.answer_held_message(name, "approve") is True
    assert _wait_for(typed) == "\x1b[B\n"


def test_an_answer_goes_only_to_the_message_its_card_showed(tmp_path):
    name, typed = _held_pane(tmp_path, HELD_SCREEN_2)
    read = terminal_tmux.read_held_message(name)
    shown = read["message"]
    assert read["open"] is True and shown["body"] == HELD_BODY
    assert terminal_tmux.answer_held_message(name, "approve", {**shown, "body": "another"}) is False
    time.sleep(0.3)
    assert not typed.exists() or typed.read_text() == "", "a message nobody read was answered"
    assert terminal_tmux.answer_held_message(name, "approve", shown) is True
    assert _wait_for(typed) == "\x1b[B\n"
    assert terminal_tmux.read_held_message("not-a-cockpit-session") == {"open": False, "message": None}


def test_a_dialog_that_closed_is_not_read_as_one_still_open(monkeypatch):
    """An expired message's card stayed up with nothing left to read or answer (2026-12-15)."""
    def read(screen):
        monkeypatch.setattr(terminal_tmux, "_pane_screen", lambda name: screen)
        return terminal_tmux.read_held_message("claude-1")

    closed = {"open": False, "message": None}
    notice = HELD_SCREEN_2.split("─" * 20)[0]
    assert "Held peer message" in notice
    assert read(notice + "\n∷ A held message was dropped because nobody answered in time.\n❯ \n") == closed
    assert read("") == closed
    # Up, but not readable: drawn the older way, or behind the transcript view.
    unread = {"open": True, "message": None}
    assert read(HELD_SCREEN) == unread
    assert read(notice + "\n  dialog waiting · Showing detailed transcript · ctrl+o to toggle\n\n") == unread


def test_no_key_reaches_a_pane_the_dialog_has_left(tmp_path):
    name, typed = _held_pane(tmp_path, "Deliver? no, just a prompt\n")
    assert terminal_tmux.answer_held_message(name, "approve") is False
    assert terminal_tmux.answer_held_message("not-a-cockpit-session", "approve") is False
    time.sleep(0.3)
    assert not typed.exists() or typed.read_text() == ""


def test_a_gone_session_never_answers_for_one_whose_name_it_prefixes(tmp_path):
    """tmux prefix-matches `-t hai-claude-1` onto the live `hai-claude-10`."""
    name, typed = _held_pane(tmp_path, HELD_SCREEN)
    live = "hai-claude-10"
    terminal_tmux._tmux("rename-session", "-t", name, live)
    assert terminal_tmux.answer_held_message("hai-claude-1", "approve") is False
    time.sleep(0.3)
    assert not typed.exists() or typed.read_text() == "", "the keys landed in the wrong pane"
    assert terminal_tmux.answer_held_message(live, "approve") is True
    assert _wait_for(typed) == "\x1b[B\n"


def test_a_tmux_that_hangs_answers_a_timeout_instead_of_raising(tmp_path, monkeypatch):
    """A raise here left `_sessions_frame` and ended `_watch_sessions` silently."""
    fake = tmp_path / "bin" / "tmux"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexec sleep 5\n")
    fake.chmod(0o755)
    # Undone inside the test: the socket fixture's teardown calls the real tmux.
    with monkeypatch.context() as patched:
        patched.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
        started = time.monotonic()
        result = terminal_tmux._tmux("list-sessions", timeout=0.3)
    assert result.returncode == 124
    assert time.monotonic() - started < 3


def test_a_subagent_file_removed_mid_scan_does_not_hide_the_others(tmp_path, monkeypatch):
    listing = Path.iterdir
    # Name order, so the vanished one is met first whatever the filesystem does.
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(sorted(listing(self))))
    pane = tmp_path / "%1"
    pane.mkdir()
    (pane / "a").symlink_to(pane / "missing")
    (pane / "b").write_text("")
    assert terminal_tmux.has_subagents("%1", now=time.time(), root=tmp_path) is True


# A stand-in for Claude Code: bracketed paste on, its empty input box (marker + no-break
# space), then the raw bytes it is sent echoed back with control characters spelled out.
FAKE_CLAUDE = (
    "printf '\\033[?2004h'; sleep {delay}; "
    "printf '\\342\\224\\200\\n\\342\\235\\257\\302\\240Try it\\n\\342\\224\\200\\n'; "
    "stty raw -echo; exec cat -v"
)


def _screen(name):
    return terminal_tmux._tmux("capture-pane", "-p", "-t", f"={name}:").stdout


def _fake_claude(table_dir, delay="0"):
    path = table_dir / "claude.toml"
    path.write_text(
        f'[terminals.claude]\nargv = ["/bin/sh", "-c", {FAKE_CLAUDE.format(delay=delay)!r}]\n'
        'cwd = "/tmp"\n'
    )
    return terminal_table.load_table(path)


async def test_prefill_waits_for_the_input_box_then_pastes_without_enter(tmp_path):
    """Typed into the box as one bracketed paste on one line: no newline, no Enter (^M),
    so nothing is submitted."""
    table = _fake_claude(tmp_path, delay="1")
    terminal_tmux._create_session("hai-claude-1", table["claude"], "token", "/tmp", 80, 24,
                                  key="claude")
    ok = await terminal_tmux.prefill_claude("hai-claude-1", "first line\nsecond \x1b[201~ line",
                                            timeout=10, poll=0.1)
    assert ok
    await _until(lambda: "second" in _screen("hai-claude-1"))
    shown = _screen("hai-claude-1")
    assert "^[[200~first line second [201~ line^[[201~" in shown
    assert "^M" not in shown
    # The ESC in the text was dropped: only tmux's own end marker is left.
    assert shown.count("^[[201~") == 1


async def test_prefill_that_never_sees_the_box_leaves_the_session_alone(tmp_path, monkeypatch):
    path = tmp_path / "t.toml"
    path.write_text('[terminals.claude]\nargv = ["/bin/sh", "-c", "echo not-ready; exec cat -v"]\n'
                    'cwd = "/tmp"\n')
    table = terminal_table.load_table(path)
    terminal_tmux._create_session("hai-claude-1", table["claude"], "token", "/tmp", 80, 24,
                                  key="claude")
    assert not await terminal_tmux.prefill_claude("hai-claude-1", "text", timeout=0.5, poll=0.1)
    assert "text" not in _screen("hai-claude-1")


async def test_prefill_uses_a_buffer_on_stdin_and_a_bracketed_paste(monkeypatch):
    calls = []

    def fake(*args, stdin=None, **_):
        calls.append((args, stdin))
        out = "─\n❯\u00a0\n─\n" if args[0] == "capture-pane" else ""
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(terminal_tmux, "_tmux", fake)
    assert await terminal_tmux.prefill_claude("hai-claude-1", "a\nb", timeout=1, poll=0.01)
    _, load, paste = calls
    assert load[0][0] == "load-buffer" and load[0][3] == "-" and load[1] == "a b"
    assert paste[0][:2] == ("paste-buffer", "-p") and "-d" in paste[0]
    assert paste[0][-2:] == ("-t", "=hai-claude-1:")
    assert paste[0][paste[0].index("-b") + 1] == load[0][2]
    assert not any("send-keys" in c[0] or "Enter" in c[0] for c in calls)


def test_the_ready_box_is_only_one_between_two_rules(monkeypatch):
    """The box Claude Code 2.1 draws, its hint included; a `❯` outside the rules (a
    dialog's choice) or a line the box does not start is not ready."""
    screens = {
        "─────\n❯\u00a0Try \"how does it work?\"\n─────\n  Opus | Ctx: 0": True,
        "─────\n❯\n─────": True,
        "  Trust this folder?\n❯ 1. Yes, proceed\n  2. No": False,
        "─────\n❯\u00a01. Yes\n  2. No": False,
        "─────\n> \n─────": False,
        "": False,
    }
    for screen, ready in screens.items():
        monkeypatch.setattr(terminal_tmux, "_tmux",
                            lambda *a, _s=screen, **k: subprocess.CompletedProcess(a, 0, _s, ""))
        assert terminal_tmux._input_ready("hai-claude-1") is ready, screen


def test_prefill_is_capped_and_stripped_of_control_characters():
    out = terminal_tmux.clean_prefill("a\x1b[201~b\x07\tc\n\n d " + "x" * 9000)
    assert out.startswith("a [201~b c d xx") and len(out) == terminal_tmux.PREFILL_MAX
    assert "\n" not in out


def test_the_box_is_empty_only_with_nothing_typed_a_dim_suggestion_included(monkeypatch):
    """`submit_claude` types only into an empty box: a half-typed draft is the owner's, a
    dim prompt suggestion (`ESC[2m`, as `capture-pane -e` shows it) is Claude's own."""
    rule = "\x1b[38;5;244m─────\x1b[39m"
    screens = {
        f"{rule}\n\x1b[39m❯ \n{rule}": True,
        f"{rule}\n\x1b[39m❯ \x1b[2mgo ahead, fix it\x1b[22m\n{rule}": True,
        f"{rule}\n\x1b[39m❯ half a thought\n{rule}": False,
        f"{rule}\n\x1b[39m❯ typed \x1b[2msuggested\n{rule}": False,
        "  Trust this folder?\n❯ 1. Yes, proceed\n  2. No": False,
        "": False,
    }
    for screen, empty in screens.items():
        monkeypatch.setattr(terminal_tmux, "_tmux",
                            lambda *a, _s=screen, **k: subprocess.CompletedProcess(a, 0, _s, ""))
        assert terminal_tmux._box_empty("hai-claude-1") is empty, screen


async def test_submit_types_then_presses_enter_and_skips_a_box_with_a_draft(monkeypatch):
    calls = []
    box = {"text": "─\n❯ \n─\n"}

    def fake(*args, stdin=None, **_):
        calls.append(args)
        out = box["text"] if args[0] == "capture-pane" else ""
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(terminal_tmux, "_tmux", fake)
    assert await terminal_tmux.submit_claude("hai-claude-1", "resume")
    assert [c[0] for c in calls][-2:] == ["paste-buffer", "send-keys"]
    assert calls[-1] == ("send-keys", "-t", "=hai-claude-1:", "Enter")

    calls.clear()
    box["text"] = "─\n❯ my draft\n─\n"
    assert not await terminal_tmux.submit_claude("hai-claude-1", "resume")
    assert all(c[0] == "capture-pane" for c in calls)

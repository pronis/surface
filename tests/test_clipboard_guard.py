"""The desktop clipboard is out of reach of a pane while the cockpit window is not in focus.

Journeys: a program in a pane copies and reads (text, a pasted image) through `xclip`, which
there is the shim; the owner is in the window, in another app, or the page reloaded. The real
`xclip` is a fake on a private PATH: no test touches the owner's clipboard.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import importlib.util
import io
import os
import shutil
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from surface import desk_idle, wlclip
from surface.terminals import clipboard
from surface.terminals import serve as terminal_serve
from surface.terminals import tmux as terminal_tmux
from tests.support.terminal_kit import FakeConnection

SHIM = clipboard.SHIM_DIR / "clipshim.py"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
FAKE_XCLIP = """#!/bin/sh
# -selection S [-t T] (-i | -o): one file per selection and type, as an X server keeps them.
sel=clipboard; t=text; mode=in
while [ $# -gt 0 ]; do
  case "$1" in -selection) sel=$2; shift;; -t) t=$(echo "$2" | tr / _); shift;; -o) mode=out;; esac
  shift
done
f="$STORE/$sel.$t"
if [ $mode = in ]; then cat > "$f"; echo "$sel.$t" >> "$STORE/writes"
elif [ "$t" = TARGETS ]; then ls "$STORE" | grep "^$sel\\." | sed "s/^$sel\\.//;s/_/\\//" | grep -v '^writes$'
else cat "$f"; fi
"""


@pytest.fixture(autouse=True)
def _nobody_focused():
    clipboard._focused.clear()
    yield
    clipboard._focused.clear()


@pytest.fixture
def desktop(monkeypatch):
    """A fake X clipboard: `xclip` on a private PATH, and the gateway told it is the display."""
    root = Path(tempfile.mkdtemp(prefix="clip-"))
    (root / "bin").mkdir()
    (root / "store").mkdir()
    xclip = root / "bin" / "xclip"
    xclip.write_text(FAKE_XCLIP)
    xclip.chmod(xclip.stat().st_mode | stat.S_IXUSR)
    path = f"{root / 'bin'}:/usr/bin:/bin"
    monkeypatch.setattr(clipboard, "_desktop", lambda: {"DISPLAY": ":fake", "PATH": path, "STORE": str(root / "store")})
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(root / "s.sock"))
    yield root / "store"
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
async def gateway(desktop):
    refusals: list[str] = []
    server = await clipboard.serve_shims(refusals.append)
    yield refusals
    server.close()
    await server.wait_closed()


async def pane(program: str, *args: str, stdin: bytes = b"") -> tuple[int, bytes, bytes]:
    """What a program in a pane sees: the shim under `program`'s name and the socket, no display."""
    link = clipboard.SHIM_DIR / program
    assert link.is_symlink(), f"no shim for {program}"
    env = {"PATH": "/usr/bin:/bin", "PRONIS_CLIPBOARD_SOCKET": os.environ["PRONIS_CLIPBOARD_SOCKET"]}
    proc = await asyncio.create_subprocess_exec(
        str(link), *args, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(stdin), 10)
    return proc.returncode, out, err


def test_every_clipboard_program_has_a_shim():
    names = {p.name for p in clipboard.SHIM_DIR.iterdir() if p.is_symlink()}
    assert names == {"xclip", "xsel", "wl-copy", "wl-paste"}
    assert all((clipboard.SHIM_DIR / n).resolve() == SHIM.resolve() for n in names)


# Focus bookkeeping: fail closed.

def test_nothing_is_focused_before_a_page_has_reported():
    assert not clipboard.is_focused()


def test_focus_lost_mid_session_refuses():
    page = object()
    clipboard.report(page, True, now=100.0)
    assert clipboard.is_focused(now=101.0)
    clipboard.report(page, False, now=102.0)
    assert not clipboard.is_focused(now=102.1)


def test_a_page_that_stops_reporting_stops_counting():
    clipboard.report(object(), True, now=100.0)
    assert clipboard.is_focused(now=100.0 + clipboard.FOCUS_TTL_S)
    assert not clipboard.is_focused(now=100.1 + clipboard.FOCUS_TTL_S)


def test_a_closed_connection_is_not_focused_and_a_reload_starts_unknown():
    old, new = object(), object()
    clipboard.report(old, True)
    clipboard.drop(old)
    assert not clipboard.is_focused()
    clipboard.report(old, True)
    assert not clipboard._focused.get(new)  # the reloaded page has said nothing yet


async def test_a_page_reports_over_its_socket_and_drops_on_close(table):
    conn = FakeConnection({"focus": True})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    async with asyncio.timeout(5):
        while not clipboard.is_focused():
            await asyncio.sleep(0.02)
    conn.push({"focus": False})
    async with asyncio.timeout(5):
        while clipboard.is_focused():
            await asyncio.sleep(0.02)
    conn.push({"focus": True})
    async with asyncio.timeout(5):
        while not clipboard.is_focused():
            await asyncio.sleep(0.02)
    conn.hang_up()
    await served
    assert not clipboard.is_focused()


async def test_a_refusal_reaches_every_page_as_a_notice(table):
    conn = FakeConnection()
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await asyncio.sleep(0.1)
    terminal_serve.clipboard_refused("a pane's clipboard read refused: window not in focus")
    async with asyncio.timeout(5):
        while not any("clipboard_refused" in f for f in conn.frames):
            await asyncio.sleep(0.02)
    conn.hang_up()
    await served


async def test_a_copy_the_page_hands_over_is_written_and_a_failure_is_said(table, desktop, monkeypatch):
    conn = FakeConnection({"copy": "h\u00e9llo"})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    async with asyncio.timeout(5):
        while not list(desktop.glob("writes")):
            await asyncio.sleep(0.02)
    assert (next(desktop.glob("clipboard.*"))).read_bytes() == "h\u00e9llo".encode()
    monkeypatch.setattr(clipboard, "_desktop", dict)
    conn.push({"copy": "lost"})
    async with asyncio.timeout(5):
        while not any("did not reach the clipboard" in str(f) for f in conn.frames):
            await asyncio.sleep(0.02)
    conn.hang_up()
    await served


# Through the shim, to the (fake) display.

async def test_focused_write_and_read_reach_the_clipboard(gateway, desktop):
    clipboard.report(object(), True)
    code, _, err = await pane("xclip", "-selection", "clipboard", stdin=b"hello")
    assert code == 0, err
    assert (desktop / "clipboard.text").read_bytes() == b"hello"
    code, out, err = await pane("xclip", "-selection", "clipboard", "-o")
    assert (code, out) == (0, b"hello"), err
    assert gateway == []


async def test_unfocused_write_is_refused_and_logged_and_changes_nothing(gateway, desktop, caplog):
    (desktop / "clipboard.text").write_bytes(b"from another app")
    code, _, err = await pane("xclip", "-selection", "clipboard", stdin=b"overwritten")
    assert code == 1 and b"not in focus" in err
    assert (desktop / "clipboard.text").read_bytes() == b"from another app"
    assert len(gateway) == 1 and "refused" in gateway[0]
    assert "not in focus" in caplog.text


async def test_unfocused_read_cannot_see_what_was_copied_elsewhere(gateway, desktop):
    (desktop / "clipboard.text").write_bytes(b"a password from another app")
    code, out, err = await pane("xclip", "-selection", "clipboard", "-o")
    assert (code, out) == (1, b"") and b"not in focus" in err


async def test_focus_lost_between_two_uses_refuses_the_second(gateway, desktop):
    page = object()
    clipboard.report(page, True)
    assert (await pane("xclip", "-selection", "clipboard", stdin=b"one"))[0] == 0
    clipboard.report(page, False)
    assert (await pane("xclip", "-selection", "clipboard", stdin=b"two"))[0] == 1
    assert (desktop / "clipboard.text").read_bytes() == b"one"


async def test_a_reload_before_its_first_report_refuses(gateway, desktop):
    page = object()
    clipboard.report(page, True)
    clipboard.drop(page)  # the old page's socket closed
    assert (await pane("xclip", "-selection", "clipboard", "-o"))[0] == 1


async def test_image_paste_while_focused_still_works(gateway, desktop):
    """Claude Code's Ctrl+V: ask for TARGETS, then read image/png, binary-exact."""
    (desktop / "clipboard.image_png").write_bytes(PNG)
    clipboard.report(object(), True)
    code, targets, err = await pane("xclip", "-selection", "clipboard", "-t", "TARGETS", "-o")
    assert code == 0 and b"image/png" in targets.split(b"\n"), err
    code, image, err = await pane("xclip", "-selection", "clipboard", "-t", "image/png", "-o")
    assert (code, image) == (0, PNG), err


async def test_an_image_copy_in_a_pane_is_refused_unfocused(gateway, desktop):
    code, _, _ = await pane("xclip", "-selection", "clipboard", "-t", "image/png", stdin=PNG)
    assert code == 1 and not (desktop / "clipboard.image_png").exists()


async def test_the_other_clipboard_programs_go_through_the_same_guard(gateway, desktop):
    """xsel and wl-copy/wl-paste parse to the same request; with only an X display here they
    map onto the fake xclip, which is the same decision point."""
    clipboard.report(object(), True)
    assert (await pane("xsel", "-b", "-i", stdin=b"via xsel"))[0] == 0
    assert (desktop / "clipboard.text").read_bytes() == b"via xsel"
    code, out, _ = await pane("xsel", "-b", "-o")
    assert (code, out) == (0, b"via xsel")
    clipboard._focused.clear()
    for prog, args in (("xsel", ("-b", "-o")), ("wl-paste", ()), ("wl-copy", ("x",))):
        assert (await pane(prog, *args))[0] == 1, prog


async def test_a_bad_request_never_reaches_a_program(gateway, desktop):
    clipboard.report(object(), True)
    assert clipboard.run({"op": "delete"}) == {"error": "not a clipboard request"}
    assert clipboard.run({"op": "read", "selection": "../etc"}) == {"error": "not a clipboard request"}
    assert clipboard.run({"op": "write", "data": "!!"}) == {"error": "data is not base64"}


# B2: the real xclip forks a child that owns the selection and keeps the stdout it inherited.

async def test_a_write_returns_at_once_though_xclip_leaves_a_daemon_holding_stdout(gateway, desktop, monkeypatch):
    fork = desktop.parent / "bin" / "xclip"
    fork.write_text(FAKE_XCLIP.replace('cat > "$f";', 'cat > "$f"; sleep 3 &'))
    clipboard.report(object(), True)
    began = time.monotonic()
    code, _, err = await pane("xclip", "-selection", "clipboard", stdin=b"hello")
    assert (code, err) == (0, b""), err
    assert time.monotonic() - began < 1.5
    assert (desktop / "clipboard.text").read_bytes() == b"hello"


# B3: the command lines programs really send, each through the parser to the request it means.

def _shim():
    spec = importlib.util.spec_from_file_location("clipshim", SHIM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse(monkeypatch, tool, args, stdin=b"", tty=False):
    mod = _shim()
    fake = io.TextIOWrapper(io.BytesIO(stdin))
    fake.isatty = lambda: tty  # type: ignore[method-assign]
    monkeypatch.setattr(sys, "stdin", fake)
    return getattr(mod, f"parse_{tool}")(args)


REAL_COMMAND_LINES = [
    # Claude Code: copy a selection, paste an image
    ("xclip", ["-selection", "clipboard", "-t", "image/png", "-o"], ("read", "clipboard", "image/png", None, False)),
    ("xclip", ["-selection", "clipboard", "-t", "TARGETS", "-o"], ("read", "clipboard", "TARGETS", None, False)),
    ("xclip", ["-selection", "clipboard"], ("write", "clipboard", "", b"in", False)),
    ("wl-copy", [], ("write", "clipboard", "", b"in", False)),
    ("wl-paste", ["--list-types"], ("read", "clipboard", "TARGETS", None, False)),
    ("wl-paste", ["--type", "image/png"], ("read", "clipboard", "image/png", None, False)),
    # neovim's xclip, xsel and wl-copy providers
    ("xclip", ["-quiet", "-i", "-selection", "clipboard"], ("write", "clipboard", "", b"in", False)),
    ("xclip", ["-o", "-selection", "clipboard"], ("read", "clipboard", "", None, False)),
    ("xsel", ["--nodetach", "-i", "-b"], ("write", "clipboard", "", b"in", False)),
    ("xsel", ["-o", "-b"], ("read", "clipboard", "", None, False)),
    ("wl-copy", ["--foreground", "--type", "text/plain"], ("write", "clipboard", "text/plain", b"in", False)),
    ("wl-paste", ["--no-newline"], ("read", "clipboard", "", None, True)),
    # tmux-yank and shell aliases
    ("xclip", ["-sel", "clip"], ("write", "clipboard", "", b"in", False)),
    ("xclip", ["-sel", "c", "-o"], ("read", "clipboard", "", None, False)),
    ("xclip", ["-selection", "p", "-i"], ("write", "primary", "", b"in", False)),
    ("xclip", ["-se", "c", "-o"], ("read", "clipboard", "", None, False)),
    ("xclip", ["-selection", "secondary", "-o"], ("read", "secondary", "", None, False)),
    ("xclip", ["-i"], ("write", "primary", "", b"in", False)),
    ("xsel", ["-ib"], ("write", "clipboard", "", b"in", False)),
    ("xsel", ["-ob"], ("read", "clipboard", "", None, False)),
    ("xsel", ["-bi"], ("write", "clipboard", "", b"in", False)),
    ("xsel", ["-bo"], ("read", "clipboard", "", None, False)),
    ("xsel", ["--clipboard", "--input"], ("write", "clipboard", "", b"in", False)),
    ("xsel", ["-b", "-c"], ("write", "clipboard", "", b"", False)),
    ("wl-copy", ["-n", "--", "-dash first\n"], ("write", "clipboard", "", b"-dash first", False)),
    ("wl-copy", ["--primary", "two", "words"], ("write", "primary", "", b"two words", False)),
    ("wl-paste", ["-p"], ("read", "primary", "", None, False)),
]


def test_the_command_lines_programs_send_mean_what_they_do_there(monkeypatch):
    assert len(REAL_COMMAND_LINES) > 20
    for tool, args, want in REAL_COMMAND_LINES:
        name = tool.replace("-", "_")
        got = _parse(monkeypatch, name, args, stdin=b"in")
        assert got == want, (tool, args)


def test_xsel_with_neither_input_nor_output_follows_stdin(monkeypatch):
    assert _parse(monkeypatch, "xsel", ["-b"], stdin=b"piped", tty=False)[0] == "write"
    assert _parse(monkeypatch, "xsel", ["-b"], tty=True)[0] == "read"


def test_what_the_shim_cannot_do_it_says_instead_of_doing_something_else(monkeypatch):
    for tool, args in (("xsel", ["-ab"]), ("wl_paste", ["--watch", "cat"])):
        with pytest.raises(Exception, match="not carried"):
            _parse(monkeypatch, tool, args)


def _argv(monkeypatch, op, selection="clipboard", mime="", **env):
    monkeypatch.setattr(clipboard.shutil, "which", lambda prog, path=None: "/bin/" + prog)
    return clipboard._tool(op, selection, mime, {"DISPLAY": ":9", "WAYLAND_DISPLAY": "wayland-9", **env})


def test_a_wayland_desktop_is_asked_through_wayland_though_it_has_an_x_display_too(monkeypatch):
    """KWin hands the clipboard to X programs only while an X window is active, and the cockpit
    window is a Wayland one: xclip then finds nothing in a clipboard that holds a screenshot."""
    through = [sys.executable, "-m", "surface.wlclip"]
    assert _argv(monkeypatch, "read", mime="image/png") == ["wl-paste", "--no-newline", "--type", "image/png"]
    assert _argv(monkeypatch, "read", mime="TARGETS") == ["wl-paste", "--list-types"]
    assert _argv(monkeypatch, "write") == [*through, "wl-copy", "--type", "text/plain"]
    assert _argv(monkeypatch, "write", mime="image/png") == [*through, "wl-copy", "--type", "image/png"]


@contextlib.contextmanager
def _compositor(monkeypatch, tmp_path, *replies: bytes):
    """A Wayland socket that answers each batch of requests with the next reply, then only listens."""
    path = tmp_path / "wayland-9"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()
    left = threading.Event()

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                for reply in replies:
                    conn.recv(4096)
                    conn.sendall(reply)
                left.wait(5)  # a descriptor sent now stays in the socket, open and unwritten

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setenv("WAYLAND_DISPLAY", str(path))
    monkeypatch.setattr(clipboard, "_desktop", lambda: dict(os.environ))
    try:
        yield
    finally:
        left.set()
        server.shutdown(socket.SHUT_RDWR)
        server.close()


def _globals(*names: str) -> bytes:
    return b"".join(desk_idle._message(2, 0, struct.pack("=I", i) + desk_idle._string(name) + struct.pack("=I", 9))
                    for i, name in enumerate(names, 1)) + _done(3)


def _done(sync: int) -> bytes:
    return desk_idle._message(sync, 0, struct.pack("=I", 0))


def test_a_compositor_without_the_windowless_protocol_gets_the_real_program(monkeypatch, tmp_path):
    """Its registry names a seat and no `ext_data_control`, as Sway's older releases do."""
    fake = tmp_path / "wl-paste"
    fake.write_text('#!/bin/sh\nprintf "%s" "$*"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    with _compositor(monkeypatch, tmp_path, _globals("wl_seat")):
        reply = clipboard.run({"op": "read", "mime": "image/png"})
        assert base64.b64decode(reply["data"]) == b"--no-newline --type image/png"
        # A server started before a change runs this file from disk: the command stays (2026-12-29).
        ran = []
        monkeypatch.setattr(wlclip.os, "execvp", lambda prog, argv: ran.append((prog, argv)))
        wlclip.main(["wl-paste", "--no-newline", "--type", "image/png"])
        assert ran == [("wl-paste", ["wl-paste", "--no-newline", "--type", "image/png"])]


def test_a_program_that_never_hands_over_what_it_copied_ends_in_an_error_in_time(monkeypatch, tmp_path):
    offer = 0xFF000000
    held = (desk_idle._message(6, 0, struct.pack("=I", offer)) + desk_idle._message(offer, 0, desk_idle._string("image/png"))
            + desk_idle._message(6, 1, struct.pack("=I", offer)) + _done(7))
    monkeypatch.setattr(clipboard, "TOOL_TIMEOUT_S", 0.3)
    monkeypatch.setattr(clipboard.shutil, "which", lambda prog, path=None: "/bin/" + prog)
    with _compositor(monkeypatch, tmp_path, _globals("wl_seat", wlclip.MANAGER), held):
        began = time.monotonic()
        reply = clipboard.run({"op": "read", "mime": "image/png"})
        assert "did not hand it over" in reply["error"], reply
        assert time.monotonic() - began < 1.5


def test_xclip_still_answers_where_wayland_cannot(monkeypatch):
    assert _argv(monkeypatch, "read", WAYLAND_DISPLAY="")[0] == "xclip"
    assert _argv(monkeypatch, "read", selection="secondary")[0] == "xclip"
    assert _argv(monkeypatch, "read", XDG_CURRENT_DESKTOP="ubuntu:GNOME")[0] == "xclip"
    monkeypatch.setattr(clipboard.shutil, "which", lambda prog, path=None: "/bin/xclip" if prog == "xclip" else None)
    assert clipboard._tool("read", "clipboard", "", {"DISPLAY": ":9", "WAYLAND_DISPLAY": "wayland-9"})[0] == "xclip"


def test_wl_paste_never_adds_a_newline_the_clipboard_does_not_hold(monkeypatch):
    assert "--no-newline" in _argv(monkeypatch, "read")


# N1, N2: the socket and its directory.

async def test_a_second_server_never_takes_the_socket_of_one_that_is_running(gateway, desktop):
    """A gate's own gateway took the live one's socket: every tab lost the clipboard until a restart (2026-12-28)."""
    clipboard.report("page", True)
    with pytest.raises(FileExistsError, match="in use"):
        await clipboard.serve_shims()
    code, _, err = await pane("xclip", "-selection", "clipboard", stdin=b"still here")
    assert code == 0, err


async def test_the_socket_a_stopped_server_left_is_replaced(desktop):
    left = socket.socket(socket.AF_UNIX)
    left.bind(str(clipboard.socket_path()))
    left.close()
    server = await clipboard.serve_shims()
    server.close()
    await server.wait_closed()


async def test_the_socket_is_owner_only_whatever_the_umask_and_the_umask_is_never_touched(desktop):
    before = os.umask(0o002)
    try:
        server = await clipboard.serve_shims()
        assert stat.S_IMODE(clipboard.socket_path().stat().st_mode) == 0o600
        assert os.umask(0o002) == 0o002
    finally:
        os.umask(before)
        server.close()
        await server.wait_closed()


async def test_a_directory_that_is_not_ours_or_is_open_is_refused(tmp_path, monkeypatch):
    wide = tmp_path / "wide"
    wide.mkdir(mode=0o755)
    wide.chmod(0o755)
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(wide / "s.sock"))
    with pytest.raises(PermissionError):
        await clipboard.serve_shims()
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(real)
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(tmp_path / "link" / "s.sock"))
    with pytest.raises(PermissionError):
        await clipboard.serve_shims()


async def test_a_socket_that_cannot_be_narrowed_is_not_left_listening(tmp_path, monkeypatch):
    private = tmp_path / "run"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(private / "s.sock"))
    closed = []
    real = asyncio.start_unix_server

    async def spy(*args, **kwargs):
        server = await real(*args, **kwargs)
        server.close = lambda close=server.close: (closed.append(1), close())[1]
        return server

    def refuse(self, mode):
        raise PermissionError("no chmod")

    monkeypatch.setattr(asyncio, "start_unix_server", spy)
    monkeypatch.setattr(Path, "chmod", refuse)
    with pytest.raises(PermissionError):
        await clipboard.serve_shims()
    assert closed


async def test_a_notice_that_cannot_be_shown_does_not_stop_the_gateway(tmp_path, monkeypatch, caplog):
    wide = tmp_path / "wide"
    wide.mkdir()
    wide.chmod(0o755)
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(wide / "s.sock"))

    async def broken(why):
        raise RuntimeError("no activity feed")

    async with clipboard.shims(None, broken) as server:
        assert server is None  # reached the body: the gateway serves on
    assert "could not be shown" in caplog.text


async def test_a_symlink_at_the_socket_path_is_replaced_never_followed(tmp_path, monkeypatch):
    private = tmp_path / "run"
    private.mkdir(mode=0o700)
    victim = tmp_path / "victim"
    victim.write_text("keep me")
    (private / "s.sock").symlink_to(victim)
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(private / "s.sock"))
    server = await clipboard.serve_shims()
    try:
        assert victim.read_text() == "keep me"
        assert (private / "s.sock").is_socket() and not (private / "s.sock").is_symlink()
    finally:
        server.close()
        await server.wait_closed()


# N6: size.

async def test_a_request_over_the_limit_is_answered_with_a_clear_error(desktop, monkeypatch):
    monkeypatch.setattr(clipboard, "MAX_BYTES", 1024)
    clipboard.report(object(), True)
    server = await clipboard.serve_shims()  # a server built with the small limit
    try:
        code, _, err = await pane("xclip", "-selection", "clipboard", stdin=b"x" * 4096)
    finally:
        server.close()
        await server.wait_closed()
    assert code == 1 and b"too much for the clipboard" in err, err
    assert not (desktop / "clipboard.text").exists()


def test_decoded_data_over_the_limit_is_refused_by_run(monkeypatch):
    monkeypatch.setattr(clipboard, "MAX_BYTES", 8)
    import base64
    reply = clipboard.run({"op": "write", "data": base64.b64encode(b"123456789").decode()})
    assert "too much for the clipboard" in reply["error"]


# N7: a loop of refusals is one line a window, reads and writes counted apart, a burst's end reported.

def _quiet_refusals(monkeypatch, told):
    monkeypatch.setattr(clipboard, "_on_refusal", told.append)
    monkeypatch.setattr(clipboard, "_last_refusal", {})
    monkeypatch.setattr(clipboard, "_refusals", {})
    monkeypatch.setattr(clipboard, "_flushes", {})


def test_a_loop_of_refusals_is_one_line_per_window_with_the_count(caplog, monkeypatch):
    told: list[str] = []
    _quiet_refusals(monkeypatch, told)
    read = {"op": "read", "selection": "clipboard"}
    for t in (0.0, 1.0, 2.0):
        clipboard._refuse(read, now=t)
    clipboard._refuse(read, now=11.0)
    assert len(told) == 2 and "2 more" in told[1] and "more" not in told[0], told
    assert caplog.text.count("refused a pane's") == 2


def test_reads_and_writes_have_their_own_window(monkeypatch):
    told: list[str] = []
    _quiet_refusals(monkeypatch, told)
    clipboard._refuse({"op": "read"}, now=0.0)
    clipboard._refuse({"op": "write"}, now=1.0)
    assert len(told) == 2 and "read" in told[0] and "write" in told[1], told


async def test_a_burst_that_ends_is_reported_when_its_window_ends(monkeypatch):
    told: list[str] = []
    _quiet_refusals(monkeypatch, told)
    monkeypatch.setattr(clipboard, "REFUSAL_EVERY_S", 0.05)
    for _ in range(4):
        clipboard._refuse({"op": "read"})
    assert len(told) == 1
    await asyncio.sleep(0.2)
    assert len(told) == 2 and "3 more" in told[1], told


# B1: a clipboard that cannot start is one notice, never a gateway that cannot start.

async def test_a_socket_directory_that_is_open_leaves_the_gateway_up_without_a_clipboard(tmp_path, monkeypatch, caplog):
    wide = tmp_path / "wide"
    wide.mkdir()
    wide.chmod(0o777)
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(wide / "s.sock"))
    told: list[str] = []

    async def failed(message: str) -> None:
        told.append(message)

    async with clipboard.shims(None, failed) as server:
        assert server is None
        served = True
    assert served and len(told) == 1 and "not a private directory" in told[0], told
    assert "clipboard" in caplog.text and not (wide / "s.sock").exists()


async def test_a_socket_that_cannot_be_bound_is_the_same_notice(tmp_path, monkeypatch):
    private = tmp_path / "run"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(private / ("x" * 200)))  # past the sun_path limit
    told: list[str] = []

    async def failed(message: str) -> None:
        told.append(message)

    async with clipboard.shims(None, failed) as server:
        assert server is None
    assert len(told) == 1, told


async def test_a_working_clipboard_says_nothing_and_closes_with_the_gateway(desktop):
    told: list[str] = []

    async def failed(message: str) -> None:
        told.append(message)

    async with clipboard.shims(None, failed) as server:
        assert server is not None and clipboard.socket_path().is_socket()
    assert told == [] and not server.is_serving()


# The 5.3 s write: one deadline for a request, the desktop's environment read once, not per request.

def _slow_systemctl_box(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "systemctl").write_text("#!/bin/sh\nexec sleep 5\n")
    xclip = bin_dir / "xclip"
    xclip.write_text(FAKE_XCLIP)
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    (tmp_path / "store").mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("DISPLAY", ":fake")
    monkeypatch.setenv("STORE", str(tmp_path / "store"))
    monkeypatch.setattr(clipboard, "_desktop_cache", None)


def test_a_slow_systemctl_does_not_stretch_a_request_past_its_budget(tmp_path, monkeypatch):
    _slow_systemctl_box(tmp_path, monkeypatch)
    monkeypatch.setattr(clipboard, "TOOL_TIMEOUT_S", 1.0)
    monkeypatch.setattr(terminal_tmux, "DESKTOP_ENV_TIMEOUT_S", 0.5)
    import base64
    request = {"op": "write", "selection": "clipboard", "data": base64.b64encode(b"x").decode()}
    began = time.monotonic()
    first = clipboard.run(request)
    assert first.get("ok"), first
    assert time.monotonic() - began < 1.3
    began = time.monotonic()
    assert clipboard.run(request).get("ok")
    assert time.monotonic() - began < 0.3  # the environment is remembered


def test_systemctl_taking_most_of_the_budget_leaves_the_tool_only_the_rest(tmp_path, monkeypatch):
    # One deadline for the request: a tool given the whole budget again after a slow lookup
    # would run for lookup + budget.
    _slow_systemctl_box(tmp_path, monkeypatch)
    (tmp_path / "bin" / "systemctl").write_text("#!/bin/sh\nsleep 0.6\necho DISPLAY=:fake\n")
    (tmp_path / "bin" / "xclip").write_text("#!/bin/sh\nexec sleep 5\n")
    monkeypatch.setattr(clipboard, "TOOL_TIMEOUT_S", 1.0)
    monkeypatch.setattr(terminal_tmux, "DESKTOP_ENV_TIMEOUT_S", 3.0)
    began = time.monotonic()
    reply = clipboard.run({"op": "read", "selection": "clipboard"})
    took = time.monotonic() - began
    assert "error" in reply, reply
    assert took < clipboard.TOOL_TIMEOUT_S + 0.3, took


def test_an_empty_selection_keeps_the_remembered_desktop_a_lost_display_forgets_it(tmp_path, monkeypatch):
    _slow_systemctl_box(tmp_path, monkeypatch)
    clipboard._desktop()
    xclip = tmp_path / "bin" / "xclip"
    xclip.write_text("#!/bin/sh\necho 'Error: target STRING not available' >&2\nexit 1\n")
    assert "error" in clipboard.run({"op": "read", "selection": "clipboard"})
    assert clipboard._desktop_cache is not None
    xclip.write_text("#!/bin/sh\necho 'xclip: connection refused by a helper' >&2\nexit 1\n")
    assert "error" in clipboard.run({"op": "read", "selection": "clipboard"})
    assert clipboard._desktop_cache is not None  # only a display's own loss forgets it
    xclip.write_text("#!/bin/sh\necho \"Error: Can't open display: :fake\" >&2\nexit 1\n")
    assert "error" in clipboard.run({"op": "read", "selection": "clipboard"})
    assert clipboard._desktop_cache is None


def test_the_shim_waits_longer_than_the_gateway_ever_works():
    # read the request (TOOL_TIMEOUT_S) then run the tool (TOOL_TIMEOUT_S)
    assert _shim().TIMEOUT_S > 2 * clipboard.TOOL_TIMEOUT_S


def test_a_tool_that_fails_makes_the_next_request_read_the_desktop_again(tmp_path, monkeypatch):
    _slow_systemctl_box(tmp_path, monkeypatch)
    monkeypatch.setattr(clipboard, "TOOL_TIMEOUT_S", 1.0)
    clipboard._desktop()
    assert clipboard._desktop_cache is not None
    (tmp_path / "bin" / "xclip").write_text("#!/bin/sh\necho \"Error: Can't open display: :fake\" >&2\nexit 1\n")
    reply = clipboard.run({"op": "read", "selection": "clipboard"})
    assert "Can't open display" in reply["error"], reply  # xclip's own words, not "found nothing"
    assert clipboard._desktop_cache is None


# What the shim says and does with options it must not guess at.

def test_help_and_version_print_and_exit_0_without_asking_for_the_clipboard(capsys, monkeypatch):
    mod = _shim()
    monkeypatch.setattr(mod, "ask", lambda request: pytest.fail(f"asked the gateway: {request}"))
    for name, flag in (("xclip", "-h"), ("xclip", "-help"), ("xclip", "-version"), ("xsel", "--help"),
                       ("xsel", "--version"), ("wl-copy", "-h"), ("wl-copy", "--version"),
                       ("wl-paste", "--help"), ("wl-paste", "-v")):
        assert mod.main([f"/x/{name}", flag]) == 0, (name, flag)
        assert capsys.readouterr().out.strip(), (name, flag)


def test_options_that_change_the_clipboard_another_way_exit_2_never_write(capsys, monkeypatch):
    mod = _shim()
    monkeypatch.setattr(mod, "ask", lambda request: pytest.fail(f"asked the gateway: {request}"))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"x")))
    for name, args in (("xsel", ["-x"]), ("xsel", ["--exchange"]), ("xsel", ["-d"]), ("xsel", ["--delete"]),
                       ("xclip", ["-f"]), ("xclip", ["-filter"])):
        assert mod.main([f"/x/{name}", *args]) == 2, (name, args)
        assert "not carried" in capsys.readouterr().err, (name, args)


def test_xclip_takes_any_unambiguous_prefix_as_the_real_one_does(capsys, monkeypatch):
    mod = _shim()
    monkeypatch.setattr(mod, "ask", lambda request: pytest.fail(f"asked the gateway: {request}"))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"x")))
    for flag in ("-he", "-hel", "-vers", "-versi"):
        assert mod.main(["/x/xclip", flag]) == 0, flag
        assert capsys.readouterr().out.strip(), flag
    # -disp takes :0 as its value, so ":0" is not an input file; -di likewise
    for flag in ("-di", "-disp", "-display"):
        assert _parse(monkeypatch, "xclip", [flag, ":0", "-o"])[0] == "read", flag
        assert _parse(monkeypatch, "xclip", [flag, ":0"], stdin=b"in")[3] == b"in", flag
    assert _parse(monkeypatch, "xclip", ["-ou"])[0] == "read"
    assert _parse(monkeypatch, "xclip", ["-selec", "c", "-o"])[1] == "clipboard"
    with pytest.raises(Exception, match="not carried"):  # the shim is loaded afresh per _shim()
        _parse(monkeypatch, "xclip", ["-fil"])
    # an ambiguous prefix is a file name to xclip: `-s -o` reads, never writes stdin over the clipboard
    for flag in ("-s", "-v", "-ve", "-ver"):
        assert _parse(monkeypatch, "xclip", [flag, "-o"])[0] == "read", flag

def test_an_unknown_or_ambiguous_xclip_option_is_a_missing_file_and_nothing_is_written(capsys, monkeypatch):
    mod = _shim()
    monkeypatch.setattr(mod, "ask", lambda request: pytest.fail(f"asked the gateway: {request}"))
    for flag in ("-s", "-x"):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"over the clipboard")))
        assert mod.main(["/x/xclip", flag]) == 1, flag
        assert f"{flag}: No such file" in capsys.readouterr().err, flag


def test_xclip_o_r_trims_the_last_newline_of_what_it_prints(monkeypatch, desktop):
    assert _parse(monkeypatch, "xclip", ["-o", "-r"])[4] is True
    assert _parse(monkeypatch, "xclip", ["-o"])[4] is False
    import base64
    (desktop / "clipboard.text").write_bytes(b"a\nb\n")
    reply = clipboard.run({"op": "read", "selection": "clipboard", "no_newline": True})
    assert base64.b64decode(reply["data"]) == b"a\nb"
    reply = clipboard.run({"op": "read", "selection": "clipboard"})
    assert base64.b64decode(reply["data"]) == b"a\nb\n"


def test_xclip_rmlastnl_trims_one_newline(monkeypatch):
    assert _parse(monkeypatch, "xclip", ["-rmlastnl", "-selection", "c"], stdin=b"a\nb\n")[3] == b"a\nb"
    assert _parse(monkeypatch, "xclip", ["-rmlastnl"], stdin=b"a")[3] == b"a"


def test_a_missing_input_file_is_a_clean_error_not_a_traceback(capsys, monkeypatch, tmp_path):
    mod = _shim()
    monkeypatch.setattr(mod, "ask", lambda request: pytest.fail("asked the gateway"))
    assert mod.main(["/x/xclip", "-i", str(tmp_path / "absent")]) == 1
    err = capsys.readouterr().err
    assert "absent" in err and "Traceback" not in err, err


async def test_a_reader_that_hangs_up_early_is_not_a_traceback(gateway, desktop):
    clipboard.report(object(), True)
    (desktop / "clipboard.text").write_bytes(b"y" * 200_000)
    link = clipboard.SHIM_DIR / "xclip"
    env = {"PATH": "/usr/bin:/bin", "PRONIS_CLIPBOARD_SOCKET": os.environ["PRONIS_CLIPBOARD_SOCKET"]}
    proc = await asyncio.create_subprocess_exec(
        "sh", "-c", f"{link} -selection clipboard -o | head -c 10 >/dev/null; echo ${{PIPESTATUS:-0}} >/dev/null",
        env=env, stderr=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(proc.communicate(), 10)
    assert b"Traceback" not in err and b"BrokenPipe" not in err, err

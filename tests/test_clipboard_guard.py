"""The desktop clipboard is out of reach of a pane while the cockpit window is not in focus.

Journeys: a program in a pane copies and reads (text, a pasted image) through `xclip`, which
there is the shim; the owner is in the window, in another app, or the page reloaded. The real
`xclip` is a fake on a private PATH: no test touches the owner's clipboard.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import stat
import tempfile
from pathlib import Path

import pytest

from surface.terminals import clipboard
from surface.terminals import serve as terminal_serve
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


def test_the_parsers_read_the_shapes_programs_use():
    spec = importlib.util.spec_from_file_location("clipshim", SHIM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.parse_xclip(["-selection", "clipboard", "-t", "image/png", "-o"]) == ("read", "clipboard", "image/png", None)
    assert mod.parse_xclip(["-selection", "primary", "-o"]) == ("read", "primary", "", None)
    assert mod.parse_xclip(["-display", ":0", "-o"])[0] == "read"
    assert mod.parse_xsel(["-b", "-o"]) == ("read", "clipboard", "", None)
    assert mod.parse_wl_paste(["--list-types"]) == ("read", "clipboard", "TARGETS", None)
    assert mod.parse_wl_paste(["-p", "-n"])[:2] == ("read", "primary")
    assert mod.parse_wl_copy(["--type", "text/plain", "hi", "there"]) == ("write", "clipboard", "text/plain", b"hi there")


async def test_a_bad_request_never_reaches_a_program(gateway, desktop):
    clipboard.report(object(), True)
    assert clipboard.run({"op": "delete"}) == {"error": "not a clipboard request"}
    assert clipboard.run({"op": "read", "selection": "../etc"}) == {"error": "not a clipboard request"}
    assert clipboard.run({"op": "write", "data": "!!"}) == {"error": "data is not base64"}

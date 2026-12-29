"""The desktop clipboard for programs in a pane, only while the cockpit window has the focus.

A pane has no `DISPLAY` or `WAYLAND_DISPLAY` (`tmux._create_session`), so `xclip`, `xsel`,
`wl-copy` and `wl-paste` there are the shims in `clipshim/` (first on the pane's PATH), which
ask this socket. The gateway holds the real display: it runs the real tool for the shim
only while a cockpit page reported its window focused a moment ago, and refuses otherwise
(an agent in a background tab cannot read what was copied in another app, nor replace it).
The refusal is a log line and a notice in the page's terminal status, never a queue.

Fails closed: no page connected, a page that reloaded and has not reported yet, a page that
stopped reporting (`FOCUS_TTL_S`) and a page that said "blurred" all read as unfocused.

What it stops: a program that uses the normal tools (`xclip`, `xsel`, `wl-copy`, `wl-paste`)
while the window is not in focus. What it does not stop: terminal programs run as the owner.
Any of them that tries can get around it, by reading the cockpit token and reporting a focus it
does not have, or by finding the display (`XDG_RUNTIME_DIR`'s Wayland socket, the xauth file,
`/tmp/.X11-unix`, `systemctl --user show-environment`) and talking to it directly.

An agent run under Claude Code's own sandbox cannot reach the display (`/run/user`,
`/tmp/.X11-unix`) nor the socket in `XDG_RUNTIME_DIR`, which is a stronger wall than this one.
It can reach the fallback socket under `/tmp/pronis-<uid>/`, used only where `XDG_RUNTIME_DIR`
is unset. `tests/test_clipboard_guard.py` runs the guard.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from surface import desk_idle, wlclip
from surface.pronis_env import env as read_env

logger = logging.getLogger(__name__)

#: Where the shims are, the first directory of every pane's PATH.
SHIM_DIR = Path(__file__).parent / "clipshim"

#: A "focused" report counts this long. The page repeats it every few seconds while focused,
#: so a page that froze or lost its socket without saying "blurred" stops counting.
#: shortcut: a constant, not a setting; make it one if a slow box needs a longer heartbeat.
FOCUS_TTL_S = 6.0

#: The most a shim may hand over (the paste limit in `serve.py`, plus headroom for text).
MAX_BYTES = 16 * 2**20

#: One request's whole budget, the desktop lookup included: a selection owner that never
#: answers must not hold the shim. The shim waits longer than the gateway's worst case,
#: a request read plus this (`clipshim.TIMEOUT_S`), so it never gives up on a write that lands.
TOOL_TIMEOUT_S = 5.0

#: The desktop's display variables are read from the user manager this seldom, and again after a failure.
DESKTOP_TTL_S = 30.0

#: What the real tools say when the display they were given is gone (matched in lower case):
#: xclip and xsel "Error: Can't open display: :0", wl-copy and wl-paste "Failed to connect to a
#: Wayland server: …".
DISPLAY_LOST = ("can't open display", "failed to connect to a wayland server")
#: The most of a tool's own words that go into an error.
ERROR_CHARS = 200

#: A refusal is logged and shown to the page this often at most (the count since is in the line).
REFUSAL_EVERY_S = 10.0

SELECTIONS = ("clipboard", "primary", "secondary")

#: Page connection -> when it last said it was focused. Absent means not focused.
_focused: dict[Any, float] = {}
#: Hears each refusal (the page's quiet line); set by `serve_shims`' caller.
_on_refusal: Callable[[str], Any] | None = None
#: Per kind ("read", "write"): refusals not yet told, when one was last told, and the timer that tells the rest.
_refusals: dict[str, int] = {}
_last_refusal: dict[str, float] = {}
_flushes: dict[str, asyncio.TimerHandle] = {}
#: (read at, the environment): `systemctl --user show-environment` is not run per request.
_desktop_cache: tuple[float, dict[str, str]] | None = None


def report(connection: Any, focused: bool, now: float | None = None) -> None:
    """A page's own say-so about its window, at the moment it is sent."""
    if focused:
        _focused[connection] = time.monotonic() if now is None else now
    else:
        _focused.pop(connection, None)


def drop(connection: Any) -> None:
    """A page that went away is not focused, whatever it last said."""
    _focused.pop(connection, None)


def is_focused(now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    return any(now - seen <= FOCUS_TTL_S for seen in _focused.values())


def socket_path() -> Path:
    set_to = read_env("PRONIS_CLIPBOARD_SOCKET")
    if set_to:
        return Path(set_to)
    run = read_env("XDG_RUNTIME_DIR") or f"/tmp/pronis-{os.getuid()}"
    return Path(run) / "pronis-clipboard.sock"


def _desktop() -> dict[str, str]:
    global _desktop_cache
    from surface.terminals.tmux import _desktop_env  # not at import: tmux imports this package

    now = time.monotonic()
    if _desktop_cache is None or now - _desktop_cache[0] > DESKTOP_TTL_S:
        _desktop_cache = (now, {**os.environ, **_desktop_env()})
    return _desktop_cache[1]


def _tool(op: str, selection: str, mime: str, env: dict[str, str]) -> list[str] | None:
    """The real program's argv for `op`, from the display the gateway holds; None without one.

    Wayland first: KWin shares the clipboard with X programs only while an X window is active,
    and the cockpit's is a Wayland one, so `xclip` finds nothing there. GNOME is the exception:
    it shares it always, and `wl-paste` there has to take the focus to read."""
    def has(prog: str) -> bool:
        return shutil.which(prog, path=env.get("PATH")) is not None

    x = bool(env.get("DISPLAY")) and has("xclip")
    gnome = "GNOME" in env.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    prog = "wl-copy" if op == "write" else "wl-paste"
    # A write goes through `wlclip`: by itself wl-copy may open a window that takes the focus from
    # the cockpit. So may wl-paste, which is why `run` asks `wlclip` first and this only after.
    through = [sys.executable, "-m", "surface.wlclip", prog] if op == "write" else [prog]
    if env.get("WAYLAND_DISPLAY") and selection != "secondary" and not (gnome and x) and has(prog):
        argv = [*through, *(["--primary"] if selection == "primary" else [])]
        if op == "write":
            return [*argv, "--type", mime or "text/plain"]  # untyped, it would guess: text as HTML
        if mime == "TARGETS":
            return [*argv, "--list-types"]
        return [*argv, "--no-newline", *(["--type", mime] if mime else [])]
    if x:
        return ["xclip", "-selection", selection, *(["-t", mime] if mime else []), "-i" if op == "write" else "-o"]
    return None


def run(request: dict[str, Any]) -> dict[str, Any]:
    """Run one already-allowed request on the real clipboard: `{op, selection, mime, data}`
    (data base64) -> `{ok: true, data}` or `{error}`. Blocking; call it in a thread."""
    op, selection = request.get("op"), request.get("selection") or "clipboard"
    mime = request.get("mime") or ""
    if op not in ("read", "write") or selection not in SELECTIONS or not isinstance(mime, str):
        return {"error": "not a clipboard request"}
    try:
        data = base64.b64decode(request.get("data") or "", validate=True)
    except ValueError:
        return {"error": "data is not base64"}
    if len(data) > MAX_BYTES:
        return {"error": f"more than {MAX_BYTES // 2**20} MiB is too much for the clipboard"}
    deadline = time.monotonic() + TOOL_TIMEOUT_S
    env = _desktop()
    argv = _tool(op, selection, mime, env)
    if argv is None:
        _forget_desktop()  # the display may have come up since it was read
        return {"error": "this computer has no clipboard program for the desktop"}
    name = argv[3] if argv[0] == sys.executable else argv[0]  # the program's, not `wlclip`'s interpreter
    out = None
    try:
        if name == "wl-paste" and (display := desk_idle.socket_path(env)):
            # Here, not in a process: Python's start is 50 ms, and one image paste reads several times.
            with contextlib.suppress(wlclip.Unsupported):
                out = wlclip.read(display, primary=selection == "primary", mime=mime or None,
                                  timeout=max(0.1, deadline - time.monotonic()))
    except (OSError, LookupError) as exc:
        if isinstance(exc, OSError):
            _forget_desktop()
        return {"error": f"{name}: {exc}"}
    if out is not None:
        return _read_reply(out, request)
    try:
        # A write must not hold a pipe: xclip (and wl-copy) fork a child that owns the selection
        # and keeps the stdout and stderr they inherited, so `run` would wait out its timeout
        # and fail. A file holds the tool's words without that.
        with tempfile.TemporaryFile() as words:
            done = subprocess.run(
                argv, input=data if op == "write" else None, env=env,
                stdout=subprocess.DEVNULL if op == "write" else subprocess.PIPE,
                stderr=words, timeout=max(0.1, deadline - time.monotonic()), check=False,
            )
            words.seek(0)
            said = words.read(ERROR_CHARS).decode(errors="replace").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        _forget_desktop()
        return {"error": f"{name}: {exc}"}
    if done.returncode != 0:
        # An empty selection is no reason to read the desktop again; a lost display is.
        if any(w in said.lower() for w in DISPLAY_LOST):
            _forget_desktop()
        return {"error": f"{name}: {said or f'found nothing to {op} for {mime or selection}'}"}
    return _read_reply(done.stdout or b"", request)


def _read_reply(out: bytes, request: dict[str, Any]) -> dict[str, Any]:
    if request["op"] == "read" and request.get("no_newline") is True:
        out = out.removesuffix(b"\n")  # xclip -r trims on output too
    return {"ok": True, "data": base64.b64encode(out).decode()}


def _forget_desktop() -> None:
    global _desktop_cache
    _desktop_cache = None


def _tell_refusals(kind: str, what: str, now: float, counted_now: bool) -> None:
    """`counted_now`: the refusal being told is itself among the count, so it is not "more"."""
    count = _refusals.pop(kind, 0) - counted_now
    _last_refusal[kind] = now
    more = f" ({count} more)" if count > 0 else ""
    logger.warning("clipboard: refused a pane's %s%s, the cockpit window is not in focus", what, more)
    if _on_refusal:
        _on_refusal(f"a pane's clipboard {what} refused{more}: window not in focus")


def _refuse(request: dict[str, Any], now: float | None = None) -> None:
    """Log and announce a refusal, at most once per `REFUSAL_EVERY_S` for reads and again for
    writes, then the count that followed when that window ends: a program that loops on
    `xclip -o` must not flood the log or the page, nor leave the loop unreported."""
    now = time.monotonic() if now is None else now
    kind = "write" if request.get("op") == "write" else "read"
    what = f"{request.get('op')} {request.get('mime') or request.get('selection') or ''}".strip()
    _refusals[kind] = _refusals.get(kind, 0) + 1
    since = now - _last_refusal[kind] if kind in _last_refusal else REFUSAL_EVERY_S
    if since >= REFUSAL_EVERY_S:
        _tell_refusals(kind, what, now, True)
        return
    if kind not in _flushes:
        with contextlib.suppress(RuntimeError):  # no loop: nothing to time it, the next window tells
            loop = asyncio.get_running_loop()

            def later() -> None:
                _flushes.pop(kind, None)
                if _refusals.get(kind, 0) > 0:
                    _tell_refusals(kind, what, time.monotonic(), False)

            _flushes[kind] = loop.call_later(REFUSAL_EVERY_S - since, later)


async def _read_request(reader: asyncio.StreamReader) -> dict[str, Any]:
    try:
        line = await asyncio.wait_for(reader.readline(), TOOL_TIMEOUT_S)
    except (asyncio.LimitOverrunError, ValueError):  # readline raises ValueError past the limit
        return {"error": f"more than {MAX_BYTES // 2**20} MiB is too much for the clipboard"}
    try:
        request = json.loads(line)
    except ValueError:
        request = None
    return request if isinstance(request, dict) else {"error": "not a clipboard request"}


async def _answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        request = await _read_request(reader)
        if "error" in request and "op" not in request:
            reply: dict[str, Any] = request
        elif not is_focused():
            # Checked here, at the moment of use, never when the shim was started.
            _refuse(request)
            reply = {"error": "the cockpit window is not in focus, so the clipboard is out of reach"}
        else:
            reply = await asyncio.to_thread(run, request)
        writer.write(json.dumps(reply).encode() + b"\n")
        await writer.drain()
    except (TimeoutError, ConnectionError):
        pass
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await writer.wait_closed()


def _private_dir(path: Path) -> None:
    """The socket's directory, made owner-only; an existing one that is not ours is refused,
    never reused (a fallback under /tmp is a name anyone can pre-create)."""
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    except FileExistsError:
        pass
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise PermissionError(f"{path} is not a private directory of this user; the clipboard socket is not started")


async def _answers(path: Path) -> bool:
    """Whether a server listens on this socket now; one left by a server that stopped refuses."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(path)), TOOL_TIMEOUT_S)
    except OSError:  # TimeoutError is one
        return False
    writer.close()
    return True


async def serve_shims(on_refusal: Callable[[str], Any] | None = None) -> asyncio.AbstractServer:
    """Listen for the shims on `socket_path()`, owner-only; the caller closes the server."""
    global _on_refusal
    _on_refusal = on_refusal
    path = socket_path()
    _private_dir(path.parent)
    if await _answers(path):
        # A second gateway (a check's, a test's) would leave every open tab without a clipboard.
        raise FileExistsError(f"{path} is in use by a server that is running")
    # unlink() removes a symlink itself, never what it points at; only a stale socket is ours to remove.
    if path.is_socket() or path.is_symlink():
        path.unlink()
    # The directory is owner-only and checked, so the socket is reachable by no one else before
    # this narrows it; no process-wide umask is touched for it, the gateway has other threads.
    server = await asyncio.start_unix_server(_answer, str(path), limit=MAX_BYTES * 2)
    try:
        path.chmod(0o600)
    except OSError:
        server.close()  # never left listening on a socket that was not narrowed
        await server.wait_closed()
        raise
    return server


@contextlib.asynccontextmanager
async def shims(
    on_refusal: Callable[[str], Any] | None, on_failure: Callable[[str], Any],
) -> AsyncIterator[asyncio.AbstractServer | None]:
    """`serve_shims` for the gateway's `async with`: a clipboard that cannot start (an unsafe
    socket directory, a socket that will not bind) is logged and handed to `on_failure`, which
    shows one notice, and the gateway serves on; panes then reach no clipboard (they have no
    display either), which the shim says in its own words."""
    try:
        server = await serve_shims(on_refusal)
    except OSError as exc:
        logger.warning("clipboard: the terminal clipboard is off: %s", exc)
        try:
            await on_failure(f"The terminal clipboard is off for this session, so programs in tabs cannot copy or paste. {exc}")
        except Exception:  # noqa: BLE001 - a notice that cannot be shown must not stop the gateway
            logger.exception("clipboard: the notice that the clipboard is off could not be shown")
        server = None
    try:
        yield server
    finally:
        if server is not None:
            server.close()
            await server.wait_closed()

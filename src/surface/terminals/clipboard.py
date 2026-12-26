"""The desktop clipboard for programs in a pane, only while the cockpit window has the focus.

A pane has no `DISPLAY` or `WAYLAND_DISPLAY` (`tmux._create_session`), so `xclip`, `xsel`,
`wl-copy` and `wl-paste` there are the shims in `clipshim/` (first on the pane's PATH), which
ask this socket. The gateway holds the real display: it runs the real tool for the shim
only while a cockpit page reported its window focused a moment ago, and refuses otherwise
(an agent in a background tab cannot read what was copied in another app, nor replace it).
The refusal is a log line and a notice in the page's terminal status, never a queue.

Fails closed: no page connected, a page that reloaded and has not reported yet, a page that
stopped reporting (`FOCUS_TTL_S`) and a page that said "blurred" all read as unfocused.

Limit: a program that finds the display another way (`systemctl --user show-environment`,
the X socket under `/tmp/.X11-unix`) bypasses the shim; this stops the accidental and the
prompt-injected `xclip -o`, not a process set on it. `tests/test_clipboard_guard.py` runs it.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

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

#: One tool call's budget: a selection owner that never answers must not hold the shim.
TOOL_TIMEOUT_S = 5.0

SELECTIONS = ("clipboard", "primary", "secondary")

#: Page connection -> when it last said it was focused. Absent means not focused.
_focused: dict[Any, float] = {}
#: Hears each refusal (the page's quiet line); set by `serve_shims`' caller.
_on_refusal: Callable[[str], Any] | None = None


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
    from surface.terminals.tmux import _desktop_env  # not at import: tmux imports this package

    return {**os.environ, **_desktop_env()}


def _tool(op: str, selection: str, mime: str, env: dict[str, str]) -> list[str] | None:
    """The real program's argv for `op`, from the display the gateway holds; None without one."""
    if env.get("DISPLAY") and shutil.which("xclip", path=env.get("PATH")):
        argv = ["xclip", "-selection", selection]
        if mime:
            argv += ["-t", mime]
        return [*argv, "-i" if op == "write" else "-o"]
    if env.get("WAYLAND_DISPLAY") and selection != "secondary":
        prog = "wl-copy" if op == "write" else "wl-paste"
        if shutil.which(prog, path=env.get("PATH")):
            argv = [prog, *(["--primary"] if selection == "primary" else [])]
            if op == "read":
                argv += ["--list-types"] if mime == "TARGETS" else ["--no-newline", *(["--type", mime] if mime else [])]
            elif mime:
                argv += ["--type", mime]
            return argv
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
    env = _desktop()
    argv = _tool(op, selection, mime, env)
    if argv is None:
        return {"error": "this computer has no clipboard program for the desktop"}
    try:
        # stderr to DEVNULL: xclip forks to own the selection and keeps the pipe it inherits.
        done = subprocess.run(
            argv, input=data if op == "write" else None, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=TOOL_TIMEOUT_S, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": f"{argv[0]}: {exc}"}
    if done.returncode != 0:
        return {"error": f"{argv[0]} found nothing to {op} for {mime or selection}"}
    return {"ok": True, "data": base64.b64encode(done.stdout or b"").decode()}


async def _answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        line = await asyncio.wait_for(reader.readline(), TOOL_TIMEOUT_S)
        try:
            request = json.loads(line)
        except ValueError:
            request = None
        if not isinstance(request, dict):
            reply: dict[str, Any] = {"error": "not a clipboard request"}
        elif not is_focused():
            # Checked here, at the moment of use, never when the shim was started.
            what = f"{request.get('op')} {request.get('mime') or request.get('selection') or ''}".strip()
            logger.warning("clipboard: refused a pane's %s, the cockpit window is not in focus", what)
            if _on_refusal:
                _on_refusal(f"a pane's clipboard {what} refused: window not in focus")
            reply = {"error": "the cockpit window is not in focus, so the clipboard is out of reach"}
        else:
            reply = await asyncio.to_thread(run, request)
        writer.write(json.dumps(reply).encode() + b"\n")
        await writer.drain()
    except (TimeoutError, ConnectionError, asyncio.LimitOverrunError, ValueError):
        pass
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await writer.wait_closed()


async def serve_shims(on_refusal: Callable[[str], Any] | None = None) -> asyncio.AbstractServer:
    """Listen for the shims on `socket_path()`, owner-only; the caller closes the server."""
    global _on_refusal
    _on_refusal = on_refusal
    path = socket_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        path.unlink()  # a socket left by a gateway that died
    server = await asyncio.start_unix_server(_answer, str(path), limit=MAX_BYTES * 2)
    path.chmod(0o600)
    return server

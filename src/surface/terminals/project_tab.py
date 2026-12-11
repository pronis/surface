"""A cockpit tab seen from another terminal (Zed's, any other): start one in a project
folder, or join one already working there.

`new <launcher> [folder]` asks the cockpit's own `/terminal` socket for the launch,
exactly as its "+" row does, so the tab is recorded, restored after a reboot and shown
in the tab row; then this terminal attaches to the same tmux session. `attach [folder]`
lists the live tabs whose folder is that one or under it and attaches to the one picked.
Closing this terminal only detaches: the session goes on in the cockpit.

    python -m surface.terminals.project_tab new claude "$ZED_WORKTREE_ROOT"
    python -m surface.terminals.project_tab attach "$ZED_WORKTREE_ROOT"

The socket is the cockpit's alone (`gateway.handler`), so this presents the `cockpit`
token from the owner's token store, read in-process and never printed.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

from surface.config import (
    COCKPIT,
    DEFAULT_PORT,
    DEFAULT_TOKEN_DIR,
    DEFAULT_TOKEN_FILE,
    read_tokens,
    token_for,
)
from surface.pronis_env import env as read_env
from surface.terminals import tmux

#: How long the socket may take to answer each step before this gives up.
STEP_S = 15.0


def _url() -> str:
    host = read_env("PRONIS_SURFACE_HOST", "127.0.0.1")
    return f"ws://{host}:{read_env('PRONIS_SURFACE_PORT', DEFAULT_PORT)}/terminal"


def _token() -> str:
    tokens = read_tokens(
        Path(read_env("PRONIS_TOKEN_DIR", DEFAULT_TOKEN_DIR)).expanduser(),
        Path(read_env("PRONIS_TOKEN_FILE", DEFAULT_TOKEN_FILE)).expanduser(),
    )
    return token_for(tokens, COCKPIT)


async def _frame(connection, *keys: str) -> dict:
    """The next frame carrying one of `keys`; an `error` frame ends the run."""
    async with asyncio.timeout(STEP_S):
        async for raw in connection:
            if isinstance(raw, bytes):
                continue
            frame = json.loads(raw)
            if "error" in frame:
                raise RuntimeError(frame["error"])
            if any(key in frame for key in keys):
                return frame
    raise RuntimeError("the cockpit closed the socket")


async def open_tab(connection, launcher: str, folder: Path, cols: int, rows: int) -> str:
    """Launch `launcher` in `folder` over an open `/terminal` socket; the session's name."""
    await _frame(connection, "cwd")  # the opening listing: the socket is ready
    await connection.send(json.dumps({"cd": str(folder)}))
    listing = await _frame(connection, "cwd")
    # The socket pins a folder outside the home to the home without saying so.
    if Path(listing["cwd"]) != folder:
        raise RuntimeError(f"the cockpit opens tabs only under the home, not in {folder}")
    await connection.send(json.dumps({"launch": launcher, "cols": cols, "rows": rows}))
    return (await _frame(connection, "started"))["session"]


async def _open(launcher: str, folder: Path) -> str:
    import websockets  # here, so `attach` and the tests of the pure parts never need it

    size = shutil.get_terminal_size()
    async with websockets.connect(
        _url(), additional_headers={"x-pronis-token": _token()}, max_size=None,
    ) as connection:
        return await open_tab(connection, launcher, folder, size.columns, size.lines)


def tabs_in(folder: Path) -> list[tuple[str, str]]:
    """(session, its folder) for each live cockpit tab in `folder` or under it, oldest first."""
    listed = tmux._tmux("list-sessions", "-F", "#{session_created}\t#{session_name}\t#{session_path}")
    found = []
    for line in sorted(listed.stdout.splitlines()):
        _, name, path = (line.split("\t", 2) + ["", ""])[:3]
        here = Path(path)
        if tmux.SESSION_RE.match(name) and (here == folder or folder in here.parents):
            found.append((name, path))
    return found


def attach_argv(name: str) -> list[str]:
    """The same server, socket and config the cockpit's own attachments use."""
    return ["tmux", "-L", tmux.socket_name(), "-f", str(tmux.TMUX_CONF), "attach-session", "-t", f"={name}"]


def _pick(tabs: list[tuple[str, str]], folder: Path) -> str | None:
    if not tabs:
        print(f"No cockpit tab is open in {folder} or under it.")
        return None
    if len(tabs) == 1:
        return tabs[0][0]
    for i, (name, path) in enumerate(tabs, 1):
        print(f"{i}. {name}  {path}")
    answer = input("Which one? ").strip()
    return tabs[int(answer) - 1][0] if answer.isdigit() and 0 < int(answer) <= len(tabs) else None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    usage = "usage: project_tab new <launcher> [folder] | attach [folder]"
    if not args or args[0] not in ("new", "attach") or (args[0] == "new" and len(args) < 2):
        print(usage, file=sys.stderr)
        return 2
    rest = args[2:] if args[0] == "new" else args[1:]
    folder = Path(rest[0] if rest else os.getcwd()).expanduser().resolve()
    try:
        if args[0] == "new":
            name = asyncio.run(_open(args[1], folder))
        else:
            name = _pick(tabs_in(folder), folder)
            if name is None:
                return 1
    except (RuntimeError, OSError, TimeoutError) as exc:
        print(f"Could not open the cockpit tab: {exc}", file=sys.stderr)
        return 1
    os.execvp("tmux", attach_argv(name))


if __name__ == "__main__":
    sys.exit(main())

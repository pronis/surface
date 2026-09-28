"""Who is on the tailnet — the two dots under the cockpit's face.

One question asked of `tailscale status --json` and folded to what the header
draws: whether the server node is online, and which nodes owned by someone
other than this box's own login are online right now. Read-only; tailscale
answers from its local daemon, so a down network is `online: false`, not a hang.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os

#: The node the first dot tracks, by its tailscale hostname.
SERVER_ENV = "HAI_TAILNET_SERVER"
DEFAULT_SERVER = "hai"
TIMEOUT_S = 10.0


def fold(status: dict, server: str) -> dict:
    """`tailscale status --json` down to `{server: {...}, others: [...]}`."""
    me = status.get("Self") or {}
    users = status.get("User") or {}
    nodes = [me, *(status.get("Peer") or {}).values()]
    host = next((n for n in nodes if (n.get("HostName") or "").lower() == server.lower()), None)
    # Self's own `Online` is the daemon's link to the coordination server.
    online = bool(host and host.get("Online"))
    others = sorted(
        (users.get(str(n.get("UserID")), {}).get("LoginName") or n.get("HostName") or "?")
        .split("@")[0] + " · " + (n.get("HostName") or "?")
        for n in nodes[1:]
        if n.get("Online") and n.get("UserID") != me.get("UserID")
    )
    return {"server": {"name": server, "known": host is not None, "online": online},
            "others": others}


async def read(argv: list[str] | None = None) -> dict:
    proc = await asyncio.create_subprocess_exec(
        *(argv or ["tailscale", "status", "--json"]),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        raise RuntimeError(f"tailscale status timed out after {TIMEOUT_S:.0f}s") from None
    # A stopped daemon still prints JSON (BackendState "Stopped"), exit 1.
    try:
        status = json.loads(out)
    except ValueError:
        raise RuntimeError(f"tailscale status exited {proc.returncode} without JSON") from None
    return fold(status, os.environ.get(SERVER_ENV) or DEFAULT_SERVER)

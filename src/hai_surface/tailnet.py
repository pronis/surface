"""Who is on the tailnet — the two dots under the cockpit's face.

One question asked of `tailscale status --json` and folded to what the header
draws: whether the server node is online, and every node owned by someone
other than this box's own login, with when tailscale last saw each one.
Read-only; tailscale answers from its local daemon, so a down network is
`online: false`, not a hang.

Beside it, the newest commit by each other author across the composition's
repos (the root and its `hai-*` sidecars), read off the local refs `git_sync`
keeps fetched. Another author is anyone whose name and email both lack the
root's `user.name`; EvolveJarvis is left out, its other authors are upstream.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from datetime import datetime
from pathlib import Path

#: The node the first dot tracks, by its tailscale hostname.
SERVER_ENV = "HAI_TAILNET_SERVER"
DEFAULT_SERVER = "hai"
TIMEOUT_S = 10.0
#: The composition root: this repo's parent.
ROOT = Path(__file__).resolve().parents[3]


def _seen(node: dict) -> str | None:
    """`LastSeen`, or None where tailscale writes the zero time (this box itself,
    and a node it has no record for)."""
    seen = node.get("LastSeen") or ""
    return None if not seen or seen.startswith("0001-") else seen


def fold(status: dict, server: str) -> dict:
    """`tailscale status --json` down to `{server: {...}, others: [...]}`.

    `others` is every node owned by another login, online first, then the most
    recently seen, each with the ISO time tailscale last saw it."""
    me = status.get("Self") or {}
    users = status.get("User") or {}
    nodes = [me, *(status.get("Peer") or {}).values()]
    host = next((n for n in nodes if (n.get("HostName") or "").lower() == server.lower()), None)
    others = [
        {"who": (users.get(str(n.get("UserID")), {}).get("LoginName") or "?").split("@")[0],
         "host": n.get("HostName") or "?",
         "online": bool(n.get("Online")),
         "last_seen": _seen(n)}
        for n in nodes[1:] if n.get("UserID") != me.get("UserID")
    ]
    others.sort(key=lambda o: o["last_seen"] or "", reverse=True)
    others.sort(key=lambda o: not o["online"])
    # Self's own `Online` is the daemon's link to the coordination server.
    return {"server": {"name": server, "known": host is not None,
                       "online": bool(host and host.get("Online")),
                       "last_seen": _seen(host or {})},
            "others": others}


def fold_commits(logs: dict[str, str], me: str) -> list[dict]:
    """Per repo `git log` lines (`%aI\t%an\t%ae\t%s`) down to each other
    author's newest commit, newest first."""
    newest: dict[str, dict] = {}
    me = me.lower()
    for repo, log in logs.items():
        for line in log.splitlines():
            at, name, email, subject = (line.split("\t", 3) + ["", "", ""])[:4]
            if not at or "[bot]" in name or (me and (me in name.lower() or me in email.lower())):
                continue
            # %aI carries its own offset, so compare instants, not strings.
            seen = newest.get(name)
            if seen is None or _instant(at) > _instant(seen["at"]):
                newest[name] = {"who": name, "repo": repo, "at": at, "subject": subject}
    return sorted(newest.values(), key=lambda c: _instant(c["at"]), reverse=True)


def _instant(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


async def _run(argv: list[str]) -> tuple[int | None, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        raise RuntimeError(f"{argv[0]} timed out after {TIMEOUT_S:.0f}s") from None
    return proc.returncode, out


async def commits(root: Path = ROOT) -> list[dict]:
    repos = [root, *sorted(p for p in root.glob("hai-*") if (p / ".git").exists())]
    _, me = await _run(["git", "-C", str(root), "config", "user.name"])
    logs = {}
    for repo in repos:
        _, out = await _run(["git", "-C", str(repo), "log", "--all",
                             "--format=%aI%x09%an%x09%ae%x09%s"])
        logs[repo.name] = out.decode(errors="replace")
    return fold_commits(logs, me.decode().strip())


async def read(argv: list[str] | None = None) -> dict:
    code, out = await _run(argv or ["tailscale", "status", "--json"])
    # A stopped daemon still prints JSON (BackendState "Stopped"), exit 1.
    try:
        status = json.loads(out)
    except ValueError:
        raise RuntimeError(f"tailscale status exited {code} without JSON") from None
    folded = fold(status, os.environ.get(SERVER_ENV) or DEFAULT_SERVER)
    folded["commits"] = await commits()
    return folded

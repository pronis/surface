"""Who is on the tailnet — the two dots under the cockpit's face.

One question asked of `tailscale status --json` and folded to what the header
draws: whether the server node is online, and each login other than this
box's own, by its most recent node, with when tailscale last saw it.
Read-only; tailscale answers from its local daemon, so a down network is
`online: false`, not a hang.

Beside it, the newest commit by each other author across the composition's
repos (the root and its sidecars), read off the local refs `git_sync`
keeps fetched, and the owner's own newest as the server's last commit. Another
author is anyone whose name and email both lack the root's `user.name`;
`engine` is left out, its other authors are upstream.

A Matrix address cannot be read off a tailnet login, so the owner may name it
once in `people.json` (`PRONIS_PEOPLE_FILE`, default `~/.config/pronis/people.json`):
`{"people": {"<tailnet login>": {"matrix": "@<name>:<server>"}}}`. A login
matches with or without its `@provider`, in any case; a named address is what
the list's Message opens.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime
from pathlib import Path

from surface import statefile
from surface.pronis_env import env as read_env

#: The node the first dot tracks, by its tailscale hostname.
SERVER_ENV = "PRONIS_TAILNET_SERVER"
DEFAULT_SERVER = "hai"
TIMEOUT_S = 10.0
#: The composition root: this repo's parent.
ROOT = Path(__file__).resolve().parents[3]
PEOPLE_FILE = "~/.config/pronis/people.json"


def _seen(node: dict) -> str | None:
    """`LastSeen`, or None where tailscale writes the zero time (this box itself,
    and a node it has no record for)."""
    seen = node.get("LastSeen") or ""
    return None if not seen or seen.startswith("0001-") else seen


def fold(status: dict, server: str) -> dict:
    """`tailscale status --json` down to `{server: {...}, others: [...]}`.

    `others` is one row per other login, named by its most recent node (an
    online one, else the latest seen), and ordered the same way. `servers` names every node of that login by its MagicDNS
    name, which is also the Matrix server name a box of the composition on it takes."""
    me = status.get("Self") or {}
    users = status.get("User") or {}
    nodes = [me, *(status.get("Peer") or {}).values()]
    host = next((n for n in nodes if (n.get("HostName") or "").lower() == server.lower()), None)
    by_login: dict = {}
    for n in nodes[1:]:
        if n.get("UserID") == me.get("UserID"):
            continue
        row = {"who": (users.get(str(n.get("UserID")), {}).get("LoginName") or "?").split("@")[0],
               "host": n.get("HostName") or "?",
               "online": bool(n.get("Online")),
               "last_seen": _seen(n),
               "servers": []}
        best = by_login.setdefault(n.get("UserID"), row)
        if (row["online"], row["last_seen"] or "") > (best["online"], best["last_seen"] or ""):
            best = by_login[n.get("UserID")] = {**row, "servers": best["servers"]}
        dns = (n.get("DNSName") or "").rstrip(".").lower()
        if dns:
            best["servers"].append(dns)
    others = list(by_login.values())
    others.sort(key=lambda o: o["last_seen"] or "", reverse=True)
    others.sort(key=lambda o: not o["online"])
    # Self's own `Online` is the daemon's link to the coordination server.
    return {"server": {"name": server, "known": host is not None,
                       "online": bool(host and host.get("Online")),
                       "last_seen": _seen(host or {})},
            "others": others}


#: Written by `memory_write` under the owner's name, never by the owner's hand.
MACHINE_REPOS = {"memoryfield"}


def fold_commits(logs: dict[str, str], me: str) -> tuple[list[dict], dict | None]:
    """Per repo `git log` lines (`%aI\t%an\t%ae\t%H\t%s`) down to each other
    author's newest commit, newest first, and the owner's own newest — the
    server's last commit, since the owner is the one who commits there."""
    newest: dict[str, dict] = {}
    mine = None
    me = me.lower()
    for repo, log in logs.items():
        for line in log.splitlines():
            at, name, email, sha, subject = (line.split("\t", 4) + ["", "", "", ""])[:5]
            if not at or "[bot]" in name:
                continue
            row = {"who": name, "repo": repo, "at": at, "sha": sha, "subject": subject}
            # %aI carries its own offset, so compare instants, not strings.
            if me and (me in name.lower() or me in email.lower()):
                if repo not in MACHINE_REPOS and (
                        mine is None or _instant(at) > _instant(mine["at"])):
                    mine = row
                continue
            seen = newest.get(name)
            if seen is None or _instant(at) > _instant(seen["at"]):
                newest[name] = row
    return sorted(newest.values(), key=lambda c: _instant(c["at"]), reverse=True), mine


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


async def commits(root: Path = ROOT, me: str = "") -> tuple[list[dict], dict | None]:
    """`fold_commits` over every repo."""
    logs = {}
    for repo in _repos(root):
        _, out = await _run(["git", "-C", str(repo), "log", "--all",
                             "--format=%aI%x09%an%x09%ae%x09%H%x09%s"])
        logs[repo.name] = out.decode(errors="replace")
    return fold_commits(logs, me)


def named_people() -> dict[str, dict]:
    """`people.json` as {login before its @, lowercased: {"matrix"?}},
    string fields only; empty when the file is absent. A file that is not JSON
    raises ValueError, so a typo shows instead of reading as nobody."""
    path = Path(read_env("PRONIS_PEOPLE_FILE", PEOPLE_FILE)).expanduser()
    raw = statefile.read_json(path, {})
    listed = raw.get("people") if isinstance(raw, dict) else None
    if not isinstance(listed, dict):
        return {}
    return {login.split("@")[0].lower(): {k: v for k, v in entry.items()
                                          if k == "matrix" and isinstance(v, str) and v}
            for login, entry in listed.items() if isinstance(login, str) and isinstance(entry, dict)}


def _repos(root: Path) -> list[Path]:
    """The root and the checkouts in it, without the engine's, and without the links an older setup left."""
    return [root, *sorted(p for p in root.iterdir()
                          if p.name != "engine" and not p.is_symlink() and (p / ".git").exists())]


async def read(argv: list[str] | None = None) -> dict:
    code, out = await _run(argv or ["tailscale", "status", "--json"])
    # A stopped daemon still prints JSON (BackendState "Stopped"), exit 1.
    try:
        status = json.loads(out)
    except ValueError:
        raise RuntimeError(f"tailscale status exited {code} without JSON") from None
    folded = fold(status, read_env(SERVER_ENV) or DEFAULT_SERVER)
    _, me = await _run(["git", "-C", str(ROOT), "config", "user.name"])
    folded["commits"], folded["server"]["commit"] = await commits(ROOT, me.decode().strip())
    mapped = named_people()
    for row in folded["others"]:
        matrix = mapped.get(row["who"].lower(), {}).get("matrix")
        if matrix:
            row["matrix"] = matrix
    return folded

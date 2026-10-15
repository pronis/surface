"""Who is on the tailnet — the two dots under the cockpit's face.

One question asked of `tailscale status --json` and folded to what the header
draws: whether the server node is online, and every node owned by someone
other than this box's own login, with when tailscale last saw each one.
Read-only; tailscale answers from its local daemon, so a down network is
`online: false`, not a hang.

Beside it, the newest commit by each other author across the composition's
repos (the root and its `hai-*` sidecars), read off the local refs `git_sync`
keeps fetched, and the owner's own newest as the server's last commit. Another
author is anyone whose name and email both lack the root's `user.name`;
EvolveJarvis is left out, its other authors are upstream.

Each person also carries `forgejo`: their activity on the composition's Forgejo
(the root's `forgejo` remote), which is where a click on a dot goes. A git
author name and a tailnet login are not Forgejo account names, so
`HAI_FORGEJO_PEOPLE` maps them (`Sam=sam,sam-gh=sam`); anyone unmapped
gets Forgejo's user search for their name instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

#: The node the first dot tracks, by its tailscale hostname.
SERVER_ENV = "HAI_TAILNET_SERVER"
DEFAULT_SERVER = "hai"
TIMEOUT_S = 10.0
#: The composition root: this repo's parent.
ROOT = Path(__file__).resolve().parents[3]
#: `name=account,...`: a git author name or tailnet login to its Forgejo account.
PEOPLE_ENV = "HAI_FORGEJO_PEOPLE"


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


#: Written by `memory_write` under the owner's name, never by the owner's hand.
MACHINE_REPOS = {"hai-memoryfield"}


def fold_commits(logs: dict[str, str], me: str) -> tuple[list[dict], dict | None]:
    """Per repo `git log` lines (`%aI\t%an\t%ae\t%s`) down to each other
    author's newest commit, newest first, and the owner's own newest — the
    server's last commit, since the owner is the one who commits there."""
    newest: dict[str, dict] = {}
    mine = None
    me = me.lower()
    for repo, log in logs.items():
        for line in log.splitlines():
            at, name, email, subject = (line.split("\t", 3) + ["", "", ""])[:4]
            if not at or "[bot]" in name:
                continue
            row = {"who": name, "repo": repo, "at": at, "subject": subject}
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
    logs = {}
    for repo in _repos(root):
        _, out = await _run(["git", "-C", str(repo), "log", "--all",
                             "--format=%aI%x09%an%x09%ae%x09%s"])
        logs[repo.name] = out.decode(errors="replace")
    return fold_commits(logs, me)


def forgejo_base(remote: str) -> str | None:
    """The web root of the Forgejo serving `remote` (`https://host/owner/repo.git`),
    or None for a remote that is not http(s) — an ssh URL names no web page."""
    parts = urlsplit(remote.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    # Forgejo may sit under a sub-path; the last two segments are owner/repo.
    path = "/".join(parts.path.rstrip("/").split("/")[:-2])
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    return f"{parts.scheme}://{host}{path}"


def parse_people(text: str) -> dict[str, str]:
    """`HAI_FORGEJO_PEOPLE` as {lowercased name: account}; a malformed pair is skipped."""
    pairs = (item.split("=", 1) for item in text.split(",") if "=" in item)
    return {k.strip().lower(): v.strip() for k, v in pairs if k.strip() and v.strip()}


def profile(base: str | None, who: str, people: dict[str, str]) -> str | None:
    """Where `who`'s changes across every repo are on Forgejo: their activity feed,
    or the user search for their name while no account is mapped to it."""
    if not base or not who:
        return None
    account = people.get(who.lower())
    if account:
        return f"{base}/{quote(account)}?tab=activity"
    return f"{base}/explore/users?q={quote(who)}"


def _repos(root: Path) -> list[Path]:
    return [root, *sorted(p for p in root.glob("hai-*") if (p / ".git").exists())]


async def read(argv: list[str] | None = None) -> dict:
    code, out = await _run(argv or ["tailscale", "status", "--json"])
    # A stopped daemon still prints JSON (BackendState "Stopped"), exit 1.
    try:
        status = json.loads(out)
    except ValueError:
        raise RuntimeError(f"tailscale status exited {code} without JSON") from None
    folded = fold(status, os.environ.get(SERVER_ENV) or DEFAULT_SERVER)
    _, me = await _run(["git", "-C", str(ROOT), "config", "user.name"])
    _, remote = await _run(["git", "-C", str(ROOT), "remote", "get-url", "forgejo"])
    me = me.decode().strip()
    folded["commits"], folded["server"]["commit"] = await commits(ROOT, me)
    base = forgejo_base(remote.decode())
    people = parse_people(os.environ.get(PEOPLE_ENV) or "")
    # The server dot is the owner's: they are the one committing there.
    folded["server"]["forgejo"] = profile(base, me, people)
    for row in (*folded["others"], *folded["commits"]):
        row["forgejo"] = profile(base, row["who"], people)
    return folded

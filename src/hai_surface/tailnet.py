"""Who is on the tailnet — the two dots under the cockpit's face.

One question asked of `tailscale status --json` and folded to what the header
draws: whether the server node is online, and each login other than this
box's own, by its most recent node, with when tailscale last saw it.
Read-only; tailscale answers from its local daemon, so a down network is
`online: false`, not a hang.

Beside it, the newest commit by each other author across the composition's
repos (the root and its `hai-*` sidecars), read off the local refs `git_sync`
keeps fetched, and the owner's own newest as the server's last commit. Another
author is anyone whose name and email both lack the root's `user.name`;
EvolveJarvis is left out, its other authors are upstream.

The owner and each other author also carry `forgejo`: their activity on the
composition's Forgejo (the root's `forgejo` remote), which is where a click on a
dot goes; each tailnet login carries one too, from Forgejo's user search. A git author name is not a Forgejo account, so Forgejo is asked:
`/api/v1/user` names the owner's, and each author's newest commit, looked up by
hash, names theirs. The credential is the one `git_sync` pushes with, so every
box resolves with no setting; where Forgejo cannot answer (no credential, an
account that has not enrolled the second factor, offline) the link is Forgejo's
user search for the name instead.

Neither a Forgejo account nor a Matrix address can be read off a tailnet login,
so the owner may name them once in `people.json` (`HAI_PEOPLE_FILE`, default
`~/.config/hai/people.json`): `{"people": {"<tailnet login>": {"forgejo":
"<account>", "matrix": "@<name>:<server>"}}}`. A login matches with or without
its `@provider`, in any case; a named account wins over the search, and a named
address is what the list's Message opens.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import subprocess
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from hai_surface import statefile

#: The node the first dot tracks, by its tailscale hostname.
SERVER_ENV = "HAI_TAILNET_SERVER"
DEFAULT_SERVER = "hai"
TIMEOUT_S = 10.0
#: The composition root: this repo's parent.
ROOT = Path(__file__).resolve().parents[3]
#: Forgejo accounts already resolved: by base for the owner, by (repo, sha) for
#: a commit. A commit's author never changes, so nothing here goes stale.
_OWNERS: dict[str, str] = {}
_AUTHORS: dict[tuple[str, str], str] = {}
PEOPLE_FILE = "~/.config/hai/people.json"
#: {(base, tailnet login name): Forgejo account}, found by `people`.
_PEOPLE: dict[tuple[str, str], str] = {}


def _seen(node: dict) -> str | None:
    """`LastSeen`, or None where tailscale writes the zero time (this box itself,
    and a node it has no record for)."""
    seen = node.get("LastSeen") or ""
    return None if not seen or seen.startswith("0001-") else seen


def fold(status: dict, server: str) -> dict:
    """`tailscale status --json` down to `{server: {...}, others: [...]}`.

    `others` is one row per other login, named by its most recent node (an
    online one, else the latest seen), and ordered the same way. `servers` names every node of that login by its MagicDNS
    name, which is also the Matrix server name a HAI box on it takes."""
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
MACHINE_REPOS = {"hai-memoryfield"}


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


async def commits(root: Path = ROOT, me: str = "") -> tuple[list[dict], dict | None, dict]:
    """`fold_commits` over every repo, plus each repo's `owner/name` on Forgejo."""
    logs, slugs = {}, {}
    for repo in _repos(root):
        _, out = await _run(["git", "-C", str(repo), "log", "--all",
                             "--format=%aI%x09%an%x09%ae%x09%H%x09%s"])
        logs[repo.name] = out.decode(errors="replace")
        _, remote = await _run(["git", "-C", str(repo), "remote", "get-url", "forgejo"])
        slugs[repo.name] = remote_slug(remote.decode())
    return (*fold_commits(logs, me), slugs)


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


def remote_slug(remote: str) -> str | None:
    """`owner/name` of a Forgejo remote, or None where there is none."""
    parts = remote.strip().removesuffix(".git").rstrip("/").split("/")
    return "/".join(parts[-2:]) if forgejo_base(remote) and len(parts) >= 5 else None


def profile(base: str | None, account: str | None, who: str) -> str | None:
    """Where a person's changes across every repo are on Forgejo: their account's
    activity feed, or the user search for `who` while Forgejo has not said whose."""
    if not base:
        return None
    if account:
        return f"{base}/{quote(account)}?tab=activity"
    return f"{base}/explore/users?q={quote(who)}" if who else None


def accounts(fetch, base: str, rows: list[dict], slugs: dict) -> tuple[str | None, dict]:
    """The owner's Forgejo account and {author name: account}, asked through
    `fetch(path) -> parsed JSON | None`; whatever Forgejo did not answer is left
    out and asked again on the next read."""
    if base not in _OWNERS:
        login = ((fetch("/api/v1/user") or {}).get("login"))
        if login:
            _OWNERS[base] = login
    found = {}
    for row in rows:
        slug, sha = slugs.get(row["repo"]), row.get("sha")
        if not slug or not sha:
            continue
        if (slug, sha) not in _AUTHORS:
            commit = fetch(f"/api/v1/repos/{slug}/git/commits/{sha}"
                           "?stat=false&verification=false&files=false") or {}
            login = (commit.get("author") or {}).get("login")
            if not login:
                continue
            _AUTHORS[(slug, sha)] = login
        found[row["who"]] = _AUTHORS[(slug, sha)]
    return _OWNERS.get(base), found


def people(fetch, base: str, whos: list[str]) -> dict:
    """{tailnet login name: Forgejo account} for the logins Forgejo's user search
    names unambiguously: an exact login match, else its only result. A tailnet
    login is not a Forgejo account, so anything else is left to the search page."""
    found = {}
    for who in whos:
        if (base, who) not in _PEOPLE:
            data = (fetch(f"/api/v1/users/search?q={quote(who)}&limit=5") or {}).get("data") or []
            logins = [u.get("login") for u in data if u.get("login")]
            exact = [x for x in logins if x.lower() == who.lower()]
            login = exact[0] if exact else logins[0] if len(logins) == 1 else None
            if not login:
                continue
            _PEOPLE[(base, who)] = login
        found[who] = _PEOPLE[(base, who)]
    return found


def named_people() -> dict[str, dict]:
    """`people.json` as {login before its @, lowercased: {"forgejo"?, "matrix"?}},
    string fields only; empty when the file is absent. A file that is not JSON
    raises ValueError, so a typo shows instead of reading as nobody."""
    path = Path(os.environ.get("HAI_PEOPLE_FILE", PEOPLE_FILE)).expanduser()
    raw = statefile.read_json(path, {})
    listed = raw.get("people") if isinstance(raw, dict) else None
    if not isinstance(listed, dict):
        return {}
    return {login.split("@")[0].lower(): {k: v for k, v in entry.items()
                                          if k in ("forgejo", "matrix") and isinstance(v, str) and v}
            for login, entry in listed.items() if isinstance(login, str) and isinstance(entry, dict)}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib carries the Authorization header to wherever a redirect points.
    def redirect_request(self, *_args, **_kwargs):
        return None


def forgejo_fetch(base: str):
    """`fetch` for `accounts`, signed with the credential git holds for `base`,
    or None where git holds none. The secret stays in this process and goes
    only to `base`, over https or to this machine."""
    parts = urlsplit(base)
    if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
        return None
    # Never a prompt: no terminal, and no askpass window on the owner's desktop.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"}
    env.pop("SSH_ASKPASS", None)
    try:
        out = subprocess.run(["git", "credential", "fill"], capture_output=True, text=True,
                             input=f"protocol={parts.scheme}\nhost={parts.netloc}\n\n",
                             env=env, timeout=TIMEOUT_S).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if not fields.get("username") or not fields.get("password"):
        return None
    basic = base64.b64encode(f"{fields['username']}:{fields['password']}".encode()).decode()
    opener = urllib.request.build_opener(_NoRedirect)

    def fetch(path: str):
        request = urllib.request.Request(base + path, headers={
            "Authorization": f"Basic {basic}", "Accept": "application/json"})
        try:
            with opener.open(request, timeout=TIMEOUT_S) as response:
                return json.load(response)
        except (OSError, ValueError):
            return None
    return fetch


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
    folded["commits"], folded["server"]["commit"], slugs = await commits(ROOT, me)
    base = forgejo_base(remote.decode())
    mapped = named_people()
    owner, found, named = None, {}, {}
    if base:
        fetch = await asyncio.to_thread(forgejo_fetch, base)
        if fetch:
            owner, found = await asyncio.to_thread(accounts, fetch, base, folded["commits"], slugs)
            named = await asyncio.to_thread(people, fetch, base, [
                o["who"] for o in folded["others"] if "forgejo" not in mapped.get(o["who"].lower(), {})])
    for row in folded["others"]:
        mine = mapped.get(row["who"].lower(), {})
        row["forgejo"] = profile(base, mine.get("forgejo") or named.get(row["who"]), row["who"])
        if mine.get("matrix"):
            row["matrix"] = mine["matrix"]
    # The server dot is the owner's: they are the one committing there.
    folded["server"]["forgejo"] = profile(base, owner, me)
    for row in folded["commits"]:
        row["forgejo"] = profile(base, found.get(row["who"]), row["who"])
    return folded

"""Connecting a messaging network (WhatsApp, Signal, ...) from the Messages dialog.

hai-texting owns the catalogue and the bridges (`hai-texting matrix bridges ...`), so this
module spawns that CLI the way `setup.py` spawns hai-os's checks and never imports it.
Four operations, all reached through the cockpit-only `/matrix` socket (matrix_tunnel.py,
which holds the owner's token):

- `bridges.list`: the catalogue with which networks are enabled and their bot's Matrix id.
  A row also says `state: "installing"` while its install runs, or `state: "failed"` with
  the sentence in `error`; `login: true` marks a network installed here and not yet opened
  (its first `open` should send the login command).
- `bridges.install {net, options, credentials}`: starts `bridges enable <net>` (a download on
  the first run, up to 3 minutes) as a background job and answers at once; `net` must be an
  installable catalogue key. `credentials` ({name: text}, only the names the row lists in
  `credentials`, Telegram's api_id and api_hash) go to the CLI on stdin, never its argv, and
  hai-texting checks their shape; a row's `missing` names those its config still lacks.
  The job is a module-level task, one per network, owned by no socket: closing the
  dialog never cancels it, and a second request while one runs starts nothing.
  The job, its failure sentence and the `login` mark live in this process only: a gateway
  restart forgets them (`enable` is idempotent, so the owner clicks Install again).
- `bridges.open {net, login}`: the owner's DM with that network's bot (reused when one
  exists, else created and recorded in `m.direct`), refused at once with the reason when the
  network still lacks a credential or its bridge keeps stopping (the row's `broken`); with
  `login`, sends the login command so the bot answers with its QR code or instructions.
  Only for an enabled network. A network whose pinned bridge cannot cap logins
  (`caps_logins: false`) gets the command only on the first open after an install, never
  from Sign in again.

An install also keeps a `running` row in `RUNS` (closed `done` or `failed`), so the run ledger
and the sync job see an install a restart would kill half done.

`HAI_BRIDGES_CLI` replaces the command (default: hai-texting's own venv, beside this repo).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
from pathlib import Path
from urllib.parse import quote

import httpx

from hai_surface import runs, setup

log = logging.getLogger("hai_surface.bridges")

DEFAULT_COMMAND = "../hai-texting/.venv/bin/python -m hai_texting.cli matrix bridges"
NET = re.compile(r"[a-z][a-z0-9_]{0,30}")
#: Read at call time, so a suite that redirects it never writes the owner's record.
RUNS = Path.home() / ".local" / "state" / "hai" / "bridges" / "runs.jsonl"
#: `enable` downloads a pinned binary on the first run.
ENABLE_TIMEOUT_S = 180.0
LIST_TIMEOUT_S = 20.0


class BridgeError(RuntimeError):
    """Shown to the owner as plain text."""


_JOBS: dict[str, asyncio.Task] = {}  # net -> its running install
_FAILED: dict[str, str] = {}  # net -> the sentence of its last failed install
_FRESH: set[str] = set()  # installed here, login command not yet sent


def _command() -> list[str]:
    try:
        return setup.command(env="HAI_BRIDGES_CLI", default=DEFAULT_COMMAND)
    except setup.SetupError as exc:
        raise BridgeError(str(exc)) from exc


async def _run(args: list[str], timeout: float, stdin: bytes | None = None) -> str:
    argv = [*_command(), *args]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE if stdin is not None else None,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except (FileNotFoundError, PermissionError) as exc:
        raise BridgeError(f"hai-texting is not installed at {argv[0]}") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except TimeoutError:
        proc.kill()
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        raise BridgeError(f"hai-texting did not answer within {timeout:.0f}s") from None
    if proc.returncode != 0:
        detail = err.decode(errors="replace").strip().splitlines()
        raise BridgeError(detail[-1] if detail else f"hai-texting exited {proc.returncode}")
    return out.decode(errors="replace").strip()


async def listing() -> list[dict]:
    try:
        rows = json.loads(await _run(["list"], LIST_TIMEOUT_S))["bridges"]
    except (ValueError, KeyError, TypeError):
        raise BridgeError("hai-texting printed something that was not the catalogue") from None
    for r in rows:
        key = r.get("key")
        if key in _JOBS:
            r["state"] = "installing"
        elif key in _FAILED and not r.get("enabled"):
            r["state"], r["error"] = "failed", _FAILED[key]
        r["login"] = key in _FRESH and bool(r.get("enabled"))
    return rows


async def _row(net: object, *, enabled: bool) -> dict:
    """The catalogue row for `net`, refusing anything else before a subprocess runs."""
    if not isinstance(net, str) or not NET.fullmatch(net):
        raise BridgeError("that is not a network name")
    row = next((r for r in await listing() if r["key"] == net), None)
    if row is None:
        raise BridgeError(f"{net} is not in the catalogue")
    if not row["installable"]:
        raise BridgeError(f"{row['name']} cannot be connected: {row['reason']}")
    if enabled and not row["enabled"]:
        raise BridgeError(f"{row['name']} is not connected yet")
    return row


async def _install(net: str, flags: list[str], secret: bytes | None = None) -> None:
    row = runs.start(RUNS, net=net)
    try:
        await _run(["enable", *flags, net], ENABLE_TIMEOUT_S, secret)
        _FRESH.add(net)
    except BridgeError as exc:
        _FAILED[net] = str(exc)
    except Exception:  # a job nobody awaits must still end in a state the owner can see
        log.exception("bridge install %s", net)
        _FAILED[net] = "The install stopped unexpectedly."
    finally:
        _JOBS.pop(net, None)
        runs.finish(RUNS, row, "failed" if net in _FAILED else "done")
    log.info("bridge install %s %s", net, "failed" if net in _FAILED else "done")


async def install(net: object, options: object = None, credentials: object = None) -> dict:
    """`options` is {choice name: bool} for the choices the row offers (`row["choices"]`),
    `credentials` {name: text} for the credentials it lists (`row["credentials"]`)."""
    row = await _row(net, enabled=False)
    key = row["key"]
    flags: list[str] = []
    for name, value in (options if isinstance(options, dict) else {}).items():
        if name not in row.get("choices", []) or not isinstance(value, bool):
            raise BridgeError("that is not a choice this network offers")
        flags += [f"--{name}", "true" if value else "false"]
    secret = None
    if credentials:
        if not isinstance(credentials, dict) or any(
                n not in row.get("credentials", []) or not isinstance(v, str) or len(v) > 200
                for n, v in credentials.items()):
            raise BridgeError("that is not a key this network asks for")
        flags.append("--credentials-stdin")
        secret = json.dumps(credentials).encode()
    if key not in _JOBS:
        _FAILED.pop(key, None)
        _JOBS[key] = asyncio.create_task(_install(key, flags, secret))
        log.info("bridge install %s started", key)
    return {"state": "installing"}


async def _mx(http: httpx.AsyncClient, base: str, token: str, method: str, path: str,
              body: dict | None = None) -> tuple[int, dict]:
    r = await http.request(method, f"{base}/_matrix/client/v3{path}", json=body,
                           headers={"Authorization": f"Bearer {token}"})
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


async def _joined(http, base, token, room: str) -> set[str]:
    s, j = await _mx(http, base, token, "GET", f"/rooms/{quote(room, safe='')}/joined_members")
    return set(j.get("joined", {})) if s == 200 else set()


async def _direct(http, base, token, user_id: str) -> dict:
    uid = quote(user_id, safe="")
    _, direct = await _mx(http, base, token, "GET", f"/user/{uid}/account_data/m.direct")
    return direct if isinstance(direct, dict) and "errcode" not in direct else {}


async def direct_room(http, base, token, user_id: str, other: str) -> str:
    """The owner's DM with `other`, reused from `m.direct` when one exists, else
    created and recorded there."""
    direct = await _direct(http, base, token, user_id)
    rooms = [r for r in direct.get(other, []) if isinstance(r, str)]
    room = stale = ""
    for r in rooms:
        joined = await _joined(http, base, token, r)
        if {other, user_id} <= joined:
            return r
        if user_id in joined and not stale:
            stale = r
    if stale:
        # an earlier press made it while the other side was unreachable: invite again,
        # never a room per press
        await _mx(http, base, token, "POST", f"/rooms/{quote(stale, safe='')}/invite",
                  {"user_id": other})
        return stale
    s, j = await _mx(http, base, token, "POST", "/createRoom",
                     {"is_direct": True, "invite": [other], "preset": "trusted_private_chat"})
    if s != 200:
        raise BridgeError(f"the Messages server would not create the chat ({s})")
    room = j["room_id"]
    direct[other] = [*rooms, room]
    await _mx(http, base, token, "PUT",
              f"/user/{quote(user_id, safe='')}/account_data/m.direct", direct)
    return room


SERVER_NAME = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


#: A full Matrix address, as the owner writes one in `people.json`.
MATRIX_ID = re.compile(r"^@[a-z0-9._=/+-]+:[A-Za-z0-9.-]+(:\d+)?$")


async def open_person(servers: object, http: httpx.AsyncClient, base: str, token: str,
                      user_id: str, matrix: object = None) -> dict:
    """The owner's DM with the person whose tailnet machines are `servers` (their
    MagicDNS names, which a HAI box takes as its Matrix server name). Their account is
    the one already in `m.direct`, else the one the server's user directory knows on
    those servers; a tailnet login names no Matrix account, so nothing is guessed.
    `matrix`, the address the owner named for them in `people.json`, skips the search."""
    if matrix is not None:
        if not isinstance(matrix, str) or not MATRIX_ID.match(matrix):
            raise BridgeError("The Matrix address named for them is not one, like @name:server.")
        return {"room": await direct_room(http, base, token, user_id, matrix)}
    if not isinstance(servers, list) or not 0 < len(servers) <= 20 or not all(
            isinstance(s, str) and SERVER_NAME.match(s) for s in servers):
        raise BridgeError("No machine of theirs was named.")
    def on(u: object) -> bool:
        return isinstance(u, str) and u.startswith("@") and u.rpartition(":")[2] in servers
    users = [u for u in await _direct(http, base, token, user_id) if on(u)]
    if not users:
        for server in servers:
            s, j = await _mx(http, base, token, "POST", "/user_directory/search",
                             {"search_term": server, "limit": 10})
            users += [r.get("user_id") for r in (j.get("results") or []) if s == 200
                      and isinstance(r, dict) and on(r.get("user_id"))]
    users = list(dict.fromkeys(users))
    if len(users) != 1:
        first = servers[0]
        raise BridgeError(
            f"Several Matrix accounts are known on their machines ({', '.join(users)}): "
            f"open the right one in Messages." if users else
            f"No Matrix account of theirs is known here yet. Start a chat with them once in "
            f"Messages with their full address, @name:{first}, or name it in people.json; "
            f"this button then opens it.")
    return {"room": await direct_room(http, base, token, user_id, users[0])}


async def open_dm(net: object, http: httpx.AsyncClient, base: str, token: str, user_id: str,
                  login: bool = False, wait_s: float = 30.0) -> dict:
    row = await _row(net, enabled=True)
    if row.get("missing"):
        raise BridgeError(f"{row['name']} cannot start without your own "
                          f"{' and '.join(row['missing'])}: add them under Install.")
    if row.get("broken"):
        raise BridgeError(f"{row['name']} is not running: {row['broken']}.")
    bot = row["bot"]
    room = await direct_room(http, base, token, user_id, bot)
    end = asyncio.get_running_loop().time() + wait_s
    while bot not in await _joined(http, base, token, room):
        if asyncio.get_running_loop().time() > end:
            raise BridgeError(f"the {row['name']} bot did not join; is the bridge running?")
        await asyncio.sleep(0.5)
    if login and not row.get("caps_logins", True) and not row.get("login"):
        # shortcut: a release without max_logins cannot refuse a second login itself and the
        # gateway cannot see the logins, so only the first login after an install is sent
        # from here; the owner can still type `login` or `relogin` to the bot by hand.
        raise BridgeError(
            f"{row['name']} cannot stop a second account from being linked, so Sign in again "
            f"is off here. Log out of the existing link in the bot's chat first, then type "
            f"login there yourself.")
    if login:
        path = f"/rooms/{quote(room, safe='')}/send/m.room.message/{secrets.token_hex(8)}"
        s, _ = await _mx(http, base, token, "PUT", path,
                         {"msgtype": "m.text", "body": row["login_command"]})
        if s != 200:
            raise BridgeError(f"the login message was not accepted ({s})")
        _FRESH.discard(row["key"])
    return {"room": room}

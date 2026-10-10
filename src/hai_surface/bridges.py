"""Connecting a messaging network (WhatsApp, Signal, ...) from the Messages dialog.

hai-texting owns the catalogue and the bridges (`hai-texting matrix bridges ...`), so this
module spawns that CLI the way `setup.py` spawns hai-os's checks and never imports it.
Three operations, all reached through the cockpit-only `/matrix` socket (matrix_tunnel.py,
which holds the owner's token):

- `bridges.list`: the catalogue with which networks are enabled and their bot's Matrix id.
- `bridges.enable {net}`: `bridges enable <net>`; `net` must be an installable catalogue key.
- `bridges.open {net, login}`: the owner's DM with that network's bot (reused when one
  exists, else created and recorded in `m.direct`); with `login`, sends the login command
  so the bot answers with its QR code or instructions. Only for an enabled network.

`HAI_BRIDGES_CLI` replaces the command (default: hai-texting's own venv, beside this repo).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
from urllib.parse import quote

import httpx

from hai_surface import setup

DEFAULT_COMMAND = "../hai-texting/.venv/bin/python -m hai_texting.cli matrix bridges"
NET = re.compile(r"[a-z][a-z0-9_]{0,30}")
#: `enable` downloads a pinned binary on the first run.
ENABLE_TIMEOUT_S = 180.0
LIST_TIMEOUT_S = 20.0


class BridgeError(RuntimeError):
    """Shown to the owner as plain text."""


def _command() -> list[str]:
    try:
        return setup.command(env="HAI_BRIDGES_CLI", default=DEFAULT_COMMAND)
    except setup.SetupError as exc:
        raise BridgeError(str(exc)) from exc


async def _run(args: list[str], timeout: float) -> str:
    argv = [*_command(), *args]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except (FileNotFoundError, PermissionError) as exc:
        raise BridgeError(f"hai-texting is not installed at {argv[0]}") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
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


async def enable(net: object) -> dict:
    row = await _row(net, enabled=False)
    out = await _run(["enable", row["key"]], ENABLE_TIMEOUT_S)
    return {"output": out.splitlines()[0] if out else ""}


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


async def open_dm(net: object, http: httpx.AsyncClient, base: str, token: str, user_id: str,
                  login: bool = False, wait_s: float = 30.0) -> dict:
    row = await _row(net, enabled=True)
    bot = row["bot"]
    uid = quote(user_id, safe="")
    _, direct = await _mx(http, base, token, "GET", f"/user/{uid}/account_data/m.direct")
    rooms = [r for r in direct.get(bot, []) if isinstance(r, str)] if isinstance(direct, dict) else []
    room = ""
    for r in rooms:
        if {bot, user_id} <= await _joined(http, base, token, r):
            room = r
            break
    if not room:
        s, j = await _mx(http, base, token, "POST", "/createRoom",
                         {"is_direct": True, "invite": [bot], "preset": "trusted_private_chat"})
        if s != 200:
            raise BridgeError(f"the Messages server would not create the chat ({s})")
        room = j["room_id"]
        direct = direct if isinstance(direct, dict) and "errcode" not in direct else {}
        direct[bot] = [*rooms, room]
        await _mx(http, base, token, "PUT", f"/user/{uid}/account_data/m.direct", direct)
    end = asyncio.get_running_loop().time() + wait_s
    while bot not in await _joined(http, base, token, room):
        if asyncio.get_running_loop().time() > end:
            raise BridgeError(f"the {row['name']} bot did not join; is the bridge running?")
        await asyncio.sleep(0.5)
    if login:
        s, _ = await _mx(http, base, token, "PUT",
                         f"/rooms/{quote(room, safe='')}/send/m.room.message/{secrets.token_hex(8)}",
                         {"msgtype": "m.text", "body": row["login_command"]})
        if s != 200:
            raise BridgeError(f"the login message was not accepted ({s})")
    return {"room": room}

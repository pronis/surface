"""`/matrix` on the gateway socket: the cockpit page's way to the owner's Matrix server.

The page never holds the owner's access token (or password); this module does, and
forwards the page's requests to the local Matrix server with the token added.

Contract (the browser side relies on exactly this):
- Cockpit principal only; any other is closed 1008 "messages are cockpit only".
- On open: `{"type":"matrix.off","reason":...}` + close 1000 when there is no token or
  whoami fails, else `{"type":"matrix.ready","userId":...,"deviceId":...}`.
- Then each text frame is `{"id","method","path","body","contentType"}`; `path` must
  start with `/_matrix/client/`, with no `..` and no `#`, else status 403 (M_FORBIDDEN).
- Reply `{"id","status","contentType","body"}`, or `{"id","error"}` on a transport error.
  Requests run concurrently; a malformed frame is ignored.
- A `POST .../keys/device_signing/upload` or `POST .../login/get_token` (the one-time login
  token Cinny signs in with) answered 401 with an `m.login.password` flow and no `auth` in
  the request is retried once with the owner's password and the challenge's session,
  server side.
- A token minted for Cinny means this box's Cinny lost its session, so a device named
  `Cinny Web` that has not reached the server for `HAI_MATRIX_CINNY_IDLE_S` (default 300;
  a live Cinny syncs every few seconds) is a dead session nobody can ever verify: it is
  deleted. Only at that moment: a persisted Cinny sits idle while the window has not
  opened Messages since a restart.
- A frame with `"op"` instead of `method`/`path` is a bridges operation (bridges.py):
  `bridges.list`, `bridges.install {net, options, credentials}`, `bridges.open {net, login}`;
  `people.open {servers, matrix?}` (a tailnet person's DM, opened from the blue dot's list);
  the reply is `{"id","result"}` or `{"id","error"}` with a sentence for the owner.
Settings, read when a socket opens: `HAI_MATRIX_URL` (default http://127.0.0.1:18707),
`HAI_MATRIX_CREDENTIALS` (default ~/.config/hai/credentials: `matrix-owner-token`,
`matrix-owner-password`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path

import httpx
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from hai_surface import bridges
from hai_surface.config import COCKPIT

log = logging.getLogger("hai_surface.matrix_tunnel")

PREFIX = "/_matrix/client/"
UIA_PATHS = ("/keys/device_signing/upload", "/login/get_token")
METHODS = {"GET", "POST", "PUT", "DELETE"}
TIMEOUT_S = 90.0
CINNY = "Cinny Web"
_retiring: set[asyncio.Task] = set()  # outlive the socket that minted the token


def _creds() -> Path:
    default = "~/.config/hai/credentials"
    return Path(os.environ.get("HAI_MATRIX_CREDENTIALS") or default).expanduser()


def _read(name: str) -> str:
    try:
        return (_creds() / name).read_text().strip()
    except OSError:
        return ""


def _forbidden(why: str) -> dict:
    return {"status": 403, "contentType": "application/json",
            "body": json.dumps({"errcode": "M_FORBIDDEN", "error": why})}


def allowed(path: object) -> bool:
    return (isinstance(path, str) and path.startswith(PREFIX)
            and ".." not in path and "#" not in path)


async def _forward(http: httpx.AsyncClient, base: str, token: str, user_id: str, req: dict) -> dict:
    method, path, body = req["method"], req["path"], req.get("body")

    async def send(payload: str | None) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"}
        if payload is not None:
            headers["Content-Type"] = req.get("contentType") or "application/json"
        return await http.request(method, base + path, headers=headers,
                                  content=None if payload is None else payload.encode())

    resp = await send(body)
    if (resp.status_code == 401 and method == "POST"
            and path.split("?")[0].endswith(UIA_PATHS)):
        retry = _uia_body(resp, body, user_id)
        if retry is not None:
            resp = await send(retry)
    if (resp.status_code == 200 and method == "POST"
            and path.split("?")[0].endswith("/login/get_token")):
        task = asyncio.create_task(_retire_dead_cinny(base, token, user_id))
        _retiring.add(task)
        task.add_done_callback(_retiring.discard)
    return {"status": resp.status_code, "contentType": resp.headers.get("content-type"),
            "body": resp.text}


async def _retire_dead_cinny(base: str, token: str, user_id: str) -> None:
    """Delete the owner's `Cinny Web` devices idle past the threshold."""
    idle_s = float(os.environ.get("HAI_MATRIX_CINNY_IDLE_S") or 300)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as http:
            headers = {"Authorization": f"Bearer {token}"}
            listed = await http.get(f"{base}{PREFIX}v3/devices", headers=headers)
            cutoff = (time.time() - idle_s) * 1000
            dead = [d["device_id"] for d in listed.json().get("devices", [])
                    if d.get("display_name") == CINNY and (d.get("last_seen_ts") or 0) < cutoff]
            if not dead:
                return
            url, body = f"{base}{PREFIX}v3/delete_devices", json.dumps({"devices": dead})
            resp = await http.post(url, headers=headers, content=body.encode())
            if resp.status_code == 401 and (retry := _uia_body(resp, body, user_id)):
                resp = await http.post(url, headers=headers, content=retry.encode())
            log.info("matrix: retired %d dead Cinny device(s): HTTP %s",
                     len(dead), resp.status_code)
    except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError) as e:
        log.warning("matrix: could not retire dead Cinny devices (%s)", type(e).__name__)


def _uia_body(resp: httpx.Response, body: str | None, user_id: str) -> str | None:
    """The request body with the password stage answered, or None when it does not apply."""
    try:
        challenge = resp.json()
        sent = json.loads(body) if body else {}
        stages = [s for f in challenge.get("flows", []) for s in f.get("stages", [])]
    except (ValueError, AttributeError, TypeError):
        return None
    if not isinstance(sent, dict) or sent.get("auth") or "m.login.password" not in stages:
        return None
    password = _read("matrix-owner-password")
    if not password:
        return None
    sent["auth"] = {"type": "m.login.password",
                    "identifier": {"type": "m.id.user", "user": user_id},
                    "password": password, "session": challenge.get("session")}
    return json.dumps(sent)


async def serve(connection: ServerConnection, principal: str) -> None:
    if principal != COCKPIT:
        await connection.close(1008, "messages are cockpit only")
        return
    base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
    token = _read("matrix-owner-token")
    if not token:
        await _off(connection, "Messages is not set up on this box.")
        return
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as http:
        try:
            who = await http.get(f"{base}{PREFIX}v3/account/whoami",
                                 headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as e:
            await _off(connection, f"The Messages server did not answer ({type(e).__name__}).")
            return
        if who.status_code != 200:
            await _off(connection,
                       f"The Messages server refused the sign-in (HTTP {who.status_code}).")
            return
        me = who.json()
        user_id = me.get("user_id", "")
        await connection.send(json.dumps({"type": "matrix.ready", "userId": user_id,
                                          "deviceId": me.get("device_id")}))
        tasks: set[asyncio.Task] = set()
        try:
            async for raw in connection:
                task = asyncio.create_task(_handle(connection, http, base, token, user_id, raw))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except ConnectionClosed:
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def _off(connection: ServerConnection, reason: str) -> None:
    await connection.send(json.dumps({"type": "matrix.off", "reason": reason}))
    await connection.close(1000)


async def _bridge_op(http, base, token, user_id, req) -> dict:
    """`{"result": ...}` or `{"error": text}` for a bridges.* frame (bridges.py)."""
    op = req["op"]
    log.info("matrix op %s", op)
    try:
        if op == "bridges.list":
            return {"result": await bridges.listing()}
        if op == "bridges.install":
            return {"result": await bridges.install(
                req.get("net"), req.get("options"), req.get("credentials"))}
        if op == "bridges.open":
            return {"result": await bridges.open_dm(
                req.get("net"), http, base, token, user_id, login=req.get("login") is True)}
        if op == "people.open":
            return {"result": await bridges.open_person(
                req.get("servers"), http, base, token, user_id, req.get("matrix"))}
    except bridges.BridgeError as e:
        return {"error": str(e)}
    except httpx.HTTPError as e:
        return {"error": f"The Messages server did not answer ({type(e).__name__})."}
    except (KeyError, TypeError):
        return {"error": "The Messages server or hai-texting answered something unexpected."}
    return {"error": "unknown operation"}


async def _handle(connection, http, base, token, user_id, raw) -> None:
    try:
        req = json.loads(raw)
        rid = req["id"]
        if not isinstance(rid, str) or (
                req.get("op") is None and req.get("method") not in METHODS):
            raise ValueError("bad request")
    except (ValueError, KeyError, TypeError):
        log.warning("matrix tunnel: ignored a malformed frame")
        return
    if req.get("op") is not None:
        reply = await _bridge_op(http, base, token, user_id, req)
        with contextlib.suppress(ConnectionClosed):
            await connection.send(json.dumps({"id": rid, **reply}))
        return
    path = req.get("path")
    log.info("matrix %s %s", req["method"], str(path).split("?")[0])
    if not allowed(path):
        reply = _forbidden("path is outside the Matrix client API")
    elif not isinstance(req.get("body"), (str, type(None))):
        reply = {"error": "body must be text"}
    else:
        try:
            reply = await _forward(http, base, token, user_id, req)
        except httpx.HTTPError as e:
            reply = {"error": f"{type(e).__name__}: {e}"}
    with contextlib.suppress(ConnectionClosed):
        await connection.send(json.dumps({"id": rid, **reply}))

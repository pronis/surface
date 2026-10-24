"""The `/matrix` path: a fake Tuwunel on a free port, a real gateway socket."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from websockets.asyncio.client import connect

from hai_surface.config import COCKPIT, GATEWAY, SURFACE, Config
from hai_surface.gateway import Gateway

TOKEN = "tok-secret-abc"
PASSWORD = "pw-secret-xyz"
TOKENS = {GATEWAY: "g" * 64, SURFACE: "s" * 64, COCKPIT: "c" * 64}


class Fake:
    def __init__(self) -> None:
        self.seen: list[dict] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _do(self):
                n = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(n).decode() if n else None
                fake.seen.append({"method": self.command, "path": self.path, "body": body,
                                  "auth": self.headers.get("authorization")})
                status, out = fake.answer(self.command, self.path, body)
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _do

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, method, path, body):
        if path.endswith("/account/whoami"):
            return 200, {"user_id": "@owner:box", "device_id": "DEV1"}
        if path.endswith("/slow"):
            import time
            time.sleep(0.6)
            return 200, {"which": "slow"}
        if path.endswith(("/keys/device_signing/upload", "/login/get_token")):
            auth = (json.loads(body) if body else {}).get("auth")
            if not auth:
                return 401, {"flows": [{"stages": ["m.login.password"]}], "session": "S1"}
            return 200, {"ok": True, "login_token": "LT1"}
        if path.endswith("/v3/devices"):
            import time
            now = int(time.time() * 1000)
            return 200, {"devices": [
                {"device_id": "DEAD", "display_name": "Cinny Web", "last_seen_ts": now - 3_600_000},
                {"device_id": "LIVE", "display_name": "Cinny Web", "last_seen_ts": now - 10_000},
                {"device_id": "DEV1", "display_name": None, "last_seen_ts": now - 3_600_000}]}
        if path.endswith("/v3/delete_devices"):
            if not (json.loads(body) if body else {}).get("auth"):
                return 401, {"flows": [{"stages": ["m.login.password"]}], "session": "S2"}
            return 200, {}
        return 200, {"which": "fast", "path": path}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    f = Fake()
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "matrix-owner-token").write_text(TOKEN + "\n")
    (creds / "matrix-owner-password").write_text(PASSWORD + "\n")
    monkeypatch.setenv("HAI_MATRIX_URL", f.url)
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(creds))
    f.creds = creds
    yield f
    f.server.shutdown()


async def tunnel(token: str, run) -> None:
    gateway = Gateway(Config(tokens=TOKENS, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}/matrix",
                           additional_headers={"x-hai-token": token}) as ws:
            await run(ws)


async def recv(ws) -> dict:
    return json.loads(await asyncio.wait_for(ws.recv(), 5))


async def test_a_non_cockpit_principal_is_refused(fake):
    async def run(ws):
        with pytest.raises(Exception) as e:
            await recv(ws)
        assert e.value.rcvd.code == 1008
        assert e.value.rcvd.reason == "messages are cockpit only"
    await tunnel("s" * 64, run)
    assert fake.seen == []


async def test_no_token_file_says_off(fake):
    (fake.creds / "matrix-owner-token").write_text("")

    async def run(ws):
        assert (await recv(ws))["type"] == "matrix.off"
    await tunnel("c" * 64, run)
    assert fake.seen == []


async def test_a_dead_server_says_off(fake, monkeypatch):
    monkeypatch.setenv("HAI_MATRIX_URL", "http://127.0.0.1:1")

    async def run(ws):
        assert (await recv(ws))["type"] == "matrix.off"
    await tunnel("c" * 64, run)


async def test_ready_then_forward_carries_the_token_server_side(fake):
    frames = []

    async def run(ws):
        ready = await recv(ws)
        assert ready == {"type": "matrix.ready", "userId": "@owner:box", "deviceId": "DEV1"}
        await ws.send(json.dumps({"id": "1", "method": "GET",
                                  "path": "/_matrix/client/v3/joined_rooms?x=1",
                                  "body": None, "contentType": None}))
        frames.append(await recv(ws))
    await tunnel("c" * 64, run)
    assert frames[0]["id"] == "1" and frames[0]["status"] == 200
    assert json.loads(frames[0]["body"])["which"] == "fast"
    assert fake.seen[-1]["auth"] == f"Bearer {TOKEN}"
    assert TOKEN not in json.dumps(frames)


async def test_paths_outside_the_client_api_are_refused_unforwarded(fake):
    got = []

    async def run(ws):
        await recv(ws)
        n = len(fake.seen)
        for i, path in enumerate(["/_synapse/admin/v1/users", "/_matrix/client/../x",
                                  "/_matrix/client/v3/a#b", "/_matrix/media/v3/x"]):
            await ws.send(json.dumps({"id": str(i), "method": "GET", "path": path}))
            got.append(await recv(ws))
        assert len(fake.seen) == n
    await tunnel("c" * 64, run)
    assert [g["status"] for g in got] == [403] * 4
    assert json.loads(got[0]["body"])["errcode"] == "M_FORBIDDEN"


async def test_a_slow_request_does_not_block_a_fast_one_and_junk_is_ignored(fake):
    order = []

    async def run(ws):
        await recv(ws)
        await ws.send("not json")
        await ws.send(json.dumps({"method": "GET", "path": "/_matrix/client/v3/x"}))
        await ws.send(json.dumps({"id": "slow", "method": "GET",
                                  "path": "/_matrix/client/v3/slow"}))
        await ws.send(json.dumps({"id": "fast", "method": "GET",
                                  "path": "/_matrix/client/v3/fast"}))
        order.extend([(await recv(ws))["id"], (await recv(ws))["id"]])
    await tunnel("c" * 64, run)
    assert order == ["fast", "slow"]


async def test_device_signing_upload_is_retried_with_the_password_never_shown(fake):
    frames = []

    async def run(ws):
        await recv(ws)
        await ws.send(json.dumps({"id": "u", "method": "POST", "contentType": "application/json",
                                  "path": "/_matrix/client/v3/keys/device_signing/upload",
                                  "body": json.dumps({"master_key": {}})}))
        frames.append(await recv(ws))
    await tunnel("c" * 64, run)
    assert frames[0]["status"] == 200
    posts = [s for s in fake.seen if s["path"].endswith("device_signing/upload")]
    assert len(posts) == 2
    auth = json.loads(posts[1]["body"])["auth"]
    assert auth["password"] == PASSWORD and auth["session"] == "S1"
    assert auth["identifier"]["user"] == "@owner:box"
    assert PASSWORD not in json.dumps(frames) and TOKEN not in json.dumps(frames)


async def test_get_token_is_retried_with_the_password_and_session(fake):
    frames = []

    async def run(ws):
        await recv(ws)
        await ws.send(json.dumps({"id": "t", "method": "POST", "contentType": "application/json",
                                  "path": "/_matrix/client/v1/login/get_token", "body": "{}"}))
        frames.append(await recv(ws))
    await tunnel("c" * 64, run)
    assert frames[0]["status"] == 200 and json.loads(frames[0]["body"])["login_token"] == "LT1"
    posts = [s for s in fake.seen if s["path"].endswith("login/get_token")]
    assert len(posts) == 2
    auth = json.loads(posts[1]["body"])["auth"]
    assert auth == {"type": "m.login.password", "session": "S1", "password": PASSWORD,
                    "identifier": {"type": "m.id.user", "user": "@owner:box"}}
    assert PASSWORD not in json.dumps(frames)


async def test_a_minted_token_retires_only_dead_cinny_devices(fake):
    """A fresh Cinny sign-in deletes Cinny sessions idle past the threshold, never a live
    one or the box's own device, answering the password stage server side."""
    async def run(ws):
        await recv(ws)
        await ws.send(json.dumps({"id": "t", "method": "POST", "contentType": "application/json",
                                  "path": "/_matrix/client/v1/login/get_token", "body": "{}"}))
        await recv(ws)
        for _ in range(50):
            if any(s["path"].endswith("delete_devices") and s["body"] and "auth" in s["body"]
                   for s in fake.seen):
                break
            await asyncio.sleep(0.05)
    await tunnel("c" * 64, run)
    deletes = [json.loads(s["body"]) for s in fake.seen if s["path"].endswith("delete_devices")]
    assert len(deletes) == 2
    assert deletes[1]["devices"] == ["DEAD"]
    assert deletes[1]["auth"]["password"] == PASSWORD and deletes[1]["auth"]["session"] == "S2"


async def test_a_body_that_is_not_text_is_answered_not_awaited_forever(fake):
    got = {}

    async def run(ws):
        await recv(ws)
        await ws.send(json.dumps({"id": "b", "method": "POST",
                                  "path": "/_matrix/client/v3/x", "body": {"a": 1}}))
        got.update(await recv(ws))
    await tunnel("c" * 64, run)
    assert got["id"] == "b" and "body" in got["error"]
    assert not [x for x in fake.seen if x["path"].endswith("/x")]

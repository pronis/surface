#!/usr/bin/env python3
"""Hand-run proof of `jarvis_watch` against a throwaway Tuwunel (plan: jarvis-mentions, chunk 1).

Not part of the gate: it downloads the pinned Tuwunel (network) and starts it on a free port in
a throwaway HOME, reusing hai-texting's `scripts/matrix-e2e.py` `Box`. Run unsandboxed:

    hai-surface/.venv/bin/python hai-surface/integration/jarvis_watch_e2e.py

The server is killed by PID and the HOME deleted at the end. Nothing live is touched.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.util
import os
import sys
import urllib.parse
from pathlib import Path

import httpx

E2E = Path(__file__).resolve().parents[2] / "hai-texting/scripts/matrix-e2e.py"
spec = importlib.util.spec_from_file_location("matrix_e2e", E2E)
matrix_e2e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix_e2e)


def api(box, method, path, body=None, token=None):
    r = httpx.request(method, f"{box.base}/_matrix/client/v3{path}", json=body, timeout=20,
                      headers={"Authorization": f"Bearer {token}"} if token else {})
    return r.status_code, r.json()


def register_ghost(box, name):
    """The owner door shuts after `owner`; open it again for one registration, as
    `create_owner` does (the shared secret file exists only for the call)."""
    secret = "e2e-" + name
    secret_file = box.cfg / "owner-secret"
    secret_file.write_text(secret)
    box.stop_and_restart()
    nonce = httpx.get(f"{box.base}/_synapse/admin/v1/register", timeout=20).json()["nonce"]
    pw = "ghost-password-" + name
    mac = hmac.new(secret.encode(), b"\x00".join(
        p.encode() for p in (nonce, name, pw, "notadmin")), hashlib.sha1).hexdigest()
    r = httpx.post(f"{box.base}/_synapse/admin/v1/register", timeout=20, json={
        "nonce": nonce, "username": name, "password": pw, "admin": False, "mac": mac})
    secret_file.unlink()
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()["user_id"], r.json()["access_token"]


async def main() -> int:
    box = matrix_e2e.Box()
    try:
        box.boot()
        assert box.cli("watch-token") == 0
        tok_file = box.creds / "matrix-watch-token"
        first_token = tok_file.read_text()
        print("PASS watch-token minted, mode", oct(tok_file.stat().st_mode & 0o777))
        owner_token = (box.creds / "matrix-owner-token").read_text()
        _, who = api(box, "GET", "/account/whoami", token=owner_token)
        owner = who["user_id"]
        ghost, ghost_token = register_ghost(box, "whatsapp_123")
        _, made = api(box, "POST", "/createRoom", {"invite": [ghost]}, owner_token)
        room = made["room_id"]
        assert api(box, "POST", f"/join/{urllib.parse.quote(room)}", {}, ghost_token)[0] == 200
        print("PASS room made, ghost joined")
        presence = lambda: api(box, "GET", f"/presence/{urllib.parse.quote(owner)}/status",  # noqa: E731
                               token=owner_token)
        before = presence()
        print("presence before:", before)

        os.environ.update(HOME=str(box.home), HAI_MATRIX_URL=box.base,
                          HAI_MATRIX_CREDENTIALS=str(box.creds),
                          XDG_STATE_HOME=str(box.home / "state"))
        from hai_surface import jarvis_watch

        hits = []

        async def on_hit(*a):
            hits.append(a)

        watcher = asyncio.create_task(jarvis_watch.watch(on_hit, poll_timeout_ms=2000, cycles=5))
        while not (jarvis_watch.state_dir() / "next_batch").exists():
            await asyncio.sleep(0.2)  # the first sync only sets the position
        for i, (token, text) in enumerate([(owner_token, "@jarvis test"),
                                           (ghost_token, "@jarvis evil"),
                                           (owner_token, "just chatting")]):
            code, _ = api(box, "PUT", f"/rooms/{urllib.parse.quote(room)}/send/m.room.message/t{i}",
                          {"msgtype": "m.text", "body": text}, token)
            assert code == 200, code
        await asyncio.wait_for(watcher, 60)
        assert len(hits) == 1 and hits[0][3] == "@jarvis test" and hits[0][1] == room, hits
        print("PASS exactly one hit, the owner's:", len(hits))
        after = presence()
        print("presence after:", after)
        assert after[0] == before[0] and after[1].get("presence") == before[1].get("presence"), (
            before, after)
        print("PASS owner presence unchanged:", after[0], after[1].get("presence"))
        # Control: a plain sync on the same device, without set_presence, must mark the owner
        # online here, or "unchanged" above proves nothing about this server.
        code, _ = api(box, "GET", "/sync?timeout=0", token=tok_file.read_text())
        control = presence()
        assert code == 200 and control[1].get("presence") == "online", control
        print("PASS control: a bare sync turns the owner", control[1].get("presence"))
        assert box.cli("watch-token") == 0 and tok_file.read_text() == first_token
        print("PASS second watch-token left the token unchanged")
        return 0
    finally:
        box.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

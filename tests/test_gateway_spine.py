"""The gateway spine's defects from the 2026-10-24 audit (chunk G), one test each."""

from __future__ import annotations

import asyncio
import json

from websockets.asyncio.client import connect

from hai_surface.agui import EventType as AG
from hai_surface.config import Config
from hai_surface.gateway import Gateway

TOKEN = "cockpit-secret"


def ask(text: str) -> dict:
    return {"role": "user", "content": text}


def cockpit_gateway(**kwargs) -> Gateway:
    return Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), **kwargs)


async def settled(ws, type_=AG.MESSAGES_SNAPSHOT):
    """Everything up to the first frame of `type_`, which every connect and resync carries."""
    seen = []
    while True:
        seen.append(json.loads(await asyncio.wait_for(ws.recv(), 5)))
        if seen[-1]["type"] == type_:
            return seen


async def test_a_non_ascii_token_is_refused_not_a_crash():
    gateway = cockpit_gateway()
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url) as ws:
            await ws.send(json.dumps({"token": "é"}))
            try:
                await asyncio.wait_for(ws.recv(), 5)
            except Exception:  # noqa: BLE001 - only the close code is asked
                pass
    assert ws.close_code == 1008



"""The gateway spine's defects from the 2026-10-24 audit (chunk G), one test each."""

from __future__ import annotations

import asyncio
import json

from websockets.asyncio.client import connect

from hai_surface.agui import EventType as AG
from hai_surface.config import Config
from hai_surface.gateway import Gateway
from tests.fakes import chunk

TOKEN = "cockpit-secret"


def cockpit_gateway(**kwargs) -> Gateway:
    return Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), **kwargs)


async def test_a_turn_that_fails_mid_stream_leaves_no_message_open():
    gateway = cockpit_gateway()

    async def half(request):
        yield chunk("chatcmpl-x")
        yield chunk("chatcmpl-x", content="half a sentence")
        raise RuntimeError("upstream dropped")

    gateway._chat = half
    await gateway.run_chat({"messages": [{"role": "user", "content": "x"}]})
    assert not gateway.state.replying(), "a failed turn must not block switch_talk"

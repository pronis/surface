"""A slow read answers in its own time, never on the socket's turn.

One socket's messages are read one after another (`Gateway._on_client_message`), so a
read that took seconds held back every message behind it: the crontab read for `jobs`
(1.4-3.1 s), the header's `stack.check` poll (1-2 s), `library` and `coding.list`
(2026-12-24 journal). A page switch's own requests then waited behind them.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from surface.config import COCKPIT, Config  # noqa: E402
from surface.gateway import Gateway, _Client  # noqa: E402
from surface.handlers import agents, inbox, library, shutdown  # noqa: E402

SLOW_S = 0.5


class Socket:
    def __init__(self):
        self.sent = []

    async def send(self, frame):
        self.sent.append(json.loads(frame)["name"])


def slow(answer):
    def produce(*_args, **_kwargs):
        time.sleep(SLOW_S)
        return answer
    return produce


@pytest.mark.parametrize(("kind", "patch"), [
    ("jobs", lambda mp: mp.setattr(library.jobs, "read", slow({"jobs": []}))),
    ("library", lambda mp: mp.setattr(library.library, "index", slow({}))),
    ("stack.check", lambda mp: mp.setattr(shutdown.stack, "check", slow({}))),
    ("coding.list", lambda mp: mp.setattr(agents.coding, "listing", slow({}))),
    ("inbox", lambda mp: mp.setattr(inbox, "inbox_act", slow({}))),
])
async def test_a_slow_read_does_not_hold_the_socket(kind, patch, monkeypatch):
    patch(monkeypatch)
    monkeypatch.setattr(agents.coding, "tiers", lambda: [])
    gateway = Gateway(Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0))
    socket = Socket()
    began = time.monotonic()
    await gateway._on_client_message(socket, _Client(COCKPIT), json.dumps({"type": kind}))
    assert time.monotonic() - began < SLOW_S / 2, f"{kind} held its socket"
    await asyncio.wait_for(asyncio.gather(*gateway._brief_tasks), 5)
    assert len(socket.sent) == 1, f"{kind} was never answered"

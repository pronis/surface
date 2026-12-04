"""Regenerate: the owner asks the last question again, and the answer it had goes."""

from __future__ import annotations

import asyncio
import json

import pytest
from websockets.asyncio.client import connect

from pronis_surface import talks
from pronis_surface.agui import EventType as AG
from pronis_surface.config import Config
from pronis_surface.gateway import Gateway

TOKEN = "cockpit-token"


def chunk(content: str = "", finish: str | None = None) -> dict:
    return {"id": "chatcmpl-r", "choices": [{"delta": {"content": content},
                                             "finish_reason": finish}]}


async def recv_until(ws, match, timeout: float = 5.0) -> dict:
    async with asyncio.timeout(timeout):
        while True:
            ev = json.loads(await ws.recv())
            if match(ev):
                return ev


@pytest.fixture(autouse=True)
def _talk_files(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def turn_ended(ev: dict) -> bool:
    return ev["type"] == AG.STATE_DELTA and any(
        p.get("path") == "/chat_turn" and p["value"] is False for p in ev.get("delta") or [])


def thread(gateway: Gateway) -> list[tuple[str, str]]:
    return [(m["role"], m["content"]) for m in gateway.state.messages]


@pytest.mark.asyncio
async def test_regenerate_replaces_the_last_answer_and_asks_once():
    requests: list[dict] = []
    answers = iter(["dumb answer", "better answer"])

    async def chat(request: dict, **_):
        requests.append(request)
        yield chunk(next(answers))
        yield chunk(finish="stop")

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), chat=chat)
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": TOKEN}) as ws:
            asked = [{"role": "user", "content": "why?"}]
            await ws.send(json.dumps({"type": "chat", "messages": asked}))
            await recv_until(ws, turn_ended)
            assert thread(gateway) == [("user", "why?"), ("assistant", "dumb answer")]

            await ws.send(json.dumps({"type": "chat.regenerate", "messages": asked}))
            await recv_until(ws, turn_ended)

    assert thread(gateway) == [("user", "why?"), ("assistant", "better answer")]
    assert len(requests) == 2
    assert [(m["role"], m["content"]) for m in requests[1]["messages"]] == [("user", "why?")]
    saved = talks.load(gateway._talk_id)["messages"]
    assert [(m["role"], m["content"]) for m in saved] == thread(gateway)


@pytest.mark.asyncio
async def test_regenerate_with_nothing_asked_is_refused():
    async def chat(request: dict, **_):
        raise AssertionError("no question, no model call")
        yield  # pragma: no cover

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), chat=chat)
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": TOKEN}) as ws:
            await ws.send(json.dumps({"type": "chat.regenerate", "messages": []}))
            ev = await recv_until(ws, lambda e: e.get("name") == "refused")
    assert ev["value"]["type"] == "chat.regenerate"

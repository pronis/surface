"""The gateway spine's defects from the 2026-10-24 audit (chunk G), one test each."""

from __future__ import annotations

import asyncio
import json

from websockets.asyncio.client import connect

from pronis_surface.agui import EventType as AG
from pronis_surface.config import Config
from pronis_surface.gateway import Gateway
from pronis_surface.handlers import inbox as inbox_area
from tests.fakes import chunk

TOKEN = "cockpit-secret"


def ask(text: str) -> dict:
    return {"role": "user", "content": text}


def cockpit_gateway(**kwargs) -> Gateway:
    return Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), **kwargs)


async def test_a_turn_that_fails_mid_stream_leaves_no_message_open():
    gateway = cockpit_gateway()

    async def half(request, **_):
        yield chunk("chatcmpl-x")
        yield chunk("chatcmpl-x", content="half a sentence")
        raise RuntimeError("upstream dropped")

    gateway._chat = half
    await gateway.run_chat({"messages": [{"role": "user", "content": "x"}]})
    assert not gateway.state.replying(), "a failed turn must not block switch_talk"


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


async def test_a_handler_that_raises_is_answered_and_the_socket_stays(monkeypatch):
    gateway = cockpit_gateway()
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": TOKEN}) as ws:
            await settled(ws)
            # A page's garbage: the real int() in voice_chunk raises on it.
            await ws.send(json.dumps({"type": "voice", "chunk": "AAAA", "rate": "garbage"}))
            reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
            assert (reply["type"], reply["name"]) == (AG.CUSTOM, "error")
            assert reply["value"]["type"] == "voice"
            # Still the same socket, still served.
            await ws.send(json.dumps({"type": "sessions"}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 5))["name"] == "session.list"


async def test_a_notify_is_capped_in_every_text_field():
    gateway = cockpit_gateway()
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": TOKEN}) as ws:
            await settled(ws)
            await ws.send(json.dumps({
                "type": "notify", "summary": "s" * 10_000, "body": "b" * 100_000,
                "app_name": "a" * 10_000}))
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if ev.get("name") == "notification":
                    break
    value = ev["value"]
    assert 100 < len(value["summary"]) <= 200 and value["summary"].endswith("…")
    assert 1000 < len(value["body"]) <= 2000 and value["body"].endswith("…")
    assert len(value["app"]) <= 100


async def test_a_resync_resends_the_gpu_and_inbox_frames_the_connect_sent(monkeypatch):
    gateway = cockpit_gateway()
    gateway._gpu_frame = {"type": "gpu.changed", "dot": "awake"}
    monkeypatch.setattr(gateway.inbox, "waiting_count", lambda: 3)
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": TOKEN}) as ws:
            await settled(ws, "inbox.changed")  # the connect's own push, last of its frames
            await ws.send(json.dumps({"type": "resync"}))
            seen = []
            while not any(e["type"] == "inbox.changed" for e in seen):
                seen.append(json.loads(await asyncio.wait_for(ws.recv(), 5)))
    assert any(e["type"] == "gpu.changed" for e in seen)
    assert [e["waiting"] for e in seen if e["type"] == "inbox.changed"] == [3]


async def test_a_drafting_failure_of_any_shape_is_logged_and_the_loop_ends_quietly(
    monkeypatch, caplog
):
    from pronis_surface import inbox

    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "s"}, host="127.0.0.1", port=0))
    monkeypatch.setattr(gateway.inbox, "next_draft", lambda *a, **k: {"quiet_s": 999})
    # ZeroDivisionError: a shape nobody listed, caught only by the outermost boundary.
    for exc in (KeyError("text"), IndexError("choices"), TypeError("not a dict"),
                ZeroDivisionError("surprise")):
        async def fails(*args, _exc=exc):
            raise _exc

        monkeypatch.setattr(inbox, "draft_thread", fails)
        caplog.clear()
        await inbox_area._inbox_drafts(gateway)  # must not raise
        assert "drafting stopped" in caplog.text, type(exc).__name__


async def test_an_approval_is_read_while_a_chat_turn_is_still_running():
    from tests.fakes import approval_resolver

    release = asyncio.Event()
    gateway = cockpit_gateway()

    async def slow(request, **_):
        yield chunk("chatcmpl-slow")
        await release.wait()
        yield chunk("chatcmpl-slow", finish="stop")

    gateway._chat = slow
    calls: list = []
    gateway._approvals = approval_resolver(calls)
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-hai-token": TOKEN}) as ws:
            await settled(ws)
            try:
                await ws.send(json.dumps({"type": "chat", "messages": [ask("x")]}))
                await asyncio.sleep(0.2)
                await ws.send(json.dumps({"type": "approval", "id": "a1", "decision": "deny"}))
                for _ in range(50):
                    if calls:
                        break
                    await asyncio.sleep(0.02)
                assert calls, "the approval waited behind the chat turn"
                # One turn per connection: a second ask while this one runs is refused.
                await ws.send(json.dumps({"type": "chat", "messages": [ask("y")]}))
                while True:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), 5))
                    if ev.get("name") == "refused":
                        break
                release.set()
                while ev["type"] != AG.RUN_FINISHED:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), 5))
            finally:
                release.set()  # a failing run must not hang the server's close


async def test_the_hotkey_presents_a_token_voice_toggle_accepts_with_many_tokens():
    from pronis_surface.__main__ import voice_toggle

    tokens = {"cockpit": TOKEN, "gateway": "gw", "surface": "sf", "omp": "omp"}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-hai-token": TOKEN}) as page:
            await settled(page)
            await voice_toggle(Config(tokens=tokens, host="127.0.0.1", port=port))
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await page.recv())
                    assert ev.get("name") != "refused", ev
                    if ev.get("name") == "voice.toggle":
                        break


async def test_the_hotkey_reaches_the_page_behind_a_long_snapshot():
    """The live box greets a connection with ~380 frames (~150 KB) before it reads one.

    A hotkey that sends and closes straight away hung up while that greeting was
    still going out: the send raised ConnectionClosed, the gateway dropped the
    connection, and the toggle it had sent was never read (2026-11-13, F10 did nothing).
    """
    from pronis_surface.__main__ import voice_toggle

    gateway = cockpit_gateway()
    feed = [{"type": AG.CUSTOM, "name": "activity", "value": {"pad": "x" * 400}}] * 400
    resume = gateway._resume
    gateway._resume = lambda principal: resume(principal) + feed
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-hai-token": TOKEN}, max_size=None) as page:
            await settled(page)
            async with asyncio.timeout(5):
                await voice_toggle(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=port))
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await page.recv())
                    if ev.get("name") == "voice.toggle":
                        break


async def test_a_pump_that_raises_is_restarted_not_fatal(caplog):
    from pronis_surface.__main__ import supervised

    runs = []

    async def flaky():
        runs.append(1)
        if len(runs) < 3:
            raise RuntimeError("bus went away")

    await asyncio.wait_for(supervised(flaky, backoff_s=0.01), 5)
    assert len(runs) == 3
    assert "flaky" in caplog.text and "bus went away" in caplog.text

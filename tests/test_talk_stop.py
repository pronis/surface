"""Stop: the owner cuts a reply, and everything the turn started goes with it."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import httpx
import pytest
from websockets.asyncio.client import connect

from surface import chats, research, sources, talks
from surface.agui import EventType as AG
from surface.agui import event
from surface.config import Config
from surface.gateway import Gateway
from surface.handlers import agents

TOKEN = "cockpit-token"
ASKED = {"type": "chat", "messages": [{"role": "user", "content": "go"}]}


def chunk(content: str = "", finish: str | None = None) -> dict:
    return {"id": "chatcmpl-s", "choices": [{"delta": {"content": content},
                                             "finish_reason": finish}]}


async def recv_until(ws, match, timeout: float = 5.0) -> dict:
    async with asyncio.timeout(timeout):
        while True:
            ev = json.loads(await ws.recv())
            if match(ev):
                return ev


class Harness:
    """A gateway whose turn hangs on a model that never answers."""

    def __init__(self, first: list[dict]) -> None:
        self.stops: list[str] = []
        self.requests: list[dict] = []

        async def chat(request: dict, **_):
            self.requests.append(request)
            for frame in first:
                yield frame
            await asyncio.Event().wait()

        async def stop(turn: str) -> None:
            self.stops.append(turn)

        self.gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0),
                               chat=chat, stop=stop)

    async def __aenter__(self):
        self._serve = self.gateway.serve()
        server = await self._serve.__aenter__()
        self.url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        return self

    async def __aexit__(self, *exc) -> None:
        await self._serve.__aexit__(*exc)

    def connect(self):
        return connect(self.url, additional_headers={"x-pronis-token": TOKEN})


@pytest.fixture(autouse=True)
def _talk_files(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def turn_flag(ev: dict) -> bool | None:
    for patch in ev.get("delta") or []:
        if ev["type"] == AG.STATE_DELTA and patch.get("path") == "/chat_turn":
            return patch["value"]
    return None


async def started(ws) -> None:
    await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
    await ws.send(json.dumps(ASKED))
    await recv_until(ws, lambda ev: turn_flag(ev) is True)


async def test_stop_closes_the_reply_and_marks_it_stopped():
    async with Harness([chunk(), chunk("half a ")]) as h, h.connect() as ws:
        await started(ws)
        await recv_until(ws, lambda ev: ev["type"] == AG.TEXT_MESSAGE_CONTENT
                         and ev.get("delta") == "half a ")
        await ws.send(json.dumps({"type": "chat.stop"}))
        await recv_until(ws, lambda ev: turn_flag(ev) is False)
        assert h.stops == [h.requests[0]["turn"]]
        assert not h.gateway.state.replying()
        assert h.gateway._active_speech_hush.is_set()
        saved = talks.load(h.gateway._talk_id)["messages"]
        assert [(m["role"], m["content"], m.get("stopped")) for m in saved] == [
            ("user", "go", None), ("assistant", "half a ", True)]
        assert h.gateway.state.state["avatar"]["mode"] == "idle"


async def test_a_turn_stopped_before_its_first_word_still_shows_stopped():
    async with Harness([]) as h, h.connect() as ws:
        await started(ws)
        await ws.send(json.dumps({"type": "chat.stop"}))
        await recv_until(ws, lambda ev: turn_flag(ev) is False)
        last = h.gateway.state.messages[-1]
        assert (last["role"], last["content"], last["stopped"]) == ("assistant", "", True)


async def test_a_reloaded_page_can_stop_the_turn_it_did_not_start():
    async with Harness([chunk()]) as h:
        async with h.connect() as first:
            await started(first)
        async with h.connect() as second:
            snapshot = await recv_until(second, lambda ev: ev["type"] == AG.STATE_SNAPSHOT)
            assert snapshot["snapshot"]["chat_turn"] is True
            await second.send(json.dumps({"type": "chat.stop"}))
            await recv_until(second, lambda ev: turn_flag(ev) is False)
        assert not h.gateway.state.replying()


async def test_the_next_question_goes_through_after_a_stop():
    async with Harness([chunk()]) as h, h.connect() as ws:
        await started(ws)
        await ws.send(json.dumps({"type": "chat.stop"}))
        await recv_until(ws, lambda ev: turn_flag(ev) is False)
        await ws.send(json.dumps(ASKED))
        await recv_until(ws, lambda ev: turn_flag(ev) is True)
        assert len(h.requests) == 2 and h.requests[0]["turn"] != h.requests[1]["turn"]


async def test_send_comes_back_before_a_slow_engine_takes_the_stop():
    async with Harness([chunk()]) as h, h.connect() as ws:
        taken = asyncio.Event()

        async def slow_stop(turn: str) -> None:
            await taken.wait()
        h.gateway._stop = slow_stop
        await started(ws)
        await ws.send(json.dumps({"type": "chat.stop"}))
        try:
            await recv_until(ws, lambda ev: turn_flag(ev) is False, timeout=2)
        finally:
            taken.set()
        # Asked right away: the stopped turn has closed by the time it is read, so it is not refused.
        await ws.send(json.dumps(ASKED))
        answer = await recv_until(ws, lambda ev: turn_flag(ev) is True
                                  or ev.get("name") == "refused")
        assert turn_flag(answer) is True and len(h.requests) == 2


async def test_stop_with_no_turn_does_nothing():
    async with Harness([]) as h, h.connect() as ws:
        await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "chat.stop"}))
        await ws.send(json.dumps({"type": "resync"}))
        await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
        assert h.stops == []


async def test_a_tool_result_after_the_stop_stays_off_the_reply():
    async with Harness([chunk()]) as h, h.connect() as ws:
        await started(ws)
        await recv_until(ws, lambda ev: ev["type"] == AG.TEXT_MESSAGE_START
                         and ev.get("role") == "assistant")
        thread = h.gateway.translator.session_id
        await h.gateway.emit([event(AG.TOOL_CALL_START, thread, toolCallId="t1",
                                    toolCallName="web_search")])
        await ws.send(json.dumps({"type": "chat.stop"}))
        await recv_until(ws, lambda ev: turn_flag(ev) is False)
        await h.gateway.emit([event(AG.TOOL_CALL_RESULT, thread, toolCallId="t1",
                                    content="late")])
        assert h.gateway.state.messages[-1]["tools"][0]["result"] is None


@pytest.fixture
def slow_research(monkeypatch):
    runs = {"cancelled": 0}

    async def run(*a, **k):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            runs["cancelled"] += 1
            raise

    monkeypatch.setattr(research, "run", run)
    return runs


def research_error(ev: dict) -> bool:
    return ev.get("name") == "research.error"


async def start_research(gateway, principal: str) -> None:
    class Client:
        pass

    client = Client()
    client.principal = principal

    class Silent:
        async def send(self, _):
            pass

    await agents.on_research_run(gateway, Silent(), client, {"question": "why"})
    await asyncio.sleep(0)


async def test_stop_cuts_the_research_this_turn_started(slow_research):
    async with Harness([chunk()]) as h, h.connect() as ws:
        await started(ws)
        await start_research(h.gateway, "engine")
        await ws.send(json.dumps({"type": "chat.stop"}))
        await recv_until(ws, research_error)
        assert slow_research["cancelled"] == 1
        assert h.gateway.state.state["researching"] is False


async def test_stop_leaves_a_run_the_owner_started_from_the_panel(slow_research):
    async with Harness([chunk()]) as h, h.connect() as ws:
        await started(ws)
        await start_research(h.gateway, "cockpit")
        await ws.send(json.dumps({"type": "chat.stop"}))
        await recv_until(ws, lambda ev: turn_flag(ev) is False)
        assert slow_research["cancelled"] == 0
        h.gateway._research_task.cancel()


async def test_stop_research_cuts_a_run_after_its_turn_ended(slow_research):
    async with Harness([]) as h, h.connect() as ws:
        await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
        await start_research(h.gateway, "engine")
        assert h.gateway.state.state["researching"] is True
        await ws.send(json.dumps({"type": "research.stop"}))
        stopped = await recv_until(ws, research_error)
        assert stopped["value"]["error"] == "Stopped."
        assert slow_research["cancelled"] == 1


async def test_a_cancelled_research_kills_what_it_started(tmp_path):
    pidfile = tmp_path / "pid"
    script = ("import subprocess, time\n"
              f"open({str(pidfile)!r}, 'w').write(str(subprocess.Popen(['sleep', '60']).pid))\n"
              "time.sleep(60)\n")
    run = asyncio.create_task(research._invoke([sys.executable, "-c", script], 30))
    while not pidfile.exists() or not pidfile.read_text():
        await asyncio.sleep(0.02)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        await asyncio.sleep(0.1)
    os.kill(pid, 9)
    raise AssertionError("the run's child outlived the stop")


async def test_the_engine_is_told_the_turn_and_never_sees_it_in_the_body():
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=b"data: [DONE]\n\n")

    config = Config(tokens={"cockpit": TOKEN})
    request = {"type": "chat", "turn": "t1", "model": "m", "messages": []}
    async for _ in sources.chat_frames(config, request, transport=httpx.MockTransport(answer)):
        pass
    assert seen[-1].headers["x-pronis-turn"] == "t1"
    assert "turn" not in json.loads(seen[-1].content)


async def test_stop_reaches_the_engine_then_context_and_survives_either_down():
    seen: list[tuple[str, dict]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content or b"{}")))
        if len(seen) == 1:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={})

    config = Config(tokens={"surface": "s", "cockpit": TOKEN})
    await sources.chat_stop(config, "t1", transport=httpx.MockTransport(answer))
    assert seen == [("/v1/chat/stop", {"turn": "t1"}), ("/v1/chat/stop", {})]


class JarvisHooks:
    """The Messages addon's side of an @jarvis turn: one talk it is writing, and the stop it takes."""

    def __init__(self, monkeypatch, running: str = "jarvis-talk") -> None:
        self.running, self.stopped = running, []
        monkeypatch.setattr(chats, "_hooks", {**chats._hooks})

        async def stop(config, talk_id):
            self.stopped.append(talk_id)
            return True

        chats.register(jarvis_running=lambda talk_id="": talk_id in (running, "") and bool(running),
                       jarvis_stop=stop)


async def resynced(ws) -> None:
    await ws.send(json.dumps({"type": "resync"}))
    await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)


async def test_stop_with_a_talk_stops_that_jarvis_turn_and_leaves_the_cockpits_own(monkeypatch):
    hooks = JarvisHooks(monkeypatch)
    async with Harness([chunk("mine ")]) as h, h.connect() as ws:
        await started(ws)
        await ws.send(json.dumps({"type": "chat.stop", "talk": "jarvis-talk"}))
        await resynced(ws)
        assert hooks.stopped == ["jarvis-talk"]
        assert h.stops == [] and h.gateway.state.replying()  # the cockpit's turn runs on


async def test_stop_without_a_talk_is_the_cockpits_stop_as_before(monkeypatch):
    hooks = JarvisHooks(monkeypatch)
    async with Harness([chunk("half ")]) as h, h.connect() as ws:
        await started(ws)
        await ws.send(json.dumps({"type": "chat.stop"}))
        await recv_until(ws, lambda ev: turn_flag(ev) is False)
        assert hooks.stopped == [] and h.stops == [h.requests[0]["turn"]]


async def test_a_stop_for_a_talk_no_jarvis_turn_writes_is_ignored(monkeypatch):
    hooks = JarvisHooks(monkeypatch)
    async with Harness([chunk()]) as h, h.connect() as ws:
        await started(ws)
        await ws.send(json.dumps({"type": "chat.stop", "talk": "some-other-talk"}))
        await resynced(ws)
        assert hooks.stopped == [] and h.stops == [] and h.gateway.state.replying()


async def test_an_agent_token_cannot_stop_a_jarvis_turn(monkeypatch):
    hooks = JarvisHooks(monkeypatch)
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "omp": "omp-secret"}, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": "omp-secret"}) as ws:
            await ws.send(json.dumps({"type": "chat.stop", "talk": "jarvis-talk"}))
            refused = await recv_until(ws, lambda ev: ev.get("name") == "refused")
    assert refused["value"]["type"] == "chat.stop" and hooks.stopped == []

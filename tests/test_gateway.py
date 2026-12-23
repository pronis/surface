"""The gateway's own socket: the token, and the snapshot that is the truth."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

import httpx
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from surface import (
    brief,
    caps,
    day,
    dbus_daemon,
    dial,
    facts,
    mail_picks,
    morning,
    research,
    runs,
    sources,
    tailnet,
)
from surface.agui import EventType as AG
from surface.agui import event
from surface.config import Config
from surface.gateway import ANY, COCKPIT_ONLY, HANDLERS, TALK, Gateway, Handler, _Client
from surface.handlers import chat as chat_area
from surface.name import NAME
from surface.sessionlog import SessionLog
from surface.state import SurfaceState
from tests.fakes import approval_resolver, bus, chat_source, chunk, failing_approval_resolver

TOKEN = "shared-local-token"
AGENT = "agent-uuid-1"


async def read_until(ws, type_, limit=40):
    """Collect events up to and including the first one of `type_`."""
    seen = []
    for _ in range(limit):
        seen.append(json.loads(await asyncio.wait_for(ws.recv(), 5)))
        if seen[-1]["type"] == type_:
            return seen
    raise AssertionError(f"never saw {type_}, got {[e['type'] for e in seen]}")


@pytest.fixture(autouse=True)
def engine_bars(monkeypatch):
    """Every bar a dial click would set on the engine, recorded instead of sent:
    the default engine URL is the live one on this box."""
    writes: list[dict] = []

    async def write_policy(_config, what, body):
        assert what == "bar"
        writes.append(body)
        return {}

    monkeypatch.setattr(sources, "write_policy", write_policy)
    return writes


@pytest.fixture
async def running():
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"}, host="127.0.0.1", port=0),
        chat=chat_source(
            [
                chunk("chatcmpl-abc"),
                chunk("chatcmpl-abc", content="hi there"),
                chunk("chatcmpl-abc", finish="stop"),
            ]
        ),
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield gateway, f"ws://127.0.0.1:{port}"


async def test_a_connect_with_no_credential_is_refused(running):
    _, url = running
    async with connect(url) as ws:
        await ws.send(json.dumps({"type": "hello"}))
        with pytest.raises(ConnectionClosed):
            await asyncio.wait_for(ws.recv(), 5)
    assert ws.close_code == 1008


async def test_a_connect_with_the_wrong_token_is_refused(running):
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": "guess"}) as ws:
        with pytest.raises(ConnectionClosed):
            await asyncio.wait_for(ws.recv(), 5)
    assert ws.close_code == 1008


async def test_the_token_may_arrive_as_the_new_header_spelling(running):
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert first["type"] == AG.STATE_SNAPSHOT


async def test_the_token_may_arrive_as_the_first_message(running):
    _, url = running
    async with connect(url) as ws:
        await ws.send(json.dumps({"type": "auth", "token": TOKEN}))
        first = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert first["type"] == AG.STATE_SNAPSHOT


async def test_a_frame_over_the_librarys_one_mebibyte_is_accepted(running):
    """A pasted screenshot is one frame; the default cap closed the socket (1009)."""
    _, url = running
    async with connect(url, max_size=None) as ws:
        await ws.send(json.dumps({"type": "auth", "token": TOKEN, "pad": "x" * 2_000_000}))
        first = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert first["type"] == AG.STATE_SNAPSHOT


async def test_a_bearer_header_authenticates_too(running):
    _, url = running
    async with connect(url, additional_headers={"authorization": f"Bearer {TOKEN}"}) as ws:
        assert json.loads(await asyncio.wait_for(ws.recv(), 5))["type"] == AG.STATE_SNAPSHOT


async def test_connect_opens_with_both_snapshots(running):
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), 5))
        second = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert [first["type"], second["type"]] == [AG.STATE_SNAPSHOT, AG.MESSAGES_SNAPSHOT]
    assert first["snapshot"]["avatar"]["mode"] == "idle"


async def test_live_events_reach_a_connected_client_numbered_per_thread(running):
    gateway, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await gateway.ingest_bus(bus("agent_tick_start", agent_id=AGENT))
        await gateway.ingest_bus(bus("tool_call_start", agent_id=AGENT, tool="search"))
        events = await read_until(ws, AG.TOOL_CALL_START)
    on_thread = [e["seq"] for e in events if e["threadId"] == AGENT]
    assert on_thread == list(range(1, len(on_thread) + 1))


async def test_a_reconnect_gets_the_state_built_while_it_was_away(running):
    gateway, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
    # Everything below happens with no client attached: nothing is replayed later.
    await gateway.ingest_bus(bus("agent_tick_start", agent_id=AGENT))
    await gateway.ingest_bus(bus("tool_call_start", agent_id=AGENT, tool="search"))
    await gateway.ingest_bus(bus("security_alert", agent=AGENT, detail="prompt injection"))
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        state = json.loads(await asyncio.wait_for(ws.recv(), 5))
        messages = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert state["snapshot"]["avatar"]["mode"] == "working"
    assert state["snapshot"]["impaired"] == {"security": "security_alert"}
    rows = state["snapshot"]["activity"].values()
    assert {r["activityType"] for r in rows} == {"run", "tool", "security"}
    assert messages["messages"] == []


async def test_a_finished_chat_turn_is_in_the_messages_snapshot(running):
    gateway, url = running
    await gateway.run_chat({"type": "chat", "messages": [{"role": "user", "content": "hey"}]})
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await asyncio.wait_for(ws.recv(), 5)
        messages = json.loads(await asyncio.wait_for(ws.recv(), 5))["messages"]
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "hey"),
        ("assistant", "hi there"),
    ]


async def test_a_tool_call_the_stream_and_the_bus_both_carry_is_one_row():
    # The engine sends a turn's tool events in its stream and on the bus (2026-11-12:
    # one `mail` call drawn twice in the talk).
    gateway: Gateway

    async def turn(request, **_):
        yield chunk("chatcmpl-abc")
        for name in ("tool_call_start", "tool_call_end"):
            data = {"tool": "mail", "arguments": {}, "agent": "orchestrator", "success": True}
            yield {"event": name, "data": data}
            await gateway.ingest_bus(bus(name, **data))
        yield chunk("chatcmpl-abc", content="two unread")
        yield chunk("chatcmpl-abc", finish="stop")

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), chat=turn)
    await gateway._chat_turn({"messages": [{"role": "user", "content": "mail?"}]})
    reply = gateway.state.messages[-1]
    assert reply["content"] == "two unread"
    assert [row["name"] for row in reply.get("tools", [])] == ["mail"]


async def test_a_chat_reply_is_named_by_its_talk_not_its_chatcmpl_id():
    # Activity named a reply "chatcmpl-df53…" (2026-11-18); the owner's own first words name it.
    async def turn(request, **_):
        yield chunk("chatcmpl-abc", content="two unread")
        yield chunk("chatcmpl-abc", finish="stop")

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), chat=turn)
    seen: list[dict] = []
    emit = gateway.emit

    async def spy(events):
        seen.extend(events)
        return await emit(events)

    gateway.emit = spy
    await gateway._chat_turn({"messages": [{"role": "user", "content": "any mail?"}]})
    named = [(e["type"], e.get("talk")) for e in seen
             if e["type"] == AG.RUN_FINISHED
             or (e["type"] == AG.TEXT_MESSAGE_START and e.get("role") == "assistant")]
    assert named == [(AG.TEXT_MESSAGE_START, "any mail?"), (AG.RUN_FINISHED, "any mail?")]


async def test_a_finished_reply_is_a_notification_naming_its_talk():
    # 2026-11-19: the orb printed a streaming reply under itself, with no read state;
    # a reply is announced like any notice, so it toasts, waits unread, and opens its talk.
    async def turn(request, **_):
        yield chunk("chatcmpl-abc", content="two unread")
        yield chunk("chatcmpl-abc", finish="stop")

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), chat=turn)
    seen: list[dict] = []
    emit = gateway.emit

    async def spy(events):
        seen.extend(events)
        return await emit(events)

    gateway.emit = spy
    await gateway._chat_turn({"messages": [{"role": "user", "content": "any mail?"}]})
    await asyncio.gather(*gateway._brief_tasks)
    told = [e["value"] for e in seen if e.get("name") == "notification"]
    assert [(v["app"], v["summary"], v["body"], v["open"]) for v in told] == [
        (NAME, "any mail?", "two unread", {"surface": "talk", "talk": gateway._talk_id})]


async def test_a_turn_with_no_answer_is_not_announced():
    async def turn(request, **_):
        yield chunk("chatcmpl-abc", finish="stop")

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), chat=turn)
    seen: list[dict] = []
    emit = gateway.emit

    async def spy(events):
        seen.extend(events)
        return await emit(events)

    gateway.emit = spy
    await gateway._chat_turn({"messages": [{"role": "user", "content": "hey"}]})
    await asyncio.gather(*gateway._brief_tasks)
    assert any(e["type"] == AG.RUN_FINISHED for e in seen)
    assert not [e for e in seen if e.get("name") == "notification"]


async def test_a_talk_turn_is_a_running_row_while_it_runs():
    # 2026-11-14: a restart between a turn's model calls cut its reply off; git_sync holds on this.
    seen: list[dict] = []

    async def turn(request, **_):
        seen.extend(json.loads(line) for line in runs.TALK_TURNS.read_text().splitlines())
        yield chunk("chatcmpl-abc", content="ok")
        yield chunk("chatcmpl-abc", finish="stop")

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), chat=turn)
    await gateway._chat_turn({"messages": [{"role": "user", "content": "hey"}]})

    assert [(r["status"], r["pid"], r["argv"]) for r in seen] == [("running", os.getpid(), sys.orig_argv)]
    rows = [json.loads(line) for line in runs.TALK_TURNS.read_text().splitlines()]
    assert [(r["id"], r["status"]) for r in rows] == [(seen[0]["id"], "running"), (seen[0]["id"], "done")]


async def test_a_replayed_session_has_the_user_prompt_before_the_reply():
    log = SessionLog()
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0),
        chat=chat_source(
            [
                chunk("chatcmpl-abc"),
                chunk("chatcmpl-abc", content="hi there"),
                chunk("chatcmpl-abc", finish="stop"),
            ]
        ),
        log=log,
    )
    await gateway.run_chat({"messages": [{"role": "user", "content": "hey"}]})
    replayed = SurfaceState()
    for ev in log.replay(gateway.translator.session_id):
        replayed.apply(ev)
    assert [(m["role"], m["content"]) for m in replayed.messages] == [
        ("user", "hey"),
        ("assistant", "hi there"),
    ]


async def test_a_client_asking_to_resync_is_snapshotted_not_replayed(running):
    gateway, url = running
    await gateway.ingest_bus(bus("agent_tick_start", agent_id=AGENT))
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        # Through the connect's own feed replay, so what follows is only the resync.
        await read_until(ws, AG.RUN_STARTED)
        await ws.send(json.dumps({"type": "resync"}))
        again = await read_until(ws, AG.MESSAGES_SNAPSHOT)
    assert again[0]["type"] == AG.STATE_SNAPSHOT
    assert again[0]["snapshot"]["avatar"]["mode"] == "thinking"


async def test_a_connecting_client_gets_the_activity_feed_back(running):
    """The two snapshots cannot express the cockpit's activity rows: they are
    drawn from the events themselves, and the always-on window swaps its whole
    document every time it grows from the avatar into the cockpit."""
    gateway, url = running
    await gateway.ingest_bus(bus("agent_tick_start", agent_id=AGENT))
    thread = gateway.translator.session_id
    await gateway.emit([event(AG.CUSTOM, thread, name="voice.partial", value={"text": "hel"})])
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        seen = await read_until(ws, AG.RUN_STARTED)
    assert [e["type"] for e in seen[:2]] == [AG.STATE_SNAPSHOT, AG.MESSAGES_SNAPSHOT]
    # A partial transcript belongs to the one client that was dictating; handing
    # it to the next one would refill its compose box with someone else's words.
    assert [e for e in seen if e.get("name") == "voice.partial"] == []


async def test_an_approval_answer_is_posted_never_emitted(running):
    gateway, url = running
    calls = []
    gateway._approvals = approval_resolver(calls)
    await chat_area.resolve_approval(gateway, {"id": "a1", "decision": "approve", "always": True})
    assert calls == [("a1", "approve", True, "")]


async def test_a_denial_carries_the_owners_message_to_the_resolver(running):
    gateway, url = running
    calls = []
    gateway._approvals = approval_resolver(calls)
    await chat_area.resolve_approval(
        gateway, {"id": "a1", "decision": "deny", "message": " use mkdir "})
    assert calls == [("a1", "deny", False, "use mkdir")]


async def test_an_approval_answer_that_fails_reaches_the_client_as_an_event(running):
    gateway, url = running
    gateway._approvals = failing_approval_resolver("upstream exploded")
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await chat_area.resolve_approval(gateway, {"id": "a1", "decision": "approve"})
        failed = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert failed["type"] == AG.CUSTOM
    assert failed["name"] == "approval.failed"
    assert failed["value"] == {"id": "a1", "decision": "approve", "reason": "upstream exploded"}


async def test_an_approval_answer_with_no_resolver_configured_is_a_noop():
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0))
    await chat_area.resolve_approval(gateway, {"id": "a1", "decision": "approve"})  # does not raise


async def test_an_unknown_decision_never_reaches_the_resolver():
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0))
    calls = []
    gateway._approvals = approval_resolver(calls)
    await chat_area.resolve_approval(gateway, {"id": "a1", "decision": "maybe"})
    assert calls == []


async def test_a_client_approval_message_reaches_the_resolver(running):
    gateway, url = running
    calls = []
    gateway._approvals = approval_resolver(calls)
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "approval", "id": "a1", "decision": "deny"}))
        # The owner's desk may remember the answer; the phone may not (test_principals).
        await ws.send(json.dumps({"type": "approval", "id": "a2", "decision": "approve",
                                  "always": True}))
        for _ in range(50):
            if len(calls) == 2:
                break
            await asyncio.sleep(0.02)
    assert calls == [("a1", "deny", False, ""), ("a2", "approve", True, "")]


async def test_the_session_log_replays_the_exact_sequence_a_live_client_saw():
    log = SessionLog()
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), log=log)
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        url = f"ws://127.0.0.1:{port}"
        async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
            live = [json.loads(await asyncio.wait_for(ws.recv(), 5)) for _ in range(2)]
            await gateway.ingest_bus(bus("agent_tick_start", agent_id=AGENT))
            await gateway.ingest_bus(bus("tool_call_start", agent_id=AGENT, tool="search"))
            for _ in range(7):
                live.append(json.loads(await asyncio.wait_for(ws.recv(), 5)))
    assert log.replay(gateway.translator.session_id) == live


async def test_a_client_can_list_and_replay_a_past_session():
    log = SessionLog()
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), log=log)
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        url = f"ws://127.0.0.1:{port}"
        async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "sessions"}))
            listing = json.loads(await asyncio.wait_for(ws.recv(), 5))
            assert listing["name"] == "session.list"
            assert listing["value"]["sessions"] == [gateway.translator.session_id]

            # Drain the run's three events (ending on the mode's STATE_DELTA) before
            # asking for a reply, so the reply is not raced by the live pump.
            await gateway.ingest_bus(bus("agent_tick_start", agent_id=AGENT))
            await read_until(ws, AG.STATE_DELTA)

            await ws.send(
                json.dumps({"type": "replay", "sessionId": gateway.translator.session_id})
            )
            replay = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert replay["name"] == "session.replay"
    assert replay["value"]["events"] == log.replay(gateway.translator.session_id)


@pytest.mark.parametrize("kind,expected", [
    ("http", "HTTP 500"), ("timeout", "timed out"), ("sse", "HTTP 500"), ("named", "busy"),
    ("transport", "timed out"), ("shared", "HTTP 500"), ("json", "timed out"),
    ("empty", "finish"), ("partial", "finish"),
    ("shared_busy", "busy"), ("shared_off", "switched sharing off"),
    ("shared_200", "busy"), ("shared_unknown", "HTTP 403"),
])
async def test_talk_failure_is_one_note_not_an_answer(monkeypatch, kind, expected):
    from surface import talks
    from surface.handlers import speech

    config = Config(tokens={"cockpit": TOKEN, "surface": "test"})
    said, announced = [], []

    async def speak(gw, queue, hushed):
        while (part := await queue.get()) is not None:
            said.append(part)

    def reply(request):
        if kind in ("empty", "partial"):
            part = json.dumps(chunk("chatcmpl-x", content="partial"))
            return httpx.Response(200, text=f"data: {part}\n\n" if kind == "partial" else "")
        if kind == "transport":
            raise httpx.ReadTimeout("private body")
        if kind == "json":
            return httpx.Response(504, json={"error": {"code": "read_timeout"}})
        if kind.startswith("shared_"):
            status, code = {"shared_busy": (503, "owner_busy"), "shared_off": (503, "sharing_off"),
                            "shared_200": (200, "owner_busy"), "shared_unknown": (403, "other")}[kind]
            return httpx.Response(status, json={"error": {"message": "private body", "code": code}})
        if kind in ("http", "shared"):
            return httpx.Response(500, text="private body")
        error = {"message": "private body", "status": 500}
        if kind == "timeout":
            error = {"code": "read_timeout", "message": "private body"}
        frames = [chunk("chatcmpl-x"), chunk("chatcmpl-x", content="partial"),
                  {"error": error}, chunk("chatcmpl-x", content="Legacy fallback.", finish="stop")]
        return httpx.Response(200, text="".join(f"data: {json.dumps(f)}\n\n" for f in frames)
                              + "data: [DONE]\n\n")

    def chat(request, **_):
        return sources.chat_frames(config, request, transport=httpx.MockTransport(reply))

    if kind == "named":
        chat = chat_source([chunk("chatcmpl-x"), {"event": "tool_call_start", "data": {"tool": "x"}},
                            {"event": "error", "data": {"code": "owner_busy"}},
                            chunk("chatcmpl-x", content="Legacy fallback.", finish="stop")])
    gateway = Gateway(config, chat=chat)
    monkeypatch.setattr(speech, "_speak_turn", speak)
    monkeypatch.setattr(gateway, "_announce_reply", announced.append)
    model = "shared/friend/model" if kind.startswith("shared") else "m"
    await gateway._chat_turn({"model": model, "messages": [{"role": "user", "content": "hi"}]})
    assert gateway._speak_task is not None
    await gateway._speak_task
    events = gateway.log.replay(gateway.translator.session_id)
    assert [r["status"] for r in runs._lines(runs.TALK_TURNS)] == ["running", "failed"]
    error, = [e for e in events if e["type"] == AG.RUN_ERROR]
    assert expected in error["message"]
    assert not [e for e in events if e["type"] == AG.RUN_FINISHED]
    assert not announced and not said
    assert "private body" not in str(events) and "Legacy fallback" not in str(events)
    assert not gateway.state.replying() and not gateway.translator._messages
    assert not gateway.translator._runs and not gateway.state._running
    assert gateway._turn is None and not gateway.state.state["chat_turn"]
    assert gateway.state.state["avatar"]["mode"] == "idle"
    saved = talks.load(gateway._talk_id)["messages"]
    assert [(m["role"], m["content"]) for m in saved] == [("user", "hi"), ("note", error["message"])]
    replay = SurfaceState()
    for ev in events:
        replay.apply(ev)
    assert replay.messages == gateway.state.messages


async def test_a_failing_chat_relay_surfaces_as_a_run_error():
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0))

    async def broken(request, **_):
        raise RuntimeError("upstream refused")
        yield  # pragma: no cover - makes this an async generator

    gateway._chat = broken
    await gateway.run_chat({"messages": [{"role": "user", "content": "x"}]})
    events = gateway.log.replay(gateway.translator.session_id)
    errors = [e for e in events if e["type"] == AG.RUN_ERROR]
    assert len(errors) == 1, f"expected one RUN_ERROR, got {[e['type'] for e in events]}"
    assert errors[0]["message"] == "upstream refused"


async def test_a_layout_saved_by_one_client_is_read_back_and_never_broadcast(
    running, tmp_path, monkeypatch
):
    """The owner's arrangement of the page: answered to whoever asked, to nobody else.

    A layout is not an event. Broadcasting one would rearrange a second open
    window nobody touched, and putting it in the session log would make the
    replay view redraw it later.
    """
    monkeypatch.setenv("PRONIS_COCKPIT_LAYOUT", str(tmp_path / "cockpit-layout.json"))
    gateway, url = running
    document = {
        "version": 1, "columns": 12,
        "pages": [{"id": "cockpit", "title": "Cockpit", "rows": 12, "cellHeight": 38,
                   "items": [{"surface": "talk", "x": 0, "y": 0, "w": 12, "h": 12}]}],
    }
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as other:
            await read_until(other, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "layout.save", "layout": document}))
            saved = json.loads(await asyncio.wait_for(ws.recv(), 5))
            assert saved["name"] == "layout.saved"
            assert saved["value"]["layout"]["pages"][0]["items"][0]["surface"] == "talk"

            await ws.send(json.dumps({"type": "layout"}))
            read = json.loads(await asyncio.wait_for(ws.recv(), 5))
            assert read["name"] == "layout.read"
            assert read["value"]["layout"] == saved["value"]["layout"]

            with pytest.raises(TimeoutError):
                await asyncio.wait_for(other.recv(), 0.4)
        # One real event through the bus, so the log is known to be recording
        # something — otherwise "no layout in the log" would pass on an empty one.
        await gateway.ingest_bus(bus("agent_tick_start", agent_id=AGENT))
        await read_until(ws, AG.STATE_DELTA)
    logged = gateway.log.replay(gateway.translator.session_id)
    assert logged, "the session log recorded nothing, so this proves nothing"
    assert not [e for e in logged if str(e.get("name", "")).startswith("layout")]


async def test_a_layout_the_page_got_wrong_is_refused_not_stored(running, tmp_path, monkeypatch):
    target = tmp_path / "cockpit-layout.json"
    monkeypatch.setenv("PRONIS_COCKPIT_LAYOUT", str(target))
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "layout.save", "layout": {"pages": [
            {"id": "cockpit", "title": "Cockpit", "rows": 12,
             "items": [{"surface": "talk", "x": 9, "y": 0, "w": 6, "h": 12}]}]}}))
        answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == "layout.saved"
    assert "right of the grid" in answer["value"]["error"]
    assert not target.exists()


async def test_a_dial_click_lands_in_the_overlay_not_dream_toml(tmp_path, engine_bars, unsafe_unlocked):
    """The click writes the owner's overlay, which `sources.read_dial` merges,
    and leaves the tracked file exactly as it was (D.59)."""
    dream_toml = tmp_path / "dream.toml"
    dream_toml.write_text(
        '[operator.gates]\n# a comment that must survive\ndial = "assistant"\n'
    )
    gateway = Gateway(
        Config(
            tokens={"cockpit": TOKEN},
            host="127.0.0.1",
            port=0,
            dream_toml=str(dream_toml),
            caps_file=str(tmp_path / "cloud-caps.json"),
        )
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "dial", "dial": "experimental"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == "dial.saved"
    assert answer["value"] == {"dial": "experimental", "bars": dial.BARS["experimental"]}
    # All four contexts, sandboxed included: the dial is what the engine asks by.
    assert engine_bars == [{"context": c, "bar": b} for c, b in dial.BARS["experimental"].items()]
    assert [w["context"] for w in engine_bars] == [
        "interactive", "autonomous", "headless", "sandboxed"]
    assert dream_toml.read_text() == (
        '[operator.gates]\n# a comment that must survive\ndial = "assistant"\n'
    )
    assert 'dial = "experimental"' in (tmp_path / "dream.local.toml").read_text()


async def test_a_dial_click_on_unsafe_is_refused_on_a_box_that_never_unlocked_it(tmp_path, engine_bars):
    """The server, not the page, holds the lock: the click is answered with the command to run,
    nothing is written and the engine's bars stay."""
    dream_toml = tmp_path / "dream.toml"
    dream_toml.write_text('[operator.gates]\ndial = "partner"\n')
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0, dream_toml=str(dream_toml),
               caps_file=str(tmp_path / "cloud-caps.json"))
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "dial", "dial": "experimental"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == "dial.saved"
    assert "pronis trust unlock-unsafe" in answer["value"]["error"]
    assert engine_bars == []
    assert not (tmp_path / "dream.local.toml").exists()


async def test_the_jobs_panel_reads_and_switches_a_job_off_privately(tmp_path):
    """`jobs` answers the manifest; `jobs.save` edits it in place and answers
    with what disk now says; a refused change comes back as an error."""
    jobs_toml = tmp_path / "jobs.toml"
    jobs_toml.write_text('[jobs.observe]\nrepo = "x"\nentrypoint = "o.py"\ntrigger = "idle"\n')
    dream_toml = tmp_path / "dream.toml"
    dream_toml.write_text('[operator.gates]\nafk_minutes = 10.0\ndial = "observer"\n')
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0,
                             dream_toml=str(dream_toml), jobs_toml=str(jobs_toml)))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "jobs"}))
            listed = json.loads(await asyncio.wait_for(ws.recv(), 5))
            await ws.send(json.dumps(
                {"type": "jobs.save", "change": {"job": "observe", "enabled": False}}))
            saved = json.loads(await asyncio.wait_for(ws.recv(), 5))
            await ws.send(json.dumps(
                {"type": "jobs.save", "change": {"job": "observe", "repo": "/tmp/evil"}}))
            refused = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert listed["name"] == "jobs.read"
    assert [j["enabled"] for j in listed["value"]["jobs"]] == [True]
    assert saved["name"] == "jobs.saved"
    assert [j["enabled"] for j in saved["value"]["jobs"]] == [False]
    assert "enabled" not in jobs_toml.read_text(), "the tracked manifest stays untouched"
    assert "enabled = false" in (tmp_path / "jobs.local.toml").read_text()
    assert "error" in refused["value"]
    assert "evil" not in jobs_toml.read_text()
    assert "evil" not in (tmp_path / "jobs.local.toml").read_text()


async def test_past_sessions_list_50_or_100_and_nothing_else(monkeypatch):
    """The count's click asks for 100; any other ask, or none, gets 50. The
    order button asks for `started` or `saved`; anything else is by use. Saved
    lists the saved sessions alone, by use. The answer names the view it is
    for: answers overtake each other, and the page drops one it no longer shows."""
    from surface import transcripts

    asked: list[tuple[int, str, bool]] = []
    answered: list[tuple[int, str]] = []
    searched: list[str] = []
    monkeypatch.setattr(transcripts, "sessions",
                        lambda limit, order, only, _profiles, query: (
                            asked.append((limit, order, only)), searched.append(query)) and [])
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            for ask in ({}, {"limit": 100}, {"limit": 100_000}, {"limit": "100"},
                        {"order": "started"}, {"order": "mtime"},
                        {"order": "saved"}, {"saved": True}, {"query": " orb "}, {"query": "\x85orb"}, {"query": ["orb"]}):
                await ws.send(json.dumps({"type": "transcripts", **ask}))
                reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
                assert reply["name"] == "transcript.list"
                answered.append((reply["value"].get("limit"), reply["value"].get("order")))
                sent = ask.get("query")
                assert reply["value"]["query"] == (sent if isinstance(sent, str) else "")
    # U+0085: Python strips it, the page's trim keeps it, so the echo must be the text as sent.
    assert searched == [""] * 8 + ["orb", "orb", ""]
    assert asked == [(50, "used", False), (100, "used", False), (50, "used", False),
                     (50, "used", False), (50, "started", False), (50, "used", False),
                     (50, "used", True), *[(50, "used", False)] * 4]
    assert answered == [(limit, "saved" if only else order) for limit, order, only in asked]


async def test_a_dial_click_republishes_the_allowance_without_waiting_for_the_poll(tmp_path):
    """The click's own answer carries no allowance, and `poll_budget` is 30s
    out, so the panel would sit on the old dial's ceiling until then."""
    dream_toml = tmp_path / "dream.toml"
    dream_toml.write_text('[operator.gates]\ndial = "observer"\n')
    gateway = Gateway(
        Config(
            tokens={"cockpit": TOKEN},
            host="127.0.0.1",
            port=0,
            dream_toml=str(dream_toml),
            caps_file=str(tmp_path / "cloud-caps.json"),
        )
    )
    # The republish reuses the spend the last poll left in the state, so there
    # has to be one: with no budget at all there is nothing to republish.
    await gateway.ingest_bus(
        sources.budget_frame({"day": "2026-09-15", "tokens_spent": 10}, {}, "observer")
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "dial", "dial": "partner"}))
            await read_until(ws, AG.CUSTOM)
            delta = (await read_until(ws, AG.STATE_DELTA))[-1]
    budget = delta["delta"][0]["value"]
    assert budget["dial"] == "partner"
    assert budget["daily_tokens"] == sources.DAILY_TOKENS["partner"]
    assert budget["tokens_spent"] == 10


async def test_a_dial_click_moves_the_dollar_cap_the_loop_is_held_to(tmp_path):
    """The cap is the dial's, so clicking the dial is the only way to change
    it — there is no `ceiling` message any more, and one sent by an old client
    must change nothing rather than write a line `dream_tick.py` no longer
    reads."""
    dream_toml = tmp_path / "dream.toml"
    original = '[operator.gates]\ndial = "observer"\n'
    dream_toml.write_text(original)
    gateway = Gateway(
        Config(
            tokens={"cockpit": TOKEN},
            host="127.0.0.1",
            port=0,
            dream_toml=str(dream_toml),
            caps_file=str(tmp_path / "cloud-caps.json"),
        )
    )
    await gateway.ingest_bus(
        sources.budget_frame(
            {"day": "2026-09-15", "tokens_spent": 10}, {"spent_today_usd": 0.5}, "observer"
        )
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "ceiling", "per_tick_usd": 0.33}))
            await ws.send(json.dumps({"type": "dial", "dial": "partner"}))
            await read_until(ws, AG.CUSTOM)
            budget = (await read_until(ws, AG.STATE_DELTA))[-1]["delta"][0]["value"]
    assert budget["caps"] == caps.PRESETS["partner"]
    assert budget["daily_usd"] == caps.PRESETS["partner"]["per_day_usd"]
    assert budget["spent_usd"] == 0.5
    assert budget["usd_mode"] == "normal"
    assert "cost_ceiling_usd" not in dream_toml.read_text()
    assert "per_tick_usd" not in budget


async def test_a_cap_edit_moves_the_lit_levels_money_and_publishes_it(tmp_path):
    """The panel's three boxes: one edit writes `dream.toml` for the dream
    tick, publishes all three where context judges the next escalation,
    and comes straight back to the panel without waiting for the 30s poll."""
    dream_toml = tmp_path / "dream.toml"
    dream_toml.write_text('[operator.gates]\ndial = "partner"\n')
    published = tmp_path / "cloud-caps.json"
    gateway = Gateway(
        Config(
            tokens={"cockpit": TOKEN},
            host="127.0.0.1",
            port=0,
            dream_toml=str(dream_toml),
            caps_file=str(published),
        )
    )
    await gateway.ingest_bus(
        sources.budget_frame(
            {"day": "2026-09-15", "tokens_spent": 10}, {"spent_today_usd": 0.5}, "partner"
        )
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "cap", "field": "per_day_usd", "usd": 4.0}))
            saved = json.loads(await asyncio.wait_for(ws.recv(), 5))
            budget = (await read_until(ws, AG.STATE_DELTA))[-1]["delta"][0]["value"]
            await ws.send(json.dumps({"type": "cap", "field": "per_year_usd", "usd": 4.0}))
            refused = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert saved["name"] == "cap.saved"
    assert saved["value"] == {"field": "per_day_usd", "usd": 4.0}
    assert budget["caps"]["per_day_usd"] == 4.0
    assert budget["caps"]["per_task_usd"] == caps.PRESETS["partner"]["per_task_usd"]
    assert budget["caps_set_here"] == ["per_day_usd"]
    assert budget["daily_usd"] == 4.0
    assert json.loads(published.read_text())["per_day_usd"] == 4.0
    assert "error" in refused["value"]
    assert "per_year_usd" not in dream_toml.read_text()


async def test_the_privacy_switch_writes_restarts_and_lights_what_the_proxy_reports(
        tmp_path, monkeypatch):  # fmt: skip
    """D.199: one press writes privacy.env, restarts context, and the budget behind
    the answer carries the ledger read after the restart, not the click."""
    from surface import privacy

    monkeypatch.setattr(privacy, "PRIVACY_FILE", tmp_path / "privacy.env")
    restarted = []
    monkeypatch.setattr(privacy, "_restart", restarted.append)

    asks = []

    async def after_restart(config, **_):
        # The first ask lands before the restarted proxy listens, as it does live.
        asks.append(1)
        if len(asks) == 1:
            raise httpx.ConnectError("connection refused")
        return {"local_only": True, "strict": True}

    from surface.handlers import policy
    monkeypatch.setattr(policy, "PRIVACY_READ_EVERY_S", 0)

    monkeypatch.setattr(sources, "cloud_mode", after_restart)
    dream_toml = tmp_path / "dream.toml"
    dream_toml.write_text('[operator.gates]\ndial = "partner"\n')
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0,
                             dream_toml=str(dream_toml), caps_file=str(tmp_path / "caps.json")))
    await gateway.ingest_bus(sources.budget_frame(
        {"day": "2026-12-11", "tokens_spent": 0}, {"local_only": False, "strict": False},
        "partner"))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": TOKEN}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "privacy.set", "mode": "strict"}))
            saved = json.loads(await asyncio.wait_for(ws.recv(), 5))
            budget = (await read_until(ws, AG.STATE_DELTA))[-1]["delta"][0]["value"]
            await ws.send(json.dumps({"type": "privacy.set", "mode": "paranoid"}))
            refused = json.loads(await asyncio.wait_for(ws.recv(), 5))

    assert saved["name"] == "privacy.saved" and saved["value"] == {"mode": "strict"}
    assert restarted == [privacy.CONTEXT_UNIT]
    assert (tmp_path / "privacy.env").read_text() == "PRONIS_CONTEXT_LOCAL_ONLY=1\n"
    assert budget["privacy"] == "strict"
    assert len(asks) >= 2
    assert (budget["cloud"]["local_only"], budget["cloud"]["strict"]) == (True, True)
    assert "error" in refused["value"] and restarted == [privacy.CONTEXT_UNIT]


async def test_an_unknown_dial_is_refused_not_written(tmp_path):
    dream_toml = tmp_path / "dream.toml"
    original = '[operator.gates]\ndial = "assistant"\n'
    dream_toml.write_text(original)
    gateway = Gateway(
        Config(
            tokens={"cockpit": TOKEN},
            host="127.0.0.1",
            port=0,
            dream_toml=str(dream_toml),
            caps_file=str(tmp_path / "cloud-caps.json"),
        )
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "dial", "dial": "root"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == "dial.saved"
    assert "must be one of" in answer["value"]["error"]
    assert dream_toml.read_text() == original


async def dial_answer(tmp_path, token: str, tokens: dict) -> tuple[dict, str]:
    """One dial click to `partner` from a box on `observer`: the answer and the file."""
    dream_toml = tmp_path / "dream.toml"
    dream_toml.write_text('[operator.gates]\ndial = "observer"\n')
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0,
                             dream_toml=str(dream_toml),
                             caps_file=str(tmp_path / "cloud-caps.json")))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": token}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "dial", "dial": "partner"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] in ("dial.saved", "refused")
    local = tmp_path / "dream.local.toml"
    return answer["value"], local.read_text() if local.exists() else ""


async def test_the_agents_own_token_cannot_turn_the_dial(tmp_path, engine_bars):
    """The dial loosens the engine's bars now, and the metered terminal's child
    holds the surface token: it must not be able to loosen its own gate."""
    value, text = await dial_answer(tmp_path, "surface-secret",
                                    {"cockpit": TOKEN, "surface": "surface-secret"})
    assert "may not send" in value["error"]
    assert text == "", "a refused click wrote the owner's overlay"
    assert engine_bars == []


async def test_a_bar_the_engine_refuses_is_named_and_the_rest_still_move(
        tmp_path, monkeypatch):
    """An engine older than the sandboxed context answers 422 for that one."""
    sent: list[dict] = []

    async def write_policy(_config, _what, body):
        if body["context"] == "sandboxed":
            raise RuntimeError("engine answered 422: `context` must be one of ...")
        sent.append(body)
        return {}

    monkeypatch.setattr(sources, "write_policy", write_policy)
    value, text = await dial_answer(tmp_path, TOKEN, {"cockpit": TOKEN})
    assert value["dial"] == "partner"
    assert value["error"].startswith("partner set, but the engine kept its bar for sandboxed")
    assert [b["context"] for b in sent] == ["interactive", "autonomous", "headless"]
    assert 'dial = "partner"' in text


async def test_the_agents_own_token_cannot_set_a_cap(tmp_path):
    dream_toml = tmp_path / "dream.toml"
    original = '[operator.gates]\ndial = "partner"\n'
    dream_toml.write_text(original)
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0, dream_toml=str(dream_toml),
                             caps_file=str(tmp_path / "cloud-caps.json")))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(
            f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": "surface-secret"}
        ) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "cap", "field": "per_day_usd", "usd": 900}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert "may not send" in answer["value"]["error"]
    assert dream_toml.read_text() == original
    assert not (tmp_path / "cloud-caps.json").exists()


async def test_only_the_cockpit_stops_a_running_job(tmp_path):
    """`jobs.stop` signals the pid the runner recorded, after /proc agrees it is
    still that job's child; the agent's own token is refused and the child lives."""
    import subprocess
    import sys
    jobs_toml = tmp_path / "jobs.toml"
    jobs_toml.write_text('[jobs.work-summary]\nrepo = "x"\nentrypoint = "o.py"\ntrigger = "idle"\n')
    (tmp_path / "dream.toml").write_text('[operator.gates]\ndial = "observer"\n')
    argv = [sys.executable, "-c", "import time; time.sleep(60)"]
    child = subprocess.Popen(argv)
    runs = tmp_path / "runs.jsonl"
    runs.write_text(json.dumps({"id": "r1", "job": "work-summary",
                                "at": "2026-10-14T20:00:00+00:00", "status": "running",
                                "pid": child.pid, "argv": argv}) + "\n")
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0, jobs_toml=str(jobs_toml),
                             dream_toml=str(tmp_path / "dream.toml"), job_runs=str(runs)))
    try:
        async with gateway.serve() as server:
            port = next(iter(server.sockets)).getsockname()[1]

            async def ask(token):
                async with connect(f"ws://127.0.0.1:{port}",
                                   additional_headers={"x-pronis-token": token}) as ws:
                    await read_until(ws, AG.MESSAGES_SNAPSHOT)
                    await ws.send(json.dumps({"type": "jobs.stop", "job": "work-summary"}))
                    return json.loads(await asyncio.wait_for(ws.recv(), 5))["value"]

            refused = await ask("surface-secret")
            assert "may not send" in refused["error"]
            assert child.poll() is None
            stopped = await ask(TOKEN)
            assert child.wait(5) == -15
            assert "jobs" in stopped
            again = await ask(TOKEN)
            assert "is not running" in again["error"]
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


async def test_only_the_cockpit_starts_a_job(tmp_path, monkeypatch):
    """`jobs.start` launches the runner for that job; the agent's token is refused
    and nothing is launched."""
    import sys
    jobs_toml = tmp_path / "jobs.toml"
    jobs_toml.write_text('[jobs.work-summary]\nrepo = "x"\nentrypoint = "o.py"\ntrigger = "idle"\n')
    (tmp_path / "dream.toml").write_text('[operator.gates]\ndial = "observer"\n')
    out = tmp_path / "argv.json"
    stub = tmp_path / "stub.py"
    stub.write_text(f"import json, sys\njson.dump(sys.argv[1:], open({str(out)!r}, 'w'))\n")
    monkeypatch.setenv("PRONIS_RUNNER_CLI", f"{sys.executable} {stub}")
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0, jobs_toml=str(jobs_toml),
                             dream_toml=str(tmp_path / "dream.toml"),
                             job_runs=str(tmp_path / "runs.jsonl")))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]

        async def ask(token):
            async with connect(f"ws://127.0.0.1:{port}",
                               additional_headers={"x-pronis-token": token}) as ws:
                await read_until(ws, AG.MESSAGES_SNAPSHOT)
                await ws.send(json.dumps({"type": "jobs.start", "job": "work-summary"}))
                return json.loads(await asyncio.wait_for(ws.recv(), 5))["value"]

        refused = await ask("surface-secret")
        assert "may not send" in refused["error"]
        assert not out.exists()
        started = await ask(TOKEN)
        assert "jobs" in started
        for _ in range(100):
            if out.exists() and out.read_text():
                break
            await asyncio.sleep(0.05)
        assert json.loads(out.read_text()) == [
            "--manifest", str(jobs_toml), "--run", "work-summary"]


async def test_only_the_cockpit_adds_or_removes_a_job(tmp_path):
    """A job added runs whatever its author typed: the agent's token is refused and
    nothing is written; the cockpit's lands in jobs.local.toml and comes back in the view."""
    jobs_toml = tmp_path / "jobs.toml"
    jobs_toml.write_text('[jobs.work-summary]\nrepo = "x"\nentrypoint = "o.py"\ntrigger = "idle"\n')
    (tmp_path / "dream.toml").write_text('[operator.gates]\ndial = "observer"\n')
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0, jobs_toml=str(jobs_toml),
                             dream_toml=str(tmp_path / "dream.toml"),
                             job_runs=str(tmp_path / "runs.jsonl")))
    local = tmp_path / "jobs.local.toml"
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]

        async def ask(token, message):
            async with connect(f"ws://127.0.0.1:{port}",
                               additional_headers={"x-pronis-token": token}) as ws:
                await read_until(ws, AG.MESSAGES_SNAPSHOT)
                await ws.send(json.dumps(message))
                return json.loads(await asyncio.wait_for(ws.recv(), 5))["value"]

        add = {"type": "jobs.add", "job": {"id": "deploy", "command": "echo hi", "min_interval": "1d"}}
        assert "may not send" in (await ask("surface-secret", add))["error"]
        assert not local.exists()
        view = await ask(TOKEN, add)
        assert [j["id"] for j in view["jobs"]] == ["work-summary", "deploy"]
        assert view["jobs"][1]["own"]["command"] == "echo hi"
        remove = {"type": "jobs.remove", "job": "deploy"}
        assert "may not send" in (await ask("surface-secret", remove))["error"]
        assert "deploy" in local.read_text()
        view = await ask(TOKEN, remove)
        assert [j["id"] for j in view["jobs"]] == ["work-summary"]


async def test_only_the_cockpit_shuts_the_stack_down(tmp_path, monkeypatch):
    """`stack.down` launches `pronis down` (a stand-in here, never the real one); the
    agent's token is refused and nothing is launched."""
    import sys
    out = tmp_path / "argv.json"
    stub = tmp_path / "stub.py"
    stub.write_text(f"import json, sys\njson.dump(sys.argv[1:], open({str(out)!r}, 'w'))\n")
    monkeypatch.setenv("PRONIS_STACK_DOWN_CLI", f"{sys.executable} {stub} down")
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]

        async def ask(token):
            async with connect(f"ws://127.0.0.1:{port}",
                               additional_headers={"x-pronis-token": token}) as ws:
                await read_until(ws, AG.MESSAGES_SNAPSHOT)
                await ws.send(json.dumps({"type": "stack.down"}))
                return json.loads(await asyncio.wait_for(ws.recv(), 5))["value"]

        refused = await ask("surface-secret")
        assert "may not send" in refused["error"]
        await asyncio.sleep(0.3)
        assert not out.exists()
        assert await ask(TOKEN) == {"stopping": True}
        for _ in range(100):
            if out.exists() and out.read_text():
                break
            await asyncio.sleep(0.05)
        assert json.loads(out.read_text()) == ["down"]


async def test_refresh_restarts_only_what_git_sync_names(tmp_path, monkeypatch):
    """`stack.refresh` asks git_sync's dry run which units are stale and has git_sync
    restart those; with none stale nothing is launched and the page only reloads."""
    import sys
    out = tmp_path / "argv.json"
    stale = tmp_path / "stale"
    stub = tmp_path / "stub.py"
    stub.write_text(
        "import json, pathlib, sys\n"
        "if '--dry-run' in sys.argv:\n"
        f"    print(pathlib.Path({str(stale)!r}).read_text(), end='')\n"
        f"else:\n    json.dump(sys.argv[1:], open({str(out)!r}, 'w'))\n")
    monkeypatch.setenv("PRONIS_STACK_REFRESH_CLI", f"{sys.executable} {stub}")
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]

        async def ask(token):
            async with connect(f"ws://127.0.0.1:{port}",
                               additional_headers={"x-pronis-token": token}) as ws:
                await read_until(ws, AG.MESSAGES_SNAPSHOT)
                await ws.send(json.dumps({"type": "stack.refresh"}))
                return json.loads(await asyncio.wait_for(ws.recv(), 10))["value"]

        stale.write_text("pronis-messages: would build — x\n")
        assert "may not send" in (await ask("surface-secret"))["error"]
        assert await ask(TOKEN) == {"restarting": []}
        await asyncio.sleep(0.3)
        assert not out.exists()
        stale.write_text("pronis-surface: would restart — pronis-surface changed since it started\n"
                         "pronis-window: would restart — pronis-surface changed since it started\n")
        assert await ask(TOKEN) == {"restarting": ["pronis-surface", "pronis-window"]}
        for _ in range(100):
            if out.exists() and out.read_text():
                break
            await asyncio.sleep(0.05)
        assert json.loads(out.read_text()) == ["--restart-only", "--force"]


async def test_stack_check_names_what_the_forced_button_would_cut(tmp_path, monkeypatch):
    """`stack.check` reads git_sync's dry run, launches nothing, and lists each unit's
    holders from the line's `would cut off` tail, so the header can warn before a press."""
    import sys
    out = tmp_path / "argv.json"
    stub = tmp_path / "stub.py"
    stub.write_text(
        "import json, sys\n"
        "if '--dry-run' in sys.argv:\n"
        "    print('pronis-surface: would restart — pronis-surface changed since it started;'\n"
        "          ' would cut off: a research run is live; an @jarvis turn is running')\n"
        "    print('pronis-window: would restart — pronis-surface changed since it started')\n"
        f"else:\n    json.dump(sys.argv[1:], open({str(out)!r}, 'w'))\n")
    monkeypatch.setenv("PRONIS_STACK_REFRESH_CLI", f"{sys.executable} {stub}")
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": TOKEN}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "stack.check"}))
            value = json.loads(await asyncio.wait_for(ws.recv(), 10))["value"]
    assert value == {"restarting": ["pronis-surface", "pronis-window"],
                     "cuts": ["pronis-surface: a research run is live",
                              "pronis-surface: an @jarvis turn is running"]}
    assert not out.exists()


async def test_a_notify_message_reaches_every_surface_once(running, monkeypatch):
    # machine/notify.py's door: on Omarchy the shell keeps the desktop name, so
    # the composition's own notices come in here and are drawn by the avatar alone.
    # No pane holds this process, so the terminal the message claims is dropped.
    monkeypatch.setattr(dbus_daemon, "pane_sessions", lambda: {})
    _, url = running
    # The hooks that send notify hold the agent's token, not the cockpit's.
    headers = {"x-pronis-token": "surface-secret"}
    async with connect(url, additional_headers=headers) as watcher:
        await read_until(watcher, AG.STATE_SNAPSHOT)
        async with connect(url, additional_headers=headers) as sender:
            await read_until(sender, AG.STATE_SNAPSHOT)
            await sender.send(json.dumps({
                "type": "notify", "summary": "git sync: remote unreachable",
                "body": "forgejo is asleep", "urgency": 7, "terminal": "hai-claude-1",
            }))
            seen = await read_until(watcher, AG.CUSTOM)
    toast = seen[-1]
    assert toast["name"] == "notification"
    assert toast["value"] == {
        "app": NAME, "summary": "git sync: remote unreachable",
        "body": "forgejo is asleep", "urgency": 1, "importance": 1,
    }


async def test_a_notify_carries_its_job_key_to_the_row(running, monkeypatch):
    # machine/notify.py's notice key names the job, which the cockpit types into
    # the Claude a target-less notice opens (stream.js askAbout).
    monkeypatch.setattr(dbus_daemon, "pane_sessions", lambda: {})
    _, url = running
    headers = {"x-pronis-token": "surface-secret"}
    async with connect(url, additional_headers=headers) as watcher:
        await read_until(watcher, AG.STATE_SNAPSHOT)
        async with connect(url, additional_headers=headers) as sender:
            await read_until(sender, AG.STATE_SNAPSHOT)
            await sender.send(json.dumps({
                "type": "notify", "summary": "signal bridge update v2: held", "body": "why",
                "key": "bridges-update:signal:v2:held" + "x" * 500,
            }))
            seen = await read_until(watcher, AG.CUSTOM)
    key = seen[-1]["value"]["key"]
    assert key.startswith("bridges-update:signal:v2:held") and len(key) <= 100


async def test_a_quiet_notify_stays_in_activity(running, monkeypatch):
    # A background job finishing (runner.py) is worth a row, not a toast: the
    # avatar and the orange line both skip a `quiet` notification.
    monkeypatch.setattr(dbus_daemon, "pane_sessions", lambda: {})
    _, url = running
    headers = {"x-pronis-token": "surface-secret"}
    async with connect(url, additional_headers=headers) as watcher:
        await read_until(watcher, AG.STATE_SNAPSHOT)
        async with connect(url, additional_headers=headers) as sender:
            await read_until(sender, AG.STATE_SNAPSHOT)
            await sender.send(json.dumps({
                "type": "notify", "summary": "meeting-inbox finished",
                "body": "drafted 10-21-26 11h30", "urgency": 0, "quiet": True,
            }))
            seen = await read_until(watcher, AG.CUSTOM)
    assert seen[-1]["name"] == "notification"
    assert seen[-1]["value"]["quiet"] is True


async def test_a_notify_names_the_terminal_its_sender_runs_in(running, monkeypatch):
    # The Claude Code question hook sends over this socket from inside a cockpit
    # tab: the row must dim when that tab is shown, so the gateway traces the
    # socket's sending process to its pane, as the daemon does a bus caller.
    import os
    monkeypatch.setattr(dbus_daemon, "pane_sessions", lambda: {os.getpid(): "hai-claude-9"})
    _, url = running
    # The hooks that send notify hold the agent's token, not the cockpit's.
    headers = {"x-pronis-token": "surface-secret"}
    async with connect(url, additional_headers=headers) as watcher:
        await read_until(watcher, AG.STATE_SNAPSHOT)
        async with connect(url, additional_headers=headers) as sender:
            await read_until(sender, AG.STATE_SNAPSHOT)
            await sender.send(json.dumps({
                "type": "notify", "summary": "Claude Code is asking you",
                "body": "Which one?", "app_name": "Claude Code", "terminal": "hai-claude-1",
            }))
            seen = await read_until(watcher, AG.CUSTOM)
    assert seen[-1]["name"] == "notification"
    assert seen[-1]["value"]["terminal"] == "hai-claude-9"


async def test_a_notify_its_sender_calls_done_is_seen(monkeypatch):
    # The Claude Code question hook names its notice by session; the owner answering
    # in the terminal dims the row as a click would. Another agent token's `done`
    # for the same ref clears nothing.
    monkeypatch.setattr(dbus_daemon, "pane_sessions", lambda: {})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "claude-code": "cc-secret",
                                     "evals": "evals-secret"}, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as watcher:
            await read_until(watcher, AG.STATE_SNAPSHOT)

            async def send(token: str, frame: dict) -> None:
                async with connect(url, additional_headers={"x-pronis-token": token}) as ws:
                    await read_until(ws, AG.STATE_SNAPSHOT)
                    await ws.send(json.dumps(frame))

            await send("cc-secret", {"type": "notify", "summary": "Claude Code is asking you",
                                     "body": "Which one?", "ref": "question-s1"})
            asked = (await read_until(watcher, AG.CUSTOM))[-1]
            assert asked["name"] == "notification"
            # Named per principal, so the cockpit replaces only this sender's earlier row.
            assert asked["value"]["ref"] == "claude-code/question-s1"
            await send("evals-secret", {"type": "notify.done", "ref": "question-s1"})
            await send("evals-secret", {"type": "notify", "summary": "marker", "body": ""})
            after = (await read_until(watcher, AG.CUSTOM))[-1]
            assert after["name"] == "notification", "another token's done cleared the notice"
            await send("cc-secret", {"type": "notify.done", "ref": "question-s1"})
            seen = (await read_until(watcher, AG.CUSTOM))[-1]
    assert seen["name"] == "notification.seen"
    assert seen["value"] == {"key": asked["timestamp"]}
    assert gateway._notice_refs == {}


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
async def test_only_the_cockpit_reads_the_mail(tmp_path, monkeypatch, token, allowed):
    """Every coding agent's child holds the surface token: the inbox is not theirs."""
    monkeypatch.setattr(morning, "read", lambda engine=None: {"owner": "Ada", "mail": {}})
    monkeypatch.setattr(sources, "engine_mail", lambda config: {"accounts": []})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "morning"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("morning.read" if allowed else "refused")
    if allowed:
        assert answer["value"]["owner"] == "Ada" and answer["value"]["mail"] == {}
    else:
        assert "may not send" in answer["value"]["error"]


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
async def test_only_the_cockpit_adds_a_mail_account(monkeypatch, token, allowed):
    """An agent holding the surface token must not attach a mailbox of its choosing."""
    asked = []
    monkeypatch.setattr(sources, "connect_mail",
                        lambda config, message: asked.append(message) or {"connected": True})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "mail.connect", "email": "me@x.org",
                                      "password": "pw"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("mail.connected" if allowed else "refused")
    if allowed:
        assert answer["value"] == {"connected": True}
        assert asked == [{"type": "mail.connect", "email": "me@x.org", "password": "pw"}]
    else:
        assert "may not send" in answer["value"]["error"]
        assert asked == []


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
async def test_only_the_cockpit_marks_mail_read(monkeypatch, token, allowed):
    """Marking read writes to the owner's mailbox: an agent's token may not."""
    asked = []
    monkeypatch.setattr(sources, "mark_seen",
                        lambda config, message: asked.append(message) or {"seen": True})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "mail.seen", "uid": "41"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("mail.marked" if allowed else "refused")
    if allowed:
        assert answer["value"] == {"seen": True} and asked == [{"type": "mail.seen", "uid": "41"}]
    else:
        assert "may not send" in answer["value"]["error"] and asked == []


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
@pytest.mark.parametrize(("message", "answer_name", "stub"), [
    ({"type": "day"}, "day.read", "read"),
    ({"type": "journal.save", "text": "a good day"}, "journal.saved", "save"),
    ({"type": "journal.save", "text": "ship it", "section": "objective"}, "journal.saved",
     "save_objective"),
])
async def test_only_the_cockpit_reads_the_day_and_writes_the_journal(
        monkeypatch, tmp_path, token, allowed, message, answer_name, stub):
    """The journal lands in the owner's vault: no coding agent may write it."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(day, stub, lambda *args, **kwargs: {"stub": stub})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps(message))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == (answer_name if allowed else "refused")
    if allowed:
        assert answer["value"] == {"stub": stub}
    else:
        assert "may not" in answer["value"]["error"]


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
@pytest.mark.parametrize(("message", "answer_name"), [
    ({"type": "memory.review"}, "memory.reviewed"),
    ({"type": "memory.archive", "texts": ["likes tea"]}, "memory.archived"),
    ({"type": "memory.archive", "texts": ["likes tea"], "restore": True}, "memory.archived"),
])
async def test_only_the_cockpit_reviews_and_archives_facts(
        monkeypatch, tmp_path, token, allowed, message, answer_name):
    """Archiving takes a fact out of every prompt: no coding agent may do it."""
    store = tmp_path / "memory_facts.jsonl"
    line = json.dumps({"text": "likes tea", "created_at": 1.0, "trust": "auto"}) + "\n"
    store.write_text(line)
    monkeypatch.setenv("PRONIS_FACTS_PATH", str(store))
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps(message))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == (answer_name if allowed else "refused")
    if allowed:
        assert "error" not in answer["value"]
    else:
        assert "may not" in answer["value"]["error"]
        assert store.read_text() == line
        assert not facts.archive_path().exists()


@pytest.mark.parametrize("texts", [None, "likes tea", [], [1], ["x"] * (facts.MAX_PICK + 1)])
async def test_memory_archive_refuses_a_bad_list(monkeypatch, tmp_path, texts):
    monkeypatch.setenv("PRONIS_FACTS_PATH", str(tmp_path / "memory_facts.jsonl"))
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": TOKEN}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "memory.archive", "texts": texts}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert "needs 1 to" in answer["value"]["error"]


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
async def test_only_the_cockpit_reads_the_brief(monkeypatch, token, allowed):
    """The brief is the local model reading the owner's private files and mail."""
    asked = []
    monkeypatch.setattr(brief, "read", lambda *args, **kw: asked.append(args) or {"stub": "brief"})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "brief", "part": "dawn", "force": True}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("brief.read" if allowed else "refused")
    if allowed:
        assert answer["value"] == {"stub": "brief"}
        # The model is asked as the surface principal, never with the cockpit's own secret.
        assert asked == [("surface-secret", "dawn", True)]
    else:
        assert "may not send" in answer["value"]["error"]
        assert asked == []


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
async def test_only_the_cockpit_edits_the_brief(monkeypatch, token, allowed):
    """An edited reflection lands in the owner's journal note: no coding agent may write it."""
    asked = []
    monkeypatch.setattr(brief, "edit", lambda *args, **_: asked.append(args) or {"stub": "edited"})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "brief.edit", "part": "dusk", "text": "Mine."}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("brief.read" if allowed else "refused")
    if allowed:
        assert answer["value"] == {"stub": "edited"}
        assert asked == [("dusk", "Mine.")]
    else:
        assert "may not send" in answer["value"]["error"]
        assert asked == []


@pytest.mark.parametrize(("token", "allowed", "mark"), [
    (TOKEN, True, {"connector": "imap", "account": "a@x", "uid": "5", "uidvalidity": "9"}),
    (TOKEN, True, None),
    ("surface-secret", False, None)])
async def test_the_done_button_logs_the_mail_and_marks_it_read_on_its_server(monkeypatch, token, allowed, mark):
    """Taking a mail off Important is the owner's alone; an engine mail is also marked read."""
    pressed, seen = [], []
    monkeypatch.setattr(mail_picks, "_dismissers",
                        [lambda key, how: pressed.append((key, how)) or {"dismissed": key, "marks": [mark] if mark else []}])
    monkeypatch.setattr(sources, "mark_seen", lambda config, m: seen.append(m) or {"seen": True})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "mail.dismiss", "key": "d|f|s", "how": "opened"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("mail.dismissed" if allowed else "refused")
    if allowed:
        assert pressed == [("d|f|s", "opened")]
        assert seen == ([mark] if mark else [])
        assert answer["value"] == {"dismissed": "d|f|s", **({"seen": True} if mark else {})}
    else:
        assert pressed == [] and seen == []


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
async def test_only_the_cockpit_ranks_the_mail(monkeypatch, token, allowed):
    """The ranking holds the owner's inbox: no coding agent may read it."""
    asked = []
    monkeypatch.setattr(mail_picks, "_providers", [lambda **kw: asked.append(kw) or {"keys": []}])
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "mail.rank"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("mail.ranked" if allowed else "refused")
    if allowed:
        assert answer["value"] == {"keys": []}
        # Every pick: the page caps them, at ten mails or ten senders grouped.
        assert asked == [{"shown": None}]
    else:
        assert "may not send" in answer["value"]["error"]
        assert asked == []


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
async def test_only_the_cockpit_reads_the_work_cache(monkeypatch, token, allowed):
    """The owner's commit summaries are the cockpit's alone; the page reads the job's cache."""
    asked = []

    def never(*args):
        raise AssertionError("the page must not summarise: the work-summary job does")

    monkeypatch.setattr(brief, "work", never)
    monkeypatch.setattr(brief, "chat", never)
    monkeypatch.setattr(brief, "work_cached",
                        lambda *args: asked.append(args) or {"repos": {"a": "b"}})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "work"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("work.read" if allowed else "refused")
    if allowed:
        assert answer["value"] == {"date": time.strftime("%Y-%m-%d"), "repos": {"a": "b"},
                                   "overall": ""}
        assert asked == [()]
    else:
        assert "may not send" in answer["value"]["error"]
        assert asked == []


async def test_a_slow_read_on_load_does_not_hold_up_the_asks_behind_it(monkeypatch):
    """A page asks for a dozen things on load and the socket takes them in turn.

    The research listing (a CLI spawn) and the tailnet read were awaited in
    line, so the Morning page's answers reached a reloaded page seconds late.
    """
    async def slow():
        await asyncio.sleep(1.5)
        return {"slow": True}

    monkeypatch.setattr(research, "listing", slow)
    monkeypatch.setattr(tailnet, "read", slow)
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": TOKEN}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            for kind in ("research.list", "tailnet", "shutdown"):
                await ws.send(json.dumps({"type": kind}))
            names = [json.loads(await asyncio.wait_for(ws.recv(), 5))["name"] for _ in range(3)]
    assert names[0] == "shutdown.read"
    assert sorted(names[1:]) == ["research.list", "tailnet.read"]


async def ask_over_the_socket(message, token=TOKEN):
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps(message))
            return json.loads(await asyncio.wait_for(ws.recv(), 5))


@pytest.mark.parametrize("kind", ["morning", "day", "brief", "memory.review", "work"])
@pytest.mark.parametrize(("date", "refusal"), [
    ("7/10/2026", "YYYY-MM-DD"), ("2026-02-30", "not a day"),
    ("2999-01-01", "in the future"), (20261007, "YYYY-MM-DD")])
async def test_a_bad_date_is_refused_before_anything_is_read(monkeypatch, kind, date, refusal):
    """The date is a client's word: a bad one never reaches a reader or the model."""
    def never(*args, **kwargs):
        raise AssertionError("a refused date must not read anything")

    for module, name in ((day, "read"), (brief, "read"), (brief, "past"), (brief, "work"),
                         (morning, "read"), (facts, "review"), (sources, "engine_mail")):
        monkeypatch.setattr(module, name, never)
    answer = await ask_over_the_socket({"type": kind, "part": "dusk", "date": date})
    assert refusal in answer["value"]["error"]


async def test_a_past_day_is_read_from_the_cache_and_asks_no_model(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("PRONIS_JOURNAL_DIR", str(tmp_path / "Daily Journal"))  # never the owner's notes
    brief._put("2026-10-07", "dusk", {"text": "Kept.", "at": "2026-10-07T22:00:00+00:00"})

    def never(*args, **kwargs):
        raise AssertionError("a past day must not generate")

    monkeypatch.setattr(brief, "read", never)
    monkeypatch.setattr(brief, "work", never)
    monkeypatch.setattr(brief, "chat", never)
    monkeypatch.setattr(sources, "engine_mail", never)
    answer = await ask_over_the_socket({"type": "brief", "part": "dusk", "date": "2026-10-07"})
    assert answer["value"] == {"part": "dusk", "date": "2026-10-07", "text": "Kept.",
                               "cached": True}
    answer = await ask_over_the_socket({"type": "work", "date": "2026-10-07"})
    assert answer["value"] == {"date": "2026-10-07", "repos": {}, "overall": ""}


async def test_a_past_morning_leaves_the_mail_out(monkeypatch):
    seen = []
    monkeypatch.setattr(morning, "read", lambda *args, **kwargs: seen.append(kwargs) or {"ok": 1})
    monkeypatch.setattr(sources, "engine_mail", lambda config: pytest.fail("mail has no history"))
    answer = await ask_over_the_socket({"type": "morning", "date": "2026-10-07"})
    assert answer["value"] == {"ok": 1}
    assert seen == [{"past": date(2026, 10, 7)}]


async def test_the_self_compact_setting_round_trips_over_the_socket():
    asked = await ask_over_the_socket({"type": "compact"})
    assert asked["value"] == {"on": True, "tokens": 170_000}
    answer = await ask_over_the_socket({"type": "compact.set", "on": False, "tokens": 180_000})
    assert (answer["name"], answer["value"]) == ("compact.state", {"on": False, "tokens": 180_000})
    asked = await ask_over_the_socket({"type": "compact"})
    assert asked["value"] == {"on": False, "tokens": 180_000}
    refused = await ask_over_the_socket({"type": "compact.set", "on": True, "tokens": "lots"})
    assert "whole number" in refused["value"]["error"]


async def test_the_soft_shutdown_round_trips_over_the_socket():
    asked = await ask_over_the_socket({"type": "packup"})
    assert asked["value"]["at"] is None
    answer = await ask_over_the_socket({"type": "packup.set", "at": "20:30"})
    assert (answer["name"], answer["value"]["at"]) == ("packup.state", "20:00")
    refused = await ask_over_the_socket({"type": "packup.set", "at": "late"})
    assert "HH:MM" in refused["value"]["error"]


# ---- the handler table: one place for who may send what -------------------------------


# What a handler guarded with `principal != COCKPIT` before the table: pinned by name,
# because a kind demoted to `OWNER` would otherwise just drop out of the enumeration.
GUARDED = (
    "addons.change", "addons.run", "brief", "brief.edit", "brief.model", "brief.switch", "cap", "ceiling.set", "chat.mode", "clearance", "clearance.cancel", "clearance.cost",
    "clearance.queue", "clearance.remove", "clearance.reset", "clearance.set", "clearance.estimate.cost", "clearance.estimate.start", "compact.set", "day", "dial", "fresh.set",
    "dnd.set", "focus.set",
    "companions.install", "health.act", "health.clean", "health.read", "health.set", "health.space", "health.tell", "held.answer", "held.read", "inbox", "inbox.about", "inbox.done", "inbox.draft", "inbox.open",
    "inbox.prefs", "inbox.redraft", "inbox.reopen", "jobs.add", "jobs.remove", "jobs.start", "jobs.stop",
    "journal.read", "journal.save", "library.ask", "library.reveal", "library.save", "library.share",
    "mail.connect", "mail.dismiss", "mail.rank", "mail.seen",
    "memory.archive", "memory.open", "memory.review", "model.select", "morning",
    "notification.open", "notification.seen", "packup.set", "policy.bar", "policy.rule", "privacy.set", "proposals.act",
    "proposals.list", "setup.apply", "setup.auto_update", "setup.box_key", "setup.companions",
    "shutdown.arm", "shutdown.cancel", "shutdown.schedule", "sharing.set", "sharing.device.revoke", "stack.check", "stack.down",
    "stack.refresh",
    "subscription.limit", "thinking.set", "transcript.delete",
    "tools.set", "tour.say", "tour.state", "transcript.save", "voice.set", "voice.stt", "wake.set", "work",
)


def _kinds_ruled(rule: str) -> list[str]:
    return sorted(kind for kind, h in HANDLERS.items() if h.principal == rule)


def _kinds_the_pages_send() -> list[str]:
    path = Path(__file__).parent / "support" / "message_kinds.txt"
    kinds = path.read_text().split()
    assert len(kinds) > 60 and "layout.save" in kinds and "dial" in kinds
    return kinds


async def _send_as(principal: str, kind: str, monkeypatch) -> tuple[list, list[dict]]:
    """One `kind` through `_dispatch` from `principal`, its handler replaced by a spy."""
    calls: list = []

    async def spy(_gateway, _connection, _client, message):
        calls.append(message)

    monkeypatch.setitem(HANDLERS, kind, Handler(spy, HANDLERS[kind].principal))
    sent: list[dict] = []

    class Connection:
        async def send(self, frame):
            sent.append(json.loads(frame))

    gateway = Gateway(Config(tokens={"cockpit": TOKEN, principal: "x"}), chat=chat_source([]))
    await gateway._dispatch(Connection(), _Client(principal), json.dumps({"type": kind}))
    return calls, sent


@pytest.mark.parametrize("kind", _kinds_the_pages_send())
def test_every_kind_a_page_sends_has_a_handler(kind):
    assert kind in HANDLERS, f"{kind!r} is sent by a page and handled by nothing"


@pytest.mark.parametrize("kind", GUARDED)
async def test_a_cockpit_only_kind_is_refused_to_another_token(kind, monkeypatch):
    assert HANDLERS[kind].principal == COCKPIT_ONLY, f"{kind!r} lost its cockpit-only rule"
    calls, sent = await _send_as("evals", kind, monkeypatch)
    assert calls == [], f"{kind!r} is cockpit-only and ran for the evals token"
    assert [(f["name"], f["value"]["type"]) for f in sent] == [("refused", kind)]


@pytest.mark.parametrize("kind", _kinds_ruled(ANY))
async def test_an_open_kind_is_accepted_from_another_token(kind, monkeypatch):
    calls, sent = await _send_as("evals", kind, monkeypatch)
    assert len(calls) == 1 and sent == []


def test_the_open_kinds_are_the_four_an_agent_may_send():
    assert set(_kinds_ruled(ANY)) == {"resync", "notify", "notify.done", "research.run"}


def test_no_kind_is_cockpit_only_unpinned():
    assert set(_kinds_ruled(COCKPIT_ONLY)) == set(GUARDED)


# The owner's page and his phone (`TALK`): still closed to every agent's token.
TALK_KINDS = ("approval", "chat", "chat.regenerate", "chat.stop", "talk.delete", "talk.list", "talk.new", "talk.open")


def test_the_talk_kinds_are_pinned():
    assert set(_kinds_ruled(TALK)) == set(TALK_KINDS)


@pytest.mark.parametrize("kind", TALK_KINDS)
async def test_a_talk_kind_is_refused_to_an_agent_token(kind, monkeypatch):
    calls, sent = await _send_as("evals", kind, monkeypatch)
    assert calls == [], f"{kind!r} ran for the evals token"
    assert [(f["name"], f["value"]["type"]) for f in sent] == [("refused", kind)]

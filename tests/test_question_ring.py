"""A Claude Code question rings the owner's phone: a label, never the question."""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from websockets.asyncio.client import connect

from surface import dbus_daemon
from surface.config import Config
from surface.gateway import Gateway

# The notice the permission hook sends for an AskUserQuestion (machine/policy/claude_permission_hook.py).
SUMMARY = "Claude Code is asking you"
BODY = "Which database should the invoice migration target? (+1 more)\n\nAnswer it in the claude terminal."
SECRET_WORDS = ("database", "invoice", "migration", "Which", "more")
TOKENS = {"cockpit": "c-secret", "phone": "p-secret", "claude-code": "cc-secret", "evals": "e-secret"}


@pytest.fixture
async def box(monkeypatch):
    monkeypatch.setattr(dbus_daemon, "pane_sessions", lambda: {os.getpid(): "hai-claude-9"})
    gateway = Gateway(Config(tokens=TOKENS, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        yield gateway, f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"


async def frames(ws, until_name: str, limit: int = 60) -> list[dict]:
    """Every frame up to the first CUSTOM named `until_name`."""
    seen = []
    for _ in range(limit):
        seen.append(json.loads(await asyncio.wait_for(ws.recv(), 5)))
        if seen[-1].get("name") == until_name:
            return seen
    raise AssertionError(f"never saw {until_name}, got {[f.get('name') or f['type'] for f in seen]}")


async def join(url: str, who: str):
    ws = await connect(url, additional_headers={"x-pronis-token": TOKENS[who]})
    await frames_to_snapshot(ws)
    return ws


async def frames_to_snapshot(ws) -> None:
    for _ in range(20):
        if json.loads(await asyncio.wait_for(ws.recv(), 5))["type"] == "MESSAGES_SNAPSHOT":
            return


async def send(url: str, who: str, frame: dict) -> None:
    async with connect(url, additional_headers={"x-pronis-token": TOKENS[who]}) as ws:
        await frames_to_snapshot(ws)
        await ws.send(json.dumps(frame))
        # A socket's frames are handled in order, and the sender must stay connected while its
        # notify is traced to a terminal: wait for the answer to a resync sent behind it.
        await ws.send(json.dumps({"type": "resync"}))
        await frames_to_snapshot(ws)


ASK = {"type": "notify", "summary": SUMMARY, "body": BODY, "app_name": "Claude Code",
       "urgency": 2, "ref": "question-s1"}


async def test_a_question_reaches_the_phone_as_its_id_and_a_label_only(box):
    _, url = box
    phone = await join(url, "phone")
    snapshot = (await frames(phone, "question.snapshot"))[-1]
    assert snapshot["value"] == {"questions": []}
    await send(url, "claude-code", ASK)
    opened = (await frames(phone, "question.open"))[-1]
    assert opened["type"] == "CUSTOM"
    assert opened["value"] == {"id": "question-s1", "label": "hai-claude-9 asks you a question"}
    wire = json.dumps(opened)
    for word in SECRET_WORDS:
        assert word not in wire
    await send(url, "claude-code", {"type": "notify.done", "ref": "question-s1"})
    closed = (await frames(phone, "question.closed"))[-1]
    assert closed["value"] == {"id": "question-s1"}
    await phone.close()


async def test_a_question_from_an_unnamed_terminal_is_labelled_by_the_agent(box, monkeypatch):
    monkeypatch.setattr(dbus_daemon, "pane_sessions", lambda: {})
    _, url = box
    phone = await join(url, "phone")
    await send(url, "claude-code", ASK)
    opened = (await frames(phone, "question.open"))[-1]
    assert opened["value"]["label"] == "Claude Code asks you a question"
    await phone.close()


async def test_no_other_socket_is_told_of_a_question(box):
    _, url = box
    watchers = {who: await join(url, who) for who in ("cockpit", "evals")}
    await send(url, "claude-code", ASK)
    await send(url, "claude-code", {"type": "notify.done", "ref": "question-s1"})
    await send(url, "claude-code", {"type": "notify", "summary": "marker", "body": ""})
    for who, ws in watchers.items():
        seen = []
        while not (seen and seen[-1].get("value", {}).get("summary") == "marker"):
            seen += await frames(ws, "notification")
        names = [f.get("name") for f in seen]
        assert "notification" in names  # the watcher was listening
        assert not [n for n in names if str(n).startswith("question.")], who
        await ws.close()


async def test_only_claude_code_can_ring_the_phone(box):
    _, url = box
    phone = await join(url, "phone")
    await send(url, "evals", ASK)  # another agent token naming a question- ref
    await send(url, "claude-code", {**ASK, "ref": "other-s1"})  # claude-code, not a question
    await send(url, "claude-code", ASK)
    names = [f.get("name") for f in await frames(phone, "question.open")]
    assert names.count("question.open") == 1  # only the last one rang
    await phone.close()


async def test_a_reconnecting_phone_is_handed_the_questions_still_open(box):
    _, url = box
    await send(url, "claude-code", ASK)
    await send(url, "claude-code", {**ASK, "ref": "question-s2"})
    await send(url, "claude-code", {"type": "notify.done", "ref": "question-s1"})
    phone = await join(url, "phone")
    snapshot = (await frames(phone, "question.snapshot"))[-1]
    assert snapshot["value"] == {
        "questions": [{"id": "question-s2", "label": "hai-claude-9 asks you a question"}]}
    await phone.close()


async def test_a_done_the_gateway_never_saw_the_open_of_still_closes_it(box):
    # The surface restarted mid-question: it forgot the notice, the sweep's done still comes.
    _, url = box
    phone = await join(url, "phone")
    await send(url, "claude-code", {"type": "notify.done", "ref": "question-lost"})
    closed = (await frames(phone, "question.closed"))[-1]
    assert closed["value"] == {"id": "question-lost"}
    await phone.close()


async def test_the_phone_never_gets_a_notice_text_but_the_cockpit_does(box):
    # `_announce` emits the notice with its text and no redacted twin: a phone socket got it all.
    _, url = box
    cockpit, phone = await join(url, "cockpit"), await join(url, "phone")
    await send(url, "claude-code", ASK)
    await send(url, "claude-code", {"type": "notify", "summary": "marker", "body": ""})
    seen = {}  # only notifications: `frames` returns up to each, and the phone's are blanked
    for who, ws in (("cockpit", cockpit), ("phone", phone)):
        seen[who] = []
        while sum(f.get("name") == "notification" for f in seen[who]) < 2:  # the question's notice, then the marker's
            seen[who] += await frames(ws, "notification")
    assert any(SUMMARY in json.dumps(f) for f in seen["cockpit"])
    assert any(BODY.split("\n")[0] in json.dumps(f) for f in seen["cockpit"])
    wire = json.dumps(seen["phone"])
    assert "notification" in wire  # the phone was listening
    for word in SECRET_WORDS + ("asking you", "claude terminal"):
        assert word not in wire, word
    await phone.close()
    await cockpit.close()


async def test_a_second_question_in_a_session_left_open_rings_again(box):
    # Esc'd or killed, the first was never closed; the next must still ring (the phone re-posts on a repeat).
    _, url = box
    phone = await join(url, "phone")
    await send(url, "claude-code", ASK)
    await send(url, "claude-code", ASK)
    names = [f.get("name") for f in await frames(phone, "question.open")]
    names += [f.get("name") for f in await frames(phone, "question.open")]
    assert names.count("question.open") == 2
    await phone.close()
    snapshot = (await frames(await join(url, "phone"), "question.snapshot"))[-1]
    assert [q["id"] for q in snapshot["value"]["questions"]] == ["question-s1"]  # once, not twice

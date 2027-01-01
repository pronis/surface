"""A talk that read the owner's notes: the engine is told which talk it is and that it read
them, and a pick that would carry them off the box answers on this computer instead."""

from __future__ import annotations

import json

import httpx
import pytest

from surface import coding, sources, talks
from surface.config import Config
from surface.gateway import KEPT_HOME_NOTE, Gateway
from surface.handlers import sharing
from surface.handlers.chat import _Owner, switch_talk

CONFIG = Config(tokens={"cockpit": "cockpit-token"})
ASKED = [{"role": "user", "content": "go on"}]


def end(tool: str, success: bool = True) -> dict:
    return {"event": "tool_call_end", "data": {"tool": tool, "success": success, "result": "x"}}


class Chat:
    """Stands in for `sources.chat_frames`: keeps each request, yields a scripted turn."""

    def __init__(self, frames: list[dict] | None = None):
        self.requests: list[dict] = []
        self.frames = frames or []

    async def __call__(self, request, **_):
        self.requests.append(request)
        for frame in self.frames:
            yield frame
        yield {"id": "c", "choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}


async def _engine_request(request: dict) -> httpx.Request:
    seen: list[httpx.Request] = []

    def answer(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=b"data: [DONE]\n\n")

    async for _ in sources.chat_frames(CONFIG, request, transport=httpx.MockTransport(answer)):
        pass
    return seen[-1]


@pytest.mark.parametrize("secret", [False, True])
async def test_the_engine_is_told_the_talk_and_never_sees_it_in_the_body(secret):
    sent = await _engine_request({"type": "chat", "model": "m", "messages": [],
                                  "talk": "talk-a", "talk_secret": secret})
    assert sent.headers["x-pronis-talk"] == "talk-a"
    assert sent.headers.get("x-pronis-talk-secret") == ("1" if secret else None)
    assert not {"talk", "talk_secret"} & set(json.loads(sent.content))


async def test_a_note_read_marks_the_talk_secret_and_the_mark_is_saved():
    chat = Chat([end("vault_find"), end("vault_read", success=False)])
    gateway = Gateway(CONFIG, chat=chat)
    await gateway.run_chat({"messages": ASKED})
    assert chat.requests[-1]["talk"] == gateway._talk_id
    assert chat.requests[-1]["talk_secret"] is False
    assert "secret" not in gateway._talk_meta
    chat.frames = [end("vault_read")]
    await gateway.run_chat({"messages": ASKED})
    assert gateway._talk_meta["secret"] is True
    assert talks.load(gateway._talk_id)["secret"] is True
    assert next(t for t in talks.listing()["talks"] if t["id"] == gateway._talk_id)["secret"]
    await gateway.run_chat({"messages": ASKED})
    assert chat.requests[-1]["talk_secret"] is True


TIERS = [{"name": "opus", "runner": "claude"}, {"name": "home", "model": "hai-local"},
         {"name": "gpt", "model": "openai/gpt-5"}]


#: What context lists: one model on a friend's box, one on another of the owner's own.
SHARED_ROWS = [
    {"id": "shared/friend/qwen", "pronis_shared": {"remote": "friend", "available": True}},
    {"id": "shared/hai/local", "pronis_shared": {"remote": "hai", "own": True, "available": True,
                                              "loaded": True}},
]


async def _listed(config, **_):
    return SHARED_ROWS


@pytest.mark.parametrize("pick", ["cloud:chat", "shared/friend/qwen", "shared/gone/qwen",
                                  "tier:opus", "tier:gpt", "tier:gone"])
async def test_a_pick_that_leaves_the_box_answers_here_in_a_secret_talk(monkeypatch, pick):
    monkeypatch.setattr(coding, "tiers", lambda: TIERS)
    monkeypatch.setattr(sources, "shared_models", _listed)
    chat = Chat()
    gateway = Gateway(CONFIG, chat=chat)
    gateway._pick = pick
    gateway._talk_meta = {"secret": True}
    await gateway.run_chat({"messages": ASKED})
    assert "model" not in chat.requests[-1]
    notes = [m for m in talks.load(gateway._talk_id)["messages"] if m["role"] == "note"]
    assert [m["content"] for m in notes] == [KEPT_HOME_NOTE]


@pytest.mark.parametrize("pick,secret", [("cloud:chat", False), ("tier:opus", False),
                                         ("tier:home", True), ("box/tiiny/qwen", True)])
async def test_a_pick_stays_when_the_talk_is_clean_or_the_model_is_home(monkeypatch, pick, secret):
    monkeypatch.setattr(coding, "tiers", lambda: TIERS)
    monkeypatch.setattr(sources, "shared_models", _listed)
    chat = Chat()
    gateway = Gateway(CONFIG, chat=chat)
    gateway._pick = pick
    gateway._talk_meta = {"secret": True} if secret else {}
    await gateway.run_chat({"messages": ASKED})
    assert chat.requests[-1]["model"] == pick
    assert not [m for m in talks.load(gateway._talk_id)["messages"] if m["role"] == "note"]


@pytest.mark.parametrize("pick,reach,kept", [
    ("shared/hai/local", "yours", True),  # another box of the owner's is him, as this one
    ("shared/hai/local", "friends", True),
    ("shared/friend/qwen", "yours", False),  # the default: a friend's box is off it
    ("shared/friend/qwen", "friends", True),
    ("shared/gone/qwen", "friends", False),
])
async def test_a_shared_pick_stays_only_as_far_as_sharing_lets_private_talks_go(
        monkeypatch, pick, reach, kept):
    monkeypatch.setattr(sources, "shared_models", _listed)
    sharing.change({"private_talks": reach})
    chat = Chat()
    gateway = Gateway(CONFIG, chat=chat)
    gateway._pick = pick
    gateway._talk_meta = {"secret": True}
    await gateway.run_chat({"messages": ASKED})
    assert chat.requests[-1].get("model") == (pick if kept else None)


async def test_a_shared_pick_leaves_when_context_cannot_say_whose_it_is(monkeypatch):
    async def down(config, **_):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(sources, "shared_models", down)
    sharing.change({"private_talks": "friends"})
    chat = Chat()
    gateway = Gateway(CONFIG, chat=chat)
    gateway._pick = "shared/hai/local"
    gateway._talk_meta = {"secret": True}
    await gateway.run_chat({"messages": ASKED})
    assert "model" not in chat.requests[-1]


async def test_a_broken_sharing_file_keeps_a_private_talk_here(monkeypatch):
    monkeypatch.setattr(sources, "shared_models", _listed)
    sharing.path().write_text("[")
    chat = Chat()
    gateway = Gateway(CONFIG, chat=chat)
    gateway._pick = "shared/hai/local"
    gateway._talk_meta = {"secret": True}
    await gateway.run_chat({"messages": ASKED})
    assert "model" not in chat.requests[-1]


#: What the engine offers that reads the owner's own accounts, chats or stored copies of them.
PERSONAL = [
    "vault_read", "today", "past_talks", "mail", "chat_messages", "contacts_find",
    "contacts_get_info", "gmail_search_emails", "gmail_get_thread", "gmail_list_unread",
    "gdrive_search_files", "gdrive_get_document", "gdrive_list_recent",
    "calendar_get_events_today", "calendar_search_events", "calendar_next_meeting",
    "knowledge_search", "digest_collect",
]


@pytest.mark.parametrize("tool", PERSONAL)
async def test_a_talk_that_read_personal_data_is_private_from_then_on(monkeypatch, tool):
    monkeypatch.setattr(coding, "tiers", lambda: TIERS)
    chat = Chat([end(tool)])
    gateway = Gateway(CONFIG, chat=chat)
    gateway._pick = "cloud:chat"
    await gateway.run_chat({"messages": ASKED})
    assert talks.load(gateway._talk_id)["secret"] is True
    chat.frames = []
    await gateway.run_chat({"messages": ASKED})
    assert "model" not in chat.requests[-1] and chat.requests[-1]["talk_secret"] is True


@pytest.mark.parametrize("tool", ["web_search", "research", "docs", "calculator", "vault_find",
                                  "gmail_draft", "gdrive_save", "calendar_add_event"])
async def test_a_tool_that_reads_nothing_personal_leaves_the_talk_open(tool):
    gateway = Gateway(CONFIG, chat=Chat([end(tool)]))
    await gateway.run_chat({"messages": ASKED})
    assert "secret" not in gateway._talk_meta


@pytest.mark.parametrize("tool,private", [("mail", True), ("web_search", False)])
async def test_a_talk_saved_before_its_tool_counted_is_private_once_opened(tool, private):
    talk = talks.new_id()
    talks.save(talk, [{"id": "u", "role": "user", "content": "hi"},
                      {"id": "a", "role": "assistant", "content": "ok", "tools": [
                          {"id": "t", "name": tool, "args": "{}", "result": "x"}]}])
    chat = Chat()
    gateway = Gateway(CONFIG, chat=chat)
    await switch_talk(gateway, _Owner(), {"type": "talk.open", "id": talk})
    assert bool(gateway._talk_meta.get("secret")) is private
    await gateway.run_chat({"messages": ASKED})
    assert chat.requests[-1]["talk_secret"] is private

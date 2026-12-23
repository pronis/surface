"""Talk's tools menu: the owner switches engine tools off, the choice survives a restart,
and each engine turn names the tools that are off so the engine neither offers nor runs them."""

from __future__ import annotations

import json

import httpx
import pytest

from surface import sources
from surface.config import COCKPIT, SURFACE, Config
from surface.gateway import Gateway, _Client
from surface.handlers import models as models_area

CONFIG = Config(tokens={"cockpit": "cockpit-token"})
ASKED = [{"role": "user", "content": "hi"}]


@pytest.fixture(autouse=True)
def _menu(monkeypatch):
    async def menu(_gw):
        return {"menu": True}
    monkeypatch.setattr(models_area, "model_menu", menu)


async def _engine_request(request: dict) -> httpx.Request:
    seen: list[httpx.Request] = []

    def answer(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=b"data: [DONE]\n\n")

    async for _ in sources.chat_frames(CONFIG, request, transport=httpx.MockTransport(answer)):
        pass
    return seen[-1]


async def test_switched_off_tools_are_saved_and_ride_every_turn():
    sent: list[dict] = []

    async def chat(request, **_):
        sent.append(request)
        return
        yield  # pragma: no cover - an empty async generator

    gateway = Gateway(CONFIG, chat=chat)
    await gateway.run_chat({"messages": ASKED})
    assert sent[-1]["tools_off"] == ["bluetooth"]
    assert await gateway.set_tools(_Client(COCKPIT), {"off": ["mail", "docs", "mail"]}) == {"menu": True}
    restarted = Gateway(CONFIG, chat=chat)
    assert restarted.tools_off() == ["docs", "mail"]
    await restarted.run_chat({"messages": ASKED})
    assert sent[-1]["tools_off"] == ["docs", "mail"]
    await restarted.set_tools(_Client(COCKPIT), {"off": []})
    assert Gateway(CONFIG, chat=chat).tools_off() == []


async def test_only_the_cockpit_switches_tools_and_only_with_names():
    gateway = Gateway(CONFIG)
    with pytest.raises(PermissionError):
        await gateway.set_tools(_Client(SURFACE), {"off": ["mail"]})
    for bad in ("mail", [1], ["a,b"], ["x" * 65], None):
        with pytest.raises(ValueError):
            await gateway.set_tools(_Client(COCKPIT), {"off": bad})
    assert gateway.tools_off() == ["bluetooth"]


async def test_bluetooth_starts_off_until_the_owner_saves_a_choice():
    # A box that never saved a tools choice: Bluetooth control is opt-in.
    assert Gateway(CONFIG).tools_off() == ["bluetooth"]
    await Gateway(CONFIG).set_tools(_Client(COCKPIT), {"off": []})
    # Saved "all on" is the owner's choice and is kept, not read as "never chose".
    assert Gateway(CONFIG).tools_off() == []


@pytest.mark.parametrize("off,header", [(["docs", "mail"], "docs,mail"), ([], None)])
async def test_the_engine_is_told_in_a_header_never_in_the_body(off, header):
    sent = await _engine_request({"type": "chat", "model": "m", "messages": [], "tools_off": off})
    assert sent.headers.get("x-pronis-tools-off") == header
    assert "tools_off" not in json.loads(sent.content)


async def test_the_menu_lists_the_tools_the_engine_offers():
    def answer(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1/info"
        return httpx.Response(200, json={"model": "m", "tools": [
            {"name": "mail", "about": "The owner's mail."},
            {"name": "calendar_add_event", "about": "Add an event.", "group": "Google/Calendar"},
            {"name": "", "about": "x"}, "junk"]})

    tools = await sources.engine_tools(CONFIG, transport=httpx.MockTransport(answer))
    assert tools == [{"name": "mail", "about": "The owner's mail.", "group": "other"},
                     {"name": "calendar_add_event", "about": "Add an event.", "group": "Google/Calendar"}]

    def down(_req):
        raise httpx.ConnectError("refused")

    assert await sources.engine_tools(CONFIG, transport=httpx.MockTransport(down)) is None


@pytest.mark.parametrize("text", ["{not json", "[]", '{"tools_off": null}', '{"tools_off": ["mail"]}'])
def test_a_tools_choice_that_cannot_be_read_keeps_bluetooth_off(text):
    # Unreadable must not read as "all on": that would hand the model Bluetooth unasked.
    from surface import choices
    choices.state_file("header").parent.mkdir(parents=True, exist_ok=True)
    choices.state_file("header").write_text(text)
    assert Gateway(CONFIG).tools_off() == ["bluetooth"]

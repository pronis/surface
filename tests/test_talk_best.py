"""Talk's "best" pick (pronis D.200, plan chunk 5): each turn asks context's `/v1/route`
once which model takes it, sends the turn there, keeps the talk on that model while it can,
and says why under the answer. Every Talk turn (the cockpit, the phone, a spoken one) goes
through `run_chat`, so these drive it."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from surface import best, choices, sources, talks
from surface.config import Config
from surface.gateway import Gateway
from surface.state import SurfaceState

CONFIG = Config(tokens={"cockpit": "cockpit-token", "surface": "surface-token"})
ASKED = [{"role": "user", "content": "what did we say about the heating?"}]
ROUTES = {"configured": True, "routes": [{"purpose": "cheap", "model": "deepseek/v4-flash"}]}


class Chat:
    """Stands in for `sources.chat_frames`: keeps each request, answers "ok"."""

    def __init__(self):
        self.requests: list[dict] = []

    async def __call__(self, request, **_):
        self.requests.append(request)
        yield {"id": "c", "choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}


class Router:
    """Stands in for context's `/v1/route`: keeps each body, answers what it is told."""

    def __init__(self, *answers):
        self.bodies: list[dict] = []
        self.answers = list(answers)

    async def __call__(self, config, body, **_):
        self.bodies.append(body)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def routed(model, kind="human", weight="light", cloud=False, reason=None):
    return {"model": model, "kind": kind, "weight": weight, "cloud": cloud,
            "reason": reason or f"{kind} · {weight}: {model}", "sorted_by": "rules"}


@pytest.fixture
def talk(monkeypatch):
    async def cloud(config, **_):
        return ROUTES

    monkeypatch.setattr(sources, "cloud_options", cloud)

    def make(*answers, mode=choices.AGENT):
        router = Router(*answers)
        monkeypatch.setattr(sources, "route_turn", router)
        chat = Chat()
        gateway = Gateway(CONFIG, chat=chat)
        gateway._pick, gateway._mode = choices.BEST, mode
        return gateway, chat, router

    return make


def reply_routing(gateway) -> dict:
    return [m for m in talks.load(gateway._talk_id)["messages"] if m["role"] == "assistant"][-1][
        "routed"]


# ---- the picker -------------------------------------------------------------------------------


def test_the_header_offers_best_first_among_the_models_and_it_chats_both_ways():
    local = [{"id": "/m/qwen.gguf", "name": "qwen.gguf", "active": True}]
    listed = choices.model_options("header", local=local, cloud={}, tiers=[])
    models = [o for o in listed if o["group"] != "power"]
    assert models[0]["id"] == choices.BEST and models[0]["group"] == "best"
    assert models[0]["modes"] == [choices.AGENT, choices.COMPLETION]
    assert choices.chat_modes(choices.BEST) == (choices.AGENT, choices.COMPLETION)


async def test_picking_best_keeps_it_as_the_header_pick(monkeypatch):
    from surface.gateway import _Client
    from surface.handlers import models as models_area

    async def menu(gw):
        return {}

    monkeypatch.setattr(models_area, "model_menu", menu)
    gateway = Gateway(CONFIG, chat=Chat())
    await gateway.select_model(_Client("cockpit"), {"model": choices.BEST})
    assert gateway._pick == choices.BEST == choices.read_pick("header")


# ---- one turn ---------------------------------------------------------------------------------


async def test_a_turn_asks_the_router_once_and_goes_to_the_model_it_names(talk):
    gateway, chat, router = talk(routed("box/tiiny/qwen3.6-35b", reason="human · light: on tiiny"))
    await gateway.run_chat({"messages": ASKED})
    assert router.bodies == [{"text": ASKED[0]["content"], "image": False}]
    assert chat.requests[-1]["model"] == "box/tiiny/qwen3.6-35b"
    assert reply_routing(gateway) == {"model": "qwen3.6-35b", "text": "human · light: on tiiny"}


async def test_the_card_answers_as_the_loaded_model_in_either_mode(talk):
    gateway, chat, _ = talk(routed("own-local"))
    await gateway.run_chat({"messages": ASKED})
    assert "model" not in chat.requests[-1]
    gateway, chat, _ = talk(routed("own-local"), mode=choices.COMPLETION)
    await gateway.run_chat({"messages": ASKED})
    assert chat.requests[-1]["model"] == choices.LOCAL


async def test_a_picture_and_its_words_are_sorted_together(talk):
    gateway, _, router = talk(routed("own-local"))
    parts = [{"type": "text", "text": "what is this"},
             {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]
    await gateway.run_chat({"messages": [{"role": "user", "content": parts}]})
    assert router.bodies[-1] == {"text": "what is this", "image": True}


async def test_a_talk_that_read_notes_asks_for_a_local_model(talk):
    gateway, chat, router = talk(routed(None, reason="memory · light: kept local"))
    gateway._talk_meta = {"secret": True}
    await gateway.run_chat({"messages": ASKED})
    assert router.bodies[-1]["local_only"] == best.NOTES_READ
    assert "model" not in chat.requests[-1]
    assert reply_routing(gateway)["text"].startswith("memory · light: kept local")


async def test_a_cloud_answer_leaves_by_the_route_that_serves_its_model(talk):
    gateway, chat, _ = talk(routed("deepseek/v4-flash", kind="code", cloud=True))
    await gateway.run_chat({"messages": ASKED})
    assert chat.requests[-1]["model"] == "cloud:cheap"


async def test_a_cloud_model_no_route_serves_answers_on_the_loaded_model(talk):
    gateway, chat, _ = talk(routed("other/model", kind="code", cloud=True,
                                   reason="code · heavy: other/model in the cloud"))
    await gateway.run_chat({"messages": ASKED})
    assert "model" not in chat.requests[-1]
    said = reply_routing(gateway)
    assert "no cloud route here takes it" in said["text"] and "in the cloud" not in said["text"]


@pytest.mark.parametrize("answer, said", [
    (None, best.OLD_CONTEXT),  # a context from before best: 404
    (httpx.ConnectError("refused"), "could not ask context"),
    (httpx.ReadTimeout("slow"), "could not ask context"),
    ({"model": 3}, "the loaded model answers"),
])
async def test_a_router_that_cannot_answer_leaves_the_turn_on_the_loaded_model(talk, answer, said):
    gateway, chat, _ = talk(answer)
    await gateway.run_chat({"messages": ASKED})
    assert "model" not in chat.requests[-1]
    assert said in reply_routing(gateway)["text"]


# ---- the talk keeps its model -----------------------------------------------------------------


async def test_the_next_turn_names_the_last_answer_and_a_new_talk_starts_clean(talk):
    first = routed("box/tiiny/qwen3.6-35b", kind="human", weight="heavy")
    gateway, _, router = talk(first, routed("box/tiiny/qwen3.6-35b"))
    await gateway.run_chat({"messages": ASKED})
    await gateway.run_chat({"messages": ASKED})
    assert "last" not in router.bodies[0]
    assert router.bodies[1]["last"] == {"model": "box/tiiny/qwen3.6-35b", "kind": "human",
                                        "weight": "heavy"}
    gateway._talk_id = talks.new_id()
    await gateway.run_chat({"messages": ASKED})
    assert "last" not in router.bodies[2]


async def test_a_cloud_or_failed_answer_is_never_kept(talk):
    gateway, _, router = talk(routed("deepseek/v4-flash", cloud=True), httpx.ConnectError("x"),
                              routed("own-local"))
    for _ in range(3):
        await gateway.run_chat({"messages": ASKED})
    assert ["last" in body for body in router.bodies] == [False, False, False]


async def test_a_regenerated_answer_does_not_keep_the_discarded_answers_model(talk):
    from types import SimpleNamespace

    from surface.handlers.chat import on_chat_regenerate

    first = routed("box/tiiny/qwen3.6-35b", kind="human", weight="heavy")
    gateway, _, router = talk(first, routed("own-local"))
    await gateway.run_chat({"messages": ASKED})

    class Socket:
        async def send(self, _):
            return None

    client = SimpleNamespace(turn=None)
    await on_chat_regenerate(gateway, Socket(), client, {"messages": ASKED})
    await client.turn
    assert len(router.bodies) == 2 and "last" not in router.bodies[1]


async def test_stop_while_best_is_routing_closes_and_saves_the_talk(talk, monkeypatch):
    gateway, chat, _ = talk(routed("own-local"))
    closed = []

    async def hang(*_a, **_k):
        await asyncio.Event().wait()

    async def close():
        closed.append(True)

    monkeypatch.setattr(best, "resolve", hang)
    monkeypatch.setattr(gateway, "_close_stopped", close)
    turn = asyncio.create_task(gateway.run_chat({"messages": ASKED}))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    turn.cancel()
    await turn  # a stopped turn ends quietly, as it does once the reply streams
    assert closed == [True] and not chat.requests
    assert [m["content"] for m in talks.load(gateway._talk_id)["messages"]] == [ASKED[0]["content"]]


# ---- the wire ---------------------------------------------------------------------------------


async def test_route_turn_posts_as_surface_and_reads_a_missing_route_as_none():
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path != "/v1/route":
            return httpx.Response(404)
        return httpx.Response(200, json=routed("own-local"))

    body = {"text": "hi", "image": False}
    got = await sources.route_turn(CONFIG, body, transport=httpx.MockTransport(answer))
    assert got["model"] == "own-local"
    assert seen[0].headers["authorization"] == "Bearer surface-token"
    assert json.loads(seen[0].content) == body
    assert "x-pronis-kind" not in seen[0].headers  # `code` would queue the owner's turn as a job

    def gone(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "not found"})

    assert await sources.route_turn(CONFIG, body, transport=httpx.MockTransport(gone)) is None


def test_the_reason_is_kept_on_the_answer_it_explains():
    state = SurfaceState()
    from surface.agui import EventType as AG
    from surface.agui import event

    state.apply(event(AG.TEXT_MESSAGE_START, "t", messageId="a1", role="assistant"))
    state.apply(event(AG.TEXT_MESSAGE_END, "t", messageId="a1"))
    state.apply(event(AG.CUSTOM, "t", name="talk.routed",
                      value={"model": "qwen", "text": "human · light: qwen"}))
    assert state.messages[-1]["routed"] == {"model": "qwen", "text": "human · light: qwen"}


# ---- the Talk limit (pronis D.207) ------------------------------------------------------------


@pytest.mark.parametrize("value, asks_local", [
    ("none", False), ("local", True), ("cloud", False), ("subscription", True),
])
async def test_under_the_talk_limit_best_asks_for_the_owners_own_computers(
    talk, talk_ceiling_file, value, asks_local
):
    """`route` then picks the best box he owns, rather than a cloud model dropped afterwards."""
    talk_ceiling_file.write_text(json.dumps({"ceiling": value}))
    gateway, _, router = talk(routed("own-local"))
    await gateway.run_chat({"messages": ASKED})
    assert router.bodies[-1].get("local_only") == (best.LIMITED if asks_local else None)


async def test_a_cloud_answer_the_limit_rules_out_is_credited_to_the_loaded_model(
    talk, talk_ceiling_file
):
    """A context that still names a cloud model (one from before the limit): the loaded model
    answers, and the line under the answer says so rather than naming the cloud model."""
    talk_ceiling_file.write_text(json.dumps({"ceiling": "local"}))
    gateway, chat, router = talk(routed("deepseek/v4-flash", kind="code", cloud=True))
    await gateway.run_chat({"messages": ASKED})
    await gateway.run_chat({"messages": ASKED})
    assert "model" not in chat.requests[-1]
    said = reply_routing(gateway)
    assert said["model"] == best.LOADED and "outside the Talk limit" in said["text"]
    assert "last" not in router.bodies[1]

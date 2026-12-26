"""One token per caller: the socket names the principal, and this sidecar calls out as one."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from surface import sources
from surface.config import GATEWAY, SURFACE, Config, ConfigError, read_tokens, token_for
from surface.gateway import GATEWAY_OR_COCKPIT, HANDLERS, Gateway
from tests.fakes import AGENT_SPEND_BODY, RUN_SPEND_BODY, chat_source
from tests.test_sources import TOKEN, FakeContext, dream_toml

SURFACE_TOKEN = "surface-only-secret"


def store(tmp_path: Path, **principals: str) -> Path:
    token_dir = tmp_path / "tokens"
    token_dir.mkdir()
    for name, secret in principals.items():
        path = token_dir / name
        path.write_text(secret, encoding="utf-8")
        path.chmod(0o600)
    return token_dir


# ---- the store ------------------------------------------------------------------------


def test_one_file_per_principal_becomes_one_entry_per_principal(tmp_path):
    token_dir = store(tmp_path, gateway="g\n", surface="s")

    assert read_tokens(token_dir, tmp_path / "absent") == {"gateway": "g", "surface": "s"}


def test_an_already_installed_box_keeps_working_off_the_shared_file(tmp_path):
    legacy = tmp_path / "token"
    legacy.write_text("shared\n", encoding="utf-8")

    tokens = read_tokens(tmp_path / "tokens", legacy)

    assert tokens == {GATEWAY: "shared"}
    assert token_for(tokens, SURFACE) == "shared"


def test_after_migration_an_unminted_principal_is_an_error(tmp_path):
    tokens = read_tokens(store(tmp_path, gateway="g", surface="s"), tmp_path / "absent")

    assert token_for(tokens, SURFACE) == "s"
    with pytest.raises(ConfigError):
        token_for(tokens, "scheduler")


def test_no_store_at_all_is_still_fatal(tmp_path):
    with pytest.raises(ConfigError):
        read_tokens(tmp_path / "tokens", tmp_path / "token")


# ---- the socket -----------------------------------------------------------------------


@pytest.fixture
async def peers():
    """The gateway's token and the surface's own, both accepted on the socket."""
    gateway = Gateway(
        Config(tokens={GATEWAY: TOKEN, SURFACE: SURFACE_TOKEN}, host="127.0.0.1", port=0),
        chat=chat_source([]),
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield gateway, f"ws://127.0.0.1:{port}"


class FakeConnection:
    """Just enough of a ServerConnection for the header path of `Gateway.principal`."""

    def __init__(self, headers: dict) -> None:
        self.request = type("R", (), {"headers": headers, "path": "/"})()


async def test_the_socket_resolves_the_callers_name(peers):
    gateway, _ = peers

    assert await gateway.principal(FakeConnection({"x-pronis-token": TOKEN})) == GATEWAY
    assert await gateway.principal(FakeConnection({"x-pronis-token": SURFACE_TOKEN})) == SURFACE
    assert await gateway.principal(FakeConnection({"authorization": "Bearer nope"})) is None


async def test_every_known_principal_is_admitted(peers):
    _, url = peers

    for secret in (TOKEN, SURFACE_TOKEN):
        async with connect(url, additional_headers={"x-pronis-token": secret}) as ws:
            assert json.loads(await asyncio.wait_for(ws.recv(), 5))["type"]


async def test_an_unknown_token_is_still_refused(peers):
    _, url = peers

    with pytest.raises(ConnectionClosed):
        async with connect(url, additional_headers={"x-pronis-token": "not-a-token"}) as ws:
            await asyncio.wait_for(ws.recv(), 5)


# ---- this sidecar as a caller ---------------------------------------------------------


async def test_the_budget_poll_presents_the_surfaces_own_token(tmp_path):
    fake = FakeContext()
    config = Config(
        tokens={GATEWAY: TOKEN, SURFACE: SURFACE_TOKEN},
        budget_poll_s=0,
        dream_toml=dream_toml(tmp_path / "dream.toml", "assistant"),
    )
    # Stubbed: the real reader walks the owner's own ~/.claude, which is both
    # slow and none of this test's business.
    gen = sources.poll_budget(
        config,
        transport=fake.transport,
        agent_spend=lambda: AGENT_SPEND_BODY,
        run_spend=lambda: RUN_SPEND_BODY,
    )
    try:
        await asyncio.wait_for(gen.__anext__(), 1)
    finally:
        await gen.aclose()

    # Never the gateway's: a leaked surface token cannot drive context's cloud lane.
    assert set(fake.bearers) == {f"Bearer {SURFACE_TOKEN}"}


# ---- what a principal may send ----------------------------------------------------------


def dispatched_kinds() -> set[str]:
    """Every `type` `_dispatch` acts on: the handler table's keys."""
    from surface import gateway as gw

    return set(gw.HANDLERS)


def test_the_open_kinds_are_all_dispatched():
    from surface.gateway import ANY_PRINCIPAL

    kinds = dispatched_kinds()
    assert len(kinds) > 60 and "approval" in kinds and "layout.save" in kinds
    assert ANY_PRINCIPAL < kinds


@pytest.mark.parametrize("who", ["omp", SURFACE, GATEWAY])
async def test_an_agent_token_sends_nothing_but_the_open_kinds(who):
    from surface.gateway import ANY_PRINCIPAL

    answered = []

    async def approvals(*args, **kwargs):
        answered.append(args)
        return {}

    secret = f"{who}-secret"
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN, who: secret}, host="127.0.0.1", port=0),
        chat=chat_source([]), approvals=approvals,
    )
    # The engine's own token may start a tab (`terminal.spawn`): every other kind is closed to it.
    open_to_it = {k for k, h in HANDLERS.items() if h.principal == GATEWAY_OR_COCKPIT and who == GATEWAY}
    closed = sorted(dispatched_kinds() - ANY_PRINCIPAL - open_to_it)
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": secret}) as ws:
            for kind in closed:
                await ws.send(json.dumps({"type": kind, "id": "a1", "decision": "approve",
                                          "always": True}))
            refused = []
            while len(refused) < len(closed):
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get("name") == "refused":
                    refused.append(frame["value"]["type"])

    assert refused == closed
    assert answered == []


@pytest.mark.parametrize("who", ["omp", SURFACE])
async def test_terminals_are_the_cockpits_alone(who):
    secret = f"{who}-secret"
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, who: secret}, host="127.0.0.1", port=0),
                      chat=chat_source([]))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        with pytest.raises(ConnectionClosed) as closed:
            async with connect(f"ws://127.0.0.1:{port}/terminal",
                               additional_headers={"x-pronis-token": secret}) as ws:
                await asyncio.wait_for(ws.recv(), 5)
    assert closed.value.rcvd.code == 1008


async def test_a_box_on_the_shared_token_alone_keeps_its_cockpit():
    """Before install.sh mints the store, the page, the agents and the engine all hold the
    one shared secret, read as `gateway`: there is no one to tell apart, and refusing it
    would hide the setup card and the installer tab that are the way out."""
    gateway = Gateway(Config(tokens={GATEWAY: TOKEN}, host="127.0.0.1", port=0),
                      chat=chat_source([]))
    assert gateway.owner(GATEWAY)
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": TOKEN}) as ws:
            await ws.send(json.dumps({"type": "policy"}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                assert frame.get("name") != "refused"
                if frame.get("name") == "policy.read":
                    break
    migrated = Gateway(Config(tokens={GATEWAY: TOKEN, "cockpit": "c"}, host="127.0.0.1", port=0),
                       chat=chat_source([]))
    assert not migrated.owner(GATEWAY) and migrated.owner("cockpit")


async def test_the_phone_asks_in_talk_and_sends_nothing_else(monkeypatch):
    """The owner's phone app, through the door's `/talk`: the Talk thread, the list of
    talks and a one-off approval answer, never a standing rule, a terminal, a setting or the
    owner's mail."""
    monkeypatch.delenv("PRONIS_TALKS_DIR", raising=False)  # the state folder is tmp (conftest)
    from surface.config import PHONE
    from surface.gateway import ANY_PRINCIPAL, TALK

    talk = {k for k, h in HANDLERS.items() if h.principal == TALK}
    assert talk == {"approval", "chat", "chat.regenerate", "chat.stop", "talk.delete", "talk.list", "talk.new",
                    "talk.open"}
    closed = sorted(dispatched_kinds() - ANY_PRINCIPAL - talk)
    assert {"held.answer", "held.read"} <= set(closed) and "policy" in closed

    answered = []

    async def approvals(*args, **kwargs):
        answered.append((args, kwargs))
        return {}

    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN, PHONE: "phone-secret"}, host="127.0.0.1", port=0),
        chat=chat_source([]), approvals=approvals,
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": "phone-secret"}) as ws:
            for kind in closed:
                await ws.send(json.dumps({"type": kind, "id": "a1", "decision": "approve",
                                          "always": True}))
            await ws.send(json.dumps({"type": "approval", "id": "a2", "decision": "approve",
                                      "always": True}))
            await ws.send(json.dumps({"type": "talk.list"}))
            refused, listed = [], None
            while len(refused) < len(closed) or listed is None:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get("name") == "refused":
                    refused.append(frame["value"]["type"])
                elif frame.get("name") == "talk.list":
                    listed = frame["value"]
        with pytest.raises(ConnectionClosed):
            async with connect(f"ws://127.0.0.1:{port}/terminal",
                               additional_headers={"x-pronis-token": "phone-secret"}) as ws:
                await asyncio.wait_for(ws.recv(), 5)

    assert refused == closed
    assert answered == [(("a2", "approve"), {"always": False, "message": ""})]
    assert "current" in listed and "talks" in listed


@pytest.mark.parametrize(("tokens", "reaches"), [
    ({GATEWAY: TOKEN}, True),  # the single shared secret: `gateway` counts as the owner (D.213)
    ({"cockpit": TOKEN, GATEWAY: "gateway-secret"}, False),  # separate tokens: an agent is no owner
])
async def test_an_addons_talk_kind_reaches_the_gateway_only_on_the_shared_secret(monkeypatch, tokens, reaches):
    """D.213 documents that on a box still on one shared secret an agent token can send a kind an
    addon marked TALK (`prospects.answer`), as it can every owner kind: this pins that, so a
    change to `Gateway.owner` cannot move it silently."""
    from surface.gateway import TALK
    from surface.handlers import Handler

    got = []

    async def answer(gw, connection, client, message):
        got.append((client.principal, message["id"]))

    monkeypatch.setitem(HANDLERS, "prospects.answer", Handler(answer, TALK))
    secret = tokens[GATEWAY]
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0), chat=chat_source([]))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": secret}) as ws:
            await ws.send(json.dumps({"type": "prospects.answer", "id": "e1", "status": "accepted"}))
            await ws.send(json.dumps({"type": "talk.list"}))
            refused = None
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get("name") == "refused":
                    refused = frame["value"]["type"]
                    break
                if frame.get("name") == "talk.list":
                    break
    assert (got == [(GATEWAY, "e1")]) is reaches
    assert (refused is None) is reaches

"""One token per caller: the socket names the principal, and this sidecar calls out as one."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from hai_surface import sources
from hai_surface.config import GATEWAY, SURFACE, Config, ConfigError, read_tokens, token_for
from hai_surface.gateway import Gateway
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

    assert await gateway.principal(FakeConnection({"x-hai-token": TOKEN})) == GATEWAY
    assert await gateway.principal(FakeConnection({"x-hai-token": SURFACE_TOKEN})) == SURFACE
    assert await gateway.principal(FakeConnection({"authorization": "Bearer nope"})) is None


async def test_every_known_principal_is_admitted(peers):
    _, url = peers

    for secret in (TOKEN, SURFACE_TOKEN):
        async with connect(url, additional_headers={"x-hai-token": secret}) as ws:
            assert json.loads(await asyncio.wait_for(ws.recv(), 5))["type"]


async def test_an_unknown_token_is_still_refused(peers):
    _, url = peers

    with pytest.raises(ConnectionClosed):
        async with connect(url, additional_headers={"x-hai-token": "not-a-token"}) as ws:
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

    # Never the gateway's: a leaked surface token cannot drive hai-context's cloud lane.
    assert set(fake.bearers) == {f"Bearer {SURFACE_TOKEN}"}


# ---- what a principal may send ----------------------------------------------------------


def dispatched_kinds() -> set[str]:
    """Every `type` `_on_client_message` acts on, read out of its own source."""
    import ast
    import inspect
    import textwrap

    from hai_surface import gateway as gw
    from hai_surface import prospects_panel

    tree = ast.parse(textwrap.dedent(inspect.getsource(gw.Gateway._on_client_message)))
    kinds: set[str] = set(gw.INBOX_ACTIONS) | set(prospects_panel.WRITES)
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and getattr(node.left, "id", None) == "kind":
            for right in node.comparators:
                for const in ast.walk(right):
                    if isinstance(const, ast.Constant) and isinstance(const.value, str):
                        kinds.add(const.value)
    return kinds


def test_the_open_kinds_are_all_dispatched():
    from hai_surface.gateway import ANY_PRINCIPAL

    kinds = dispatched_kinds()
    assert len(kinds) > 60 and "approval" in kinds and "layout.save" in kinds
    assert ANY_PRINCIPAL < kinds


@pytest.mark.parametrize("who", ["omp", SURFACE, GATEWAY])
async def test_an_agent_token_sends_nothing_but_the_open_kinds(who):
    from hai_surface.gateway import ANY_PRINCIPAL

    answered = []

    async def approvals(*args, **kwargs):
        answered.append(args)
        return {}

    secret = f"{who}-secret"
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN, who: secret}, host="127.0.0.1", port=0),
        chat=chat_source([]), approvals=approvals,
    )
    closed = sorted(dispatched_kinds() - ANY_PRINCIPAL)
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-hai-token": secret}) as ws:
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
                               additional_headers={"x-hai-token": secret}) as ws:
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
                           additional_headers={"x-hai-token": TOKEN}) as ws:
            await ws.send(json.dumps({"type": "policy"}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                assert frame.get("name") != "refused"
                if frame.get("name") == "policy.read":
                    break
    migrated = Gateway(Config(tokens={GATEWAY: TOKEN, "cockpit": "c"}, host="127.0.0.1", port=0),
                       chat=chat_source([]))
    assert not migrated.owner(GATEWAY) and migrated.owner("cockpit")

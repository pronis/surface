"""The cockpit's gate panel: what omp-hai is judged against, and who may change it."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from websockets.asyncio.client import connect

from hai_surface import sources
from hai_surface.agui import EventType as AG
from hai_surface.config import COCKPIT, GATEWAY, SURFACE, Config
from hai_surface.gateway import Gateway, _Client
from tests.test_gateway import read_until

SURFACE_TOKEN = "surface-secret"
COCKPIT_TOKEN = "cockpit-secret"
POLICY = {"context": "autonomous", "bars": {"autonomous": "write"}, "rules": []}


def recorder(status: int = 200, body: dict | None = None):
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=POLICY if body is None else body)

    return seen, httpx.MockTransport(handle)


def config() -> Config:
    return Config(
        tokens={GATEWAY: "g", SURFACE: SURFACE_TOKEN, COCKPIT: COCKPIT_TOKEN},
        openjarvis_key=SURFACE_TOKEN,
        host="127.0.0.1",
        port=0,
    )


async def test_the_policy_is_read_with_the_surface_key():
    seen, transport = recorder()

    assert await sources.read_policy(config(), transport=transport) == POLICY
    assert seen[0].url.path == "/v1/policy"
    assert seen[0].headers["authorization"] == f"Bearer {SURFACE_TOKEN}"


async def test_a_policy_write_goes_out_as_the_cockpit_never_the_surface():
    seen, transport = recorder()
    body = {"tool": "bash", "class": "network", "decision": "allow"}

    await sources.write_policy(config(), "rules", body, transport=transport)

    assert seen[0].url.path == "/v1/policy/rules"
    assert seen[0].headers["authorization"] == f"Bearer {COCKPIT_TOKEN}"
    assert json.loads(seen[0].content) == body


async def test_the_engines_refusal_reaches_the_panel_in_its_own_words():
    _, transport = recorder(409, {"detail": "config.toml sets no autonomous"})

    with pytest.raises(RuntimeError, match="409: config.toml sets no autonomous"):
        await sources.write_policy(config(), "bar", {"bar": "network"}, transport=transport)


async def test_an_unknown_policy_write_is_refused_before_any_request():
    with pytest.raises(ValueError):
        await sources.write_policy(config(), "bars", {})


@pytest.fixture
async def gate(monkeypatch):
    writes: list[tuple[str, dict]] = []

    async def read_policy(_config):
        return POLICY

    async def write_policy(_config, what, body):
        writes.append((what, body))
        return {}

    monkeypatch.setattr(sources, "read_policy", read_policy)
    monkeypatch.setattr(sources, "write_policy", write_policy)
    gateway = Gateway(config())
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"ws://127.0.0.1:{port}", writes


async def ask(url: str, token: str, message: dict) -> dict:
    async with connect(url, additional_headers={"x-hai-token": token}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps(message))
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if frame.get("name") == "policy.read":
                return frame["value"]


async def test_any_principal_may_read_the_policy(gate):
    url, _ = gate

    assert await ask(url, SURFACE_TOKEN, {"type": "policy"}) == POLICY


async def test_the_cockpit_changes_a_rule_and_the_bar_and_gets_the_new_policy(gate):
    url, writes = gate

    rule = {"type": "policy.rule", "tool": "bash", "class": "network", "decision": "deny"}
    assert await ask(url, COCKPIT_TOKEN, rule) == POLICY
    bar = {"type": "policy.bar", "context": "autonomous", "bar": "read"}
    assert await ask(url, COCKPIT_TOKEN, bar) == POLICY

    assert writes == [
        ("rules", {"tool": "bash", "class": "network", "decision": "deny"}),
        ("bar", {"context": "autonomous", "bar": "read"}),
    ]


async def test_the_agents_own_token_cannot_borrow_the_cockpits_write(gate):
    """omp-hai's child holds the surface token and can open this socket too."""
    url, writes = gate

    for message in ({"type": "policy.rule", "tool": "bash", "decision": "allow"},
                    {"type": "policy.bar", "bar": "destructive"}):
        answer = await ask(url, SURFACE_TOKEN, message)
        assert "may not change the agent policy" in answer["error"]
    assert writes == []


async def test_only_the_cockpit_may_clear_or_click_a_notice(monkeypatch):
    clicked = []

    async def invoke(nid):
        clicked.append(nid)
        return True

    monkeypatch.setattr("hai_surface.dbus_daemon.invoke_default", invoke)
    gateway = Gateway(config())
    seen = lambda: [e["value"] for e in gateway.state.feed  # noqa: E731
                    if e.get("name") == "notification.seen"]

    agent = _Client(SURFACE)
    await gateway.notice_seen(agent, {"type": "notification.open", "id": 4, "key": 1.5})
    await gateway.notice_seen(agent, {"type": "notification.seen"})
    assert clicked == [] and seen() == []

    owner = _Client(COCKPIT)
    await gateway.notice_seen(owner, {"type": "notification.open", "id": 4, "key": 1.5})
    await gateway.notice_seen(owner, {"type": "notification.open", "id": True, "key": 2.5})
    await gateway.notice_seen(owner, {"type": "notification.seen"})
    assert clicked == [4]
    assert [v.get("key") for v in seen()] == [1.5, 2.5, None]
    assert seen()[-1]["before"] > 0
    # "Mark all read": every key at once, nothing that is not a timestamp, no app clicked.
    await gateway.notice_seen(owner, {"type": "notification.open", "keys": [1.5, True, "x", 3]})
    assert clicked == [4] and seen()[-1] == {"keys": [1.5, 3]}
    # An Activity row's double-click clicks its app only when the row is from this run:
    # the daemon's ids restart at 1, so an older row's id belongs to another notice.
    now = gateway.translator.session_id
    for thread in ("session-old", None):
        await gateway.notice_seen(owner, {"type": "notification.open", "id": 5, "key": 4.5,
                                          "thread": thread})
    await gateway.notice_seen(owner, {"type": "notification.open", "id": 6, "key": 5.5,
                                      "thread": now})
    assert clicked == [4, 6] and seen()[-1] == {"key": 5.5}

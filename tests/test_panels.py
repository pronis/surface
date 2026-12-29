"""`@panel` (`surface.panels`): a panel's reply side as one decorated function.

Journey: an addon's handler module uses `@panel`, the gateway loads it through
`addon_seam.load_handlers`, and a cockpit request is answered privately with the
request's id; a coding agent's token is refused at dispatch.
"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from surface import addon_seam, gateway, panels  # noqa: F401  (gateway registers core's kinds)
from surface.handlers import COCKPIT_ONLY, HANDLERS
from tests.support.addon_kit import add_addon, enable, make_box

UPTIME = '''from surface.panels import panel

@panel("zz-uptime")
def uptime(action, message):
    if action == "boom":
        raise RuntimeError("disk gone")
    if action == "list":
        return ["not", "a", "dict"]
    return {"tree": {"component": "text", "props": {"text": "up " + str(message.get("n", 0))}}}
'''
# Registers a panel, then collides with a core kind: the module is refused whole.
COLLIDES = UPTIME.replace("zz-uptime", "zz-gone") + '''
from surface.handlers import OWNER, handles

@handles("layout", principal=OWNER)
async def second(gw, connection, client, message):
    pass
'''


@pytest.fixture
def box(tmp_path, monkeypatch):
    before, path, answers = dict(HANDLERS), list(sys.path), panels.snapshot()
    modules = set(sys.modules)
    yield tmp_path, make_box(tmp_path, monkeypatch)
    HANDLERS.clear()
    HANDLERS.update(before)
    panels.restore(answers)
    sys.path[:] = path
    for name in set(sys.modules) - modules:
        del sys.modules[name]


def load(tmp, root, **addons):
    for aid, handlers in addons.items():
        add_addon(tmp, aid, panel=False, handlers=handlers)
    enable(tmp, *addons)
    return addon_seam.load_handlers(root)


class FakeGateway:
    """The two gateway calls `@panel` makes, recording the private frame it would send."""

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.tasks: list = []

    def _background(self, coro):
        self.tasks.append(coro)

    async def private(self, connection, name, produce):
        self.sent.append((name, await asyncio.to_thread(produce)))


def ask(message):
    gw = FakeGateway()
    kind = message["type"]

    async def run():
        await HANDLERS[kind].fn(gw, None, None, message)
        for coro in gw.tasks:
            await coro

    asyncio.run(run())
    assert len(gw.sent) == 1, gw.sent
    return gw.sent[0]


def test_an_addon_panel_loads_and_answers_privately_with_the_request_id(box):
    tmp, root = box
    assert load(tmp, root, alpha={"zz_uptime": UPTIME}) == ["zz_uptime"]
    assert HANDLERS["zz-uptime.request"].principal == COCKPIT_ONLY
    name, value = ask({"type": "zz-uptime.request", "id": 7, "action": "read", "n": 3})
    assert name == "zz-uptime.read"
    assert value == {"tree": {"component": "text", "props": {"text": "up 3"}}, "id": 7}


def test_a_raise_and_a_non_dict_are_answered_as_errors_with_the_id(box):
    tmp, root = box
    load(tmp, root, alpha={"zz_uptime": UPTIME})
    _, raised = ask({"type": "zz-uptime.request", "id": 1, "action": "boom"})
    assert raised == {"error": "RuntimeError: disk gone", "id": 1}
    _, listed = ask({"type": "zz-uptime.request", "id": 2, "action": "list"})
    assert listed["id"] == 2 and listed["error"].startswith("TypeError: the panel answered list")


def test_no_action_means_read(box):
    tmp, root = box
    load(tmp, root, alpha={"zz_uptime": UPTIME})
    _, value = ask({"type": "zz-uptime.request"})
    assert value["tree"]["props"]["text"] == "up 0"


def test_a_refused_module_takes_its_panel_back(box):
    tmp, root = box
    assert load(tmp, root, alpha={"zz_gone": COLLIDES}) == []
    assert "zz-gone" not in panels.PANELS
    assert "zz-gone.request" not in HANDLERS


def test_a_panel_answered_twice_is_refused_and_the_first_kept(box):
    @panels.panel("zz-twice")
    def first(action, message):
        return {}

    with pytest.raises(ValueError, match="handled twice"):
        @panels.panel("zz-twice")
        def second(action, message):
            return {}

    assert panels.PANELS["zz-twice"] is first


def test_a_panel_id_must_be_a_surface_name():
    with pytest.raises(ValueError, match="surface name"):
        panels.panel("Bad Id")


def test_the_gateway_refuses_a_coding_agents_token(box):
    """Dispatch, not the decorator, enforces COCKPIT_ONLY: driven through the real `_dispatch`."""
    tmp, root = box
    load(tmp, root, alpha={"zz_uptime": UPTIME})
    sent: list[str] = []

    class Connection:
        async def send(self, raw):
            sent.append(raw)

    gw = gateway.Gateway.__new__(gateway.Gateway)
    gw.translator = type("T", (), {"session_id": "s"})()
    gw.stamp = lambda ev: ev
    client = type("C", (), {"principal": "surface"})()
    asyncio.run(gw._dispatch(Connection(), client, json.dumps({"type": "zz-uptime.request", "id": 1})))
    assert len(sent) == 1 and json.loads(sent[0])["name"] == "refused"


def test_a_panel_asking_for_the_gateway_gets_it_and_a_check_without_one_passes_none(box):
    seen = []

    @panels.panel("zz-gw", gateway=True)
    def needs(action, message, gw):
        seen.append(gw)
        return {"tokens": getattr(gw, "config", None)}

    name, value = ask({"type": "zz-gw.request", "id": 4})
    assert name == "zz-gw.read" and value["id"] == 4 and isinstance(seen[0], FakeGateway)
    assert panels.answer("zz-gw", {"id": 5}) == {"tokens": None, "id": 5} and seen[1] is None


def test_a_refused_module_takes_back_its_wish_for_the_gateway(box):
    saved = panels.snapshot()
    panels.panel("zz-gw2", gateway=True)(lambda action, message, gw: {})
    panels.restore(saved)
    assert "zz-gw2" not in panels.WANTS_GATEWAY and "zz-gw2" not in panels.PANELS

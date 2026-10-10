"""Connecting a network: the catalogue is checked before any `enable`, only the cockpit
may ask, and the DM with the bot is reused or created. A stub stands in for hai-texting."""

from __future__ import annotations

import json
import stat

import pytest

from tests.test_matrix_tunnel import TOKEN, fake, recv, tunnel  # noqa: F401 - fake is a fixture

BOT = "@whatsappbot:box"
ROWS = [
    {"key": "whatsapp", "name": "WhatsApp", "installable": True, "reason": "", "enabled": False,
     "bot": BOT, "login_command": "login qr", "risk": "medium"},
    {"key": "imessage", "name": "iMessage", "installable": False, "reason": "needs a Mac",
     "enabled": False, "bot": "", "login_command": "login", "risk": "unavailable"},
]

STUB = """#!/usr/bin/env python3
import json, sys
open({calls!r}, "a").write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "list":
    print(open({rows!r}).read())
elif sys.argv[1] == "enable":
    print("WhatsApp bridge enabled\\nwarning: x")
"""


@pytest.fixture
def world(fake, tmp_path, monkeypatch):  # noqa: F811 - the imported fixture
    calls, rows = tmp_path / "calls", tmp_path / "rows"
    calls.write_text("")
    rows.write_text(json.dumps({"bridges": ROWS}))
    stub = tmp_path / "stub"
    stub.write_text(STUB.format(calls=str(calls), rows=str(rows)))
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("HAI_BRIDGES_CLI", str(stub))
    fake.rooms = {}  # room -> joined members
    fake.direct = {}
    fake.sent = []
    fake.answer = lambda m, p, b: answer(fake, m, p, b)
    fake.argv = lambda: [json.loads(x) for x in calls.read_text().splitlines()]
    fake.set_enabled = lambda: rows.write_text(
        json.dumps({"bridges": [{**ROWS[0], "enabled": True}, ROWS[1]]}))
    return fake


def answer(f, method, path, body):
    if path.endswith("/account/whoami"):
        return 200, {"user_id": "@owner:box", "device_id": "D"}
    if path.endswith("/account_data/m.direct"):
        if method == "PUT":
            f.direct = json.loads(body)
            return 200, {}
        return (200, f.direct) if f.direct else (404, {"errcode": "M_NOT_FOUND"})
    if path.endswith("/createRoom"):
        f.rooms["!new:box"] = {"@owner:box", BOT}
        return 200, {"room_id": "!new:box"}
    if path.endswith("/joined_members"):
        room = path.split("/rooms/")[1].split("/")[0].replace("%21", "!").replace("%3A", ":")
        return 200, {"joined": {m: {} for m in f.rooms.get(room, [])}}
    if "/send/m.room.message/" in path:
        f.sent.append(json.loads(body))
        return 200, {"event_id": "$e"}
    return 200, {}


async def op(token: str, **frame) -> dict:
    got = {}

    async def run(ws):
        await recv(ws)
        await ws.send(json.dumps({"id": "1", **frame}))
        got.update(await recv(ws))
    await tunnel(token, run)
    return got


async def test_list_passes_the_catalogue_through(world):
    r = await op("c" * 64, op="bridges.list")
    assert [x["key"] for x in r["result"]] == ["whatsapp", "imessage"]


@pytest.mark.parametrize("net", [
    "nope", "imessage", "../x", "", None, 7, "whatsapp --purge", "whatsapp;id", "WhatsApp",
    "$(id)"])
async def test_enable_refuses_a_bad_network_before_running_it(world, net):
    r = await op("c" * 64, op="bridges.enable", net=net)
    assert "error" in r
    assert ["enable"] not in [a[:1] for a in world.argv()]
    assert world.argv() == [["list"]] or world.argv() == []


async def test_enable_runs_the_cli_with_the_network_as_one_argument(world):
    r = await op("c" * 64, op="bridges.enable", net="whatsapp")
    assert r["result"] == {"output": "WhatsApp bridge enabled"}
    assert world.argv()[-1] == ["enable", "whatsapp"]


async def test_only_the_cockpit_may_ask(world):
    async def run(ws):
        with pytest.raises(Exception) as e:
            await recv(ws)
        assert e.value.rcvd.code == 1008
    await tunnel("s" * 64, run)
    assert world.argv() == []


async def test_open_needs_an_enabled_network(world):
    r = await op("c" * 64, op="bridges.open", net="whatsapp", login=True)
    assert "not connected" in r["error"] and world.sent == []


async def test_open_creates_the_dm_once_records_it_and_sends_the_login(world):
    world.set_enabled()
    r = await op("c" * 64, op="bridges.open", net="whatsapp", login=True)
    assert r["result"] == {"room": "!new:box"}
    assert world.sent == [{"msgtype": "m.text", "body": "login qr"}]
    assert world.direct == {BOT: ["!new:box"]}
    assert fake_auth(world) == f"Bearer {TOKEN}" and TOKEN not in json.dumps(r)


async def test_open_reuses_the_dm_and_without_login_says_nothing(world):
    world.set_enabled()
    world.rooms["!old:box"] = {"@owner:box", BOT}
    world.direct = {BOT: ["!old:box"]}
    r = await op("c" * 64, op="bridges.open", net="whatsapp")
    assert r["result"] == {"room": "!old:box"} and world.sent == []
    assert not [x for x in world.seen if x["path"].endswith("/createRoom")]


def fake_auth(f):
    return f.seen[-1]["auth"]

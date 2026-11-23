"""Connecting a network: the catalogue is checked before any `enable`, only the cockpit
may ask, and the DM with the bot is reused or created. A stub stands in for hai-texting."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys

import pytest

from hai_surface import bridges
from tests.test_matrix_tunnel import TOKEN, fake, recv, tunnel  # noqa: F401 - fake is a fixture

BOT = "@whatsappbot:box"
BRIEFING = {k: f"{k} text" for k in ("sees", "bans", "triggers", "we_do", "stored", "if_wrong")}
ROWS = [
    {"key": "whatsapp", "name": "WhatsApp", "installable": True, "reason": "", "enabled": False,
     "bot": BOT, "login_command": "login qr", "risk": "medium", "briefing": BRIEFING},
    {"key": "imessage", "name": "iMessage", "installable": False, "reason": "needs a Mac",
     "enabled": False, "bot": "", "login_command": "login", "risk": "unavailable"},
]

STUB = """#!/usr/bin/env python3
import json, os, sys, time
open({calls!r}, "a").write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "list":
    print(open({rows!r}).read())
elif sys.argv[1] == "enable":
    if "--credentials-stdin" in sys.argv:
        open({calls!r} + ".stdin", "w").write(sys.stdin.read())
    while os.path.exists({hold!r}):
        time.sleep(0.05)
    if os.path.exists({fail!r}):
        sys.exit("download failed: no route to github")
    print("WhatsApp bridge enabled\\nwarning: x")
"""


@pytest.fixture
def world(fake, tmp_path, monkeypatch):  # noqa: F811 - the imported fixture
    calls, rows = tmp_path / "calls", tmp_path / "rows"
    calls.write_text("")
    rows.write_text(json.dumps({"bridges": ROWS}))
    stub = tmp_path / "stub"
    hold, fail = tmp_path / "hold", tmp_path / "fail"
    stub.write_text(STUB.format(calls=str(calls), rows=str(rows), hold=str(hold), fail=str(fail)))
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("HAI_BRIDGES_CLI", str(stub))
    fake.hold, fake.fail = hold, fail
    bridges._JOBS.clear(), bridges._FAILED.clear(), bridges._FRESH.clear()
    fake.rooms = {}  # room -> joined members
    fake.direct = {}
    fake.directory = []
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
    if path.endswith("/user_directory/search"):
        term = json.loads(body)["search_term"]
        return 200, {"results": [{"user_id": u} for u in f.directory if term in u]}
    if path.endswith("/createRoom"):
        f.rooms["!new:box"] = {"@owner:box", BOT}
        return 200, {"room_id": "!new:box"}
    if path.endswith("/joined_members"):
        room = path.split("/rooms/")[1].split("/")[0].replace("%21", "!").replace("%3A", ":")
        return 200, {"joined": {m: {} for m in f.rooms.get(room, [])}}
    if path.endswith("/invite"):  # the bot answers an invite by joining
        room = path.split("/rooms/")[1].split("/")[0].replace("%21", "!").replace("%3A", ":")
        f.rooms.setdefault(room, set()).add(json.loads(body)["user_id"])
        return 200, {}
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


async def test_a_listed_row_carries_its_briefing(world):
    r = await op("c" * 64, op="bridges.list")
    assert r["result"][0]["briefing"] == BRIEFING


async def settle():
    await asyncio.gather(*bridges._JOBS.values())


@pytest.mark.parametrize("net", [
    "nope", "imessage", "../x", "", None, 7, "whatsapp --purge", "whatsapp;id", "WhatsApp",
    "$(id)"])
async def test_install_refuses_a_bad_network_before_running_it(world, net):
    r = await op("c" * 64, op="bridges.install", net=net)
    assert "error" in r
    assert ["enable"] not in [a[:1] for a in world.argv()]
    assert world.argv() == [["list"]] or world.argv() == []
    assert not bridges._JOBS


async def test_install_answers_at_once_while_the_cli_runs(world):
    world.hold.write_text("")
    r = await asyncio.wait_for(op("c" * 64, op="bridges.install", net="whatsapp"), 5)
    assert r["result"] == {"state": "installing"}
    assert "whatsapp" in bridges._JOBS  # the socket is closed and the job is still there
    assert not bridges._JOBS["whatsapp"].done()
    rows = (await op("c" * 64, op="bridges.list"))["result"]
    assert rows[0]["state"] == "installing" and "state" not in rows[1]
    world.hold.unlink()
    await settle()
    world.set_enabled()
    assert world.argv().count(["enable", "whatsapp"]) == 1
    row = (await op("c" * 64, op="bridges.list"))["result"][0]
    assert "state" not in row and row["login"] is True


def _rows() -> list[dict]:
    return [json.loads(line) for line in bridges.RUNS.read_text().splitlines()]


async def test_an_install_is_a_running_row_while_it_runs_and_closes_done_or_failed(world):
    world.hold.write_text("")
    await op("c" * 64, op="bridges.install", net="whatsapp")
    await asyncio.sleep(0.3)
    (live,) = _rows()
    assert live["status"] == "running" and live["net"] == "whatsapp"
    assert live["pid"] == os.getpid() and live["argv"] == sys.orig_argv
    world.hold.unlink()
    await settle()
    last = _rows()[-1]
    assert last["id"] == live["id"] and last["status"] == "done" and last["seconds"] >= 0

    world.fail.write_text("")
    await op("c" * 64, op="bridges.install", net="whatsapp")
    await settle()
    failed = _rows()[-1]
    assert failed["status"] == "failed" and failed["id"] != live["id"]


async def test_an_unwritable_run_record_never_breaks_the_install(world, tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setattr(bridges, "RUNS", blocker / "runs.jsonl")
    await op("c" * 64, op="bridges.install", net="whatsapp")
    await settle()
    assert world.argv().count(["enable", "whatsapp"]) == 1
    assert "whatsapp" not in bridges._FAILED


async def test_a_second_install_while_one_runs_starts_nothing(world):
    world.hold.write_text("")
    await op("c" * 64, op="bridges.install", net="whatsapp")
    await op("c" * 64, op="bridges.install", net="whatsapp")
    await asyncio.sleep(0.3)
    world.hold.unlink()
    await settle()
    assert world.argv().count(["enable", "whatsapp"]) == 1


async def test_a_failed_install_carries_its_sentence_and_clears_on_retry(world):
    world.fail.write_text("")
    await op("c" * 64, op="bridges.install", net="whatsapp")
    await settle()
    row = (await op("c" * 64, op="bridges.list"))["result"][0]
    assert row["state"] == "failed" and row["error"] == "download failed: no route to github"
    world.fail.unlink()
    world.hold.write_text("")
    await op("c" * 64, op="bridges.install", net="whatsapp")
    row = (await op("c" * 64, op="bridges.list"))["result"][0]
    assert row["state"] == "installing" and "error" not in row
    world.hold.unlink()
    await settle()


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
    bridges._FRESH.add("whatsapp")
    r = await op("c" * 64, op="bridges.open", net="whatsapp", login=True)
    assert r["result"] == {"room": "!new:box"} and not bridges._FRESH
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


async def test_open_reinvites_into_a_dm_the_bot_never_joined_rather_than_make_another(world):
    # A bridge stuck when Open was pressed left one bot-less room per press (2026-10-12: six).
    world.set_enabled()
    world.rooms["!stale:box"] = {"@owner:box"}
    world.direct = {BOT: ["!stale:box"]}
    r = await op("c" * 64, op="bridges.open", net="whatsapp")
    assert r["result"] == {"room": "!stale:box"}
    assert not [x for x in world.seen if x["path"].endswith("/createRoom")]
    assert world.direct == {BOT: ["!stale:box"]}


DAN_BOXES = ["friend.tail-x.ts.net", "lap.tail-x.ts.net"]


async def test_a_person_with_a_dm_gets_it_back_and_no_new_room(world):
    world.rooms["!friend:box"] = {"@owner:box", "@friend:lap.tail-x.ts.net"}
    world.direct = {"@friend:lap.tail-x.ts.net": ["!friend:box"], BOT: ["!bot:box"]}
    r = await op("c" * 64, op="people.open", servers=DAN_BOXES)
    assert r["result"] == {"room": "!friend:box"}
    assert not [x for x in world.seen if x["path"].endswith(("/createRoom", "/search"))]


async def test_a_person_known_only_to_the_directory_gets_a_dm_made_and_recorded(world):
    world.directory = ["@friend:friend.tail-x.ts.net", "@friend:friend.tail-x.ts.net.evil.org",
                       "@eve:far.tail-z.ts.net"]
    r = await op("c" * 64, op="people.open", servers=DAN_BOXES)
    assert r["result"] == {"room": "!new:box"}
    assert world.direct == {"@friend:friend.tail-x.ts.net": ["!new:box"]}
    created = [json.loads(x["body"]) for x in world.seen if x["path"].endswith("/createRoom")]
    assert created == [{"is_direct": True, "invite": ["@friend:friend.tail-x.ts.net"],
                        "preset": "trusted_private_chat"}]


async def test_a_person_with_no_known_account_gets_a_sentence_and_nothing_is_made(world):
    r = await op("c" * 64, op="people.open", servers=DAN_BOXES)
    assert "@name:friend.tail-x.ts.net" in r["error"]
    assert not [x for x in world.seen if x["path"].endswith("/createRoom")]


async def test_a_person_with_a_named_address_gets_that_dm_and_no_search(world):
    r = await op("c" * 64, op="people.open", servers=DAN_BOXES, matrix="@friend:friend.tail-x.ts.net")
    assert r["result"] == {"room": "!new:box"}
    assert world.direct == {"@friend:friend.tail-x.ts.net": ["!new:box"]}
    assert not [x for x in world.seen if x["path"].endswith("/search")]


@pytest.mark.parametrize("matrix", ["friend", "@friend", "@friend:", "@d an:x.y", ["@friend:x.y"], 1])
async def test_a_named_address_that_is_not_one_is_refused(world, matrix):
    r = await op("c" * 64, op="people.open", servers=DAN_BOXES, matrix=matrix)
    assert "not one" in r["error"]
    assert not [x for x in world.seen if x["path"].endswith(("/createRoom", "/search"))]


@pytest.mark.parametrize("servers", [None, [], "friend.tail-x.ts.net", ["../x"], ["a b.c"], [1]])
async def test_people_open_refuses_anything_but_machine_names(world, servers):
    r = await op("c" * 64, op="people.open", servers=servers)
    assert r["error"] == "No machine of theirs was named." and [x for x in world.seen if "whoami" not in x["path"]] == []


async def test_a_network_that_cannot_cap_logins_gets_no_sign_in_again(world, tmp_path):
    (tmp_path / "rows").write_text(json.dumps(
        {"bridges": [{**ROWS[0], "enabled": True, "caps_logins": False}, ROWS[1]]}))
    r = await op("c" * 64, op="bridges.open", net="whatsapp", login=True)
    assert "Log out" in r["error"] and world.sent == []
    bridges._FRESH.add("whatsapp")  # the first login after an install is still sent
    r = await op("c" * 64, op="bridges.open", net="whatsapp", login=True)
    assert r["result"] == {"room": "!new:box"} and world.sent == [
        {"msgtype": "m.text", "body": "login qr"}]


async def test_install_passes_only_the_choices_the_row_offers(world, tmp_path):
    (tmp_path / "rows").write_text(json.dumps(
        {"bridges": [{**ROWS[0], "choices": ["auto-request-media"]}, ROWS[1]]}))
    r = await op("c" * 64, op="bridges.install", net="whatsapp",
                 options={"auto-request-media": True})
    assert r["result"] == {"state": "installing"}
    await asyncio.sleep(0.5)
    assert ["enable", "--auto-request-media", "true", "whatsapp"] in world.argv()
    for bad in ({"auto-request-media": "yes"}, {"rm": True}):
        r = await op("c" * 64, op="bridges.install", net="whatsapp", options=bad)
        assert "not a choice" in r["error"]


def fake_auth(f):
    return f.seen[-1]["auth"]


async def test_a_server_answer_missing_its_room_id_is_an_error_not_a_hang(world):
    world.set_enabled()
    base = world.answer
    world.answer = lambda m, p, b: (200, {}) if p.endswith("/createRoom") else base(m, p, b)
    r = await op("c" * 64, op="bridges.open", net="whatsapp")
    assert "unexpected" in r["error"] and world.sent == []


async def test_credentials_reach_the_cli_on_stdin_and_never_its_argv(world, tmp_path):
    (tmp_path / "rows").write_text(json.dumps(
        {"bridges": [{**ROWS[0], "credentials": ["api_id", "api_hash"]}, ROWS[1]]}))
    secret = {"api_id": "2040123", "api_hash": "0123456789abcdef0123456789abcdef"}
    r = await op("c" * 64, op="bridges.install", net="whatsapp", credentials=secret)
    assert r["result"] == {"state": "installing"}
    await settle()
    assert ["enable", "--credentials-stdin", "whatsapp"] in world.argv()
    assert json.loads((tmp_path / "calls.stdin").read_text()) == secret
    assert secret["api_hash"] not in (tmp_path / "calls").read_text()
    for bad in ({"api_token": "x"}, {"api_id": 7}, ["api_id"]):
        r = await op("c" * 64, op="bridges.install", net="whatsapp", credentials=bad)
        assert "not a key" in r["error"]


async def test_open_says_at_once_why_a_bridge_cannot_answer(world, tmp_path):
    rows = tmp_path / "rows"
    rows.write_text(json.dumps({"bridges": [
        {**ROWS[0], "enabled": True, "missing": ["api_id", "api_hash"]}, ROWS[1]]}))
    r = await asyncio.wait_for(op("c" * 64, op="bridges.open", net="whatsapp", login=True), 5)
    assert "without your own api_id and api_hash" in r["error"]
    rows.write_text(json.dumps({"bridges": [
        {**ROWS[0], "enabled": True, "broken": "the bridge keeps stopping (api_hash is required)"},
        ROWS[1]]}))
    r = await asyncio.wait_for(op("c" * 64, op="bridges.open", net="whatsapp", login=True), 5)
    assert r["error"] == ("WhatsApp is not running: the bridge keeps stopping "
                          "(api_hash is required).")
    assert world.sent == [] and not [x for x in world.seen if x["path"].endswith("/createRoom")]

"""Lending the model to friends: the sharing file, the panel's handler, and the header menu's
shared group. Every login, host and model here is made up; the file is a temp path."""

from __future__ import annotations

import dataclasses
import json
import os
import stat
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from surface import boxes, choices, jobs, models, sources
from surface.config import COCKPIT, GATEWAY, SURFACE, Config
from surface.gateway import Gateway, _Client
from surface.handlers import COCKPIT_ONLY, HANDLERS, sharing
from surface.handlers import models as models_area

SURFACE_TOKEN = "surface-secret"
ID = "shared/ada-box/Tiny-Model-1B"


def config() -> Config:
    return Config(tokens={GATEWAY: "g", SURFACE: SURFACE_TOKEN, COCKPIT: "c"},
                  host="127.0.0.1", port=0)


REAL_QUEUE = sources.guest_queue


@pytest.fixture
def file(tmp_path):
    return tmp_path / "sharing.json"


def test_a_missing_file_is_off_and_nobody_named():
    assert sharing.normalized(sharing.read()) == {
        "on": False, "policy": "finish", "models": [], "boxes": [], "guests": {},
        "priority": "strict", "background_yield": "everyone", "background_wait": "turns", "owner_first": False,
        "owner_swap": True, "private_talks": "yours",
        "max_tokens": 4096, "max_body_bytes": 4 * 1024 * 1024, "requests_per_login": 1,
        "guest_turn_after": 3, "queue_wait_s": 14_400}


def test_the_door_limits_are_set_kept_and_read_back_as_context_reads_them(file):
    file.write_text(json.dumps({"max_tokens": "lots", "requests_per_login": 0}))
    # What context would not take reads as the default it falls back to.
    assert [sharing.normalized(sharing.read())[k] for k in sharing.LIMITS] == [
        4096, 4 * 1024 * 1024, 1, 3, 14_400]

    state = sharing.change({"max_tokens": 512, "max_body_bytes": 1024 * 1024,
                            "requests_per_login": 3})

    assert [state[k] for k in sharing.LIMITS][:3] == [512, 1024 * 1024, 3]
    saved = json.loads(file.read_text())
    assert [saved[k] for k in list(sharing.LIMITS)[:3]] == [512, 1024 * 1024, 3]


def test_the_priority_and_the_queue_numbers_are_written_and_read_back(file):
    state = sharing.change({"priority": "turns", "guest_turn_after": 5, "queue_wait_s": 120})

    assert (state["priority"], state["guest_turn_after"], state["queue_wait_s"]) == ("turns", 5, 120)
    saved = json.loads(file.read_text())
    assert (saved["priority"], saved["guest_turn_after"], saved["queue_wait_s"]) == ("turns", 5, 120)
    assert sharing.change({"priority": "strict"})["priority"] == "strict"


def test_the_background_setting_is_written_read_back_and_unknown_reads_as_everyone(file):
    assert sharing.normalized(sharing.read())["background_yield"] == "everyone"
    for choice in ("owner", "nobody", "everyone"):
        assert sharing.change({"background_yield": choice})["background_yield"] == choice
        assert json.loads(file.read_text())["background_yield"] == choice
    file.write_text('{"background_yield": "friends"}')
    assert sharing.normalized(sharing.read())["background_yield"] == "everyone"


def test_the_background_wait_is_written_read_back_and_unknown_reads_as_turns(file):
    assert sharing.normalized(sharing.read())["background_wait"] == "turns"
    for choice in ("absolute", "turns"):
        assert sharing.change({"background_wait": choice})["background_wait"] == choice
        assert json.loads(file.read_text())["background_wait"] == choice
    file.write_text('{"background_wait": "whenever"}')
    assert sharing.normalized(sharing.read())["background_wait"] == "turns"


def test_how_far_a_private_talk_may_go_is_written_read_back_and_unknown_reads_as_yours(file):
    assert sharing.normalized(sharing.read())["private_talks"] == "yours"
    for choice in ("friends", "yours"):
        assert sharing.change({"private_talks": choice})["private_talks"] == choice
        assert json.loads(file.read_text())["private_talks"] == choice
    file.write_text('{"private_talks": "everyone"}')
    assert sharing.normalized(sharing.read())["private_talks"] == "yours"


def test_owner_first_is_off_unless_the_file_says_true_and_is_set_only_from_a_bool(file):
    assert sharing.normalized(sharing.read())["owner_first"] is False
    for stored in ("true", "false", '"yes"', "1", "null"):
        file.write_text('{"owner_first": ' + stored + "}")
        assert sharing.normalized(sharing.read())["owner_first"] is (stored == "true")
    file.write_text('{"future": 1}')
    assert sharing.change({"owner_first": True})["owner_first"] is True
    assert json.loads(file.read_text()) == {"future": 1, "owner_first": True}
    assert sharing.change({"owner_first": False})["owner_first"] is False
    assert json.loads(file.read_text())["owner_first"] is False


def test_owner_swap_is_on_unless_the_file_says_false_and_is_set_only_from_a_bool(file):
    assert sharing.normalized(sharing.read())["owner_swap"] is True
    for stored in ("true", "false", '"yes"', "1", "null"):
        file.write_text('{"owner_swap": ' + stored + "}")
        assert sharing.normalized(sharing.read())["owner_swap"] is (stored != "false")
    file.write_text('{"future": 1}')
    assert sharing.change({"owner_swap": True})["owner_swap"] is True
    assert json.loads(file.read_text()) == {"future": 1, "owner_swap": True}
    assert sharing.change({"owner_swap": False})["owner_swap"] is False


def test_a_change_keeps_every_key_it_does_not_know_and_the_file_private(file):
    file.write_text(json.dumps({
        "on": False, "future": {"a": 1},
        "guests": {"bo@example.test": {"daily_tokens": 5, "note": "kept"}}}))

    sharing.change({"on": True})
    sharing.change({"add_guest": " Bo@Example.Test ", "daily_tokens": 900})
    sharing.change({"add_guest": "cy@example.test", "daily_tokens": 50})
    sharing.change({"add_guest": "dee@example.test", "daily_tokens": 50})
    shown = sharing.change({"add_guest": "dee@example.test", "daily_tokens": None})
    sharing.change({"policy": "stop", "models": ["Tiny-Model-1B"]})

    saved = json.loads(file.read_text())
    assert saved["future"] == {"a": 1}
    assert saved["guests"]["bo@example.test"] == {"daily_tokens": 900, "note": "kept"}
    assert saved["guests"]["cy@example.test"] == {"daily_tokens": 50}
    # Unlimited is an explicit null, set on a listed guest without removing them.
    assert saved["guests"]["dee@example.test"] == {"daily_tokens": None}
    assert shown["guests"]["dee@example.test"] == {"daily_tokens": None}
    assert (saved["on"], saved["policy"], saved["models"]) == (True, "stop", ["Tiny-Model-1B"])
    assert stat.S_IMODE(file.stat().st_mode) == 0o600

    sharing.change({"remove_guest": "BO@example.test"})
    assert list(json.loads(file.read_text())["guests"]) == ["cy@example.test", "dee@example.test"]


@pytest.mark.parametrize("message", [
    {"on": "yes"}, {"policy": "wait"}, {"models": "Tiny"}, {"models": ["../x"]},
    {"add_guest": "has space@example.test", "daily_tokens": 5},
    {"add_guest": "", "daily_tokens": 5},
    {"add_guest": "bo@example.test"}, {"add_guest": "bo@example.test", "daily_tokens": 0},
    {"add_guest": "bo@example.test", "daily_tokens": True},
    {"add_guest": "bo@example.test", "daily_tokens": "9"},
    {"max_tokens": 0}, {"max_tokens": 1_000_001}, {"max_tokens": 9.5}, {"max_tokens": True},
    {"max_body_bytes": "4MB"}, {"max_body_bytes": 256 * 1024 * 1024 + 1},
    {"requests_per_login": -1}, {"requests_per_login": 65},
    {"max_tokens": 100, "requests_per_login": 0},
    {"priority": "fair"}, {"priority": True}, {"priority": None},
    {"background_yield": "friends"}, {"background_yield": True}, {"background_yield": None},
    {"background_wait": "whenever"}, {"background_wait": True}, {"background_wait": None},
    {"private_talks": "cloud"}, {"private_talks": "own_boxes"}, {"private_talks": True}, {"private_talks": None},
    {"owner_first": "true"}, {"owner_first": 1}, {"owner_first": None},
    {"owner_swap": "true"}, {"owner_swap": 1}, {"owner_swap": None},
    {"guest_turn_after": 0}, {"guest_turn_after": -2}, {"guest_turn_after": 2.5},
    {"guest_turn_after": "3"}, {"queue_wait_s": 0}, {"queue_wait_s": True},
    {"queue_wait_s": 86_401},
])
def test_a_malformed_change_is_refused_and_writes_nothing(file, message):
    file.write_text('{"on": false}')

    with pytest.raises(ValueError):
        sharing.change(message)
    assert file.read_text() == '{"on": false}'


def test_a_write_that_fails_leaves_the_old_file_and_no_temp_behind(file, monkeypatch):
    file.write_text('{"on": false}')

    def boom(*_a, **_k):
        raise OSError("disk gone")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        sharing.change({"on": True})

    assert file.read_text() == '{"on": false}'
    assert [p.name for p in file.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_a_file_that_cannot_be_read_is_never_saved_over(file):
    file.write_text("{half")

    with pytest.raises(ValueError, match="not valid JSON"):
        sharing.change({"on": True})
    assert file.read_text() == "{half"


STATUS = {
    "Self": {"DNSName": "box.tailnet.test."},
    "Peer": {"k1": {"UserID": 7, "HostName": "laptop", "TailscaleIPs": ["100.64.0.7", "fd7a::7"]}},
    "User": {"7": {"LoginName": "Ada@Example.test"}, "8": {"LoginName": "owner@example.test"}},
}


def netmap_for(first, last, srcs=("100.64.0.7/32",), proto=(6,)):
    ports = {"First": first, "Last": last}
    rule = {"Srcs": list(srcs), "Dsts": [{"Net": "100.64.0.1/32", "Ports": ports}]}
    if proto is not None:
        rule["IPProto"] = list(proto)
    return {"PacketFilter": [rule]}


@pytest.fixture(autouse=True)
def _no_live_tailscale(monkeypatch):
    async def down(*_a):
        raise RuntimeError("tailscale status: not installed")

    monkeypatch.setattr(sharing, "tailscale", down)


@pytest.mark.parametrize("netmap, verdict", [
    (netmap_for(18710, 18710), "admitted"),
    (netmap_for(1, 65535, srcs=("100.64.0.0/24",)), "admitted"),
    (netmap_for(18710, 18710, srcs=("*",)), "admitted"),
    (netmap_for(18710, 18710, srcs=("fd7a::7/128",)), "admitted"),
    (netmap_for(18710, 18710, proto=None), "admitted"),
    (netmap_for(443, 443), "blocked"),
    (netmap_for(18710, 18710, proto=(17,)), "blocked"),
    (netmap_for(18710, 18710, srcs=("100.64.0.9/32",)), "blocked"),
    ({"PacketFilter": []}, "blocked"),
])
def test_a_guest_is_admitted_only_when_a_tcp_rule_lets_their_device_reach_the_door(netmap, verdict):
    seen = sharing.admitted(STATUS, netmap, ["ada@example.test"], 18710)
    assert seen == {"ada@example.test": verdict}


def test_a_login_with_no_device_is_unseen_and_the_owner_is_not_a_guest():
    logins = ["bo@example.test", "ADA@example.test"]
    seen = sharing.admitted(STATUS, netmap_for(18710, 18710), logins, 18710)
    assert seen == {"bo@example.test": "unseen", "ADA@example.test": "admitted"}


async def test_a_tailscale_that_cannot_be_read_leaves_the_rows_and_says_why(file):
    file.write_text(json.dumps({"guests": {"bo@example.test": {"daily_tokens": 100}}}))
    seen = await sharing.view(Gateway(config()))
    assert "tailnet" not in seen["guests"]["bo@example.test"]
    assert seen["tailnet_error"] == "tailnet: could not be read (tailscale status: not installed)"
    assert seen["reach"]["port"] == 18710


async def test_a_filter_source_not_a_network_costs_the_line_not_the_panel(file, monkeypatch):
    file.write_text(json.dumps({"guests": {"bo@example.test": {"daily_tokens": 100}}}))

    async def tailnet(*args):
        return STATUS if args[0] == "status" else netmap_for(
            18710, 18710, srcs=("100.64.0.1-100.64.0.9",))

    monkeypatch.setattr(sharing, "tailscale", tailnet)
    seen = await sharing.view(Gateway(config()))
    assert "tailnet" not in seen["guests"]["bo@example.test"]
    assert seen["tailnet_error"].startswith("tailnet: could not be read (")


def test_the_sharing_kinds_are_the_owners_and_only_the_write_is_the_cockpits():
    assert HANDLERS["sharing"].principal != COCKPIT_ONLY
    assert HANDLERS["sharing.set"].principal == COCKPIT_ONLY
    assert HANDLERS["models.shared"].principal != COCKPIT_ONLY


async def test_the_panel_sees_counts_beside_the_caps_and_the_loaded_model(file, monkeypatch):
    file.write_text(json.dumps({"on": True, "guests": {"bo@example.test": {"daily_tokens": 100}}}))
    counts = {"prompt_tokens": 7, "completion_tokens": 3, "requests": 2}

    async def usage(_config, **_k):
        return {"guests": {"bo@example.test": {"today": counts, "last_30_days": counts}}}

    async def loaded():
        return "/models/Tiny-Model-1B-Q4.gguf"

    async def tailnet(*args):
        return STATUS if args[0] == "status" else netmap_for(18710, 18710)

    monkeypatch.setattr(sources, "guest_usage", usage)
    monkeypatch.setattr(models, "loaded_model", loaded)
    monkeypatch.setattr(sharing, "tailscale", tailnet)

    seen = await sharing.view(Gateway(config()))

    assert seen["loaded"] == "Tiny-Model-1B-Q4"
    assert seen["guests"]["bo@example.test"] == {
        "daily_tokens": 100, "today": counts, "last_30_days": counts, "tailnet": "unseen"}
    assert seen["reach"] == {"name": "box.tailnet.test", "port": 18710}
    assert seen["usage_error"] == "" and seen["tailnet_error"] == ""


async def test_counts_context_cannot_give_leave_the_panel_up_with_the_reason(file, monkeypatch):
    file.write_text(json.dumps({"guests": {"bo@example.test": {"daily_tokens": 100}}}))

    async def usage(_config, **_k):
        raise httpx.ConnectError("refused")

    async def none():
        return None

    monkeypatch.setattr(sources, "guest_usage", usage)
    monkeypatch.setattr(models, "loaded_model", none)

    seen = await sharing.view(Gateway(config()))

    assert "usage unavailable" in seen["usage_error"]
    assert seen["guests"]["bo@example.test"]["today"]["requests"] == 0
    assert seen["loaded"] == ""


async def test_the_usage_is_read_under_the_surface_principal():
    seen: list[httpx.Request] = []

    def context(request):
        seen.append(request)
        return httpx.Response(200, json={"guests": {}})

    await sources.guest_usage(config(), transport=httpx.MockTransport(context))

    assert seen[0].url.path == "/v1/guests/usage"
    assert seen[0].headers["authorization"] == f"Bearer {SURFACE_TOKEN}"


async def test_the_header_switch_flips_sharing_and_leaves_the_pick_alone(file):
    gateway = Gateway(config())
    await gateway.select_model(_Client(COCKPIT), {"model": choices.SHARING})
    assert json.loads(file.read_text())["on"] is True
    menu = await gateway.select_model(_Client(COCKPIT), {"model": choices.SHARING})
    assert json.loads(file.read_text())["on"] is False
    assert menu["sharing"] is False and gateway._pick == ""


async def test_switching_on_with_no_model_listed_lends_the_loaded_one(file, monkeypatch):
    monkeypatch.setattr(models, "loaded_model", lambda: _async("/models/Tiny-Model-1B.gguf"))

    await sharing.toggle()
    assert json.loads(file.read_text())["models"] == ["Tiny-Model-1B"]

    sharing.change({"on": False, "models": ["Other-2B"]})
    await sharing.toggle()
    # A model the owner chose stays the one lent; the switch only fills an empty list.
    assert json.loads(file.read_text())["models"] == ["Other-2B"]


async def test_switching_on_with_a_box_lent_keeps_the_laptop_model_off(file, monkeypatch):
    # The owner emptied the model list to keep the laptop model from guests; a lent box
    # already gives them something, so the switch must not put the laptop model back.
    monkeypatch.setattr(models, "loaded_model", lambda: _async("/models/Tiny-Model-1B.gguf"))
    sharing.change({"on": False, "models": [], "boxes": ["tiiny"]})

    await sharing.toggle()
    saved = json.loads(file.read_text())
    assert saved["on"] is True and saved["boxes"] == ["tiiny"] and saved["models"] == []


def test_the_header_lists_the_switch_marked_when_on():
    local = [{"id": "local:/m/a.gguf", "name": "a.gguf", "label": "a", "active": True}]
    on = choices.model_options("header", local=local, cloud={}, tiers=[], sharing=True)
    off = choices.model_options("header", local=local, cloud={}, tiers=[])
    pick = lambda options: next(o for o in options if o["id"] == choices.SHARING)  # noqa: E731
    assert pick(on)["label"] == "share with friends" and pick(on)["group"] == "power"
    assert pick(on)["on"] is True and pick(off)["on"] is False
    assert pick(off)["label"] == "share with friends"
    assert not any(o["id"] == choices.SHARING for o in choices.model_options(
        "coder", local=local, cloud={}, tiers=[]))


def test_a_shared_model_is_pickable_and_a_silent_remote_is_left_out_with_its_reason_kept():
    listed = [
        {"id": ID, "pronis_shared": {"remote": "ada-box", "available": True}},
        {"id": "shared/bo-box", "pronis_shared": {"remote": "bo-box", "available": False,
                                              "reason": "offline"}},
    ]
    assert choices.shared_options(listed) == [
        {"id": ID, "label": "Tiny-Model-1B", "kind": "shared", "group": "shared", "meta": "ada-box",
         "hint": "answers on ada-box's box", "modes": ["agent", "completion"]}]
    assert choices.shared_status(listed) == {"ada-box": "", "bo-box": "offline"}
    assert choices.shared_options([]) == []


@pytest.mark.parametrize(("load", "state", "meta", "hint"), [
    ({"loaded": False, "waiting": 0}, "idle", "ada-box · not loaded",
     "; not loaded there now, so the first answer waits while their box loads it"),
    ({"loaded": True, "waiting": 0}, "running", "ada-box · loaded",
     "; loaded there, so it answers right away"),
    ({"loaded": True, "waiting": 2}, "busy", "ada-box · busy",
     "; busy: 2 request(s) ahead of yours, the one answering now included"),
])
def test_a_friends_row_says_whether_their_box_has_the_model_loaded_and_any_shared_agrees(
        load, state, meta, hint):
    # The owner (2026-11-27) could not tell from a friend's row whether the model was loaded there.
    listed = [{"id": ID, "pronis_shared": {"remote": "ada-box", "available": True}, "pronis_load": load},
              {"id": "shared/any", "pronis_shared": {"remote": "ada-box", "available": True,
                                                  "any": True, "label": "Tiny-Model-1B"}}]
    anyrow, row = choices.shared_options(listed)
    assert (row["state"], row["meta"], row["hint"]) == (state, meta, "answers on ada-box's box" + hint)
    assert (anyrow["label"], anyrow["state"], anyrow["meta"]) == ("any shared", state, "now ada-box")


@pytest.mark.parametrize(("typed", "kept"), [
    ("https://ada-box.tail1.ts.net:18710", "https://ada-box.tail1.ts.net:18710"),
    ("ada-box.tail1.ts.net", "https://ada-box.tail1.ts.net:18710"),
    (" HTTPS://Ada-Box.tail1.ts.net:443/ ", "https://ada-box.tail1.ts.net:443"),
])
def test_a_friends_address_is_kept_as_context_will_read_it(typed, kept):
    assert sharing.tailnet_url(typed) == kept


@pytest.mark.parametrize("typed", [
    "http://ada-box.tail1.ts.net:18710", "https://ada-box.example.com:18710",
    "https://me:pw@ada-box.tail1.ts.net", "https://ada-box.tail1.ts.net/v1",
    "https://ada-box.tail1.ts.net?x=1", "https://ada-box.tail1.ts.net:99999", "",
])
def test_an_address_that_is_not_a_tailnet_box_is_refused(typed):
    with pytest.raises(ValueError):
        sharing.tailnet_url(typed)


def test_a_friends_box_is_added_and_removed_keeping_what_the_file_also_holds(tmp_path):
    file = tmp_path / "remotes.json"
    file.write_text(json.dumps({"future": 1, "remotes": {"bo-box": {
        "url": "https://bo.tail1.ts.net:18710", "note": "kept"}}}))

    sharing.change_remotes({"add_remote": " Ada-Box ", "url": "ada.tail1.ts.net"})
    saved = json.loads(file.read_text())
    assert saved["future"] == 1 and saved["remotes"]["bo-box"]["note"] == "kept"
    assert saved["remotes"]["ada-box"] == {"url": "https://ada.tail1.ts.net:18710"}
    assert stat.S_IMODE(file.stat().st_mode) == 0o600

    sharing.change_remotes({"remove_remote": "ada-box"})
    assert list(json.loads(file.read_text())["remotes"]) == ["bo-box"]
    with pytest.raises(ValueError):
        sharing.change_remotes({"add_remote": "has space", "url": "ada.tail1.ts.net"})


async def test_the_panel_lists_the_boxes_used_and_names_an_unreadable_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "guest_usage", lambda *_a, **_k: _async({"guests": {}}))
    monkeypatch.setattr(models, "loaded_model", lambda: _async(None))
    file = tmp_path / "remotes.json"
    file.write_text(json.dumps({"remotes": {"ada-box": {"url": "https://ada.tail1.ts.net:18710"}}}))

    seen = await sharing.view(Gateway(config()))
    assert seen["remotes"] == {"ada-box": "https://ada.tail1.ts.net:18710"}

    file.write_text("{half")
    seen = await sharing.view(Gateway(config()))
    assert seen["remotes"] == {} and "not valid JSON" in seen["remotes_error"]
    with pytest.raises(ValueError):
        sharing.change_remotes({"add_remote": "ada-box", "url": "ada.tail1.ts.net"})
    assert file.read_text() == "{half"


def _listing(*entries):
    async def shared(_config, **_k):
        return list(entries)
    return shared


async def test_the_menu_asks_the_friends_for_their_models_and_names_a_failure(monkeypatch):
    seen: list[httpx.Request] = []

    def context(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [
            {"id": "hai-local", "object": "model"},
            {"id": ID, "pronis_shared": {"remote": "ada-box", "available": True}}]})

    await sources.shared_models(config(), boxes=True, transport=httpx.MockTransport(context))
    assert seen.pop().url.params["shared"] == "boxes"
    listed = await sources.shared_models(config(), transport=httpx.MockTransport(context))

    # The friends' list alone: context asking llama-server would load an unloaded model.
    assert (seen[0].url.path, seen[0].url.params.get("shared")) == ("/v1/models", "only")
    assert [m["id"] for m in listed] == [ID]
    monkeypatch.setattr(sources, "shared_models", _listing(*listed))
    assert (await models_area.shared_menu(Gateway(config())))["options"][0]["id"] == ID


async def test_the_menu_shows_the_plugged_box_resting_and_still_lists_it_without_the_queue(
        monkeypatch):
    """The box's group carries its rest from context's queue; a queue that does not answer
    leaves the rows as they were, never the menu empty."""
    box = {"id": "box/tiiny/Qwen3-8B", "owned_by": "tiiny",
           "pronis_box": {"available": True, "loaded": True}}
    monkeypatch.setattr(sources, "shared_models", _listing(box))
    monkeypatch.setattr(boxes, "refresh", lambda: _async(None))
    gateway = Gateway(config())
    plain = (await models_area.shared_menu(gateway))["options"]
    assert [o["id"] for o in plain] == ["box/tiiny/Qwen3-8B"] and "rest_until" not in plain[0]

    async def queue(_config, **_k):
        return {"boxes": {"tiiny": {"pace": {"busy": False, "waiting": 1, "rest_s": 40.0}}}}

    monkeypatch.setattr(sources, "guest_queue", queue)
    (row,) = (await models_area.shared_menu(gateway))["options"]
    assert row["waiting"] == 1 and 0 < row["rest_until"] - time.time() <= 40


async def test_only_a_listed_available_shared_model_can_be_picked(monkeypatch):
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "shared_models", _listing(
        {"id": ID, "pronis_shared": {"remote": "ada-box", "available": True}},
        {"id": "shared/bo-box", "pronis_shared": {"remote": "bo-box", "available": False,
                                              "reason": "offline"}}))
    monkeypatch.setattr(models, "loaded_model", lambda: _async(None))

    with pytest.raises(ValueError, match="list has changed"):
        await gateway.select_model(_Client(COCKPIT), {"model": "shared/ada-box/Other"})
    with pytest.raises(ValueError, match="offline"):
        await gateway.select_model(_Client(COCKPIT), {"model": "shared/bo-box"})
    assert gateway._pick == ""

    menu = await gateway.select_model(_Client(COCKPIT), {"model": ID})
    assert menu["selected"] == ID and menu["chat"]["modes"] == ["agent", "completion"]


async def _async(value):
    return value


def _routed(monkeypatch, handler):
    """Route every httpx client sources opens through `handler`, as the suite does elsewhere."""
    real = httpx.AsyncClient
    monkeypatch.setattr(sources.httpx, "AsyncClient",
                        lambda **kw: real(**{**kw, "transport": httpx.MockTransport(handler)}))


@pytest.mark.parametrize("mode", ["completion", "agent"])
async def test_a_picked_shared_model_carries_the_next_turn_by_the_switch(monkeypatch, mode):
    """Click to the wire. One completion is context's call under the surface token; an
    agent is the engine's turn under the friend's model name, so the engine's own tools and
    memory run here and only its model calls leave (context's shared lane)."""
    gateway = Gateway(dataclasses.replace(config(), openjarvis="http://engine.test"))
    monkeypatch.setattr(sources, "shared_models", _listing(
        {"id": ID, "pronis_shared": {"remote": "ada-box", "available": True}}))
    monkeypatch.setattr(models, "loaded_model", lambda: _async(None))
    sent: list[httpx.Request] = []

    def answer(request):
        sent.append(request)
        if request.url.host == "engine.test":
            chunk = {"id": "chatcmpl-1",
                     "choices": [{"index": 0, "delta": {"content": "from ada"}}]}
            return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={
            "id": "chatcmpl-1", "choices": [{"message": {"content": "from ada"},
                                             "finish_reason": "stop"}]})

    _routed(monkeypatch, answer)
    emitted: list = []

    async def emit(frames):
        emitted.extend(frames)

    gateway.emit = emit
    gateway._chat = sources_chat(gateway)
    await gateway.select_model(_Client(COCKPIT), {"model": ID})
    menu = await gateway.select_chat_mode(_Client(COCKPIT), {"mode": mode})
    assert menu["chat"]["mode"] == mode
    await gateway.run_chat({"messages": [{"role": "user", "content": "hi"}]})

    (call,) = [r for r in sent if r.url.path == "/v1/chat/completions"]
    if mode == "agent":
        assert str(call.url) == "http://engine.test/v1/chat/completions"
        assert call.headers.get("authorization") != f"Bearer {SURFACE_TOKEN}"
    else:
        assert str(call.url) == f"{sources.CONTEXT_URL}/v1/chat/completions"
        assert call.headers["authorization"] == f"Bearer {SURFACE_TOKEN}"
    assert json.loads(call.content)["model"] == ID
    assert "from ada" in json.dumps(emitted)


def sources_chat(gateway):
    return lambda request, **kw: sources.chat_frames(gateway.config, request, **kw)


@pytest.mark.parametrize(("status", "code", "said"), [
    (404, "model_not_shared", "the friend's box no longer shares that model"),
    (502, "remote_unreachable", "the friend's box did not answer"),
    (503, "sharing_off", "the friend has switched sharing off"),
])
async def test_a_refused_shared_turn_says_which_way_the_friends_box_failed(
        monkeypatch, status, code, said):
    detail = "now sharing Other-Model"
    _routed(monkeypatch, lambda _r: httpx.Response(
        status, json={"error": {"message": detail, "code": code}}))

    with pytest.raises(RuntimeError) as raised:
        async for _ in sources.chat_frames(config(), {"model": ID, "messages": []}):
            pass

    assert str(raised.value) == f"{said}: {detail}"


@pytest.mark.parametrize(("status", "code", "said"), [
    (403, "privacy_mode", "Privacy mode does not allow this model."),
    (403, "talk_ceiling", "Your Talk limit does not allow this model."),
    (503, "owner_priority", "The shared model's owner is using it."),
])
async def test_a_shared_turn_held_by_a_setting_names_the_setting(monkeypatch, status, code, said):
    _routed(monkeypatch, lambda _r: httpx.Response(
        status, json={"error": {"message": "detail", "code": code}}))

    with pytest.raises(RuntimeError) as raised:
        async for _ in sources.chat_frames(config(), {"model": ID, "messages": []}):
            pass

    shown = sources.chat_failure_message(raised.value)
    assert shown.startswith(said) and "HTTP" not in shown


# The owner's own box, plugged in by USB (context boxes.py): its models are a group of
# their own in the header, picking one loads it there, and sharing lends it as a local model.
BOX_ID = "box/tiiny/Qwen/Qwen3-8B"
BOX_LISTED = (
    {"id": BOX_ID, "owned_by": "tiiny",
     "pronis_box": {"box": "tiiny", "available": True, "loaded": False}},
    {"id": "box/tiiny/Llama-3.2-3B", "owned_by": "tiiny",
     "pronis_box": {"box": "tiiny", "available": True, "loaded": True}},
)


def test_a_box_is_a_group_of_its_own_with_the_running_model_marked():
    greyed = {"id": "box/spare", "owned_by": "spare",
              "pronis_box": {"box": "spare", "available": False, "reason": "no key"}}
    assert choices.shared_options([*BOX_LISTED, greyed]) == [
        {"id": BOX_ID, "label": "Qwen3-8B", "kind": "box", "group": "tiiny",
         "state": "idle", "meta": "loads on pick",
         "hint": "installed on your tiiny, not loaded; picking it loads it there and unloads the model loaded now",
         "modes": ["agent", "completion"]},
        {"id": "box/tiiny/Llama-3.2-3B", "label": "Llama-3.2-3B", "kind": "box",
         "group": "tiiny", "state": "running", "meta": "loaded", "hint": "loaded on your tiiny: it answers right away", "modes": ["agent", "completion"]}]
    assert choices.shared_status([*BOX_LISTED, greyed]) == {"tiiny": "", "spare": "no key"}


async def test_the_menu_keeps_the_boxes_entries(monkeypatch):
    def context(request):
        return httpx.Response(200, json={"data": [*BOX_LISTED, {"id": "llama"}]})

    listed = await sources.shared_models(config(), transport=httpx.MockTransport(context))
    assert [m["id"] for m in listed] == [m["id"] for m in BOX_LISTED]


async def test_picking_a_box_model_loads_it_there_unless_it_already_runs(monkeypatch):
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "shared_models", _listing(*BOX_LISTED))
    monkeypatch.setattr(models, "loaded_model", lambda: _async(None))
    sent: list[httpx.Request] = []

    def context(request):
        if request.url.path.startswith("/v1/boxes/"):
            sent.append(request)
        return httpx.Response(200, json={"box": "tiiny", "loaded": "Qwen/Qwen3-8B"})

    _routed(monkeypatch, context)
    menu = await gateway.select_model(_Client(COCKPIT), {"model": BOX_ID})

    (call,) = sent
    assert (call.method, call.url.path) == ("POST", "/v1/boxes/tiiny/load")
    assert json.loads(call.content) == {"model": "Qwen/Qwen3-8B"}
    assert call.headers["authorization"] == f"Bearer {SURFACE_TOKEN}"
    assert menu["selected"] == BOX_ID and menu["chat"]["modes"] == ["agent", "completion"]

    await gateway.select_model(_Client(COCKPIT), {"model": "box/tiiny/Llama-3.2-3B"})
    assert len(sent) == 1 and gateway._pick == "box/tiiny/Llama-3.2-3B"

    with pytest.raises(ValueError, match="list has changed"):
        await gateway.select_model(_Client(COCKPIT), {"model": "box/tiiny/Gone"})


async def test_morning_and_a_job_pick_a_box_model_as_the_header_does(monkeypatch, tmp_path):
    # One picker everywhere (choices.py): the Morning page and a job's menu list the box's
    # models too, and a pick there loads the model on the box exactly as a header pick does.
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "shared_models", _listing(*BOX_LISTED))
    sent: list[httpx.Request] = []

    def context(request):
        if request.url.path.startswith("/v1/boxes/"):
            sent.append(request)
        return httpx.Response(200, json={"box": "tiiny", "loaded": "Qwen/Qwen3-8B"})

    _routed(monkeypatch, context)
    await gateway.select_morning_model(_Client(COCKPIT), {"model": BOX_ID})
    assert choices.read_pick("morning") == BOX_ID
    assert [(r.method, r.url.path) for r in sent] == [("POST", "/v1/boxes/tiiny/load")]

    saved = {}
    monkeypatch.setattr(jobs, "save", lambda *a: saved.setdefault("change", a[2]) and {})
    replies = []

    class Connection:
        async def send(self, text):
            replies.append(json.loads(text))

    change = {"job": "prospect-event", "model": "box/tiiny/Llama-3.2-3B"}
    await HANDLERS["jobs.save"][0](gateway, Connection(), _Client(COCKPIT),
                                   {"type": "jobs.save", "change": change})
    assert saved["change"] == change and len(sent) == 1  # already running: nothing loaded

    with pytest.raises(ValueError, match="list has changed"):
        await gateway.select_morning_model(_Client(COCKPIT), {"model": "box/tiiny/Gone"})
    await HANDLERS["jobs.save"][0](gateway, Connection(), _Client(COCKPIT), {
        "type": "jobs.save", "change": {"job": "prospect-event", "model": "box/tiiny/Gone"}})
    assert "list has changed" in replies[-1]["value"]["error"]


async def test_a_load_the_box_refuses_says_why_and_keeps_the_pick(monkeypatch):
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "shared_models", _listing(*BOX_LISTED))
    _routed(monkeypatch, lambda _r: httpx.Response(504, json={"error": {
        "message": "Qwen/Qwen3-8B did not start on tiiny", "code": "box_load_timeout"}}))

    with pytest.raises(ValueError, match="tiiny did not load Qwen/Qwen3-8B: Qwen/Qwen3-8B did"):
        await gateway.select_model(_Client(COCKPIT), {"model": BOX_ID})
    assert gateway._pick == ""


# Another of the owner's own boxes on the tailnet (context own.py): its card's model and
# the Tiiny plugged into it, a group named after the node, counted local by context.
OWN_TIINY = "shared/hai/box/tiiny/Qwen/Qwen3-8B"
OWN_LISTED = (
    {"id": "shared/hai/local", "owned_by": "hai", "pronis_shared": {
        "remote": "hai", "own": True, "available": True, "loaded": True, "label": "model-a"}},
    {"id": OWN_TIINY, "owned_by": "hai", "pronis_shared": {
        "remote": "hai", "own": True, "available": True, "loaded": False}},
    {"id": "shared/hai/box/tiiny/Ornith", "owned_by": "hai", "pronis_shared": {
        "remote": "hai", "own": True, "available": True, "loaded": True}},
)


def test_another_own_box_is_a_group_of_its_own_beside_the_friends():
    friend = {"id": "shared/friend/model-b", "owned_by": "friend",
              "pronis_shared": {"remote": "friend", "available": True}}
    both = ["agent", "completion"]
    assert choices.shared_options([*OWN_LISTED, friend]) == [
        {"id": "shared/hai/local", "label": "hai · now model-a", "kind": "box", "group": "hai",
         "hint": "whichever model your hai answers with, so this pick holds when it changes;"
                 " now model-a", "modes": both},
        {"id": OWN_TIINY, "label": "Qwen3-8B", "kind": "box", "group": "hai",
         "state": "idle", "meta": "loads on pick",
         "hint": "installed on the tiiny plugged into your hai; picking it loads it",
         "modes": both},
        {"id": "shared/hai/box/tiiny/Ornith", "label": "Ornith", "kind": "box",
         "group": "hai", "state": "running", "meta": "loaded", "hint": "loaded on the tiiny plugged into your hai", "modes": both},
        {"id": "shared/friend/model-b", "label": "model-b", "kind": "shared",
         "group": "shared", "meta": "friend", "hint": "answers on friend's box", "modes": both}]


def test_the_other_box_itself_is_a_row_naming_its_model_even_when_its_tiiny_serves_it():
    """hai's door names its `local` after the model answering it, often a Tiiny row's: the box's
    own row stays, so a pick of hai outlives its model changing (owner, 2026-11-26)."""
    served = {**OWN_LISTED[0], "pronis_shared": {**OWN_LISTED[0]["pronis_shared"], "label": "Ornith"}}
    rows = choices.shared_options([served, *OWN_LISTED[1:]])
    assert [o["id"] for o in rows] == ["shared/hai/local", OWN_TIINY, "shared/hai/box/tiiny/Ornith"]
    assert rows[0]["label"] == "hai · now Ornith"


def test_the_box_row_says_until_when_and_a_busy_models_row_says_only_busy():
    """Omarchy's menu for the owner's other box: the box's row carries what calls for attention,
    the busiest word of every model it holds; a model's row adds only `busy` while its box is, so
    a bare name never reads as free, and its hover hint says the queue whole; a box with no
    `pronis_load` reads as before."""
    end = datetime.now(UTC) + timedelta(hours=3)
    iso = end.isoformat(timespec="seconds").replace("+00:00", "Z")
    clock = end.replace(microsecond=0).astimezone().strftime("%H:%M")
    busy = {**OWN_LISTED[2], "pronis_load": {"loaded": True, "waiting": 2, "busy_until": iso}}
    idle = {**OWN_LISTED[1], "pronis_load": {"loaded": False, "waiting": 0}}
    card = {**OWN_LISTED[0], "pronis_load": {"loaded": True, "waiting": 0,
                                          "busy_until": "2020-01-01T00:00:00Z"}}
    rows = {o["id"]: o for o in choices.shared_options([card, busy, idle])}
    assert len(rows) == 3
    assert rows["shared/hai/local"]["label"] == "hai · now model-a"
    assert (rows["shared/hai/local"]["state"], rows["shared/hai/local"]["meta"]) == (
        "busy", f"busy until {clock}")
    assert rows["shared/hai/box/tiiny/Ornith"]["label"] == "Ornith"
    assert (rows["shared/hai/box/tiiny/Ornith"]["state"], rows["shared/hai/box/tiiny/Ornith"]["meta"]) == (
        "busy", "busy")
    assert rows["shared/hai/box/tiiny/Ornith"]["hint"] == (
        f"loaded on the tiiny plugged into your hai; the tiiny answers one request at a time"
        f" for all its models: 2 ahead of yours, the one answering now included; a long job is"
        f" using it until about {clock}. You can still pick it: your request is queued with the"
        f" job's calls, so expect it to take longer than usual")
    assert rows[OWN_TIINY]["label"] == "Qwen3-8B"
    assert rows[OWN_TIINY]["hint"].endswith("; nothing ahead of yours on the tiiny")
    inuse = {**OWN_LISTED[1], "pronis_load": {"loaded": False, "waiting": 1}}
    rows = {o["id"]: o for o in choices.shared_options([OWN_LISTED[0], inuse])}
    assert rows["shared/hai/local"]["meta"] == "hai in use"
    assert (rows[OWN_TIINY]["label"], rows[OWN_TIINY]["state"]) == ("Qwen3-8B", "busy")
    stale = {o["id"]: o for o in choices.shared_options([card])}
    assert "state" not in stale["shared/hai/local"]  # a past end is not said


async def test_picking_a_model_on_the_other_boxs_tiiny_loads_it_there(monkeypatch):
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "shared_models", _listing(*OWN_LISTED))
    sent: list[httpx.Request] = []

    def context(request):
        if request.url.path.startswith("/v1/remotes/"):
            sent.append(request)
        return httpx.Response(200, json={"remote": "hai", "loaded": "box/tiiny/Qwen/Qwen3-8B"})

    _routed(monkeypatch, context)
    menu = await gateway.select_model(_Client(COCKPIT), {"model": OWN_TIINY})

    (call,) = sent
    assert (call.method, call.url.path) == ("POST", "/v1/remotes/hai/load")
    assert json.loads(call.content) == {"model": "box/tiiny/Qwen/Qwen3-8B"}
    assert call.headers["authorization"] == f"Bearer {SURFACE_TOKEN}"
    assert menu["selected"] == OWN_TIINY

    # Its card's model and a model already running there need no load.
    for running in ("shared/hai/local", "shared/hai/box/tiiny/Ornith"):
        await gateway.select_model(_Client(COCKPIT), {"model": running})
        assert len(sent) == 1 and gateway._pick == running


async def test_back_to_the_loaded_gguf_points_chat_there_without_a_restart(
        monkeypatch, tmp_path):
    gguf = tmp_path / "Tiny-Model-1B.gguf"
    gguf.write_text("")
    monkeypatch.setattr(models, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(models, "loaded_model", lambda: _async(str(gguf)))
    restarted: list[str] = []

    async def select_local(choice):
        restarted.append(choice)

    monkeypatch.setattr(models, "select_local", select_local)
    gateway = Gateway(config())
    gateway._keep_pick(BOX_ID)

    await gateway.select_model(_Client(COCKPIT), {"model": f"local:{gguf}"})
    assert gateway._pick == "" and restarted == []
    # With nothing else picked, choosing a GGUF still restarts the server onto it.
    await gateway.select_model(_Client(COCKPIT), {"model": f"local:{gguf}"})
    assert restarted == [f"local:{gguf}"]


async def test_a_box_turn_in_one_completion_goes_to_context_and_says_why_it_failed(
        monkeypatch):
    sent: list[httpx.Request] = []

    def context(request):
        sent.append(request)
        return httpx.Response(502, json={"error": {
            "message": "tiiny did not answer; is it plugged in?", "code": "box_unreachable"}})

    _routed(monkeypatch, context)
    with pytest.raises(RuntimeError) as raised:
        async for _ in sources.chat_frames(config(), {"model": BOX_ID, "messages": []}):
            pass

    assert str(sent[0].url) == f"{sources.CONTEXT_URL}/v1/chat/completions"
    assert json.loads(sent[0].content)["model"] == BOX_ID
    assert str(raised.value) == "your box refused the turn: tiiny did not answer; is it plugged in?"


async def test_switching_sharing_on_lends_every_own_box_as_a_local_model(file, monkeypatch):
    from surface import boxes

    monkeypatch.setattr(models, "loaded_model", lambda: _async(None))
    boxes.path().write_text(json.dumps({"boxes": {"tiiny": {"url": "http://172.16.7.177"}}}))

    await sharing.toggle()
    assert json.loads(file.read_text())["boxes"] == ["tiiny"]

    sharing.change({"on": False, "boxes": []})
    sharing.change({"boxes": ["tiiny", "tiiny"]})
    assert json.loads(file.read_text())["boxes"] == ["tiiny"]
    with pytest.raises(ValueError, match="boxes is a list of box names"):
        sharing.change({"boxes": ["../etc"]})


QUEUE = {"card": {"owner_requests": 1, "running": "ana@example", "waiting": ["ben@example"]},
         "boxes": {"tiiny": {"owner_requests": 0, "running": None, "waiting": []}}}


async def test_the_queue_is_read_under_the_surface_principal():
    seen: list[httpx.Request] = []

    def context(request):
        seen.append(request)
        return httpx.Response(200, json=QUEUE)

    got = await REAL_QUEUE(config(), transport=httpx.MockTransport(context))

    assert got == QUEUE
    assert seen[0].url.path == "/v1/guests/queue"
    assert seen[0].headers["authorization"] == f"Bearer {SURFACE_TOKEN}"


async def _none_async():
    return None


async def test_the_view_carries_the_queue_and_says_so_when_context_is_down(file, monkeypatch):
    async def none():
        return None

    async def usage(*_a, **_k):
        return {"guests": {}}

    async def queue(*_a, **_k):
        return QUEUE

    async def tailnet(*args):
        return STATUS if args[0] == "status" else netmap_for(18710, 18710)

    monkeypatch.setattr(models, "loaded_model", none)
    monkeypatch.setattr(sources, "guest_usage", usage)
    monkeypatch.setattr(sharing, "tailscale", tailnet)
    monkeypatch.setattr(sources, "guest_queue", queue)
    seen = await sharing.view(Gateway(config()))
    assert seen["queue"] == QUEUE and seen["queue_error"] == ""
    assert seen["priority"] == "strict" and seen["guest_turn_after"] == 3

    monkeypatch.undo()
    monkeypatch.setattr(models, "loaded_model", none)
    monkeypatch.setattr(sources, "guest_usage", usage)
    monkeypatch.setattr(sharing, "tailscale", tailnet)
    monkeypatch.setattr(sources, "guest_devices", lambda *_a, **_k: _none_async())

    async def down(*_a, **_k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(sources, "guest_queue", down)
    seen = await sharing.view(Gateway(config()))
    assert seen["queue"] is None and "queue unavailable" in seen["queue_error"]


def test_a_friend_may_pick_models_only_when_switched_on_and_every_other_key_stays(file):
    file.write_text(json.dumps({"guests": {"bo@example.test": {"daily_tokens": 5, "note": "kept"}}}))

    shown = sharing.change({"guest": "Bo@Example.Test", "pick_models": True})
    assert json.loads(file.read_text())["guests"]["bo@example.test"] == {
        "daily_tokens": 5, "note": "kept", "pick_models": True}
    assert shown["guests"]["bo@example.test"] == {"daily_tokens": 5, "pick_models": True}

    # Saving the daily limit keeps the switch.
    sharing.change({"add_guest": "bo@example.test", "daily_tokens": 900})
    assert json.loads(file.read_text())["guests"]["bo@example.test"] == {
        "daily_tokens": 900, "note": "kept", "pick_models": True}

    shown = sharing.change({"guest": "bo@example.test", "pick_models": False})
    assert json.loads(file.read_text())["guests"]["bo@example.test"] == {
        "daily_tokens": 900, "note": "kept"}
    assert "pick_models" not in shown["guests"]["bo@example.test"]


@pytest.mark.parametrize("message", [
    {"guest": "nobody@example.test", "pick_models": True},
    {"guest": "bo@example.test", "pick_models": "yes"},
])
def test_pick_models_is_refused_for_an_unlisted_friend_or_a_non_boolean(file, message):
    file.write_text(json.dumps({"guests": {"bo@example.test": {"daily_tokens": 5}}}))
    before = file.read_text()
    with pytest.raises(ValueError):
        sharing.change(message)
    assert file.read_text() == before


def test_a_friend_may_make_videos_only_when_switched_on_and_every_other_key_stays(file):
    file.write_text(json.dumps({"guests": {"bo@example.test": {
        "daily_tokens": 5, "note": "kept", "pick_models": True}}}))

    shown = sharing.change({"guest": "Bo@Example.Test", "videos": True})
    assert json.loads(file.read_text())["guests"]["bo@example.test"] == {
        "daily_tokens": 5, "note": "kept", "pick_models": True, "videos": True}
    assert shown["guests"]["bo@example.test"] == {
        "daily_tokens": 5, "pick_models": True, "videos": True}

    # Saving the daily limit keeps the switch.
    sharing.change({"add_guest": "bo@example.test", "daily_tokens": 900})
    assert json.loads(file.read_text())["guests"]["bo@example.test"]["videos"] is True

    shown = sharing.change({"guest": "bo@example.test", "videos": False})
    assert json.loads(file.read_text())["guests"]["bo@example.test"] == {
        "daily_tokens": 900, "note": "kept", "pick_models": True}
    assert "videos" not in shown["guests"]["bo@example.test"]


@pytest.mark.parametrize("message", [
    {"guest": "nobody@example.test", "videos": True},
    {"guest": "bo@example.test", "videos": "yes"},
])
def test_videos_is_refused_for_an_unlisted_friend_or_a_non_boolean(file, message):
    file.write_text(json.dumps({"guests": {"bo@example.test": {"daily_tokens": 5}}}))
    before = file.read_text()
    with pytest.raises(ValueError):
        sharing.change(message)
    assert file.read_text() == before


FRIEND_ROWS = [
    {"id": ID, "pronis_shared": {"remote": "ada-box", "available": True},
     "pronis_load": {"loaded": True, "waiting": 2, "busy_until": "2026-11-22T21:40:00Z"}},
    {"id": "shared/ada-box/Small-Model-2B", "pronis_shared": {"remote": "ada-box", "available": True},
     "pronis_load": {"loaded": False, "waiting": 2}},
    {"id": "shared/old-box/Tiny-Model-1B", "pronis_shared": {"remote": "old-box", "available": True}},
]


async def test_the_menu_carries_each_friends_load_and_an_older_door_has_none(monkeypatch):
    assert all("pronis_load" in row for row in FRIEND_ROWS[:2])  # the population is not empty
    monkeypatch.setattr(sources, "shared_models", _listing(*FRIEND_ROWS))
    menu = await models_area.shared_menu(Gateway(config()))
    assert menu["load"] == {"ada-box": {
        "models": [{"id": "Tiny-Model-1B", "loaded": True},
                   {"id": "Small-Model-2B", "loaded": False}],
        "waiting": 2, "busy_until": "2026-11-22T21:40:00Z"}}
    # No `busy_until` on a row means none declared: the key is absent, never a "free" value.
    assert "busy_until" not in choices.shared_load(FRIEND_ROWS[1:2])["ada-box"]


@pytest.mark.parametrize("bad", [
    {"loaded": 1, "waiting": True, "busy_until": "soon"},
    {"loaded": "yes", "waiting": -1, "busy_until": 5},
    {"loaded": None, "waiting": 1.5, "busy_until": ""},
    "loaded", None, [],
])
def test_a_malformed_load_is_dropped_field_by_field(bad):
    row = {"id": ID, "pronis_shared": {"remote": "ada-box", "available": True}, "pronis_load": bad}
    assert choices.shared_load([row]) == {}


def test_a_partly_malformed_load_keeps_its_good_fields():
    row = {"id": ID, "pronis_shared": {"remote": "ada-box", "available": True},
           "pronis_load": {"loaded": True, "waiting": "many", "busy_until": "2026-11-22T21:40:00+00:00"}}
    assert choices.shared_load([row]) == {"ada-box": {
        "models": [{"id": "Tiny-Model-1B", "loaded": True}], "busy_until": "2026-11-22T21:40:00+00:00"}}


ANY = {"id": "shared/any", "owned_by": "hai", "pronis_shared": {
    "remote": "hai", "available": True, "any": True, "label": "model-a"}}


def test_any_shared_heads_the_shared_group_and_names_where_it_goes_now():
    friend = {"id": "shared/friend/model-b", "owned_by": "friend",
              "pronis_shared": {"remote": "friend", "available": True}}
    rows = choices.shared_options([friend, *OWN_LISTED, ANY])
    shared = [o for o in rows if o["group"] == "shared"]
    assert [o["id"] for o in shared] == ["shared/any", "shared/friend/model-b"]
    assert (shared[0]["label"], shared[0]["meta"]) == ("any shared", "now hai")
    assert shared[0]["modes"] == ["agent", "completion"]
    assert shared[0]["hint"].endswith("picked again for every request, now hai: model-a")
    assert choices.shared_status([friend, ANY]) == {"friend": ""}  # no Sharing row of its own


async def test_picking_any_shared_keeps_the_pick_and_loads_nothing(monkeypatch):
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "shared_models", _listing(*OWN_LISTED, ANY))
    loads = []
    monkeypatch.setattr(sources, "remote_load", lambda *a, **k: loads.append(a))
    await gateway.select_model(_Client(COCKPIT), {"model": "shared/any"})
    assert gateway._pick == "shared/any" and loads == []


DEVICE = {"id": "0123456789ab", "login": "friend@example.org", "device": "Phone app on Android",
          "created": 1_766_000_000, "last_used": 1_766_100_000}


async def test_the_linked_devices_are_read_under_the_surface_principal():
    seen: list[httpx.Request] = []

    def context(request):
        seen.append(request)
        return httpx.Response(200, json={"devices": [DEVICE]})

    got = await sources.guest_devices(config(), transport=httpx.MockTransport(context))

    assert got == [DEVICE]
    assert seen[0].url.path == "/v1/guests/devices"
    assert seen[0].headers["authorization"] == f"Bearer {SURFACE_TOKEN}"


async def test_a_context_without_the_devices_route_is_no_feature_not_an_error():
    got = await sources.guest_devices(
        config(), transport=httpx.MockTransport(lambda _r: httpx.Response(404)))

    assert got is None


async def test_a_revoke_posts_the_id_under_the_surface_principal_and_already_gone_is_done():
    seen: list[httpx.Request] = []

    def context(request):
        seen.append(request)
        return httpx.Response(404 if len(seen) == 2 else 204)

    transport = httpx.MockTransport(context)
    await sources.revoke_guest_device(config(), DEVICE["id"], transport=transport)
    await sources.revoke_guest_device(config(), DEVICE["id"], transport=transport)

    assert [r.url.path for r in seen] == ["/v1/guests/devices/revoke"] * 2
    assert json.loads(seen[0].content) == {"id": DEVICE["id"]}
    assert seen[0].headers["authorization"] == f"Bearer {SURFACE_TOKEN}"


@pytest.fixture
def idle(monkeypatch):
    async def usage(_config, **_k):
        return {"guests": {}}

    async def none():
        return None

    monkeypatch.setattr(sources, "guest_usage", usage)
    monkeypatch.setattr(models, "loaded_model", none)


async def test_the_panel_lists_the_devices_and_says_when_the_feature_is_absent(
        file, idle, monkeypatch):
    async def listed(_config, **_k):
        return [DEVICE]

    monkeypatch.setattr(sources, "guest_devices", listed)
    seen = await sharing.view(Gateway(config()))
    assert seen["devices"] == [DEVICE] and seen["devices_available"] is True
    assert seen["devices_error"] == ""

    async def older(_config, **_k):
        return None

    monkeypatch.setattr(sources, "guest_devices", older)
    seen = await sharing.view(Gateway(config()))
    assert seen["devices"] == [] and seen["devices_available"] is False
    assert seen["devices_error"] == ""


async def test_a_context_that_is_down_costs_the_devices_line_not_the_panel(
        file, idle, monkeypatch):
    async def down(_config, **_k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(sources, "guest_devices", down)

    seen = await sharing.view(Gateway(config()))

    assert seen["devices"] == [] and seen["devices_error"] == "devices: not available now"
    assert "guests" in seen


class _Wire:
    def __init__(self):
        self.sent = []

    async def send(self, text):
        self.sent.append(json.loads(text)["value"])


@pytest.fixture
def revoked(file, idle, monkeypatch):
    calls: list[str] = []

    async def listed(_config, **_k):
        return [DEVICE]

    async def revoke(_config, device_id, **_k):
        calls.append(device_id)

    monkeypatch.setattr(sources, "guest_devices", listed)
    monkeypatch.setattr(sources, "revoke_guest_device", revoke)
    return calls


async def revoke_over_the_socket(id_):
    wire = _Wire()
    await HANDLERS["sharing.device.revoke"].fn(
        Gateway(config()), wire, _Client(COCKPIT), {"id": id_})
    return wire.sent[0]


def test_revoking_a_device_is_the_cockpits_alone():
    assert HANDLERS["sharing.device.revoke"].principal == COCKPIT_ONLY


@pytest.mark.parametrize("bad", ["", "0123456789A", "0123456789abc", "../../x", "0123456789ag", "0123456789ab\n",
                                 None, 12, ["0123456789ab"]])
async def test_a_malformed_device_id_is_never_forwarded(revoked, bad):
    value = await revoke_over_the_socket(bad)

    assert revoked == []
    assert value["device_error"] == "not a device id"


async def test_a_good_device_id_is_forwarded_and_the_state_read_back(revoked):
    value = await revoke_over_the_socket(DEVICE["id"])

    assert revoked == [DEVICE["id"]]
    assert "device_error" not in value and "guests" in value


async def test_a_revoke_context_refuses_is_said_with_the_device(revoked, monkeypatch):
    async def refuse(_config, device_id, **_k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(sources, "revoke_guest_device", refuse)

    value = await revoke_over_the_socket(DEVICE["id"])

    assert value["device_id"] == DEVICE["id"]
    assert value["device_error"].startswith("could not sign it out")

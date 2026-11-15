"""matrix_notify: which notifications are news, and the loop that polls for them."""

from __future__ import annotations

import asyncio
import json
import os
import time

import httpx
import pytest

from hai_surface import matrix_notify
from hai_surface.config import COCKPIT, SURFACE
from hai_surface.gateway import Gateway, _Client
from hai_surface.handlers import inbox as inbox_area
from tests.test_models import config

ME = "@alex:box"


def n(ts, sender="@friend:box", read=False, kind="m.room.encrypted"):
    return {"read": read, "ts": ts, "room_id": "!r:box",
            "event": {"type": kind, "sender": sender, "event_id": f"$e{ts}"}}


def senders(out):
    return [e["sender"] for e in out]


def test_the_first_poll_announces_nothing_but_counts():
    state = matrix_notify.State()
    out = matrix_notify.step(state, ME, {"notifications": [n(30), n(20), n(10, read=True)]})
    assert out == []
    assert state.watermark == 30


def test_a_later_unread_from_someone_else_is_announced_once():
    state = matrix_notify.State(watermark=30)
    resp = {"notifications": [n(50, "@sam:box"), n(40), n(30)]}
    assert senders(matrix_notify.step(state, ME, resp)) == ["@friend:box", "@sam:box"]
    assert matrix_notify.step(state, ME, resp) == []


def test_own_read_and_other_kinds_are_ignored():
    state = matrix_notify.State(watermark=0)
    resp = {"notifications": [n(5, ME), n(4, read=True), n(3, kind="m.room.member"),
                              n(2, kind="m.room.message")]}
    assert senders(matrix_notify.step(state, ME, resp)) == ["@friend:box"]


def test_localpart():
    assert matrix_notify.localpart("@friend:friend-box") == "friend"


@pytest.fixture
def served(tmp_path, monkeypatch):
    """The loop against a fake server: whoami, then a growing /notifications."""
    (tmp_path / "matrix-owner-token").write_text("tok")
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(tmp_path))
    monkeypatch.setenv("HAI_MATRIX_POLL_S", "0.01")
    monkeypatch.setenv("HAI_DECRYPT_CLI", "/nonexistent/hai-texting")
    box = {"notes": [n(10)], "auth": [], "rules": []}

    def handler(request: httpx.Request) -> httpx.Response:
        box["auth"].append(request.headers["authorization"])
        if request.url.path.endswith("/whoami"):
            return httpx.Response(200, json={"user_id": ME})
        if "/state/" in request.url.path:
            return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})
        if "/event/" in request.url.path:
            got = box.get("events", {}).get(request.url.path.rsplit("/", 1)[1])
            return (httpx.Response(200, json=got) if got
                    else httpx.Response(404, json={"errcode": "M_NOT_FOUND"}))
        if request.url.path.endswith("/joined_rooms"):
            return httpx.Response(200, json={"joined_rooms": []})
        if "/account_data/" in request.url.path:
            return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})
        if request.url.path.endswith("/pushrules/"):
            return httpx.Response(200, json={"global": {"room": box.get("room_rules", [])}})
        if "/pushrules/" in request.url.path:
            box["rules"].append((request.method, request.url.path.split("/pushrules/global/")[1],
                                 json.loads(request.content) if request.content else None))
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"notifications": box["notes"]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return box


async def test_the_loop_announces_a_new_message_and_reports_reads(served):
    said = []

    read = []

    async def on_message(who, summary, body, event_id, path, quiet):
        said.append((who, summary, body, event_id, path, quiet))

    async def on_read(ids):
        read.append(ids)

    task = asyncio.create_task(matrix_notify.run(on_message, on_read))
    await asyncio.sleep(0.1)
    served["notes"] = [n(20, "@sam:box"), n(10)]
    await asyncio.sleep(0.1)
    served["notes"] = [n(20, "@sam:box", read=True), n(10)]
    await asyncio.sleep(0.1)
    task.cancel()
    # the fake server lists no joined rooms, so the room is neither a space's nor direct:
    # a group with no rule, hence quiet
    assert said == [("sam", "sam", "New message", "$e20", "/home/%21r%3Abox/%24e20/", True)]
    assert read[0] == set() and read[-1] == {"$e20"}
    assert set(served["auth"]) == {"Bearer tok"}


@pytest.mark.parametrize("catch_up, told", [("1", ["$e20"]), ("0", [])])
async def test_the_first_poll_after_a_start_tells_what_came_while_off(
        served, monkeypatch, catch_up, told):
    """The night's messages: a saved watermark at 10, and a 20 that arrived before the start."""
    monkeypatch.setenv("HAI_MATRIX_CATCH_UP", catch_up)
    matrix_notify.save_watermark(10)
    served["notes"] = [n(20, "@sam:box"), n(10)]
    said = []

    async def on_message(who, summary, body, event_id, path, quiet):
        said.append(event_id)

    async def nothing(*_):
        pass

    task = asyncio.create_task(matrix_notify.run(on_message, nothing))
    await asyncio.sleep(0.1)
    task.cancel()
    assert said == told
    assert matrix_notify.load_watermark() == (20 if catch_up == "1" else None)
    assert json.loads(matrix_notify.watermark_path().read_text()) == {"ts": 20}


async def test_the_loop_asks_the_server_once_to_notify_reactions_to_the_owner(served):
    """Underride, below the room rules a mute writes; so the server default that
    silences every reaction goes off, and the override an earlier run put goes."""
    async def nothing(*_):
        pass

    task = asyncio.create_task(matrix_notify.run(nothing, nothing))
    await asyncio.sleep(0.1)
    task.cancel()
    assert served["rules"] == [
        ("DELETE", "override/hai.reaction_to_owner", None),
        ("PUT", "underride/hai.reaction_to_owner", {"conditions": [
            {"kind": "event_match", "key": "type", "pattern": "m.reaction"},
            {"kind": "im.nheko.msc3664.related_event_match", "rel_type": "m.annotation",
             "key": "sender", "pattern": ME}],
            "actions": ["notify"]}),
        ("PUT", "override/.m.rule.reaction/enabled", {"enabled": False})]


async def test_a_reaction_to_someone_elses_message_is_not_announced(served):
    """In a group set to All Messages the room rule notifies every reaction before the
    owner-only underride is reached (seen in a bridged WhatsApp group), so the loop
    checks whose message was reacted to."""
    said = []

    async def on_message(who, summary, body, event_id, path, quiet):
        said.append((event_id, body))

    async def nothing(*_):
        pass

    def react(ts, to):
        note = n(ts, kind="m.reaction")
        note["event"]["content"] = {"m.relates_to": {
            "rel_type": "m.annotation", "event_id": to, "key": "👍"}}
        return note

    served["events"] = {"$mine": {"sender": ME}, "$sams": {"sender": "@sam:box"}}
    task = asyncio.create_task(matrix_notify.run(on_message, nothing))
    await asyncio.sleep(0.1)
    served["notes"] = [react(30, "$gone"), react(20, "$sams"), react(15, "$mine"), n(10)]
    await asyncio.sleep(0.1)
    task.cancel()
    assert said == [("$e15", "reacted 👍 to your message")]


def test_a_reaction_is_news():
    state = matrix_notify.State(watermark=0)
    resp = {"notifications": [n(2, kind="m.reaction")]}
    assert senders(matrix_notify.step(state, ME, resp)) == ["@friend:box"]


async def test_no_token_means_no_request(tmp_path, monkeypatch):
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(tmp_path))
    monkeypatch.setenv("HAI_MATRIX_POLL_S", "0.01")
    calls = []

    async def on_read(ids):
        calls.append(ids)

    task = asyncio.create_task(matrix_notify.run(None, on_read))
    await asyncio.sleep(0.05)
    task.cancel()
    assert calls == []


async def test_the_gateway_tells_only_cockpit_clients_when_the_count_changes():
    gw = Gateway(config())
    cockpit, surface = _Client(COCKPIT), _Client(SURFACE)
    gw._clients |= {cockpit, surface}
    await inbox_area.set_matrix_unread(gw, 2)
    await inbox_area.set_matrix_unread(gw, 2)
    assert cockpit.queue.get_nowait() == {"type": "matrix.unread", "count": 2}
    await inbox_area.set_matrix_unread(gw, 0)
    assert cockpit.queue.get_nowait() == {"type": "matrix.unread", "count": 0}
    assert cockpit.queue.empty() and surface.queue.empty()


# ---- the notice's text ------------------------------------------------------


def enc(sender="@friend:box", room="!r:box"):
    return {"type": "m.room.encrypted", "sender": sender, "room_id": room, "content": {}}


def fake_cli(tmp_path, monkeypatch, answer: str, code=0):
    """A stand-in for `hai-texting matrix decrypt`: prints `answer`, ignores stdin."""
    script = tmp_path / "decrypt"
    script.write_text(f"#!/bin/sh\ncat >/dev/null\nprintf '%s' '{answer}'\nexit {code}\n")
    script.chmod(0o755)
    monkeypatch.setenv("HAI_DECRYPT_CLI", str(script))


def server(names=None):
    """A fake homeserver answering the two state lookups from `names`."""
    names = names or {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in names:
            return httpx.Response(200, json=names[path])
        return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


MEMBER = "/_matrix/client/v3/rooms/!r:box/state/m.room.member/@friend:box"
NAME = "/_matrix/client/v3/rooms/!r:box/state/m.room.name"


async def told(events, http=None, cache=None):
    async with http or server() as h:
        return await matrix_notify.notices(h, "http://hs", events, {} if cache is None else cache)


async def test_a_decrypted_message_names_the_sender_and_carries_the_text(tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, '[{"body": "see you at 8", "msgtype": "m.text"}]')
    http = server({MEMBER: {"displayname": "a friend D"}})
    assert await told([enc()], http) == [("friend", "a friend D", "see you at 8")]


async def test_a_named_room_becomes_the_summary_and_the_sender_prefixes_the_text(
        tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, '[{"body": "hi", "msgtype": "m.text"}]')
    http = server({MEMBER: {"displayname": "a friend D"}, NAME: {"name": "Climbing"}})
    assert await told([enc()], http) == [("friend", "Climbing", "a friend D: hi")]


async def test_a_null_answer_leaves_the_old_notice_with_the_names(tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, "[null]")
    assert await told([enc()]) == [("friend", "friend", "New message")]
    http = server({NAME: {"name": "Climbing"}})
    assert await told([enc()], http) == [("friend", "Climbing", "friend: New message")]


@pytest.mark.parametrize("answer, code", [("not json", 0), ("[]", 0), ('[{"body": "x"}]', 3)])
async def test_a_failed_or_odd_decrypt_never_breaks_the_notice(tmp_path, monkeypatch, answer, code):
    fake_cli(tmp_path, monkeypatch, answer, code)
    assert await told([enc()]) == [("friend", "friend", "New message")]


async def test_a_missing_hai_texting_degrades_to_the_old_notice(monkeypatch):
    monkeypatch.setenv("HAI_DECRYPT_CLI", "/nonexistent/hai-texting")
    assert await told([enc()]) == [("friend", "friend", "New message")]


async def test_a_plain_message_needs_no_decrypt_and_media_is_a_label(monkeypatch):
    monkeypatch.setenv("HAI_DECRYPT_CLI", "/nonexistent/hai-texting")
    text = {"type": "m.room.message", "sender": "@friend:box", "room_id": "!r:box",
            "content": {"msgtype": "m.text", "body": "line one\n  line two"}}
    image = {**text, "content": {"msgtype": "m.image", "body": "IMG_1.jpg"}}
    assert await told([text, image]) == [("friend", "friend", "line one line two"),
                                         ("friend", "friend", "[image]")]


async def test_a_reaction_names_its_key(monkeypatch):
    monkeypatch.setenv("HAI_DECRYPT_CLI", "/nonexistent/hai-texting")
    react = {"type": "m.reaction", "sender": "@friend:box", "room_id": "!r:box",
             "content": {"m.relates_to": {"rel_type": "m.annotation", "event_id": "$m",
                                          "key": "\U0001f44d"}}}
    assert await told([react]) == [("friend", "friend", "reacted \U0001f44d to your message")]


async def test_long_text_is_cut(tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, '[{"body": "' + "a" * 500 + '", "msgtype": "m.text"}]')
    (_, _, body), = await told([enc()])
    assert len(body) == matrix_notify.MAX_CHARS and body.endswith("\u2026")


async def test_only_encrypted_events_are_sent_to_the_decrypter_and_names_are_cached(
        tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, '[{"body": "a", "msgtype": "m.text"}]')
    plain = {"type": "m.room.message", "sender": "@friend:box", "room_id": "!r:box",
             "content": {"msgtype": "m.text", "body": "b"}}
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(404, json={})

    cache = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        out = await matrix_notify.notices(http, "http://hs", [enc(), plain], cache)
    assert [o[2] for o in out] == ["a", "b"]
    assert len(seen) == 2  # one member lookup and one name lookup for both events


async def test_the_gateway_shows_the_text_to_the_cockpit_alone():
    gw = Gateway(config())
    cockpit, surface = _Client(COCKPIT), _Client(SURFACE)
    gw._clients |= {cockpit, surface}
    await inbox_area.announce_message(gw, "friend", "a friend D", "secret words")
    seen = cockpit.queue.get_nowait()["value"]
    assert (seen["summary"], seen["body"]) == ("a friend D", "secret words")
    other = surface.queue.get_nowait()["value"]
    assert (other["summary"], other["body"]) == ("friend", "New message")
    assert "secret words" not in json.dumps(gw.log.replay(gw.translator.session_id))
    # a reconnecting socket is handed the feed: text for the cockpit, none for the rest
    assert "secret words" in json.dumps(gw._resume(COCKPIT))
    assert "secret words" not in json.dumps(gw._resume(SURFACE))
    assert "redacted" not in json.dumps(gw._resume(COCKPIT))


async def test_a_message_read_in_another_client_lets_its_notice_go():
    gw = Gateway(config())
    cockpit = _Client(COCKPIT)
    gw._clients.add(cockpit)
    await inbox_area.announce_message(gw, "friend", "a friend D", "hi", "$e1")
    key = cockpit.queue.get_nowait()["timestamp"]

    def seen():
        return [f["value"] for f in frames(cockpit) if f.get("name") == "notification.seen"]
    await inbox_area.matrix_read(gw, {"$e9"})
    assert seen() == []
    await inbox_area.matrix_read(gw, {"$e1"})
    assert seen() == [{"key": key}]
    await inbox_area.matrix_read(gw, {"$e1"})  # told once
    assert seen() == []


def frames(client):
    out = []
    while not client.queue.empty():
        out.append(client.queue.get_nowait())
    return out


def dots(client):
    return [f["count"] for f in frames(client) if f.get("type") == "matrix.unread"]


async def test_the_dot_is_messages_not_yet_seen_here():
    gw = Gateway(config())
    cockpit = _Client(COCKPIT)
    gw._clients.add(cockpit)
    await inbox_area.announce_message(gw, "friend", "friend", "New message", "$e1")
    await inbox_area.announce_message(gw, "sam", "sam", "New message", "$e2")
    keys = [f["timestamp"] for f in frames(cockpit) if f.get("name") == "notification"]
    assert gw.matrix_unread == 2
    # its row opened in activity: that one is seen
    await gw.notice_seen(cockpit, {"type": "notification.open", "key": keys[0]})
    assert dots(cockpit) == [1]
    # the cockpit merely on screen is not reading a row
    await gw.notice_seen(cockpit, {"type": "notification.seen"})
    assert gw.matrix_unread == 1
    # Messages opened: nothing left unseen until the next message
    await inbox_area.matrix_opened(gw, cockpit)
    assert dots(cockpit) == [0]
    await inbox_area.announce_message(gw, "friend", "friend", "New message", "$e3")
    assert dots(cockpit) == [1]
    await inbox_area.matrix_read(gw, {"$e3"})
    assert dots(cockpit) == [0]


async def test_only_the_cockpit_clears_the_dot():
    gw = Gateway(config())
    await inbox_area.announce_message(gw, "friend", "friend", "New message", "$e1")
    await inbox_area.matrix_opened(gw, _Client(SURFACE))
    assert gw.matrix_unread == 1


async def test_an_unreadable_message_is_the_same_for_everyone():
    gw = Gateway(config())
    cockpit, surface = _Client(COCKPIT), _Client(SURFACE)
    gw._clients |= {cockpit, surface}
    await inbox_area.announce_message(gw, "friend", "friend", "New message")
    assert cockpit.queue.get_nowait() == surface.queue.get_nowait()


async def test_a_slow_decrypter_is_killed_and_the_notice_stays_unread(tmp_path, monkeypatch):
    pidfile = tmp_path / "pid"
    script = tmp_path / "decrypt"
    script.write_text(f"#!/bin/sh\necho $$ > {pidfile}\nexec sleep 30\n")
    script.chmod(0o755)
    monkeypatch.setenv("HAI_DECRYPT_CLI", str(script))
    monkeypatch.setattr(matrix_notify, "DECRYPT_TIMEOUT_S", 0.5)

    assert await matrix_notify.decrypt([enc()]) == [None]

    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


# ---- where a click lands (Cinny's route) -------------------------------------


def test_a_room_in_a_space_routes_through_its_top_space_before_direct():
    parents = {"!r:b": {"!sub:b"}, "!sub:b": {"!top:b"}}
    assert matrix_notify.route("!r:b", "$e", parents, {"!r:b"}) == "/%21top%3Ab/%21r%3Ab/%24e/"


def test_a_direct_room_outside_spaces_is_direct_and_anything_else_home():
    assert matrix_notify.route("!r:b", "$e", {}, {"!r:b"}) == "/direct/%21r%3Ab/%24e/"
    assert matrix_notify.route("!r:b", "$e", {}, set()) == "/home/%21r%3Ab/%24e/"
    assert matrix_notify.route("!r:b", "", {}, set()) == "/home/%21r%3Ab/"


def test_a_space_cycle_still_ends():
    parents = {"!r:b": {"!a:b"}, "!a:b": {"!c:b"}, "!c:b": {"!a:b"}}
    assert matrix_notify.route("!r:b", "", parents, set()) == "/%21c%3Ab/%21r%3Ab/"


def test_a_reaction_lands_on_the_message_it_reacts_to():
    react = {"type": "m.reaction", "event_id": "$r",
             "content": {"m.relates_to": {"rel_type": "m.annotation", "event_id": "$m"}}}
    assert matrix_notify.target(react) == "$m"
    assert matrix_notify.target({"type": "m.room.encrypted", "event_id": "$x",
                                 "content": {"m.relates_to": {"event_id": "$y"}}}) == "$x"


def homeserver(rooms, spaces, children, direct, room_rules=()):
    """joined_rooms, create types, space state, m.direct and room push rules, as a server
    answers them."""
    base = "/_matrix/client/v3"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"{base}/joined_rooms":
            return httpx.Response(200, json={"joined_rooms": rooms})
        for room in rooms:
            if path == f"{base}/rooms/{room}/state/m.room.create":
                return httpx.Response(200, json={"type": "m.space"} if room in spaces else {})
            if path == f"{base}/rooms/{room}/state":
                return httpx.Response(200, json=[
                    {"type": "m.space.child", "state_key": c, "content": {"via": ["b"]}}
                    for c in children.get(room, [])] + [
                    {"type": "m.space.child", "state_key": "!gone:b", "content": {}}])
        if path == f"{base}/user/{ME}/account_data/m.direct":
            return httpx.Response(200, json=direct)
        if path == f"{base}/pushrules/":
            return httpx.Response(200, json={"global": {"room": list(room_rules)}})
        return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_where_reads_spaces_and_m_direct_from_the_server():
    events = [{"room_id": r, "event_id": "$e"} for r in ("!wa:b", "!dm:b", "!gone:b", "!x:b")]
    async with homeserver(["!sp:b", "!wa:b", "!dm:b", "!x:b"], {"!sp:b"},
                          {"!sp:b": ["!wa:b"]}, {"@friend:b": ["!dm:b"]}) as http:
        got = await matrix_notify.where(http, "http://hs", ME, events, {})
    assert [p for p, _ in got] == ["/%21sp%3Ab/%21wa%3Ab/%24e/", "/direct/%21dm%3Ab/%24e/",
                                   "/home/%21gone%3Ab/%24e/", "/home/%21x%3Ab/%24e/"]


async def test_where_says_nothing_when_the_server_cannot_answer():
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _r: httpx.Response(500, text="no"))) as http:
        got = await matrix_notify.where(http, "http://hs", ME, [{"room_id": "!r:b"}], {})
    assert got == [("", False)]  # a failed lookup silences nothing


async def test_the_route_reaches_the_cockpit_alone():
    gw = Gateway(config())
    cockpit, surface = _Client(COCKPIT), _Client(SURFACE)
    gw._clients |= {cockpit, surface}
    await inbox_area.announce_message(
        gw, "friend", "friend", "New message", "$e1", "/home/%21r%3Ab/%24e1/")
    assert cockpit.queue.get_nowait()["value"]["cinny"] == "/home/%21r%3Ab/%24e1/"
    assert "cinny" not in surface.queue.get_nowait()["value"]
    assert "%21r%3Ab" not in json.dumps(gw.log.replay(gw.translator.session_id))


def rule(room, actions, enabled=True):
    return {"rule_id": room, "actions": actions, "enabled": enabled}


async def test_which_messages_are_quiet():
    """A direct chat pops up; a group is quiet, unless set to All Messages; a muted one is quiet."""
    rooms = ["!dm:b", "!group:b", "!loud:b", "!muted:b"]
    events = [{"room_id": r, "event_id": "$e"} for r in rooms]
    rules = [rule("!loud:b", ["notify"]), rule("!muted:b", []), rule("!off:b", ["notify"], False)]
    async with homeserver(rooms, set(), {}, {"@friend:b": ["!dm:b"]}, rules) as http:
        got = await matrix_notify.where(http, "http://hs", ME, events, {})
    assert [q for _, q in got] == [False, True, False, True]


async def test_a_disabled_all_messages_rule_does_not_make_a_group_loud():
    async with homeserver(["!off:b"], set(), {}, {}, [rule("!off:b", ["notify"], False)]) as h:
        got = await matrix_notify.where(h, "http://hs", ME, [{"room_id": "!off:b"}], {})
    assert [q for _, q in got] == [True]


async def test_a_quiet_message_reaches_the_event_and_its_redacted_twin():
    gw = Gateway(config())
    cockpit, surface = _Client(COCKPIT), _Client(SURFACE)
    gw._clients |= {cockpit, surface}
    await inbox_area.announce_message(gw, "friend", "Team", "friend: secret", "$e1", "", True)
    assert cockpit.queue.get_nowait()["value"]["quiet"] is True
    assert surface.queue.get_nowait()["value"]["quiet"] is True
    cockpit.queue.get_nowait()  # the unread count
    assert cockpit.queue.get_nowait() == {"type": "inbox.changed", "waiting": 1}
    await inbox_area.announce_message(gw, "friend", "a friend D", "hello", "$e2", "", False)
    assert "quiet" not in cockpit.queue.get_nowait()["value"]


def test_a_route_gives_its_room_back():
    for head in ({"!r:box": {"!space:box"}}, {}):
        path = matrix_notify.route("!r:box", "$e1", head, {"!r:box"})
        assert matrix_notify.room_of(path) == "!r:box"
    assert matrix_notify.room_of("") == ""


@pytest.fixture
def room(tmp_path, monkeypatch):
    """A bridged chat on a fake server, newest event first as /messages answers."""
    (tmp_path / "matrix-owner-token").write_text("tok")
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(tmp_path))
    chunk = [
        {"type": "m.room.encrypted", "sender": "@signal_ana:box", "origin_server_ts": 5000,
         "content": {}},  # one the bridge's keys cannot open
        {"type": "m.room.message", "sender": "@signal_ana:box", "origin_server_ts": 4000,
         "content": {"msgtype": "m.text", "body": "* see you at 8",
                     "m.relates_to": {"rel_type": "m.replace", "event_id": "$x"}}},
        {"type": "m.reaction", "sender": ME, "origin_server_ts": 3500,
         "content": {"m.relates_to": {"rel_type": "m.annotation", "key": "👍"}}},
        {"type": "m.room.encrypted", "sender": ME, "origin_server_ts": 3000, "content": {}},
        {"type": "m.room.member", "sender": ME, "origin_server_ts": 2500, "content": {}},
        {"type": "m.room.message", "sender": "@signal_ana:box", "origin_server_ts": 2000,
         "content": {"msgtype": "m.text", "body": "dinner\n Friday?"}},
    ]
    names = {"@signal_ana:box": "Ana"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/whoami"):
            return httpx.Response(200, json={"user_id": ME})
        if path.endswith("/messages"):
            assert request.url.params["dir"] == "b"
            return httpx.Response(200, json={"chunk": chunk})
        if "/state/m.room.member/" in path:
            who = path.rsplit("/", 1)[1]
            return httpx.Response(200, json={"displayname": names[who]}) if who in names \
                else httpx.Response(404, json={"errcode": "M_NOT_FOUND"})
        return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


async def test_history_reads_both_sides_of_a_bridged_chat(room, tmp_path, monkeypatch):
    # The two encrypted events, oldest first: the owner's reply opens, the last does not.
    fake_cli(tmp_path, monkeypatch, '[{"body": "yes, 7?", "msgtype": "m.text"}, null]')

    got = await matrix_notify.history("!r:box")

    # Edits, reactions, membership and what no key opens are not messages.
    assert got == [{"at": 2.0, "text": "dinner Friday?", "who": "Ana"},
                   {"at": 3.0, "text": "yes, 7?", "who": "alex", "from_me": True}]
    assert await matrix_notify.history("!r:box", limit=1) == got[-1:]


async def test_history_is_empty_when_it_cannot_be_read(room, tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, "not json", code=1)
    plain = await matrix_notify.history("!r:box")
    assert [m["text"] for m in plain] == ["dinner Friday?"]
    assert await matrix_notify.history("") == []
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(tmp_path / "nowhere"))
    assert await matrix_notify.history("!r:box") == []


@pytest.fixture
def chats(tmp_path, monkeypatch):
    """Five rooms: a Signal DM, a Signal group, a WhatsApp DM, and two Signal chats
    answering to one name."""
    (tmp_path / "matrix-owner-token").write_text("tok")
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(tmp_path))
    rooms = {
        "!dm:box": ({ME: {}, "@signal_1:box": {"display_name": "Ana Silva"},
                     "@signalbot:box": {}}, None),
        "!group:box": ({ME: {}, "@signal_1:box": {}, "@signal_2:box": {}}, "Book club"),
        "!wa:box": ({ME: {}, "@whatsapp_1:box": {"display_name": "Bo"}}, None),
        "!twin1:box": ({ME: {}, "@signal_3:box": {"display_name": "Sam"}}, None),
        "!twin2:box": ({ME: {}, "@signal_4:box": {"display_name": "Sam"}}, None),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/whoami"):
            return httpx.Response(200, json={"user_id": ME})
        if path.endswith("/joined_rooms"):
            return httpx.Response(200, json={"joined_rooms": list(rooms)})
        for room, (members, name) in rooms.items():
            if f"/rooms/{room}/joined_members" in path:
                return httpx.Response(200, json={"joined": members})
            if f"/rooms/{room}/state/m.room.name" in path and name:
                return httpx.Response(200, json={"name": name})
        if path.endswith("/pushrules/"):
            return httpx.Response(200, json={"global": {"room": []}})
        return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


async def test_a_desktop_notifications_chat_is_found_in_messages_by_name(chats):
    assert matrix_notify.room_of(await matrix_notify.find_chat("signal", "ana  silva")) \
        == "!dm:box"
    assert matrix_notify.room_of(await matrix_notify.find_chat("signal", "Book club")) \
        == "!group:box"
    # Another bridge's chat, an ambiguous name, an unknown one: nothing.
    assert await matrix_notify.find_chat("signal", "Bo") == ""
    assert await matrix_notify.find_chat("signal", "Sam") == ""
    assert await matrix_notify.find_chat("signal", "Nobody") == ""


async def test_a_receipt_after_a_restart_still_lets_the_old_notice_go(tmp_path):
    first = Gateway(config())
    cockpit = _Client(COCKPIT)
    first._clients.add(cockpit)
    await inbox_area.announce_message(first, "friend", "a friend D", "hi", "$old")
    key = cockpit.queue.get_nowait()["timestamp"]

    second = Gateway(config())  # the restart: same state dir, new process
    fresh = _Client(COCKPIT)
    second._clients.add(fresh)
    await inbox_area.matrix_read(second, {"$old"})
    assert [f["value"] for f in frames(fresh) if f.get("name") == "notification.seen"] == [
        {"key": key}]
    assert "$old" not in Gateway(config())._matrix_notices  # and it stays told


async def test_the_notice_map_is_pruned_and_a_corrupt_file_starts_empty(tmp_path):
    gw = Gateway(config())
    now = time.time()
    gw._matrix_notices = {"$ancient": now - inbox_area.NOTICE_KEEP_S - 10, "$new": now}
    inbox_area._save_notices(gw)
    assert list(Gateway(config())._matrix_notices) == ["$new"]
    gw._matrix_notices = {f"$e{i}": now - i for i in range(inbox_area.NOTICE_KEEP + 5)}
    inbox_area._save_notices(gw)
    kept = Gateway(config())._matrix_notices
    assert len(kept) == inbox_area.NOTICE_KEEP and "$e0" in kept and "$e504" not in kept
    gw._notices_path.write_text("{not json")
    assert Gateway(config())._matrix_notices == {}


def _n(room, ts, read, sender="@ana:box", kind="m.room.message"):
    return {"room_id": room, "ts": ts, "read": read,
            "event": {"type": kind, "sender": sender, "event_id": f"${room}{ts}"}}


def test_a_room_whose_newest_message_is_read_is_read():
    got = {"notifications": [_n("!a", 5, True), _n("!b", 9, False), _n("!b", 3, True),
                             _n("!c", 7, False, sender="@friend:box"), _n("!c", 2, True)]}
    assert got["notifications"]
    # !b: newest unread beats an older read; !c: the owner's own message is ignored
    assert matrix_notify.read_rooms(got, "@friend:box") == {"!a", "!c"}


def test_no_notifications_read_no_rooms():
    assert matrix_notify.read_rooms({}) == set()
    assert matrix_notify.read_rooms({"notifications": []}) == set()


async def test_a_failure_after_the_poll_loses_no_message_and_saves_no_watermark(
        served, monkeypatch):
    """The server answers /notifications, then a lookup fails: the next tick tells it."""
    real, calls = matrix_notify.to_owner, []

    async def flaky(http, base, owner, event):
        calls.append(event["event_id"])
        if len(calls) == 1:
            raise httpx.ReadError("dropped")
        return await real(http, base, owner, event)

    monkeypatch.setattr(matrix_notify, "to_owner", flaky)
    matrix_notify.save_watermark(10)
    served["notes"] = [n(20, "@sam:box"), n(10)]
    said, saved = [], []

    async def on_message(who, summary, body, event_id, path, quiet):
        saved.append(matrix_notify.load_watermark())  # what the disk held as it was told
        said.append(event_id)

    async def nothing(*_):
        pass

    task = asyncio.create_task(matrix_notify.run(on_message, nothing))
    await asyncio.sleep(0.2)
    task.cancel()
    assert said == ["$e20"] and saved == [10]
    assert matrix_notify.load_watermark() == 20


@pytest.fixture
def replies(tmp_path, monkeypatch):
    """A fake server holding a hit that quotes `$q`, and one that quotes nothing."""
    (tmp_path / "matrix-owner-token").write_text("tok")
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(tmp_path))
    events = {
        # The relation stays in the clear on an encrypted event.
        "$hit": {"type": "m.room.encrypted", "sender": ME,
                 "content": {"m.relates_to": {"m.in_reply_to": {"event_id": "$q"}}}},
        "$plain": {"type": "m.room.message", "sender": ME,
                   "content": {"msgtype": "m.text", "body": "@jarvis hi"}},
        "$q": {"type": "m.room.encrypted", "sender": "@signal_ana:box", "content": {}},
        "$mine": {"type": "m.room.message", "sender": ME,
                  "content": {"msgtype": "m.text", "body": "Jarvis: opened the tab hai-claude-3"}},
        "$tomine": {"type": "m.room.message", "sender": ME,
                    "content": {"msgtype": "m.text", "body": "@jarvis what did it say",
                                "m.relates_to": {"m.in_reply_to": {"event_id": "$mine"}}}},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/whoami"):
            return httpx.Response(200, json={"user_id": ME})
        if "/event/" in path:
            got = events.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=got) if got else httpx.Response(404, json={})
        if "/state/m.room.member/" in path:
            return httpx.Response(200, json={"displayname": "Ana"}) if path.endswith("ana:box") \
                else httpx.Response(404, json={"errcode": "M_NOT_FOUND"})
        return httpx.Response(404, json={"errcode": "M_NOT_FOUND"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


async def test_quoted_reads_the_message_a_reply_quotes(replies, tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, '[{"body": "see you\\n at 8", "msgtype": "m.text"}]')
    assert await matrix_notify.quoted("!r:box", "$hit") == {"text": "see you at 8", "who": "Ana",
                                                                "id": "$q"}
    assert await matrix_notify.quoted("!r:box", "$tomine") == {
        "text": "Jarvis: opened the tab hai-claude-3", "who": "alex", "id": "$mine", "from_me": True}


async def test_quoted_is_none_with_no_quote_or_nothing_readable(replies, tmp_path, monkeypatch):
    assert await matrix_notify.quoted("!r:box", "$plain") is None
    assert await matrix_notify.quoted("!r:box", "$gone") is None
    fake_cli(tmp_path, monkeypatch, "[null]")  # the keys cannot open the quoted message
    assert await matrix_notify.quoted("!r:box", "$hit") is None


def test_a_bridged_network_is_its_ghosts_prefix_and_only_one():
    assert matrix_notify.bridged_network(["@me:box", "@whatsapp_32470:box"]) == "whatsapp"
    assert matrix_notify.bridged_network(["@me:box", "@whatsappbot:box"]) == ""  # the bot's room
    assert matrix_notify.bridged_network(["@me:box", "@friend:box"]) == ""  # Matrix-only
    assert matrix_notify.bridged_network(["@whatsapp_1:box", "@signal_2:box"]) == ""


async def test_active_rooms_are_the_bridged_chats_since_newest_first(tmp_path, monkeypatch):
    (tmp_path / "matrix-owner-token").write_text("tok")
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(tmp_path))
    since = 1_000_000.0

    def last(ts):
        return {"timeline": {"events": [{"type": "m.room.encrypted", "origin_server_ts": ts}]}}

    rooms = {"!old:box": last(since * 1000 - 1), "!wa:box": last(since * 1000 + 5),
             "!sig:box": last(since * 1000 + 9), "!bot:box": last(since * 1000 + 7),
             "!empty:box": {"timeline": {"events": []}}}
    members = {"!old:box": ["@whatsapp_9:box"], "!wa:box": ["@me:box", "@whatsapp_1:box"],
               "!sig:box": ["@me:box", "@signal_2:box"], "!bot:box": ["@me:box", "@whatsappbot:box"]}
    asked = []

    def handler(request):
        path = request.url.path
        if path.endswith("/sync"):
            assert json.loads(request.url.params["filter"])["room"]["timeline"]["limit"] == 1
            return httpx.Response(200, json={"rooms": {"join": rooms}})
        room = path.split("/rooms/")[1].split("/")[0].replace("%21", "!").replace("%3A", ":")
        asked.append(room)
        return httpx.Response(200, json={"joined": {u: {} for u in members[room]}})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    got = await matrix_notify.active_rooms(since)
    assert got == [("signal", "!sig:box"), ("whatsapp", "!wa:box")]
    assert "!old:box" not in asked and "!empty:box" not in asked  # only active rooms' members

from __future__ import annotations

import asyncio
import json

import pytest
from websockets.asyncio.client import connect

from surface import chats, research, talks
from surface.agui import EventType as AG
from surface.config import Config
from surface.gateway import Gateway
from tests.fakes import chat_source, chunk

TOKEN = "cockpit-secret"
# Taken at import, before conftest's autouse fixture swaps talks_dir for a tmp one.
REAL_TALKS_DIR = talks.talks_dir


def test_save_list_load_round_trip():
    messages = [{"id": "u1", "role": "user", "content": "plan  the\nweek"},
                {"id": "a1", "role": "assistant", "content": "sure"}]
    talks.save("0123456789ab", messages)
    talks.save("ba9876543210", [])  # an empty talk is never written
    listing = talks.listing()["talks"]
    assert [r["id"] for r in listing] == ["0123456789ab"]
    assert listing[0]["title"] == "plan the week"
    assert listing[0]["count"] == 2
    assert talks.load("0123456789ab")["messages"] == messages


def test_a_shared_folder_takes_the_talks_saved_before_it(tmp_path, monkeypatch):
    local = tmp_path / "xdg" / "pronis" / "talks"
    local.mkdir(parents=True)
    (local / "0123456789ab.json").write_text("{}")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("PRONIS_TALKS_DIR", str(tmp_path / "shared"))
    assert REAL_TALKS_DIR() == tmp_path / "shared"
    assert (tmp_path / "shared" / "0123456789ab.json").read_text() == "{}"
    assert list(local.iterdir()) == []


def test_a_metadata_only_save_keeps_the_talk_where_it_was_listed():
    """Live, 2026-11-14: opening an unread talk saved `unread: False` as updated now,
    so the talk jumped to the top of the list."""
    talks.save("aaaaaaaaaaaa", [{"id": "u1", "role": "user", "content": "older"}], {"unread": True})
    talks.save("bbbbbbbbbbbb", [{"id": "u2", "role": "user", "content": "newer"}])
    before = talks.listing()["talks"]
    assert [t["id"] for t in before] == ["bbbbbbbbbbbb", "aaaaaaaaaaaa"]
    talks.save("aaaaaaaaaaaa", talks.load("aaaaaaaaaaaa")["messages"], {"unread": False})
    after = talks.listing()["talks"]
    assert [t["id"] for t in after] == ["bbbbbbbbbbbb", "aaaaaaaaaaaa"]
    assert after[1]["updated"] == before[1]["updated"]
    assert after[1]["unread"] is False
    talks.save("aaaaaaaaaaaa", [*talks.load("aaaaaaaaaaaa")["messages"],
                                {"role": "note", "content": "research run ended"}])
    assert talks.listing()["talks"][1]["updated"] == before[1]["updated"]
    talks.save("aaaaaaaaaaaa", [*talks.load("aaaaaaaaaaaa")["messages"],
                                {"id": "a1", "role": "assistant", "content": "a reply"}])
    assert [t["id"] for t in talks.listing()["talks"]] == ["aaaaaaaaaaaa", "bbbbbbbbbbbb"]


def test_a_sync_conflict_copy_is_not_listed():
    talks.save("0123456789ab", [{"id": "u1", "role": "user", "content": "hi"}])
    original = talks.talks_dir() / "0123456789ab.json"
    conflict = original.with_name("0123456789ab.sync-conflict-20261021-194100-ABCDEFG.json")
    conflict.write_text(original.read_text())
    assert [r["id"] for r in talks.listing()["talks"]] == ["0123456789ab"]


def test_one_unreadable_talk_is_skipped_and_logged_not_the_whole_list(caplog):
    talks.save("0123456789ab", [{"id": "u1", "role": "user", "content": "hi"}])
    (talks.talks_dir() / "ba9876543210.json").write_text('{"id": "ba98765')
    (talks.talks_dir() / "aaaaaaaaaaaa.json").write_text("{}")
    with caplog.at_level("ERROR"):
        assert [r["id"] for r in talks.listing()["talks"]] == ["0123456789ab"]
    assert "ba9876543210.json" in caplog.text and "aaaaaaaaaaaa.json" in caplog.text


@pytest.mark.parametrize(
    "bad", ["../../etc/passwd", "", "0123456789AB", "x" * 12, "0123456789ab\n"]
)
def test_an_id_off_the_socket_never_becomes_a_path(bad):
    with pytest.raises(ValueError):
        talks.load(bad)


async def recv_until(ws, match, limit=60):
    for _ in range(limit):
        ev = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if match(ev):
            return ev
    raise AssertionError("never matched")


async def switched(ws):
    """The broadcast snapshot and the private answer, in whichever order they land:
    one rides the client's send queue, the other goes straight to the socket."""
    snapshot = answer = None
    for _ in range(60):
        ev = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if ev["type"] == AG.MESSAGES_SNAPSHOT:
            snapshot = ev
        elif ev["type"] == AG.CUSTOM and ev.get("name") == "talk.list":
            answer = ev["value"]
        if snapshot and answer:
            return snapshot, answer
    raise AssertionError("never saw both")


def is_custom(name):
    return lambda ev: ev["type"] == AG.CUSTOM and ev.get("name") == name


@pytest.fixture
async def gateway_url():
    gateway = Gateway(
        Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
               host="127.0.0.1", port=0),
        chat=chat_source([chunk("chatcmpl-t"), chunk("chatcmpl-t", content="hello"),
                          chunk("chatcmpl-t", finish="stop")]),
    )
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


async def test_new_talk_saves_the_old_one_and_open_brings_it_back(gateway_url):
    async with connect(gateway_url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "chat",
                                  "messages": [{"role": "user", "content": "first talk"}]}))
        await recv_until(ws, lambda ev: ev["type"] == AG.TEXT_MESSAGE_END
                         and ev["messageId"] != "" and "user" not in ev["messageId"])

        await ws.send(json.dumps({"type": "talk.new"}))
        fresh, listed = await switched(ws)
        assert fresh["messages"] == []
        # The new talk has no file yet and is still listed, on top, as the current one.
        assert [t["title"] for t in listed["talks"]] == ["New talk", "first talk"]
        assert listed["talks"][0]["id"] == listed["current"]
        old_id = listed["talks"][1]["id"]
        assert listed["current"] != old_id

        await ws.send(json.dumps({"type": "talk.open", "id": old_id}))
        back, listed = await switched(ws)
        assert [(m["role"], m["content"]) for m in back["messages"]] == [
            ("user", "first talk"), ("assistant", "hello")]
        assert listed["current"] == old_id


async def test_a_talk_opened_during_an_answer_is_read_and_the_live_thread_stays():
    released = asyncio.Event()

    async def slow(request, agent=False):
        await released.wait()
        for frame in [chunk("chatcmpl-s"), chunk("chatcmpl-s", content="late"),
                      chunk("chatcmpl-s", finish="stop")]:
            yield frame

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0), chat=slow)
    talks.save("0123456789ab", [{"role": "user", "content": "older question"}])
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}) as ws:
            await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "chat", "messages": [{"role": "user", "content": "now"}]}))
            await recv_until(ws, lambda ev: ev["type"] == AG.TEXT_MESSAGE_END)
            live = gateway._talk_id
            # The model has not said a word: no message is open, as in a minute's prompt read.
            assert not gateway.state.replying()

            await ws.send(json.dumps({"type": "talk.open", "id": "0123456789ab"}))
            shown = await recv_until(ws, lambda ev: ev.get("name") == "talk.list")
            assert shown["value"]["view"]["id"] == "0123456789ab"
            assert [m["content"] for m in shown["value"]["view"]["messages"]] == ["older question"]
            assert shown["value"]["current"] == live and gateway._talk_id == live
            assert gateway.state.messages[-1]["content"] == "now"

            await ws.send(json.dumps({"type": "talk.new"}))
            refused = await recv_until(ws, lambda ev: ev.get("name") == "talk.list")
            assert "a reply is still coming" in refused["value"]["error"]

            released.set()
            await recv_until(ws, lambda ev: ev["type"] == AG.TEXT_MESSAGE_END
                             and "user" not in ev["messageId"])
            await recv_until(ws, lambda ev: ev["type"] == AG.STATE_DELTA
                             and any(p["path"] == "/chat_turn" and not p["value"] for p in ev["delta"]))

            await ws.send(json.dumps({"type": "talk.open", "id": "0123456789ab"}))
            back, listed = await switched(ws)
            assert [m["content"] for m in back["messages"]] == ["older question"]
            assert listed["current"] == "0123456789ab" and "view" not in listed
    assert [m["content"] for m in talks.load(live)["messages"]] == ["now", "late"]


async def _research_during_a_turn(monkeypatch, outcome, *, where=None, switch=False):
    """A turn starts a run as the engine's tool does; the run ends after the turn, maybe
    with another talk live. Returns the talk's id."""
    released, ended = asyncio.Event(), asyncio.Event()

    async def run(question, **kw):
        await released.wait()
        ended.set()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def turn(request, agent=False):
        await ended_turn.wait()
        for frame in [chunk("c"), chunk("c", content="Researching ..."), chunk("c", finish="stop")]:
            yield frame

    ended_turn = asyncio.Event()
    monkeypatch.setattr(research, "run", run)
    tokens = {"cockpit": TOKEN, "gateway": "engine-secret"}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0), chat=turn)
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        url = f"ws://127.0.0.1:{port}"
        async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as page, \
                connect(url, additional_headers={"x-pronis-token": "engine-secret"},
                        # never read: a full queue stops it reading the close, a 10 s wait
                        max_queue=None) as tool:
            await recv_until(page, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
            await page.send(json.dumps({"type": "chat", "messages": [{"role": "user", "content": "look"}]}))
            await recv_until(page, lambda ev: ev["type"] == AG.TEXT_MESSAGE_END)
            talk = gateway._talk_id
            await tool.send(json.dumps({"type": "research.run", "question": "why", "where": where}))
            await recv_until(page, lambda ev: ev.get("name") == "research.started")
            ended_turn.set()
            await recv_until(page, lambda ev: ev["type"] == AG.STATE_DELTA and any(
                p["path"] == "/chat_turn" and not p["value"] for p in ev["delta"]))
            if switch:
                await page.send(json.dumps({"type": "talk.new"}))
                await switched(page)
            released.set()
            await asyncio.wait_for(gateway._research_task, 5)
            shown = None if switch or not isinstance(outcome, Exception) else await recv_until(
                page, lambda ev: ev.get("name") == "talk.note")
        return talk, shown


@pytest.mark.parametrize("switch", [False, True])
async def test_a_failed_run_is_noted_in_the_talk_that_started_it(monkeypatch, switch):
    talk, shown = await _research_during_a_turn(monkeypatch, RuntimeError("no sources were found"),
                                                switch=switch)
    notes = [m for m in talks.load(talk)["messages"] if m["role"] == "note"]
    assert [m["content"] for m in notes] == ["Research failed: no sources were found"]
    assert switch or shown["value"]["text"] == notes[0]["content"]


async def test_a_finished_run_answers_in_the_talk_that_asked(monkeypatch):
    # The tool's reply ended the turn on "started", so the answer is the run's to give: a
    # reply the next turn carries to the model, never a line the model cannot see.
    talk, _ = await _research_during_a_turn(monkeypatch, {
        "title": "Why", "sources": ["a", "b"], "dropped": ["c"], "slug": "why",
        "digest": "Rayleigh scattering.",
        "claims": [{"text": "Blue scatters most.", "url": "https://a.example", "quote": "q"},
                   {"text": "No link here.", "url": "", "quote": ""}]})
    last = talks.load(talk)["messages"][-1]
    assert last["role"] == "assistant" and last["id"].startswith("research-")
    assert last["content"] == (
        "Rayleigh scattering.\n\n"
        "1. Blue scatters most. ([source](https://a.example))\n"
        "2. No link here.\n\n"
        "Why (2 sources, 1 left out, the model took too long). The whole page is in the"
        " Research panel.")


async def test_a_finished_run_with_nothing_to_say_is_still_noted(monkeypatch):
    talk, _ = await _research_during_a_turn(monkeypatch, {
        "title": "Why", "sources": [], "slug": "why"})
    assert talks.load(talk)["messages"][-1] == {
        "role": "note", "content": "Research finished: Why (0 sources)."}


async def test_a_private_run_keeps_its_error_out_of_the_talk(monkeypatch):
    talk, _ = await _research_during_a_turn(monkeypatch, RuntimeError("the vault says: a secret"),
                                            where=["vault"])
    note = talks.load(talk)["messages"][-1]
    assert note["role"] == "note" and "secret" not in note["content"]


async def test_a_run_started_from_the_panel_adds_nothing_to_a_talk(monkeypatch):
    async def run(question, **kw):
        return {"title": "Why", "sources": []}

    monkeypatch.setattr(research, "run", run)
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0),
                      chat=chat_source([chunk("c")]))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": TOKEN}) as ws:
            await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "research.run", "question": "why"}))
            await recv_until(ws, lambda ev: ev.get("name") == "research.done")
    assert gateway.state.messages == []


async def barrier(ws):
    """Wait until the gateway has handled every frame sent on `ws`: one socket's frames are
    handled in order, so a refusal answers only after the frames before it."""
    await ws.send(json.dumps({"type": "talk.delete"}))
    await recv_until(ws, is_custom("refused"))


async def _code_run_during_a_turn(*, switch=False, started=True, jarvis=False):
    """A turn's `code` tool starts a lane run as the engine's plugin does; the run ends after
    the turn, maybe with another talk live. Returns the talk's id and the live thread's messages."""
    ended_turn = asyncio.Event()

    async def turn(request, agent=False):
        await ended_turn.wait()
        for frame in [chunk("c"), chunk("c", content="Started the run."), chunk("c", finish="stop")]:
            yield frame

    tokens = {"cockpit": TOKEN, "gateway": "engine-secret"}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0), chat=turn)
    saved = chats.snapshot()
    if jarvis:  # an @jarvis hit is still writing that talk, as the Messages addon would say
        chats.register(jarvis_running=lambda talk_id="": talk_id in ("", "aaaaaaaaaaaa"))
    try:
        async with gateway.serve() as server:
            port = next(iter(server.sockets)).getsockname()[1]
            url = f"ws://127.0.0.1:{port}"
            async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as page, \
                    connect(url, additional_headers={"x-pronis-token": "engine-secret"},
                        # never read: a full queue stops it reading the close, a 10 s wait
                        max_queue=None) as tool:
                await recv_until(page, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
                await page.send(json.dumps({"type": "chat", "messages": [{"role": "user", "content": "fix it"}]}))
                await recv_until(page, lambda ev: ev["type"] == AG.TEXT_MESSAGE_END)
                talk = gateway._talk_id
                if started:
                    await tool.send(json.dumps({"type": "code.started", "run": "r1"}))
                await barrier(tool)
                ended_turn.set()
                await recv_until(page, lambda ev: ev["type"] == AG.STATE_DELTA and any(
                    p["path"] == "/chat_turn" and not p["value"] for p in ev["delta"]))
                if switch:
                    await page.send(json.dumps({"type": "talk.new"}))
                    await switched(page)
                await tool.send(json.dumps({"type": "code.ended", "run": "r1",
                                            "title": "Coding run finished — 1/1 levels",
                                            "body": "Fixed.\n\nThe work is on branch hai-coder/x of /repo."}))
                await barrier(tool)
                shown = list(gateway.state.messages)
    finally:
        chats.restore(saved)
    return talk, shown


REPORT = "Coding run finished — 1/1 levels.\n\nFixed.\n\nThe work is on branch hai-coder/x of /repo."


async def test_a_finished_code_run_answers_in_the_live_talk_the_model_reads():
    talk, shown = await _code_run_during_a_turn()
    last = talks.load(talk)["messages"][-1]
    assert (last["role"], last["content"]) == ("assistant", REPORT)
    assert shown[-1]["content"] == REPORT


async def test_a_code_run_ending_after_a_switch_lands_unread_in_its_own_talk():
    talk, shown = await _code_run_during_a_turn(switch=True)
    saved = talks.load(talk)
    assert (saved["messages"][-1]["role"], saved["messages"][-1]["content"]) == ("assistant", REPORT)
    assert saved["unread"] is True
    assert all(m.get("content") != REPORT for m in shown)


@pytest.mark.parametrize("case", ["never started", "jarvis beside it"])
async def test_a_code_run_with_no_known_talk_adds_nothing(case):
    talk, _ = await _code_run_during_a_turn(started=case != "never started",
                                            jarvis=case == "jarvis beside it")
    assert all(m.get("content") != REPORT for m in talks.load(talk)["messages"])


async def test_opening_talks_keeps_their_order(gateway_url):
    """Live, 2026-11-03: each click re-saved the talk left behind as updated now,
    so the list reshuffled under the owner's pointer."""
    old = [{"id": "u1", "role": "user", "content": "older"}]
    new = [{"id": "u2", "role": "user", "content": "newer"}]
    talks.save("aaaaaaaaaaaa", old)
    talks.save("bbbbbbbbbbbb", new)
    before = [t["id"] for t in talks.listing()["talks"]]
    assert before == ["bbbbbbbbbbbb", "aaaaaaaaaaaa"]
    async with connect(gateway_url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
        for talk_id in ("aaaaaaaaaaaa", "bbbbbbbbbbbb", "aaaaaaaaaaaa"):
            await ws.send(json.dumps({"type": "talk.open", "id": talk_id}))
            _, listed = await switched(ws)
            assert [t["id"] for t in listed["talks"]] == before


async def test_a_question_is_saved_before_its_reply_ends():
    """Live, 2026-11-03: a restart while the reply was still coming lost the
    owner's question, because the talk was written only once the reply ended."""
    async def never_answers(request: dict, **_):
        await asyncio.Event().wait()
        yield {}

    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0),
                      chat=never_answers)
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
            await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "chat", "messages": [
                {"role": "user", "content": "what is the sync situation?"}]}))
            await recv_until(ws, lambda ev: ev["type"] == AG.TEXT_MESSAGE_END)
            saved = talks.load(gateway._talk_id)["messages"]
    assert [(m["role"], m["content"]) for m in saved] == [
        ("user", "what is the sync situation?")]


async def test_delete_trashes_a_past_talk_and_the_one_on_screen(
        gateway_url, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    talks.save("aaaaaaaaaaaa", [{"id": "u1", "role": "user", "content": "old"}])
    async with connect(gateway_url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "talk.delete", "id": "aaaaaaaaaaaa"}))
        listed = (await recv_until(ws, is_custom("talk.list")))["value"]
        assert [t["id"] for t in listed["talks"]] == [listed["current"]]
        # Moved, never unlinked: the file manager's Trash can put it back.
        trash = tmp_path / "data" / "Trash"
        assert json.loads((trash / "files" / "aaaaaaaaaaaa.json").read_text())["title"] == "old"
        assert (trash / "info" / "aaaaaaaaaaaa.json.trashinfo").exists()

        # The talk on screen: a new empty one takes its place on every page, then it goes.
        await ws.send(json.dumps({"type": "chat",
                                  "messages": [{"role": "user", "content": "on screen"}]}))
        await recv_until(ws, lambda ev: ev["type"] == AG.TEXT_MESSAGE_END
                         and ev["messageId"] != "" and "user" not in ev["messageId"])
        shown = listed["current"]
        await ws.send(json.dumps({"type": "talk.delete", "id": shown}))
        snapshot, after = await switched(ws)
        assert snapshot["messages"] == []
        assert "error" not in after
        assert after["current"] != shown
        assert [t["id"] for t in after["talks"]] == [after["current"]]
        assert (trash / "files" / f"{shown}.json").exists()


@pytest.mark.parametrize("message", [{"type": "talk.list"}, {"type": "talk.new"},
                                     {"type": "talk.open", "id": "0123456789ab"},
                                     {"type": "talk.delete", "id": "0123456789ab"}])
async def test_a_coding_agent_neither_reads_nor_switches_the_talks(gateway_url, message):
    async with connect(gateway_url,
                       additional_headers={"x-pronis-token": "surface-secret"}) as ws:
        await recv_until(ws, lambda ev: ev["type"] == AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps(message))
        answer = await recv_until(ws, is_custom("refused"))
    assert "may not send" in answer["value"]["error"]


def _quiet_gateway(said=True):
    from surface.gateway import _Client
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0))
    # A whole number: a monotonic reading's fraction made `start + 30 * 60 - start`
    # come out under 1800 in some runs, so a check at the boundary failed by chance.
    gateway._talk_at = 1000.0
    if said:
        gateway.state.replace_messages([{"id": "u1", "role": "user", "content": "old question"},
                                        {"id": "a1", "role": "assistant", "content": "old answer"}])
    pages = {p: _Client(p) for p in ("cockpit", "phone", "omp")}
    gateway._clients.update(pages.values())
    return gateway, pages


async def test_a_quiet_talk_gives_way_to_a_new_one_on_every_page():
    from surface.handlers import chat as chat_area
    gateway, pages = _quiet_gateway()
    old = gateway._talk_id
    start = gateway._talk_at
    # The default, before any pick, is ten minutes of nothing said.
    assert gateway._fresh == "" and chat_area.fresh_minutes(gateway) == 10
    assert not await chat_area.fresh_once(gateway, now=start + 9 * 60)
    assert gateway._talk_id == old

    assert await chat_area.fresh_once(gateway, now=start + 10 * 60)
    assert gateway._talk_id != old and gateway.state.messages == []
    # The old talk is kept and listed under the new one.
    assert [m["content"] for m in talks.load(old)["messages"]] == ["old question", "old answer"]
    sent = {p: [c.queue.get_nowait() for _ in range(c.queue.qsize())] for p, c in pages.items()}
    listed = [f["value"] for f in sent["cockpit"] if f.get("name") == "talk.list"]
    assert len(listed) == 1
    assert listed[0]["current"] == gateway._talk_id
    assert [t["id"] for t in listed[0]["talks"]] == [gateway._talk_id, old]
    assert any(f.get("name") == "talk.list" for f in sent["phone"])
    # A coding agent's socket never reads the owner's talks.
    assert not any(f.get("name") == "talk.list" for f in sent["omp"])
    # The new talk is empty: nothing more to put away, however long it waits.
    assert not await chat_area.fresh_once(gateway, now=start + 99 * 60)


async def test_a_quiet_talk_stays_during_an_answer_when_off_or_after_a_turn():
    from surface.handlers import chat as chat_area
    gateway, _ = _quiet_gateway()
    old, start = gateway._talk_id, gateway._talk_at
    gateway._turn = object()  # an answer on its way, maybe still before its first word
    assert not await chat_area.fresh_once(gateway, now=start + 60 * 60)
    gateway._turn = None
    gateway._fresh = "0"
    assert not await chat_area.fresh_once(gateway, now=start + 600 * 60)
    gateway._fresh = "30"
    assert not await chat_area.fresh_once(gateway, now=start + 29 * 60)
    assert gateway._talk_id == old
    assert await chat_area.fresh_once(gateway, now=start + 30 * 60)


async def test_a_turn_ending_or_a_talk_opened_restarts_the_quiet_time():
    from surface.handlers import chat as chat_area
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0),
                      chat=chat_source([chunk("chatcmpl-q"), chunk("chatcmpl-q", content="hi"),
                                        chunk("chatcmpl-q", finish="stop")]))
    gateway._talk_at = 0.0
    await gateway._chat_turn({"messages": [{"role": "user", "content": "hello"}]})
    assert gateway._talk_at > 0.0
    assert not await chat_area.fresh_once(gateway)

    first = gateway._talk_id
    await chat_area.switch_talk(gateway, chat_area._Owner(), {"type": "talk.new"})
    gateway._talk_at = 0.0
    await chat_area.switch_talk(gateway, chat_area._Owner(), {"type": "talk.open", "id": first})
    assert gateway._talk_at > 0.0
    assert not await chat_area.fresh_once(gateway)
    assert gateway._talk_id == first


async def test_the_new_talk_time_is_kept_and_checked(monkeypatch):
    from surface.gateway import _Client
    from surface.handlers import chat as chat_area
    from surface.handlers import models as models_area

    async def menu(gw):
        return {"talk": {"fresh": chat_area.fresh_minutes(gw)}}
    monkeypatch.setattr(models_area, "model_menu", menu)  # the menu's other reads are not under test
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}))
    assert (await models_area.set_fresh(gateway, _Client("cockpit"), {"minutes": 0}))["talk"]["fresh"] == 0
    assert Gateway(Config(tokens={"cockpit": TOKEN}))._fresh == "0"
    assert (await models_area.set_fresh(gateway, _Client("cockpit"), {"minutes": 30}))["talk"]["fresh"] == 30
    assert Gateway(Config(tokens={"cockpit": TOKEN}))._fresh == "30"
    for wrong in (7, "10", True, None, 10.0):
        with pytest.raises(ValueError):
            await models_area.set_fresh(gateway, _Client("cockpit"), {"minutes": wrong})
    for principal in ("phone", "omp", None):
        with pytest.raises(PermissionError):
            await models_area.set_fresh(gateway, _Client(principal), {"minutes": 10})


async def test_a_talk_an_at_jarvis_hit_is_writing_is_listed_as_answering_on_every_page():
    """A chat's `@jarvis` turn runs in the Messages addon, where it can wait minutes on an
    approval: the Talk list says it is answering, to every page, when it starts and ends."""
    from surface.handlers import chat as chat_area
    gateway, pages = _quiet_gateway(said=False)
    talks.save("aaaaaaaaaaaa", [{"id": "u1", "role": "user", "content": "research this"}],
               {"source": {"kind": "jarvis", "network": "slack", "room": "dm"}})
    running = {"aaaaaaaaaaaa"}
    saved = chats.snapshot()
    chats.register(jarvis_running=lambda talk_id="": (talk_id in running) if talk_id else bool(running))

    def lists(page):
        q = pages[page].queue
        return [f["value"] for f in (q.get_nowait() for _ in range(q.qsize())) if f.get("name") == "talk.list"]

    try:
        seen = await chat_area.answering_once(gateway, frozenset())
        assert seen == {("aaaaaaaaaaaa", 0)}
        [listed] = lists("cockpit")
        assert [t.get("answering") for t in listed["talks"] if t["id"] == "aaaaaaaaaaaa"] == [True]
        assert len(lists("phone")) == 1 and lists("omp") == []
        # Nothing changed: no frame, whatever the tick.
        assert await chat_area.answering_once(gateway, seen) == seen
        assert lists("cockpit") == []
        # The turn ends: one last list, with the talk no longer answering.
        running.clear()
        assert await chat_area.answering_once(gateway, seen) == frozenset()
        [listed] = lists("cockpit")
        assert [t.get("answering") for t in listed["talks"] if t["id"] == "aaaaaaaaaaaa"] == [None]
        # No turn, none before: the folder is not even read.
        assert await chat_area.answering_once(gateway, frozenset()) == frozenset()
        assert lists("cockpit") == []
    finally:
        chats.restore(saved)


async def test_a_talk_an_at_jarvis_hit_is_writing_shows_its_reply_so_far_tool_by_tool():
    """The owner watches an `@axela` turn in Talk: each tool call it makes shows as it makes it,
    not "..." until the turn ends (owner, 2026-12-12). The list says how far the turn is; the
    page viewing the talk opens it again and reads the saved request with the reply so far."""
    from surface.handlers import chat as chat_area
    gateway, pages = _quiet_gateway(said=False)
    asked = [{"id": "u1", "role": "user", "content": "what is in the notes"}]
    talks.save("aaaaaaaaaaaa", asked, {"source": {"kind": "bot", "bot": "axela"}})
    reply = {"id": "asst-1", "role": "assistant", "content": "",
             "tools": [{"id": "call-1", "name": "vault_find", "args": "{}", "result": None, "at": 0}]}
    saved = chats.snapshot()
    chats.register(jarvis_running=lambda talk_id="": talk_id in ("", "aaaaaaaaaaaa"),
                   jarvis_partial=lambda talk_id: reply if talk_id == "aaaaaaaaaaaa" else None)

    def lists(page):
        q = pages[page].queue
        return [f["value"] for f in (q.get_nowait() for _ in range(q.qsize())) if f.get("name") == "talk.list"]

    try:
        seen = await chat_area.answering_once(gateway, frozenset())
        [listed] = lists("cockpit")
        assert [t.get("steps") for t in listed["talks"] if t["id"] == "aaaaaaaaaaaa"] == [1]
        assert await chat_area.answering_once(gateway, seen) == seen and lists("cockpit") == []
        # The tool answers and a second one starts: every page hears the turn moved on.
        reply["tools"][0]["result"] = "2 notes"
        reply["tools"].append({"id": "call-2", "name": "vault_read", "args": "{}", "result": None, "at": 0})
        seen = await chat_area.answering_once(gateway, seen)
        [listed] = lists("cockpit")
        assert [t.get("steps") for t in listed["talks"] if t["id"] == "aaaaaaaaaaaa"] == [3]
        # Opened (again), the talk reads as saved plus the reply so far, tool rows and all.
        opened = await chat_area.switch_talk(gateway, chat_area._Owner(),
                                             {"type": "talk.open", "id": "aaaaaaaaaaaa"})
        assert opened["view"]["messages"] == [*asked, reply]
        assert talks.load("aaaaaaaaaaaa")["messages"] == asked  # nothing written beside the hit
    finally:
        chats.restore(saved)

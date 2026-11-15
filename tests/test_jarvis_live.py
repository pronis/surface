"""@jarvis live: the owner's switch, which hits run, the notice, the gateway ends, the unread mark."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from hai_surface import jarvis_live, jarvis_turn, jarvis_watch, talks
from hai_surface.config import Config
from hai_surface.gateway import Gateway
from hai_surface.handlers import chat as chat_area
from hai_surface.matrix_notify import PREFIX

CONFIG = Config(tokens={"jarvis": "jarvis-secret", "surface": "surface-secret"},
                openjarvis="http://engine.test", openjarvis_key="engine-key")
NOW = time.time()
OWNER = "@me:box"


@pytest.fixture(autouse=True)
def owner_config_in_tmp(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))


def write_config(tmp_path, body: str) -> None:
    (tmp_path / "config" / "hai").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "hai" / "jarvis.toml").write_text(body)


# ---- config ----------------------------------------------------------------


def test_only_the_owner_can_read_the_tabs():
    # A tab holds the owner's own work; a trusted caller's turn never reads it, not even by config.
    assert "tab_messages" in jarvis_turn.DEFAULT_TOOLS
    assert "tab_messages" not in jarvis_live.TRUSTED_TOOLS


def test_a_missing_file_is_the_defaults_and_off():
    assert jarvis_live.settings() == jarvis_live.Settings(
        enabled=False, networks=(), context=10, rate=6, tools=jarvis_turn.DEFAULT_TOOLS,
        reply=False, trusted=(), trusted_tools=("think", "calculator", "today", "system_status"))


def test_a_file_sets_every_key(tmp_path):
    write_config(tmp_path, 'enabled = true\nnetworks = ["signal"]\ncontext = 3\nrate = 2\n'
                           'tools = ["think", "code"]\n')
    assert jarvis_live.settings() == jarvis_live.Settings(True, ("signal",), 3, 2, ("think", "code"))


@pytest.mark.parametrize("body", [
    "enabled = [[[",                      # corrupt
    'enabled = "yes"',                    # wrong type
    "enabled = true\ncontext = -1",
    'enabled = true\nreply = "yes"',
    'enabled = true\ntrusted = "@family:box"',
    'enabled = true\nfiles = "~/Documents"',
    'enabled = true\nfile_max_mb = -1',
    'enabled = true\ntrusted_tools = ["think", "shell_exec"]',  # widened past what was vetted
    'enabled = true\ntools = ["think", "shell_exec"]',  # widened past what was vetted
    'enabled = true\ntools = ["web_search"]',
])
def test_a_corrupt_or_widening_file_counts_as_disabled(tmp_path, body):
    write_config(tmp_path, body)
    assert jarvis_live.settings() == jarvis_live.Settings()


# ---- on_hit ----------------------------------------------------------------


class Gw:
    config = CONFIG
    _talk_id = "cockpit-talk"

    def __init__(self):
        self.notices = []
        self.opens = []

    async def _announce(self, summary, body, **kw):
        self.notices.append((summary, body))
        self.opens.append(kw.get("opens"))


@pytest.fixture
def seen(monkeypatch):
    """room_info, history and run_hit faked; what they were called with is kept."""
    out = SimpleNamespace(runs=[], info=("whatsapp", "Family chat"), history=[], status=None,
                          decision="yes", asked=[], answer="", sent=[])
    monkeypatch.setattr(jarvis_watch, "OWNER", OWNER)

    def complete(token, system, user, **kw):
        out.asked.append((token, system, user, kw))
        if isinstance(out.decision, Exception):
            raise out.decision
        return out.decision

    monkeypatch.setattr(jarvis_live.llm, "complete", complete)

    async def room_info(room, networks=()):
        if out.info and networks and out.info[0] not in networks:
            return None
        return out.info

    async def history(room, limit=30):
        out.history_limit = limit
        return list(out.history)

    async def run_hit(config, **kw):
        out.runs.append(kw)
        talk_id = kw.get("talk_id") or talks.new_id()
        earlier = talks.load(talk_id)["messages"] if kw.get("talk_id") else []
        talks.save(talk_id, [*earlier, {"role": "user", "content": kw["text"]},
                             {"role": "assistant", "content": out.answer}],
                   {"local_only": True, "agent_id": "ag1"})
        return talk_id

    async def quoted(room, event_id):
        out.quoted_of = (room, event_id)
        return out.quote

    out.quote = None
    monkeypatch.setattr(jarvis_live, "room_info", room_info)
    monkeypatch.setattr(jarvis_live.matrix_notify, "quoted", quoted)
    monkeypatch.setattr(jarvis_live.matrix_notify, "history", history)
    monkeypatch.setattr(jarvis_turn, "run_hit", run_hit)
    return out


def status_of(event_id):
    import contextlib
    with contextlib.closing(jarvis_watch._connect()) as db:
        return db.execute("SELECT status FROM hits WHERE event_id = ?", (event_id,)).fetchone()[0]


def store(event_id, text="@jarvis what did Bob say", ts=None, sender=""):
    ts = int(NOW * 1000) if ts is None else ts
    assert jarvis_watch.record(event_id, "!r:box", ts, text, sender=sender)
    return ts, text


async def hit(gw, event_id="$1", late=False, sender=OWNER, **kw):
    ts, text = store(event_id, sender=sender, **kw)
    await jarvis_live.on_hit(gw, event_id, "!r:box", ts, text, late, sender)


async def test_a_room_with_no_bridge_ghost_is_skipped_without_a_turn(seen):
    seen.info = None
    await hit(Gw())
    assert (status_of("$1"), seen.runs) == ("skipped", [])


async def test_a_network_outside_the_list_is_skipped_without_a_turn(seen, tmp_path):
    write_config(tmp_path, 'enabled = true\nnetworks = ["signal"]')
    await hit(Gw())
    assert (status_of("$1"), seen.runs) == ("skipped", [])


async def test_over_the_hourly_rate_is_rate_limited_without_a_turn(seen, tmp_path):
    write_config(tmp_path, "enabled = true\nrate = 2")
    gw = Gw()
    for n in (1, 2, 3):
        await hit(gw, f"${n}")
    assert [status_of(f"${n}") for n in (1, 2, 3)] == ["answered", "answered", "rate-limited"]
    assert len(seen.runs) == 2
    # The owner reported a dropped call that said nothing anywhere (2026-11-12).
    assert gw.notices[-1] == ("@jarvis", "Over the hourly limit, not answered")


async def test_a_hit_a_restart_cut_off_runs_again_when_the_watcher_starts(seen, monkeypatch):
    # 2026-11-12: a hit marked running when hai-surface restarted was never answered, then the
    # owner's own resumed hit was marked skipped: it was decided before the watcher knew his id.
    monkeypatch.setattr(jarvis_watch, "OWNER", "")

    async def no_sync(spawn, ready=None, **kw):
        await asyncio.sleep(0)  # the whoami request: spawned tasks run here
        jarvis_watch.OWNER = OWNER
        if ready:
            await ready()

    monkeypatch.setattr(jarvis_watch, "watch", no_sync)
    ts = int(NOW * 1000)
    assert jarvis_watch.record("$cut", "!r:box", ts, "@jarvis cut off", "running", sender=OWNER)
    assert jarvis_watch.record("$done", "!r:box", ts, "@jarvis done", "answered", sender=OWNER)
    await jarvis_live.watch(Gw())
    for task in list(jarvis_live.TASKS):
        await task
    assert [(r["text"], r["late"]) for r in seen.runs] == [("@jarvis cut off", False)]
    assert (status_of("$cut"), status_of("$done")) == ("answered", "answered")


async def test_a_rate_of_zero_means_no_limit(seen, tmp_path):
    write_config(tmp_path, "enabled = true\nrate = 0")
    for n in range(1, 9):
        await hit(Gw(), f"${n}")
    assert {status_of(f"${n}") for n in range(1, 9)} == {"answered"}


async def test_a_turn_older_than_an_hour_does_not_count_against_the_rate(seen, tmp_path):
    write_config(tmp_path, "enabled = true\nrate = 1")
    store("$old")
    jarvis_watch.mark("$old", "answered")
    import contextlib
    with contextlib.closing(jarvis_watch._connect()) as db, db:
        db.execute("UPDATE hits SET seen_at = ? WHERE event_id = '$old'",
                   (int(NOW * 1000) - 2 * 3600 * 1000,))
    await hit(Gw(), "$new")
    assert status_of("$new") == "answered"


async def test_a_normal_hit_runs_with_config_tools_context_without_itself_and_late(seen, tmp_path):
    write_config(tmp_path, 'enabled = true\ncontext = 2\ntools = ["think"]')
    text = "@jarvis  what did Bob\nsay"
    ts = int(NOW * 1000)
    seen.history = [
        {"at": NOW - 30, "text": "one", "who": "Bob"},
        {"at": NOW - 20, "text": "two", "who": "Bob"},
        {"at": NOW - 10, "text": "three", "who": "Bob"},
        {"at": ts / 1000, "text": "@jarvis what did Bob say", "who": "me", "from_me": True},
    ]
    gw = Gw()
    store("$1", text, ts)
    await jarvis_live.on_hit(gw, "$1", "!r:box", ts, text, True, OWNER)
    (run,) = seen.runs
    assert run["tools"] == ("think",)
    assert run["late"] is True
    assert (run["network"], run["room"], run["text"]) == ("whatsapp", "Family chat", text)
    assert [m["text"] for m in run["context"]] == ["two", "three"]
    assert seen.history_limit == 3
    assert status_of("$1") == "answered"


async def test_a_reply_hands_the_quoted_message_to_the_turn(seen):
    seen.quote = {"who": "me", "text": "Jarvis: opened hai-claude-3", "from_me": True}
    await hit(Gw(), "$1")
    assert seen.quoted_of == ("!r:box", "$1")
    assert seen.runs[0]["quoted"] == seen.quote
    seen.quote = None
    await hit(Gw(), "$2")
    assert seen.runs[1]["quoted"] is None


async def test_a_reply_to_an_earlier_call_continues_its_talk_without_the_quote(seen):
    await hit(Gw(), "$1")
    first = seen.runs[0]
    assert first["talk_id"] == ""
    seen.quote = {"who": "me", "text": "@jarvis what did Bob say", "from_me": True, "id": "$1"}
    await hit(Gw(), "$2")
    talk_id = jarvis_watch.talk_of("$1", OWNER)
    assert talk_id and (seen.runs[1]["talk_id"], seen.runs[1]["quoted"]) == (talk_id, None)
    assert jarvis_watch.talk_of("$2", OWNER) == talk_id
    assert len(talks.load(talk_id)["messages"]) == 4


async def test_a_reply_to_a_posted_answer_continues_its_talk(posting, tmp_path):
    write_config(tmp_path, "enabled = true\nreply = true")
    posting.answer = "Bob said hi."
    await hit(Gw(), "$1")
    talk_id = jarvis_watch.talk_of("$x", OWNER)  # the posting fixture's event id for the answer
    assert talk_id
    posting.quote = {"who": "me", "text": "Jarvis: Bob said hi.", "from_me": True, "id": "$x"}
    await hit(Gw(), "$2")
    assert (posting.runs[1]["talk_id"], posting.runs[1]["quoted"]) == (talk_id, None)


@pytest.mark.parametrize("case", ["other sender", "late", "open in the cockpit", "running",
                                  "gone", "unknown event"])
async def test_a_reply_that_cannot_continue_starts_fresh_with_the_quote(seen, tmp_path, case):
    write_config(tmp_path, 'enabled = true\ntrusted = ["@family:box"]')
    await hit(Gw(), "$1", sender="@family:box" if case == "other sender" else OWNER)
    talk_id = jarvis_watch.talk_of("$1", "@family:box" if case == "other sender" else OWNER)
    assert talk_id
    seen.quote = {"who": "x", "text": "y", "id": "$nope" if case == "unknown event" else "$1"}
    gw = Gw()
    if case == "open in the cockpit":
        gw._talk_id = talk_id
    if case == "running":
        jarvis_turn.RUNNING.add(talk_id)
    if case == "gone":
        talks._path(talk_id).unlink()
    try:
        await hit(gw, "$2", late=case == "late")
    finally:
        jarvis_turn.RUNNING.discard(talk_id)
    assert (seen.runs[1]["talk_id"], seen.runs[1]["quoted"]) == ("", seen.quote)


async def test_a_line_that_only_looks_like_the_hit_stays_in_the_context(seen):
    """Same text from someone else, or from the owner long before: not the hit."""
    ts, text = store("$1")
    flat = " ".join(text.split())
    seen.history = [{"at": NOW - 600, "text": flat, "who": "me", "from_me": True},
                    {"at": ts / 1000, "text": flat, "who": "Bob"}]
    await jarvis_live.on_hit(Gw(), "$1", "!r:box", ts, text, False, OWNER)
    assert len(seen.runs[0]["context"]) == 2


async def test_the_notice_names_neither_the_text_nor_the_room(seen):
    gw = Gw()
    await hit(gw, text="@jarvis tell the secret plan")
    assert gw.notices == [("@jarvis", "Answered in Talk")]
    assert "secret" not in repr(gw.notices) and "Family" not in repr(gw.notices)


async def test_the_notice_opens_the_talk_it_answered_in(seen):
    gw = Gw()
    await hit(gw)
    talk_id = jarvis_watch.talk_of("$1", OWNER)
    assert talk_id and gw.opens == [{"surface": "talk", "talk": talk_id}]


async def test_a_failed_turn_is_marked_failed(seen, monkeypatch):
    async def failing(config, **kw):
        talk_id = talks.new_id()
        talks.save(talk_id, [{"role": "note", "content": "@jarvis turn failed: X"}])
        return talk_id

    monkeypatch.setattr(jarvis_turn, "run_hit", failing)
    gw = Gw()
    await hit(gw)
    assert status_of("$1") == "failed"
    assert gw.notices == [("@jarvis", "Failed, see Talk")]


# ---- reply in the chat -----------------------------------------------------


@pytest.fixture
def posting(monkeypatch, seen):
    """The owner's send, on a MockTransport; `seen.sent` holds each request."""
    monkeypatch.setattr(jarvis_live, "_read", lambda key: "owner-token")
    seen.status = 200

    def handle(request):
        seen.sent.append(request)
        return httpx.Response(seen.status, json={"event_id": "$x", "content_uri": "mxc://box/file"})

    real = httpx.AsyncClient
    monkeypatch.setattr(jarvis_live.httpx, "AsyncClient",
                        lambda **kw: real(**{**kw, "transport": httpx.MockTransport(handle)}))
    return seen


async def test_a_reply_is_posted_to_the_hits_room_with_the_prefix(posting, tmp_path):
    write_config(tmp_path, "enabled = true\nreply = true")
    posting.answer = "All good."
    await hit(Gw(), "$1")
    (req,) = posting.sent
    assert req.method == "PUT"
    assert req.url.path.startswith(f"{PREFIX}v3/rooms/!r:box/send/m.room.message/jarvis-")
    assert req.headers["authorization"] == "Bearer owner-token"
    assert json.loads(req.content) == {"msgtype": "m.text", "body": "Jarvis: All good."}
    assert status_of("$1") == "answered"


async def test_no_reply_is_posted_when_the_switch_is_off(posting, tmp_path):
    write_config(tmp_path, "enabled = true")
    posting.answer = "All good."
    await hit(Gw())
    assert posting.sent == []


async def test_an_empty_answer_posts_nothing_and_says_so(posting, tmp_path):
    # 2026-11-15: a turn ended with 0 characters; the hit read "answered" and the chat
    # got nothing, with no sign of it anywhere.
    write_config(tmp_path, "enabled = true\nreply = true")
    posting.answer = "  "
    gw = Gw()
    await hit(gw, "$1")
    assert posting.sent == []
    assert status_of("$1") == "failed"
    (talk,) = [talks.load(r["id"]) for r in talks.listing()["talks"]]
    assert talk["messages"][-1] == {"role": "note", "content": "@jarvis wrote no answer, nothing was sent"}
    assert gw.notices[-1][1] == "Failed, see Talk"


async def test_a_failed_send_leaves_a_note_and_the_status(posting, tmp_path):
    write_config(tmp_path, "enabled = true\nreply = true")
    posting.answer, posting.status = "the secret plan", 500
    gw = Gw()
    await hit(gw)
    assert status_of("$1") == "reply-failed"
    (talk,) = [t for t in (talks.load(r["id"]) for r in talks.listing()["talks"])]
    last = talk["messages"][-1]
    assert last["role"] == "note" and "secret" not in last["content"]
    assert "secret" not in repr(gw.notices)


def shared(tmp_path, *names: str, size: int = 5):
    folder = tmp_path / "shared"
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"x" * size)
    return folder


def sent_bodies(requests):
    return [(r.method, r.url.path, json.loads(r.content) if r.method == "PUT" else r.content)
            for r in requests]


async def test_a_named_file_in_an_allowed_folder_goes_first_then_the_text(posting, tmp_path):
    folder = shared(tmp_path, "deep/report.pdf")
    write_config(tmp_path, f'enabled = true\nreply = true\nfiles = ["{folder}"]')
    posting.answer = "Here it is.\n[file: report.pdf]"
    await hit(Gw(), "$1")
    upload, file_event, text = sent_bodies(posting.sent)
    assert upload[:2] == ("POST", "/_matrix/media/v3/upload") and upload[2] == b"xxxxx"
    assert posting.sent[0].url.params["filename"] == "report.pdf"
    assert file_event[0] == "PUT" and "/send/m.room.message/jarvis-" in file_event[1]
    assert file_event[2] == {"msgtype": "m.file", "body": "report.pdf", "filename": "report.pdf",
                             "url": "mxc://box/file",
                             "info": {"mimetype": "application/pdf", "size": 5}}
    assert text[2] == {"msgtype": "m.text", "body": "Jarvis: Here it is."}
    assert file_event[1] != text[1]  # each send its own txn
    assert status_of("$1") == "answered"


@pytest.mark.parametrize("files, name, why", [
    ("", "report.pdf", "no folder allowed"),
    ("shared", "missing.pdf", "not there"),
    ("shared", "twice.txt", "two files carry the name"),
    ("shared", "big.bin", "over the size cap"),
    ("shared", "../outside.txt", "a path, not a name"),
    ("shared", "*.pdf", "a pattern, not a name"),
])
async def test_a_file_that_cannot_be_named_safely_is_listed_as_not_sent(
        posting, tmp_path, files, name, why):
    folder = shared(tmp_path, "report.pdf", "a/twice.txt", "b/twice.txt")
    (folder / "big.bin").write_bytes(b"x" * (1024 * 1024 + 1))
    (tmp_path / "outside.txt").write_text("private")
    allowed = f'files = ["{folder}"]\n' if files else ""
    write_config(tmp_path, f"enabled = true\nreply = true\nfile_max_mb = 1\n{allowed}")
    posting.answer = f"Sure.\n[file: {name}]"
    await hit(Gw(), "$1")
    assert [r.method for r in posting.sent] == ["PUT"], why
    assert json.loads(posting.sent[0].content)["body"] == f"Jarvis: Sure.\n(not sent: {name})"


async def test_a_symlink_out_of_the_allowed_folder_is_not_sent(posting, tmp_path):
    folder = shared(tmp_path)
    (tmp_path / "secret.txt").write_text("private")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "secret.txt").symlink_to(tmp_path / "secret.txt")
    write_config(tmp_path, f'enabled = true\nreply = true\nfiles = ["{folder}"]')
    posting.answer = "[file: secret.txt]"
    await hit(Gw(), "$1")
    assert [r.method for r in posting.sent] == ["PUT"]


async def test_a_trusted_caller_never_gets_a_file(posting, tmp_path):
    folder = shared(tmp_path, "report.pdf")
    write_config(tmp_path, f'enabled = true\nreply = true\nfiles = ["{folder}"]\n'
                           'trusted = ["@family:box"]')
    posting.answer = "[file: report.pdf]"
    await hit(Gw(), "$1", sender="@family:box")
    assert [r.method for r in posting.sent] == ["PUT"]
    assert json.loads(posting.sent[0].content)["body"] == "Jarvis: (not sent: report.pdf)"


async def test_at_most_three_files_go_with_one_reply(posting, tmp_path):
    folder = shared(tmp_path, "1.txt", "2.txt", "3.txt", "4.txt")
    write_config(tmp_path, f'enabled = true\nreply = true\nfiles = ["{folder}"]')
    posting.answer = "\n".join(f"[file: {i}.txt]" for i in range(1, 5))
    await hit(Gw(), "$1")
    assert [r.method for r in posting.sent].count("POST") == 3
    assert json.loads(posting.sent[-1].content)["body"] == "Jarvis: (not sent: 4.txt)"


async def test_a_failed_upload_is_a_failed_reply(posting, tmp_path):
    folder = shared(tmp_path, "report.pdf")
    write_config(tmp_path, f'enabled = true\nreply = true\nfiles = ["{folder}"]')
    posting.answer, posting.status = "[file: report.pdf]", 500
    await hit(Gw(), "$1")
    assert status_of("$1") == "reply-failed"


async def test_a_posted_reply_is_never_a_call():
    event = {"sender": OWNER, "content": {"msgtype": "m.text", "body": "Jarvis: @jarvis status"}}
    text = jarvis_watch.strip_fallback(event["content"])
    assert not jarvis_watch.is_trigger(event, {OWNER}, text)


# ---- earlier messages only when asked -------------------------------------------


async def test_a_request_not_needing_the_chat_runs_without_history(seen):
    seen.decision = "No."
    await hit(Gw())
    assert seen.runs[0]["context"] == [] and not hasattr(seen, "history_limit")


async def test_a_yes_fetches_the_context_and_the_decision_saw_only_the_callers_line(seen):
    seen.history = [{"at": NOW - 30, "text": "Bob's private words", "who": "Bob"}]
    seen.decision = " Yes, it does"
    await hit(Gw())
    assert [m["text"] for m in seen.runs[0]["context"]] == ["Bob's private words"]
    (token, system, user, kw) = seen.asked[0]
    assert token == "surface-secret" and kw["local_only"] is True
    assert user == "@jarvis what did Bob say" and "Bob's private" not in system + user


@pytest.mark.parametrize("failure", [RuntimeError("down"), jarvis_live.llm.LocalOnly("cloud")])
async def test_a_failed_decision_means_no_context_and_the_turn_still_runs(seen, failure):
    seen.decision = failure
    seen.history = [{"at": NOW - 30, "text": "x", "who": "Bob"}]
    await hit(Gw())
    assert seen.runs[0]["context"] == [] and status_of("$1") == "answered"


# ---- trusted callers ------------------------------------------------------------


FAMILY = "@whatsapp_1:box"


async def test_a_trusted_caller_gets_the_trusted_tools_and_the_owner_the_config_tools(seen, tmp_path):
    write_config(tmp_path, f'enabled = true\ntrusted = ["{FAMILY}"]\ntools = ["think", "code"]')
    await hit(Gw(), "$1", sender=FAMILY)
    await hit(Gw(), "$2", sender=OWNER)
    assert [r["tools"] for r in seen.runs] == [("think", "calculator", "today", "system_status"),
                                               ("think", "code")]
    # Theirs leaves the owner's MEMORY.md and USER.md out of the prompt; his keeps them.
    assert [r["private"] for r in seen.runs] == [True, False]


@pytest.mark.parametrize("tool", ["code", "knowledge_search", "recent_commits", "docs"])
def test_a_trusted_tools_list_reaching_the_vault_or_code_counts_as_disabled(tmp_path, tool):
    write_config(tmp_path, f'enabled = true\ntrusted = ["{FAMILY}"]\ntrusted_tools = ["think", "{tool}"]')
    assert jarvis_live.settings() == jarvis_live.Settings()


async def test_a_trusted_tools_list_can_be_narrowed_in_the_file(seen, tmp_path):
    write_config(tmp_path, f'enabled = true\ntrusted = ["{FAMILY}"]\ntrusted_tools = ["think"]')
    await hit(Gw(), sender=FAMILY)
    assert seen.runs[0]["tools"] == ("think",)


async def test_a_sender_no_longer_trusted_never_runs_with_the_owners_tools(seen, tmp_path):
    write_config(tmp_path, "enabled = true")
    await hit(Gw(), sender=FAMILY)
    assert (status_of("$1"), seen.runs) == ("skipped", [])


async def test_trusted_hits_share_the_rate(seen, tmp_path):
    write_config(tmp_path, f'enabled = true\nrate = 1\ntrusted = ["{FAMILY}"]')
    await hit(Gw(), "$1", sender=FAMILY)
    await hit(Gw(), "$2", sender=OWNER)
    assert [status_of("$1"), status_of("$2")] == ["answered", "rate-limited"]


# ---- gateway ---------------------------------------------------------------


@pytest.mark.parametrize("meta, private", [({}, False), ({"private": True}, True)])
async def test_a_continuation_passes_the_config_tools(tmp_path, monkeypatch, meta, private):
    write_config(tmp_path, 'enabled = true\ntools = ["think", "today"]')
    got = []

    def frames(config, agent_id, content, tools=None, private=False, **kw):
        got.append((agent_id, content, tuple(tools), private))
        return "frames"

    monkeypatch.setattr(jarvis_turn, "frames", frames)
    gateway = Gateway(CONFIG)
    gateway._talk_meta = {"local_only": True, "agent_id": "ag1", **meta}
    assert gateway._reply_frames({"messages": [{"content": "go on"}]}) == "frames"
    # A friend's talk is checked as private, so its agent cannot be unmarked under it.
    assert got == [("ag1", "go on", ("think", "today"), private)]


def deleting(monkeypatch, status=204):
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(status, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(jarvis_turn.httpx, "AsyncClient",
                        lambda **kw: real(**{**kw, "transport": httpx.MockTransport(handle)}))
    return seen


@pytest.mark.parametrize("status", [204, 500])
async def test_trashing_an_at_jarvis_talk_archives_its_agent_and_trashes_even_when_that_fails(
        monkeypatch, tmp_path, status):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    seen = deleting(monkeypatch, status)
    talks.save("aaaaaaaaaaaa", [{"id": "u", "role": "user", "content": "x"}],
               {"local_only": True, "agent_id": "ag9"})
    out = await chat_area.delete_talk(Gateway(CONFIG), SimpleNamespace(principal="cockpit"),
                                      {"id": "aaaaaaaaaaaa"})
    (request,) = seen
    assert (request.method, request.url.path) == ("DELETE", "/v1/managed-agents/ag9")
    assert request.headers["authorization"] == "Bearer jarvis-secret"
    assert all(t["id"] != "aaaaaaaaaaaa" for t in out["talks"])
    assert (tmp_path / "data" / "Trash" / "files" / "aaaaaaaaaaaa.json").exists()


async def test_trashing_a_plain_talk_calls_no_engine(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    seen = deleting(monkeypatch)
    talks.save("bbbbbbbbbbbb", [{"id": "u", "role": "user", "content": "x"}])
    await chat_area.delete_talk(Gateway(CONFIG), SimpleNamespace(principal="cockpit"),
                                {"id": "bbbbbbbbbbbb"})
    assert seen == []


# ---- unread ----------------------------------------------------------------


async def test_a_hit_talk_is_unread_until_opened_and_opening_keeps_the_other_meta():
    def sse(request):
        if request.method == "POST" and request.url.path == "/v1/managed-agents":
            return httpx.Response(200, json={"id": "ag1"})
        if request.method == "GET":
            return httpx.Response(200, json={"id": "ag1", "config": {
                "model": "any-local", "mcp_tools": False, "tools": list(jarvis_turn.DEFAULT_TOOLS)}})
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                                        "data: [DONE]\n\n",
                              headers={"content-type": "text/event-stream"})

    talk_id = await jarvis_turn.run_hit(CONFIG, text="@jarvis hi", context=[], network="whatsapp",
                                        room="Family", late=False, transport=httpx.MockTransport(sse))
    row = next(r for r in talks.listing()["talks"] if r["id"] == talk_id)
    assert row["unread"] is True
    gateway = Gateway(CONFIG)
    await chat_area.switch_talk(gateway, SimpleNamespace(principal="cockpit"),
                                {"type": "talk.open", "id": talk_id})
    saved = talks.load(talk_id)
    assert saved["unread"] is False
    assert (saved["local_only"], saved["agent_id"], saved["source"]["network"]) == (
        True, "ag1", "whatsapp")
    assert "unread" not in gateway._talk_meta
    gateway.state.messages.append({"id": "u2", "role": "user", "content": "more"})
    chat_area._save_talk(gateway)  # the live meta cannot write the mark back
    assert talks.load(talk_id)["unread"] is False
    assert not any(r.get("unread") for r in talks.listing()["talks"])
    assert json.loads(json.dumps(talks.listing()))["talks"][0]["local_only"] is True


# ---- room_info, on a fake homeserver ---------------------------------------------


@pytest.fixture
def homeserver(monkeypatch, tmp_path):
    """room_info against a MockTransport: the members are what the test sets."""
    hs = SimpleNamespace(members={}, name="")
    (tmp_path / "bridges").write_text("signal whatsapp")
    monkeypatch.setenv("HAI_BRIDGES_FILE", str(tmp_path / "bridges"))
    monkeypatch.setattr(jarvis_live, "_read", lambda key: "owner-token")

    def answer(request):
        path = request.url.path
        if path.endswith("/account/whoami"):
            return httpx.Response(200, json={"user_id": "@me:box"})
        if path.endswith("/joined_members"):
            return httpx.Response(200, json={"joined": hs.members})
        if "/state/m.room.name" in path:
            return httpx.Response(200, json={"name": hs.name}) if hs.name else httpx.Response(404)
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(jarvis_live.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    return hs


async def test_a_note_to_self_room_holding_only_the_bridge_bot_is_bridged(homeserver):
    # The Signal bridge's note-to-self portal: the owner and `signalbot`, no ghost (live, 2026-11-12).
    homeserver.members = {"@me:box": {}, "@signalbot:box": {"display_name": "Signal bridge bot"}}
    assert await jarvis_live.room_info("!nts:box") == ("signal", "")


async def test_a_ghost_names_its_network_and_a_one_ghost_room(homeserver):
    homeserver.members = {"@me:box": {}, "@whatsappbot:box": {},
                          "@whatsapp_123:box": {"display_name": "Ana"}}
    assert await jarvis_live.room_info("!dm:box") == ("whatsapp", "Ana")


async def test_a_native_user_with_an_underscore_is_not_a_bridge(homeserver):
    homeserver.members = {"@me:box": {}, "@bob_smith:box": {"display_name": "Bob"}}
    assert await jarvis_live.room_info("!native:box") is None


async def test_a_bridge_the_owner_did_not_enable_is_not_a_bridge(homeserver):
    homeserver.members = {"@me:box": {}, "@telegrambot:box": {}, "@telegram_9:box": {}}
    assert await jarvis_live.room_info("!tg:box") is None


async def test_networks_picks_among_the_bridges_in_the_room(homeserver):
    homeserver.members = {"@me:box": {}, "@signalbot:box": {}, "@whatsapp_1:box": {}}
    assert (await jarvis_live.room_info("!r:box", ("signal",)))[0] == "signal"
    assert await jarvis_live.room_info("!r:box", ("slack",)) is None


async def test_a_hit_a_restart_cut_off_continues_its_own_talk(seen):
    # 2026-11-15: a cut-off hit was rerun from scratch, redoing 20 tool calls whose results its
    # agent still held; it now asks that agent for the answer.
    ts, text = store("$1", sender=OWNER)
    talk_id = talks.new_id()
    talks.save(talk_id, [{"role": "user", "content": text}], {"local_only": True, "agent_id": "ag1"})
    jarvis_watch.link("$1", talk_id)
    await jarvis_live.on_hit(Gw(), "$1", "!r:box", ts, text, False, OWNER)
    (run,) = seen.runs
    assert (run["talk_id"], run["text"], run["context"]) == (talk_id, jarvis_live.RESUME_ASK, [])
    assert status_of("$1") == "answered"


async def test_a_fresh_hit_links_its_talk_before_the_turn_runs(seen):
    await hit(Gw(), "$1")
    (run,) = seen.runs
    assert run["talk_id"] == "" and run["text"] != jarvis_live.RESUME_ASK
    run["on_talk"]("t-early")
    assert jarvis_watch.talk_of("$1", OWNER) == "t-early"

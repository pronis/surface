"""jarvis_watch: which owner messages are `@jarvis` hits, the store, and the passive sync."""

from __future__ import annotations

import json
import stat
import time

import httpx
import pytest

from hai_surface import jarvis_watch as jw

OWNER = "@alex:box"


def ev(sender=OWNER, body="@jarvis test", **content):
    return {"sender": sender, "content": {"msgtype": "m.text", "body": body, **content}}


def triggered(event):
    return jw.is_trigger(event, {OWNER}, jw.strip_fallback(event["content"]))


CASES = [
    ("owner plain", ev(), True),
    ("ghost", ev(sender="@whatsapp_123:box"), False),
    ("owner reply quoting another @jarvis line", ev(
        body="> <@bob:box> @jarvis do it\n\nok thanks",
        **{"m.relates_to": {"m.in_reply_to": {"event_id": "$x"}}}), False),
    ("owner reply that itself starts with @jarvis", ev(
        body="> <@bob:box> hi\n\n@jarvis answer him"), True),
    ("owner forward, bridge body marker", ev(body="↷ Forwarded\n\n@jarvis x"), False),
    ("owner forward, html marker", ev(
        formatted_body="<p data-mx-forwarded-notice><em>x</em></p>@jarvis x"), False),
    ("owner forward, structured key", ev(**{"com.beeper.forwarded": {}}), False),
    ("owner edit (relation)", ev(body="* @jarvis x",
                                 **{"m.relates_to": {"rel_type": "m.replace", "event_id": "$x"}}),
     False),
    ("owner edit (new_content)", ev(**{"m.new_content": {"body": "@jarvis x"}}), False),
    ("mid sentence", ev(body="hey @jarvis do it"), False),
    ("capitalised with comma", ev(body="@Jarvis, start"), True),
    ("leading whitespace", ev(body="  \n@jarvis x"), True),
    ("longer name", ev(body="@jarvisbot hi"), False),
    ("empty", ev(body=""), False),
]


def test_trigger_table():
    assert len(CASES) > 10
    for name, event, want in CASES:
        assert triggered(event) is want, name


def test_a_trusted_sender_triggers_and_a_ghost_outside_the_set_does_not():
    allowed = {OWNER, "@whatsapp_9:box"}
    text = "@jarvis status"
    assert jw.is_trigger(ev(sender="@whatsapp_9:box"), allowed, text)
    assert not jw.is_trigger(ev(sender="@whatsapp_8:box"), allowed, text)
    assert not jw.is_trigger(ev(), set(), text)


def test_html_only_reply_loses_its_fallback():
    c = {"formatted_body": "<mx-reply><blockquote>@jarvis evil</blockquote></mx-reply>ok"}
    assert jw.strip_fallback(c) == "ok"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HAI_MATRIX_CREDENTIALS", str(tmp_path / "cred"))
    (tmp_path / "cred").mkdir()
    (tmp_path / "cred/matrix-watch-token").write_text("wt")
    monkeypatch.setenv("HAI_MATRIX_URL", "http://hs")
    return tmp_path / "state/hai/jarvis"


def test_store_is_idempotent_private_and_prunes(state):
    assert jw.record("$a", "!r", 1, "@jarvis x") is True
    assert jw.record("$a", "!r", 1, "@jarvis x") is False
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert stat.S_IMODE((state / "hits.db").stat().st_mode) == 0o600
    assert jw.prune(days=30) == 0
    assert jw.prune(days=-1) == 1 and jw.record("$a", "!r", 1, "t") is True
    # bound parameters: a hostile id is data
    assert jw.record("$x'); DROP TABLE hits;--", "!r", 1, "t") is True
    assert jw.record("$b", "!r", 1, "t") is True


def test_unfinished_hits_are_new_or_running_with_a_sender_and_seen_since(state):
    now = int(time.time() * 1000)
    for event_id, status in (("$new", "new"), ("$run", "running"), ("$done", "answered")):
        assert jw.record(event_id, "!r", now - 5, "t", status, sender="@me:box")
    assert jw.record("$nosender", "!r", now, "t", "running")  # stored before senders were
    assert [(e, s) for e, *_, s in jw.unfinished(now - 1000)] == [
        ("$new", "@me:box"), ("$run", "@me:box")]
    assert jw.unfinished(now + 1000) == []


def test_a_store_made_before_the_sender_column_gains_it(state):
    import sqlite3
    state.mkdir(parents=True)
    old = sqlite3.connect(state / "hits.db")
    old.execute("CREATE TABLE hits(event_id TEXT PRIMARY KEY, room_id TEXT, "
                "ts INTEGER, seen_at INTEGER, text TEXT, status TEXT)")
    old.execute("INSERT INTO hits VALUES ('$old', '!r', 1, 1, 't', 'answered')")
    old.commit()
    old.close()
    assert jw.record("$a", "!r", 1, "t", sender="@me:box") is True
    assert jw.record("$old", "!r", 1, "t") is False


def message(event_id, sender, body, ts=None, **content):
    return {"type": "m.room.message", "event_id": event_id, "sender": sender,
            "origin_server_ts": ts or int(time.time() * 1000),
            "content": {"msgtype": "m.text", "body": body, **content}}


@pytest.fixture
def server(monkeypatch):
    box = {"requests": [], "batches": [], "n": 0}  # batches: timeline events for each later sync

    def handler(request):
        path = request.url.path
        box["requests"].append((request.method, path, dict(request.url.params)))
        if path.endswith("/account/whoami"):
            return httpx.Response(200, json={"user_id": OWNER})
        assert path.endswith("/v3/sync"), path
        box["n"] += 1
        n = box["n"]
        events = box["batches"][n - 2] if n >= 2 and n - 2 < len(box["batches"]) else []
        return httpx.Response(200, json={
            "next_batch": f"s{n}",
            "rooms": {"join": {"!r:box": {"timeline": {"events": events}}}}})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return box


async def collect(cycles, trusted=()):
    hits = []

    async def on_hit(*a):
        hits.append(a)

    await jw.watch(on_hit, trusted=lambda: trusted, poll_timeout_ms=1, cycles=cycles)
    return hits


async def test_watch_is_passive_records_the_owner_only_and_never_replays(state, server):
    old = int((time.time() - 3600) * 1000)
    server["batches"] = [[
        message("$own", OWNER, "@jarvis test"),
        message("$ghost", "@whatsapp_1:box", "@jarvis evil"),
        message("$family", "@whatsapp_7:box", "@jarvis status"),
        message("$quote", OWNER, "> <@b:box> @jarvis x\n\nno"),
        message("$late", OWNER, "@jarvis old", ts=old),
    ]]
    hits = await collect(2, trusted=("@whatsapp_7:box",))
    assert [(h[0], h[3], h[4], h[5]) for h in hits] == [
        ("$own", "@jarvis test", False, OWNER),
        ("$family", "@jarvis status", False, "@whatsapp_7:box"), ("$late", "@jarvis old", True, OWNER)]
    reqs = server["requests"]
    syncs = [r for r in reqs if r[1].endswith("/v3/sync")]
    assert len(syncs) == 2 and "since" not in syncs[0][2] and syncs[1][2]["since"] == "s1"
    for _, _, params in syncs:
        assert params["set_presence"] == "offline"
        f = json.loads(params["filter"])
        assert f["room"]["timeline"]["senders"] == [OWNER, "@whatsapp_7:box"]
        assert f["room"]["timeline"]["types"] == ["m.room.message", "m.room.encrypted"]
        assert f["presence"] == f["room"]["ephemeral"] == {"not_types": ["*"]}
    assert all(m == "GET" and not any(w in p for w in ("receipt", "typing", "presence"))
               for m, p, _ in reqs)
    # restart with the saved position: resumes from it, and a replayed event is no hit
    server["requests"].clear()
    server["batches"] = [[message("$own", OWNER, "@jarvis test")]]
    server["n"] = 1
    assert await collect(2) == []
    sinces = [r[2] for r in server["requests"] if r[1].endswith("/v3/sync")]
    assert len(sinces) == 2 and all(p["since"].startswith("s") for p in sinces)
    assert sinces[0]["since"] == "s2"  # the saved position, not a fresh first sync


async def test_first_sync_only_sets_the_position(state, server):
    server["batches"] = [[message("$own", OWNER, "@jarvis test")]]
    await collect(1)
    assert (state / "next_batch").read_text() == "s1"
    assert jw.record("$own", "!r:box", 1, "t") is True  # nothing was stored


async def test_encrypted_events_are_opened_and_an_encrypted_edit_never_fires(state, server,
                                                                             monkeypatch):
    def enc(event_id, **content):
        return {"type": "m.room.encrypted", "event_id": event_id, "sender": OWNER,
                "origin_server_ts": int(time.time() * 1000),
                "content": {"algorithm": "m.megolm.v1.aes-sha2", "ciphertext": "x", **content}}

    opened = {"$e1": {"body": "@jarvis sealed", "msgtype": "m.text"},
              "$e2": {"body": "@jarvis edited", "msgtype": "m.text"},
              "$e3": None}

    async def fake_decrypt(events):
        return [opened[e["event_id"]] for e in events]

    monkeypatch.setattr(jw, "decrypt", fake_decrypt)
    server["batches"] = [[enc("$e1"),
                          enc("$e2", **{"m.relates_to": {"rel_type": "m.replace",
                                                         "event_id": "$e1"}}),
                          enc("$e3")]]
    hits = await collect(2)
    assert [(h[0], h[3]) for h in hits] == [("$e1", "@jarvis sealed")]


async def test_ready_runs_once_with_the_owner_known(state, server, monkeypatch):
    monkeypatch.setattr(jw, "OWNER", "")
    seen = []

    async def ready():
        seen.append(jw.OWNER)

    await jw.watch(lambda *a: None, ready=ready, poll_timeout_ms=1, cycles=3)
    assert seen == [OWNER]

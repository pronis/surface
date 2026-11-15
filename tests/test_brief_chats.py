"""The Morning brief's `chats` part: yesterday's private chats, read by a local model only."""

from __future__ import annotations

import json
import stat
from datetime import datetime, timedelta

import pytest

from hai_surface import brief, day, jarvis_watch, llm, matrix_notify

NOW = datetime(2026, 10, 7, 8, 0).astimezone()
YESTERDAY = day.midnight(NOW - timedelta(days=1))
ROOM_A, ROOM_B = "!secret-room-a:box", "!secret-room-b:box"
#: (network, room, newest message) of each joined room, as Matrix would list it.
ACTIVE: list[tuple[str, str, float]] = []


def at(hours: float) -> float:
    """Epoch seconds `hours` after yesterday's midnight."""
    return (YESTERDAY + timedelta(hours=hours)).timestamp()


class Seams:
    def __init__(self):
        self.chat_calls: list[dict] = []
        self.history_rooms: list[str] = []
        self.told = {
            ROOM_A: [{"at": at(-3), "text": "THE OLD LINE", "who": "Bob"},
                     {"at": at(10), "text": "can you send the invoice?", "who": "Bob"},
                     {"at": at(11), "text": "yes tonight", "who": "Bob", "from_me": True}],
            ROOM_B: [{"at": at(14), "text": "dinner on friday?", "who": "Carol"}],
        }


def switch(tmp_path, text):
    (tmp_path / "config" / "hai").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "hai" / "jarvis.toml").write_text(text)


@pytest.fixture
def seams(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    switch(tmp_path, "morning_chats = true\n")
    ACTIVE.clear()
    monkeypatch.setattr(day, "journal_dir", lambda: tmp_path / "journal")
    monkeypatch.setattr(llm, "pick", lambda settings=False: "")
    s = Seams()

    def chat(token, system, user, local_only=False):
        s.chat_calls.append({"system": system, "user": user, "local_only": local_only})
        return "Bob wants the invoice." if system.startswith(brief.CHATS_SYSTEM) else "- one line"

    async def history(room, limit=30):
        s.history_rooms.append(room)
        return s.told.get(room, [])

    async def active_rooms(since):
        return [(net, room) for net, room, last in sorted(ACTIVE, key=lambda r: -r[2])
                if last >= since]

    monkeypatch.setattr(brief, "chat", chat)
    monkeypatch.setattr(matrix_notify, "active_rooms", active_rooms)
    monkeypatch.setattr(matrix_notify, "history", history)
    return s


def thread(network, room, last_at):
    ACTIVE.append((network, room, last_at))


def hit(event_id, ts_hours, text, status, late_s=0):
    with jarvis_watch._connect() as db:
        ts = int(at(ts_hours) * 1000)
        db.execute("INSERT INTO hits (event_id, room_id, ts, seen_at, text, status) VALUES (?,?,?,?,?,?)",
                   (event_id, ROOM_A, ts, ts + late_s * 1000, text, status))


@pytest.mark.parametrize("text", ["", "enabled = true\n", "morning_chats = false\n",
                                  "morning_chats = 'yes'\n", "not toml ["])
def test_the_chats_part_is_off_unless_the_owner_turned_it_on(seams, tmp_path, monkeypatch, text):
    switch(tmp_path, text)
    thread("whatsapp", ROOM_A, at(10))

    def boom(*a, **k):
        raise AssertionError("a chat was read while the part is off")

    monkeypatch.setattr(matrix_notify, "active_rooms", boom)
    monkeypatch.setattr(jarvis_watch, "missed_between", boom)
    out = brief.read("tok", "chats", now=NOW)
    assert out.get("off") is True and "text" not in out and "error" not in out
    assert seams.chat_calls == [] and seams.history_rooms == []


CLOUD = ["tier:cloud-opus", "tier:unknown", "shared/friend/model", "claude:opus"]
LOCAL = ["", "box/usb/model", "tier:local-t"]


@pytest.fixture
def tiers(monkeypatch):
    monkeypatch.setattr(llm, "_local", lambda tier: "hai-local" if tier == "local-t" else "")


@pytest.mark.parametrize("pick", CLOUD)
def test_a_pick_that_is_not_local_reads_nothing_and_asks_no_model(seams, tiers, monkeypatch, pick):
    assert CLOUD  # the population: a gate over nothing passes
    monkeypatch.setattr(llm, "pick", lambda settings=False: pick)
    thread("whatsapp", ROOM_A, at(10))

    def boom(*a, **k):
        raise AssertionError("a chat was read under a cloud pick")

    monkeypatch.setattr(matrix_notify, "active_rooms", boom)
    monkeypatch.setattr(jarvis_watch, "missed_between", boom)
    out = brief.read("tok", "chats", now=NOW)
    assert out["error"] == brief.CHATS_LOCAL_ONLY and "text" not in out
    assert seams.chat_calls == [] and seams.history_rooms == []


@pytest.mark.parametrize("pick", LOCAL)
def test_a_local_pick_reads_the_chats(seams, tiers, monkeypatch, pick):
    monkeypatch.setattr(llm, "pick", lambda settings=False: pick)
    thread("whatsapp", ROOM_A, at(10))
    assert "error" not in brief.read("tok", "chats", now=NOW)
    assert seams.history_rooms == [ROOM_A]
    assert seams.chat_calls and all(c["local_only"] for c in seams.chat_calls)


def test_a_pick_turned_cloud_mid_run_stops_the_call_before_the_cloud(monkeypatch, tiers):
    # The gate in `read` runs once; every call re-picks, so the refusal lives at the pick.
    monkeypatch.setattr(llm, "pick", lambda settings=False: "tier:cloud-opus")

    def cloud(*a, **k):
        raise AssertionError("a local-only call reached the cloud lane")

    monkeypatch.setattr(llm, "ask", cloud)
    with pytest.raises(llm.LocalOnly):
        llm.complete("tok", "s", "u", max_tokens=1, local_extra={}, timeout=1,
                     settings=True, local_only=True)


def test_each_active_room_is_one_call_and_the_final_reads_the_notes(seams):
    thread("whatsapp", ROOM_A, at(11))
    thread("signal", ROOM_B, at(14))
    thread("whatsapp", "!old:box", at(-30))  # quiet since before yesterday: not listed
    thread("signal", "!mine:box", at(15))  # only the owner spoke: not read
    seams.told["!mine:box"] = [{"at": at(15), "text": "note to self", "who": "me", "from_me": True}]
    hit("e1", 9, "@jarvis rate " + "x" * 400, "rate-limited")
    hit("e2", 9.5, "@jarvis late one", "done", late_s=3600)
    hit("e3", 10, "@jarvis answered in time", "done", late_s=5)
    hit("e4", -2, "@jarvis the day before", "rate-limited")
    out = brief.read("tok", "chats", now=NOW)
    assert out["text"] == "one line" and out["cached"] is False
    assert seams.history_rooms == ["!mine:box", ROOM_B, ROOM_A]  # newest first
    per_room = [c for c in seams.chat_calls if c["system"].startswith(brief.CHATS_SYSTEM)]
    assert len(per_room) == 2
    assert 'name="chat"' in per_room[0]["user"] and 'name="chat"' in per_room[1]["user"]
    assert "dinner on friday?" in per_room[0]["user"]
    assert "can you send the invoice?" in per_room[1]["user"]
    assert "the owner: yes tonight" in per_room[1]["user"]
    assert "THE OLD LINE" not in per_room[1]["user"]  # before yesterday's midnight
    assert not any("note to self" in c["user"] for c in seams.chat_calls)
    final = seams.chat_calls[-1]
    assert final["system"].startswith(brief.CHATS_FINAL)
    assert "whatsapp chat" not in final["system"]
    assert 'name="chats:signal chat 1"' in final["user"]
    assert 'name="chats:whatsapp chat 2"' in final["user"]
    assert "@jarvis rate " + "x" * (brief.HIT_CHARS - len("@jarvis rate ")) in final["user"]
    assert "x" * (brief.HIT_CHARS + 1) not in final["user"]
    assert "@jarvis late one" in final["user"]
    assert "answered in time" not in final["user"] and "the day before" not in final["user"]
    for call in seams.chat_calls:  # a room id or a person's name never rides a data label
        assert ROOM_A not in call["user"].split("\n")[0] and "Bob" not in call["user"].split("\n")[0]


def test_no_active_chat_is_an_empty_section_and_no_call(seams):
    out = brief.read("tok", "chats", now=NOW)
    assert out["text"] == "" and "error" not in out
    assert seams.chat_calls == [] and seams.history_rooms == []


def test_chats_never_reach_the_journal_note_or_read_it(seams, monkeypatch, tmp_path):
    thread("whatsapp", ROOM_A, at(10))

    def boom(*a, **k):
        raise AssertionError("the journal note was touched for chats")

    for name in ("_to_note", "_from_note"):
        monkeypatch.setattr(brief, name, boom)
    out = brief.read("tok", "chats", now=NOW)
    assert out["text"] and "note" not in out
    assert not (tmp_path / "journal").exists()
    again = brief.read("tok", "chats", now=NOW)  # served from the day's cache
    assert again["cached"] is True and again["text"] == out["text"]
    n = len(seams.chat_calls)
    brief.read("tok", "chats", force=True, now=NOW)
    assert len(seams.chat_calls) == n + 2  # no room note is kept: the room and the final again


def test_the_cache_holding_chat_text_is_private(seams, tmp_path):
    thread("whatsapp", ROOM_A, at(10))
    folder = brief.state_dir()
    folder.mkdir(parents=True, mode=0o775)  # a folder left open by an older version
    folder.chmod(0o775)
    brief.read("tok", "chats", now=NOW)
    kept = folder / f"{NOW:%Y-%m-%d}.json"
    assert json.loads(kept.read_text())["chats"]["text"]
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600


def test_only_the_result_is_kept_never_a_room_note(seams):
    thread("whatsapp", ROOM_A, at(10))
    thread("signal", ROOM_B, at(14))
    out = brief.read("tok", "chats", now=NOW)
    assert out["text"] == "one line"
    assert len(seams.chat_calls) == 3  # two rooms read, then the final: the notes existed
    kept = (brief.state_dir() / f"{NOW:%Y-%m-%d}.json").read_text()
    assert set(json.loads(kept)) == {"chats"}
    assert "invoice" not in kept and "dinner" not in kept


def test_every_part_has_a_pipeline_and_chats_is_one():
    assert "chats" in brief.PARTS
    assert set(brief.PIPELINES) == set(brief.PARTS)


def test_the_owner_cannot_rewrite_the_chats(seams):
    with pytest.raises(ValueError):
        brief.edit("chats", "my own words", now=NOW)

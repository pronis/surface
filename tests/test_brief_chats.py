"""The Morning brief's chat parts, read by a local model only: `chats` (yesterday's chats,
what needs the owner) and `conduct` (how he chatted today)."""

from __future__ import annotations

import fcntl
import json
import stat
import threading
from datetime import datetime, timedelta

import pytest

from surface import brief, day, llm
from tests.support import chat_hooks

NOW = datetime(2026, 10, 7, 8, 0).astimezone()
YESTERDAY = day.midnight(NOW - timedelta(days=1))
ROOM_A, ROOM_B = "!secret-room-a:box", "!secret-room-b:box"
#: (network, room, newest message) of each joined room, as Matrix would list it.
ACTIVE: list[tuple[str, str, float]] = []


def at(hours: float) -> float:
    """Epoch seconds `hours` after yesterday's midnight."""
    return (YESTERDAY + timedelta(hours=hours)).timestamp()


MISSED: list[tuple[int, str]] = []


class Seams:
    def missed_jarvis(self, start_ms, end_ms):
        return sorted(h for h in MISSED if start_ms <= h[0] < end_ms)

    def __init__(self):
        MISSED.clear()
        self.chat_calls: list[dict] = []
        self.history_rooms: list[str] = []
        self.befores: list[float | None] = []
        self.told = {
            ROOM_A: [{"at": at(-3), "text": "THE OLD LINE", "who": "Bob"},
                     {"at": at(10), "text": "can you send the invoice?", "who": "Bob"},
                     {"at": at(11), "text": "yes tonight", "who": "Bob", "from_me": True}],
            ROOM_B: [{"at": at(14), "text": "dinner on friday?", "who": "Carol"}],
        }


def switch(tmp_path, settings):
    """The Morning settings file as the page's ticks leave it."""
    path = tmp_path / "state" / "pronis" / "brief" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings))


@pytest.fixture
def seams(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    switch(tmp_path, {"chats": "on", "conduct": "on"})
    ACTIVE.clear()
    monkeypatch.setattr(day, "journal_dir", lambda: tmp_path / "journal")
    monkeypatch.setattr(llm, "pick", lambda settings=False: "")
    s = Seams()

    def chat(token, system, user, local_only=False):
        s.chat_calls.append({"system": system, "user": user, "local_only": local_only})
        return "Bob wants the invoice." if system.startswith(brief.CHATS_SYSTEM) else "- one line"

    async def history(room, limit=30, before=None):
        s.history_rooms.append(room)
        s.befores.append(before)
        return [m for m in s.told.get(room, []) if before is None or m["at"] < before]

    async def active_rooms(since):
        return [(net, room) for net, room, last in sorted(ACTIVE, key=lambda r: -r[2])
                if last >= since]

    monkeypatch.setattr(brief, "chat", chat)
    chat_hooks.install(monkeypatch, active_rooms=active_rooms, history=history,
                       missed_jarvis=s.missed_jarvis)
    return s


def thread(network, room, last_at):
    ACTIVE.append((network, room, last_at))


def hit(event_id, ts_hours, text, status, late_s=0):
    """A `@jarvis` message left unanswered, as the addon's hook reports it. Which messages
    count as missed (rate-limited, or seen late) is the addon's own test; here the hook has
    already chosen."""
    if status == "rate-limited" or late_s > 1800:
        MISSED.append((int(at(ts_hours) * 1000), text))


@pytest.mark.parametrize("part", brief.CHAT_PARTS)
@pytest.mark.parametrize("settings", [{}, {"model": ""}, {"chats": "", "conduct": ""},
                                      {"chats": "yes", "conduct": True}])
def test_a_chat_part_is_off_unless_the_owner_ticked_it(seams, tmp_path, monkeypatch, part, settings):
    assert brief.CHAT_PARTS == ("chats", "conduct")  # the population
    switch(tmp_path, settings)
    thread("whatsapp", ROOM_A, at(10))

    def boom(*a, **k):
        raise AssertionError("a chat was read while the part is off")

    chat_hooks.install(monkeypatch, active_rooms=boom, missed_jarvis=boom)
    out = brief.read("tok", part, now=NOW)
    assert out.get("off") is True and "text" not in out and "error" not in out
    assert seams.chat_calls == [] and seams.history_rooms == []


def test_one_tick_switches_only_its_own_part(seams, tmp_path):
    switch(tmp_path, {"conduct": "on"})
    assert brief.read("tok", "chats", now=NOW).get("off") is True
    brief.switch("chats", True)
    assert brief.switched_on("chats") and brief.switched_on("conduct")
    brief.switch("conduct", False)
    assert not brief.switched_on("conduct")
    with pytest.raises(ValueError):
        brief.switch("dawn", True)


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

    chat_hooks.install(monkeypatch, active_rooms=boom, missed_jarvis=boom)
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


def test_a_chat_that_needs_nothing_gets_no_line_and_whose_turn_is_stated(seams, monkeypatch):
    # 2026-11-16: every chat had a line, nothing-to-do ones and mixed-up turns included.
    thread("whatsapp", ROOM_A, at(11))
    thread("signal", ROOM_B, at(14))
    seams.told[ROOM_A] = [{"at": at(10), "text": "see you friday", "who": "Bob"},
                          {"at": at(11), "text": "great, are you bringing wine?", "who": "Bob",
                           "from_me": True}]
    seams.told[ROOM_B] = [{"at": at(14), "text": "can you send it?", "who": "Carol"}]
    calls = []

    def chat(token, system, user, local_only=False):
        calls.append(user)
        if system.startswith(brief.CHATS_SYSTEM):
            return "NOTHING" if "Bob" in user else "Carol asks him to send it."
        return "one line"

    monkeypatch.setattr(brief, "chat", chat)
    assert brief.read("tok", "chats", now=NOW)["text"] == "one line"
    assert "Wrote last: the owner, so the next message is theirs." in calls[1]  # newest first
    assert "Wrote last: Carol; the owner has not answered since." in calls[0]
    assert "Carol asks him to send it." in calls[-1] and "NOTHING" not in calls[-1]
    assert "chats:whatsapp chat" not in calls[-1]  # the chat with nothing to do is left out


@pytest.mark.parametrize(("note", "empty"), [
    ("NOTHING", True), ("Nothing.", True), ("Nothing needs the owner here.", True),
    ("nothing needs him", True),
    ("Nothing urgent, but Bob asks for the invoice.", False),
    ("Nothing else; does he come friday?", False),
    ("Bob asks for the invoice.", False), ("", False)])
def test_a_note_saying_nothing_needs_him_is_recognised(note, empty):
    assert brief._nothing(note) is empty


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
    folder.mkdir(parents=True, exist_ok=True)  # the ticks live there too
    folder.chmod(0o775)  # a folder left open by an older version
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


EVENING = NOW.replace(hour=21)
TODAY = day.midnight(EVENING)


def today(hours: float) -> float:
    return (TODAY + timedelta(hours=hours)).timestamp()


def test_how_he_chatted_reads_todays_chats_stamped_and_counts_them_in_code(seams):
    seams.told[ROOM_A] = [{"at": today(-2), "text": "YESTERDAY'S LINE", "who": "Bob"},
                          {"at": today(9), "text": "can you call?", "who": "Bob"},
                          {"at": today(9.5), "text": "no", "who": "Bob", "from_me": True},
                          {"at": today(10), "text": "ok then", "who": "Bob"}]
    seams.told[ROOM_B] = [{"at": today(12), "text": "lunch?", "who": "Carol"},
                          {"at": today(12.25), "text": "sure, I'll book it", "who": "Carol",
                           "from_me": True}]
    thread("whatsapp", ROOM_A, today(10))
    thread("signal", ROOM_B, today(12.25))
    thread("whatsapp", "!yesterday:box", today(-1))  # quiet today: not read
    out = brief.read("tok", "conduct", now=EVENING)
    assert out["part"] == "conduct" and out["date"] == f"{EVENING:%Y-%m-%d}"
    assert out["text"] == "one line" and "note" not in out
    per_room = [c for c in seams.chat_calls if c["system"].startswith(brief.CONDUCT_SYSTEM)]
    assert len(per_room) == 2 and all(c["local_only"] for c in seams.chat_calls)
    assert "12:00 Carol: lunch?" in per_room[0]["user"]
    assert "12:15 the owner: sure, I'll book it" in per_room[0]["user"]
    assert "09:30 the owner: no" in per_room[1]["user"]
    assert not any("YESTERDAY'S LINE" in c["user"] for c in seams.chat_calls)
    final = seams.chat_calls[-1]
    assert final["system"].startswith(brief.CONDUCT_FINAL)
    assert ("whatsapp chat 2 with Bob: 2 messages from them, 1 from the owner; the owner "
            "answered 1 times, typically after 30 min, the longest after 30 min; Bob's last "
            "message at 10:00 has no answer from the owner") in final["user"]
    assert ("signal chat 1 with Carol: 1 messages from them, 1 from the owner; the owner "
            "answered 1 times, typically after 15 min, the longest after 15 min\n") in final["user"] + "\n"
    assert "has no answer" not in final["user"].split("signal chat 1 with Carol")[1].split("\n")[0]
    kept = json.loads((brief.state_dir() / f"{EVENING:%Y-%m-%d}.json").read_text())
    assert set(kept) == {"conduct"} and "lunch" not in json.dumps(kept)


def test_a_past_day_on_the_page_reads_its_own_chats_up_to_its_end(seams):
    from surface.handlers import pages

    gw = type("Gw", (), {"config": type("C", (), {"tokens": {"surface": "t"}, "jobs_toml": ""})()})()
    seams.told[ROOM_A] = [{"at": today(-2), "text": "THE DAY BEFORE", "who": "Bob"},
                          {"at": today(9), "text": "can you call?", "who": "Bob"},
                          {"at": today(25), "text": "THE NEXT DAY", "who": "Bob"}]
    thread("whatsapp", ROOM_A, today(25))
    out = pages.read_brief(gw, None, "conduct", None, f"{NOW:%Y-%m-%d}")
    assert out["date"] == f"{NOW:%Y-%m-%d}" and out["text"] == "one line"
    end = day.midnight(NOW + timedelta(days=1)).timestamp() - 1
    assert seams.befores == [end, end]  # one read for the room, one for the counts
    told = " ".join(c["user"] for c in seams.chat_calls)
    assert "can you call?" in told and "THE DAY BEFORE" not in told and "THE NEXT DAY" not in told
    # Kept like today's: asked again, no chat is read and no model is asked.
    calls = len(seams.chat_calls)
    assert pages.read_brief(gw, None, "conduct", None, f"{NOW:%Y-%m-%d}")["cached"] is True
    assert len(seams.chat_calls) == calls
    # What needed him is read as that morning stood: the day before and the night.
    assert brief.as_of("chats", NOW.date()) == day.noon(NOW.date())
    # Ticked on from a past day, it answers for that day.
    brief.switch("conduct", False)
    assert pages.switch_brief(gw, None, "conduct", True, None, f"{NOW:%Y-%m-%d}")["date"] == f"{NOW:%Y-%m-%d}"


def test_how_he_chatted_after_midnight_is_the_evening_before(seams):
    late = (NOW + timedelta(days=1)).replace(hour=1)
    assert brief.read("tok", "conduct", now=late)["date"] == f"{NOW:%Y-%m-%d}"


def test_how_he_chatted_in_the_morning_is_last_evenings_and_tonight_stays_unwritten(seams):
    out = brief.read("tok", "conduct", now=NOW)  # 08:00
    assert out["date"] == f"{NOW - timedelta(days=1):%Y-%m-%d}"
    assert not (brief.state_dir() / f"{NOW:%Y-%m-%d}.json").exists()
    assert brief.read("tok", "conduct", now=NOW.replace(hour=17))["date"] == f"{NOW:%Y-%m-%d}"


def test_chat_texts_are_forgotten_after_a_week_and_the_rest_stays(seams):
    def day_file(days_ago, entry):
        date = f"{NOW - timedelta(days=days_ago):%Y-%m-%d}"
        for key, value in entry.items():
            brief._put(date, key, value)
        return brief.state_dir() / f"{date}.json"

    old = day_file(8, {"dawn": {"text": "d"}, "chats": {"text": "c"}, "conduct": {"text": "k"}})
    edge = day_file(7, {"conduct": {"text": "k"}})
    fresh = day_file(1, {"chats": {"text": "c"}})
    plain = day_file(30, {"dusk": {"text": "e"}})
    assert brief.forget_old_chats(NOW) == 1
    assert json.loads(old.read_text()) == {"dawn": {"text": "d"}}
    assert set(json.loads(edge.read_text())) == {"conduct"}  # seven days old: still kept
    assert set(json.loads(fresh.read_text())) == {"chats"}
    assert json.loads(plain.read_text()) == {"dusk": {"text": "e"}}
    brief.read("tok", "chats", now=NOW + timedelta(days=1))  # every chat read prunes
    assert json.loads(edge.read_text()) == {}


def test_the_chat_parts_cannot_be_edited():
    for part in brief.CHAT_PARTS:
        with pytest.raises(ValueError):
            brief.edit(part, "mine")


def test_the_owner_sets_how_many_chats_are_read(seams, tmp_path):
    thread("whatsapp", ROOM_A, at(11))
    thread("signal", ROOM_B, at(14))
    brief.switch("chats", True, 1)
    assert brief.chat_count() == 1
    assert brief.read("tok", "chats", now=NOW)["chats"] == 1  # the page shows it
    assert seams.history_rooms == [ROOM_B]  # only the newest
    for bad in (0, brief.CHATS_MAX + 1, "3", True, 2.5):
        with pytest.raises(ValueError):
            brief.switch("chats", True, bad)
    assert brief.chat_count() == 1  # a refused count leaves the kept one
    switch(tmp_path, {"chats": "on", "chat_count": "nonsense"})
    assert brief.chat_count() == brief.CHATS_ROOMS


def test_a_reading_another_process_is_writing_waits_and_takes_its_text(seams):
    # The page pressed Needs you while the morning-brief job read the same chats: both ran
    # the whole pipeline on the model (2026-11-16, every request twice in the ledger).
    thread("whatsapp", ROOM_A, at(11))
    out: list[dict] = []
    held = brief.state_dir() / ".chats.generating"
    held.parent.mkdir(parents=True, exist_ok=True)
    with open(held, "w") as other:  # stands in for the job's process
        fcntl.flock(other, fcntl.LOCK_EX)
        reader = threading.Thread(target=lambda: out.append(brief.read("tok", "chats", now=NOW)))
        reader.start()
        reader.join(0.5)
        assert reader.is_alive()  # waiting, not reading the chats a second time
        brief._store(f"{NOW:%Y-%m-%d}", "chats", "the job's text")
    reader.join(5)
    assert out[0]["text"] == "the job's text" and out[0]["cached"] is True
    assert seams.chat_calls == [] and seams.history_rooms == []


def test_how_he_chatted_waits_for_a_press_while_its_job_is_off(seams):
    # chat-review off on this box (2026-12-13): the page read the chats with this box's model
    # unasked. Its tick stays `off: True`; the job being off is the job's name.
    thread("whatsapp", ROOM_A, at(10))
    out = brief.read("tok", "conduct", now=NOW, job_off=True)
    assert out["off"] == "chat-review" and "text" not in out and "error" not in out
    assert seams.chat_calls == [] and seams.history_rooms == []
    brief._store(f"{NOW - timedelta(days=1):%Y-%m-%d}", "conduct", "Kept here.")
    assert brief.read("tok", "conduct", now=NOW, job_off=True)["text"] == "Kept here."
    out = brief.read("tok", "conduct", force=True, now=NOW, job_off=True)
    assert out["text"] == "one line" and seams.chat_calls


def test_a_part_unticked_stays_off_true_whatever_its_job_says(seams, tmp_path):
    switch(tmp_path, {})
    assert brief.read("tok", "conduct", now=NOW, job_off=True)["off"] is True

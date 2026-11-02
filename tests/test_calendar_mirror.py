"""calendar_mirror.py: a Google-shaped feed copied into a fake CalDAV collection."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

import pytest

from hai_surface import calendar_mirror as mirror
from hai_surface import calendars
from tests.support.fake_caldav import FakeCalDAV

SOURCE = "abcd1234"
OWNER = "me@example.com"
NOW = datetime(2026, 11, 2, 12, 0)
TARGET = "https://caldav.example/cal/"
PASSWORD = "hunter2-SECRET"


def attendee(who: str, stat: str) -> list[str]:
    return [f"ATTENDEE;CUTYPE=INDIVIDUAL;PARTSTAT={stat};CN=Someone;X-NUM-GUESTS=0:mailto:{who}"]


def vevent(uid: str, start: str, *extra: str, end: str | None = None) -> list[str]:
    return ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTART{start}", *([f"DTEND{end}"] if end else []),
            "DTSTAMP:20261101T080000Z", *extra, "END:VEVENT"]


ZONE = ["BEGIN:VTIMEZONE", "TZID:Europe/Brussels", "BEGIN:STANDARD", "DTSTART:19701025T030000",
        "TZOFFSETFROM:+0200", "TZOFFSETTO:+0100", "END:STANDARD", "END:VTIMEZONE"]
LONG = "Agenda " + "café été " * 20  # forces folding on multibyte text


def feed(*events: list[str], name: str = OWNER) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"X-WR-CALNAME:{name}", *ZONE,
             *(line for ev in events for line in ev), "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


ACCEPTED = vevent("acc@example.com", ";TZID=Europe/Brussels:20261109T100000",
                  "SUMMARY:Planning", f"DESCRIPTION:{LONG}", "LOCATION:Room 1",
                  "ORGANIZER;CN=Boss:mailto:boss@example.com", *attendee(OWNER, "ACCEPTED"),
                  "X-GOOGLE-CONFERENCE:https://meet.example.com/abc", "STATUS:CONFIRMED",
                  end=";TZID=Europe/Brussels:20261109T110000")
PENDING = vevent("pend@example.com", ":20261110T130000Z", "SUMMARY:Intro call",
                 "DESCRIPTION:<p>Hello <b>client</b></p>\\nSee you", "STATUS:CONFIRMED",
                 "ORGANIZER;CN=Client:mailto:client@example.com",
                 *attendee("client@example.com", "ACCEPTED"),
                 *attendee(OWNER.upper(), "NEEDS-ACTION"),
                 "BEGIN:VALARM", "ACTION:EMAIL", *attendee("client@example.com", "NEEDS-ACTION"),
                 "TRIGGER:-PT15M", "END:VALARM", end=":20261110T140000Z")
DECLINED = vevent("decl@example.com", ":20261111T090000Z", "SUMMARY:Skip me",
                  *attendee(OWNER, "DECLINED"), end=":20261111T100000Z")
SERIES = vevent("series@example.com", ":20261103T090000Z", "SUMMARY:Standup", "RRULE:FREQ=WEEKLY",
                *attendee(OWNER, "ACCEPTED"), end=":20261103T091500Z")
OVERRIDE = vevent("series@example.com", ":20261110T100000Z", "SUMMARY:Standup moved",
                  "RECURRENCE-ID:20261110T090000Z", *attendee(OWNER, "ACCEPTED"),
                  end=":20261110T101500Z")
ALLDAY = vevent("day@example.com", ";VALUE=DATE:20261112", "SUMMARY:Holiday",
                end=";VALUE=DATE:20261113")
OLD = vevent("old@example.com", ":20260901T090000Z", "SUMMARY:Long ago", end=":20260901T100000Z")
BUSY = vevent("busy@example.com", ":20261113T090000Z", "SUMMARY:Busy", "X-HAI-BUSY:1",
              end=":20261113T100000Z")
FULL = feed(ACCEPTED, PENDING, DECLINED, SERIES, OVERRIDE, ALLDAY, OLD, BUSY)


def name_of(uid: str) -> str:
    return f"{mirror.PREFIX}{hashlib.sha1(uid.encode()).hexdigest()}.ics"


class World:
    def __init__(self, monkeypatch, tmp_path):
        self.home = tmp_path / "state"
        monkeypatch.setenv("XDG_STATE_HOME", str(self.home))
        monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
        monkeypatch.delenv(mirror.PAST_ENV, raising=False)
        (tmp_path / "oj/connectors").mkdir(parents=True)
        (tmp_path / "oj/connectors/imap.json").write_text(json.dumps(
            {"email": "other@example.com", "password": "nope",
             "others": [{"email": "GMX@example.com", "password": PASSWORD}]}))
        self.write_pairing()
        self.text = FULL
        self.fake = FakeCalDAV()
        self.fetches = 0

        def fetch(cal_id):
            self.fetches += 1
            body = calendars._body(cal_id)
            body.parent.mkdir(parents=True, exist_ok=True)
            body.write_text(self.text)

        monkeypatch.setattr(calendars, "fetch", fetch)

    def write_pairing(self, **over):
        (self.home / "hai").mkdir(parents=True, exist_ok=True)
        (self.home / "hai/calendar-mirror.json").write_text(json.dumps(
            {"source": SOURCE, "account": "gmx@example.com", "target": TARGET, **over}))

    def run(self) -> str | None:
        return mirror.run(self.fake.transport, NOW)

    def body(self, uid: str) -> str:
        return self.fake.resources[self.fake.collection + name_of(uid)][1]


@pytest.fixture
def world(monkeypatch, tmp_path):
    return World(monkeypatch, tmp_path)


def unfolded(ics: str) -> str:
    return re.sub(r"\r\n[ \t]", "", ics)


def test_first_run_copies_the_right_events(world):
    world.fake.seed("mine.ics")
    assert world.run() == "put 4, unchanged 0, deleted 0, skipped declined 1, pending 1"
    mirrored = {p.rsplit("/", 1)[1] for p in world.fake.resources if "hai-mirror-" in p}
    assert mirrored == {name_of(u) for u in
                        ("acc@example.com", "pend@example.com", "series@example.com",
                         "day@example.com")}
    assert mirrored, "nothing was mirrored"
    for gone in ("decl@example.com", "old@example.com", "busy@example.com"):
        assert world.fake.collection + name_of(gone) not in world.fake.resources
    assert len(world.fake.bodies) == 4 and world.fetches == 1


def test_no_put_body_ever_carries_a_scheduling_line(world):
    world.run()
    assert world.fake.bodies, "no PUT happened"
    for body in world.fake.bodies:
        assert not re.search(r"ATTENDEE|ORGANIZER|X-GOOGLE|mailto:", body), body
    assert "Boss" not in unfolded(world.body("acc@example.com"))


def test_pending_invite_is_marked_tentative_once(world):
    world.run()
    body = unfolded(world.body("pend@example.com"))
    assert "SUMMARY:(?) Intro call" in body
    assert body.count("STATUS:") == 1 and "STATUS:TENTATIVE" in body
    assert "STATUS:CONFIRMED" not in body
    assert "<p>Hello <b>client</b></p>" in body  # the description is carried untouched
    assert "(?)" not in unfolded(world.body("acc@example.com"))
    assert "STATUS:CONFIRMED" in unfolded(world.body("acc@example.com"))


def test_override_travels_with_its_master_and_zone_with_its_events(world):
    world.run()
    series = world.body("series@example.com")
    assert series.count("BEGIN:VEVENT") == 2 and "RECURRENCE-ID:20261110T090000Z" in series
    assert "RRULE:FREQ=WEEKLY" in series
    timed = world.body("acc@example.com")
    assert "BEGIN:VTIMEZONE" in timed and "TZID:Europe/Brussels" in timed
    assert "BEGIN:VTIMEZONE" not in world.body("pend@example.com")
    assert "VALUE=DATE:20261112" in world.body("day@example.com")


def test_lines_are_folded_at_75_octets_and_multibyte_text_survives(world):
    world.run()
    body = world.body("acc@example.com")
    lines = body.split("\r\n")
    assert max(len(line.encode()) for line in lines) <= 75
    assert any(line.startswith(" ") for line in lines), "nothing was folded"
    assert f"DESCRIPTION:{LONG}" in unfolded(body)


def test_second_run_writes_nothing(world):
    world.run()
    world.fake.log.clear()
    assert world.run() == "put 0, unchanged 4, deleted 0, skipped declined 1, pending 1"
    assert world.fake.log == []


def test_a_feed_that_reorders_a_series_writes_nothing(world):
    # Google's feed lists a series' overrides in a different order on each fetch (2026-11-02).
    world.run()
    world.fake.log.clear()
    world.text = feed(ACCEPTED, PENDING, DECLINED, OVERRIDE, ALLDAY, SERIES, OLD, BUSY)
    assert world.run() == "put 0, unchanged 4, deleted 0, skipped declined 1, pending 1"
    assert world.fake.log == []


def test_a_new_dtstamp_alone_writes_nothing(world):
    # Google stamps every event with the time the feed was generated (2026-11-02).
    world.run()
    world.fake.log.clear()
    world.text = FULL.replace("DTSTAMP:20261101T080000Z", "DTSTAMP:20261102T113000Z")
    assert world.text != FULL
    assert world.run() == "put 0, unchanged 4, deleted 0, skipped declined 1, pending 1"
    assert world.fake.log == []


def test_removed_event_deletes_exactly_its_resource_and_never_a_foreign_one(world):
    mine = world.fake.collection + "mine.ics"
    world.fake.seed("mine.ics")
    world.run()
    world.text = feed(ACCEPTED, PENDING, DECLINED, SERIES, OVERRIDE, OLD, BUSY)  # all-day gone
    assert world.run() == "put 0, unchanged 3, deleted 1, skipped declined 1, pending 1"
    assert world.fake.calls("DELETE") == [world.fake.collection + name_of("day@example.com")]
    assert mine in world.fake.resources
    assert all(mine != p for _, p in world.fake.log)


def test_an_owner_who_declines_later_loses_the_copy(world):
    world.run()
    world.text = feed([ln.replace("ACCEPTED", "DECLINED") for ln in ACCEPTED])
    assert world.run().startswith("put 0, unchanged 0, deleted 4")
    assert not [p for p in world.fake.resources if "hai-mirror-" in p]


def test_an_etag_moved_behind_us_is_refetched_and_retried_once(world):
    world.run()
    world.fake.touch(name_of("acc@example.com"))
    world.text = world.text.replace("Room 1", "Room 2")
    assert world.run().startswith("put 1, unchanged 3")
    assert "Room 2" in world.body("acc@example.com")
    assert len(world.fake.calls("PROPFIND")) == 1  # the one etag refetch
    assert len(world.fake.calls("PUT")) == 4 + 2  # first run, then the refused PUT and its retry


def test_window_follows_the_setting_and_recurring_masters_stay(world, monkeypatch):
    monkeypatch.setenv(mirror.PAST_ENV, "100")
    assert world.run() == "put 5, unchanged 0, deleted 0, skipped declined 1, pending 1"
    assert world.fake.collection + name_of("old@example.com") in world.fake.resources
    old_series = vevent("old-series@example.com", ":20250101T090000Z", "RRULE:FREQ=DAILY",
                        end=":20250101T100000Z")
    world.text = feed(ACCEPTED, old_series)
    monkeypatch.delenv(mirror.PAST_ENV)
    world.run()
    assert world.fake.collection + name_of("old-series@example.com") in world.fake.resources


def test_owner_comes_from_calname_else_the_pairing(world):
    world.text = feed(DECLINED, ACCEPTED, name="Work")
    # "Work" is no address, so the owner is unknown and the decline is not recognised
    assert world.run().endswith("skipped declined 0, pending 0")
    world.write_pairing(owner=OWNER)
    assert "skipped declined 1" in world.run()


def test_corrupt_or_missing_files(world, capsys):
    (world.home / "hai/calendar-mirror.json").unlink()
    assert mirror.main() == 0 and "nothing paired" in capsys.readouterr().out
    assert world.fake.log == []
    (world.home / "hai/calendar-mirror.json").write_text("{nope")
    assert mirror.main() == 1 and "does not read" in capsys.readouterr().err
    world.write_pairing()
    (world.home / "hai/calendar-mirror-state.json").write_text("[1")
    with pytest.raises(mirror.MirrorError):
        world.run()
    assert (world.home / "hai/calendar-mirror-state.json").read_text() == "[1"
    assert world.fake.bodies == []


def test_login_is_found_among_the_others_and_never_printed(world, capsys, monkeypatch):
    assert mirror.imap_login("gmx@EXAMPLE.com") == ("GMX@example.com", PASSWORD)
    world.write_pairing(account="absent@example.com")
    with pytest.raises(mirror.MirrorError) as exc:
        world.run()
    assert PASSWORD not in str(exc.value) and "absent" not in str(exc.value)
    world.write_pairing()
    monkeypatch.setattr(mirror, "run", lambda: (_ for _ in ()).throw(mirror.MirrorError("x")))
    assert mirror.main() == 1
    assert PASSWORD not in capsys.readouterr().err


def test_an_empty_source_deletes_nothing(world):
    world.run()
    world.text = "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"
    world.fake.log.clear()
    with pytest.raises(mirror.MirrorError):
        world.run()
    assert world.fake.calls("DELETE") == []

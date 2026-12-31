"""calendar_mirror.py: a Google-shaped feed copied into a fake CalDAV collection."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

import pytest

from surface import calendar_mirror as mirror
from surface import calendars
from tests.support.fake_caldav import FakeCalDAV

SOURCE = "abcd1234"
OWNER = "me@example.com"
NOW = datetime(2026, 11, 2, 12, 0)
SERVER = "https://caldav.example"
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
        self.monkeypatch = monkeypatch
        (self.home / "pronis").mkdir(parents=True)
        (self.home / "pronis/calendars.json").write_text(json.dumps(
            [{"id": SOURCE, "name": "Work", "url": "https://source.example/feed.ics"}]))
        self.set()
        self.text = FULL
        self.texts: dict[str, str] = {}  # per calendar id, else `text`
        self.fake = FakeCalDAV()
        self.fetches = 0

        def fetch(cal_id):
            self.fetches += 1
            body = calendars._body(cal_id)
            body.parent.mkdir(parents=True, exist_ok=True)
            body.write_text(self.texts.get(cal_id, self.text))

        monkeypatch.setattr(calendars, "fetch", fetch)

    def set(self, **over):
        """The job's environment; a value of None unsets that variable."""
        env = {"SOURCE": "Work", "ACCOUNT": "gmx@example.com", "SERVER": SERVER, **over}
        for key in ("SOURCE", "ACCOUNT", "SERVER", "CALENDAR", "OWNER"):
            if env.get(key) is None:
                self.monkeypatch.delenv(mirror.ENV + key, raising=False)
            else:
                self.monkeypatch.setenv(mirror.ENV + key, env[key])

    def run(self) -> str | None:
        """The one pairing's line, without its "Work: " label."""
        line = mirror.run(self.fake.transport, NOW)
        return line.removeprefix("Work: ") if line else line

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
        assert not re.search(r"^(ATTENDEE|ORGANIZER|X-GOOGLE)|mailto:", body, re.M), body


def test_link_organizer_and_participants_ride_in_the_description(world):
    world.run()
    body = unfolded(world.body("acc@example.com"))
    assert ("DESCRIPTION:Meeting link: https://meet.example.com/abc\\n"
            "Organizer: Boss <boss@example.com>\\nParticipants:\\n"
            f"- Someone <{OWNER}> (accepted)\\n\\n{LONG.strip()}\r\n") in body
    assert body.count("DESCRIPTION:") == 1
    pending = unfolded(world.body("pend@example.com"))
    assert "- Someone <ME@EXAMPLE.COM> (not answered)" in pending
    assert "- Someone <client@example.com> (accepted)" in pending
    # The event's own properties stay ahead of its alarm, and the alarm keeps no attendee.
    assert pending.index("DESCRIPTION:") < pending.index("STATUS:TENTATIVE") \
        < pending.index("BEGIN:VALARM")
    assert "DESCRIPTION" not in unfolded(world.body("day@example.com"))


def test_html_description_is_made_plain_and_a_bare_link_survives(world):
    world.text = feed(vevent("html@example.com", ":20261110T130000Z", "SUMMARY:Booked",
                             "DESCRIPTION:<b>Booked by</b>\\nAnn\\, B<br>https://x.example",
                             "X-ALT-DESC;FMTTYPE=text/html:<html>Booked</html>",
                             "X-MOZ-GOOGLE-HTML-DESCRIPTION:true", end=":20261110T140000Z"),
                      vevent("outlook@example.com", ":20261110T150000Z", "SUMMARY:Webinar",
                             "DESCRIPTION:Cancel here <https://events.example/cancel>",
                             end=":20261110T160000Z"))
    world.run()
    html = unfolded(world.body("html@example.com"))
    assert "DESCRIPTION:Booked by\\nAnn\\, B\\nhttps://x.example\r\n" in html
    assert "X-ALT-DESC" not in html and "X-MOZ-GOOGLE-HTML" not in html
    assert "DESCRIPTION:Cancel here <https://events.example/cancel>\r\n" in \
        unfolded(world.body("outlook@example.com"))


def test_pending_invite_is_marked_tentative_once(world):
    world.run()
    body = unfolded(world.body("pend@example.com"))
    assert "SUMMARY:(?) Intro call" in body
    assert body.count("STATUS:") == 1 and "STATUS:TENTATIVE" in body
    assert "STATUS:CONFIRMED" not in body
    assert "Hello client\\n\\nSee you\r\n" in body  # the description, made plain
    assert "(?)" not in unfolded(world.body("acc@example.com"))
    assert "STATUS:CONFIRMED" in unfolded(world.body("acc@example.com"))


@pytest.mark.parametrize(
    ("summary", "marked"),
    [
        ('SUMMARY;LANGUAGE="en:gb":Intro', 'SUMMARY;LANGUAGE="en:gb":(?) Intro'),
        ("SUMMARY;X=" + '"a"' * 5000 + " no colon", "SUMMARY;X=" + '"a"' * 5000 + " no colon"),
    ],
)
def test_a_pending_summary_is_marked_after_its_quoted_parameters(summary, marked):
    assert marked in mirror._clean([summary], mark=True)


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
    assert LONG.strip() in unfolded(body)


def test_second_run_writes_nothing(world):
    world.run()
    world.fake.log.clear()
    assert world.run() == "put 0, unchanged 4, deleted 0, skipped declined 1, pending 1"
    assert world.fake.writes() == []


def test_a_feed_that_reorders_a_series_writes_nothing(world):
    # Google's feed lists a series' overrides in a different order on each fetch (2026-11-02).
    world.run()
    world.fake.log.clear()
    world.text = feed(ACCEPTED, PENDING, DECLINED, OVERRIDE, ALLDAY, SERIES, OLD, BUSY)
    assert world.run() == "put 0, unchanged 4, deleted 0, skipped declined 1, pending 1"
    assert world.fake.writes() == []


def test_a_new_dtstamp_alone_writes_nothing(world):
    # Google stamps every event with the time the feed was generated (2026-11-02).
    world.run()
    world.fake.log.clear()
    world.text = FULL.replace("DTSTAMP:20261101T080000Z", "DTSTAMP:20261102T113000Z")
    assert world.text != FULL
    assert world.run() == "put 0, unchanged 4, deleted 0, skipped declined 1, pending 1"
    assert world.fake.writes() == []


def test_a_new_sequence_alone_writes_nothing(world):
    # Luma's feed bumps every event's SEQUENCE (and DTSTAMP) on each fetch (2026-11-17).
    stamped = "DTSTAMP:20261101T080000Z"
    world.text = FULL.replace(stamped, stamped + "\r\nSEQUENCE:1794915000")
    world.run()
    world.fake.log.clear()
    world.text = FULL.replace(stamped, "DTSTAMP:20261102T113000Z\r\nSEQUENCE:1794915900")
    assert "SEQUENCE:1794915900" in world.text
    assert world.run() == "put 0, unchanged 4, deleted 0, skipped declined 1, pending 1"
    assert world.fake.writes() == []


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
    # the one etag refetch (discovery PROPFINDs are not on a resource)
    assert [p for p in world.fake.calls("PROPFIND") if "hai-mirror-" in p] == [
        world.fake.collection + name_of("acc@example.com")]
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
    # The env was written onto the entry by the first run; the pairing now carries the owner.
    calendars._edit(lambda found: found[0]["copy_into"].update(owner=OWNER))
    assert "skipped declined 1" in world.run()


def test_corrupt_state_file_stops_the_run(world):
    (world.home / "pronis/calendar-mirror-state.json").write_text("[1")
    with pytest.raises(mirror.MirrorError):
        world.run()
    assert (world.home / "pronis/calendar-mirror-state.json").read_text() == "[1"
    assert world.fake.bodies == []


def test_unset_job_does_nothing_and_touches_no_network(world, capsys):
    world.set(SOURCE=None, ACCOUNT=None, SERVER=None)
    assert world.run() is None
    assert mirror.main() == 0
    assert capsys.readouterr().out == ("calendar-mirror: nothing to copy "
                                       "(no calendar on Home has Copy into set)\n")
    assert world.fake.log == []


def test_a_partly_set_job_names_the_missing_variables(world, capsys):
    world.set(ACCOUNT=None, SERVER=None)
    assert mirror.main() == 1
    err = capsys.readouterr().err
    assert "PRONIS_CALENDAR_MIRROR_ACCOUNT" in err and "PRONIS_CALENDAR_MIRROR_SERVER" in err
    assert "PRONIS_CALENDAR_MIRROR_SOURCE" not in err
    assert world.fake.log == []


def test_source_is_matched_by_name_any_case_or_by_id(world):
    world.set(SOURCE="wORk")
    assert world.run().startswith("put 4")
    world.set(SOURCE=SOURCE)
    assert world.run().startswith("put 0, unchanged 4")


@pytest.mark.parametrize("wrong", ["Nope", "abcd9999"])
def test_an_env_source_matching_nothing_is_refused(world, wrong):
    world.set(SOURCE=wrong)
    with pytest.raises(mirror.MirrorError, match="0 calendars"):
        world.run()


def test_two_calendars_with_the_name_are_refused(world):
    (world.home / "pronis/calendars.json").write_text(json.dumps(
        [{"id": SOURCE, "name": "Work", "url": "https://a.example/x.ics"},
         {"id": "deadbeef", "name": "WORK", "url": "https://b.example/y.ics"}]))
    with pytest.raises(mirror.MirrorError, match="2 calendars"):
        world.run()


def test_target_is_found_by_display_name_and_not_created(world):
    world.fake.collections["/other/"] = "Birthdays"
    world.set(CALENDAR="WORK")
    assert world.run().startswith("put 4")
    assert world.fake.calls("MKCALENDAR") == []
    assert world.fake.calls("PUT")[0].startswith("/cal/hai-mirror-")


def test_absent_target_is_created_once_under_the_home_and_filled(world):
    world.set(CALENDAR="Mirror & Co")
    world.fake.resources.clear()
    assert world.run().startswith("put 4")
    assert world.fake.calls("MKCALENDAR") == ["/home/hai-mirror-co/"]
    assert world.fake.collections["/home/hai-mirror-co/"] == "Mirror & Co"
    assert all(p.startswith("/home/hai-mirror-co/hai-mirror-") for p in world.fake.calls("PUT"))
    world.fake.log.clear()
    assert world.run().startswith("put 0, unchanged 4")  # found by name the next time
    assert world.fake.calls("MKCALENDAR") == []


def test_target_name_defaults_to_the_sources_name(world):
    world.fake.collections.clear()
    world.run()
    assert world.fake.calls("MKCALENDAR") == ["/home/hai-work/"]


def test_a_name_with_no_letters_gets_a_hash_slug(world):
    world.fake.collections.clear()
    world.set(CALENDAR="***")
    world.run()
    slug = hashlib.sha1(b"***").hexdigest()[:8]
    assert world.fake.calls("MKCALENDAR") == [f"/home/hai-{slug}/"]


def test_discover_refuses_a_server_that_is_not_https(world):
    world.set(SERVER="http://caldav.example")
    with pytest.raises(mirror.MirrorError, match="Work: .*not https"):
        world.run()
    assert world.fake.log == []


def test_login_is_found_among_the_others_and_never_printed(world, capsys, monkeypatch):
    assert mirror.imap_login("gmx@EXAMPLE.com") == ("GMX@example.com", PASSWORD)
    world.set(ACCOUNT="absent@example.com")
    with pytest.raises(mirror.MirrorError) as exc:
        world.run()
    assert PASSWORD not in str(exc.value) and "absent" not in str(exc.value)
    world.set()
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


LUMA = "beef0001"
TALK = vevent("talk@luma.example", ":20261120T180000Z", "SUMMARY:AI meetup",
              "ORGANIZER;CN=Host:mailto:host@luma.example", end=":20261120T200000Z")


def add_luma(world, calendar: str = "My Calendar") -> None:
    """A second iCal calendar paired on Home into another collection of the same account."""
    world.fake.collections["/mine/"] = calendar
    world.texts[LUMA] = feed(TALK, name="Luma")
    found = json.loads((world.home / "pronis/calendars.json").read_text())
    found.append({"id": LUMA, "name": "Luma", "url": "https://luma.example/x.ics",
                  "copy_into": {"account": "gmx@example.com", "server": SERVER,
                                "calendar": calendar}})
    (world.home / "pronis/calendars.json").write_text(json.dumps(found))


def raw_run(world) -> str | None:
    return mirror.run(world.fake.transport, NOW)


def test_two_pairings_copy_into_their_own_calendars(world):
    add_luma(world)
    line = raw_run(world)
    assert line.startswith("Work: put 4,") and "Luma: put 1," in line
    assert "/mine/" + name_of("talk@luma.example") in world.fake.resources
    assert not [p for p in world.fake.resources if p.startswith("/cal/") and "talk" in p]
    state = json.loads((world.home / "pronis/calendar-mirror-state.json").read_text())
    assert state["version"] == 2 and len(state["pairs"]) == 2
    world.fake.log.clear()
    assert raw_run(world) == ("Work: put 0, unchanged 4, deleted 0, skipped declined 1, pending 1;"
                              " Luma: put 0, unchanged 1, deleted 0, skipped declined 0, pending 0")
    assert world.fake.writes() == []


def test_the_old_flat_state_moves_under_its_pairing_with_its_etags(world):
    world.run()  # the copies the previous version made
    path = world.home / "pronis/calendar-mirror-state.json"
    [pair] = json.loads(path.read_text())["pairs"].values()
    path.write_text(json.dumps(pair["names"]))  # the live file's shape: names at the top
    assert pair["names"], "the old state must hold copies"
    found = json.loads((world.home / "pronis/calendars.json").read_text())
    for c in found:
        c.pop("copy_into", None)
    (world.home / "pronis/calendars.json").write_text(json.dumps(found))
    world.fake.log.clear()
    assert world.run().startswith("put 0, unchanged 4, deleted 0")
    assert world.fake.writes() == []
    assert json.loads(path.read_text())["version"] == 2


def test_after_migration_the_env_is_ignored(world):
    world.run()
    found = json.loads((world.home / "pronis/calendars.json").read_text())
    found[0].pop("copy_into")
    (world.home / "pronis/calendars.json").write_text(json.dumps(found))
    line = raw_run(world)
    assert line == "stopped copying into Work: deleted 4"
    assert not [p for p in world.fake.resources if "hai-mirror-" in p]
    assert raw_run(world) is None  # the env does not bring the pairing back


def test_a_changed_target_moves_the_copies(world):
    add_luma(world)
    raw_run(world)
    world.fake.collections["/other/"] = "Events"
    found = json.loads((world.home / "pronis/calendars.json").read_text())
    found[1]["copy_into"]["calendar"] = "Events"
    (world.home / "pronis/calendars.json").write_text(json.dumps(found))
    line = raw_run(world)
    assert "Luma: put 1," in line and "stopped copying into My Calendar: deleted 1" in line
    talk = name_of("talk@luma.example")
    assert "/other/" + talk in world.fake.resources and "/mine/" + talk not in world.fake.resources
    assert any(p.startswith("/cal/hai-mirror-") for p in world.fake.resources)  # Work untouched


def test_one_failing_pairing_still_runs_the_others_and_fails_the_run(world):
    add_luma(world)
    world.texts[LUMA] = "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"
    with pytest.raises(mirror.MirrorError) as exc:
        raw_run(world)
    assert "Work: put 4," in str(exc.value) and "Luma: the source holds no events" in str(exc.value)

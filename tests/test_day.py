import sqlite3
import subprocess
import time
from datetime import UTC, date, datetime, timedelta

import pytest

from surface import day

NOW = datetime(2026, 10, 7, 21, 30).astimezone()


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch, tmp_path):
    """Neither the owner's Brave history, his live ActivityWatch (port 9 refuses) nor the
    identities his surface.env names: a shell that sourced it saw no commit as his."""
    monkeypatch.setenv("PRONIS_BRAVE_HISTORY", str(tmp_path / "no-brave" / "History"))
    monkeypatch.delenv("PRONIS_GIT_AUTHORS", raising=False)
    monkeypatch.setattr(day, "AW_URL", "http://127.0.0.1:9/api/0")


@pytest.fixture
def quiet_day(monkeypatch, tmp_path):
    """A day with no repositories, no ActivityWatch and no runs."""
    monkeypatch.setenv("PRONIS_CODE_ROOT", str(tmp_path / "code"))
    monkeypatch.setenv("PRONIS_JOURNAL_DIR", str(tmp_path / "Daily Journal"))
    monkeypatch.setattr(day, "activity", lambda start, end=None: None)
    monkeypatch.setattr(day.runs, "read", lambda: [])
    monkeypatch.setattr(day, "_written", lambda: NOW)
    return tmp_path / "Daily Journal"


def git(repo, *args, when=None):
    env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else {}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={"PATH": "/usr/bin:/bin", "HOME": str(repo), **env})


def test_todays_commits_by_this_checkout_only(tmp_path):
    repo = tmp_path / "code" / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "me@example.com")
    git(repo, "config", "user.name", "Me")
    git(repo, "commit", "-q", "--allow-empty", "-m", "yesterday's", when="2026-10-06T12:00:00")
    git(repo, "commit", "-q", "--allow-empty", "-m", "today's", when="2026-10-07T09:00:00")
    git(repo, "-c", "user.email=peer@example.com", "commit", "-q", "--allow-empty",
        "-m", "a teammate's", when="2026-10-07T10:00:00")
    (tmp_path / "code" / "not-a-repo").mkdir()
    found = day.commits(tmp_path / "code", day.midnight(NOW))
    assert [(r["repo"], r["subjects"]) for r in found] == [("proj", ["today's"])]


def test_a_checkout_with_no_identity_counts_no_commit_as_its_own(tmp_path, monkeypatch):
    # A new box with no git email: an empty --author filter would count every pulled
    # commit, the owner's included, as this person's day.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "code" / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "-c", "user.email=peer@example.com", "-c", "user.name=Peer", "commit", "-q",
        "--allow-empty", "-m", "someone else's", when="2026-10-07T10:00:00")
    assert day.commits(tmp_path / "code", day.midnight(NOW)) == []


def test_commits_by_every_identity_the_owner_lists(tmp_path, monkeypatch):
    """The other box commits under another email; PRONIS_GIT_AUTHORS names both."""
    repo = tmp_path / "code" / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "me@example.com")
    git(repo, "config", "user.name", "Me")
    git(repo, "commit", "-q", "--allow-empty", "-m", "here", when="2026-10-07T09:00:00")
    git(repo, "-c", "user.email=me+laptop@example.org", "commit", "-q", "--allow-empty",
        "-m", "other box", when="2026-10-07T10:00:00")
    git(repo, "-c", "user.email=peer@example.com", "commit", "-q", "--allow-empty",
        "-m", "a teammate's", when="2026-10-07T11:00:00")
    monkeypatch.setenv("PRONIS_GIT_AUTHORS", "me@example.com, me+laptop@example.org")
    found = day.commits(tmp_path / "code", day.midnight(NOW))
    assert [(r["repo"], r["subjects"]) for r in found] == [("proj", ["other box", "here"])]


def test_commits_carry_their_body_line_their_size_and_never_the_stash(tmp_path):
    repo = tmp_path / "code" / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "me@example.com")
    git(repo, "config", "user.name", "Me")
    (repo / "a.txt").write_text("one\ntwo\nthree\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "add a", "-m", "Why: the first line.\nSecond.",
        when="2026-10-07T09:00:00")
    git(repo, "commit", "-q", "--allow-empty", "-m", "bare", when="2026-10-07T10:00:00")
    (repo / "a.txt").write_text("one\nTWO\nthree\n")
    git(repo, "stash", "-q")
    found = day.commits(tmp_path / "code", day.midnight(NOW))
    assert len(found) == 1
    r = found[0]
    assert r["subjects"] == ["bare", "add a"]
    assert r["notes"] == ["", "Why: the first line."]
    assert r["changed"] == {"files": 1, "added": 3, "removed": 0}


T0 = "2026-10-21T09:00:00+00:00"


def _at(minutes: float) -> str:
    return (datetime.fromisoformat(T0) + timedelta(minutes=minutes)).isoformat()


def test_activity_counts_a_minute_two_boxes_saw_once(monkeypatch):
    # Here 09:00-09:30, there 09:20-09:40 (streaming one from the other): 40 min, not 50.
    afk = [{"timestamp": _at(0), "duration": 1800, "data": {"status": "not-afk"}, "_host": "here"},
           {"timestamp": _at(20), "duration": 1200, "data": {"status": "not-afk"}, "_host": "there"}]
    monkeypatch.setattr(day, "_events", lambda kind, *a: afk if kind == "afkstatus" else [])
    assert day.activity(NOW)["active_s"] == 2400


def test_activity_leaves_out_windows_nobody_was_at_and_the_desktop(monkeypatch):
    """The composition left in front all night counts only the minutes its box saw the owner;
    the bare desktop never counts, and another box's presence does not lend it any."""
    afk = [{"timestamp": _at(0), "duration": 600, "data": {"status": "not-afk"}, "_host": "here"},
           {"timestamp": _at(10), "duration": 8 * 3600, "data": {"status": "afk"}, "_host": "here"},
           {"timestamp": _at(60), "duration": 600, "data": {"status": "not-afk"}, "_host": "there"}]
    windows = [{"timestamp": _at(0), "duration": 8 * 3600, "data": {"app": "Hai-window", "title": "HAI OS"},
                "_host": "here"},
               {"timestamp": _at(0), "duration": 600, "data": {"app": "plasmashell", "title": "Desktop"},
                "_host": "here"}]
    monkeypatch.setattr(day, "_events", lambda kind, *a: afk if kind == "afkstatus" else windows)
    found = day.activity(NOW)
    assert found["active_s"] == 1200
    assert found["apps"] == [["Hai-window", 600]]
    assert found["titles"] == [["Hai-window: HAI OS", 600]]


def test_activity_names_the_windows_the_time_went_to(monkeypatch):
    def events(bucket, start, end=None):
        if "afk" in bucket:
            return [{"timestamp": T0, "duration": 600, "data": {"status": "not-afk"}, "_host": "here"}]
        return [{"timestamp": T0, "duration": 500, "data": {"app": "brave", "title": "Docs page"}, "_host": "here"},
                {"timestamp": T0, "duration": 10, "data": {"app": "brave", "title": "blip"}, "_host": "here"}]

    monkeypatch.setattr(day, "_events", events)
    found = day.activity(NOW)
    assert found["titles"] == [["brave: Docs page", 500]]


def test_activity_spans_every_box_aw_sync_brought_here(monkeypatch):
    """D.93: the other box's buckets arrive as `*-synced-from-<host>`; the day
    is read by bucket type, so its desk time and windows count too."""
    buckets = {"aw-watcher-afk_here": {"type": "afkstatus", "hostname": "here"},
               "aw-watcher-window_here": {"type": "currentwindow", "hostname": "here"},
               "aw-watcher-afk_there-synced-from-there": {"type": "afkstatus", "hostname": "there"},
               "aw-watcher-window_there-synced-from-there": {"type": "currentwindow", "hostname": "there"},
               "aw-stopwatch": {"type": "general.stopwatch"}}
    later = "2026-10-21T10:00:00+00:00"  # the other box's hour, apart from this one's
    events = {"aw-watcher-afk_here": [{"timestamp": T0, "duration": 600, "data": {"status": "not-afk"}}],
              "aw-watcher-afk_there-synced-from-there": [
                  {"timestamp": later, "duration": 900, "data": {"status": "not-afk"}},
                  {"timestamp": "2026-10-21T10:15:00+00:00", "duration": 50, "data": {"status": "afk"}}],
              "aw-watcher-window_here": [{"timestamp": T0, "duration": 600, "data": {"app": "kitty"}}],
              "aw-watcher-window_there-synced-from-there": [
                  {"timestamp": later, "duration": 900, "data": {"app": "brave"}}]}

    def get(path):
        return buckets if path == "buckets/" else events[path.split("/")[1]]

    monkeypatch.setattr(day, "_get", get)
    found = day.activity(NOW)
    assert found["active_s"] == 1500
    assert found["apps"] == [["brave", 900], ["kitty", 600]]


def test_the_first_save_writes_the_note_and_later_ones_replace_the_journal(quiet_day, monkeypatch):
    first = day.save("  Slept well.  ", now=NOW, reflection="A calm day.")
    assert first == {"note": "2026-10-07.md", "created": True}
    note = quiet_day / "2026-10-07.md"
    text = note.read_text()
    assert text.startswith("---\ndescription: Journal for Wednesday 7 October 2026.\n"
                           'categories: ["[[Daily Journal]]"]\n---\n')
    # Each heading carries the time its section was written.
    assert text.endswith("---\n\n## Journal · 21:30\n\nSlept well.\n\n"
                         "## The day · 21:30\n\n- Nothing recorded.\n\n"
                         "## Reflection #llmwritten · 21:30\n\nA calm day.\n")
    assert day.read(NOW)["journal"]["text"] == "Slept well."
    # The box sends the whole text again: the machine's part stays, the owner's is
    # replaced, and only the journal's heading takes the new time.
    monkeypatch.setattr(day, "_written", lambda: NOW.replace(minute=45))
    again = day.save("Slept well.\nOne more thing.", base="Slept well.",
                     now=NOW.replace(minute=45), reflection="Another reflection.")
    assert again == {"note": "2026-10-07.md", "created": False}
    assert note.read_text() == text.replace("Slept well.\n", "Slept well.\nOne more thing.\n") \
        .replace("## Journal · 21:30", "## Journal · 21:45")


def test_a_journal_edited_since_the_page_read_it_is_not_overwritten(quiet_day):
    day.save("From the page.", now=NOW)
    note = quiet_day / "2026-10-07.md"
    note.write_text(note.read_text().replace("From the page.", "Fixed in Obsidian."))
    edited = note.read_text()
    answer = day.save("From the page, longer.", base="From the page.", now=NOW)
    assert answer == {"note": "2026-10-07.md", "conflict": "Fixed in Obsidian."}
    assert note.read_text() == edited
    # The page records the conflict as its base; the second save replaces it.
    day.save("From the page, longer.", base="Fixed in Obsidian.", now=NOW)
    assert "## Journal · 21:30\n\nFrom the page, longer.\n\n## The day" in note.read_text()


def test_an_earlier_days_journal_is_edited_and_its_machine_part_kept(quiet_day, monkeypatch):
    from surface.handlers.pages import save_journal

    today = date.today()
    written = datetime.combine(today, datetime.min.time()).replace(hour=9, minute=5).astimezone()
    monkeypatch.setattr(day, "_written", lambda: written)
    past, older = (today - timedelta(days=1)).isoformat(), (today - timedelta(days=2)).isoformat()
    quiet_day.mkdir()
    note = quiet_day / f"{past}.md"
    note.write_text("## Journal · 22:00\n\nTired.\n\n## The day · 22:00\n\n- Kept.\n\n"
                    "## Reflection #llmwritten · 22:00\n\nThat night's.\n")
    answer = save_journal(None, None, "Tired.\nThen a walk.", "Tired.", date=past)
    assert answer == {"note": f"{past}.md", "created": False}
    # Only the journal moved, stamped with the day it was written on.
    assert note.read_text() == (f"## Journal · {written:%-d %b} 09:05\n\nTired.\nThen a walk.\n\n"
                                "## The day · 22:00\n\n- Kept.\n\n"
                                "## Reflection #llmwritten · 22:00\n\nThat night's.\n")
    # Edited in Obsidian since the page read it: left alone, as today's note is.
    assert save_journal(None, None, "Overwrite.", "Tired.", date=past) == \
        {"note": f"{past}.md", "conflict": "Tired.\nThen a walk."}
    # A day with no note gets one with the owner's words and that day's facts, never
    # today's reflection.
    assert save_journal(None, None, "Forgot to write.", "", date=older) == \
        {"note": f"{older}.md", "created": True}
    made = (quiet_day / f"{older}.md").read_text()
    assert "Forgot to write." in made and "## The day" in made and "Reflection" not in made
    with pytest.raises(ValueError, match="objective"):
        save_journal(None, None, "Aim.", "", section="objective", date=past)
    with pytest.raises(ValueError, match="future"):
        save_journal(None, None, "Later.", "", date=(today + timedelta(days=1)).isoformat())


def test_a_note_with_its_journal_last_is_rewritten_journal_first(quiet_day):
    note = quiet_day / "2026-10-07.md"
    quiet_day.mkdir()
    note.write_text("---\ndescription: x\n---\n\n## The day\n\n- facts\n\n"
                    "## Reflection #llmwritten\n\nCalm.\n\n## Journal\n\nOld words.\n"
                    "## My own heading\n\nStill mine.\n")
    assert day.journal_text(note.read_text()) == "Old words.\n## My own heading\n\nStill mine."
    day.save("New words.", base=day.journal_text(note.read_text()), now=NOW)
    assert note.read_text() == ("---\ndescription: x\n---\n\n## Journal · 21:30\n\nNew words.\n\n"
                                "## The day\n\n- facts\n\n## Reflection #llmwritten\n\nCalm.\n")


def test_words_typed_into_the_note_in_obsidian_are_the_journal_and_survive(quiet_day):
    # The shape the owner writes: straight under the front matter, no heading, and a
    # heading of their own after the machine's sections.
    note = quiet_day / "2026-10-07.md"
    quiet_day.mkdir()
    note.write_text(f"---\ndescription: x\n---\nTyped above.\n{day.MORNING}\n\nGo.\n\n"
                    "## Evening #llmwritten \n\nPasted by hand.\n")
    day.set_reflection("A reflection.", now=NOW)
    text = note.read_text()
    # A heading tagged `#llmwritten` is machine text even when pasted in: kept, not "yours".
    assert day.journal_text(text) == "Typed above."
    assert text.index("## Journal") < text.index("Typed above.") < text.index(day.MORNING)
    assert text.index(day.MORNING) < text.index(day.REFLECTION) < text.index("Pasted by hand.")
    assert "Go." in text and "A reflection." in text


def test_the_morning_objective_opens_the_note_and_every_later_write_keeps_it(quiet_day):
    note = quiet_day / "2026-10-07.md"
    assert day.objective(NOW) == {"on": True, "text": ""}
    assert day.save_objective("Ship the objective box.", now=NOW) == \
        {"note": "2026-10-07.md", "created": True}
    day.set_morning("Start with the box.", now=NOW)
    day.save("Slept well.", now=NOW, reflection="Calm.")
    text = note.read_text()
    assert text.endswith("---\n\n## Objective · 21:30\n\nShip the objective box.\n\n"
                         "## Journal · 21:30\n\nSlept well.\n\n"
                         "## Morning #llmwritten · 21:30\n\nStart with the box.\n\n"
                         "## The day · 21:30\n\n- Nothing recorded.\n\n"
                         "## Reflection #llmwritten · 21:30\n\nCalm.\n")
    # The objective is not the journal, and the journal is not the objective.
    assert day.journal_text(text) == "Slept well."
    assert day.objective(NOW)["text"] == "Ship the objective box."
    # The same base check as the journal: an Obsidian edit is answered, not overwritten.
    note.write_text(text.replace("Ship the objective box.", "Fixed in Obsidian."))
    assert day.save_objective("From the page.", base="Ship the objective box.", now=NOW) == \
        {"note": "2026-10-07.md", "conflict": "Fixed in Obsidian."}
    day.save_objective("From the page.", base="Fixed in Obsidian.", now=NOW)
    assert day.objective(NOW)["text"] == "From the page."
    assert day.journal_text(note.read_text()) == "Slept well."


def test_owner_text_a_sync_dropped_comes_back_on_the_next_read_or_write(quiet_day):
    """2026-11-16: the other box started the day's note afresh and Obsidian Sync
    carried its copy over this one, so the objective typed here at 10:16 was gone."""
    note = quiet_day / "2026-10-07.md"
    day.save_objective("Ship the objective box.", now=NOW)
    day.save("Slept well.", now=NOW)
    # What the other box's morning wrote, synced over this box's note.
    note.write_text("---\ndescription: x\n---\n\n## Journal\n\n"
                    "## Morning #llmwritten · 13:34\n\nFrom the other box.\n")
    assert day.objective(NOW)["text"] == "Ship the objective box."
    text = note.read_text()
    assert text == ("---\ndescription: x\n---\n\n## Objective · 21:30\n\nShip the objective box.\n\n"
                    "## Journal · 21:30\n\nSlept well.\n\n"
                    "## Morning #llmwritten · 13:34\n\nFrom the other box.\n")
    # The other box creating the note before this box's is synced in gets it too.
    note.unlink()
    day.set_morning("Fresh.", now=NOW)
    assert day.objective(NOW)["text"] == "Ship the objective box."
    assert day.journal_text(note.read_text()) == "Slept well."
    # An edit made elsewhere is the owner's newer text: it is kept, and then kept again.
    note.write_text(note.read_text().replace("Ship the objective box.", "Edited on the phone."))
    assert day.objective(NOW)["text"] == "Edited on the phone."
    note.write_text("## Journal\n")
    assert day.objective(NOW)["text"] == "Edited on the phone."
    assert day.read(NOW)["journal"]["text"] == "Slept well."


def test_an_objective_typed_below_the_journal_in_obsidian_moves_first(quiet_day):
    note = quiet_day / "2026-10-07.md"
    quiet_day.mkdir()
    note.write_text("---\ndescription: x\n---\n\n## Journal\n\nWords.\n\n## Objective\n\nAim.\n")
    day.set_reflection("A reflection.", now=NOW)
    assert note.read_text().startswith("---\ndescription: x\n---\n\n## Objective\n\nAim.\n\n"
                                       "## Journal")


def test_no_folder_or_no_words_is_refused(quiet_day, monkeypatch):
    with pytest.raises(ValueError, match="empty"):
        day.save("   ", now=NOW)
    monkeypatch.delenv("PRONIS_JOURNAL_DIR")
    with pytest.raises(ValueError, match="PRONIS_JOURNAL_DIR"):
        day.save("words", now=NOW)
    assert not quiet_day.exists()


def test_summary_names_desk_time_commits_and_runs():
    text = day.summary({
        "activity": {"active_s": 3 * 3600 + 5 * 60, "apps": [["konsole", 9], ["brave", 5]]},
        "commits": [{"repo": "pronis", "subjects": [f"c{i}" for i in range(7)]}],
        "runs": {"count": 2, "cost_usd": 0.4},
    })
    assert text == ("- 3 h 05 at the desk, mostly in konsole, brave.\n"
                    "- 7 commits in 1 repositories:\n"
                    "  - pronis: c0; c1; c2; c3; c4 (+2 more)\n"
                    "- 2 agent runs (coding and research), $0.40.")


def test_a_past_day_stops_at_its_own_midnight(tmp_path):
    repo = tmp_path / "code" / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "me@example.com")
    git(repo, "config", "user.name", "Me")
    git(repo, "commit", "-q", "--allow-empty", "-m", "yesterday's", when="2026-10-06T12:00:00")
    git(repo, "commit", "-q", "--allow-empty", "-m", "today's", when="2026-10-07T09:00:00")
    today = day.midnight(NOW)
    found = day.commits(tmp_path / "code", day.midnight(today.replace(day=6)), today)
    assert [(r["repo"], r["subjects"]) for r in found] == [("proj", ["yesterday's"])]


def test_brave_history_today_without_internal_pages(tmp_path, monkeypatch):
    history = tmp_path / "History"
    db = sqlite3.connect(history)
    db.executescript("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT);"
                     "CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER,"
                     " visit_time INTEGER);")
    start = day.midnight(NOW)
    chrome = lambda dt: int((dt.timestamp() + day.CHROME_EPOCH_S) * 1_000_000)  # noqa: E731
    pages = [(1, "https://example.com/a", "Page A"), (2, "https://example.com/b", ""),
             (3, "https://other.org/", "<b>Other</b>"), (4, "brave://settings/", "Settings"),
             (5, "https://old.net/", "Yesterday")]
    db.executemany("INSERT INTO urls VALUES (?,?,?)", pages)
    hour = 3600
    db.executemany("INSERT INTO visits (url, visit_time) VALUES (?,?)", [
        (1, chrome(start) + 1 * hour * 10**6), (2, chrome(start) + 2 * hour * 10**6),
        (3, chrome(start) + 3 * hour * 10**6), (4, chrome(start) + 4 * hour * 10**6),
        (5, chrome(start) - hour * 10**6)])
    db.commit()
    db.close()
    monkeypatch.setenv("PRONIS_BRAVE_HISTORY", str(history))
    monkeypatch.setattr(day, "_events", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    web = day.browsing(start)
    assert web == {"visits": 3, "sites": [("example.com", 2), ("other.org", 1)],
                   "titles": ["<b>Other</b>", "Page A"], "tabs": []}
    assert "example.com (2)" in day.summary({"activity": None, "commits": [], "browsing": web,
                                             "runs": {"count": 0, "cost_usd": 0}})


def test_no_brave_history_leaves_the_section_out(tmp_path):
    assert day.browsing(day.midnight(NOW)) is None


def test_tabs_are_brave_window_titles_with_time(monkeypatch):
    def event(app, title, duration):
        return {"duration": duration, "data": {"app": app, "title": title}}
    monkeypatch.setattr(day, "_events", lambda *a, **k: [
        event("Brave-browser", "Docs - Brave", 600), event("brave", "Docs - Brave", 300),
        event("Brave-browser", "Mail - Brave", 120), event("kitty", "Docs - Brave", 9000),
        event("Brave-browser", "Brave", 0)])
    web = day.browsing(day.midnight(NOW))
    assert web["tabs"] == [["Docs", 900], ["Mail", 120]]
    assert "Docs" in day.summary({"activity": None, "commits": [], "browsing": web,
                                  "runs": {"count": 0, "cost_usd": 0}})


def test_the_note_tells_a_repository_by_its_summary_when_it_has_one():
    view = {"activity": None, "browsing": None, "runs": {"count": 0, "cost_usd": 0},
            "commits": [{"repo": "a", "subjects": ["x", "y"], "notes": ["", ""],
                         "changed": {}},
                        {"repo": "b", "subjects": ["z"], "notes": [""], "changed": {}}]}
    text = day.summary(view, {"repos": {"a": "A moved."}, "overall": "The day moved."})
    assert text.splitlines() == ["- 3 commits in 2 repositories: The day moved.",
                                 "  - a (2): A moved.", "  - b: z"]
    assert day.summary(view).splitlines()[1] == "  - a: x; y"


PAST = date(2026, 10, 7)


def test_a_date_is_a_real_day_no_later_than_today_and_today_is_the_live_path():
    today = date(2026, 10, 14)
    assert day.parse_date(None, today) is None
    assert day.parse_date("2026-10-14", today) is None
    assert day.parse_date("2026-10-07", today) == PAST
    for bad in ("7/10/2026", "2026-1-7", "2026-10-07T00:00", "tomorrow", "", 20261007):
        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            day.parse_date(bad, today)
    with pytest.raises(ValueError, match="not a day"):
        day.parse_date("2026-02-30", today)
    with pytest.raises(ValueError, match="in the future"):
        day.parse_date("2026-10-15", today)


def test_a_past_day_shows_only_that_day(quiet_day, tmp_path, monkeypatch):
    repo = tmp_path / "code" / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "me@example.com")
    git(repo, "config", "user.name", "Me")
    for subject, when in (("the day before", "2026-10-06T23:30:00"),
                          ("that day", "2026-10-07T09:00:00"),
                          ("the day after", "2026-10-08T00:30:00")):
        git(repo, "commit", "-q", "--allow-empty", "-m", subject, when=when)
    at = lambda stamp: {"lane": "coder", "at": stamp, "cost_usd": 0.5}  # noqa: E731
    monkeypatch.setattr(day.runs, "read", lambda: [
        at("2026-10-06T23:30:00"), at("2026-10-07T09:00:00"), at("2026-10-07T23:59:00"),
        at("2026-10-08T00:30:00")])
    seen = []
    monkeypatch.setattr(day, "activity", lambda start, end=None: seen.append(end))
    (tmp_path / "Daily Journal").mkdir()
    (tmp_path / "Daily Journal" / "2026-10-07.md").write_text(
        f"{day.MORNING}\n\nGo.\n\n## Journal\n\nThat day's note.\n")
    found = day.read(day.noon(PAST))
    assert found["date"] == "2026-10-07"
    assert [r["subjects"] for r in found["commits"]] == [["that day"]]
    assert found["runs"] == {"count": 2, "cost_usd": 1.0}
    assert found["journal"]["text"] == "That day's note."
    assert [e.date() for e in seen] == [date(2026, 10, 8)]


def test_today_has_no_end_bound(quiet_day, monkeypatch):
    seen = []
    monkeypatch.setattr(day, "activity", lambda start, end=None: seen.append(end))
    day.read()
    assert seen == [None]


def test_a_repository_reached_through_a_renamed_folders_link_counts_once(tmp_path):
    """A rename leaves the old name as a link (hai-os -> pronis, hai-surface -> surface):
    each checkout is listed once, by its real path, and a turn that worked under the
    old name is still priced on it."""
    from surface import agent_spend

    root = tmp_path / "code"
    for repo in ("pronis", "pronis/surface"):
        (root / repo / ".git").mkdir(parents=True)
    (root / "hai-os").symlink_to("pronis")
    (root / "pronis" / "hai-surface").symlink_to("surface")
    assert day.repositories(root) == [root / "pronis", root / "pronis" / "surface"]

    rows = [{"repo": "pronis/surface"}]
    claude = {(f"{root}/hai-os/hai-surface/src", ()): 1.0}
    priced = day.priced(rows, root, f"{NOW:%Y-%m-%d}", claude, {})
    assert priced[0].get("cost") == {"subscription_usd": 1.0}
    assert agent_spend  # the module the other pricing tests read through


def test_each_repository_is_priced_by_where_its_agents_ran(tmp_path):
    """Claude Code's API-equivalent, omp's paid money and local tokens land on the
    deepest repository holding the turn's directory, never on the composition around a sidecar."""
    import json

    from surface import agent_spend

    root = tmp_path / "code"
    for repo in ("pronis", "hai-os/surface", "pronis/context"):
        (root / repo / ".git").mkdir(parents=True)
    rows = [{"repo": "pronis"}, {"repo": "hai-os/surface"}, {"repo": "quiet"}]
    when = NOW.astimezone().isoformat()
    (tmp_path / "claude" / "p").mkdir(parents=True)
    (tmp_path / "claude" / "p" / "s.jsonl").write_text("".join(json.dumps({
        "type": "assistant", "timestamp": when, "requestId": f"r{i}", "cwd": cwd,
        "message": {"id": f"m{i}", "model": "claude-opus-5", "usage": {"output_tokens": 100_000}},
    }) + "\n" for i, cwd in enumerate([f"{root}/pronis", f"{root}/hai-os/surface/src",
                                         f"{root}/pronis/context"])))
    sessions = tmp_path / "omp" / "profiles" / "door" / "agent" / "sessions" / "x"
    sessions.mkdir(parents=True)
    usage = lambda total, cost: {"totalTokens": total, "cost": {"total": cost}}  # noqa: E731
    (sessions / "a.jsonl").write_text("\n".join(json.dumps(r) for r in (
        {"type": "session", "cwd": f"{root}/hai-os/surface"},
        {"type": "message", "timestamp": when,
         "message": {"provider": "hai", "model": "hai-local", "usage": usage(1500, 0)}},
        {"type": "message", "timestamp": when,
         "message": {"provider": "hai", "model": "any-local", "usage": usage(500, 0)}},
        {"type": "message", "timestamp": when,
         "message": {"provider": "openrouter", "model": "x/y", "usage": usage(10, 0.25)}},
    )) + "\n")
    (tmp_path / "omp" / "profiles" / "hai").symlink_to("door")  # the old name kept as a link: one file, one count
    today = f"{NOW:%Y-%m-%d}"
    priced = day.priced(rows, root, today,
                        agent_spend.AgentSpend(tmp_path / "claude").by_place(today),
                        agent_spend.omp_by_cwd(today, tmp_path / "omp"))
    assert [r.get("cost") for r in priced] == [
        {"subscription_usd": 2.5},
        {"subscription_usd": 2.5, "paid_usd": 0.25, "local_tokens": 2000},
        None,  # nothing ran there: no cost at all, never zeros
    ]


def test_a_turn_is_priced_where_its_edits_and_commands_went(tmp_path):
    """A session started in one repository often works in another (fabrile
    fixing ingram-cloud-sdks by `cd`, the composition editing a sidecar): each turn's
    cost follows the files it edited and the directories its commands entered,
    split evenly between repositories. A turn that touched nothing is charged
    where its session last worked, and to its cwd before the session went anywhere."""
    import json

    from surface import agent_spend

    root = tmp_path / "code"
    for repo in ("pronis", "hai-os/surface", "sdks"):
        (root / repo / ".git").mkdir(parents=True)
    rows = [{"repo": "pronis"}, {"repo": "hai-os/surface"}, {"repo": "sdks"}]
    when = NOW.astimezone().isoformat()
    cwd = f"{root}/pronis"

    def record(turn: str, *tools: tuple[str, dict]) -> dict:
        content = [{"type": "tool_use", "name": n, "input": i} for n, i in tools]
        return {"type": "assistant", "timestamp": when, "requestId": turn, "cwd": cwd,
                "message": {"id": turn, "model": "claude-opus-5", "content": content or
                            [{"type": "thinking"}], "usage": {"output_tokens": 100_000}}}

    turns = [
        # One response over two records: usage on both, the edit only on the second.
        record("r0"),  # before any tool call: the session's cwd
        record("r1"),
        record("r1", ("Edit", {"file_path": f"{root}/hai-os/surface/x.py"})),
        record("r2", ("Bash", {"command": f"cd {root}/sdks && git commit -q -m x"}),
               ("Write", {"file_path": f"{root}/pronis/notes.md"})),
        record("r3", ("Write", {"file_path": f"{tmp_path}/scratch/probe.py"})),
        record("r4", ("Bash", {"command": "git -C ../sdks log -1"})),
        record("r5"),  # answering about what r4 found: still in sdks
    ]
    (tmp_path / "claude" / "p").mkdir(parents=True)
    (tmp_path / "claude" / "p" / "s.jsonl").write_text(
        "".join(json.dumps(t) + "\n" for t in turns))
    today = f"{NOW:%Y-%m-%d}"
    priced = day.priced(rows, root, today,
                        agent_spend.AgentSpend(tmp_path / "claude").by_place(today), {})
    assert [r.get("cost") for r in priced] == [
        {"subscription_usd": 6.25},  # r0, half of r2, all of r3 (scratch is no repository)
        {"subscription_usd": 2.5},   # r1, moved off the composition by its second record
        {"subscription_usd": 6.25},  # half of r2, all of r4 and r5
    ]


@pytest.mark.parametrize("when, midnight_utc", [
    # Clocks go back at 03:00 on 25 Oct: midnight is still summer time (+02:00).
    (datetime(2026, 10, 25, 15, 0), datetime(2026, 10, 24, 22, 0, tzinfo=UTC)),
    # Clocks go forward at 02:00 on 29 Mar: midnight is still winter time (+01:00).
    (datetime(2026, 3, 29, 15, 0), datetime(2026, 3, 28, 23, 0, tzinfo=UTC)),
])
def test_midnight_on_a_clock_change_day_is_the_real_local_midnight(monkeypatch, when, midnight_utc):
    monkeypatch.setenv("TZ", "Europe/Brussels")
    time.tzset()
    try:
        assert day.midnight(when).timestamp() == midnight_utc.timestamp()
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_journal_read_takes_an_obsidian_edit_and_nothing_of_the_day(quiet_day, monkeypatch):
    from surface.handlers.pages import read_journal

    def slow(*args, **kwargs):
        raise AssertionError("the journal read priced the day's commits")

    monkeypatch.setattr(day, "priced", slow)
    monkeypatch.setattr(day, "commits", slow)
    quiet_day.mkdir()
    note = quiet_day / f"{date.today():%Y-%m-%d}.md"
    note.write_text("## Objective\n\nShip it.\n\n## Journal\n\nTyped in Obsidian.\n")
    found = read_journal(None, None)
    assert found == {"date": f"{date.today():%Y-%m-%d}",
                     "journal": {"on": True, "written": True, "text": "Typed in Obsidian."},
                     "objective": {"on": True, "text": "Ship it."}}


def test_a_section_two_boxes_wrote_at_once_keeps_one_copy(quiet_day):
    """2026-12-11: both boxes wrote the evening at 18:15 and Obsidian Sync merged the
    two bodies under one heading, a blank line doubled between them; the page then
    showed both reflections, filling the brief to its eight lines."""
    note = quiet_day / "2026-10-07.md"
    quiet_day.mkdir()
    note.write_text("## Journal\n\nWords.\n\n"
                    "## The day · 18:15\n\n- Desk 7 h.\n- 3 commits.\n\n\n- Desk 7 h.\n- 4 commits.\n\n"
                    "## Reflection #llmwritten · 18:15\n\nThis box.\nSecond line.\n\n\nOther box.\n\n"
                    "## Notes #llmwritten\n\nPasted.\n\n\nKept whole.\n")
    sections = day.split(note.read_text())[2]
    assert sections[day.REFLECTION] == "This box.\nSecond line."
    assert sections[day.THE_DAY] == "- Desk 7 h.\n- 3 commits."
    # A section the owner pasted and tagged is his text: never cut.
    assert sections["## Notes #llmwritten"] == "Pasted.\n\n\nKept whole."
    # Left under two headings, the stamps say which is newer: that copy stays.
    assert day.split("## Reflection #llmwritten · 18:10\n\nA.\n\n"
                     "## Reflection #llmwritten · 18:15\n\nB.\n")[2] == {day.REFLECTION: "B."}
    # The next write puts the one copy back.
    day.set_reflection("This box.\nSecond line.", now=NOW)
    assert "Other box." not in note.read_text() and "Kept whole." in note.read_text()


def test_a_section_two_boxes_both_wrote_keeps_only_the_newer_copy():
    """Obsidian Sync merged two boxes' writes of 2026-12-10 into one note holding
    `## The day` and `## Reflection` twice; the copies were glued under one heading
    on every later write. The newer copy of each wins, wherever the merge put it."""
    note = ("---\ndescription: x\n---\n\n## Journal\n\nmine\n\n"
            f"## The day · 18:22\n\n- evening facts\n\n{day.REFLECTION} · 18:22\n\nlater words\n\n"
            f"## The day · 11 Dec 04:01\n\n- whole-day facts\n\n{day.REFLECTION} · 16:58\n\nearlier words\n")
    _, owner, sections, stamps = day.split(note)
    assert owner == "mine"
    assert sections[day.THE_DAY] == "- whole-day facts"
    assert sections[day.REFLECTION] == "later words"
    assert stamps == {day.THE_DAY: "11 Dec 04:01", day.REFLECTION: "18:22"}

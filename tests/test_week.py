"""The Morning page's week review: the last finished work week, read from its journal notes."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from surface import brief, day, week

SUNDAY = datetime(2026, 11, 15, 20, 0).astimezone()
WEDNESDAY = datetime(2026, 11, 18, 9, 0).astimezone()


@pytest.fixture
def seams(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(brief.WEEKEND_ENV, raising=False)
    journal = tmp_path / "journal"
    journal.mkdir()
    monkeypatch.setattr(day, "journal_dir", lambda: journal)
    calls: list[dict] = []

    def chat(token, system, user, local_only=False):
        calls.append({"system": system, "user": user})
        if system.startswith(week.DAY_SYSTEM):
            return "A day of work."
        return "You spent the week on the launch. You could rest now."

    monkeypatch.setattr(brief, "chat", chat)
    return journal, calls


def test_the_week_is_the_last_one_over():
    assert week.monday(SUNDAY) == date(2026, 11, 9)
    assert week.monday(datetime(2026, 11, 14, 9, 0).astimezone()) == date(2026, 11, 9)
    # On a workday the current week is not over: the one before.
    assert week.monday(WEDNESDAY) == date(2026, 11, 9)
    assert week.monday(datetime(2026, 11, 16, 9, 0).astimezone()) == date(2026, 11, 9)
    assert [d.day for d in week.workdays(date(2026, 11, 9))] == [9, 10, 11, 12, 13]


def test_reads_each_note_whole_and_names_the_missing_days(seams, monkeypatch):
    journal, calls = seams
    for d in (9, 11, 13):
        (journal / f"2026-11-{d:02d}.md").write_text(
            f"---\ntags: [journal]\n---\nWrote on the {d}th.\n\n## The day\n{d} commits in pronis.\n\n"
            f"## Morning #llmwritten\nYou could tag the release.\n\n## Reflection #llmwritten\n"
            f"The day {d} went well.\n", encoding="utf-8")
    why = journal.parent / "WHY.md"
    why.write_text("Money first.\n", encoding="utf-8")
    monkeypatch.setenv("PRONIS_BRIEF_WHY", str(why))
    # A weekend note is not part of the work week.
    (journal / "2026-11-14.md").write_text("SATURDAY TEXT\n", encoding="utf-8")

    out = week.read("token", now=SUNDAY)

    assert out["text"] == "You spent the week on the launch.\nYou could rest now."
    assert out["date"] == "2026-11-09"
    assert out["missing"] == ["Tuesday 10 November", "Thursday 12 November"]
    days = [c for c in calls if c["system"].startswith(week.DAY_SYSTEM)]
    assert len(days) == 3
    assert "Wrote on the 9th." in days[0]["user"] and "9 commits in pronis." in days[0]["user"]
    # 2026-12-19: the model's own suggestions came back as the owner's stalled threads.
    assert all("went well" not in c["user"] and "tag the release" not in c["user"] for c in calls)
    assert all("tags:" not in c["user"] and "SATURDAY" not in c["user"] for c in calls)
    final = calls[-1]
    assert final["system"].startswith(week.WEEK_SYSTEM)
    assert '<data name="why">\nMoney first.\n</data>' in final["user"], "WHY.md as written"
    assert "No note was written on Tuesday 10 November, Thursday 12 November." in final["system"]

    # Kept: a second ask, from the job or the page, asks the model nothing.
    assert week.read("token", now=SUNDAY) == {
        "part": "week", "date": "2026-11-09", "text": out["text"], "cached": True,
        "note": "2026-W46.md"}
    assert len(calls) == 4


def test_a_week_without_notes_is_an_error_and_never_kept(seams):
    _, calls = seams
    out = week.read("token", now=SUNDAY)
    assert out["error"] == "no journal note was found for that week"
    assert not calls
    assert brief.cached("week-2026-11-09") == {}


def test_a_model_failure_is_one_line_and_never_kept(seams, monkeypatch):
    journal, _ = seams
    (journal / "2026-11-10.md").write_text("Tuesday.\n", encoding="utf-8")

    def fail(token, system, user, local_only=False):
        raise TimeoutError

    monkeypatch.setattr(brief, "chat", fail)
    out = week.read("token", now=SUNDAY)
    assert out["error"] == "the model did not answer (TimeoutError)"
    assert "week" not in brief.cached("week-2026-11-09")


def test_a_day_by_day_answer_is_asked_once_more_as_the_week(seams, monkeypatch):
    journal, _ = seams
    for d in (9, 10):
        (journal / f"2026-11-{d:02d}.md").write_text(f"Day {d}.\n", encoding="utf-8")
    calls: list[str] = []

    def chat(token, system, user, local_only=False):
        calls.append(system)
        if system.startswith(week.DAY_SYSTEM):
            return "A day of work."
        if week.RECAP_RETRY in system:
            return "The week went to the launch. You could rest now."
        return "On Monday you built it. On Tuesday you shipped it."

    monkeypatch.setattr(brief, "chat", chat)
    out = week.read("token", now=SUNDAY)

    assert out["text"] == "The week went to the launch.\nYou could rest now."
    # Two day notes, the recap, the retry: the day notes are not asked again.
    assert len(calls) == 4 and sum(c.startswith(week.DAY_SYSTEM) for c in calls) == 2


def test_one_weekday_named_is_not_a_recap():
    assert not week.is_recap("You kept Friday for review. You could do it again.")
    assert week.is_recap("Mondays went to mail, Thursday to the cockpit.")


def test_the_week_is_written_into_the_journal_beside_its_days(seams):
    journal, _ = seams
    for d in (9, 13):
        (journal / f"2026-11-{d:02d}.md").write_text(f"Worked on the {d}th.\n", encoding="utf-8")

    out = week.read("token", now=SUNDAY)

    assert out["note"] == "2026-W46.md"
    assert (journal / "2026-W46.md").read_text(encoding="utf-8") == (
        "---\ndescription: Week review for 9 to 13 November 2026.\n"
        'categories: ["[[journal]]"]\n---\n\n'
        "## The week #llmwritten\n\nYou spent the week on the launch.\nYou could rest now.\n\n"
        "## Days\n\n- [[2026-11-09]]\n- [[2026-11-13]]\n")


def test_a_kept_week_without_its_note_gets_one_and_an_edited_note_is_left(seams):
    journal, calls = seams
    (journal / "2026-11-10.md").write_text("A day.\n", encoding="utf-8")
    week.read("token", now=SUNDAY)
    note = journal / "2026-W46.md"
    note.unlink()  # a week kept before notes were written, like 23 November

    assert week.read("token", now=SUNDAY)["note"] == "2026-W46.md"
    assert "You could rest now." in note.read_text(encoding="utf-8")
    asked = len(calls)

    note.write_text("Edited in Obsidian.\n", encoding="utf-8")
    week.read("token", now=SUNDAY)
    assert note.read_text(encoding="utf-8") == "Edited in Obsidian.\n"
    assert len(calls) == asked, "a kept week asks the model nothing"

    # The ↻ button writes the week again, note included.
    week.read("token", force=True, now=SUNDAY)
    assert "You could rest now." in note.read_text(encoding="utf-8")


def test_a_vault_that_cannot_be_written_leaves_the_text_standing(seams, monkeypatch):
    journal, _ = seams
    (journal / "2026-11-10.md").write_text("A day.\n", encoding="utf-8")

    def refuse(note, text):
        raise PermissionError(note)

    monkeypatch.setattr(day, "_write_atomic", refuse)
    out = week.read("token", now=SUNDAY)
    assert out["text"].startswith("You spent the week") and "note" not in out


def test_a_past_day_shows_its_own_week_once_that_week_is_over():
    # Viewed on Wednesday 18 November: a day of the week of 9 November is its own week.
    assert week.monday(WEDNESDAY, date(2026, 11, 4)) == date(2026, 11, 2)
    assert week.monday(WEDNESDAY, date(2026, 11, 14)) == date(2026, 11, 9), "its Saturday too"
    # A day of a week not over yet falls back to the last one that is.
    assert week.monday(WEDNESDAY, date(2026, 11, 16)) == date(2026, 11, 9)
    assert week.monday(SUNDAY, date(2026, 11, 12)) == date(2026, 11, 9)


def test_the_page_asks_for_the_week_of_the_day_on_screen(seams):
    from surface.handlers import pages

    journal, _ = seams
    (journal / "2026-11-03.md").write_text("A day.\n", encoding="utf-8")
    gw = type("Gw", (), {"config": type("C", (), {"tokens": {"surface": "t"}, "jobs_toml": ""})()})()
    out = pages.read_brief(gw, None, "week", None, "2026-11-04")
    assert out["date"] == "2026-11-02" and out["note"] == "2026-W45.md"
    with pytest.raises(ValueError):
        pages.read_brief(gw, None, "week", None, "not a date")


def test_a_section_left_twice_by_two_boxes_is_read_once(seams):
    journal, calls = seams
    (journal / "2026-11-09.md").write_text(
        "## The day · 18:22\nNewer words.\n\n"
        "## The day · 16:58\nOlder words.\n", encoding="utf-8")
    week.read("token", now=SUNDAY)
    days = [c for c in calls if c["system"].startswith(week.DAY_SYSTEM)]
    assert len(days) == 1
    assert "Newer words." in days[0]["user"] and "Older words." not in days[0]["user"]


def test_a_week_the_other_box_wrote_is_read_from_its_note(seams):
    # The cache is this box's alone; the week note reaches it through Obsidian Sync
    # (2026-12-13: W50 was written on the other box, this box's page asked its own model).
    journal, calls = seams
    (journal / "2026-11-10.md").write_text("A day.\n", encoding="utf-8")
    (journal / "2026-W46.md").write_text(
        "---\ndescription: Week review for 9 to 13 November 2026.\n---\n\n"
        "## The week #llmwritten\n\nWritten on the other box.\n\n## Days\n\n- [[2026-11-10]]\n",
        encoding="utf-8")

    out = week.read("token", now=SUNDAY)

    assert out["text"] == "Written on the other box."
    assert out["cached"] is True
    assert calls == [], "a week the note holds asks the model nothing"
    assert brief.cached("week-2026-11-09")["week"]["text"] == "Written on the other box."


def test_a_week_whose_job_is_off_waits_for_a_press_or_the_other_box(seams):
    # week-review off on this box (2026-12-13): the Week button asked this box's model unasked.
    journal, calls = seams
    (journal / "2026-11-10.md").write_text("A day.\n", encoding="utf-8")
    out = week.read("token", now=SUNDAY, job_off=True)
    assert out["off"] == "week-review" and "text" not in out and "error" not in out
    assert calls == [] and not brief.cached("week-2026-11-09")
    (journal / "2026-W46.md").write_text(
        "---\ndescription: Week review for 9 to 13 November 2026.\n---\n\n"
        "## The week #llmwritten\n\nWritten on the other box.\n\n## Days\n\n- [[2026-11-10]]\n",
        encoding="utf-8")
    assert week.read("token", now=SUNDAY, job_off=True)["text"] == "Written on the other box."
    out = week.read("token", force=True, now=SUNDAY, job_off=True)
    assert out["text"].startswith("You spent the week") and calls

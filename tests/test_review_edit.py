"""Editing a review in place: the morning direction, the evening reflection and the week review,
today or on a past day, through the one `brief.edit` message (handlers/pages.py `edit_brief`)."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from surface import brief, day, week
from surface.handlers import pages

PAST = "2026-11-04"  # a Wednesday
WEEK_NOTE = "2026-W45.md"  # the week of 2 November 2026


@pytest.fixture
def box(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(brief.WEEKEND_ENV, raising=False)
    journal = tmp_path / "journal"
    journal.mkdir()
    monkeypatch.setattr(day, "journal_dir", lambda: journal)
    monkeypatch.setattr(day, "activity", lambda start, end=None: None)
    monkeypatch.setattr(day.runs, "read", lambda: [])
    monkeypatch.setenv("PRONIS_CODE_ROOT", str(tmp_path / "code"))
    monkeypatch.setattr(day, "commits", lambda *a, **k: [])
    return journal


def edit(part, text, when=None):
    return pages.edit_brief(None, None, part, text, when)


def test_a_past_mornings_edit_lands_in_that_days_note_beside_the_owners_words(box):
    note = box / f"{PAST}.md"
    note.write_text("## Journal\n\nMy own words.\n\n## Morning #llmwritten\n\nThe model's text.\n")
    out = edit("dawn", "  Mine instead.  ", PAST)
    assert (out["part"], out["date"], out["text"]) == ("dawn", PAST, "Mine instead.")
    text = note.read_text()
    assert "Mine instead." in text and "The model's text." not in text
    assert day.journal_text(text) == "My own words."
    assert brief.cached(PAST)["dawn"]["text"] == "Mine instead."
    # Read back as a past day shows it, and today's cache and the day before were not touched.
    assert brief.past("dawn", day.noon(date(2026, 11, 4)))["text"] == "Mine instead."
    assert not (box / "2026-11-03.md").exists() and not (box / "2026-11-05.md").exists()


def test_a_past_day_without_a_note_gets_one_started_by_the_edit(box):
    out = edit("dawn", "Written afterwards.", PAST)
    assert out["note"] == f"{PAST}.md"
    assert "Written afterwards." in (box / f"{PAST}.md").read_text()


def test_a_past_evenings_edit_replaces_the_reflection_and_keeps_the_journal(box):
    note = box / f"{PAST}.md"
    note.write_text("## Journal\n\nTyped that night.\n\n## Reflection #llmwritten\n\nOld.\n")
    out = edit("dusk", "A better reflection.", PAST)
    assert out["date"] == PAST and out["text"] == "A better reflection."
    text = note.read_text()
    assert text.count(day.REFLECTION) == 1 and "Old." not in text
    assert day.journal_text(text) == "Typed that night."
    assert brief.past("dusk", day.noon(date(2026, 11, 4)))["text"] == "A better reflection."


def test_todays_edit_still_writes_the_cache_and_the_note(box):
    out = edit("dawn", "Today, mine.")
    assert out["text"] == "Today, mine." and out["date"] == f"{datetime.now():%Y-%m-%d}"
    assert "Today, mine." in (box / f"{out['date']}.md").read_text()


def test_a_week_edit_replaces_its_section_and_keeps_the_rest_of_the_note(box):
    note = box / WEEK_NOTE
    note.write_text("---\ndescription: Week review.\n---\n\nMy line above.\n\n"
                    f"{week.WEEK_HEADING}\n\nThe model's week.\n\n## Days\n\n- [[2026-11-02]]\n")
    out = edit("week", "My week.\nSecond line.", PAST)
    assert (out["part"], out["date"], out["text"]) == ("week", "2026-11-02", "My week.\nSecond line.")
    text = note.read_text()
    assert f"{week.WEEK_HEADING}\n\nMy week.\nSecond line.\n\n## Days\n\n- [[2026-11-02]]\n" in text
    assert "The model's week." not in text
    assert text.startswith("---\ndescription: Week review.\n---\n\nMy line above.")
    assert brief.cached("week-2026-11-02")["week"]["text"] == "My week.\nSecond line."
    # Read back, the page is served the edit and the model is asked nothing.
    assert week._from_note(date(2026, 11, 2)) == "My week.\nSecond line."


def test_a_week_with_no_note_gets_the_note_written(box):
    out = edit("week", "Mine.", PAST)
    assert out["text"] == "Mine."
    assert week._from_note(date(2026, 11, 2)) == "Mine."


def test_the_week_the_page_shows_today_is_the_last_one_over(box):
    out = edit("week", "Mine.")
    assert out["date"] == f"{week.monday(datetime.now().astimezone()):%Y-%m-%d}"


@pytest.mark.parametrize("part", ["chats", "conduct", "noon"])
def test_a_chat_part_or_a_stranger_is_not_editable(box, part):
    with pytest.raises(ValueError):
        edit(part, "x", PAST)


@pytest.mark.parametrize("part", ["dawn", "dusk", "week"])
@pytest.mark.parametrize("text", ["   ", None, "x" * (brief.MAX_EDIT_CHARS + 1)], ids=["blank", "none", "long"])
def test_an_empty_or_oversized_edit_is_refused_and_writes_nothing(box, part, text):
    with pytest.raises(ValueError):
        edit(part, text, PAST)
    assert list(box.iterdir()) == []


def test_a_future_day_is_refused(box):
    with pytest.raises(ValueError):
        edit("dawn", "x", "2999-01-01")

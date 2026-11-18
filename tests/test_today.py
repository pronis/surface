"""today.py: the day's plan as text for the engine's `today` tool."""

import json
from datetime import date

from hai_surface import brief, today
from tests.test_agenda import _calendar, _prefs, _us

DAY = date(2026, 10, 7)  # a Wednesday


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("HAI_PROSPECT_STATE", str(tmp_path / "prospect"))
    for key in ("HAI_TASKS_FILE", "HAI_BRIEF_FILES"):
        monkeypatch.delenv(key, raising=False)


def test_a_box_with_no_source_says_so_and_does_not_claim_an_empty_day(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    text = today.render(1, DAY, profile=None)
    assert "Wednesday 2026-10-07" in text
    assert "Not read (do not say these are empty)" in text
    for gap in ("no Thunderbird profile", "no task file"):
        assert gap in text, gap


def test_events_tasks_and_direction_are_in_the_answer_but_not_the_planning_files(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    profile = tmp_path / "tb"
    profile.mkdir()
    tz = "Europe/Brussels"
    _calendar(profile, [("a", "Dentist", None, _us("2026-10-07T10:30"), _us("2026-10-07T11:00"), tz, None),
                        ("b", "Review\nnotes " + "x" * 300, None, _us("2026-10-08T09:00"),
                         _us("2026-10-08T09:30"), tz, None)], [], cal="net")
    _prefs(profile, {"net": {"name": "Net", "type": "caldav", "cache.enabled": True}})
    tasks = tmp_path / "Tasks.md"
    tasks.write_text("- [ ] renew passport (@2026-10-01)\n- [ ] later (@2026-12-01)\n")
    why = tmp_path / "WHY.md"
    why.write_text("Be present. " * 3000)
    monkeypatch.setenv("HAI_TASKS_FILE", str(tasks))
    monkeypatch.setenv("HAI_BRIEF_FILES", f"{why}:{tmp_path / 'gone.md'}")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    brief._put("2026-10-07", "dawn", {"text": "Start with the passport.", "at": "x"})

    text = today.render(1, DAY, profile=profile)
    assert "- 10:30-11:00 Dentist" in text
    assert "renew passport (due 2026-10-01, overdue)" in text and "later" not in text
    assert "The morning's direction:\nStart with the passport." in text
    # A greeting that called `today` re-read ~7k characters of task list on a box model.
    assert "Be present." not in text and "WHY.md" not in text and "gone.md" not in text
    assert len(text) < 1000
    assert "Review" not in text  # tomorrow's, not asked for

    # Only the planning files' Priority section reaches the model, dated-later lines cut.
    plan = tmp_path / "Focus.md"
    plan.write_text("## Priority\n- ship the door\n- [ ] audit (@2026-12-01)\n\n## Backlog\n- repaint the shed\n")
    monkeypatch.setenv("HAI_BRIEF_FILES", f"{why}:{plan}")
    ranked = today.render(1, DAY, profile=profile)
    assert "The owner's priorities:\n## Priority\n- ship the door" in ranked
    assert "audit" not in ranked and "repaint the shed" not in ranked and "Be present." not in ranked

    week = today.render(2, DAY, profile=profile)
    long = [line for line in week.splitlines() if line.startswith("- 09:00")]
    assert long and "\n" not in long[0] and len(long[0]) < 160  # an invite's paragraph is one short line


def test_a_calendar_with_no_offline_copy_is_named_not_skipped(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    profile = tmp_path / "tb"
    profile.mkdir()
    _prefs(profile, {"net": {"name": "Work", "type": "caldav"}})
    text = today.render(1, DAY, profile=profile)
    assert "calendar Work: no offline copy in Thunderbird" in text
    assert "Calendar today: no events." in text
    assert json.dumps(text)  # plain text only

import subprocess
from datetime import datetime

import pytest

from hai_surface import day

NOW = datetime(2026, 10, 7, 21, 30).astimezone()


@pytest.fixture
def quiet_day(monkeypatch, tmp_path):
    """A day with no repositories, no ActivityWatch and no runs."""
    monkeypatch.setenv("HAI_CODE_ROOT", str(tmp_path / "code"))
    monkeypatch.setenv("HAI_JOURNAL_DIR", str(tmp_path / "Daily Journal"))
    monkeypatch.setattr(day, "activity", lambda start: None)
    monkeypatch.setattr(day.runs, "read", lambda: [])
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
    assert found == [{"repo": "proj", "subjects": ["today's"]}]


def test_the_first_save_writes_the_note_and_later_ones_append(quiet_day):
    first = day.save("  Slept well.  ", now=NOW)
    assert first == {"note": "2026-10-07.md", "appended": False}
    note = quiet_day / "2026-10-07.md"
    text = note.read_text()
    assert text.startswith("---\ndescription: Journal for Wednesday 7 October 2026.\n"
                           'categories: ["[[Daily Journal]]"]\n---\n')
    assert "## The day\n\n- Nothing recorded.\n" in text
    assert text.endswith("## Journal\n\n### 21:30\n\nSlept well.\n")
    assert day.save("One more thing.", now=NOW.replace(minute=45))["appended"] is True
    assert note.read_text() == text + "\n### 21:45\n\nOne more thing.\n"


def test_no_folder_or_no_words_is_refused(quiet_day, monkeypatch):
    with pytest.raises(ValueError, match="empty"):
        day.save("   ", now=NOW)
    monkeypatch.delenv("HAI_JOURNAL_DIR")
    with pytest.raises(ValueError, match="HAI_JOURNAL_DIR"):
        day.save("words", now=NOW)
    assert not quiet_day.exists()


def test_summary_names_desk_time_commits_and_runs():
    text = day.summary({
        "activity": {"active_s": 3 * 3600 + 5 * 60, "apps": [["konsole", 9], ["brave", 5]]},
        "commits": [{"repo": "hai-os", "subjects": [f"c{i}" for i in range(7)]}],
        "runs": {"count": 2, "cost_usd": 0.4},
    })
    assert text == ("- 3 h 05 at the desk, mostly in konsole, brave.\n"
                    "- 7 commits in 1 repositories:\n"
                    "  - hai-os: c0; c1; c2; c3; c4 (+2 more)\n"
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
    assert found == [{"repo": "proj", "subjects": ["yesterday's"]}]

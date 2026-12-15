"""The Background panel's jobs include the enabled addons' jobs files (D.152, chunk 3)."""

from __future__ import annotations

import pytest

from surface import addon_seam, dreamfile, jobs
from tests.support.addon_kit import add_addon, enable, make_box

JOB = '[jobs.prospect-scan]\nrepo = "prospects"\nentrypoint = "scan.py"\ntrigger = "idle"\n'


@pytest.fixture
def box(tmp_path, monkeypatch):
    return tmp_path, make_box(tmp_path, monkeypatch)


def test_an_enabled_addons_job_joins_the_table_between_tracked_and_local(box):
    tmp, root = box
    add_addon(tmp, "prospects", jobs=JOB)
    enable(tmp, "prospects")
    (root / "background/jobs.local.toml").write_text('[jobs.prospect-scan]\nenabled = false\n')

    table = dreamfile.load_jobs_table(root / "background/jobs.toml")

    assert list(table) == ["core-job", "prospect-scan"]
    assert table["prospect-scan"]["entrypoint"] == "scan.py"
    assert table["prospect-scan"]["enabled"] is False  # the owner's overlay still wins
    # the panel's own reader sees it as a shipped job, not one added on this box
    assert "prospect-scan" in jobs._tracked(root / "background/jobs.toml")


def test_a_disabled_addon_adds_nothing(box):
    tmp, root = box
    add_addon(tmp, "prospects", jobs=JOB)
    enable(tmp)
    assert list(dreamfile.load_jobs_table(root / "background/jobs.toml")) == ["core-job"]


def test_a_collision_without_an_override_is_a_dream_file_error(box):
    tmp, root = box
    add_addon(tmp, "prospects", jobs='[jobs.core-job]\nrepo = "x"\nentrypoint = "y.py"\ntrigger = "idle"\n')
    enable(tmp, "prospects")
    with pytest.raises(dreamfile.DreamFileError, match="job 'core-job' is already defined; addon 'prospects'"):
        dreamfile.load_jobs_table(root / "background/jobs.toml")
    with pytest.raises(jobs.JobsError):
        jobs.read(str(root / "background/jobs.toml"), str(root / "dream.toml"))


def test_a_declared_override_replaces_the_core_job(box):
    tmp, root = box
    add_addon(tmp, "prospects", override_job="core-job", panel=False,
              jobs='[jobs.core-job]\nrepo = "x"\nentrypoint = "mine.py"\ntrigger = "idle"\n')
    enable(tmp, "prospects")
    assert dreamfile.load_jobs_table(root / "background/jobs.toml")["core-job"]["entrypoint"] == "mine.py"


def test_a_failing_addons_py_shows_the_error_and_never_drops_the_jobs(box):
    tmp, root = box
    add_addon(tmp, "prospects", jobs=JOB)
    enable(tmp, "prospects", "ghost")  # on, but in no catalogue: the one state addons.py still refuses whole
    with pytest.raises(dreamfile.DreamFileError, match="not in the catalogue"):
        dreamfile.load_jobs_table(root / "background/jobs.toml")
    with pytest.raises(addon_seam.AddonSeamError):
        addon_seam.contributions(root)


def test_a_tree_without_the_seam_has_no_addon_jobs(tmp_path):
    (tmp_path / "background").mkdir()
    (tmp_path / "background/jobs.toml").write_text('[jobs.a]\nrepo = "r"\nentrypoint = "e"\ntrigger = "idle"\n')
    assert list(dreamfile.load_jobs_table(tmp_path / "background/jobs.toml")) == ["a"]


@pytest.mark.parametrize("change", [{"enabled": False}, {"every": "1h"}])
def test_addon_every_cannot_make_the_adopted_observer_settable(box, monkeypatch, change):
    tmp, root = box
    manifest = root / "background/jobs.toml"
    manifest.write_text('[jobs.observe]\nindependent_timer = "pronis-observe.timer"\n')
    add_addon(tmp, "other", override_job="observe", panel=False,
              jobs='[jobs.observe]\ntimer = "other.timer"\nevery = "15m"\ntrigger = "timer"\n')
    enable(tmp, "other")
    choice = tmp / "home/.local/state/pronis/observe-timer"
    choice.parent.mkdir(parents=True)
    choice.write_text("verified")
    dream = root / "background/dream.toml"
    dream.touch()
    applied = []
    monkeypatch.setattr(jobs, "_apply_timer", lambda *args: applied.append(args))
    (row,) = jobs.read(str(manifest), str(dream))["timers"]
    assert row["every"] is None and row["off"] == "off: incompatible observer job"
    with pytest.raises(jobs.JobsError, match="systemd timer"):
        jobs.save(str(manifest), str(dream), {"job": "observe", **change})
    assert not applied and not dreamfile.local_of(manifest).exists()

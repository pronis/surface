"""The morning brief and its mail are an addon kept inside this repo (chunk 8): on, the job and the
provider are there; off, neither is and the Morning page shows no mail."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from pronis_surface import (  # noqa: F401  (gateway registers core's handlers)
    addon_seam,
    dreamfile,
    gateway,
    mail_picks,
)
from pronis_surface.handlers import HANDLERS
from tests.support.addon_kit import enable, make_box

REPO = Path(__file__).resolve().parents[1]
ROW = ('[addons.morning]\nrepo = "hai-surface"\ncommit = ""\ndir = "hai-surface"\ndefault = true\n'
       'path = "addons/morning"\n')


@pytest.fixture
def box(tmp_path, monkeypatch):
    root = make_box(tmp_path, monkeypatch)
    (tmp_path / "repos/hai-surface").symlink_to(REPO)
    (tmp_path / "catalogue.toml").write_text("[addons]\n" + ROW)
    picks, path, modules, handlers = mail_picks.snapshot(), list(sys.path), set(sys.modules), dict(HANDLERS)
    mail_picks.clear()
    sys.modules.pop("pronis_morning.handlers", None)
    yield tmp_path, root
    mail_picks.restore(picks)
    sys.path[:] = path
    HANDLERS.clear()
    HANDLERS.update(handlers)
    for name in set(sys.modules) - modules:
        del sys.modules[name]


def test_on_the_box_runs_the_brief_job_from_the_repo_and_hands_the_page_its_mail(box):
    tmp, root = box
    enable(tmp, "morning")
    table = dreamfile.load_jobs_table(root / "background/jobs.toml")
    job = table["morning-brief"]
    assert job["enabled"] is True and job["repo"].endswith("/hai-surface")
    assert (REPO / job["entrypoint"]).is_file(), "the job's script is not where the job says"
    assert addon_seam.load_handlers(root) == ["pronis_morning.handlers"]
    assert mail_picks.active()


def test_off_the_box_has_no_brief_job_and_no_mail_provider(box):
    tmp, root = box
    enable(tmp)
    assert "morning-brief" not in dreamfile.load_jobs_table(root / "background/jobs.toml")
    assert addon_seam.load_handlers(root) == []
    assert not mail_picks.active()
    assert mail_picks.important(shown=None)["picks"] == []


def test_a_box_with_no_state_file_starts_with_it_on(box):
    """default = true: a fresh install gets the morning brief."""
    _, root = box
    assert "morning-brief" in dreamfile.load_jobs_table(root / "background/jobs.toml")

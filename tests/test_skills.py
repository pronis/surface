"""Approve on the Skills tab: what moves, and everything that must not."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hai_surface import skills
from hai_surface.skills import SkillError


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A summary, a staged draft, and two active roots, all under tmp; the refold is
    recorded rather than run, since it would fold the owner's real ledger."""
    agent = tmp_path / "agents"
    curated = tmp_path / "claude-skills"
    curated.mkdir()
    (agent / "staged" / "new-thing").mkdir(parents=True)
    (agent / "staged" / "new-thing" / "SKILL.md").write_text("---\nname: new-thing\n---\nDo it.\n")
    monkeypatch.setattr(skills, "SUMMARY", tmp_path / "skills.json")
    monkeypatch.setattr(skills, "AGENT_SKILLS", agent)
    monkeypatch.setattr(skills, "ACTIVE_ROOTS", (curated, agent))
    folds: list[int] = []
    monkeypatch.setattr(skills, "refold", lambda: folds.append(1))
    summary(tmp_path, state="ready")
    return agent, curated, folds


def summary(tmp_path: Path, *, state: str, staged: bool = True) -> None:
    (tmp_path / "skills.json").write_text(json.dumps([
        {"skill": "new-thing", "source": "drafted", "staged": staged, "state": state,
         "lines": ["new-thing, class ui: 3 runs, 3 kept, " + state]},
    ]))


def test_the_index_is_the_lanes_summary_and_empty_before_any_run(box, tmp_path) -> None:
    assert skills.index()["skills"][0]["state"] == "ready"
    (tmp_path / "skills.json").unlink()
    assert skills.index() == {"skills": []}


def test_approve_moves_a_ready_draft_into_the_library_and_refolds(box) -> None:
    agent, _, folds = box
    skills.approve("new-thing")
    assert (agent / "new-thing" / "SKILL.md").is_file()
    assert not (agent / "staged" / "new-thing").exists()
    assert folds == [1]


@pytest.mark.parametrize("state", ["trial", "trusted"])
def test_approve_refuses_a_skill_the_record_does_not_call_ready(box, tmp_path, state) -> None:
    agent, _, folds = box
    summary(tmp_path, state=state)
    with pytest.raises(SkillError, match="not ready"):
        skills.approve("new-thing")
    assert (agent / "staged" / "new-thing").exists() and folds == []


@pytest.mark.parametrize("where", ["curated", "agent"])
def test_approve_never_moves_over_an_active_skill_of_the_same_name(box, where) -> None:
    agent, curated, folds = box
    (curated if where == "curated" else agent).joinpath("new-thing").mkdir()
    with pytest.raises(SkillError, match="already exists"):
        skills.approve("new-thing")
    assert (agent / "staged" / "new-thing" / "SKILL.md").is_file() and folds == []


@pytest.mark.parametrize("name", ["../new-thing", "New", "", None, "a/b"])
def test_approve_refuses_anything_that_is_not_a_skill_name(box, name) -> None:
    with pytest.raises(SkillError, match="not a skill name"):
        skills.approve(name)

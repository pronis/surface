"""The constitution the face opens, and the vault note it keeps in step."""

from __future__ import annotations

import pytest

from hai_surface import soul
from hai_surface.soul import MAX_CHARS, RULEBOOK_NOTE, SoulError

RULES = "Keep the source.\nBuild only what is needed.\n"

SOUL = (
    "# SOUL.md — constitution\n\n"
    "## Priorities, in order\n\n"
    "1. Do no harm.\n\n"
    "## The owner's rulebook\n\n"
    "Priority 2 above, in his own words.\n\n"
    f"{RULES}\n"
    "## Principal hierarchy\n\n"
    "- owner\n"
)


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A SOUL.md and a vault, both under tmp_path, addressed the way the
    gateway addresses the real ones."""
    md = tmp_path / "SOUL.md"
    md.write_text(SOUL)
    vault = tmp_path / "vault"
    (vault / RULEBOOK_NOTE).parent.mkdir(parents=True)
    monkeypatch.setenv("HAI_SOUL_MD", str(md))
    monkeypatch.setenv("HAI_VAULT", str(vault))
    return md, vault / RULEBOOK_NOTE


def test_rules_is_the_owners_words_without_the_frame():
    assert soul.rules(SOUL) == RULES.strip("\n")


def test_read_reports_drift_when_obsidian_edited_the_note(box):
    _, note = box
    assert soul.read()["drift"] is True, "a missing note is a drift, not a match"
    note.write_text(f"{RULES}\n#important\n")
    assert soul.read()["drift"] is False


def test_write_saves_and_mirrors_the_rulebook(box):
    md, note = box
    edited = SOUL.replace("Keep the source.", "Keep the source, always.")

    out = soul.write(edited)

    assert md.read_text() == edited
    assert note.read_text() == (
        "Keep the source, always.\nBuild only what is needed.\n\n#important\n"
    )
    assert out["drift"] is False


def test_write_refuses_what_the_prompt_would_truncate(box):
    md, note = box
    soul.write(SOUL)
    before = note.read_text()

    with pytest.raises(SoulError, match="truncated"):
        soul.write(SOUL + "x" * MAX_CHARS)

    assert md.read_text() == SOUL, "a refused save must not reach disk"
    assert note.read_text() == before


@pytest.mark.parametrize("bad", ["", "   ", None, 3])
def test_write_refuses_a_non_constitution(box, bad):
    md, _ = box
    with pytest.raises(SoulError):
        soul.write(bad)
    assert md.read_text() == SOUL


def test_write_refuses_a_soul_with_the_rulebook_heading_gone(box):
    """A renamed heading must break here, not mirror an empty file over the
    owner's rules on the next save."""
    md, note = box
    soul.write(SOUL)
    before = note.read_text()

    with pytest.raises(SoulError, match="rulebook"):
        soul.write(SOUL.replace("## The owner's rulebook", "## House style"))

    assert md.read_text() == SOUL
    assert note.read_text() == before

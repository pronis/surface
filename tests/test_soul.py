"""The constitution the face opens, and the vault note it keeps in step."""

from __future__ import annotations

import pytest

from pronis_surface import soul
from pronis_surface.soul import MAX_CHARS, RULEBOOK_NOTE, SoulError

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


def test_a_reflowed_note_is_not_drift_but_a_changed_word_is(box):
    """One box's SOUL.md is prettier-formatted and the note it mirrored is
    shared: line breaks alone must not light the drift flag on the other box."""
    _, note = box
    note.write_text("Keep the source. Build only what is needed.\n\n#important\n")
    assert soul.read()["drift"] is False
    note.write_text("Keep the source. Build what is needed.\n\n#important\n")
    assert soul.read()["drift"] is True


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


FAKE_COMPOSER = '''import sys
if "--check" in sys.argv[1:]:
    text = sys.stdin.read()
    if "## House style" in text:
        print("section 'House style' has no **Audience:** line", file=sys.stderr)
        raise SystemExit(1)
    raise SystemExit(0)
print("owner    SOUL.md, USER.md")
print("unknown  SOUL.md")
'''


@pytest.fixture
def composed(tmp_path, monkeypatch):
    """The real directory shape: the composer sits one level above the
    `proposals/` directory holding the constitution, which is how `soul.py`
    finds it without a second configured path."""
    proposals = tmp_path / "alignment" / "proposals"
    proposals.mkdir(parents=True)
    md = proposals / "SOUL.md"
    md.write_text(SOUL)
    (tmp_path / "alignment" / "compose.py").write_text(FAKE_COMPOSER)
    vault = tmp_path / "vault"
    (vault / RULEBOOK_NOTE).parent.mkdir(parents=True)
    monkeypatch.setenv("HAI_SOUL_MD", str(md))
    monkeypatch.setenv("HAI_VAULT", str(vault))
    return md, vault / RULEBOOK_NOTE


def test_a_save_rewrites_the_per_audience_personas(composed):
    out = soul.write(SOUL)
    assert out["personas"] == "owner    SOUL.md, USER.md · unknown  SOUL.md"


def test_a_constitution_that_does_not_compose_never_reaches_disk(composed):
    """An untagged section would otherwise save fine and leave every persona
    directory stale at the previous edit — two disagreeing constitutions."""
    md, note = composed
    soul.write(SOUL)
    before, note_before = md.read_text(), note.read_text()

    with pytest.raises(SoulError, match="House style"):
        soul.write(SOUL + "\n## House style\n\nNo audience line.\n")

    assert md.read_text() == before
    assert note.read_text() == note_before


def test_a_checkout_without_the_composer_saves_as_it_did_before(box):
    """`box` has no compose.py beside it: the save must still work, so a
    checkout that predates the composer is not bricked by it."""
    md, _ = box
    out = soul.write(SOUL)
    assert md.read_text() == SOUL
    assert "composer not found" in out["personas"]


FRONT = "---\ncategories:\n  - plans\npublish: false\n---\n"


def test_the_notes_frontmatter_is_not_a_rule_and_survives_a_mirror(box):
    """The note is his: its frontmatter is Obsidian filing, never drift, and a
    save writes the rules under it rather than over it."""
    _, note = box
    note.write_text(f"{FRONT}{RULES}\n#important\n")
    assert soul.read()["drift"] is False

    out = soul.write(SOUL.replace("Keep the source.", "Keep the source, always."))

    assert note.read_text() == (
        f"{FRONT}Keep the source, always.\nBuild only what is needed.\n\n#important\n"
    )
    assert out["drift"] is False and out["mirror"] == "rulebook mirrored to the vault"


def test_a_save_never_mirrors_over_an_obsidian_only_edit(box):
    md, note = box
    obsidian = f"{FRONT}{RULES}Document every path a human is on.\n\n#important\n"
    note.write_text(obsidian)
    edited = SOUL.replace("Keep the source.", "Keep the source, always.")

    out = soul.write(edited)

    assert md.read_text() == edited, "the constitution itself is still saved"
    assert note.read_text() == obsidian
    assert out["drift"] is True and "not overwritten" in out["mirror"]


def test_adopting_the_obsidian_edit_clears_drift_without_touching_the_note(box):
    _, note = box
    obsidian = f"{FRONT}{RULES}Document every path a human is on.\n\n#important\n"
    note.write_text(obsidian)

    out = soul.write(SOUL.replace(RULES, f"{RULES}Document every path a human is on.\n"))

    assert note.read_text() == obsidian
    assert out["drift"] is False and out["mirror"] == ""

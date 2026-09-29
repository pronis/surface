"""The index behind the face, and what it will and will not let be written."""

from __future__ import annotations

from pathlib import Path

import pytest

from hai_surface import library
from hai_surface.library import LibraryError

SOUL = (
    "# SOUL.md\n\n"
    "## Priorities, in order\n\n"
    "**Audience:** owner.\n\n"
    "1. Do no harm.\n\n"
    "## The owner's rulebook\n\n"
    "**Audience:** owner.\n\n"
    "In his own words.\n\n"
    "Keep the source.\n"
)
USER = "# USER.md\n\n## Who\n\n**Audience:** owner.\n\nAlexandre.\n"


@pytest.fixture
def box(tmp_path, monkeypatch):
    """The real directory shape: a composition root with the constitution three
    levels down, so `library.root()` finds the same tree `soul.path()` names."""
    proposals = tmp_path / "machine" / "alignment" / "proposals"
    proposals.mkdir(parents=True)
    (proposals / "SOUL.md").write_text(SOUL)
    (proposals / "USER.md").write_text(USER)
    (tmp_path / "CLAUDE.md").write_text("# hai-os\n\nCompose, do not import.\n")
    (tmp_path / "README.md").write_text("# HAI OS\n")
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "HAI-OS.html").write_text("<!DOCTYPE html><title>HAI OS</title>")
    (docs / "coding-lane.md").write_text("# The coding lane\n")
    (docs / "dreaming.md").write_text("# Dreaming\n")
    (docs / "research.md").write_text("# Research\n")
    (docs / "run-ledger.md").write_text("# The run ledger\n")
    (docs / "terminal.md").write_text("# The terminal\n")
    vault = tmp_path / "vault"
    (vault / library.soul.RULEBOOK_NOTE).parent.mkdir(parents=True)
    monkeypatch.setenv("HAI_SOUL_MD", str(proposals / "SOUL.md"))
    monkeypatch.setenv("HAI_VAULT", str(vault))
    return tmp_path


def entries(index, tab):
    pane = next(t for t in index["tabs"] if t["id"] == tab)
    return {e["id"]: e for group in pane["groups"] for e in group["entries"]}


def test_the_root_is_found_from_the_constitution(box):
    assert library.root() == box


def test_the_index_is_two_tabs_and_names_only(box):
    index = library.index()

    assert [tab["title"] for tab in index["tabs"]] == ["Instructions", "Documentation"]
    assert set(entries(index, library.INSTRUCTIONS)) == {"soul", "user", "claude"}
    assert set(entries(index, library.DOCUMENTATION)) == {
        "readme", "handbook", "coding-lane", "dreaming", "research", "run-ledger",
        "terminal"}
    assert not any(
        "text" in entry for entry in entries(index, library.INSTRUCTIONS).values()
    ), "the index carries names, never the files themselves"


def test_a_page_says_it_is_one_so_the_reader_does_not_render_its_tags(box):
    shown = entries(library.index(), library.DOCUMENTATION)

    assert shown["readme"]["kind"] == "markdown"
    assert shown["handbook"]["kind"] == "html"
    assert library.read("handbook")["kind"] == "html"
    assert library.read("handbook")["text"].startswith("<!DOCTYPE html>")


def test_a_doc_names_the_panels_it_explains_and_each_is_on_the_page(box):
    shown = entries(library.index(), library.DOCUMENTATION)

    assert shown["research"]["panels"] == ["research"]
    # The ledger has its own page; the coding lane's explains only the coder.
    assert shown["run-ledger"]["panels"] == ["ledger"]
    assert shown["coding-lane"]["panels"] == ["coder"]
    assert shown["terminal"]["panels"] == ["terminal"]
    assert shown["readme"]["panels"] == []
    html = (Path(__file__).parents[1] / "cockpit" / "index.html").read_text()
    named = [p for e in library.MANIFEST for p in e.panels]
    assert named, "no entry names a panel"
    for surface in named:
        assert f'data-surface="{surface}"' in html, f"{surface} is not a cockpit panel"


def test_a_file_this_box_does_not_have_is_left_out(box):
    assert "claude-voice" not in entries(library.index(), library.INSTRUCTIONS)


def test_every_entry_is_editable(box):
    index = library.index()
    shown = {**entries(index, library.INSTRUCTIONS), **entries(index, library.DOCUMENTATION)}
    assert shown, "an empty index proves nothing"
    assert all(entry["editable"] is True for entry in shown.values())


def test_reading_the_constitution_goes_through_soul(box):
    out = library.read("soul")

    assert out["text"] == SOUL
    assert out["max_chars"] == library.soul.MAX_CHARS
    assert out["drift"] is True, "soul.read is what knows about the vault note"


def test_a_page_cannot_name_its_own_file(box):
    for asked in ("../../etc/passwd", "machine/CLAUDE.md", "", None, 7):
        with pytest.raises(LibraryError):
            library.read(asked)


def test_a_claude_md_saves_as_typed_without_the_prompts_guard(box, monkeypatch):
    monkeypatch.setattr(library.soul, "check", lambda text: pytest.fail("not a prompt file"))
    monkeypatch.setattr(library.soul, "compose", lambda: pytest.fail("no persona reads it"))
    edited = "# hai-os\n\nNo audience tags here." + "x" * library.USER_MAX_CHARS + "\n"

    out = library.write("claude", edited)

    assert (box / "CLAUDE.md").read_text() == edited
    assert out["text"] == edited and "personas" not in out
    assert not list(box.glob("*.tmp")), "the temporary file was left behind"


def test_a_page_saves_under_its_own_name(box):
    library.write("handbook", "<!DOCTYPE html><title>edited</title>")
    assert (box / "docs/HAI-OS.html").read_text() == "<!DOCTYPE html><title>edited</title>"


def test_a_save_never_creates_a_file_the_box_does_not_have(box):
    with pytest.raises(LibraryError, match="not on this box"):
        library.write("claude-voice", "# hai-voice\n")
    assert not (box / "hai-voice").exists()


def test_a_save_over_the_size_bound_is_refused(box):
    with pytest.raises(LibraryError, match="bytes"):
        library.write("readme", "x" * (library.MAX_BYTES + 1))
    assert (box / "README.md").read_text() == "# HAI OS\n"


def test_a_user_model_over_the_prompts_cap_never_reaches_disk(box):
    with pytest.raises(LibraryError, match="truncated"):
        library.write("user", "#\n" + "x" * library.USER_MAX_CHARS)
    assert (box / "machine/alignment/proposals/USER.md").read_text() == USER


def test_an_empty_save_is_refused(box):
    with pytest.raises(LibraryError):
        library.write("user", "   \n")


def test_saving_the_user_model_writes_it_and_reports_the_personas(box, monkeypatch):
    composed = []
    monkeypatch.setattr(library.soul, "check", composed.append)
    monkeypatch.setattr(library.soul, "compose", lambda: "owner    SOUL.md, USER.md")
    edited = USER.replace("the owner.", "The owner.")

    out = library.write("user", edited)

    assert (box / "machine/alignment/proposals/USER.md").read_text() == edited
    assert composed == [edited], "the check runs on the candidate, before disk"
    assert out["personas"] == "owner    SOUL.md, USER.md"
    assert out["editable"] is True


PROSPECT = 'interests = ["ransomware this week", "CVE exploit"]\nthreshold = 0.6\n'


@pytest.fixture
def prospect(box):
    config = box / "hai-research" / "config"
    config.mkdir(parents=True)
    (config / "prospect.toml").write_text(PROSPECT)
    return config / "prospect.toml"


def test_a_config_file_opens_as_its_source(box, prospect):
    assert library.read("prospect")["kind"] == "text"


def test_a_config_save_that_is_not_toml_never_reaches_disk(box, prospect):
    with pytest.raises(LibraryError, match="not valid TOML"):
        library.write("prospect", 'interests = ["unclosed\n')
    assert prospect.read_text() == PROSPECT


def test_a_job_names_its_config_and_what_it_looks_for(box, prospect):
    assert library.job_config("prospect") == {
        "id": "prospect",
        "title": "prospect.toml",
        "focus": ["ransomware this week", "CVE exploit"],
    }
    assert library.job_config("stores") is None


def test_a_job_whose_config_is_not_on_this_box_names_none(box):
    assert library.job_config("prospect") is None

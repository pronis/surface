"""The words the library marks with their definition: read from one file, tolerant of its absence."""

from __future__ import annotations

from pathlib import Path

import pytest

from surface import lexicon, library

SOURCE = """# Lexicon

Intro with an example entry in `- **word** (forms) — text.` form.

## Sharing

- **door** (doors; mark: no) — A narrow listener that checks requests. [Sharing](sharing.md)
- **Talk** — The panel for a conversation.
- **lend** (lent, lending) — To let friends use the loaded model.
- **senses** (mark: no) — What it notices.
- not an entry, just a bullet
"""


def test_an_entry_reads_as_term_forms_and_definition(tmp_path):
    path = tmp_path / "lexicon.md"
    path.write_text(SOURCE)
    got = lexicon.terms(path)
    assert [t["term"] for t in got] == ["door", "Talk", "lend", "senses"]
    assert got[0] == {"term": "door", "forms": ["doors"], "mark": False,
                      "text": "A narrow listener that checks requests."}
    assert got[1]["forms"] == [] and got[1]["mark"] is True
    assert got[2]["forms"] == ["lent", "lending"]


def test_a_flag_alone_leaves_no_forms_and_is_not_a_form(tmp_path):
    path = tmp_path / "lexicon.md"
    path.write_text(SOURCE)
    senses = lexicon.terms(path)[-1]
    assert (senses["forms"], senses["mark"]) == ([], False)
    assert lexicon.brackets("lent, lending") == (["lent", "lending"], True)


def test_the_intro_line_that_shows_the_format_is_not_an_entry(tmp_path):
    path = tmp_path / "lexicon.md"
    path.write_text(SOURCE)
    assert all(t["term"] != "word" for t in lexicon.terms(path))


@pytest.mark.parametrize("make", [lambda p: None, lambda p: p.write_bytes(b"\xff\xfe"), lambda p: p.mkdir()])
def test_a_missing_or_unreadable_file_marks_nothing(tmp_path, make):
    path = tmp_path / "lexicon.md"
    make(path)
    assert lexicon.terms(path) == []


def test_the_real_lexicon_parses_when_the_docs_are_beside_the_checkout():
    path = Path(__file__).parents[2] / "docs" / "lexicon.md"
    if not path.is_file():
        pytest.skip("the composition's docs are not beside this checkout")
    got = lexicon.terms(path)
    assert len(got) >= 25, "the lexicon's entry format changed"
    assert all(t["text"].endswith(".") for t in got)


def test_the_index_carries_the_terms_and_survives_their_absence(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "root", lambda: tmp_path)
    assert library.index()["lexicon"] == []
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "lexicon.md").write_text(SOURCE)
    assert [t["term"] for t in library.index()["lexicon"]] == ["door", "Talk", "lend", "senses"]


def test_the_lexicon_page_is_a_documentation_page_under_the_box_hub():
    entry = library.BY_ID["lexicon"]
    assert (entry.relative, entry.hub, entry.tab) == ("docs/lexicon.md", "the-box", library.DOCUMENTATION)


@pytest.mark.parametrize("bracket", ["mark: no", "Mark: No", "MARK:NO", "mark :  no", "boxes; Mark: No"])
def test_the_flag_reads_in_any_case_and_spacing(bracket):
    assert lexicon.brackets(bracket)[1] is False
    assert "mark" not in " ".join(lexicon.brackets(bracket)[0]).lower()

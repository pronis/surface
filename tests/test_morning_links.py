"""The Morning page's row of links and the Prospects view (src/surface/prospects.py)."""

from __future__ import annotations

import os

from surface import prospects


def test_the_links_row_names_sources_focus_point_and_only_safe_links(tmp_path, monkeypatch):
    vault = tmp_path / "My Vault"
    (vault / "Prospects" / "Profile").mkdir(parents=True)
    (vault / "Prospects" / "Profile" / "Profile.md").write_text("hub")
    (vault / "Focus point.md").write_text("x")
    monkeypatch.setenv("PRONIS_VAULT", str(vault))
    monkeypatch.setenv("PRONIS_TASKS_FILE", str(vault / "Focus point.md"))
    monkeypatch.setenv("PRONIS_MORNING_LINKS",
                       "Diary|https://cal.example; Evil|javascript:alert(1);|https://nolabel")
    assert prospects.links() == [
        {"label": "Instructions", "library": "instructions"},
        {"label": "Tasks", "href": "obsidian://open?vault=My%20Vault&file=Focus%20point.md"},
        {"label": "Diary", "href": "https://cal.example"}]
    view = vault / "Prospects" / "Prospects.base"
    assert 'file.inFolder("Prospects")' in view.read_text()
    view.write_text("his edit")
    prospects.links()
    assert view.read_text() == "his edit"


def test_a_vault_folder_that_cannot_be_written_still_gives_the_links(tmp_path, monkeypatch):
    vault = tmp_path / "v"
    (vault / "Prospects" / "Profile").mkdir(parents=True)
    monkeypatch.setenv("PRONIS_VAULT", str(vault))
    monkeypatch.delenv("PRONIS_TASKS_FILE", raising=False)
    monkeypatch.setenv("PRONIS_MORNING_LINKS", "")
    (vault / "Prospects").chmod(0o500)
    try:
        assert prospects.links() == [{"label": "Instructions", "library": "instructions"}]
    finally:
        (vault / "Prospects").chmod(0o700)


def test_the_view_is_written_whole_or_not_at_all(tmp_path, monkeypatch):
    vault = tmp_path / "v"
    (vault / "Prospects").mkdir(parents=True)
    monkeypatch.setenv("PRONIS_VAULT", str(vault))
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("killed")))

    prospects.links()

    # A half-written Prospects.base would count as "his edit" from then on.
    assert not (vault / "Prospects" / "Prospects.base").exists()


def test_the_links_row_opens_why_md_in_the_library_when_it_exists(tmp_path, monkeypatch):
    monkeypatch.setenv("PRONIS_VAULT", str(tmp_path / "v"))
    monkeypatch.delenv("PRONIS_TASKS_FILE", raising=False)
    monkeypatch.setenv("PRONIS_MORNING_LINKS", "")
    why = tmp_path / "WHY.md"
    monkeypatch.setenv("PRONIS_BRIEF_WHY", str(why))
    assert prospects.links() == []
    why.write_text("Money first.\n")
    [link] = prospects.links()
    assert (link["label"], link["doc"]) == ("WHY.md", "why")
    # Its hover says what reads it, now that a Priority sentence no longer ranks the tasks.
    assert "task list" in link["title"]

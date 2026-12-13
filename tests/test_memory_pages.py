"""The Library's Memory tab: live memoryfield pages read and saved as documents."""

from __future__ import annotations

import json
import sys

import pytest

from surface import library, memory_pages, proposals
from surface.library import LibraryError

PAGE = "---\ntitle: \"Omp seam\"\nprovenance: \"tool_observed\"\ncategory: \"seams/omp\"\n" \
    "source: \"omp docs\"\nauthor: \"user\"\n---\n\nOmp reads its rules from `AGENTS.md`.\n"
TOP = "---\ntitle: \"A loose note\"\nauthor: \"user\"\n---\n\nNo category folder.\n"


@pytest.fixture
def field(tmp_path, monkeypatch):
    """A composition root holding both page folders the CLI reads: the git checkout's and the box's own."""
    monkeypatch.setattr(proposals, "_root", lambda: tmp_path)
    pages = tmp_path / "memoryfield" / "pages"
    (pages / "seams" / "omp").mkdir(parents=True)
    (pages / "seams" / "omp" / "omp-seam-aaaa1111.md").write_text(PAGE)
    (pages / "loose-note-bbbb2222.md").write_text(TOP)
    local = tmp_path / ".pronis-shared" / "memoryfield" / "pages"
    local.mkdir(parents=True)
    (local / "box-page-cccc3333.md").write_text(
        "---\ntitle: \"Box page\"\ncategory: \"code/local-repo\"\n---\n\nOne box.\n")
    return tmp_path


@pytest.fixture
def cli(field, tmp_path, monkeypatch):
    """A stand-in for `pronis-memory`: records its argv and stdin, replaces the page like the real one."""
    log = tmp_path / "cli.jsonl"
    script = tmp_path / "cli.py"
    script.write_text(
        "import json, os, sys\n"
        "sys.stdin_text = sys.stdin.read()\n"
        f"open({str(log)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], "
        "'stdin': sys.stdin_text, 'root': os.environ.get('PRONIS_MEMORYFIELD_ROOT')}) + '\\n')\n"
        f"fail = os.path.exists({str(tmp_path / 'fail')!r})\n"
        f"pages = {str(field / 'memoryfield' / 'pages')!r}\n"
        "if not fail:\n"
        "    sent = json.loads(sys.stdin_text)\n"
        "    os.remove(pages + '/seams/omp/' + sent['replaces'] + '.md')\n"
        "    open(pages + '/seams/omp/omp-seam-dddd4444.md', 'w').write("
        "'---\\ntitle: \"' + sent['title'] + '\"\\ncategory: \"' + sent['category'] + '\"\\n---\\n\\n' + sent['content'] + '\\n')\n"
        "print(json.dumps({'error': 'ValueError: no page'} if fail else {'page_id': 'omp-seam-dddd4444'}))\n"
        "sys.exit(1 if fail else 0)\n")
    monkeypatch.setenv("PRONIS_MEMORY_CLI", f"{sys.executable} {script}")
    return lambda: [json.loads(line) for line in log.read_text().splitlines()]


def test_the_index_lists_every_live_page_by_category_with_its_frontmatter_title(field):
    groups = memory_pages.groups()
    assert groups, "the fixture holds pages"
    by_title = {g["title"]: g["entries"] for g in groups}
    assert set(by_title) == {"code/local-repo", "seams/omp", "other"}
    [entry] = by_title["seams/omp"]
    assert entry["id"] == "memory:omp-seam-aaaa1111" and entry["title"] == "Omp seam"
    assert entry["editable"] is True and entry["kind"] == "markdown"
    assert by_title["other"][0]["title"] == "A loose note"
    assert library.index()["tabs"][-1]["id"] == "memory"
    assert library.index()["tabs"][-1]["groups"] == groups


def test_read_returns_the_body_alone_and_keeps_the_title_apart(field):
    got = library.read("memory:omp-seam-aaaa1111")
    assert got["text"] == "Omp reads its rules from `AGENTS.md`."
    assert got["title"] == "Omp seam" and got["editable"] is True and got["id"] == "memory:omp-seam-aaaa1111"


def test_a_page_replaced_elsewhere_reads_as_a_clear_error_not_a_blank(field):
    with pytest.raises(LibraryError, match="replaced or removed"):
        library.read("memory:gone-eeee5555")


@pytest.mark.parametrize("bad", ["memory:../x", "memory:a/b", "memory:UPPER", "memory:", "memory:-x",
                                 "memory:a.b", "memory:x\n"])
def test_a_crafted_id_is_refused_on_read_and_write(field, cli, bad):
    with pytest.raises(LibraryError):
        library.read(bad)
    with pytest.raises(LibraryError):
        library.write(bad, "text", "text")


def test_save_goes_through_the_cli_with_replaces_and_returns_the_new_id(field, cli):
    got = library.write("memory:omp-seam-aaaa1111", "Fixed line.", "Omp reads its rules from `AGENTS.md`.")
    [call] = cli()
    assert call["argv"] == ["write", "-"]
    sent = json.loads(call["stdin"])
    assert sent == {"content": "Fixed line.", "title": "Omp seam", "category": "seams/omp",
                    "source": "omp docs", "provenance": "owner_decision",
                    "replaces": "omp-seam-aaaa1111"}
    assert call["root"] == str(field / ".pronis-shared" / "memoryfield")
    assert got["id"] == "memory:omp-seam-dddd4444"
    assert got["text"] == "Fixed line." and got["title"] == "Omp seam"
    with pytest.raises(LibraryError, match="replaced or removed"):
        library.read("memory:omp-seam-aaaa1111")


def test_save_refused_when_the_page_changed_since_the_editor_opened(field, cli):
    with pytest.raises(LibraryError, match="changed on this box"):
        library.write("memory:omp-seam-aaaa1111", "mine", "an older text")
    assert not (field / "cli.jsonl").exists()


def test_save_refused_when_the_page_no_longer_exists(field, cli):
    with pytest.raises(LibraryError, match="replaced or removed"):
        library.write("memory:gone-eeee5555", "mine", "x")
    assert not (field / "cli.jsonl").exists()


def test_save_needs_text_and_base(field, cli):
    with pytest.raises(LibraryError):
        library.write("memory:omp-seam-aaaa1111", "   ", "Omp reads its rules from `AGENTS.md`.")
    with pytest.raises(LibraryError):
        library.write("memory:omp-seam-aaaa1111", "x", None)


def test_a_cli_failure_shows_its_error_and_the_page_is_untouched(field, cli, tmp_path):
    (tmp_path / "fail").write_text("")
    with pytest.raises(LibraryError, match="no page"):
        library.write("memory:omp-seam-aaaa1111", "x", "Omp reads its rules from `AGENTS.md`.")
    assert "Omp reads" in library.read("memory:omp-seam-aaaa1111")["text"]


def test_a_missing_cli_is_reported_not_raised_raw(field, monkeypatch, tmp_path):
    monkeypatch.setenv("PRONIS_MEMORY_CLI", str(tmp_path / "absent"))
    with pytest.raises(LibraryError, match="pronis-memory"):
        library.write("memory:omp-seam-aaaa1111", "x", "Omp reads its rules from `AGENTS.md`.")


def test_a_box_page_or_a_seeded_one_is_read_only(field, cli):
    seeded = field / "memoryfield" / "pages" / "skill-x-eeee5555.md"
    seeded.write_text("---\ntitle: \"skill: x\"\ngenerated_by: \"skill_seed\"\n---\n\nSeeded.\n")
    for page_id, body in (("box-page-cccc3333", "One box."), ("skill-x-eeee5555", "Seeded.")):
        assert library.read(f"memory:{page_id}")["editable"] is False
        with pytest.raises(LibraryError, match="seeded"):
            library.write(f"memory:{page_id}", "changed", body)
    listed = {e["id"]: e["editable"] for g in library.index()["tabs"][-1]["groups"] for e in g["entries"]}
    assert listed["memory:box-page-cccc3333"] is False and listed["memory:omp-seam-aaaa1111"] is True
    assert not (field / "cli.jsonl").exists(), "a refused save never reaches the CLI"


def test_a_save_names_the_pages_still_linking_to_the_old_id(field, cli):
    (field / "memoryfield" / "pages" / "loose-note-bbbb2222.md").write_text(
        TOP.replace("No category folder.", "See omp-seam-aaaa1111."))
    got = library.write("memory:omp-seam-aaaa1111", "Fixed line.", "Omp reads its rules from `AGENTS.md`.")
    assert got["note"] == "Saved, and pushed to every box. These pages still link to the old one: A loose note."

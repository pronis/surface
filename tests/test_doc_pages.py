"""The handbook and the blueprint as cockpit pages: the handbook's fragment
contract, and sharing a page as a standalone file (library.share)."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from pronis_surface import library
from pronis_surface.library import LibraryError

DOCS = Path(__file__).parents[2] / "docs"

#: The vocabulary cockpit/docpage.js builds and cockpit/docpage.css styles; the
#: plan's "The handbook fragment" contract (hai-os docs/plans/2026-11-25-native-doc-pages.md).
ALLOWED_TAGS = {
    "article", "section", "h2", "h3", "p", "ul", "ol", "li", "table", "thead", "tbody", "tr",
    "th", "td", "pre", "code", "figure", "figcaption", "div", "aside", "a", "strong", "em",
    "kbd", "br", "span",
    # Inline diagrams.
    "svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text",
    "tspan", "title", "desc", "defs", "marker",
}
FORBIDDEN_ATTRS = re.compile(r"^(on.*|style|src|srcdoc|xlink:href|formaction)$")
CLASSES = {"doc", "lede", "cards", "card", "note", "ink", "dim", "line", "accent", "think",
           "warn", "ok",
           # The opening, the cockpit drawn small, the day, the dial, the steps (chunk F).
           "intro", "face", "chips", "pair", "badge", "on", "off", "mock", "pv-head", "pv-status",
           "pv-ask", "pv-grid", "pv", "pv-span", "them", "me", "answer", "day", "positions",
           "lit", "pull", "steps"}


class _Walk(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict]] = []
        self.depth = 0
        self.roots: list[str] = []
        self.stray_text = ""

    def handle_starttag(self, tag, attrs):
        if self.depth == 0:
            self.roots.append(tag)
        self.tags.append((tag, dict(attrs)))
        if tag not in {"br", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}:
            self.depth += 1

    def handle_startendtag(self, tag, attrs):
        if self.depth == 0:
            self.roots.append(tag)
        self.tags.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        if tag not in {"br", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth == 0:
            self.stray_text += data.strip()


def _library_ids() -> set[str]:
    return {e.id for e in library.MANIFEST}


def test_the_handbook_is_one_article_in_the_pages_vocabulary():
    walk = _Walk()
    walk.feed((DOCS / "HAI-OS.html").read_text(encoding="utf-8"))
    assert walk.tags, "the handbook is empty"
    assert walk.roots == ["article"] and not walk.stray_text, (walk.roots, walk.stray_text[:80])
    root = walk.tags[0][1]
    assert "doc" in root.get("class", "").split() and root.get("data-title")
    assert sorted({t for t, _ in walk.tags} - ALLOWED_TAGS) == []
    bad = sorted({(t, a) for t, attrs in walk.tags for a in attrs if FORBIDDEN_ATTRS.match(a)})
    assert bad == []
    classes = {c for _, attrs in walk.tags for c in (attrs.get("class") or "").split()}
    assert sorted(classes - CLASSES) == []
    sections = [attrs for t, attrs in walk.tags if t == "section"]
    assert len(sections) >= 3
    assert all(s.get("id") and s.get("data-label") for s in sections)


def test_every_link_in_the_handbook_opens_a_library_page_or_the_web():
    walk = _Walk()
    walk.feed((DOCS / "HAI-OS.html").read_text(encoding="utf-8"))
    links = [attrs for t, attrs in walk.tags if t == "a"]
    assert links, "the handbook links nowhere"
    ids = _library_ids()
    for attrs in links:
        if "data-doc" in attrs:
            assert attrs["data-doc"] in ids, attrs
            assert "href" not in attrs, attrs
        else:
            assert re.match(r"^https://", attrs.get("href", "")), attrs


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


PAGE = "<!DOCTYPE html><title>HAI OS</title><article class=doc></article>"


def test_a_shared_page_lands_in_the_download_folder_under_a_name_chosen_here(home):
    out = library.share("handbook", PAGE)
    saved = Path(out["path"])
    assert saved.parent == home / "Downloads"
    assert re.fullmatch(r"hai-os-handbook-\d{8}-\d{6}\.html", saved.name)
    assert saved.read_text(encoding="utf-8") == PAGE
    assert out["id"] == "handbook"
    assert library.share("blueprint", PAGE)["id"] == "blueprint"


def test_the_download_folder_is_the_desktops_own(home):
    (home / "config").mkdir()
    (home / "config/user-dirs.dirs").write_text(
        '# written by xdg-user-dirs-update\nXDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n')
    assert library.downloads_dir() == home / "Téléchargements"
    # "$HOME/" alone means the folder is not set, by the spec.
    (home / "config/user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/"\n')
    assert library.downloads_dir() == home / "Downloads"


@pytest.mark.parametrize(("entry", "html", "refusal"), [
    ("claude", PAGE, "not a page that can be shared"),
    ("nope", PAGE, "no such file"),
    ("handbook", "<p>half a page</p>", "whole HTML document"),
    ("handbook", 42, "whole HTML document"),
    ("handbook", PAGE + "x" * library.SHARE_MAX_BYTES, "over"),
])
def test_a_share_that_is_not_a_bounded_page_is_refused(home, entry, html, refusal):
    with pytest.raises(LibraryError, match=refusal):
        library.share(entry, html)
    assert not (home / "Downloads").exists()

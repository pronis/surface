"""The Morning page's Important mail is an addon's: with none registered the page shows no mail, no error (chunk 8)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pronis_surface import brief, library, mail_picks
from pronis_surface.handlers import pages

EMPTY = {"keys": [], "picks": [], "near": [], "at": None}
NOW = datetime(2026, 11, 11, 8, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def none_registered():
    saved = mail_picks.snapshot()
    mail_picks.clear()
    yield
    mail_picks.restore(saved)


def test_with_no_provider_the_answer_is_the_empty_shape_the_page_already_draws():
    assert not mail_picks.active()
    assert mail_picks.important(shown=None) == EMPTY
    mail_picks.important(shown=None)["keys"].append("x")
    assert mail_picks.important(shown=None) == EMPTY, "a caller's edit must not reach the next answer"


def test_a_registered_provider_answers_and_is_asked_for_every_pick():
    asked = []
    mail_picks.register(important=lambda shown=None: asked.append(shown) or {"keys": ["k"], "at": "x"})
    assert mail_picks.active()
    assert mail_picks.important(shown=None) == {"keys": ["k"], "at": "x"}
    assert asked == [None]


def test_a_snapshot_restores_what_a_refused_module_registered():
    before = mail_picks.snapshot()
    mail_picks.register(important=lambda shown=None: {})
    mail_picks.restore(before)
    assert not mail_picks.active()


def test_the_cockpit_rank_answer_is_empty_without_the_addon():
    assert pages.rank_mail(None, None) == EMPTY


def test_the_what_mail_matters_note_is_listed_only_while_the_addon_is_on(monkeypatch, tmp_path):
    monkeypatch.setenv("HAI_VAULT", str(tmp_path / "vault"))
    entry = next(e for e in library.MANIFEST if e.id == "mail-criteria")
    note = library.path_of(entry)
    note.parent.mkdir(parents=True)
    note.write_text("# What mail matters\n")
    listed = lambda: {e["id"] for t in library.index()["tabs"] for g in t["groups"] for e in g["entries"]}  # noqa: E731
    assert "mail-criteria" not in listed(), "the file exists, the addon is off"
    mail_picks.register(important=lambda shown=None: {})
    assert "mail-criteria" in listed()


def test_the_dawn_note_names_no_mail_while_the_addon_is_off(monkeypatch):
    """Raw unread mail put newsletters in the direction as if they were news (2026-11-12): without the
    rating that fallback is not the addon-off behaviour, silence is."""
    unread = [{"date": (NOW - timedelta(hours=2)).isoformat(), "from": "News", "subject": "peas", "read": False}]
    monkeypatch.setattr(brief.morning, "read", lambda: {"mail": {"accounts": [{"name": "work", "messages": unread}]}})
    assert brief._rated(NOW) is None
    assert brief._mail(NOW) == "" and brief._unread(NOW) == ""

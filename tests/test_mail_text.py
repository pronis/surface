"""The engine's `mail` tool text: Thunderbird's cache listed, searched and opened."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from pronis_surface import mail_text, morning
from tests.test_morning import make_profile, mbox

NOW = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    profile = make_profile(tmp_path)
    monkeypatch.setenv(morning.PROFILE_ENV, str(profile))
    (profile / "ImapMail" / "imap.me.com" / "INBOX").write_bytes(mbox(
        ("Ada <ada@x.org>", "Lunch on Friday?", "Mon, 05 Oct 2026 21:00:00 +0000", "0001"),
        ("Bank <noreply@bank.example>", "Your statement  is\n ready", "Tue, 06 Oct 2026 07:30:00 +0000", "0000"),
    ))
    # Later than the bank's by the instant, earlier as text: sorting the ISO strings put it last.
    (profile / "ImapMail" / "imap.work.org" / "INBOX").write_bytes(mbox(
        ("Cy <cy@w.org>", "Standup moved", "Tue, 06 Oct 2026 03:45:00 -0500", "0001"),
    ))
    yield profile
    monkeypatch.delenv("TZ")
    time.tzset()


def test_the_list_is_newest_first_with_refs_and_unread_marked(inbox):
    out = mail_text.render(now=NOW).splitlines()
    assert out[0].startswith("3 messages found, newest first, as Thunderbird last synced")
    cy, bank, ada = out[1:4]
    assert cy.endswith("Tue 06 Oct 08:45, from Cy to work@example.org: Standup moved")
    assert bank.endswith("Tue 06 Oct 07:30, unread, from Bank to me@example.com: Your statement is ready")
    assert ada.endswith("Mon 05 Oct 21:00, from Ada to me@example.com: Lunch on Friday?")
    assert bank.startswith("[") and bank[7] == "]"
    assert len(out) == 4


def test_unread_find_and_account_narrow_the_list(inbox):
    unread = mail_text.render(unread=True, now=NOW)
    assert unread.startswith("1 unread message found") and "Bank" in unread and "Ada" not in unread
    found = mail_text.render(find="lunch ADA", now=NOW)
    assert found.startswith("1 message matching 'lunch ADA' found") and "Ada" in found
    assert mail_text.render(find="ada@x.org", now=NOW).startswith("1 message matching")
    work = mail_text.render(account="work", now=NOW)
    assert work.startswith("1 message found") and "Cy" in work


def test_an_account_not_kept_offline_is_named(inbox):
    for directory in (inbox / "ImapMail" / "imap.work.org").iterdir():
        directory.unlink()
    (inbox / "ImapMail" / "imap.work.org").rmdir()
    out = mail_text.render(now=NOW).splitlines()
    assert out[-1] == "Not read (not kept offline in Thunderbird): work@example.org."


def test_open_by_ref_gives_the_sender_address_and_the_body(inbox):
    ref = mail_text.render(now=NOW).splitlines()[3][1:7]
    assert mail_text.open_message(f"[{ref}]").splitlines() == [
        "From: Ada <ada@x.org>", "To account: me@example.com", "Date: Mon 05 Oct 21:00",
        "Subject: Lunch on Friday?", "", "body line", "From the archive, an escaped line"]
    assert mail_text.open_message("zzzzzz").startswith("No message with ref 'zzzzzz'")


def test_no_profile_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(morning, "THUNDERBIRD", tmp_path / "none")
    monkeypatch.delenv(morning.PROFILE_ENV, raising=False)
    assert mail_text.render() == mail_text.NO_MAIL


def test_a_list_parses_no_body_and_an_open_only_its_own_inbox(inbox, monkeypatch):
    """Live 2026-11-12: a search parsed 1,523 bodies (41 of 72 s under load) and timed out."""
    parsed: list[bytes] = []
    real = morning._body
    monkeypatch.setattr(morning, "_body", lambda raw: parsed.append(raw) or real(raw))
    lines = mail_text.render(find="o", now=NOW).splitlines()
    assert parsed == [] and len(lines) == 4
    # The ref leads with its account's place in Thunderbird's list: me@ first, work@ second.
    cy, bank = lines[1][1:7], lines[2][1:7]
    assert cy[0] == "1" and bank[0] == "0"
    assert "Standup moved" in mail_text.open_message(cy)
    assert len(parsed) == 1, "only the work inbox's one message was parsed"
    assert mail_text.open_message("9" + cy[1:]).startswith("No message with ref")


def _engine(reached: bool = True) -> dict:
    """`/v1/mail/recent`'s shape, as the engine's `mail` tool hands it over on stdin."""
    return {"fetched": NOW.isoformat(), "accounts": [{
        "connector": "imap", "account": "me@example.com", "reached": reached,
        "messages": [{"headers": {"from": "Dee <dee@y.org>", "subject": "Invoice 12",
                                  "date": "Tue, 06 Oct 2026 08:50:00 +0000"},
                      "read": False, "body": "Please pay.", "uid": "7", "uidvalidity": "1"}]
        if reached else []}]}


def test_engine_accounts_come_first_and_replace_thunderbirds_copy(inbox):
    """Owner, 2026-11-23: a box with IMAP connected to the engine and no Thunderbird found no mail."""
    out = mail_text.render(now=NOW, engine=_engine()).splitlines()
    assert out[0].startswith("2 messages found, newest first, connected accounts read live from the mail server, the others as")
    dee, cy = out[1:3]
    assert dee.endswith("Tue 06 Oct 08:50, unread, from Dee to me@example.com: Invoice 12")
    assert dee[1] == "0" and cy[1] == "2", "engine account at place 0, Thunderbird's after it"
    assert "Bank" not in "\n".join(out), "the engine holds me@, so Thunderbird's copy is skipped"
    assert mail_text.open_message(dee[1:7], engine=_engine()).splitlines()[-1] == "Please pay."
    assert "Standup moved" in mail_text.open_message(cy[1:7], engine=_engine())


def test_engine_accounts_read_without_a_thunderbird_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(morning, "THUNDERBIRD", tmp_path / "none")
    monkeypatch.delenv(morning.PROFILE_ENV, raising=False)
    out = mail_text.render(now=NOW, engine=_engine())
    assert out.startswith("1 message found") and "read live from the mail server" in out
    assert "Invoice 12" in out
    refused = mail_text.render(now=NOW, engine=_engine(reached=False)).splitlines()
    assert refused[-1] == "No account could be read. Not read (its mail server refused the login or did not answer): me@example.com."

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hai_surface import library, mail_rank, morning

NOW = datetime(2026, 11, 11, 8, 0, tzinfo=UTC)

PREFS = """\
user_pref("mail.accountmanager.accounts", "account1");
user_pref("mail.account.account1.server", "server1");
user_pref("mail.server.server1.type", "imap");
user_pref("mail.server.server1.name", "me@example.com");
user_pref("mail.server.server1.directory-rel", "[ProfD]ImapMail/imap.me.com");
"""

# A Thunderbird summary: message ids and their flags, 1 read and 0 unread.
MSF = """// <!-- <mdb:mork:z v="1.4"/> -->
< <(a=c)> // (f=iso-8859-1)
  (80=ns:msg:db:row:scope:msgs:all)(83=message-id)(88=flags)
  (96=ns:msg:db:table:kind:msgs)>
<(4E6=old@x.org)(4E7=boss@x.org)(4E8=news@x.org)>
{{1:^80 {{(k^96:c)(s=9)}}
  [1(^83^4E6)(^88={old})]
  [2(^83^4E7)(^88={boss})]
  [3(^83^4E8)(^88={news})]}}
"""

MAILS = [  # oldest first, as an mbox holds them
    ("old@x.org", "Ada <ada@x.org>", "Lunch on Friday?", "Mon, 09 Nov 2026 09:00:00 +0100"),
    ("boss@x.org", "Bo <bo@x.org>", "Contract to sign today", "Tue, 10 Nov 2026 09:00:00 +0100"),
    ("news@x.org", "News <news@x.org>", "Top stories", "Wed, 11 Nov 2026 07:00:00 +0100"),
]


@pytest.fixture
def inbox(monkeypatch, tmp_path):
    """A real profile on disk: prefs.js, an mbox and its .msf, read by the real reader."""
    root = tmp_path / "thunderbird"
    profile = root / "p"
    folder = profile / "ImapMail" / "imap.me.com"
    folder.mkdir(parents=True)
    (profile / "prefs.js").write_text(PREFS)
    (folder / "INBOX").write_bytes(b"".join(
        f"From - Tue Oct  6 08:00:00 2026\nX-Mozilla-Status: 0000\nMessage-ID: <{mid}>\n"
        f"From: {sender}\nSubject: {subject}\nDate: {date}\n\nthe text of {mid}\n\n".encode()
        for mid, sender, subject, date in MAILS))
    monkeypatch.setattr(morning, "THUNDERBIRD", root)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HAI_VAULT", str(tmp_path / "vault"))
    monkeypatch.delenv(mail_rank.ROWS_ENV, raising=False)
    monkeypatch.delenv("HAI_JOB_MODEL", raising=False)

    def flags(old="1", boss="0", news="0"):
        (folder / "INBOX.msf").write_text(MSF.format(old=old, boss=boss, news=news))
    flags()
    return flags


@pytest.fixture
def model(monkeypatch):
    asked = []

    def chat(token, system, user):
        asked.append(user)
        # Newest unread first: 1 is the newsletter, 2 the contract; 7 is no email here.
        return "1: 2\n2: 9.4\n7: 10\nthe rest is noise: 3"
    monkeypatch.setattr(mail_rank.brief, "chat", chat)
    return asked


def test_only_unread_mail_is_rated_and_the_page_shows_the_pick(inbox, model):
    out = mail_rank.grade("tok", now=NOW)
    assert out == {"graded": 2, "important": 1, "unread": 2, "failed": 0}
    assert len(model) == 1
    assert "Lunch on Friday" not in model[0], "a read mail reached the model"
    assert '<data name="inbox">' in model[0] and "2. Bo | Contract to sign today | direct" in model[0]
    assert '<data name="criteria">' in model[0] and "# What mail matters" in model[0]
    shown = mail_rank.important()
    assert shown["keys"] and shown["keys"][0].endswith("|Bo|Contract to sign today")
    assert shown["picks"][0]["score"] == 9 and shown["picks"][0]["body"] == "the text of boss@x.org"
    assert shown["picks"][0]["account"] == "me@example.com"
    assert "id" not in shown["picks"][0] and "summary" not in shown["picks"][0]


def test_a_mail_read_after_its_rating_leaves_the_page_without_a_run(inbox, model):
    mail_rank.grade("tok", now=NOW)
    assert mail_rank.important()["keys"]
    inbox(boss="1")
    assert mail_rank.important() == {"keys": [], "picks": [], "at": NOW.isoformat()}


def test_a_rated_mail_is_never_asked_again_until_the_criteria_change(inbox, model):
    mail_rank.grade("tok", now=NOW)
    again = mail_rank.grade("tok", now=NOW)
    assert len(model) == 1 and again["graded"] == 0 and again["important"] == 1
    note = mail_rank.criteria_path()
    assert note.read_text() == mail_rank.DEFAULT_CRITERIA
    note.write_text("- Contracts are never important.\n")
    mail_rank.grade("tok", now=NOW)
    assert len(model) == 2 and "Contracts are never important" in model[1]


def test_a_pick_deeper_than_the_daily_run_stays_until_read(inbox, model, monkeypatch):
    monkeypatch.setenv(mail_rank.ROWS_ENV, "3")
    mail_rank.grade("tok", now=NOW)
    # The daily run reads only the newest message: the contract is beyond it, still unread.
    monkeypatch.setenv(mail_rank.ROWS_ENV, "1")
    assert mail_rank.grade("tok", now=NOW)["important"] == 1
    assert mail_rank.important()["keys"]


def test_every_batch_failing_fails_the_run_and_keeps_nothing(inbox, monkeypatch):
    def down(token, system, user):
        raise OSError("connection refused")
    monkeypatch.setattr(mail_rank.brief, "chat", down)
    with pytest.raises(mail_rank.RankError, match="no batch could be graded"):
        mail_rank.grade("tok", now=NOW)
    assert mail_rank.important() == {"keys": [], "picks": [], "at": None}


def test_a_corrupt_file_is_named_not_read_as_empty(inbox, model):
    path = mail_rank.state_file()
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert "does not parse" in mail_rank.important()["error"]
    with pytest.raises(mail_rank.RankError):
        mail_rank.grade("tok", now=NOW)


def test_the_page_before_any_run_shows_nothing_important(inbox):
    assert mail_rank.important() == {"keys": [], "picks": [], "at": None}


def test_the_jobs_row_opens_the_note_the_rating_reads(inbox, model):
    mail_rank.grade("tok", now=NOW)
    entry = next(e for e in library.MANIFEST if e.id == "mail-criteria")
    assert library.path_of(entry) == mail_rank.criteria_path()
    assert library.job_config("morning-brief")["id"] == "mail-criteria"


def test_the_kept_file_holds_scores_only_for_unread_mail(inbox, model):
    mail_rank.grade("tok", now=NOW)
    kept = json.loads(Path(mail_rank.state_file()).read_text())
    assert sorted(kept["scores"].values()) == [2, 9]

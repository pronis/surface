import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from morning import mail_rank
from surface import library, morning, sources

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
    monkeypatch.setenv("PRONIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.delenv(mail_rank.ROWS_ENV, raising=False)
    monkeypatch.delenv("PRONIS_JOB_MODEL", raising=False)
    monkeypatch.setattr(mail_rank, "RETRY_WAIT_S", 0)
    # No engine account unless a test connects one (`engine`).
    monkeypatch.setattr(sources, "engine_mail", lambda config, unread=None: {"accounts": []})
    monkeypatch.setattr(sources, "_marked", set())
    monkeypatch.setattr(sources, "_mail", None)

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


def _imap(uid, sender, subject, date, validity="9"):
    return {"id": f"imap:<{uid}@y>", "read": False, "body": f"imap text {uid}", "uid": str(uid),
            "uidvalidity": validity,
            "headers": {"from": sender, "subject": subject, "date": date, "message-id": f"<{uid}@y>"}}


@pytest.fixture
def engine(monkeypatch):
    """The engine's IMAP answer the rating gets: {"accounts": [...]}, set per test."""
    answer = {"accounts": []}
    asked = []

    def engine_mail(config, unread=None):
        asked.append(unread)
        return answer
    monkeypatch.setattr(sources, "engine_mail", engine_mail)
    answer["asked"] = asked
    return answer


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
    assert mail_rank.important() == {"keys": [], "picks": [], "near": [], "at": NOW.isoformat()}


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
    assert mail_rank.important() == {"keys": [], "picks": [], "near": [], "at": None}


def test_a_batch_that_times_out_once_is_asked_again_and_the_run_passes(inbox, monkeypatch):
    calls = []

    def flaky(token, system, user):
        calls.append(user)
        if len(calls) == 1:
            raise httpx.ReadTimeout("timed out")
        return "1: 2\n2: 9"
    monkeypatch.setattr(mail_rank.brief, "chat", flaky)
    out = mail_rank.grade("tok", now=NOW)
    assert len(calls) == 2 and out["graded"] == 2 and out["failed"] == 0


def test_a_batch_failing_twice_is_left_for_the_next_run(inbox, monkeypatch):
    calls = []

    def down(token, system, user):
        calls.append(1)
        raise httpx.ReadTimeout("timed out")
    monkeypatch.setattr(mail_rank.brief, "chat", down)
    with pytest.raises(mail_rank.RankError, match="no batch could be graded"):
        mail_rank.grade("tok", now=NOW)
    assert len(calls) == mail_rank.TRIES


@pytest.mark.parametrize("answer, scores", [
    # A small local model answered all on one line, and once numbered from 0 (2026-11-11).
    ("1:0 2:9, 3:7", {0: 0, 1: 9, 2: 7}),
    ("1: 2 - a newsletter\nmeeting 3: 30 is noise", {0: 2}),
    ("0: 0\n1: 9\n2: 0", None),
])
def test_an_answer_is_read_by_its_numbers_and_one_counted_from_zero_fails(monkeypatch, answer, scores):
    monkeypatch.setattr(mail_rank.brief, "chat", lambda token, system, user: answer)
    batch = [{"from": "a", "subject": "s"}] * 3
    if scores is None:
        with pytest.raises(ValueError, match="from 0"):
            mail_rank.score("tok", batch, "notes")
    else:
        assert mail_rank.score("tok", batch, "notes") == scores


def test_a_corrupt_file_is_named_not_read_as_empty(inbox, model):
    path = mail_rank.state_file()
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert "does not parse" in mail_rank.important()["error"]
    with pytest.raises(mail_rank.RankError):
        mail_rank.grade("tok", now=NOW)


def test_the_page_before_any_run_shows_nothing_important(inbox):
    assert mail_rank.important() == {"keys": [], "picks": [], "near": [], "at": None}


def test_the_jobs_row_opens_the_note_the_rating_reads(inbox, model):
    mail_rank.grade("tok", now=NOW)
    entry = next(e for e in library.MANIFEST if e.id == "mail-criteria")
    assert library.path_of(entry) == mail_rank.criteria_path()
    assert library.job_config("morning-brief")["id"] == "mail-criteria"


def test_the_kept_file_holds_scores_only_for_unread_mail(inbox, model):
    mail_rank.grade("tok", now=NOW)
    kept = json.loads(Path(mail_rank.state_file()).read_text())
    assert sorted(kept["scores"].values()) == [2, 9]


def test_the_count_is_unread_mail_thunderbird_reads_past_the_read_ones(inbox, model, monkeypatch):
    # The newest message is read: one unread asked for is the contract, below it.
    inbox(news="1")
    monkeypatch.setenv(mail_rank.ROWS_ENV, "1")
    out = mail_rank.grade("tok", now=NOW)
    assert out["unread"] == 1
    assert "Contract to sign today" in model[0] and "Top stories" not in model[0]


def test_engine_accounts_are_rated_and_replace_the_same_thunderbird_inbox(inbox, model, engine):
    engine["accounts"] = [{"connector": "imap", "account": "me@example.com", "reached": True,
                           "messages": [_imap(52, "Cy <cy@y.org>", "Invoice overdue",
                                              "Wed, 11 Nov 2026 07:30:00 +0100"),
                                        _imap(50, "Bo <bo@y.org>", "Weekly digest",
                                              "Tue, 10 Nov 2026 07:30:00 +0100")]}]
    out = mail_rank.grade("tok", now=NOW)
    assert engine["asked"][0] == mail_rank.ROWS, "the engine was not asked for the unread"
    assert out["unread"] == 2
    assert "Invoice overdue" in model[0] and "Contract to sign today" not in model[0]
    pick = mail_rank.important()["picks"][0]
    assert pick["subject"] == "Weekly digest" and pick["body"] == "imap text 50"
    assert pick["mark"] == {"connector": "imap", "account": "me@example.com", "uid": "50",
                            "uidvalidity": "9"}


def test_an_engine_pick_opened_in_the_cockpit_leaves_the_page(inbox, model, engine):
    engine["accounts"] = [{"connector": "imap", "account": "me@example.com", "reached": True,
                           "messages": [_imap(50, "Al <al@y.org>", "Hello",
                                              "Tue, 10 Nov 2026 07:30:00 +0100"),
                                        _imap(49, "Bo <bo@y.org>", "Weekly digest",
                                              "Mon, 09 Nov 2026 07:30:00 +0100")]}]
    mail_rank.grade("tok", now=NOW)
    assert mail_rank.important()["keys"]
    sources._marked.add(("me@example.com", "9", "49"))
    assert mail_rank.important()["keys"] == []


@pytest.mark.parametrize("listed, rows, kept", [
    ([60, 55], "2", False),   # read since: at or above the oldest unread listed, not listed
    ([60, 55], "5", False),   # fewer unread than asked: every unread was listed
    ([60, 58], "2", True),    # below the oldest listed of a full answer: still unread, deeper
    ([], "2", False),         # nothing unread left
])
def test_an_engine_pick_read_elsewhere_is_dropped_by_the_next_run(inbox, model, engine,
                                                                  monkeypatch, listed, rows, kept):
    def mail(uid, subject):
        return _imap(uid, "Bo <bo@y.org>", subject, "Tue, 10 Nov 2026 07:30:00 +0100")
    account = {"connector": "imap", "account": "me@example.com", "reached": True}
    # The model's second line scores 9: the pick is the second message of each batch.
    engine["accounts"] = [{**account, "messages": [mail(58, "Hello"), mail(57, "Weekly digest")]}]
    mail_rank.grade("tok", now=NOW)
    assert mail_rank.important()["picks"][0]["mark"]["uid"] == "57"
    monkeypatch.setenv(mail_rank.ROWS_ENV, rows)
    engine["accounts"] = [{**account, "messages": [mail(u, f"other {u}") for u in listed]}]
    mail_rank.grade("tok", now=NOW)
    assert any(k.endswith("|Weekly digest") for k in mail_rank.important()["keys"]) is kept


def test_an_unreached_engine_account_keeps_its_picks(inbox, model, engine):
    account = {"connector": "imap", "account": "me@example.com"}
    engine["accounts"] = [{**account, "reached": True, "messages": [
        _imap(58, "Al <al@y.org>", "Hello", "Tue, 10 Nov 2026 07:30:00 +0100"),
        _imap(57, "Bo <bo@y.org>", "Weekly digest", "Mon, 09 Nov 2026 07:30:00 +0100")]}]
    mail_rank.grade("tok", now=NOW)
    engine["accounts"] = [{**account, "reached": False, "messages": []}]
    mail_rank.grade("tok", now=NOW)
    assert mail_rank.important()["keys"]


def test_age_weighs_less_than_the_score():
    # 0.5 a point a day buried a week-old mandatory convocation (2026-11-29); age still
    # breaks near ties: last night's 8 above a week-old 9, a week-old 9 above today's 7.
    picks = [{"score": 9, "date": "2026-11-04T08:00:00+00:00"},
             {"score": 7, "date": "2026-11-11T06:00:00+00:00"},
             {"score": 8, "date": "2026-11-10T20:00:00+00:00"},
             {"score": 10, "date": "2026-10-01T08:00:00+00:00"}]
    order = sorted(picks, key=lambda p: mail_rank._rank(p, NOW), reverse=True)
    assert [p["score"] for p in order] == [8, 9, 7, 10]


def test_hai_os_own_notices_are_never_important_nor_asked(inbox, model, engine):
    # Marked "direct", the model rated them 8-9 even with the note saying no (2026-11-13).
    engine["accounts"] = [{"connector": "imap", "account": "me@example.com", "reached": True,
                           "messages": [_imap(52, "Claude Code <notify@y.org>",
                                              "Claude Code · hai-os — Claude is waiting for your input",
                                              "Wed, 11 Nov 2026 07:30:00 +0100"),
                                        _imap(50, "Bo <bo@y.org>", "Weekly digest",
                                              "Tue, 10 Nov 2026 07:30:00 +0100")]}]
    out = mail_rank.grade("tok", now=NOW)
    assert out["unread"] == 2
    assert "waiting for your input" not in model[0] and "1. Bo | Weekly digest" in model[0]
    kept = json.loads(mail_rank.state_file().read_text())
    assert sorted(kept["scores"].values()) == [0, 2]
    assert not any("Claude Code" in p["subject"] for p in mail_rank.important()["picks"])


@pytest.mark.parametrize("a, b, same", [
    (("no-reply@shop.example", "Votre facture Shop 106934"), ("no-reply@shop.example", "Votre facture Shop 107210"), True),
    (("Sam", "Weekly ExampleOrg Belgium meeting. Monday, November 2 at 18:00"),
     ("Sam", "Weekly ExampleOrg Belgium meeting. Monday, December 7 at 18:00"), True),
    (("Anthropic", "Your receipt #2769-4840-1251"), ("Other", "Your receipt #2769-4840-1251"), False),
    (("the mentor", "Clé the owner"), ("the mentor", "Contrat the owner"), False),
])
def test_a_shape_drops_numbers_and_dates_not_sender_or_words(a, b, same):
    one, two = ({"from": f, "subject": s} for f, s in (a, b))
    assert (mail_rank.shape(one) == mail_rank.shape(two)) is same


def test_mail_seen_twice_before_in_the_same_shape_is_not_important(inbox, model, engine):
    # A monthly receipt the model rated 9 as money topped the page every month (2026-11-16).
    def receipt(uid, n, date, read=False):
        return {**_imap(uid, "Anthropic <billing@y.org>", f"Your receipt #{n}", date), "read": read}
    account = {"connector": "imap", "account": "me@example.com", "reached": True}
    engine["accounts"] = [{**account, "messages": [
        _imap(60, "Al <al@y.org>", "Hello", "Wed, 11 Nov 2026 07:30:00 +0100"),
        receipt(59, "3333", "Tue, 10 Nov 2026 07:30:00 +0100"),
        receipt(40, "2222", "Sat, 10 Oct 2026 07:30:00 +0100", read=True),
        receipt(20, "1111", "Thu, 10 Sep 2026 07:30:00 +0100", read=True)]}]
    mail_rank.grade("tok", now=NOW)
    kept = json.loads(mail_rank.state_file().read_text())
    # The model answered 2 and 9; the receipt's 9 lost RECUR_PENALTY.
    assert sorted(kept["scores"].values()) == [2, 9 - mail_rank.RECUR_PENALTY]
    assert mail_rank.important()["picks"] == []
    assert len(kept["shapes"][mail_rank.shape({"from": "Anthropic", "subject": "Your receipt #1"})]["keys"]) == 3


def test_a_thread_of_replies_is_a_conversation_not_recurring_mail():
    thread = [{"from": "Jo", "subject": "Re: Contract", "date": f"2026-11-0{d}"} for d in (1, 2, 3)]
    shapes = mail_rank._remember({}, thread, NOW)
    assert not mail_rank.routine(thread[2], shapes)
    bills = [{"from": "Undo", "subject": f"Facture {n}", "date": f"2026-0{n}-01"} for n in (7, 8, 9)]
    assert mail_rank.routine(bills[2], mail_rank._remember({}, bills, NOW))
    sent = {"from": "Jo", "subject": "Fwd: Confirmation of Registration – Closing Event", "date": "x"}
    assert not mail_rank.routine(sent, {})


@pytest.mark.parametrize("subject, routine", [
    ("Registration confirmed for ExampleOrg demonstration in front of ExampleCo", True),
    ("Confirmation de votre inscription", True),
    ("Your booking is confirmed", True),
    ("You're registered: Brussels AI meetup", True),
    ("Bevestiging van je reservatie", True),
    ("Can you confirm the contract by Friday?", False),
    ("Clé du propriétaire", False),
])
def test_a_confirmation_subject_is_told_from_a_question(subject, routine):
    assert bool(mail_rank.CONFIRMATION.search(subject)) is routine


def test_a_registration_confirmation_is_not_important(inbox, model, engine):
    engine["accounts"] = [{"connector": "imap", "account": "me@example.com", "reached": True,
                           "messages": [_imap(52, "Al <al@y.org>", "Hello", "Wed, 11 Nov 2026 07:30:00 +0100"),
                                        _imap(50, "ExampleOrg <p@y.org>", "Registration confirmed for the march",
                                              "Tue, 10 Nov 2026 07:30:00 +0100")]}]
    mail_rank.grade("tok", now=NOW)
    assert mail_rank.important()["picks"] == []


def test_automatic_mail_by_its_headers_is_not_important(inbox, model, engine):
    sent = {**_imap(50, "Supabase <x@supabase.com>", "Your project is paused",
                    "Tue, 10 Nov 2026 07:30:00 +0100")}
    sent["headers"]["feedback-id"] = "1:supabase:esp"
    engine["accounts"] = [{"connector": "imap", "account": "me@example.com", "reached": True,
                           "messages": [_imap(52, "Al <al@y.org>", "Hello", "Wed, 11 Nov 2026 07:30:00 +0100"),
                                        sent]}]
    mail_rank.grade("tok", now=NOW)
    assert mail_rank.important()["picks"] == []


@pytest.mark.parametrize(("points", "near"), [(5, True), (6, True), (4, False)])
def test_mail_just_under_the_bar_is_kept_apart_to_fill_the_grouped_list(inbox, monkeypatch, points, near):
    # Newest unread first: 1 is the newsletter, 2 the contract.
    monkeypatch.setattr(mail_rank.brief, "chat", lambda token, system, user: f"1: {points}\n2: 9")
    assert mail_rank.grade("tok", now=NOW)["important"] == 1  # the near one is not Important
    shown = mail_rank.important(shown=None)
    assert [k.split("|")[1] for k in shown["keys"]] == ["Bo"]
    assert [p["from"] for p in shown["near"]] == (["News"] if near else [])
    if near:
        assert shown["near"][0]["score"] == points and shown["near"][0]["subject"] == "Top stories"
        inbox(news="1")  # read since: it leaves the near list as a pick leaves Important
        assert mail_rank.important(shown=None)["near"] == []
    # The morning note's night picks read `keys` and `picks`: never the near mail.
    assert all(p["score"] >= mail_rank.BAR for p in shown["picks"])


def test_a_mandatory_convocation_from_a_no_reply_address_keeps_its_score(inbox, monkeypatch, engine):
    # Actiris's convocation, from NOREPLY@, lost 3 points as automatic mail (2026-11-29).
    monkeypatch.setattr(mail_rank.brief, "chat", lambda token, system, user: "1: 8\n2: 8")
    engine["accounts"] = [{"connector": "imap", "account": "me@example.com", "reached": True,
                           "messages": [_imap(52, "NOREPLY@actiris.be",
                                              "ACTIRIS - Convocation au webinaire obligatoire « En route pour l'emploi »",
                                              "Wed, 11 Nov 2026 07:30:00 +0100"),
                                        _imap(50, "noreply@shop.example", "Your weekly deals",
                                              "Tue, 10 Nov 2026 07:30:00 +0100")]}]
    mail_rank.grade("tok", now=NOW)
    picks = mail_rank.important()["picks"]
    assert picks, "nothing was picked"
    assert [p["subject"][:21] for p in picks] == ["ACTIRIS - Convocation"]
    assert picks[0]["score"] == 8


def test_the_done_button_takes_a_pick_off_for_good_and_logs_it(inbox, model):
    mail_rank.grade("tok", now=NOW)
    shown = mail_rank.important()
    assert len(shown["keys"]) == 1
    done = mail_rank.dismiss(shown["keys"][0], "button", now=NOW)
    assert done == {"dismissed": shown["keys"][0], "marks": []}
    assert mail_rank.important()["keys"] == []
    mail_rank.grade("tok", now=NOW)  # still unread in Thunderbird: the next run keeps it off
    assert mail_rank.important()["keys"] == []
    rows = mail_rank.dismissed_file().read_text().splitlines()
    assert len(rows) == 1
    entry = json.loads(rows[0])
    assert entry["how"] == "button" and entry["score"] == 9 and entry["subject"] == "Contract to sign today"
    assert entry["from"] == "Bo" and entry["at"] == NOW.isoformat()


@pytest.mark.parametrize(("key", "how"), [("nope|x|y", "button"), ("", "button"), (None, "button")])
def test_dismissing_a_mail_not_on_the_list_is_refused(inbox, model, key, how):
    mail_rank.grade("tok", now=NOW)
    with pytest.raises(ValueError):
        mail_rank.dismiss(key, how)
    assert not mail_rank.dismissed_file().exists()


def test_a_damaged_dismissal_log_is_named_not_read_as_empty(inbox, model):
    mail_rank.grade("tok", now=NOW)
    mail_rank.dismissed_file().write_text('{"key": "x"}\n{not json\n')
    assert "does not parse" in mail_rank.important()["error"]


ME = "me@example.com"


@pytest.mark.parametrize(("body", "quoted"), [
    ("Sounds good.\n\nOn Tue, 10 Nov 2026 at 09:00, Me <me@example.com> wrote:\n> Can we meet?", True),
    ("Parfait.\n\nLe mar. 10 nov. 2026 à 09:00, Me <me@example.com> a écrit :\n\n> On se voit ?", True),
    ("On Tue, 10 Nov 2026 at 09:00 Me <\nme@example.com> wrote:\n> hi", True),
    ("Fine.\n\nFrom: Me <me@example.com>\nSent: Tuesday\nSubject: Contract", True),
    ("> De : Me <me@example.com>\n> Envoyé : mardi", True),
    ("Write to me@example.com if you have questions.", False),
    ("On Tue, Al <al@y.org> wrote:\n> cc me@example.com later", False),
    ("", False),
])
def test_a_reply_quoting_the_owner_is_told_from_a_mention(body, quoted):
    assert mail_rank.quotes_owner({"body": body}, frozenset({ME})) is quoted


def test_a_thread_the_owner_wrote_in_gains_points_and_its_chain_with_it(inbox, monkeypatch, engine):
    asked = []

    def chat(token, system, user):
        asked.append(user)
        return "\n".join(f"{n}: 6" for n in range(1, 4))
    monkeypatch.setattr(mail_rank.brief, "chat", chat)
    quoting = _imap(52, "Al <al@y.org>", "Re: Re: Budget 2027", "Wed, 11 Nov 2026 07:30:00 +0100")
    quoting["body"] = "Agreed.\n\nOn Tue, 10 Nov 2026, Me <me@example.com> wrote:\n> Let us cut travel."
    later = _imap(51, "Di <di@y.org>", "RE: Budget 2027", "Wed, 11 Nov 2026 06:30:00 +0100")
    later["body"] = "Adding the finance team.\n\nOn Tue, Al <al@y.org> wrote:\n> Agreed."
    other = _imap(50, "Bo <bo@y.org>", "Re: Offsite", "Tue, 10 Nov 2026 07:30:00 +0100")
    engine["accounts"] = [{"connector": "imap", "account": ME, "reached": True,
                           "messages": [quoting, later, other]}]
    mail_rank.grade("tok", now=NOW)
    assert asked, "the model was not asked"
    assert asked[0].count("| you wrote in this thread") == 2
    shown = {p["from"]: (p["score"], p["chain"]) for p in mail_rank.important()["picks"]}
    assert shown == {"Al": (8, 2)}, shown
    near = {p["from"]: p["score"] for p in mail_rank.important()["near"]}
    assert near == {"Bo": 6}, near


def test_a_chain_shows_once_and_its_done_button_takes_the_whole_chain(inbox, monkeypatch, engine):
    """Four mails of one conversation filled Important (2026-11-29): one row per chain, the
    best and newest, so other mail gets the places; done on it sets the whole chain aside."""
    monkeypatch.setattr(mail_rank.brief, "chat",
                        lambda token, system, user: "\n".join(f"{n}: 8" for n in range(1, 6)))
    chain = [_imap(60 + i, f"P{i} <p{i}@y.org>", ("Re: " * i) + "Meeting in person",
                   f"Wed, 11 Nov 2026 0{i + 1}:00:00 +0100") for i in range(4)]
    other = _imap(70, "Bo <bo@y.org>", "Invoice 12", "Tue, 10 Nov 2026 07:30:00 +0100")
    engine["accounts"] = [{"connector": "imap", "account": ME, "reached": True,
                           "messages": [*chain, other]}]
    mail_rank.grade("tok", now=NOW)
    shown = mail_rank.important()
    assert [(p["from"], p["chain"]) for p in shown["picks"]] == [("P3", 4), ("Bo", 1)]
    assert len(shown["keys"]) == 2
    done = mail_rank.dismiss(shown["keys"][0], "button", now=NOW)
    assert sorted(m["uid"] for m in done["marks"]) == ["60", "61", "62", "63"]
    assert [p["from"] for p in mail_rank.important()["picks"]] == ["Bo"]
    logged = [json.loads(r)["from"] for r in mail_rank.dismissed_file().read_text().splitlines()]
    assert sorted(logged) == ["P0", "P1", "P2", "P3"]


@pytest.mark.parametrize(("sender", "notes", "penalised"), [
    ("Adopt AI Grand Palais", "- Adopt AI Grand Palais notifications are important.", False),
    ("Adopt AI Grand Palais", "- Newsletters are not important.", True),
    ("Bo", "- Bob writes about boats.", True),  # a short name never matches inside a word
])
def test_a_sender_the_owners_note_names_is_judged_by_the_note_alone(sender, notes, penalised):
    """A daily robot mail the owner wants (2026-11-29, Grand Palais notifications) lost 3 points
    the model could not win back: naming the sender in the note lifts the routine penalty."""
    m = {"from": sender, "subject": "you have pending notifications", "personal": 0}
    assert mail_rank.routine(m, {}, notes) is penalised


def test_a_starred_unread_mail_stays_first_whatever_its_age_or_score(inbox, monkeypatch, engine):
    """The owner stars a mail and leaves it unread to keep it (2026-11-30): it heads Important
    at 10, never ages out, and goes back to its own score once the star is taken off."""
    monkeypatch.setattr(mail_rank.brief, "chat",
                        lambda token, system, user: "\n".join(f"{n}: {s}" for n, s in enumerate((2, 9), 1)))
    kept = _imap(80, "Ka <ka@y.org>", "Lease renewal", "Sat, 01 Aug 2026 09:00:00 +0200")  # 102 days old
    kept["flagged"] = True
    fresh = _imap(81, "Fr <fr@y.org>", "Contract today", "Wed, 11 Nov 2026 07:00:00 +0100")
    engine["accounts"] = [{"connector": "imap", "account": ME, "reached": True, "messages": [kept, fresh]}]
    mail_rank.grade("tok", now=NOW)
    shown = mail_rank.important()["picks"]
    assert [(p["from"], p["score"], p.get("flagged")) for p in shown] == [("Ka", 10, True), ("Fr", 9, False)]
    kept["flagged"] = False
    mail_rank.grade("tok", now=NOW)
    assert [p["from"] for p in mail_rank.important()["picks"]] == ["Fr"]

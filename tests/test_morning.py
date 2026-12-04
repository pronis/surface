import os
import time
from pathlib import Path

from pronis_surface import mork, morning

PREFS = """\
user_pref("mail.accountmanager.accounts", "account2,account1,account3");
user_pref("mail.account.account1.server", "server1");
user_pref("mail.account.account2.server", "server2");
user_pref("mail.account.account3.server", "server3");
user_pref("mail.server.server1.type", "imap");
user_pref("mail.server.server1.name", "work@example.org");
user_pref("mail.server.server1.directory-rel", "[ProfD]ImapMail/imap.work.org");
user_pref("mail.server.server2.type", "imap");
user_pref("mail.server.server2.userName", "me@example.com");
user_pref("mail.server.server2.directory-rel", "[ProfD]../p/ImapMail/imap.me.com");
user_pref("mail.server.server3.type", "none");
user_pref("mail.server.server3.name", "Local Folders");
"""


def mbox(*messages: tuple[str, str, str, str]) -> bytes:
    out = []
    for sender, subject, date, status in messages:
        out.append(
            f"From - Tue Oct  6 08:00:00 2026\nX-Mozilla-Status: {status}\n"
            f"From: {sender}\nSubject: {subject}\nDate: {date}\n\n"
            "body line\n>From the archive, an escaped line\n\n"
        )
    return "".join(out).encode()


BODY = "body line\nFrom the archive, an escaped line"


def make_profile(root: Path, prefs_age_s: float = 0, name: str = "p") -> Path:
    profile = root / name
    (profile / "ImapMail" / "imap.me.com").mkdir(parents=True)
    (profile / "ImapMail" / "imap.work.org").mkdir(parents=True)
    (profile / "prefs.js").write_text(PREFS)
    stamp = time.time() - prefs_age_s
    os.utime(profile / "prefs.js", (stamp, stamp))
    return profile


def test_accounts_in_manager_order_with_newest_message_first(tmp_path):
    profile = make_profile(tmp_path)
    (profile / "ImapMail" / "imap.me.com" / "INBOX").write_bytes(mbox(
        ("Ada <ada@x.org>", "older", "Mon, 05 Oct 2026 21:00:00 +0200", "0001"),
        ("=?utf-8?q?Jos=C3=A9?= <j@x.org>", "=?utf-8?q?caf=C3=A9?=",
         "Tue, 06 Oct 2026 07:30:00 +0200", "0000"),
    ))
    accounts = morning.read_mail(profile)["accounts"]
    assert [a["name"] for a in accounts] == ["me@example.com", "work@example.org"]
    me, work = accounts
    assert me["offline"] is True and me["synced"]
    assert me["messages"] == [
        {"from": "José", "address": "j@x.org", "subject": "café", "date": "2026-10-06T07:30:00+02:00", "read": False,
         "flagged": False, "personal": 2, "urgent": False, "body": BODY},
        {"from": "Ada", "address": "ada@x.org", "subject": "older", "date": "2026-10-05T21:00:00+02:00", "read": True,
         "flagged": False, "personal": 2, "urgent": False, "body": BODY},
    ]
    # A `directory-rel` that climbs past the root falls back to `directory`.
    prefs = profile / "prefs.js"
    prefs.write_text(PREFS.replace("[ProfD]../p/", "[ProfD]../../../../../../../../../p/")
                     + 'user_pref("mail.server.server2.directory", '
                     + f'"{profile}/ImapMail/imap.me.com");\n')
    assert morning.read_mail(profile)["accounts"][0]["messages"] == me["messages"]
    # No offline store: listed, so the panel can say why it is empty.
    assert work == {"name": "work@example.org", "offline": False, "synced": None, "messages": []}


def test_only_the_newest_messages_are_kept_and_the_tail_is_enough(tmp_path, monkeypatch):
    profile = make_profile(tmp_path)
    many = [(f"S{i} <s@x>", f"n{i}", f"Tue, 06 Oct 2026 07:{i:02d}:00 +0000", "0000")
            for i in range(40)]
    (profile / "ImapMail" / "imap.me.com" / "INBOX").write_bytes(mbox(*many))
    # A window smaller than the file: the first message in it is cut and dropped.
    monkeypatch.setattr(morning, "FIRST_WINDOW", 600)
    got = morning.read_mail(profile)["accounts"][0]["messages"]
    assert len(got) == morning.PER_ACCOUNT
    assert [m["subject"] for m in got[:2]] == ["n39", "n38"]


def test_a_broken_message_never_sinks_the_inbox(tmp_path):
    profile = make_profile(tmp_path)
    (profile / "ImapMail" / "imap.me.com" / "INBOX").write_bytes(
        mbox(("", "", "not a date", "zzzz"),
             ("B <b@x>", "fine", "Tue, 06 Oct 2026 07:00:00 +0000", "0001")))
    got = morning.read_mail(profile)["accounts"][0]["messages"]
    assert [m["subject"] for m in got] == ["fine", ""]
    assert got[1] == {"from": "", "address": "", "subject": "", "date": None, "read": False, "flagged": False,
                      "personal": 2, "urgent": False, "body": BODY}


def test_profile_is_the_one_thunderbird_wrote_last(tmp_path, monkeypatch):
    monkeypatch.delenv(morning.PROFILE_ENV, raising=False)
    old = make_profile(tmp_path, prefs_age_s=86400, name="a")
    new = make_profile(tmp_path, name="b")
    assert old != new
    assert morning.find_profile(tmp_path) == new
    monkeypatch.setenv(morning.PROFILE_ENV, str(old))
    assert morning.find_profile(tmp_path) == old
    assert morning.find_profile(tmp_path / "nothing-here") == old


def test_no_thunderbird_reads_as_absent_not_an_error(tmp_path, monkeypatch):
    monkeypatch.delenv(morning.PROFILE_ENV, raising=False)
    monkeypatch.setenv(morning.OWNER_ENV, "Ada")
    monkeypatch.setattr(morning, "THUNDERBIRD", tmp_path / "none")
    monkeypatch.delenv("HAI_TASKS_FILE", raising=False)
    monkeypatch.delenv("HAI_WEATHER_LAT", raising=False)
    domains = morning.calendars.DOMAINS
    assert "gmx.net" in domains, "the population: the provider table is not empty"
    assert morning.read() == {"owner": "Ada",
                              "mail": {"profile": False, "accounts": [],
                                       "calendar_domains": sorted(domains)},
                              "today": {"events": [], "tasks": [], "calendars": []},
                              "weather": None,
                              "prospects": {"pending": [], "accepted": []},
                              "links": []}


def test_an_inbox_renamed_to_a_free_name_is_still_read(tmp_path):
    # Thunderbird names the file INBOX-1 when INBOX was taken; on the owner's
    # box four of six accounts were read as "not offline" because of it.
    profile = make_profile(tmp_path)
    directory = profile / "ImapMail" / "imap.me.com"
    (directory / "INBOX-1").write_bytes(
        mbox(("Ada <ada@x.org>", "renamed", "Tue, 06 Oct 2026 07:30:00 +0200", "0000")))
    (directory / "INBOX-1.msf").write_bytes(b"")
    (directory / "INBOX-1.sbd").mkdir()
    me = morning.read_mail(profile)["accounts"][0]
    assert me["offline"] is True
    assert [m["subject"] for m in me["messages"]] == ["renamed"]


def test_personal_is_read_off_the_headers():
    def score(extra):
        head = f"From: Ana <ana@example.com>\nTo: me@example.com\n{extra}".strip()
        return morning._message(f"From - x\n{head}\n\nbody\n".encode())["personal"]
    assert score("") == 2
    assert score("Cc: a@x, b@x, c@x") == 1
    assert score("List-Id: <team.example.com>") == 0
    assert score("Precedence: bulk") == 0
    assert score("Auto-Submitted: auto-generated") == 0
    assert morning._message(b"From - x\nFrom: CI <no-reply@example.com>\n\nb\n")["personal"] == 0
    # A sending service's trace (2026-11-16): ExampleOrg's registration mails read "direct".
    assert score("Feedback-ID: 1:campaign:esp") == 0
    assert score("Return-Path: <bounces+123-abc=me@em.sendgrid.net>") == 0
    assert score("Message-ID: <0102018f.abc@email.amazonses.com>") == 0
    # A person: their own Return-Path, a webmail Message-ID, an employer that sells mail tools.
    assert score("Return-Path: <ana@example.com>\nMessage-ID: <CAx1@mail.gmail.com>") == 2
    assert score("Return-Path: <ana@stripe.com>\nMessage-ID: <x@stripe.com>") == 2


def test_urgent_is_the_senders_flag_or_a_hasty_subject():
    def urgent(extra, subject="Lunch?"):
        head = f"From: Ana <ana@example.com>\nSubject: {subject}\n{extra}".strip()
        return morning._message(f"From - x\n{head}\n\nbody\n".encode())["urgent"]
    assert urgent("") is False
    assert urgent("Importance: High") is True
    assert urgent("X-Priority: 1 (Highest)") is True
    assert urgent("X-Priority: 3 (Normal)") is False
    assert urgent("", subject="Invoice overdue") is True
    assert urgent("", subject="Rappel : échéance du loyer") is True
    assert urgent("", subject="Urgently yours, a newsletter") is False


# Shaped like a real INBOX.msf: a column dictionary behind the (a=c) meta, an
# atom dictionary, a table of message rows, then transactions that rewrite them.
MSF = r"""// <!-- <mdb:mork:z v="1.4"/> -->
< <(a=c)> // (f=iso-8859-1)
  (80=ns:msg:db:row:scope:msgs:all)(81=subject)(83=message-id)(88=flags)
  (96=ns:msg:db:table:kind:msgs)(97=ns:msg:db:table:kind:thread)>

<(4E6=a1@x.org)(4E7=b2@x.org)(4E8=caf$C3$A9 \) and a long \
subject)(4E9=never-in-mbox@x.org)>
{1:^80 {(k^96:c)(s=9)}
  [1(^83^4E6)(^88=81)(^81^4E8)]
  [2(^83^4E7)(^88=1)]
  [3(^83^4E9)(^88=0)]}
{-1:^80 {(k^97:c)(s=9)32:m } 1 }
[-32:m(^88=1)]

@$${E9{@
[-2:^80(^83^4E7)(^88=80)]
[-3:^80(^83^4E9)]
@$$}E9}@

@$${EA{@
[1:^80(^88=10081)]
@$$}EA}@
"""


def test_flags_follow_the_last_write_of_each_row(tmp_path):
    path = tmp_path / "INBOX.msf"
    path.write_text(MSF, encoding="latin-1")
    found = mork.flags(path)
    # 1 kept its id through a merge; 2 was cut and rewritten unread; 3 was cut to
    # no flags at all; the thread row is not a message.
    assert found == {"a1@x.org": 0x10081, "b2@x.org": 0x80}


def test_read_comes_from_the_summary_not_the_stale_mbox_status(tmp_path):
    profile = make_profile(tmp_path)
    inbox = profile / "ImapMail" / "imap.me.com" / "INBOX"
    # Thunderbird wrote 0001 (read) at download for both; the summary knows better.
    inbox.write_bytes(b"".join(
        f"From - Tue Oct  6 08:00:00 2026\nX-Mozilla-Status: 0001\nMessage-ID: <{mid}>\n"
        f"From: Ada <ada@x.org>\nSubject: {mid}\nDate: Tue, 06 Oct 2026 0{n}:00:00 +0200\n\n"
        "body\n\n".encode() for n, mid in enumerate(["a1@x.org", "b2@x.org", "c3@x.org"], 1)))
    inbox.with_name("INBOX.msf").write_text(MSF, encoding="latin-1")
    messages = morning.read_mail(profile)["accounts"][0]["messages"]
    assert messages, "the inbox read as empty"
    # c3 is not in the summary, so it keeps the mbox's own flag.
    assert {m["subject"]: m["read"] for m in messages} == {
        "a1@x.org": True, "b2@x.org": False, "c3@x.org": True}
    assert all("id" not in m for m in messages)



def test_a_star_comes_from_the_summary_or_the_mbox_status(tmp_path):
    """A starred mail (Thunderbird's "marked" flag, 0x4) is one the owner kept on purpose."""
    profile = make_profile(tmp_path)
    inbox = profile / "ImapMail" / "imap.me.com" / "INBOX"
    inbox.write_bytes(b"".join(
        f"From - Tue Oct  6 08:00:00 2026\nX-Mozilla-Status: {status}\nMessage-ID: <{mid}>\n"
        f"From: Ada <ada@x.org>\nSubject: {mid}\nDate: Tue, 06 Oct 2026 0{n}:00:00 +0200\n\n"
        "body\n\n".encode() for n, (mid, status) in enumerate(
            [("a1@x.org", "0001"), ("b2@x.org", "0005"), ("c3@x.org", "0004")], 1)))
    # The summary's last write stars a1 and unstars b2; c3 is not in it.
    inbox.with_name("INBOX.msf").write_text(MSF.replace("(^88=10081)", "(^88=10085)"), encoding="latin-1")
    messages = morning.read_mail(profile)["accounts"][0]["messages"]
    assert messages, "the inbox read as empty"
    assert {m["subject"]: m["flagged"] for m in messages} == {
        "a1@x.org": True, "b2@x.org": False, "c3@x.org": True}


def test_an_engine_star_reaches_the_page():
    account = morning.engine_account({"account": "me@x.org", "reached": True, "messages": [
        {"headers": {"from": "Ada <ada@x.org>", "subject": "keep", "date": "Fri, 09 Oct 2026 07:00:00 +0200"},
         "flagged": True},
        {"headers": {"from": "Bo <bo@x.org>", "subject": "plain", "date": "Fri, 09 Oct 2026 07:00:00 +0200"}},
    ]}, None)
    assert [m["flagged"] for m in account["messages"]] == [True, False]

ENGINE = {
    "fetched": "2026-10-09T06:00:00+00:00",
    "accounts": [
        {"connector": "imap", "account": "me@example.com", "reached": True, "messages": [
            {"id": "imap:<1@x>", "headers": {
                "from": "Ada <ada@x.org>", "to": "me@example.com",
                "subject": "deadline today", "date": "Fri, 09 Oct 2026 07:00:00 +0200"}},
            {"id": "imap:<2@x>", "read": True, "headers": {
                "from": "news@x.org", "to": "me@example.com", "subject": "weekly",
                "list-id": "<weekly.x.org>",
                # A folded value cannot add a header of its own.
                "date": "Fri, 09 Oct 2026 06:00:00 +0200\nimportance: high"}},
        ]},
        {"connector": "imap", "account": "old@example.net", "reached": False, "messages": []},
    ],
}


def test_engine_accounts_come_first_and_replace_the_same_thunderbird_address():
    thunderbird = {"profile": True, "accounts": [
        {"name": "me@example.com", "offline": True, "synced": "x", "messages": []},
        {"name": "work@example.org", "offline": False, "synced": None, "messages": []},
    ]}
    mail = morning.with_engine(thunderbird, ENGINE)
    assert [(a["name"], a.get("source")) for a in mail["accounts"]] == [
        ("me@example.com", "engine"), ("old@example.net", "engine"), ("work@example.org", None)]
    me, old = mail["accounts"][:2]
    assert (me["offline"], me["synced"]) == (True, ENGINE["fetched"])
    assert (old["offline"], old["synced"]) == (False, None)
    letter, listing = me["messages"]
    assert (letter["from"], letter["personal"], letter["urgent"]) == ("Ada", 2, True)
    assert letter["date"] == "2026-10-09T07:00:00+02:00"
    assert (listing["personal"], listing["urgent"]) == (0, False)
    assert (letter["read"], listing["read"]) == (False, True)


def test_an_engine_error_keeps_thunderbird_and_says_so():
    thunderbird = {"profile": True, "accounts": [
        {"name": "work@example.org", "offline": True, "synced": "x", "messages": []}]}
    mail = morning.with_engine(thunderbird, {"error": "engine answered 403: nope"})
    assert [a["name"] for a in mail["accounts"]] == ["work@example.org"]
    assert mail["engine_error"] == "engine answered 403: nope"


def test_a_message_carries_its_body_as_text():
    plain = morning._message(b"From - x\nFrom: Ada <a@x.org>\nSubject: s\n\n"
                             b"Dear owner,\n>From the archive\n")
    assert plain["body"] == "Dear owner,\nFrom the archive"
    html = morning._message(
        b"From - x\nFrom: a@x.org\nContent-Type: text/html; charset=utf-8\n\n"
        b"<html><head><style>p{}</style></head><body><p>Hello &amp; welcome</p>"
        b"<script>alert(1)</script><div>second<br>third</div></body></html>")
    assert html["body"] == "Hello & welcome\n\nsecond\nthird"
    multi = morning._message(
        b"From - x\nFrom: a@x.org\nMIME-Version: 1.0\n"
        b'Content-Type: multipart/alternative; boundary="b"\n\n'
        b"--b\nContent-Type: text/plain\n\nthe plain one\n"
        b"--b\nContent-Type: text/html\n\n<p>the html one</p>\n--b--\n")
    assert multi["body"] == "the plain one"


def test_a_sender_name_outside_ascii_reads_as_text_on_both_paths():
    # The parser keeps a name's 8-bit bytes as lone surrogates, which no request can encode.
    thunderbird = morning._message("From - x\nFrom: Anna Groß <a@x.org>\n\nb\n".encode())
    engine = morning.engine_account({"connector": "imap", "account": "me@example.com",
                                     "reached": True, "messages": [
        {"headers": {"from": "Anna Groß <a@x.org>"}, "body": ""}]}, None)
    assert thunderbird["from"] == engine["messages"][0]["from"] == "Anna Groß"


def test_an_engine_body_is_kept_and_its_html_reduced(monkeypatch):
    engine = {"accounts": [{"connector": "imap", "account": "me@example.com", "reached": True,
                            "messages": [
        {"headers": {"from": "a@x.org"}, "body": "<div>hi</div><p>there</p>",
         "uid": "41", "uidvalidity": "7"},
        {"headers": {"from": "b@x.org"}, "body": "a < b, plain"},
        {"headers": {"from": "c@x.org"}, "body": "x" * 30}]}]}
    monkeypatch.setattr(morning, "BODY_CHARS", 20)
    messages = morning.with_engine({"profile": False, "accounts": []}, engine)[
        "accounts"][0]["messages"]
    assert [m["body"] for m in messages] == ["hi\n\nthere", "a < b, plain", "x" * 20]
    # Only a message the engine named by UID can be marked read.
    assert [m.get("mark") for m in messages] == [
        {"connector": "imap", "account": "me@example.com", "uid": "41", "uidvalidity": "7"},
        None, None]


def test_one_failing_section_leaves_the_others(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("calendar exploded")

    monkeypatch.setattr(morning.agenda, "read", boom)
    monkeypatch.setattr(morning.weather, "read", boom)
    monkeypatch.setattr(morning.prospects, "links", boom)
    got = morning.read({"accounts": []})
    assert got["today"]["events"] == [] and "calendar exploded" in got["today"]["error"]
    assert got["weather"] is None and got["links"] == []
    assert got["mail"]["accounts"] == [] and got["prospects"]["pending"] == []
    assert "error" not in got["prospects"] and "error" not in got["mail"]


def _engine_with(*uids, read=(), account="me@example.com", reached=True):
    return {"accounts": [{"account": account, "connector": "imap", "reached": reached, "messages": [
        {"uid": str(u), "uidvalidity": "7", "read": u in read,
         "headers": {"from": f"Ana <ana{u}@example.org>", "subject": f"note {u}"}}
        for u in uids]}]}


def test_arrived_names_each_new_unread_message_once():
    known = {}
    # An account's first read only learns the inbox: a mailbox just connected is not news.
    assert morning.arrived(_engine_with(1, 2), known) == []
    got = morning.arrived(_engine_with(1, 2, 3, 4, read={4}), known)
    assert [(m["account"], m["subject"]) for m in got] == [("me@example.com", "note 3")]
    assert got[0]["from"]
    assert morning.arrived(_engine_with(1, 2, 3, 4), known) == []
    # An unreached account lists nothing; its mail coming back is not new.
    assert morning.arrived(_engine_with(reached=False), known) == []
    assert morning.arrived(_engine_with(1, 2, 3, 4), known) == []
    # Only what the last read held is kept.
    assert known == {"me@example.com": {("7", "1"), ("7", "2"), ("7", "3"), ("7", "4")}}
    assert morning.arrived(_engine_with(9, account="new@example.org"), known) == []
    assert morning.arrived({"error": "engine down"}, known) == []

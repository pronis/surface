"""The owner's mail as plain text for the engine's `mail` tool (the composition's `background/plugin.py`).

The engine runs on another venv, so its tool runs `scripts/mail.py` here and repeats what it
prints, as `today` does. The mail is the Morning page's own, merged by `morning.with_engine`:
the IMAP accounts connected to the engine, which the tool reads in-process and hands over on
stdin (`--engine`), then Thunderbird's offline store for every other address (D.77, D.126).

A list shows the newest messages across the accounts kept offline, each with a short ref; the
tool opens one by that ref. Everything a sender wrote is strangers' text: the engine marks the
whole result external, and here a subject is cut to one line and a body to `BODY_CHARS`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime

from . import morning

#: Messages read per account for a list; a search or an open reaches further back. Headers
#: only, but the read flags (`mork`) and headers of 6 accounts still took seconds under load.
LIST_SCAN = 30
FIND_SCAN = 100
#: Lines in one list: what a small model can take in one tool answer.
MAX_LINES = 15
MAX_SUBJECT = 120
#: A body is cut here: one message, not a thread's quoted history.
BODY_CHARS = 4000


def ref(message: dict, account: int) -> str:
    """Six characters naming one message, stable while it stays in the inbox: its account's
    place (`_accounts`), so an open parses only that inbox's bodies, then a hash."""
    key = message.get("id") or f"{message.get('from')}|{message.get('date')}|{message.get('subject')}"
    return f"{account % 10}{hashlib.sha1(key.encode('utf-8', 'replace')).hexdigest()[:5]}"


def _one_line(text: object, cap: int = MAX_SUBJECT) -> str:
    one = " ".join(str(text or "").split())
    return one if len(one) <= cap else one[: cap - 1] + "…"


def _when(iso: str | None) -> str:
    if not iso:
        return "no date"
    return datetime.fromisoformat(iso).astimezone().strftime("%a %d %b %H:%M")


def _ago(iso: str | None, now: datetime) -> str:
    if not iso:
        return "never"
    minutes = int((now - datetime.fromisoformat(iso)).total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 0)} minutes ago"
    return f"{minutes // 60} hours ago" if minutes < 48 * 60 else f"{minutes // 1440} days ago"


def _accounts(scan: int, bodies: bool = False, only: int | None = None,
              engine: dict | None = None) -> list[dict] | None:
    """The engine's accounts, then Thunderbird's for every other address, each with its
    `place`: the engine's first, Thunderbird's after them by their place in its own list, so
    `only` reads one Thunderbird inbox. None when neither source holds an account."""
    linked = morning.with_engine({"accounts": []}, engine or {})["accounts"]
    accounts = [{**a, "place": i} for i, a in enumerate(linked) if only in (None, i)]
    local = None if only is None else only - len(linked)
    profile = morning.find_profile(morning.THUNDERBIRD.expanduser())
    mail = {"profile": False, "accounts": []}
    if profile is not None:
        mail = morning.read_mail(profile, scan, ids=True, bodies=bodies, only=local)
    taken = {a["name"].lower() for a in linked}
    accounts += [{**a, "place": len(linked) + (i if local is None else local)}
                 for i, a in enumerate(mail["accounts"]) if a["name"].lower() not in taken]
    return accounts if linked or mail["profile"] else None


def _messages(accounts: list[dict], account: str) -> list[tuple[dict, dict]]:
    want = account.strip().lower()
    pairs = [(a, m) for a in accounts if a["offline"] and want in a["name"].lower()
             for m in a["messages"]]
    # By instant: ISO strings in different zones do not sort as text.
    pairs.sort(key=lambda p: datetime.fromisoformat(p[1]["date"]).timestamp() if p[1]["date"] else 0,
               reverse=True)
    return pairs


NO_MAIL = ("No mail account is connected to the engine and no Thunderbird profile is on this"
           " box, so no mail can be read.")


def render(account: str = "", unread: bool = False, find: str = "",
           now: datetime | None = None, engine: dict | None = None) -> str:
    accounts = _accounts(FIND_SCAN if find else LIST_SCAN, engine=engine)
    if accounts is None:
        return NO_MAIL
    now = now or datetime.now(UTC)
    words = find.casefold().split()
    pairs = [(a, m) for a, m in _messages(accounts, account)
             if not (unread and m["read"])
             and all(w in f"{m['from']} {m.get('address', '')} {m['subject']}".casefold() for w in words)]
    shown = pairs[:MAX_LINES]
    lines = []
    offline = [a for a in accounts if a["offline"]]
    if not offline:
        return "No account could be read. " + _not_read(accounts)
    local = [a["synced"] for a in offline if a.get("source") != "engine"]
    what = ("unread message" if unread else "message") + ("" if len(pairs) == 1 else "s")
    if find:
        what += f" matching '{find}'"
    head = (f"{len(shown)} of {len(pairs)} {what} found" if len(pairs) > len(shown)
            else f"{len(pairs)} {what} found")
    fresh = "read live from the mail server"
    if local:
        fresh = (f"as Thunderbird last synced ({_ago(max(local), now)})" if len(local) == len(offline)
                 else f"connected accounts {fresh}, the others as Thunderbird last synced"
                      f" ({_ago(max(local), now)})")
    lines.append(f"{head}, newest first, {fresh}. Open one with `open` set to its ref.")
    for a, m in shown:
        state = "" if m["read"] else ", unread"
        # Labelled: unlabelled, the 4B model read the account as the sender (live, 2026-11-12).
        lines.append(f"[{ref(m, a['place'])}] {_when(m['date'])}{state}, from {_one_line(m['from'], 60)}"
                     f" to {a['name']}: {_one_line(m['subject']) or '(no subject)'}")
    if any(not a["offline"] for a in accounts):
        lines.append(_not_read(accounts))
    return "\n".join(lines)


def _not_read(accounts: list[dict]) -> str:
    why = [("its mail server refused the login or did not answer", "engine"),
           ("not kept offline in Thunderbird", None)]
    return " ".join(f"Not read ({reason}): {', '.join(names)}." for reason, source in why
                    if (names := [a["name"] for a in accounts
                                  if not a["offline"] and a.get("source") == source]))


def open_message(wanted: str, engine: dict | None = None) -> str:
    wanted = wanted.strip().strip("[]").lower()
    place = int(wanted[0]) if wanted[:1].isdigit() else -1
    accounts = _accounts(FIND_SCAN, bodies=True, only=place, engine=engine)
    if accounts is None:
        return NO_MAIL
    for a, m in _messages(accounts, ""):
        if ref(m, a["place"]) == wanted:
            body = str(m.get("body") or "").strip()
            if len(body) > BODY_CHARS:
                body = body[:BODY_CHARS] + "\n(cut here)"
            return "\n".join([
                f"From: {_one_line(m['from'], 80)} <{m.get('address', '')}>",
                f"To account: {a['name']}",
                f"Date: {_when(m['date'])}",
                f"Subject: {_one_line(m['subject']) or '(no subject)'}",
                "",
                body or "(no text in this message)",
            ])
    return (f"No message with ref '{wanted}' among the newest {FIND_SCAN} of each account; "
            "list the mail again for current refs.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The owner's mail as text.")
    parser.add_argument("--account", default="")
    parser.add_argument("--unread", action="store_true")
    parser.add_argument("--find", default="")
    parser.add_argument("--open", default="")
    parser.add_argument("--engine", action="store_true",
                        help="read the engine's connected accounts as JSON from stdin")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    engine = json.load(sys.stdin) if args.engine else None
    print(open_message(args.open, engine) if args.open
          else render(args.account, args.unread, args.find, engine=engine))
    return 0

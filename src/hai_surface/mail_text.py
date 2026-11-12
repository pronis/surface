"""The owner's mail as plain text for the engine's `mail` tool (hai-os `background/plugin.py`).

The engine runs on another venv, so its tool runs `scripts/mail.py` here and repeats what it
prints, as `today` does. The mail is the Morning page's own: Thunderbird's offline store,
read by `morning.read_mail` (no credential, read only, as fresh as Thunderbird's last sync).

A list shows the newest messages across the accounts kept offline, each with a short ref; the
tool opens one by that ref. Everything a sender wrote is strangers' text: the engine marks the
whole result external, and here a subject is cut to one line and a body to `BODY_CHARS`.
"""

from __future__ import annotations

import argparse
import hashlib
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
    place in Thunderbird's list, so an open parses only that inbox's bodies, then a hash."""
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


def _accounts(scan: int, bodies: bool = False, only: int | None = None) -> list[dict] | None:
    profile = morning.find_profile(morning.THUNDERBIRD.expanduser())
    if profile is None:
        return None
    mail = morning.read_mail(profile, scan, ids=True, bodies=bodies, only=only)
    if not mail["profile"]:
        return None
    return [{**a, "place": (only if only is not None else i)} for i, a in enumerate(mail["accounts"])]


def _messages(accounts: list[dict], account: str) -> list[tuple[dict, dict]]:
    want = account.strip().lower()
    pairs = [(a, m) for a in accounts if a["offline"] and want in a["name"].lower()
             for m in a["messages"]]
    # By instant: ISO strings in different zones do not sort as text.
    pairs.sort(key=lambda p: datetime.fromisoformat(p[1]["date"]).timestamp() if p[1]["date"] else 0,
               reverse=True)
    return pairs


def render(account: str = "", unread: bool = False, find: str = "",
           now: datetime | None = None) -> str:
    accounts = _accounts(FIND_SCAN if find else LIST_SCAN)
    if accounts is None:
        return "No Thunderbird profile on this box, so no mail can be read."
    now = now or datetime.now(UTC)
    words = find.casefold().split()
    pairs = [(a, m) for a, m in _messages(accounts, account)
             if not (unread and m["read"])
             and all(w in f"{m['from']} {m.get('address', '')} {m['subject']}".casefold() for w in words)]
    shown = pairs[:MAX_LINES]
    lines = []
    offline = [a for a in accounts if a["offline"]]
    if not offline:
        return "No account is kept offline in Thunderbird, so no mail can be read."
    synced = max(a["synced"] for a in offline)
    what = ("unread message" if unread else "message") + ("" if len(pairs) == 1 else "s")
    if find:
        what += f" matching '{find}'"
    head = (f"{len(shown)} of {len(pairs)} {what} found" if len(pairs) > len(shown)
            else f"{len(pairs)} {what} found")
    lines.append(f"{head}, newest first, as Thunderbird last synced ({_ago(synced, now)}). "
                 "Open one with `open` set to its ref.")
    for a, m in shown:
        state = "" if m["read"] else ", unread"
        # Labelled: unlabelled, the 4B model read the account as the sender (live, 2026-11-12).
        lines.append(f"[{ref(m, a['place'])}] {_when(m['date'])}{state}, from {_one_line(m['from'], 60)}"
                     f" to {a['name']}: {_one_line(m['subject']) or '(no subject)'}")
    skipped = [a["name"] for a in accounts if not a["offline"]]
    if skipped:
        lines.append(f"Not read (not kept offline in Thunderbird): {', '.join(skipped)}.")
    return "\n".join(lines)


def open_message(wanted: str) -> str:
    wanted = wanted.strip().strip("[]").lower()
    place = int(wanted[0]) if wanted[:1].isdigit() else -1
    accounts = _accounts(FIND_SCAN, bodies=True, only=place)
    if accounts is None:
        return "No Thunderbird profile on this box, so no mail can be read."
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
    parser = argparse.ArgumentParser(description="The owner's mail as text, from Thunderbird's cache.")
    parser.add_argument("--account", default="")
    parser.add_argument("--unread", action="store_true")
    parser.add_argument("--find", default="")
    parser.add_argument("--open", default="")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    print(open_message(args.open) if args.open else render(args.account, args.unread, args.find))
    return 0

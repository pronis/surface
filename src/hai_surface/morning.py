"""The Morning page's one feed: who to greet, and what arrived in the mail.

Mail is read off Thunderbird's own offline store rather than over IMAP: the
cache is already on disk, read-only here, and costs no credential — the
accounts' passwords stay in Thunderbird's key store, which nothing in HAI OS
opens. The price is freshness and reach: the panel knows what Thunderbird
last synced, and only for the accounts kept offline there ("Synchronization
& Storage" in Thunderbird's account settings). Both are shown, never hidden:
each account carries `offline` and `synced`.

The store is mbox (`berkeleystore`): one inbox file per account, messages
appended as they arrive, so the newest are at the end and only the tail is
read. Read flags come from `X-Mozilla-Status`, which Thunderbird writes when
it downloads a message and does not always rewrite later — `read` is a hint
for dimming a line, never a count the page may present as "unread".

Everything here is untrusted text from strangers: the page renders it with
`textContent`, and the gateway answers it only to the cockpit's own socket,
since every coding agent's child holds the surface token and could otherwise
read the owner's inbox.
"""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime
from email.parser import BytesHeaderParser
from email.policy import default as policy
from email.utils import parsedate_to_datetime
from pathlib import Path

from hai_surface import agenda, weather

#: Who the greeting names. Unset, it greets nobody by name.
OWNER_ENV = "HAI_OWNER_NAME"
#: One Thunderbird profile directory, when the newest-prefs guess is wrong.
PROFILE_ENV = "HAI_THUNDERBIRD_PROFILE"
THUNDERBIRD = Path("~/.thunderbird")
#: Lines per account: a morning glance, not a mail client.
PER_ACCOUNT = 12
#: The tail read first; doubled until it holds PER_ACCOUNT messages. A large
#: attachment can make one message tens of MB, so the reach is capped.
FIRST_WINDOW = 2 * 1024 * 1024
MAX_WINDOW = 64 * 1024 * 1024
#: Header bytes kept per message: the parser never sees a body.
HEADER_CAP = 16 * 1024

PREF = re.compile(r'^user_pref\("([^"]+)",\s*"((?:[^"\\]|\\.)*)"\);', re.M)
BOUNDARY = re.compile(rb"^From ", re.M)
STATUS = re.compile(rb"^X-Mozilla-Status:\s*([0-9a-fA-F]{4})", re.M)
READ_FLAG = 0x0001
EXPUNGED_FLAG = 0x0008


def read() -> dict:
    owner = os.environ.get(OWNER_ENV, "").strip() or None
    profile = find_profile(THUNDERBIRD.expanduser())
    mail = read_mail(profile) if profile else {"profile": False, "accounts": []}
    return {"owner": owner, "mail": mail, "today": agenda.read(profile),
            "weather": weather.read()}


def find_profile(root: Path) -> Path | None:
    """The configured profile, else the one whose prefs Thunderbird wrote last.

    `profiles.ini`'s `Default=1` and `installs.ini` disagree once a second
    install (an ESR, a Flatpak) has opened its own profile, and either can
    name one that has not run in months; the prefs file is rewritten on every
    exit, so its age tells which one is in use.
    """
    configured = os.environ.get(PROFILE_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    prefs = [p for p in root.glob("*/prefs.js") if p.is_file()] if root.is_dir() else []
    return max(prefs, key=lambda p: p.stat().st_mtime).parent if prefs else None


def read_mail(profile: Path) -> dict:
    prefs_file = profile / "prefs.js"
    if not prefs_file.is_file():
        return {"profile": False, "accounts": []}
    prefs = dict(PREF.findall(prefs_file.read_text(encoding="utf-8", errors="replace")))
    return {"profile": True, "accounts": [_account(profile, prefs, server)
                                          for server in _imap_servers(prefs)]}


def _imap_servers(prefs: dict[str, str]) -> list[str]:
    """IMAP servers in the account manager's order, which is Thunderbird's own folder pane."""
    order = [prefs.get(f"mail.account.{a.strip()}.server")
             for a in prefs.get("mail.accountmanager.accounts", "").split(",")]
    return [s for s in order if s and prefs.get(f"mail.server.{s}.type") == "imap"]


def _account(profile: Path, prefs: dict[str, str], server: str) -> dict:
    key = f"mail.server.{server}"
    name = prefs.get(f"{key}.name") or prefs.get(f"{key}.userName") or server
    # The absolute path first: a profile moved between homes keeps a
    # `directory-rel` that climbs past the filesystem root, and Thunderbird
    # itself falls back to `directory` then.
    candidates = [Path(d) for d in [prefs.get(f"{key}.directory")] if d]
    rel = prefs.get(f"{key}.directory-rel", "")
    if rel.startswith("[ProfD]"):
        candidates.append(profile / rel.removeprefix("[ProfD]"))
    inbox = next((i for c in candidates if (i := _inbox(c))), None)
    if inbox is None:
        return {"name": name, "offline": False, "synced": None, "messages": []}
    # The mbox changes only when mail arrives; its .msf summary is rewritten on
    # every check, so the newer of the two is when Thunderbird last looked.
    summary = inbox.with_name(inbox.name + ".msf")
    seen = max(f.stat().st_mtime for f in (inbox, summary) if f.is_file())
    synced = datetime.fromtimestamp(seen, UTC).isoformat()
    return {"name": name, "offline": True, "synced": synced, "messages": newest(inbox)}


def _inbox(directory: Path) -> Path | None:
    """The account's inbox file: `INBOX`, or `INBOX-1`, `INBOX-2`… when
    Thunderbird had to pick a free name. Several on disk: the one written last."""
    if not directory.is_dir():
        return None
    found = [f for f in directory.iterdir()
             if f.is_file() and re.fullmatch(r"INBOX(-\d+)?", f.name)]
    return max(found, key=lambda f: f.stat().st_mtime, default=None)


def newest(inbox: Path, limit: int = PER_ACCOUNT) -> list[dict]:
    size = inbox.stat().st_size
    window = FIRST_WINDOW
    with inbox.open("rb") as f:
        while True:
            start = max(0, size - window)
            f.seek(start)
            data = f.read(size - start)
            starts = [m.start() for m in BOUNDARY.finditer(data)]
            # A window that opens mid-file opens mid-message: the text before
            # the first boundary is the tail of one that began further back.
            if start == 0 and (not starts or starts[0] != 0):
                starts.insert(0, 0)
            if len(starts) >= limit or start == 0 or window >= MAX_WINDOW:
                break
            window *= 4
    chunks = [data[a:b] for a, b in zip(starts, [*starts[1:], len(data)], strict=True)]
    found = [m for m in (_message(c) for c in chunks[-limit * 2:]) if m]
    # Arrival order in the file, then by the sender's own clock where it parses.
    found.reverse()
    found.sort(key=lambda m: m["date"].timestamp() if m["date"] else 0, reverse=True)
    return [{**m, "date": m["date"].isoformat() if m["date"] else None} for m in found[:limit]]


def _message(chunk: bytes) -> dict | None:
    head = chunk.split(b"\n\n", 1)[0][:HEADER_CAP]
    status = STATUS.search(head)
    flags = int(status.group(1), 16) if status else 0
    if flags & EXPUNGED_FLAG:
        return None
    # The mbox "From " separator line is not a header.
    headers = BytesHeaderParser(policy=policy).parsebytes(head.split(b"\n", 1)[-1])
    return {
        "from": _sender(headers),
        "subject": _text(headers, "subject"),
        "date": _date(headers),
        "read": bool(flags & READ_FLAG),
    }


def _text(headers, name: str) -> str:
    try:
        return " ".join(str(headers.get(name, "")).split())
    except (ValueError, TypeError, IndexError):
        return ""


def _sender(headers) -> str:
    try:
        addresses = headers["from"].addresses if headers["from"] else ()
    except (ValueError, TypeError, IndexError, AttributeError):
        return _text(headers, "from")
    if not addresses:
        return _text(headers, "from")
    return addresses[0].display_name or addresses[0].addr_spec


def _date(headers) -> datetime | None:
    try:
        when = parsedate_to_datetime(str(headers.get("date", "")))
    except (ValueError, TypeError, IndexError):
        return None
    # A date with no zone is the sender's local time, taken as UTC so it can
    # still be ordered against the others.
    return when.replace(tzinfo=when.tzinfo or UTC)

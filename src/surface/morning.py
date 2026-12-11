"""The Morning page's one feed: who to greet, and what arrived in the mail.

Mail is read off Thunderbird's own offline store rather than over IMAP: the
cache is already on disk, read-only here, and costs no credential — the
accounts' passwords stay in Thunderbird's key store, which nothing in the composition
opens. The price is freshness and reach: the panel knows what Thunderbird
last synced, and only for the accounts kept offline there ("Synchronization
& Storage" in Thunderbird's account settings). Both are shown, never hidden:
each account carries `offline` and `synced`.

The store is mbox (`berkeleystore`): one inbox file per account, messages
appended as they arrive, so the newest are at the end and only the tail is
read. Read flags come from the folder's `.msf` summary (`mork.py`), which
Thunderbird rewrites when a message is opened; `X-Mozilla-Status` in the mbox
is written at download and left stale, so it only stands in for a message the
summary does not hold. `read` dims a line; the summary can still lag a read
made on another device until Thunderbird next syncs.

Each message also carries `body`, its plain text (an HTML-only one reduced to
its text), cut at BODY_CHARS: the panel opens it in the reader on a click. An
engine message carries `mark` too, what `mail.seen` sends back to mark it read
on its server; Thunderbird's cache has none, since nothing here may write it.

Everything here is untrusted text from strangers: the page renders it with
`textContent`, and the gateway answers it only to the cockpit's own socket,
since every coding agent's child holds the surface token and could otherwise
read the owner's inbox.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime
from email.parser import BytesHeaderParser, BytesParser
from email.policy import default as policy
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

from surface import agenda, calendars, mork, prospects, suggestions, weather
from surface.pronis_env import env as read_env

log = logging.getLogger(__name__)

#: Who the greeting names. Unset, it greets nobody by name.
OWNER_ENV = "PRONIS_OWNER_NAME"
#: One Thunderbird profile directory, when the newest-prefs guess is wrong.
PROFILE_ENV = "PRONIS_THUNDERBIRD_PROFILE"
THUNDERBIRD = Path("~/.thunderbird")
#: Lines per account: a morning glance, not a mail client.
PER_ACCOUNT = 12
#: The tail read first; doubled until it holds PER_ACCOUNT messages. A large
#: attachment can make one message tens of MB, so the reach is capped.
FIRST_WINDOW = 2 * 1024 * 1024
MAX_WINDOW = 64 * 1024 * 1024
#: Header bytes kept per message.
HEADER_CAP = 16 * 1024
#: Bytes of a message parsed for its body: the text part comes before the
#: attachments, which are never decoded.
BODY_BYTES = 512 * 1024
#: Body characters kept per message, the engine's own cut (`mail_router.BODY_CHARS`).
BODY_CHARS = 20000

PREF = re.compile(r'^user_pref\("([^"]+)",\s*"((?:[^"\\]|\\.)*)"\);', re.M)
STATUS = re.compile(rb"^X-Mozilla-Status:\s*([0-9a-fA-F]{4})", re.M)
READ_FLAG = 0x0001
#: Thunderbird's star ("marked"): the owner keeping a mail on purpose.
MARKED_FLAG = 0x0004
EXPUNGED_FLAG = 0x0008
#: Headers only a list, a campaign or a robot sets.
BULK_HEADERS = ("list-id", "list-unsubscribe", "list-post")
ROBOT = re.compile(r"\b(?:no-?reply|do-?not-?reply|notifications?|mailer-daemon|bounces?)\b",
                   re.I)
#: A sending service's trace: its `Return-Path` bounce address or its `Message-ID` domain. With
#: `Feedback-ID` (set by bulk senders for Gmail's feedback loop) it marked 55 of the 192 messages
#: the headers above left "direct" in the owner's inboxes, every one a platform, none a person
#: (2026-11-16). Only the services' own sending domains: a person at Stripe writes from stripe.com.
SENDING_SERVICE = re.compile(
    r"[@.](?:amazonses\.com|sendgrid\.net|mailgun\.(?:org|net|info)|mandrillapp\.com|mcsv\.net"
    r"|rsgsv\.net|mcdlv\.net|sparkpostmail\.com|mtasv\.net|mailjet\.com|sendinblue\.com|brevo\.com"
    r"|exacttarget\.com|hubspotemail\.net|hs-?mail\.com|mktomail\.com|klaviyomail\.com"
    r"|customeriomail\.com|intercom-mail\.com)\b|[<\s]bounces?[-+.@]", re.I)
#: Words in a subject that ask for an answer soon; English and French, the owner's.
URGENT_WORDS = re.compile(
    r"\b(?:urgent|asap|deadline|overdue|final notice|action required|security alert|"
    r"due today|expires? today|immediately|rappel|échéance|dernier avis|aujourd'hui)\b", re.I)
#: More recipients than this in To and Cc reads as a group thread, not a letter to you.
GROUP_SIZE = 3


#: The engine's last `/v1/mail/recent` answer, kept for a reader (the brief) that
#: asks without fetching it again.
_ENGINE: dict | None = None


def read(engine: dict | None = None, past: date | None = None) -> dict:
    """`engine` is the engine's `/v1/mail/recent` answer (`sources.engine_mail`),
    or `{"error": ...}`; absent, the last one given is used. `past` is an earlier
    day: its calendar and accepted events only. Mail, the weather and the
    suggestions have no history, so they are left empty rather than read as of now."""
    global _ENGINE
    if engine is not None:
        _ENGINE = engine
    owner = read_env(OWNER_ENV, "").strip() or None
    profile = find_profile(THUNDERBIRD.expanduser())
    no_mail = {"profile": False, "accounts": []}
    mail = no_mail if past or not profile else _section("mail", lambda: read_mail(profile), no_mail)

    def agenda_today() -> dict:
        today = agenda.read(profile, past)
        # An accepted suggestion is on the day's agenda like a calendar event.
        today["events"] = sorted([*today["events"], *suggestions.events_on(past or date.today())],
                                 key=lambda e: (not e["all_day"], e["start"] or ""))
        return today

    today = _section("agenda", agenda_today, {"events": [], "tasks": [], "calendars": []})
    links = _section("links", prospects.links, [])
    if past:
        return {"date": past.isoformat(), "owner": owner, "mail": mail, "today": today,
                "weather": None, "prospects": {"pending": [], "accepted": []}, "links": links}

    return {"owner": owner, "mail": {**with_engine(mail, _ENGINE or {}),
                     # The page offers a mailbox's calendar for these domains (calendars.DOMAINS).
                     "calendar_domains": sorted(calendars.DOMAINS)},
            "today": today, "weather": _section("weather", weather.read, None),
            "prospects": _section("prospects", lambda: suggestions.section(profile),
                                  {"pending": [], "accepted": []}),
            "links": links}


def _section(name: str, fetch, empty):
    """One source's answer, or `empty` carrying `error` when it fails: a broken calendar
    or vault note leaves the other sections drawn. (A bare `None` or list cannot carry
    the error: it is logged only.)"""
    try:
        return fetch()
    except Exception as exc:  # noqa: BLE001 - any source may fail; the rest must still draw
        log.warning("morning: %s section failed: %s: %s", name, exc.__class__.__name__, exc)
        if isinstance(empty, dict):
            return {**empty, "error": f"{exc.__class__.__name__}: {exc}"}
        return empty


def with_engine(mail: dict, engine: dict) -> dict:
    """The engine's accounts first, then Thunderbird's for every other address.

    The engine's are the ones connected through it (`/v1/connectors/imap/connect`,
    from its own Data Sources page or this cockpit's mail panel) and read live
    over IMAP; Thunderbird's cache stays the fallback for the rest.
    """
    linked = [engine_account(a, engine.get("fetched"))
              for a in engine.get("accounts") or [] if isinstance(a, dict)]
    # shortcut: a Thunderbird account is matched by its display name, which is
    # its address unless renamed there; a renamed one shows twice.
    taken = {a["name"].lower() for a in linked}
    return {**mail,
            "accounts": [*linked, *(a for a in mail["accounts"] if a["name"].lower() not in taken)],
            **({"engine_error": str(engine["error"])} if engine.get("error") else {})}


def engine_account(entry: dict, fetched: str | None) -> dict:
    reached = bool(entry.get("reached"))
    account = str(entry.get("account", ""))
    messages = [{**_engine_message(m["headers"]), "read": m.get("read") is True,
                 "flagged": m.get("flagged") is True,
                 "body": _readable(str(m.get("body") or "")),
                 **({"mark": {"connector": str(entry.get("connector", "")), "account": account,
                              "uid": m["uid"], "uidvalidity": m["uidvalidity"]}}
                    if str(m.get("uid", "")).isdigit() and str(m.get("uidvalidity", "")).isdigit()
                    else {})}
                for m in entry.get("messages") or []
                if isinstance(m, dict) and isinstance(m.get("headers"), dict)]
    return {"name": account, "source": "engine", "offline": reached,
            "synced": fetched if reached else None, "messages": messages}


def arrived(engine: dict, known: dict[str, set[tuple]]) -> list[dict]:
    """The unread messages in the engine's answer that the last read of their
    account did not hold, as `{account, from, subject}`, for an Activity row each
    (`mailwatch`). `known` is what each account held last, updated here. An account
    absent from it is only learned: its first read (a mailbox just connected) is
    not news."""
    new = []
    for entry in engine.get("accounts") or []:
        if not isinstance(entry, dict) or not entry.get("reached"):
            continue  # an unreached account listed nothing; its mail is not gone
        account = str(entry.get("account", ""))
        held = {_message_key(m): m for m in entry.get("messages") or []
                if isinstance(m, dict) and isinstance(m.get("headers"), dict)}
        if account in known:
            new += [{"account": account, **_engine_message(m["headers"])}
                    for key, m in held.items()
                    if key not in known[account] and m.get("read") is not True]
        # The newest messages only, so the record stays the size of the read.
        known[account] = set(held)
    return new


def _message_key(message: dict) -> tuple:
    uid, validity = str(message.get("uid", "")), str(message.get("uidvalidity", ""))
    if uid.isdigit() and validity.isdigit():
        return (validity, uid)
    fields = message["headers"]
    return tuple(str(fields.get(k, "")) for k in ("message-id", "from", "subject", "date"))


def _engine_message(fields: dict) -> dict:
    """The rating `_message` gives a Thunderbird message, from the headers the
    engine kept. Each value is folded onto one line, so a sender cannot smuggle a
    header of its own into the block parsed here."""
    block = "".join(f"{name}: {' '.join(str(value).split())}\n" for name, value in fields.items()
                    if isinstance(name, str) and re.fullmatch(r"[a-z0-9-]+", name))
    headers = BytesHeaderParser(policy=policy).parsebytes(block.encode("utf-8", "replace"))
    when = _date(headers)
    return {"from": _sender(headers), "subject": _text(headers, "subject"),
            "date": when.isoformat() if when else None,
            "personal": personal(headers), "urgent": urgent(headers)}


def find_profile(root: Path) -> Path | None:
    """The configured profile, else the one whose prefs Thunderbird wrote last.

    `profiles.ini`'s `Default=1` and `installs.ini` disagree once a second
    install (an ESR, a Flatpak) has opened its own profile, and either can
    name one that has not run in months; the prefs file is rewritten on every
    exit, so its age tells which one is in use.
    """
    configured = read_env(PROFILE_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    prefs = [p for p in root.glob("*/prefs.js") if p.is_file()] if root.is_dir() else []
    return max(prefs, key=lambda p: p.stat().st_mtime).parent if prefs else None


def read_mail(profile: Path, limit: int = PER_ACCOUNT, ids: bool = False, bodies: bool = True,
              only: int | None = None) -> dict:
    """`ids` keeps each message's id and its account's `.msf` path (`summary`), so a reader
    can ask later whether it has been read (`read_flags`); the page needs neither.
    `bodies=False` skips parsing each body, most of the cost (41 of 72 s for 1,523 messages
    under load, 2026-11-12); `only` reads the one account at that place in the list."""
    prefs_file = profile / "prefs.js"
    if not prefs_file.is_file():
        return {"profile": False, "accounts": []}
    prefs = dict(PREF.findall(prefs_file.read_text(encoding="utf-8", errors="replace")))
    servers = _imap_servers(prefs)
    if only is not None:
        servers = servers[only:only + 1] if only >= 0 else []
    return {"profile": True, "accounts": [_account(profile, prefs, server, limit, ids, bodies)
                                          for server in servers]}


def deep(unread: int, skip: frozenset[str] = frozenset()) -> list[dict]:
    """The offline accounts not named in `skip` (lowercase), ids kept, each with its newest
    messages down to its `unread`-th unread one, the read ones above it included: what the
    morning job's mail rating reads (`mail_rank.grade`)."""
    profile = find_profile(THUNDERBIRD.expanduser())
    if not profile or not (profile / "prefs.js").is_file():
        return []
    prefs = dict(PREF.findall((profile / "prefs.js").read_text(encoding="utf-8", errors="replace")))
    out = []
    for server in _imap_servers(prefs):
        scan = unread
        while True:
            account = _account(profile, prefs, server, scan, ids=True)
            if not account["offline"] or account["name"].lower() in skip:
                break
            messages = account["messages"]
            # Fewer than asked: the whole inbox (or MAX_WINDOW of it) has been read.
            ends = [i for i, m in enumerate(messages) if not m.get("read")]
            if len(ends) >= unread:
                out.append({**account, "messages": messages[:ends[unread - 1] + 1]})
                break
            if len(messages) < scan:
                out.append(account)
                break
            scan *= 4
    return out


def _imap_servers(prefs: dict[str, str]) -> list[str]:
    """IMAP servers in the account manager's order, which is Thunderbird's own folder pane."""
    order = [prefs.get(f"mail.account.{a.strip()}.server")
             for a in prefs.get("mail.accountmanager.accounts", "").split(",")]
    return [s for s in order if s and prefs.get(f"mail.server.{s}.type") == "imap"]


def _account(profile: Path, prefs: dict[str, str], server: str,
             limit: int = PER_ACCOUNT, ids: bool = False, bodies: bool = True) -> dict:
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
    return {"name": name, "offline": True, "synced": synced,
            "messages": _with_read(newest(inbox, limit, bodies), summary, ids),
            **({"summary": str(summary)} if ids else {})}


_FLAGS: dict[Path, tuple[tuple[int, int], dict[str, int]]] = {}


def read_flags(summary: Path) -> dict[str, int]:
    """The folder's `.msf` flags by message id, re-parsed only when Thunderbird rewrote it;
    {} when it cannot be read."""
    try:
        st = summary.stat()
        key = (st.st_size, st.st_mtime_ns)
        hit = _FLAGS.get(summary)
        if not hit or hit[0] != key:
            _FLAGS[summary] = hit = (key, mork.flags(summary))
        return hit[1]
    except (OSError, ValueError):
        return {}


def is_read(flags: dict[str, int], message_id: str | None) -> bool:
    f = flags.get(message_id or "")
    return f is not None and bool(f & READ_FLAG)


def _with_read(messages: list[dict], summary: Path, ids: bool = False) -> list[dict]:
    """`read` and `flagged` from the folder's `.msf` summary, which Thunderbird keeps current;
    a message the summary does not hold keeps the mbox's own hint."""
    flags = read_flags(summary)
    out = []
    for m in messages:
        f = flags.get(m["id"])
        out.append({**{k: v for k, v in m.items() if ids or k != "id"},
                    **({"read": bool(f & READ_FLAG), "flagged": bool(f & MARKED_FLAG)}
                       if f is not None else {})})
    return out


def _inbox(directory: Path) -> Path | None:
    """The account's inbox file: `INBOX`, or `INBOX-1`, `INBOX-2`… when
    Thunderbird had to pick a free name. Several on disk: the one written last."""
    if not directory.is_dir():
        return None
    found = [f for f in directory.iterdir()
             if f.is_file() and re.fullmatch(r"INBOX(-\d+)?", f.name)]
    return max(found, key=lambda f: f.stat().st_mtime, default=None)


def _boundaries(data: bytes, want: int) -> list[int]:
    """Offsets of the last `want` "From " separator lines, found from the end:
    a regex over a window of tens of MB costs more than the messages it finds."""
    found, at = [], len(data)
    while len(found) < want:
        at = data.rfind(b"\nFrom ", 0, at)
        if at < 0:
            if data.startswith(b"From "):
                found.append(0)
            break
        found.append(at + 1)
    return found[::-1]


_CACHE: dict[Path, tuple[tuple[int, int, int], list[dict]]] = {}


def newest(inbox: Path, limit: int = PER_ACCOUNT, bodies: bool = True) -> list[dict]:
    """`_newest`, remembered until the file's size or mtime changes."""
    st = inbox.stat()
    key = (st.st_size, st.st_mtime_ns, limit, bodies)
    hit = _CACHE.get(inbox)
    if hit and hit[0] == key:
        return hit[1]
    _CACHE[inbox] = (key, found := _newest(inbox, limit, bodies))
    return found


def _newest(inbox: Path, limit: int, bodies: bool = True) -> list[dict]:
    size = inbox.stat().st_size
    window = FIRST_WINDOW
    with inbox.open("rb") as f:
        while True:
            start = max(0, size - window)
            f.seek(start)
            data = f.read(size - start)
            starts = _boundaries(data, limit * 2)
            # A window that opens mid-file opens mid-message: the text before
            # the first boundary is the tail of one that began further back.
            if start == 0 and (not starts or starts[0] != 0):
                starts.insert(0, 0)
            if len(starts) >= limit or start == 0 or window >= MAX_WINDOW:
                break
            window *= 4
    chunks = [data[a:b] for a, b in zip(starts, [*starts[1:], len(data)], strict=True)]
    found = [m for m in (_message(c, bodies) for c in chunks[-limit * 2:]) if m]
    # Arrival order in the file, then by the sender's own clock where it parses.
    found.reverse()
    found.sort(key=lambda m: m["date"].timestamp() if m["date"] else 0, reverse=True)
    return [{**m, "date": m["date"].isoformat() if m["date"] else None} for m in found[:limit]]


def _message(chunk: bytes, bodies: bool = True) -> dict | None:
    head = chunk.split(b"\n\n", 1)[0][:HEADER_CAP]
    status = STATUS.search(head)
    flags = int(status.group(1), 16) if status else 0
    if flags & EXPUNGED_FLAG:
        return None
    # The mbox "From " separator line is not a header.
    headers = BytesHeaderParser(policy=policy).parsebytes(head.split(b"\n", 1)[-1])
    return {
        "from": _sender(headers),
        # The reply address, for the engine's `mail` tool (`mail_text.py`); the page shows `from`.
        "address": _address(headers),
        "subject": _text(headers, "subject"),
        "date": _date(headers),
        "read": bool(flags & READ_FLAG),
        "flagged": bool(flags & MARKED_FLAG),
        # The .msf summary keys its flags by this, without the angle brackets.
        "id": str(headers.get("message-id") or "").strip().strip("<>"),
        "personal": personal(headers),
        "urgent": urgent(headers),
        "body": _body(chunk.split(b"\n", 1)[-1][:BODY_BYTES]) if bodies else "",
    }


def _body(raw: bytes) -> str:
    """The message's plain text, else its HTML's text; "" when neither parses."""
    try:
        part = BytesParser(policy=policy).parsebytes(raw).get_body(("plain", "html"))
        if part is None:
            return ""
        text = part.get_content()
    except (ValueError, TypeError, LookupError, AttributeError, IndexError):
        return ""
    # mbox escaped every body line starting "From " with one more ">".
    text = re.sub(r"(?m)^>(>*From )", r"\1", text)
    return _readable(text, part.get_content_type() == "text/html")


class _Text(HTMLParser):
    """An HTML mail's text: block ends become line breaks, style and script vanish."""

    BLOCKS = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table",
                        "blockquote"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.hidden += 1
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(" ".join(data.split()) if data.strip() else "")


def _readable(text: str, html: bool | None = None) -> str:
    """`text` as lines a person reads, cut at BODY_CHARS. `html` unknown (the
    engine's body says nothing of its type): guessed from its tags."""
    if html is None:
        html = bool(re.search(r"<(?:html|body|div|p|br|table|span)\b", text[:4096], re.I))
    if html:
        parser = _Text()
        parser.feed(text)
        parser.close()
        text = "".join(parser.out)
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()[:BODY_CHARS]


def urgent(headers) -> bool:
    """Whether the sender marks the message urgent, or its subject asks for haste.

    The `Importance`/`X-Priority`/`Priority` headers and a short word list, no
    model: like `personal`, a sender's claim, so it only orders the list.
    """
    try:
        if str(headers.get("importance", "")).strip().lower() == "high":
            return True
        if str(headers.get("x-priority", "")).strip()[:1] in ("1", "2"):
            return True
        if str(headers.get("priority", "")).strip().lower() == "urgent":
            return True
    except (ValueError, TypeError, IndexError):
        return False
    return bool(URGENT_WORDS.search(_text(headers, "subject")))


def personal(headers) -> int:
    """How personal a message is, from its headers alone: no model, no body.

    2 a person writing to a few people, 1 a group thread, 0 a mailing list,
    a campaign or a robot. The page lists the more personal first after the
    local model's picks; a header is a sender's claim, so this only orders.
    """
    try:
        if any(headers.get(h) for h in BULK_HEADERS):
            return 0
        if str(headers.get("precedence", "")).strip().lower() in ("bulk", "list", "junk"):
            return 0
        if str(headers.get("auto-submitted", "no")).strip().lower() != "no":
            return 0
        if ROBOT.search(str(headers.get("from", ""))):
            return 0
        if headers.get("feedback-id") or SENDING_SERVICE.search(
                f" {headers.get('return-path', '')} {headers.get('message-id', '')}"):
            return 0
        count = sum(len(headers[h].addresses) for h in ("to", "cc") if headers[h])
    except (ValueError, TypeError, IndexError, AttributeError):
        return 1
    return 1 if count > GROUP_SIZE else 2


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
    # A name's 8-bit bytes come back as lone surrogates, which no request can encode; most are UTF-8.
    name = addresses[0].display_name or addresses[0].addr_spec
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _address(headers) -> str:
    try:
        addresses = headers["from"].addresses if headers["from"] else ()
    except (ValueError, TypeError, IndexError, AttributeError):
        return ""
    return addresses[0].addr_spec if addresses else ""


def _date(headers) -> datetime | None:
    try:
        when = parsedate_to_datetime(str(headers.get("date", "")))
    except (ValueError, TypeError, IndexError):
        return None
    # A date with no zone is the sender's local time, taken as UTC so it can
    # still be ordered against the others.
    return when.replace(tzinfo=when.tzinfo or UTC)

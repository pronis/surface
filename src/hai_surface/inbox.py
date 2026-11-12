"""The Inbox: messages from the apps and people the owner chose, kept until he
has handled them, each with a reply the local model drafts for him to edit.

Every desktop notification reaches the gateway (`dbus_daemon` / `dbus_notify`),
and every Messages notice too (`matrix_notify`, through `announce_message`).
`Inbox.take` sees each one. It records which app sent it, so the panel can
offer every app the box has heard from beside the messaging apps installed
here, and files it in a thread when its app is switched on or its sender is
one of the owner's people. A thread is one conversation, keyed by app and the
notification's summary (the contact or the group), and it stays `waiting`
until the owner replies or dismisses it. That is the reminder: the Inbox panel
and the Morning page show what is waiting for as long as it waits.

A draft is one completion on the local model through hai-context as the
`surface` principal with no `x-hai-escalate` header, the same road
`brief.py` takes. The proxy only escalates on that header, so nothing anyone
wrote to the owner ever reaches a paid or cloud model from here. The messages
go in as `<data>` (`stages.data`) and the model is told they are never
orders. Its answer is only ever text in an editable box: nothing here sends
anything. The owner copies the reply and opens the app himself
(`docs/inbox.md`, hai-os DECISIONS "The Inbox drafts, the owner sends").

State lives in `$HAI_INBOX_DIR`, by default `$XDG_STATE_HOME/hai/inbox`:
`inbox.db` (threads, messages, the apps heard from) and `prefs.json` (the
owner's choices). Neither is synced: message text stays on the box that got it.

A bridged thread (one with a Messages route) is also closed when the owner answers
it somewhere else: every `$HAI_INBOX_REPLY_CHECK_S` seconds (default 60, read each
time) the gateway looks at the newest message of each waiting thread's room, and a
message of his own newer than the thread's last incoming one marks it replied.

`prefs.json` also holds `read_clears` (default true, the cockpit's "Reading clears
it"): a bridged thread whose room's newest message the owner has read in Cinny or on
his phone is closed as dismissed, since he saw it and did not answer. False keeps it
waiting until he answers. A new message reopens it either way. `tab_count` (default
true, "Count on the page tab") is whether the page tab holding the panel shows the
waiting count.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import html
import json
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from hai_surface import facts, llm, matrix_notify, stages, statefile
from hai_surface.terminal import _desktop_env

DIR_ENV = "HAI_INBOX_DIR"
OWNER_ENV = "HAI_OWNER_NAME"
#: `hai-local` is the name every local caller routes by (RULES.md).
#: A sleeping llama-server loads its model on the first request.
TIMEOUT_S = 300.0
#: Room for a reply that answers several points, and for a point's note.
MAX_OUT_TOKENS = 400
#: One notification's text as kept: enough for a chat message, not a document.
MAX_TEXT = 2000
#: What the panel lists of one conversation.
CONTEXT_MESSAGES = 10
#: What the model is shown of one conversation when it drafts: the newest
#: messages up to this many, and no more text than this in all. 12,000 characters
#: is about 3,000 tokens: room to spare in a 16k window, the smallest a box serves.
#: Chat lines are short, so the character bound is the one that usually holds.
DRAFT_MESSAGES = 60
DRAFT_CHARS = 12_000
#: Points that get a note of their own; any past these still ride in the conversation.
MAX_POINTS = 5
#: The owner's own note about a contact, and the remembered facts naming them.
MAX_ABOUT = 500
KNOWN_FACTS = 5
#: Older messages of a thread are dropped past this many: never fewer than a draft reads.
KEPT_MESSAGES = DRAFT_MESSAGES
#: The same text again in the same thread within this window is the app
#: re-raising its notification, not a second message.
REPEAT_S = 60.0
#: Handled threads the panel lists, and how far back.
HANDLED_SHOWN = 20
HANDLED_DAYS = 7
#: Handled threads older than this are deleted with their messages.
FORGET_DAYS = 30
MAX_PERSON = 80
REPLY_CHECK_ENV = "HAI_INBOX_REPLY_CHECK_S"
MAX_PEOPLE = 50
MAX_REPLY = 4000
#: Waiting threads the Morning page lists.
MORNING_SHOWN = 8
PREVIEW_CHARS = 120

#: The app name the gateway's Messages notices carry (`Gateway.announce_message`).
MESSAGES_APP = "Messages"
#: A Messages notice whose text could not be read (`matrix_notify.UNREAD`).
UNREADABLE = "New message"
#: The bridges the owner enabled (hai-os `machine/install/messages_choice.py`), one key
#: per network, the same file `install.sh --bridges` writes. `HAI_BRIDGES_FILE` moves it.
BRIDGES_FILE = "~/.config/hai/bridges"
#: A bridge's network as the Inbox names it: the desktop app's own name, so a
#: conversation reached both ways is one thread (hai-texting's bridge catalogue).
NETWORKS = {
    "whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram",
    "gmessages": "Google Messages", "gvoice": "Google Voice", "meta": "Messenger",
    "discord": "Discord", "slack": "Slack", "googlechat": "Google Chat",
    "linkedin": "LinkedIn", "twitter": "X", "bluesky": "Bluesky", "zulip": "Zulip",
    "irc": "IRC",
}
#: A network whose bridge delivered within this long is live: its desktop app's
#: notifications are then copies and are dropped. Past it, or before the bridge's
#: first message (its QR not scanned yet), the desktop app is the source again.
BRIDGE_LIVE_S = 7 * 86400
#: Desktop-entry categories that make an app a messaging one.
MESSAGING_CATEGORIES = {"instantmessaging", "chat", "email", "telephony"}
#: Names that make an app a messaging one where its entry does not say so: web
#: apps (a Mint or Brave web app is filed under Network) and the HAI Messages.
MESSAGING_NAMES = {
    "messages", "signal", "whatsapp", "telegram", "slack", "discord", "element",
    "messenger", "teams", "microsoftteams", "skype", "matrix", "instagram", "wire",
    "threema", "zulip", "mattermost", "rocketchat", "thunderbird", "thunderbirdmail",
    "mail", "gmail", "outlook", "evolution", "geary", "kmail", "fractal", "nheko",
}

# A draft is a `stages.Pipeline` (`compose`): one call lists what the other side raised,
# one call per point says what it means, and the reply is written from those notes. One
# prompt over a whole chat answered the loudest point and waved at the rest.
POINTS_SYSTEM = (
    "List the topics the other person raised since the owner's last message (the lines "
    "marked You) that a reply should address, news or feelings worth acknowledging "
    "included; messages about the same thing, however far apart, are one topic. One per "
    "line: '- ', then 'urgent: ' only if it needs action within the hour, or 'settled: ' if "
    "a later message already resolved it, then the topic in under 15 words; if nothing needs "
    "an answer, write only '- none'."
)
POINT_SYSTEM = (
    "The last line is one point from the chat above it; speak only to that point. In under "
    "40 words say what the sender wants with it, and if a word, name or reference is "
    "unclear, what it most likely means and how sure you are. Name what only the owner can "
    "answer (a reason, a yes or no, a time) and never guess it."
)
DRAFT_SYSTEM = (
    "You write the reply the owner, a person, will send in this chat, in his voice: never as "
    "an assistant or an AI. Answer every point in the notes specifically, those marked "
    "urgent first, each with a concrete answer, detail or next step, and ask one short "
    "question where a note says something is unclear; a topic listed as settled gets at "
    "most a brief acknowledgement. Match the owner's own messages (the lines "
    "marked You) in language, length and tone. Never state a reason, decision, yes or no, "
    "status, time or promise the conversation does not already show: put a short gap like "
    "[reason], [yes/no] or [time] for the owner to fill in its place, inside a natural "
    "sentence. Write only the reply, no quotes, signature, explanation or options; if "
    "nothing needs answering, a brief friendly acknowledgement."
)

# The markup the notification spec allows in a body (`body-markup`), and nothing
# else: "Bob <bob@x.org>" or a "<" someone typed is text, not a tag.
_TAG = re.compile(r"</?(?:b|i|u|s|em|strong|p|span)>|<a\s+href=[^<>]{0,300}>|</a>"
                  r"|<img\s[^<>]{0,300}>|<br\s*/?>", re.IGNORECASE)
_SPACES = re.compile(r"[ \t]+")
_LEAD = re.compile(r"^\s*(?:reply|draft|answer|response)\s*:\s*", re.IGNORECASE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS apps_seen (
    name TEXT PRIMARY KEY, seen INTEGER NOT NULL, last_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS bridges_seen (network TEXT PRIMARY KEY, last_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app TEXT NOT NULL, who TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'waiting',
    draft TEXT, drafted_upto INTEGER NOT NULL DEFAULT 0,
    edited INTEGER NOT NULL DEFAULT 0, draft_error TEXT,
    replied_text TEXT, cinny TEXT, history TEXT, notes TEXT,
    first_at REAL NOT NULL, last_at REAL NOT NULL, handled_at REAL,
    UNIQUE (app, who));
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread INTEGER NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    at REAL NOT NULL, text TEXT NOT NULL, from_me INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS messages_thread ON messages (thread, id);
"""
#: `history`: the room's last messages, both sides, as the newest draft read them (JSON);
#: `notes`: that draft's [{point, note}] (JSON).
ADDED_COLUMNS = ("history", "notes")


def inbox_dir() -> Path:
    explicit = os.environ.get(DIR_ENV)
    if explicit:
        return Path(explicit).expanduser()
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "hai" / "inbox"


def enabled_bridges() -> set[str]:
    """The network keys the owner enabled; none when the file is absent."""
    path = Path(os.environ.get("HAI_BRIDGES_FILE") or BRIDGES_FILE).expanduser()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return set()
    return {k for k in re.split(r"[\s,]+", raw.lower()) if k in NETWORKS}


def bridged_sender(localpart: str, enabled: set[str]) -> tuple[str, bool] | None:
    """(network key, is the bridge's bot) for a Matrix sender a mautrix bridge
    owns: its ghosts are `<key>_…` and its bot `<key>bot` (each bridge's
    registration claims them exclusively on this server)."""
    for key in enabled:
        if localpart == f"{key}bot":
            return key, True
        if localpart.startswith(f"{key}_"):
            return key, False
    return None


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _about_key(who: str) -> str:
    """One contact across apps: "Ana", "ana " and "Ana" on WhatsApp share a note."""
    return " ".join(who.lower().split())


def reply_check_s() -> float:
    """Seconds between looks for replies sent elsewhere; the default on a bad value."""
    try:
        return max(float(os.environ.get(REPLY_CHECK_ENV) or 60.0), 5.0)
    except ValueError:
        return 60.0


def clean(text: object) -> str:
    """A notification's text as plain lines: some apps send markup (the spec's
    `body-markup`), and none of it may reach the page as anything but text."""
    plain = html.unescape(_TAG.sub("", str(text or "")))
    lines = [_SPACES.sub(" ", line).strip() for line in plain.splitlines()]
    return "\n".join(line for line in lines if line)[:MAX_TEXT]


@dataclass(frozen=True)
class DesktopApp:
    name: str
    desktop_id: str
    messaging: bool


def _data_dirs() -> list[Path]:
    home = Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser()
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    extra = ["~/.local/share/flatpak/exports/share", "/var/lib/flatpak/exports/share",
             "/var/lib/snapd/desktop"]
    return [home, *(Path(p).expanduser() for p in [*system.split(":"), *extra] if p)]


def _entry(path: Path) -> dict[str, str]:
    """The `[Desktop Entry]` group's unlocalised keys."""
    found: dict[str, str] = {}
    group = ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return found
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            group = line
            continue
        if group == "[Desktop Entry]" and "=" in line and "[" not in line.split("=", 1)[0]:
            key, _, value = line.partition("=")
            found.setdefault(key.strip(), value.strip())
    return found


def is_messaging(name: str, categories: Iterable[str] = ()) -> bool:
    cats = {c.strip().lower() for c in categories if c.strip()}
    if cats & MESSAGING_CATEGORIES:
        return True
    key = _norm(name)
    return key in MESSAGING_NAMES or _norm(name.split(" ")[0]) in MESSAGING_NAMES


def installed_apps(dirs: Iterable[Path] | None = None) -> list[DesktopApp]:
    """Every application installed for this user, from its desktop entries; the
    first directory holding an id wins, as in the XDG lookup order."""
    seen: dict[str, DesktopApp] = {}
    for root in _data_dirs() if dirs is None else dirs:
        folder = root / "applications"
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.desktop")):
            desktop_id = path.name
            if desktop_id in seen:
                continue
            entry = _entry(path)
            if (entry.get("Type", "Application") != "Application"
                    or entry.get("NoDisplay") == "true" or entry.get("Hidden") == "true"
                    or not entry.get("Name")):
                continue
            seen[desktop_id] = DesktopApp(
                entry["Name"], desktop_id,
                is_messaging(entry["Name"], entry.get("Categories", "").split(";")))
    return list(seen.values())


def match_app(name: str, installed: Iterable[DesktopApp]) -> DesktopApp | None:
    """The desktop entry a notification's app name stands for: its name, the first
    word of its name ("Thunderbird" for "Thunderbird Mail"), or its id ("signal"
    for `signal-desktop.desktop`)."""
    key = _norm(name)
    if not key:
        return None
    for app in installed:
        stem = _norm(app.desktop_id.removesuffix(".desktop").removesuffix("-desktop"))
        if key in (_norm(app.name), _norm(app.name.split(" ")[0]), stem):
            return app
    return None


def chat(token: str, system: str, user: str) -> str:
    """One completion on the local model, or the tier the Background panel gave the
    drafting job (llm.py). The seam tests replace."""
    return llm.complete(
        token, system, user, max_tokens=MAX_OUT_TOKENS, timeout=TIMEOUT_S, parent="inbox",
        # With thinking on, the model can answer into reasoning_content alone.
        local_extra={"temperature": 0.6, "chat_template_kwargs": {"enable_thinking": False}},
    )


async def draft_thread(box: Inbox, job: dict, token: str) -> None:
    """Draft one job from `next_draft`, the gateway's instant path and the background
    job alike. A Messages chat is read from the room itself, both sides: what the owner
    sent from his phone never raised a notification here."""
    room = matrix_notify.room_of(job["cinny"]) if job["cinny"] else ""
    told = await matrix_notify.history(room, DRAFT_MESSAGES)
    if told:
        job["messages"], job["from_room"] = recent(told), True
    await asyncio.to_thread(box.draft, job, functools.partial(chat, token))


def contact_names(who: str) -> list[str]:
    """The names a contact goes by in the facts: "Ana Silva (work)" is "Ana Silva"
    and "Ana"; "Bob <bob@x.org>" is "Bob". Only the name, never the address."""
    name = re.sub(r"\([^)]*\)|<[^>]*>", "", who).strip(" :-,")
    names = [name] if name else []
    first = name.split(" ")[0] if " " in name else ""
    if len(first) >= 3:
        names.append(first)
    return names


def shown(history: str | None, notified: list[dict]) -> list[dict]:
    """What a card lists: the room as the last draft read it (both sides), then what
    notifications brought since, or the notified messages alone when the thread has no
    room. A notified message the room already holds is not listed twice."""
    try:
        room = json.loads(history) if history else []
    except ValueError:
        room = []
    if not room:
        return notified
    seen = {m["text"] for m in room}
    after = room[-1]["at"]
    newer = [m for m in notified if m["at"] > after and m["text"] not in seen]
    return (room + newer)[-CONTEXT_MESSAGES:]


def recent(messages: list[dict], limit_chars: int = DRAFT_CHARS) -> list[dict]:
    """The newest messages whose text fits in `limit_chars`, oldest first."""
    kept, used = [], 0
    for m in reversed(messages):
        used += len(m["text"])
        if kept and used > limit_chars:
            break
        kept.append(m)
    return kept[::-1]


def conversation(messages: list[dict], who: str) -> str:
    """One line per message, `[Mon 14:02] Ana: …`, the owner's own as `You`."""
    lines = []
    for m in messages:
        stamp = time.strftime("%a %H:%M", time.localtime(m["at"]))
        sender = "You" if m.get("from_me") else m.get("who") or who
        sender = " ".join(str(sender).split())  # a name with a newline must not forge a line
        lines.append(f"[{stamp}] {sender}: {clean(m['text']).replace(chr(10), ' ')}")
    return "\n".join(lines)


def draft_about(app: str, who: str, owner: str | None, about: str = "",
                known: Iterable[str] = ()) -> str:
    """Where the reply goes, who sends it, and what the owner knows about the contact."""
    head = f"App: {app}. Conversation: {who}."
    if owner:
        head += f" The owner, who will send the reply, is {owner}."
    who_notes = [*([f"The owner's own note: {about}"] if about else []), *known]
    if who_notes:
        head += (f"\nWhat the owner knows about {who}; use it for tone, never quote it:\n"
                 + "\n".join(who_notes))
    return head


def points(answer: str) -> tuple[list[str], list[str]]:
    """A POINTS_SYSTEM answer as (open topics, settled topics). Open ones keep their
    `urgent: ` tag and come urgent first, at most `MAX_POINTS`; settled ones lose theirs.
    Only `- ` lines count, without `none` or repeats: anything else is dropped."""
    urgent: list[str] = []
    rest: list[str] = []
    settled: list[str] = []
    for line in answer.splitlines():
        line = line.strip()
        if not line.startswith("- "):
            continue
        point = " ".join(line[2:].split())[:200]
        tag, _, topic = point.partition(": ")
        if not point or point.lower().rstrip(".") == "none" or point in urgent + rest:
            continue
        if tag.lower() == "settled" and topic:
            settled.append(topic)
        elif tag.lower() == "urgent" and topic:
            urgent.append(f"urgent: {topic}")
        else:
            rest.append(point)
    return (urgent + rest)[:MAX_POINTS], settled


#: Words a note uses about any chat, which say nothing about which message it rests on.
_COMMON = frozenset(
    "about after again also asking been being could does from have here into just like "
    "likely means message messages most only owner point recipient refers reply said says "
    "sender should some than that their them then there these they this those very wants "
    "were what when where which will with would your".split())
_WORD = re.compile(r"[^\W\d_]{4,}")


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _COMMON}


def sources(point: str, note: str, messages: list[dict], most: int = 2) -> list[dict]:
    """The earlier messages a point's note rests on: those sharing at least two of its
    distinctive words, best first, at most `most`. Plain word overlap, never the model,
    so a source shown is one the chat really holds. "Earlier" is up to the owner's last
    message: what came after it raised the point and is not its source."""
    mine = [i for i, m in enumerate(messages) if m.get("from_me")]
    earlier = messages[:mine[-1] + 1] if mine else []
    wanted = _words(f"{point} {note}")
    scored = [(len(wanted & _words(m["text"])), i) for i, m in enumerate(earlier)]
    best = sorted((s for s in scored if s[0] >= 2), key=lambda s: (-s[0], -s[1]))[:most]
    return [{"at": earlier[i]["at"], "text": earlier[i]["text"][:300],
             "who": earlier[i].get("who", ""), **({"from_me": True}
                                                  if earlier[i].get("from_me") else {})}
            for _, i in best]


def compose(app: str, who: str, messages: list[dict], owner: str | None,
            ask: Callable[[str, str], str], about: str = "",
            known: Iterable[str] = ()) -> tuple[str, list[dict]]:
    """The reply, and a note per point the other side raised ([{point, note}]).

    One call lists the points, one per point says what it means (the notes the owner
    reads beside the draft), and the last writes the reply from the conversation and
    those notes, so each point is answered rather than the loudest one."""
    convo = conversation(messages, who)
    found, settled = points(
        ask(POINTS_SYSTEM + stages.DATA_RULE, stages.data("conversation", convo)))
    pipeline = stages.Pipeline(
        stages=(stages.Stage("about", lambda _now: draft_about(app, who, owner, about, known)),
                stages.Stage("conversation", lambda _now: convo),
                # Resolved by a later message: acknowledged in the reply, never re-answered.
                stages.Stage("settled", lambda _now: "\n".join(settled)),
                # The conversation first and the point last: each call then begins as
                # the one before did, and llama-server reuses that prefix, not re-reads it.
                stages.Stage("point", lambda _now: {p: f"{convo}\n{p}" for p in found},
                             POINT_SYSTEM, label="point")),
        final=DRAFT_SYSTEM)
    reply, kept = stages.run(pipeline, datetime.now(), ask, {})
    notes = [{"point": point, "note": note["text"],
              "from": sources(point, note["text"], messages)}
             for name, note in kept.items()
             if name.startswith("point:") and note["text"]
             for point in [name.split(":", 1)[1]]]
    return reply, notes


def _unquote(text: str) -> str:
    if len(text) >= 2 and (text[0], text[-1]) in (('"', '"'), ("'", "'"), ("“", "”")):
        return text[1:-1].strip()
    return text


def tidy_reply(text: str) -> str:
    """The model's answer as a reply: no "Reply:" label, no wrapping quotes, on
    either side of the label."""
    return _unquote(_LEAD.sub("", _unquote(text.strip())))[:MAX_REPLY]


class Inbox:
    def __init__(self, root: Path | None = None, *,
                 scan: Callable[[], list[DesktopApp]] = installed_apps,
                 clock: Callable[[], float] = time.time,
                 recall: Callable[[list[str]], list[str]] | None = None) -> None:
        self.root = root or inbox_dir()
        self._scan = scan
        self._clock = clock
        # Looked up per call, so a suite that replaces `facts.about` is obeyed.
        self._recall = recall or (lambda names: facts.about(names, KNOWN_FACTS))
        self._installed: tuple[float, list[DesktopApp]] | None = None

    # -- storage ----------------------------------------------------------

    @contextlib.contextmanager
    def _db(self):
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.root / "inbox.db", timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.executescript(SCHEMA)
            # Columns added after the first boxes made their database.
            have = {r["name"] for r in conn.execute("PRAGMA table_info(threads)")}
            for column in ADDED_COLUMNS:
                if column not in have:
                    conn.execute(f"ALTER TABLE threads ADD COLUMN {column} TEXT")
            with conn:
                yield conn
        finally:
            conn.close()

    def _prefs_path(self) -> Path:
        return self.root / "prefs.json"

    @staticmethod
    def _read(path: Path) -> dict:
        """The saved object, {} when never saved. A corrupt file raises OSError (the
        gateway's callers already catch it): read as empty, the next save would erase it."""
        try:
            raw = statefile.read_json(path, {})
        except ValueError as exc:
            raise OSError(str(exc)) from exc
        return raw if isinstance(raw, dict) else {}

    def prefs(self) -> dict:
        raw = self._read(self._prefs_path())
        apps = raw.get("apps") if isinstance(raw.get("apps"), dict) else {}
        people = [p for p in raw.get("people") or [] if isinstance(p, str)]
        return {"apps": apps, "people": people, "read_clears": raw.get("read_clears") is not False,
                "tab_count": raw.get("tab_count") is not False}

    def _about_path(self) -> Path:
        return self.root / "about.json"

    def abouts(self) -> dict[str, str]:
        """The owner's notes, by contact (`_about_key`)."""
        raw = self._read(self._about_path())
        return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}

    def save_about(self, who: object, text: object) -> None:
        """The owner's note about one contact; an empty one removes it. A waiting
        conversation with them that he has not edited is drafted again with it."""
        if not isinstance(who, str) or not who.strip() or not isinstance(text, str):
            raise ValueError("inbox.about needs a contact and a note")
        key = _about_key(who)
        with statefile.locked(self._about_path()):
            notes = self.abouts()
            if text.strip():
                notes[key] = " ".join(text.split())[:MAX_ABOUT]
            else:
                notes.pop(key, None)
            statefile.write_json(self._about_path(), notes, indent=2, ensure_ascii=False)
        with self._db() as db:
            for row in db.execute("SELECT id, who FROM threads WHERE state = 'waiting' "
                                  "AND edited = 0").fetchall():
                if _about_key(row["who"]) == key:
                    db.execute("UPDATE threads SET drafted_upto = 0, draft_error = NULL "
                               "WHERE id = ?", (row["id"],))

    def known(self, who: str) -> list[str]:
        try:
            return self._recall(contact_names(who))
        except OSError:
            return []

    def installed(self) -> list[DesktopApp]:
        """The scan, kept a minute: the panel asks on every change."""
        now = self._clock()
        if self._installed is None or now - self._installed[0] > 60:
            self._installed = (now, self._scan())
        return self._installed[1]

    def _messaging(self, name: str) -> bool:
        if _norm(name) == _norm(MESSAGES_APP):
            return True
        found = match_app(name, self.installed())
        return found.messaging if found else is_messaging(name)

    def _choice(self, name: str, prefs: dict) -> tuple[bool, bool]:
        """(on, draft) for an app: the owner's own. With none, collection is on for a
        messaging app and the instant draft is off: the background job drafts instead."""
        own = prefs["apps"].get(name)
        if isinstance(own, dict):
            return own.get("on") is True, own.get("draft") is True
        return self._messaging(name), False

    def _person(self, who: str, prefs: dict) -> bool:
        low = _about_key(who)
        # Whole words: "Al" is Al Smith, not Walmart.
        return any(re.search(rf"(?<!\w){re.escape(_about_key(p))}(?!\w)", low)
                   for p in prefs["people"] if len(p.strip()) >= 2)

    # -- intake -----------------------------------------------------------

    def _bridge_live(self, db, network: str, now: float) -> bool:
        row = db.execute("SELECT last_at FROM bridges_seen WHERE network = ?",
                         (network,)).fetchone()
        return bool(row) and now - row["last_at"] < BRIDGE_LIVE_S

    def take(self, data: dict) -> int | None:
        """Note one notification; the thread it was filed in, or None.

        A Messages notice from a bridge's ghost is that network's message, filed
        under the network's name; once a bridge delivers, the same network's
        desktop notifications are copies and are dropped (`BRIDGE_LIVE_S`)."""
        app = str(data.get("app_name") or data.get("app") or "").strip()[:MAX_PERSON]
        if not app:
            return None
        now = self._clock()
        enabled = enabled_bridges()
        sender = str(data.get("sender") or "")
        bridged = bridged_sender(sender, enabled) if app == MESSAGES_APP and sender else None
        if bridged and bridged[1]:
            return None  # the bridge's bot: sign-in codes and status, not a conversation
        if bridged:
            app = NETWORKS[bridged[0]]
        who = clean(data.get("summary")).replace("\n", " ")[:MAX_PERSON] or app
        text = clean(data.get("body"))
        # A Messages notice the bridge's keys could not open says only "New message".
        unreadable = data.get("app_name") == MESSAGES_APP and text.endswith(UNREADABLE)
        with self._db() as db:
            db.execute(
                "INSERT INTO apps_seen (name, seen, last_at) VALUES (?, 1, ?) "
                "ON CONFLICT(name) DO UPDATE SET seen = seen + 1, last_at = excluded.last_at",
                (app, now))
            # Only a delivery with its text counts: a bridge whose messages cannot be
            # read must never silence the desktop copies that can.
            if bridged and text and not unreadable:
                db.execute("INSERT INTO bridges_seen (network, last_at) VALUES (?, ?) "
                           "ON CONFLICT(network) DO UPDATE SET last_at = excluded.last_at",
                           (bridged[0], now))
            elif not bridged and _norm(app) in enabled and self._bridge_live(db, _norm(app), now):
                return None
        prefs = self.prefs()
        on, _draft = self._choice(app, prefs)
        if not (on or self._person(who, prefs)):
            return None
        if not text or unreadable:
            return None
        cinny = str(data.get("cinny") or "")[:500] or None
        with self._db() as db:
            row = db.execute("SELECT id FROM threads WHERE app = ? AND who = ?",
                             (app, who)).fetchone()
            if row is None:
                thread = db.execute(
                    "INSERT INTO threads (app, who, cinny, first_at, last_at) VALUES (?,?,?,?,?)",
                    (app, who, cinny, now, now)).lastrowid
            else:
                thread = row["id"]
                last = db.execute(
                    "SELECT text, at FROM messages WHERE thread = ? AND from_me = 0 "
                    "ORDER BY id DESC LIMIT 1", (thread,)).fetchone()
                if last and last["text"] == text and now - last["at"] < REPEAT_S:
                    return thread
                # A new message reopens a handled conversation, as a fresh wait.
                db.execute(
                    "UPDATE threads SET last_at = ?, cinny = COALESCE(?, cinny), "
                    "first_at = CASE WHEN state = 'waiting' THEN first_at ELSE ? END, "
                    "state = 'waiting', handled_at = NULL, draft_error = NULL, "
                    "draft = CASE WHEN state = 'waiting' THEN draft ELSE NULL END, "
                    "notes = CASE WHEN state = 'waiting' THEN notes ELSE NULL END, "
                    "edited = CASE WHEN state = 'waiting' THEN edited ELSE 0 END "
                    "WHERE id = ?", (now, cinny, now, thread))
            db.execute("INSERT INTO messages (thread, at, text) VALUES (?,?,?)",
                       (thread, now, text))
            db.execute(
                "DELETE FROM messages WHERE thread = ? AND id NOT IN "
                "(SELECT id FROM messages WHERE thread = ? ORDER BY id DESC LIMIT ?)",
                (thread, thread, KEPT_MESSAGES))
        return thread

    # -- drafting ---------------------------------------------------------

    def next_draft(self, collected: bool = False, skip: Iterable[int] = ()) -> dict | None:
        """The oldest waiting thread whose newest message has no draft yet, with how
        many seconds that conversation has been quiet (`quiet_s`). Only an app whose
        Instant draft is on, or with `collected` any app the owner collects; `skip`
        names threads the caller has already had its turn with."""
        prefs = self.prefs()
        with self._db() as db:
            rows = db.execute(
                "SELECT t.id, t.app, t.who, t.drafted_upto, t.last_at, t.cinny, "
                "(SELECT MAX(id) FROM messages WHERE thread = t.id) AS newest "
                "FROM threads t WHERE t.state = 'waiting' AND t.edited = 0 "
                "ORDER BY t.first_at").fetchall()
            for row in rows:
                if not row["newest"] or row["drafted_upto"] >= row["newest"]:
                    continue
                if row["id"] in skip or not self._choice(row["app"], prefs)[0 if collected else 1]:
                    continue
                return {"id": row["id"], "app": row["app"], "who": row["who"],
                        "upto": row["newest"], "quiet_s": self._clock() - row["last_at"],
                        "messages": recent(self._messages(db, row["id"], DRAFT_MESSAGES)),
                        # A Messages chat's route: the gateway reads its history there.
                        "cinny": row["cinny"] or "",
                        "about": self.abouts().get(_about_key(row["who"]), ""),
                        "known": self.known(row["who"])}
        return None

    def draft(self, job: dict, ask: Callable[[str, str], str]) -> None:
        """Ask for one reply and file it, or file why there is none."""
        owner = os.environ.get(OWNER_ENV, "").strip() or None
        notes: list[dict] = []
        try:
            reply, notes = compose(job["app"], job["who"], job["messages"], owner, ask,
                                   job.get("about", ""), job.get("known", ()))
            text = tidy_reply(reply)
            error = None if text else "the local model answered with nothing"
        except (httpx.HTTPError, OSError, KeyError, ValueError, RuntimeError) as exc:
            text, error = "", f"the local model could not be reached: {exc}"
        # Read from the room (`draft_thread`): both sides, the owner's phone replies
        # included, which no notification brought. The card shows this from now on.
        if job.get("from_room"):
            self.save_history(job["id"], job["messages"])
        with self._db() as db:
            # Only if nothing moved meanwhile: an edit or a handled thread wins.
            if error:
                db.execute("UPDATE threads SET drafted_upto = ?, draft_error = ? "
                           "WHERE id = ? AND edited = 0 AND state = 'waiting'",
                           (job["upto"], error, job["id"]))
            else:
                db.execute("UPDATE threads SET drafted_upto = ?, draft = ?, notes = ?, "
                           "draft_error = NULL WHERE id = ? AND edited = 0 AND state = 'waiting'",
                           (job["upto"], text, json.dumps(notes), job["id"]))

    # -- the owner's actions ----------------------------------------------

    def _thread(self, db, thread_id: object) -> sqlite3.Row:
        if not isinstance(thread_id, int) or isinstance(thread_id, bool):
            raise ValueError("an inbox action needs a thread id")
        row = db.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        if row is None:
            raise LookupError(f"no inbox thread {thread_id}")
        return row

    def edit(self, thread_id: object, text: object) -> None:
        if not isinstance(text, str):
            raise ValueError("inbox.draft needs the text")
        with self._db() as db:
            row = self._thread(db, thread_id)
            newest = db.execute("SELECT MAX(id) FROM messages WHERE thread = ?",
                                (row["id"],)).fetchone()[0] or 0
            db.execute("UPDATE threads SET draft = ?, edited = 1, drafted_upto = ?, "
                       "draft_error = NULL WHERE id = ?",
                       (text[:MAX_REPLY], newest, row["id"]))

    def redraft(self, thread_id: object) -> None:
        with self._db() as db:
            row = self._thread(db, thread_id)
            db.execute("UPDATE threads SET edited = 0, drafted_upto = 0, draft_error = NULL, "
                       "state = 'waiting', handled_at = NULL WHERE id = ?", (row["id"],))

    def done(self, thread_id: object, how: object, text: object = None) -> None:
        if how not in ("replied", "dismissed"):
            raise ValueError("inbox.done is 'replied' or 'dismissed'")
        now = self._clock()
        with self._db() as db:
            row = self._thread(db, thread_id)
            reply = text[:MAX_REPLY].strip() if isinstance(text, str) else ""
            if how == "replied" and reply:
                db.execute("INSERT INTO messages (thread, at, text, from_me) VALUES (?,?,?,1)",
                           (row["id"], now, reply))
            db.execute("UPDATE threads SET state = ?, handled_at = ?, replied_text = ?, "
                       "draft = NULL, notes = NULL, edited = 0, draft_error = NULL, "
                       "drafted_upto = "
                       "(SELECT COALESCE(MAX(id), 0) FROM messages WHERE thread = ?) "
                       "WHERE id = ?",
                       (how, now, (reply or None) if how == "replied" else None,
                        row["id"], row["id"]))

    def waiting_rooms(self) -> list[tuple[int, str, float]]:
        """(id, Messages route, last incoming time) of each waiting thread that has a route."""
        with self._db() as db:
            return [(r["id"], r["cinny"], r["last_at"]) for r in db.execute(
                "SELECT id, cinny, last_at FROM threads WHERE state = 'waiting' "
                "AND cinny IS NOT NULL AND cinny != ''")]

    def rooms_since(self, since: float) -> list[tuple[str, str]]:
        """(network, Messages route) of each thread with a route that got an incoming
        message at or after `since`, whatever its state, oldest first."""
        with self._db() as db:
            return [(r["app"], r["cinny"]) for r in db.execute(
                "SELECT app, cinny FROM threads WHERE last_at >= ? "
                "AND cinny IS NOT NULL AND cinny != '' ORDER BY last_at", (since,))]

    def replied_elsewhere(self, thread_id: int, last_at: float, text: str | None = None) -> bool:
        """Close a thread the owner answered in another app, with what he answered (`text`)
        as its reply. Only a thread still waiting and still at the `last_at` the caller
        looked at: a message that arrived since, or an action of his own, wins. True when
        it closed."""
        return self._close(thread_id, last_at, "replied", text)

    def replied_after_reading(self, thread_id: int, last_at: float, text: str) -> bool:
        """A thread reading dismissed, then answered: opening a chat to answer it reads it
        first. Turned into a reply with `text`, only while nothing new arrived. True when
        it changed."""
        with self._db() as db:
            return db.execute(
                "UPDATE threads SET state = 'replied', replied_text = ? "
                "WHERE id = ? AND state = 'dismissed' AND last_at = ?",
                (text[:MAX_REPLY], thread_id, last_at)).rowcount == 1

    def dismissed_rooms(self) -> list[tuple[int, str, float]]:
        """(id, Messages route, last incoming time) of each thread dismissed in the days
        the page lists as handled: an answer sent after reading can still land on it."""
        cutoff = self._clock() - HANDLED_DAYS * 86400
        with self._db() as db:
            return [(r["id"], r["cinny"], r["last_at"]) for r in db.execute(
                "SELECT id, cinny, last_at FROM threads WHERE state = 'dismissed' "
                "AND handled_at >= ? AND cinny IS NOT NULL AND cinny != ''", (cutoff,))]

    def save_history(self, thread_id: int, messages: list[dict]) -> bool:
        """Keep the room's newest messages, both sides, for the card. True when they
        changed, so a look that found nothing new pushes nothing to the page."""
        kept = json.dumps(messages[-CONTEXT_MESSAGES:])
        with self._db() as db:
            return db.execute(
                "UPDATE threads SET history = ? WHERE id = ? AND history IS NOT ?",
                (kept, thread_id, kept)).rowcount == 1

    def read_elsewhere(self, rooms: Iterable[str]) -> int:
        """Dismiss each waiting thread whose room the owner has read (`rooms`). Dismissed,
        not replied: he saw it and said nothing, and the page shows the state by name."""
        rooms = set(rooms)
        return sum(self._close(thread, last_at, "dismissed")
                   for thread, path, last_at in self.waiting_rooms()
                   if matrix_notify.room_of(path) in rooms)

    def _close(self, thread_id: int, last_at: float, state: str,
               reply: str | None = None) -> bool:
        with self._db() as db:
            return db.execute(
                "UPDATE threads SET state = ?, handled_at = ?, replied_text = ?, "
                "draft = NULL, notes = NULL, edited = 0, draft_error = NULL, drafted_upto = "
                "(SELECT COALESCE(MAX(id), 0) FROM messages WHERE thread = ?) "
                "WHERE id = ? AND state = 'waiting' AND last_at = ?",
                (state, self._clock(), reply[:MAX_REPLY] if reply else None,
                 thread_id, thread_id, last_at)).rowcount == 1

    def reopen(self, thread_id: object) -> None:
        """Back to waiting, drafted again, unless the last word was the owner's own
        reply: a draft answering himself would be no use."""
        with self._db() as db:
            row = self._thread(db, thread_id)
            last = db.execute("SELECT from_me FROM messages WHERE thread = ? "
                              "ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
            # An answer from his phone is no message here, but it is the card's reply.
            redraft = not (last and last["from_me"]) and not row["replied_text"]
            db.execute("UPDATE threads SET state = 'waiting', handled_at = NULL, first_at = ?, "
                       "drafted_upto = CASE WHEN ? THEN 0 ELSE drafted_upto END WHERE id = ?",
                       (self._clock(), redraft, row["id"]))

    def save_prefs(self, apps: object, people: object, read_clears: object = None,
                   tab_count: object = None) -> None:
        if not isinstance(apps, list) or not isinstance(people, list):
            raise ValueError("inbox.prefs needs apps and people lists")
        chosen = {}
        for app in apps:
            if isinstance(app, dict) and isinstance(app.get("name"), str) and app["name"].strip():
                chosen[app["name"].strip()[:MAX_PERSON]] = {
                    "on": app.get("on") is True, "draft": app.get("draft") is True}
        names = []
        for person in people:
            if isinstance(person, str) and person.strip() and person.strip() not in names:
                names.append(person.strip()[:MAX_PERSON])
        path = self._prefs_path()
        with statefile.locked(path):
            kept = self.prefs()
            statefile.write_json(path, {
                "apps": chosen, "people": names[:MAX_PEOPLE],
                "read_clears": (read_clears if isinstance(read_clears, bool)
                                else kept["read_clears"]),
                "tab_count": (tab_count if isinstance(tab_count, bool)
                              else kept["tab_count"])}, indent=2)

    def route_wanted(self, thread_id: object) -> tuple[str, str] | None:
        """(network key, chat name) for a card a desktop app raised for a network
        whose bridge is enabled, while it has no Messages chat yet: the chat to look
        up (`matrix_notify.find_chat`) so it opens in Messages, not the desktop app."""
        with self._db() as db:
            row = self._thread(db, thread_id)
        key = _norm(row["app"])
        if row["cinny"] or key not in enabled_bridges():
            return None
        return key, row["who"]

    def set_route(self, thread_id: object, path: str) -> None:
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("a Messages route starts with /")
        with self._db() as db:
            row = self._thread(db, thread_id)
            db.execute("UPDATE threads SET cinny = ? WHERE id = ?", (path[:500], row["id"]))

    def target(self, thread_id: object) -> dict:
        """Where the app of a thread opens: the Messages view, or a desktop entry."""
        with self._db() as db:
            row = self._thread(db, thread_id)
        if row["app"] == MESSAGES_APP or row["cinny"]:
            return {"kind": "messages", "cinny": row["cinny"] or ""}
        found = match_app(row["app"], self.installed())
        return {"kind": "desktop", "desktop": found.desktop_id} if found else {"kind": None}

    def open_app(self, thread_id: object) -> dict:
        """Bring the thread's app up on the desktop. The id comes from the scan,
        never from the page, so nothing the page sends can launch anything else."""
        where = self.target(thread_id)
        if where["kind"] != "desktop":
            return {"ok": False, "how": where["kind"],
                    "error": None if where["kind"] else "no installed app matches this one"}
        env = {**os.environ, **_desktop_env()}
        done = subprocess.run(["gtk-launch", where["desktop"].removesuffix(".desktop")],
                              env=env, capture_output=True, text=True, timeout=15, check=False)
        if done.returncode:
            return {"ok": False, "how": "desktop",
                    "error": done.stderr.strip() or f"gtk-launch exited {done.returncode}"}
        return {"ok": True, "how": "desktop"}

    # -- reading ----------------------------------------------------------

    def _messages(self, db, thread_id: int, limit: int) -> list[dict]:
        rows = db.execute("SELECT at, text, from_me FROM messages WHERE thread = ? "
                          "ORDER BY id DESC LIMIT ?", (thread_id, limit)).fetchall()
        return [{"at": r["at"], "text": r["text"], **({"from_me": True} if r["from_me"] else {})}
                for r in reversed(rows)]

    def waiting_count(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM threads WHERE state = 'waiting'").fetchone()[0]

    def forget_old(self) -> None:
        cutoff = self._clock() - FORGET_DAYS * 86400
        with self._db() as db:
            db.execute("DELETE FROM threads WHERE state != 'waiting' AND handled_at < ?", (cutoff,))

    def view(self, draft_enabled: bool = True) -> dict:
        prefs = self.prefs()
        notes = self.abouts()
        now = self._clock()
        self.forget_old()
        with self._db() as db:
            waiting = db.execute("SELECT * FROM threads WHERE state = 'waiting'").fetchall()
            handled = db.execute(
                "SELECT * FROM threads WHERE state != 'waiting' AND handled_at >= ? "
                "ORDER BY handled_at DESC LIMIT ?",
                (now - HANDLED_DAYS * 86400, HANDLED_SHOWN)).fetchall()
            seen = {r["name"]: r for r in db.execute("SELECT * FROM apps_seen")}
            threads = []
            for row in [*waiting, *handled]:
                messages = shown(row["history"], self._messages(db, row["id"], CONTEXT_MESSAGES))
                newest = db.execute("SELECT MAX(id) FROM messages WHERE thread = ?",
                                    (row["id"],)).fetchone()[0] or 0
                draft_on = self._choice(row["app"], prefs)[1]
                is_waiting = row["state"] == "waiting"
                threads.append({
                    "id": row["id"], "app": row["app"], "who": row["who"], "state": row["state"],
                    "priority": self._person(row["who"], prefs),
                    "about": notes.get(_about_key(row["who"]), ""),
                    "known": self.known(row["who"]) if is_waiting else [],
                    "messages": messages, "draft": row["draft"],
                    "notes": json.loads(row["notes"]) if row["notes"] else [],
                    "drafting": bool(is_waiting and draft_on and draft_enabled
                                     and not row["edited"] and row["drafted_upto"] < newest),
                    "edited": bool(row["edited"]), "draft_error": row["draft_error"],
                    "stale": bool(is_waiting and row["edited"] and row["drafted_upto"] < newest),
                    "replied_text": row["replied_text"],
                    "first_at": row["first_at"], "last_at": row["last_at"],
                    "open": self._open_of(row)})
        threads[:len(waiting)] = sorted(threads[:len(waiting)],
                                        key=lambda t: (not t["priority"], t["first_at"]))
        return {"waiting": len(waiting), "threads": threads,
                "apps": self._apps(prefs, seen), "people": prefs["people"],
                "read_clears": prefs["read_clears"], "tab_count": prefs["tab_count"],
                "draft_enabled": draft_enabled}

    def _open_of(self, row) -> dict:
        if row["app"] == MESSAGES_APP or row["cinny"]:
            return {"kind": "messages", "cinny": row["cinny"] or ""}
        return {"kind": "desktop" if match_app(row["app"], self.installed()) else None}

    def _apps(self, prefs: dict, seen: dict) -> list[dict]:
        installed = self.installed()
        names: dict[str, None] = {}
        for app in installed:
            if app.messaging:
                names[app.name] = None
        for name in [*seen, *prefs["apps"]]:
            entry = match_app(name, installed)
            # A seen app that is an installed one is listed once, under the name it notifies with.
            if entry and entry.name in names and entry.name != name:
                del names[entry.name]
            names[name] = None
        rows = []
        for name in names:
            on, draft = self._choice(name, prefs)
            hit = seen.get(name)
            rows.append({"name": name, "on": on, "draft": draft,
                         "installed": match_app(name, installed) is not None,
                         "messaging": self._messaging(name),
                         "seen": hit["seen"] if hit else 0,
                         "last_at": hit["last_at"] if hit else None})
        return sorted(rows, key=lambda a: (not a["messaging"], not a["on"], a["name"].lower()))

    def morning(self) -> dict:
        """What the Morning page lists: the waiting threads, oldest first."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM threads WHERE state = 'waiting' "
                              "ORDER BY first_at").fetchall()
            out = []
            for row in rows[:MORNING_SHOWN]:
                last = self._messages(db, row["id"], 1)
                preview = last[0]["text"].replace("\n", " ") if last else ""
                out.append({"id": row["id"], "app": row["app"], "who": row["who"],
                            "since": row["first_at"], "preview": preview[:PREVIEW_CHARS]})
        return {"waiting": len(rows), "threads": out}

"""Every file this box is governed by, in one place behind the face.

Clicking the avatar used to open the constitution alone. It is the top of the
prompt, but it is not the whole of what runs here: the user model beside it,
the `CLAUDE.md` files a coding agent loads before it touches anything, and the
documents that say how the composition is put together. All of them are read
by something on this box every day, and none of them were reachable without a
terminal.

Two things shape what this module is:

  - **A fixed manifest, never a path from the page.** The reader asks for an
    `id`; the path is looked up here. A page that can name its own file is a
    file-read primitive on the whole disk, which is the mistake `notes.py`
    spends its containment check avoiding — a manifest does not have the
    problem to solve.
  - **Every entry is editable; only the prompt's own files are guarded.**
    `SOUL.md` and `USER.md` are the composition's identity and save through
    the guard the face already used: refused over the prompt's cap, checked
    for audience tags, and followed by a rewrite of the per-audience personas.
    Everything else (the `CLAUDE.md` files, the documentation) is written as
    typed, bounded only by `MAX_BYTES`. A save is committed on the checkout's
    current branch with a pathspec, so a peer's unstaged work is never swept in
    and `machine/sync/git_sync.py`, which skips any dirty checkout, carries it
    to the owner's other laptop. A failed commit never undoes the save: the
    result says why it was not committed. Nothing here pushes. `SOUL.md` and
    `USER.md` are gitignored on purpose (they describe one person) and so stay
    on the box, reported as not committed.

The three tabs are the order a person reaches for them: the step-by-step
guides first (How-to), then how the composition is put together
(Documentation), and last what an agent is handed (Instructions).
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from surface.pronis_env import env as read_env

from . import (
    addon_seam,
    desktop,
    facts,
    lexicon,
    mail_picks,
    memory_pages,
    prospects,
    soul,
    statefile,
)
from .name import NAME

logger = logging.getLogger(__name__)

#: `[system_prompt] user_max_chars` in `~/.openjarvis/config.toml`, restated
#: for the same reason `soul.MAX_CHARS` is: past it the engine cuts the middle
#: out of the user model on every turn and nothing downstream can tell.
USER_MAX_CHARS = 3000

#: Anything larger than this is not a governing document, and the reader is
#: the wrong tool for it either way.
MAX_BYTES = 512 * 1024
#: How many replaced versions of one entry a box keeps (`_keep_previous`).
KEPT_VERSIONS = 50

HOW_TO = "how-to"
DOCUMENTATION = "documentation"
INSTRUCTIONS = "instructions"
MEMORY = "memory"


class LibraryError(LookupError):
    """No such entry, or the text offered for it is not a save."""


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    blurb: str
    relative: str
    tab: str
    group: str
    #: The prompt's cap for a file this box runs on; 0 for one it does not.
    max_chars: int = 0
    #: "markdown" for a file the reader renders as prose, "html" for a page
    #: written as an HTML fragment the reader builds into its own DOM
    #: (cockpit/docpage.js), "blueprint" for the blueprint's data, which
    #: cockpit/blueprint.js draws, "text" for a config file that opens straight
    #: into the editor as its source.
    kind: str = "markdown"
    #: The background job (`background/jobs.toml` id) this file configures, so
    #: the jobs panel can open it from that job's row.
    job: str = ""
    #: The cockpit panels (`data-surface` names) this document explains; each
    #: one gets a button on its heading that opens it (cockpit/app.js).
    panels: tuple[str, ...] = ()
    #: True for a note in the vault's prospecting folder (`prospects.folder()`):
    #: `relative` is then inside it, and a save is never committed.
    prospect: bool = False
    #: The heading whose bullets the job's row shows; "" for the whole note.
    focus: str = ""
    #: The id of the main page ("hub") that links this one: the library lists
    #: only pages without one, while a panel's `?` still opens this page itself.
    hub: str = ""
    #: True for a page the Marketplace's Blueprint tab draws: it is readable and asked about
    #: by id (`read`, `ask`), but the library does not list it.
    hidden: bool = False
    #: The enabled addon whose manifest (`[[pages]]`) brought this page; `relative` is then absolute.
    addon: str = ""


_AGENT = "Coding agents run on"
_SELF = "This box runs on"
_DOCS = "How it is put together"
_HUBS = "By subject"
_START = "Start here"
_CONNECT = "Connect your accounts"
_KEEP = "Keep it running"
_SHARE = "Share it"
_BUILD = "Build on it"
_PROSPECTING = "Prospecting reads"

MANIFEST: tuple[Entry, ...] = (
    Entry("soul", "SOUL.md", "The constitution — every prompt starts here",
          "machine/alignment/proposals/SOUL.md", INSTRUCTIONS, _SELF, soul.MAX_CHARS),
    Entry("user", "USER.md", "Who the box is working for",
          "machine/alignment/proposals/USER.md", INSTRUCTIONS, _SELF, USER_MAX_CHARS),
    # Outside the composition root (batman's file): `path_of` asks `prospects.why_path()`.
    Entry("why", "WHY.md", "What the work is for, in order — the morning and the week read it",
          "", INSTRUCTIONS, _SELF),
    # Outside the composition root: `path_of` asks `facts.path()` for it.
    Entry("facts", "Remembered facts", "What the agent remembers — recalled into every prompt",
          "", INSTRUCTIONS, _SELF, kind="text"),
    # The vault notes the prospects addon's jobs are steered by (its docs/prospects.md). Core lists
    # them only when they exist, so a box without the addon shows none.
    Entry("prospect-interests", "What you're into",
          "Into and Not into: every prospecting job reads it",
          "Profile/interests.md", INSTRUCTIONS, _PROSPECTING, job="prospect-event",
          prospect=True, focus="Into"),
    # The sites themselves are the Prospects page's Sources tab; this note holds the rules.
    Entry("prospect-events", "What events are for",
          "The rules for events; the sites to fetch are on the Prospects page",
          "Profile/events.md", INSTRUCTIONS, _PROSPECTING, prospect=True),
    Entry("prospect-variety", "What varies life",
          "Unusual outings to look for beside your interests",
          "Profile/variety.md", INSTRUCTIONS, _PROSPECTING, prospect=True),
    Entry("prospect-feeds", "RSS feeds", "One feed per line, read every day",
          "Profile/feeds.md", INSTRUCTIONS, _PROSPECTING, job="prospect-news", prospect=True),
    Entry("prospect-news", "What news is for", "The topics and tools the news grader watches",
          "Profile/news.md", INSTRUCTIONS, _PROSPECTING, prospect=True),
    Entry("prospect-ranking", "How each feed scores", "Rewritten by prospect-news after every run",
          "Feeds.md", INSTRUCTIONS, _PROSPECTING, prospect=True),
    # Beside the profile notes, though it steers the Morning page's mail (addons/morning/morning/mail_rank.py).
    Entry("mail-criteria", "What mail matters", "What the morning job rates as Important mail",
          "Profile/mail.md", INSTRUCTIONS, _PROSPECTING, job="morning-brief", prospect=True),
    Entry("claude", "CLAUDE.md", "The composition — true in every repo here",
          "CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("engineering", "ENGINEERING.md", "The rulebook as every coding agent applies it",
          "machine/alignment/ENGINEERING.md", INSTRUCTIONS, _AGENT),
    Entry("claude-surface", "surface", "The window, the orb and the cockpit",
          "surface/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-context", "context", "The proxy, the memory tiers, the cloud fence",
          "context/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-voice", "voice", "Listening and speaking",
          "voice/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-research", "research", "The research lane and its plugin",
          "research/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-machine", "machine", "Install, policy, contracts",
          "machine/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-background", "background", "Unattended runs and the judge",
          "background/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-engine", "EvolveJarvis", "The engine fork",
          "engine/CLAUDE.md", INSTRUCTIONS, _AGENT),
    # The hubs: one short page per subject, linking its sub pages (`hub=` below); the box first, where a newcomer starts.
    Entry("the-box", "The box", "Start here: setting it up, the surface, what it records, and the guides for when it breaks",
          "docs/the-box.md", DOCUMENTATION, _HUBS),
    Entry("messaging", "Messaging and mail",
          "Your chats, chat between boxes, @jarvis, the Inbox, mail and notifications",
          "docs/messaging.md", DOCUMENTATION, _HUBS),
    Entry("talk-and-models", "Talk and models",
          "The conversation, the models that answer it, sharing them, and research",
          "docs/talk-and-models.md", DOCUMENTATION, _HUBS),
    Entry("memory-and-learning", "Memory and learning",
          "What the box remembers, what it teaches itself, and what it does while you are away",
          "docs/memory-and-learning.md", DOCUMENTATION, _HUBS),
    Entry("agents-and-coding", "Agents and coding",
          "The coding lane, the terminal, the run ledger, and what an agent may do",
          "docs/agents-and-coding.md", DOCUMENTATION, _HUBS),
    Entry("your-day", "Your day", "The Morning page, prospecting, and the jobs that run on a schedule",
          "docs/your-day.md", DOCUMENTATION, _HUBS),
    Entry("readme", "README.md", f"What {NAME} is",
          "README.md", DOCUMENTATION, _DOCS),
    Entry("system", "SYSTEM.md", "The processes and what each one owns",
          "SYSTEM.md", DOCUMENTATION, _DOCS, panels=("composition",)),
    Entry("rules", "RULES.md", "Repos, ports, gates and hard stops",
          "RULES.md", DOCUMENTATION, _DOCS),
    Entry("where", "WHERE.md", "What each directory owns, where knowledge goes",
          "WHERE.md", DOCUMENTATION, _DOCS),
    Entry("decisions", "DECISIONS.md", "Every decision, with what it cost",
          "DECISIONS.md", DOCUMENTATION, _DOCS),
    Entry("surface", "The surface", "The window, the cockpit, the gateway and what they reach",
          "docs/surface.md", DOCUMENTATION, _DOCS, panels=("panels", "page"), hub="the-box"),
    Entry("lexicon", "Lexicon", f"The words {NAME} uses in its own sense, each defined",
          "docs/lexicon.md", DOCUMENTATION, _DOCS, hub="the-box"),
    Entry("memory-use", f"What {NAME} costs in RAM", "What each part uses, what was fixed, and how to measure it",
          "docs/memory-use.md", DOCUMENTATION, _DOCS, hub="the-box"),
    Entry("marketplace", "The Marketplace", "Browse addons, companion apps and the blueprint; switch and install",
          "docs/marketplace.md", DOCUMENTATION, _DOCS, panels=("marketplace",), hub="the-box"),
    Entry("addons", "Writing an addon", "The manifest, the blueprint slots, the guards, testing and the catalogue row",
          "docs/addons.md", DOCUMENTATION, _DOCS, hub="the-box"),
    Entry("coding-lane", "The coding lane", "Plan, execute on a local model, judge, record",
          "docs/coding-lane.md", DOCUMENTATION, _DOCS, hub="agents-and-coding"),
    Entry("local-coding-bench", "What a local model can code",
          "Measured: tests written first are what lets the local model fix real code",
          "docs/research/2026-11-local-coding-bench.md", DOCUMENTATION, _DOCS, hub="agents-and-coding"),
    Entry("pbr-greenfield", "A program from nothing on a local model",
          "Measured: a C++ and Vulkan demo asked of the local model in an empty folder",
          "docs/research/2026-12-02-pbr-greenfield-harnesses.md", DOCUMENTATION, _DOCS, hub="agents-and-coding"),
    Entry("routing-battery", "Which local model should take which turn",
          "Measured: a dedicated sorter, general models from 0.8B to 9B, and Lucy on searches",
          "docs/research/2026-12-12-routing-battery-results.md", DOCUMENTATION, _DOCS, hub="agents-and-coding"),
    Entry("run-ledger", "The run ledger", "What ran, whether it finished, and what it cost",
          "docs/run-ledger.md", DOCUMENTATION, _DOCS, panels=("ledger",), hub="agents-and-coding"),
    Entry("terminal", "The terminal", "Launchers, tabs that outlive restarts, own commands",
          "docs/terminal.md", DOCUMENTATION, _DOCS, panels=("terminal", "history"), hub="agents-and-coding"),
    Entry("dreaming", "Dreaming", "What the box does while you are away, and where it puts it",
          "docs/dreaming.md", DOCUMENTATION, _DOCS, hub="memory-and-learning"),
    Entry("background", "Background jobs", "Everything the box runs on a schedule, and adding your own",
          "docs/background.md", DOCUMENTATION, _DOCS, panels=("jobs",), hub="your-day"),
    Entry("talk", "Talk", "The conversation, and the past ones you can go back to",
          "docs/talk.md", DOCUMENTATION, _DOCS, panels=("talk",), hub="talk-and-models"),
    Entry("trust", "Trust, approvals and spending", "What the dial allows, what asks, what costs",
          "docs/trust.md", DOCUMENTATION, _DOCS,
          panels=("trust", "gate", "approvals"), hub="agents-and-coding"),
    Entry("sharing", "Sharing", "Lend your model to friends, and use the ones they lend you",
          "docs/sharing.md", DOCUMENTATION, _DOCS, panels=("sharing",), hub="talk-and-models"),
    Entry("mail", "Mail", "Where the morning's mail comes from and how the mail that matters is picked",
          "docs/mail.md", DOCUMENTATION, _DOCS, panels=("mail",), hub="messaging"),
    Entry("memory", "Memory", "What the box remembers, where, and how to correct it",
          "docs/memory.md", DOCUMENTATION, _DOCS, panels=("memory", "knowledge", "vault"), hub="memory-and-learning"),
    Entry("morning", "The Morning page", "The start of the day and its end: mail, journal, review",
          "docs/morning.md", DOCUMENTATION, _DOCS, panels=("dawn", "agenda", "day"), hub="your-day"),
    Entry("inbox", "The Inbox", "The apps and people that matter, and replies drafted for you",
          "docs/inbox.md", DOCUMENTATION, _DOCS, panels=("inbox",), hub="messaging"),
    Entry("calendars", "Calendars", "The links under the clock, the drawer's Calendar tab and mirroring one calendar into another",
          "docs/calendars.md", DOCUMENTATION, _DOCS, hub="your-day"),
    Entry("local-model", "Small questions, then one answer",
          "How the local model writes from several sources: stages, then one call",
          "docs/local-model.md", DOCUMENTATION, _DOCS, hub="talk-and-models"),
    Entry("models", "Choosing the model", "Which model each job and tile uses, and the local one",
          "docs/models.md", DOCUMENTATION, _DOCS, panels=("model",), hub="talk-and-models"),
    Entry("learning", "Learning a capability",
          "How the box teaches itself something it cannot do yet",
          "docs/learning.md", DOCUMENTATION, _DOCS, hub="memory-and-learning"),
    Entry("desktop-senses", "Desktop senses", "How this computer is doing, the alerts about it, and what it noticed on your desktop",
          "docs/desktop-senses.md", DOCUMENTATION, _DOCS, panels=("senses",), hub="the-box"),
    Entry("records", "What the box records about itself",
          "Gateway runs, model calls, audit, replay, agents",
          "docs/records.md", DOCUMENTATION, _DOCS,
          panels=("gateway", "thread", "calls", "audit", "trail", "replay",
                  "managed"), hub="the-box"),
    Entry("notifications", "Notifications", "Which one stays on screen, and what a click opens",
          "docs/notifications.md", DOCUMENTATION, _DOCS, panels=("activity",), hub="messaging"),
    # Last: how people work on the composition together, read once the parts above are known.
    Entry("collaborating", "CONTRIBUTING.md", "How a change lands, and the current state for anyone building on it or running their own box",
          "CONTRIBUTING.md", DOCUMENTATION, _DOCS),
    # The How-to tab in the order a newcomer needs them: what it is and a running box, then
    # their accounts, keeping it alive, sharing it, and last building on it.
    Entry("handbook", f"{NAME} — Documentation",
          f"What {NAME} is and why, for someone meeting it for the first time",
          "docs/pronis.html", HOW_TO, _START, kind="html"),
    Entry("first-box", "Your first box", "The tutorial: from a fresh account to a working box",
          "docs/tutorials/first-box.md", HOW_TO, _START),
    Entry("vm", "Run it in a virtual machine",
          "A Linux guest on any host, Mac included, with the cockpit in the host's browser",
          "docs/how-to/run-in-a-vm.md", HOW_TO, _START),
    Entry("connect-google", "Connect your Google account",
          "The owner's Google app or your own, signing in, the 7-day limit",
          "docs/how-to/connect-google.md", HOW_TO, _CONNECT),
    Entry("get-to-know", "Get to know this computer",
          "What your agent looks at first, what it never changes without a yes, and what it sees of your files",
          "docs/how-to/get-to-know-this-computer.md", HOW_TO, _KEEP),
    Entry("broken", "Find out what is broken", "Status, the doctor, and the failures worth knowing",
          "docs/how-to/find-out-what-is-broken.md", HOW_TO, _KEEP,
          panels=("system",)),
    Entry("backup", "Back up and restore", "What to save, how to prove it restores, how to delete",
          "docs/how-to/back-up-and-restore.md", HOW_TO, _KEEP),
    Entry("private-send", "Review a private model send",
          "What the approval card on the orb and in the cockpit lets you share",
          "surface/docs/window-options.md", HOW_TO, _SHARE),
    Entry("borrowed-ai", "Borrowed AI, explained",
          "Lending the model to friends and NGO staff, for readers who are not technical",
          "docs/borrowed-ai.html", HOW_TO, _SHARE, kind="html"),
    Entry("guest-guide", "Borrowed AI setup guide",
          "The page a guest follows: Tailscale, the app, the first chat, in English and French",
          "docs/guest-guide.html", HOW_TO, _SHARE, kind="html"),
    Entry("tailscale", "Share it over Tailscale", "The repos on a private git server",
          "docs/how-to/share-over-tailscale.md", HOW_TO, _SHARE),
    Entry("web-access", "How to open your assistant to friends in a browser",
          "A domain, a Google sign-in, and the friends list deciding who gets in",
          "docs/how-to/web-access.md", HOW_TO, _SHARE),
    Entry("pool-laptops", "Pool several laptops into one model",
          "When it pays, keeping the worker private, the two drop-ins",
          "docs/how-to/pool-laptops.md", HOW_TO, _SHARE),
    Entry("blueprint", f"{NAME} — Blueprint", "Every part of the system, what fills it and how to change it",
          "docs/blueprint.json", HOW_TO, _BUILD, kind="blueprint", hidden=True),
    Entry("new-project", "Start a new project with it",
          "An addon or your own project, with the same rules and the local models",
          "docs/how-to/start-a-new-project.md", HOW_TO, _BUILD),
    Entry("coding-agent", "Work on it with a coding agent", "What an agent loads, where it writes",
          "docs/how-to/work-with-a-coding-agent.md", HOW_TO, _BUILD),
    Entry("editor", "Read and edit code with an editor",
          "Open a tab's folder and files in your editor, start agents from Zed",
          "docs/how-to/read-and-edit-code-with-an-editor.md", HOW_TO, _BUILD),
    Entry("panel-text", "Give a panel text from the local model",
          "Declare its stages, run them, keep their notes",
          "docs/how-to/give-a-panel-text-from-the-local-model.md", HOW_TO, _BUILD),
    Entry("clear-model", "Clear a new model for coding",
          "What clearance is, benching a model, the capabilities.json line",
          "docs/how-to/clear-a-new-model.md", HOW_TO, _BUILD),
)

BY_ID = {entry.id: entry for entry in MANIFEST}

#: Where an addon's how-to page sits on the How-to tab.
_FROM_ADDONS = "From your addons"


def addon_entries() -> tuple[Entry, ...]:
    """The pages the enabled addons bring (`[[pages]]` in their addon.toml, listed by
    `addons.py contributions`): an addon's documentation reaches the library only while it is on."""
    try:
        rows = addon_seam.contributions(root()).get("pages", [])
    except addon_seam.AddonSeamError as exc:
        logger.warning("addon pages not listed: %s", exc)
        return ()
    out = []
    for row in rows:
        if row["id"] in BY_ID or any(e.id == row["id"] for e in out):
            logger.warning("addon %s: page id %r is taken, left out", row["addon"], row["id"])
            continue
        out.append(Entry(row["id"], row["title"], row["blurb"], row["file"], row["tab"],
                         _DOCS if row["tab"] == DOCUMENTATION else _FROM_ADDONS,
                         panels=tuple(row["panels"]), hub=row["hub"], addon=row["addon"]))
    return tuple(out)


def entries() -> tuple[Entry, ...]:
    return MANIFEST + addon_entries()


def root() -> Path:
    """The composition root, found from the constitution rather than configured
    twice: `soul.path()` is already the one place that can be pointed elsewhere."""
    return Path(read_env("PRONIS_OS_ROOT") or soul.path().parents[3])


def path_of(entry: Entry) -> Path:
    if entry.prospect:
        return prospects.folder() / entry.relative
    if entry.id == "why":
        return prospects.why_path()
    if entry.addon:
        return Path(entry.relative)
    return facts.path() if entry.id == "facts" else root() / entry.relative


def index() -> dict:
    """The tabs, their groups and the entries that exist on this box.

    A missing file is left out rather than shown broken: a checkout without a
    sidecar is a normal state here, not something the reader should report.
    """
    tabs = []
    listing = entries()
    for tab, title in ((HOW_TO, "How-to"), (DOCUMENTATION, "Documentation"),
                       (INSTRUCTIONS, "Instructions")):
        groups: list[dict] = []
        for entry in listing:
            if entry.tab != tab or entry.hidden or not path_of(entry).is_file():
                continue
            if entry.id == "mail-criteria" and not mail_picks.active():
                continue  # the note outlives the morning addon; it steers nothing while the addon is off
            if not groups or groups[-1]["title"] != entry.group:
                groups.append({"title": entry.group, "entries": []})
            groups[-1]["entries"].append({
                "id": entry.id,
                "title": entry.title,
                "blurb": entry.blurb,
                "editable": not entry.addon,
                "kind": entry.kind,
                "panels": list(entry.panels),
                "hub": entry.hub,
            })
        tabs.append({"id": tab, "title": title, "groups": groups})
    tabs.append({"id": MEMORY, "title": "Memory", "groups": memory_pages.groups()})
    # The words the reader marks with their definition; none when the composition has no lexicon.
    return {"tabs": tabs, "lexicon": lexicon.terms(root() / "docs" / "lexicon.md")}


def _page(call, *args) -> dict:
    """A Memory-tab call (memory_pages.py), its refusals as the library's own."""
    try:
        return call(*args)
    except memory_pages.PageError as exc:
        raise LibraryError(str(exc)) from exc


def _entry(entry_id: object) -> Entry:
    found = BY_ID.get(entry_id) if isinstance(entry_id, str) else None
    if found is None and isinstance(entry_id, str):
        found = next((e for e in addon_entries() if e.id == entry_id), None)
    if found is None:
        raise LibraryError("no such file in the library")
    return found


#: What a link inside a document may open by path: the same kinds `system_map.doc_paths` indexes.
LINKED_SUFFIXES = (".md", ".html")


def _rel(target: Path) -> str | None:
    """The file's path from the composition root, which the reader resolves the
    document's relative links against; None for a file outside it (the vault)."""
    try:
        return target.resolve().relative_to(root().resolve()).as_posix()
    except ValueError:
        return None


def _linked(asked: str) -> dict:
    """A document a link names by path, opened read-only: only a file git tracks
    under the composition root, since that is already published to every box, and
    a gitignored one (USER.md) describes one person."""
    top = root().resolve()
    target = (top / asked).resolve()
    if not target.is_relative_to(top) or target.suffix not in LINKED_SUFFIXES or not target.is_file():
        raise LibraryError("no such file in the library")
    rel = target.relative_to(top).as_posix()
    # SOUL.md and USER.md (the capped entries) stay reachable by their id alone.
    listed = next((e for e in entries() if not e.prospect and not e.max_chars and e.id not in ("why", "facts")
                   and (top / e.relative).resolve() == target), None)
    if listed:
        return read(listed.id)
    # A sidecar is its own repo: ask the one the file sits in.
    if _git(target.parent, "ls-files", "--error-unmatch", "--", target.name).returncode != 0:
        raise LibraryError("no such file in the library")
    if target.stat().st_size > MAX_BYTES:
        raise LibraryError(f"{rel} is too large to show")
    text = target.read_text(encoding="utf-8", errors="replace")
    heading = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), "")
    return {
        "id": rel, "path": str(target), "rel": rel, "title": heading or target.name,
        "text": text, "chars": len(text), "max_chars": 0, "editable": False,
        "kind": "html" if target.suffix == ".html" else "markdown", "drift": False,
    }


def read(entry_id: object) -> dict:
    """One entry's text, and what the reader needs to decide whether to offer
    a Save: its cap, and for the constitution whether the vault has drifted.
    An id the manifest lacks is a link's path (`_linked`), read-only; `memory:<id>` is a page."""
    if isinstance(entry_id, str) and entry_id.startswith(memory_pages.PREFIX):
        return _page(memory_pages.read, entry_id)
    if isinstance(entry_id, str) and entry_id not in BY_ID and entry_id.endswith(LINKED_SUFFIXES):
        return _linked(entry_id)
    entry = _entry(entry_id)
    if entry.id == "soul":
        return {"id": entry.id, "editable": True, **soul.read()}
    target = path_of(entry)
    try:
        if target.stat().st_size > MAX_BYTES:
            raise LibraryError(f"{entry.title} is too large to show")
        text = (facts.read() if entry.id == "facts"
                else target.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        raise LibraryError(f"can't read {entry.title}: {exc}") from exc
    return {
        "id": entry.id,
        "path": str(target),
        "rel": _rel(target),
        "title": entry.title,
        "text": text,
        "chars": len(text),
        "max_chars": entry.max_chars,
        "editable": not entry.addon,
        "kind": entry.kind,
        "drift": False,
        "addons": _hub_addons(entry, target),
    }


def _hub_addons(hub: Entry, target: Path) -> str:
    """The links a hub gets for the enabled addons' pages that name it, as Markdown the
    reader shows under the page; the hub's own file never holds them, so a save cannot keep them."""
    if hub.group != _HUBS:
        return ""
    lines = [f"- [{e.title}]({os.path.relpath(e.relative, target.parent)}): {e.blurb}"
             for e in addon_entries() if e.hub == hub.id and Path(e.relative).is_file()]
    return "\n## From your addons\n\n" + "\n".join(lines) + "\n" if lines else ""


GIT_TIMEOUT_S = 30.0


def _git(top: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "-C", str(top), *args],
        capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False,
    )


def _commit_one(file: Path, title: str) -> tuple[str | None, str]:
    """Commit `file` alone in its repo: (sha, "") or (None, why not)."""
    top = _git(file.parent, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        return None, f"{file.name} is in no git repo"
    top_dir = Path(top.stdout.strip())
    if _git(top_dir, "ls-files", "--error-unmatch", "--", str(file)).returncode != 0:
        return None, f"{file.name} is not tracked by git"
    if _git(top_dir, "symbolic-ref", "-q", "HEAD").returncode != 0:
        return None, f"{top_dir.name} is on a detached HEAD"
    if not _git(top_dir, "status", "--porcelain", "--", str(file)).stdout.strip():
        return None, "unchanged"
    done = _git(top_dir, "commit", "-m", f"library: save {title} from the cockpit",
                "--", str(file))
    if done.returncode != 0:
        return None, (done.stderr.strip() or done.stdout.strip() or "git commit failed")
    return _git(top_dir, "rev-parse", "HEAD").stdout.strip(), ""


def _keep_previous(entry: Entry, target: Path, text: str) -> None:
    """Copy what a save is about to replace into the state folder: USER.md and SOUL.md are in
    no git history, and a test fixture once overwrote the owner's USER.md for good (2026-12-04)."""
    try:
        before = target.read_text(encoding="utf-8")
    except OSError:
        return
    if before == text:
        return
    base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser()
    folder = base / "pronis" / "library-history" / entry.id
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + f"-{time.time_ns() % 10**9:09d}"
    tmp = folder / f".{stamp}.tmp"
    tmp.write_text(before, encoding="utf-8")
    tmp.replace(folder / f"{stamp}{target.suffix}")
    for old in sorted(folder.glob(f"*{target.suffix}"))[:-KEPT_VERSIONS]:
        old.unlink()


def commit_saved(files: list[Path], title: str) -> dict:
    """Commit what a save wrote; the save already stands whatever this says."""
    shas: list[str] = []
    reasons: list[str] = []
    for file in files:
        try:
            sha, why = _commit_one(file, title)
        except (OSError, subprocess.SubprocessError) as exc:
            sha, why = None, f"git could not run: {exc}"
        if sha:
            shas.append(sha)
        elif why and why not in reasons:
            reasons.append(why)
    return {"commit": shas[0] if shas else None,
            "not_committed": "; ".join(reasons)}


def write(entry_id: object, text: object, base: object = None) -> dict:
    """Save one entry and commit it; a file the prompt reads gets the
    constitution's guard. `base` is the text the editor opened with, which only
    the fact store and the memory pages use: another writer changes them while the editor is open."""
    if isinstance(entry_id, str) and entry_id.startswith(memory_pages.PREFIX):
        return _page(memory_pages.write, entry_id, text, base)
    entry = _entry(entry_id)
    if entry.addon:
        raise LibraryError(f"{entry.title} comes with its addon and is changed in the addon's repository")
    if entry.id == "facts":
        if not isinstance(text, str) or not isinstance(base, str):
            raise LibraryError("a facts save carries the text it was edited from")
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise LibraryError(f"{entry.title} is over {MAX_BYTES} bytes")
        if not path_of(entry).is_file():
            raise LibraryError(f"{entry.title} is not on this box")
        facts.write(text, base)
        # Not in any repo: the store belongs to this box's engine.
        return {**read(entry.id), "commit": None, "not_committed": ""}
    if entry.id == "soul":
        if isinstance(text, str):
            _keep_previous(entry, soul.path(), text)
        saved = {"id": entry.id, "editable": True, **soul.write(text)}
        # `soul.write` also mirrors the rulebook into the vault note.
        mirror = soul.notes.root() / soul.RULEBOOK_NOTE
        return {**saved, **commit_saved([soul.path(), mirror], entry.title)}
    if not isinstance(text, str) or not text.strip():
        raise LibraryError(f"an empty {entry.title} is not a save")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise LibraryError(f"{entry.title} is over {MAX_BYTES} bytes")
    if entry.max_chars:
        if len(text) > entry.max_chars:
            raise LibraryError(
                f"{len(text)} chars is over the prompt's {entry.max_chars} — the "
                "middle would be truncated out of every turn"
            )
        soul.check(text)  # refuses before anything reaches disk
    target = path_of(entry)
    if not target.is_file():
        # The index leaves a missing file out; a save must not create one.
        raise LibraryError(f"{entry.title} is not on this box")
    _keep_previous(entry, target, text)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)
    result = read(entry.id)
    if entry.max_chars:
        result["personas"] = soul.compose()  # lands in ~/.openjarvis, outside any repo
    if entry.prospect or entry.id == "why":
        # The vault is the owner's, synced by Obsidian rather than git; WHY.md is in no repo.
        return {**result, "commit": None, "not_committed": ""}
    return {**result, **commit_saved([target], entry.title)}


ASK_MAX_BYTES = 256 * 1024

#: The kinds drawn as a page rather than as prose: only they may ask or be shared.
PAGE_KINDS = ("html", "blueprint")

#: A shared page inlines its styles and, for the blueprint, its code and data;
#: the largest today is about 400 KB, so this only stops a runaway page.
SHARE_MAX_BYTES = 4 * 1024 * 1024


def asks_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "pronis" / "asks"


def ask(entry_id: object, text: object) -> dict:
    """Save what a page wants an agent to read, and the line that hands it over.

    A page in the reader runs in an opaque-origin frame and cannot write a file;
    the agent's prefill is one capped line (`tmux.PREFILL_MAX`), too short for a
    selection. So the page sends its Markdown here, the file gets a name chosen
    here under `asks_dir()`, and the prefill only names it. Only a page entry
    (`PAGE_KINDS`) may ask."""
    entry = _entry(entry_id)
    if entry.kind not in PAGE_KINDS:
        raise LibraryError(f"{entry.title} is not a page that can ask")
    if not isinstance(text, str) or not text.strip():
        raise LibraryError("an empty ask")
    if len(text.encode("utf-8")) > ASK_MAX_BYTES:
        raise LibraryError(f"the ask is over {ASK_MAX_BYTES} bytes")
    target = asks_dir() / f"{entry.id}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    statefile.write_text(target, text)
    return {"id": entry.id, "path": str(target),
            "prompt": f"Read {target} and answer the question at its top."}


def downloads_dir() -> Path:
    """The desktop's download folder (`XDG_DOWNLOAD_DIR` in `user-dirs.dirs`), else ~/Downloads."""
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        match = re.search(r'^XDG_DOWNLOAD_DIR="([^"]+)"', config.read_text(encoding="utf-8"), re.M)
    except (OSError, UnicodeDecodeError):
        match = None
    if match:
        found = Path(match.group(1).replace("$HOME", str(home)))
        # The spec allows only $HOME-relative or absolute paths; $HOME alone means "not set".
        if found.is_absolute() and found != home:
            return found
    return home / "Downloads"


def share(entry_id: object, html: object) -> dict:
    """Save a standalone copy of a page, for the owner to send to someone.

    The cockpit builds the file (cockpit/share.js): the page as it stands, with
    the theme's colours and, for the blueprint, the current selection. The page
    window cannot download, so the file is written here, under a name chosen
    here, in the download folder; nothing is published. Only a page entry
    (`PAGE_KINDS`) may be shared."""
    entry = _entry(entry_id)
    if entry.kind not in PAGE_KINDS:
        raise LibraryError(f"{entry.title} is not a page that can be shared")
    if not isinstance(html, str) or not html.lstrip().lower().startswith("<!doctype html>"):
        raise LibraryError("a shared page must be a whole HTML document")
    if len(html.encode("utf-8")) > SHARE_MAX_BYTES:
        raise LibraryError(f"the page is over {SHARE_MAX_BYTES} bytes")
    target = downloads_dir() / f"{NAME.lower()}-{entry.id}-{time.strftime('%Y%m%d-%H%M%S')}.html"
    statefile.write_text(target, html)
    return {"id": entry.id, "path": str(target)}


def reveal_downloads() -> dict:
    """Open the download folder on the desktop, where `share` puts a page."""
    folder = downloads_dir()
    try:
        desktop.launch(["xdg-open", str(folder)])
    except RuntimeError as exc:
        raise LibraryError(f"can't open {folder}: {exc}") from exc
    return {"path": str(folder)}


def job_config(job_id: str) -> dict | None:
    """The file a background job is configured by, for that job's row: its
    library id to open it with, and the list under the note's focus heading.

    None when no entry names the job or its file is not on this box. A file
    that cannot be read still names itself, with no focus, so the row keeps
    its way to the file that needs fixing.
    """
    entry = next((e for e in MANIFEST if e.job == job_id), None)
    if entry is None or not path_of(entry).is_file():
        return None
    try:
        text = path_of(entry).read_text(encoding="utf-8")
        focus = _bullets(text, entry.focus)
    except (OSError, UnicodeDecodeError):
        focus = None
    if not isinstance(focus, list):
        focus = []
    return {"id": entry.id, "title": entry.title, "focus": [str(f) for f in focus]}


#: Enough of a note's list to recognise it on a job's row.
FOCUS_ITEMS = 8


def _bullets(text: str, heading: str) -> list[str]:
    """The `- ` lines under `## heading` (the whole note when it is ""), each
    cut to its site's host or its first clause. Frontmatter lists are not the note's."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    if heading:
        match = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^#{{1,2}}\s|\Z)",
                          text, re.M | re.S)
        text = match.group(1) if match else ""
    out = []
    for line in re.findall(r"^\s*[-*]\s+(.+)$", text, re.M):
        url = re.search(r"https?://([^/\s]+)", line)
        out.append(url.group(1).removeprefix("www.") if url
                   else re.split(r" — |: ", line.strip("*_ "), maxsplit=1)[0][:40])
    return out[:FOCUS_ITEMS]


__all__ = ["MANIFEST", "Entry", "LibraryError", "index", "job_config", "read", "reveal_downloads",
           "root", "share", "write"]

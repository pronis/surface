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
    typed, bounded only by `MAX_BYTES`. A save lands in the working tree and
    is not committed: the checkout is dirty until someone commits it.

The two tabs are the same split the owner reads them by: what an agent is
handed (Instructions) against what a person goes looking for (Documentation).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import soul

#: `[system_prompt] user_max_chars` in `~/.openjarvis/config.toml`, restated
#: for the same reason `soul.MAX_CHARS` is: past it the engine cuts the middle
#: out of the user model on every turn and nothing downstream can tell.
USER_MAX_CHARS = 3000

#: Anything larger than this is not a governing document, and the reader is
#: the wrong tool for it either way.
MAX_BYTES = 512 * 1024

INSTRUCTIONS = "instructions"
DOCUMENTATION = "documentation"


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
    #: that was written as a page and is shown as one.
    kind: str = "markdown"


_AGENT = "Coding agents run on"
_SELF = "This box runs on"
_DOCS = "How it is put together"
_PAGES = "Written as pages"

MANIFEST: tuple[Entry, ...] = (
    Entry("soul", "SOUL.md", "The constitution — every prompt starts here",
          "machine/alignment/proposals/SOUL.md", INSTRUCTIONS, _SELF, soul.MAX_CHARS),
    Entry("user", "USER.md", "Who the box is working for",
          "machine/alignment/proposals/USER.md", INSTRUCTIONS, _SELF, USER_MAX_CHARS),
    Entry("claude", "CLAUDE.md", "The composition — true in every repo here",
          "CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("engineering", "ENGINEERING.md", "The rulebook as every coding agent applies it",
          "machine/alignment/ENGINEERING.md", INSTRUCTIONS, _AGENT),
    Entry("claude-surface", "hai-surface", "The window, the orb and the cockpit",
          "hai-surface/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-context", "hai-context", "The proxy, the memory tiers, the cloud fence",
          "hai-context/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-voice", "hai-voice", "Listening and speaking",
          "hai-voice/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-research", "hai-research", "The research lane and its plugin",
          "hai-research/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-machine", "machine", "Install, policy, contracts",
          "machine/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-background", "background", "Unattended runs and the judge",
          "background/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("claude-engine", "EvolveJarvis", "The engine fork",
          "EvolveJarvis/CLAUDE.md", INSTRUCTIONS, _AGENT),
    Entry("readme", "README.md", "What HAI OS is",
          "README.md", DOCUMENTATION, _DOCS),
    Entry("system", "SYSTEM.md", "The processes and what each one owns",
          "SYSTEM.md", DOCUMENTATION, _DOCS),
    Entry("rules", "RULES.md", "Repos, ports, gates and hard stops",
          "RULES.md", DOCUMENTATION, _DOCS),
    Entry("where", "WHERE.md", "What each directory owns, where knowledge goes",
          "WHERE.md", DOCUMENTATION, _DOCS),
    Entry("decisions", "DECISIONS.md", "Every decision, with what it cost",
          "DECISIONS.md", DOCUMENTATION, _DOCS),
    Entry("coding-lane", "The coding lane", "Plan, execute on a local model, judge, record",
          "docs/coding-lane.md", DOCUMENTATION, _DOCS),
    Entry("handbook", "HAI OS — Documentation", "The documentation page, rendered",
          "docs/HAI-OS.html", DOCUMENTATION, _PAGES, kind="html"),
    Entry("blueprint", "HAI OS — Blueprint", "The whole system on one page",
          "docs/hai-os-blueprint.html", DOCUMENTATION, _PAGES, kind="html"),
)

BY_ID = {entry.id: entry for entry in MANIFEST}


def root() -> Path:
    """The composition root, found from the constitution rather than configured
    twice: `soul.path()` is already the one place that can be pointed elsewhere."""
    return Path(os.environ.get("HAI_OS_ROOT") or soul.path().parents[3])


def path_of(entry: Entry) -> Path:
    return root() / entry.relative


def index() -> dict:
    """The tabs, their groups and the entries that exist on this box.

    A missing file is left out rather than shown broken: a checkout without a
    sidecar is a normal state here, not something the reader should report.
    """
    tabs = []
    for tab, title in ((INSTRUCTIONS, "Instructions"), (DOCUMENTATION, "Documentation")):
        groups: list[dict] = []
        for entry in MANIFEST:
            if entry.tab != tab or not path_of(entry).is_file():
                continue
            if not groups or groups[-1]["title"] != entry.group:
                groups.append({"title": entry.group, "entries": []})
            groups[-1]["entries"].append({
                "id": entry.id,
                "title": entry.title,
                "blurb": entry.blurb,
                "editable": True,
                "kind": entry.kind,
            })
        tabs.append({"id": tab, "title": title, "groups": groups})
    return {"tabs": tabs}


def _entry(entry_id: object) -> Entry:
    if not isinstance(entry_id, str) or entry_id not in BY_ID:
        raise LibraryError("no such file in the library")
    return BY_ID[entry_id]


def read(entry_id: object) -> dict:
    """One entry's text, and what the reader needs to decide whether to offer
    a Save: its cap, and for the constitution whether the vault has drifted."""
    entry = _entry(entry_id)
    if entry.id == "soul":
        return {"id": entry.id, "editable": True, **soul.read()}
    target = path_of(entry)
    try:
        if target.stat().st_size > MAX_BYTES:
            raise LibraryError(f"{entry.title} is too large to show")
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise LibraryError(f"can't read {entry.title}: {exc}") from exc
    return {
        "id": entry.id,
        "path": str(target),
        "title": entry.title,
        "text": text,
        "chars": len(text),
        "max_chars": entry.max_chars,
        "editable": True,
        "kind": entry.kind,
        "drift": False,
    }


def write(entry_id: object, text: object) -> dict:
    """Save one entry; a file the prompt reads gets the constitution's guard."""
    entry = _entry(entry_id)
    if entry.id == "soul":
        return {"id": entry.id, "editable": True, **soul.write(text)}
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
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)
    result = read(entry.id)
    if entry.max_chars:
        result["personas"] = soul.compose()
    return result


__all__ = ["MANIFEST", "Entry", "LibraryError", "index", "read", "root", "write"]

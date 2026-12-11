"""One vault note, read for the page that asked, so a click stays in the page.

The board links notes with `obsidian://`, which hands the reading to the app
that owns them — correct for editing, wrong for looking: a glance at Focus
point should not throw a second application over the dashboard you were
reading. So a note can be read here and rendered in place.

What that costs is that note text now crosses the socket, and the rules that
keeps honest are the same ones voice follows:

  - **It never reaches the snapshot.** `snapshot.json` is a plain file any
    local process can read (the server asks a token only over HTTP); the
    vault tile there stays names, dates and a link.
  - **It never reaches the session log.** A note is not something the system
    said, and a replayable log of the owner's private vault is exactly the
    thing the vault's own rule exists to prevent.
  - **Only under the vault root, only Markdown.** The path arrives from a page
    and is therefore untrusted: it is resolved and checked against the root,
    so no `..`, no absolute path and no symlink out reads anything else on the
    disk.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from urllib.parse import quote

from surface.pronis_env import env as read_env

HOME = Path.home()
#: A note big enough to matter is a few tens of KB; past this the reader would
#: be the wrong tool anyway, and the cap keeps one runaway file off the socket.
MAX_BYTES = 1024 * 1024


class NoteError(LookupError):
    """The path is not a note in the vault, or is too large to send."""


def root() -> Path:
    """The vault: `PRONIS_VAULT`, else `private = "..."` in ~/.config/pronis/vaults.toml, else
    ~/Documents/vault. A copy of the composition's `background/vault_paths.py` `private()`, which this
    repo cannot import."""
    try:
        cfg = tomllib.loads(Path(read_env("PRONIS_VAULTS_FILE") or "~/.config/pronis/vaults.toml")
                            .expanduser().read_text(encoding="utf-8"))
    except FileNotFoundError:
        cfg = {}
    return Path(read_env("PRONIS_VAULT") or cfg.get("private") or HOME / "Documents/vault").expanduser()


def read(relative: str) -> dict:
    """One note's Markdown, plus the `obsidian://` URI for opening it properly."""
    vault = root()
    if not relative or relative.startswith("/") or "\x00" in relative:
        raise NoteError("not a note in the vault")
    target = (vault / relative).resolve()
    # is_relative_to on the resolved paths is the whole containment check: it
    # catches `..`, an absolute path smuggled in, and a symlink pointing out.
    if not target.is_relative_to(vault.resolve()) or target.suffix.lower() != ".md":
        raise NoteError("not a note in the vault")
    if not target.is_file():
        raise NoteError(f"no note at {relative}")
    if target.stat().st_size > MAX_BYTES:
        raise NoteError(f"{relative} is {target.stat().st_size // 1024} KB — too large to show")
    body = target.read_text(encoding="utf-8", errors="replace")
    path = target.relative_to(vault.resolve()).as_posix()
    return {
        "path": path,
        "title": target.stem,
        "text": body,
        "href": f"obsidian://open?vault={quote(vault.name)}&file={quote(path)}",
    }

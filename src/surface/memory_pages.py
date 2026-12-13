"""The memoryfield's pages as the Library's Memory tab: read, and saved as the owner.

A page is a Markdown file with a small YAML header, filed under a category folder
in the composition's memoryfield checkout (`memoryfield/pages`) or the box's own
folder beside it (`.pronis-shared/memoryfield/pages`): the two places `pronis-memory`
reads. The tab shows the body alone; the title, category and source stay with the page.

Two things shape it:

  - **A page is never written here.** Its id hashes its content, so a corrected page is
    a new file and the old one must go; `pronis-memory write -` does both, commits and
    pushes it to every box. A save is that command with `replaces` set, and the reply
    names the new id, which the reader then opens.
  - **The id is checked, not trusted.** The reader sends `memory:<page id>`; the id must
    be a page's stem (`[a-z0-9][a-z0-9-]*`) and the file found for it must sit under a
    pages folder, so a crafted id cannot name another file on the disk.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from surface import proposals
from surface.pick_path import shared_dir

PREFIX = "memory:"
PAGE_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
#: The embedder runs inside the write, so it can take far longer than a search.
WRITE_TIMEOUT_S = 180.0
MAX_BYTES = 512 * 1024
GONE = "This page was replaced or removed (another box may have rewritten it): reopen the Memory tab."


class PageError(LookupError):
    """No such page, or the text offered for it is not a save; the library re-raises it as its own."""


def page_dirs() -> list[Path]:
    """The pages folders, the git checkout first, as `pronis-memory` reads them (it prefers that one)."""
    root = proposals._root()
    return [root / "memoryfield" / "pages", shared_dir(root) / "memoryfield" / "pages"]


def _split(text: str) -> tuple[dict[str, str], str]:
    """A page as (header, body), read the way the field's own parser reads it."""
    if not text.startswith("---\n"):
        return {}, text.strip()
    block, sep, body = text.partition("---\n")[2].partition("\n---")
    if not sep:
        return {}, text.strip()
    header = {}
    for line in block.splitlines():
        key, colon, raw = line.partition(":")
        if not colon:
            continue
        raw = raw.strip()
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        header[key.strip()] = value if isinstance(value, str) else raw
    return header, body.lstrip("\n").strip()


def _files() -> dict[str, tuple[Path, Path]]:
    """Every live page: id -> (file, its pages folder); a page in both folders is the checkout's."""
    found: dict[str, tuple[Path, Path]] = {}
    for folder in page_dirs():
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.md")):
            rel = path.relative_to(folder)
            # Hidden folders (`.claude`) hold tooling, never pages.
            if not any(part.startswith(".") for part in rel.parts) and PAGE_ID.fullmatch(path.stem):
                found.setdefault(path.stem, (path, folder))
    return found


def _page_id(entry_id: object) -> str:
    page_id = entry_id[len(PREFIX):] if isinstance(entry_id, str) and entry_id.startswith(PREFIX) else ""
    if not PAGE_ID.fullmatch(page_id):
        raise PageError("no such page in the memory")
    return page_id


def _find(page_id: str) -> Path:
    path, folder = _files().get(page_id, (None, None))
    # A symlink inside pages/ must not lead out of it.
    if path is None or not path.resolve().is_relative_to(folder.resolve()):
        raise PageError(GONE)
    return path


def _load(path: Path) -> tuple[dict[str, str], str]:
    if path.stat().st_size > MAX_BYTES:
        raise PageError("this page is too large to show")
    return _split(path.read_text(encoding="utf-8", errors="replace"))


def _editable(header: dict[str, str], folder: Path) -> bool:
    """Only a shared page in the checkout: a seeded one (`generated_by`) is rewritten by its seed,
    and saving it through `write` would publish this box's skill or tool page to every box."""
    return folder == page_dirs()[0] and "generated_by" not in header


def _linking(page_id: str) -> list[str]:
    """The titles of the live pages whose text still names `page_id`."""
    titles = []
    for other, (path, _) in _files().items():
        try:
            header, body = _load(path)
        except (OSError, PageError):
            continue
        if other != page_id and page_id in body:
            titles.append(header.get("title") or other)
    return titles


def groups() -> list[dict]:
    """The tab's groups: one per category, pages by title."""
    by_category: dict[str, list[dict]] = {}
    for page_id, (path, folder) in _files().items():
        try:
            header, _ = _load(path)
        except (OSError, PageError):
            continue
        category = header.get("category") or path.parent.relative_to(folder).as_posix()
        by_category.setdefault(category if category != "." else "other", []).append({
            "id": PREFIX + page_id,
            "title": header.get("title") or page_id,
            "blurb": header.get("source", ""),
            "editable": _editable(header, folder),
            "kind": "markdown",
            "panels": [],
            "hub": "",
        })
    return [{"title": title, "entries": sorted(entries, key=lambda e: e["title"].lower())}
            for title, entries in sorted(by_category.items())]


def read(entry_id: object) -> dict:
    """One page as the reader's `library.file` answer: its body, titled from the header."""
    page_id = _page_id(entry_id)
    path = _find(page_id)
    folder = _files()[page_id][1]
    try:
        header, body = _load(path)
    except OSError as exc:
        raise PageError(f"can't read this page: {exc}") from exc
    return {
        "id": PREFIX + page_id, "path": str(path), "rel": None,
        "title": header.get("title") or page_id, "text": body, "chars": len(body), "max_chars": 0,
        "editable": _editable(header, folder), "kind": "markdown", "drift": False, "addons": "",
        "category": header.get("category", ""),
    }


def write(entry_id: object, text: object, base: object) -> dict:
    """Save a corrected page through `pronis-memory write -`; the answer is the new page.

    `base` is the body the editor opened with: the page is refused when it is not the
    body now on disk, since another box may have rewritten it since."""
    page_id = _page_id(entry_id)
    if not isinstance(text, str) or not text.strip():
        raise PageError("an empty page is not a save")
    if not isinstance(base, str):
        raise PageError("a memory save carries the text it was edited from")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise PageError(f"a page is over {MAX_BYTES} bytes")
    path = _find(page_id)
    header, body = _load(path)
    if not _editable(header, _files()[page_id][1]):
        raise PageError("This page is seeded from a skill or tool on this box and rewritten by its seed: "
                        "change the skill or tool instead.")
    if body != base.strip():
        raise PageError("This page changed on this box since you opened it: reopen it to see the new text.")
    args = {
        "content": text.strip(), "title": header.get("title") or page_id,
        "category": header.get("category", ""), "source": header.get("source", ""),
        "provenance": "owner_decision", "replaces": page_id,
    }
    # The same field `nearest` opens: pronis-memory opens only the one it is named.
    env = {**os.environ, "PRONIS_MEMORYFIELD_ROOT": str(shared_dir(proposals._root()) / "memoryfield")}
    try:
        proc = subprocess.run(
            [*proposals.memory_cli(), "write", "-"], input=json.dumps(args), capture_output=True,
            text=True, timeout=WRITE_TIMEOUT_S, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PageError(f"pronis-memory could not run, nothing was saved: {exc}") from exc
    try:
        answer = json.loads(proc.stdout)
    except ValueError:
        answer = {}
    new_id = answer.get("page_id") if isinstance(answer, dict) else None
    if proc.returncode or not isinstance(new_id, str) or not PAGE_ID.fullmatch(new_id):
        reason = answer.get("error") if isinstance(answer, dict) else None
        raise PageError(reason or f"pronis-memory failed (exit {proc.returncode}): {proc.stderr.strip()[-300:]}")
    page = read(PREFIX + new_id)
    linked = _linking(page_id)
    page["note"] = "Saved, and pushed to every box." + (
        f" These pages still link to the old one: {', '.join(linked)}." if linked else "")
    return page

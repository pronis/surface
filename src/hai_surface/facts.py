"""The engine's fact store, as a file the owner can read and correct.

Every prompt the engine builds recalls these facts (`memory_facts.jsonl`, one
JSON record per line, written by the automatic extractor and by the agent's
`remember` tool), so they govern a turn the way `SOUL.md` does and belong next
to it in the library. The owner sees one fact per line; a quarantined fact (the
injection scanner flagged it, so it is kept but never recalled) is shown with
`QUARANTINED` in front.

A save is a three-way merge, never an overwrite. The engine keeps writing while
the editor is open, so the save carries the text the editor opened with: only
lines the owner removed are forgotten and only lines the owner added are
learned, and anything written in between stays. A line the owner adds is their
own decision, stored as `trusted`; deleting the `QUARANTINED` marker from a line
releases that fact the same way.

The evening review (`review`, `archive`, `restore`) keeps the prompt's load
visible: today's facts with a suggestion each, and the facts the owner picks
moved to `memory_facts.archive.jsonl` beside the store, which the engine never
recalls. A record moves as it came, with `archived_at` added, and moves back
the same way; nothing is archived without the owner's call.

The record format and the `<file>.lock` flock are the engine's
(`openjarvis.memory.store.LocalFactStore`); this module restates them rather
than importing the engine into the surface.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import time
from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

QUARANTINED = "QUARANTINED "


def path() -> Path:
    explicit = os.environ.get("HAI_FACTS_PATH")
    if explicit:
        return Path(explicit)
    home = os.environ.get("OPENJARVIS_HOME") or Path.home() / ".openjarvis"
    return Path(home) / "memory_facts.jsonl"


@contextmanager
def _locked() -> Generator[None, None, None]:
    lock = path().with_name(path().name + ".lock")
    with open(lock, "a+b") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(held.fileno(), fcntl.LOCK_UN)


def _records() -> list[dict]:
    try:
        lines = path().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue  # the engine's loader skips a torn line the same way
        if isinstance(record, dict) and str(record.get("text") or "").strip():
            records.append(record)
    return records


def _line(record: dict) -> str:
    text = " ".join(str(record["text"]).split())
    return QUARANTINED + text if record.get("trust") == "untrusted" else text


def _lines(text: str) -> list[str]:
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def read() -> str:
    return "".join(_line(r) + "\n" for r in _records())


def write(text: str, base: str) -> str:
    """Apply what changed between `base` and `text` to the store; return the
    store as it now reads."""
    removed = Counter(_lines(base)) - Counter(_lines(text))
    added = Counter(_lines(text)) - Counter(_lines(base))
    with _locked():
        records = _records()
        kept = []
        for record in records:
            if removed[_line(record)] > 0:
                removed[_line(record)] -= 1
            else:
                kept.append(record)
        present = {_line(r) for r in kept}
        now = time.time()
        for line in added.elements():
            fact = line.removeprefix(QUARANTINED).strip()
            if not fact or line in present:
                continue
            present.add(line)
            kept.append({"text": fact, "source": "owner", "created_at": now,
                         "trust": "untrusted" if line.startswith(QUARANTINED) else "trusted"})
        if kept != records:
            tmp = path().with_name(path().name + ".tmp")
            body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept)
            tmp.write_text(body, encoding="utf-8")
            tmp.replace(path())
    return read()


ARCHIVE_NAME = "memory_facts.archive.jsonl"
MAX_PICK = 200
LONG_FACT = 280
SIMILAR = 0.75
_TRANSIENT = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|this (morning|afternoon|evening|week)|"
    r"right now|at the moment|currently|remind me|todo|later)\b|\d{4}-\d{2}-\d{2}",
    re.IGNORECASE)


def archive_path() -> Path:
    return path().with_name(ARCHIVE_NAME)


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def _similar(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= SIMILAR or wa <= wb or wb <= wa


def _suggest(record: dict, older: list[dict]) -> dict:
    text = str(record["text"])
    if any(_similar(text, str(o["text"])) for o in older):
        return {"action": "archive", "why": "near-duplicate of an older fact"}
    if len(text) > LONG_FACT:
        return {"action": "archive", "why": f"long ({len(text)} characters)"}
    if _TRANSIENT.search(text):
        return {"action": "archive", "why": "reads as transient"}
    if record.get("trust") == "auto" and len(_words(text)) < 4:
        return {"action": "archive", "why": "automatic and says little"}
    return {"action": "keep", "why": ""}


def review(now: float | None = None) -> dict:
    """Today's facts (local midnight on), each with a suggestion, and the load
    the whole store puts on every prompt (quarantined facts are never recalled)."""
    now = time.time() if now is None else now
    day = time.localtime(now)
    start = time.mktime(day[:3] + (0, 0, 0, 0, 0, -1))
    with _locked():
        records = _records()
    recalled = [r for r in records if r.get("trust") != "untrusted"]
    ranked = sorted(enumerate(records), key=lambda p: (float(p[1].get("created_at") or 0), p[0]))
    older: list[dict] = []
    today = []
    for _, r in ranked:
        if float(r.get("created_at") or 0) >= start:
            today.append({"text": str(r["text"]), "chars": len(str(r["text"])),
                          "source": r.get("source"), "trust": r.get("trust"),
                          **_suggest(r, older)})
        older.append(r)
    return {"today": today, "total": len(recalled),
            "chars": sum(len(str(r["text"])) for r in recalled)}


def _rewrite(file: Path, records: list[dict]) -> None:
    tmp = file.with_name(file.name + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
                   encoding="utf-8")
    tmp.replace(file)


def _archived() -> list[dict]:
    try:
        lines = archive_path().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and str(record.get("text") or "").strip():
            out.append(record)
    return out


def _move(texts: list[str], source: list[dict]) -> tuple[list[dict], list[dict]]:
    pick = set(texts)
    return ([r for r in source if r["text"] in pick], [r for r in source if r["text"] not in pick])


def archive(texts: list[str]) -> int:
    """Move every fact whose text is in `texts` to the archive; return how many."""
    with _locked():
        moved, kept = _move(texts, _records())
        if moved:
            # Archive first: a crash between the two leaves a copy, never a loss.
            now = time.time()
            _rewrite(archive_path(), _archived() + [{**r, "archived_at": now} for r in moved])
            _rewrite(path(), kept)
    return len(moved)


def restore(texts: list[str]) -> int:
    """Move archived facts back into the store as they came; return how many."""
    with _locked():
        moved, kept = _move(texts, _archived())
        if moved:
            _rewrite(path(), _records() + [{k: v for k, v in r.items() if k != "archived_at"}
                                           for r in moved])
            _rewrite(archive_path(), kept)
    return len(moved)


__all__ = ["QUARANTINED", "archive", "path", "read", "restore", "review", "write"]

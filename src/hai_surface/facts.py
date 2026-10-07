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

The record format and the `<file>.lock` flock are the engine's
(`openjarvis.memory.store.LocalFactStore`); this module restates them rather
than importing the engine into the surface.
"""

from __future__ import annotations

import fcntl
import json
import os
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


__all__ = ["QUARANTINED", "path", "read", "write"]

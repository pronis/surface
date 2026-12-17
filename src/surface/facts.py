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

Facts older than today that no review has shown yet come back as a backlog, so
the panel does not say "nothing remembered" while old facts sit unlooked-at.
What a review has shown lives in `memory_facts.reviewed.json` beside the store
(a set of text hashes), never in the engine's records, whose format is its own.

Each box keeps its own store, and the composition's `stores` jobs carry facts between
them; the owner's calls cross with them. `decisions` is what this box has
decided (the reviewed keys, and the latest time each fact was archived or
restored, the restores kept in `memory_facts.restored.json`), and `merge` takes
the other box's: its reviewed keys join ours, and an archive or restore it made
later than this box's own last call on that fact is repeated here at its time,
so both boxes settle on the later call.

The `work-summary` job also has the local model grade each fact a review will
show (`grade`), one call per fact; a fact it calls junk is pre-ticked for the
archive with its reason, under the rules above. The grades live in
`memory_facts.graded.json` beside the store, keyed the same way; this module
never calls the model itself, the job hands it the call.

The record format and the `<file>.lock` flock are the engine's
(`openjarvis.memory.store.LocalFactStore`); this module restates them rather
than importing the engine into the surface.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

from surface import stages, statefile
from surface.pronis_env import env as read_env

QUARANTINED = "QUARANTINED "


def path() -> Path:
    explicit = read_env("PRONIS_FACTS_PATH")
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
        # Not splitlines(): a fact may hold U+2028, which JSON leaves as it is.
        lines = path().read_text(encoding="utf-8").split("\n")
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


def about(names: list[str], limit: int = 5) -> list[str]:
    """The newest facts that name one of `names` as a whole word, for the Inbox's
    drafts (inbox.py). A quarantined fact is left out, as the engine never recalls
    one either; the store is only read, never locked, like `read`."""
    patterns = [re.compile(rf"(?<!\w){re.escape(n)}(?!\w)", re.IGNORECASE)
                for n in names if len(n) >= 3]
    if not patterns:
        return []
    found = []
    for record in reversed(_records()):
        if record.get("trust") == "untrusted":
            continue
        text = " ".join(str(record["text"]).split())
        if any(p.search(text) for p in patterns) and text not in found:
            found.append(text[:LONG_FACT])
            if len(found) == limit:
                break
    return found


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
MAX_SEEN = 1000
BACKLOG_PAGE = 50
REVIEWED_NAME = "memory_facts.reviewed.json"
RESTORED_NAME = "memory_facts.restored.json"
GRADED_NAME = "memory_facts.graded.json"
#: Facts the local model grades per job run; the rest wait for the next run.
GRADE_PER_RUN = 20
GRADE_SYSTEM = (
    "You check one fact an assistant saved about its owner, a person, to recall in every "
    "future conversation. A fact worth keeping says something lasting about the owner: who "
    "they are, what they like, how they work, the people and projects in their life. Junk is "
    "anything else: text about the assistant itself, a tool, a mode or a plugin, a test "
    "message, a fragment that means nothing on its own, or something true only for a moment. "
    "Answer with the single word keep, or with junk, a colon and a reason of at most ten "
    "words. Nothing else."
)
LONG_FACT = 280
SIMILAR = 0.75
_TRANSIENT = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|this (morning|afternoon|evening|week)|"
    r"right now|at the moment|currently|remind me|todo|later)\b|\d{4}-\d{2}-\d{2}",
    re.IGNORECASE)


def archive_path() -> Path:
    return path().with_name(ARCHIVE_NAME)


def reviewed_path() -> Path:
    return path().with_name(REVIEWED_NAME)


def restored_path() -> Path:
    return path().with_name(RESTORED_NAME)


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _reviewed() -> set[str]:
    try:
        return set(json.loads(reviewed_path().read_text(encoding="utf-8")))
    except FileNotFoundError:
        return set()


def _mark(texts: list[str]) -> None:
    """Caller holds the lock."""
    _mark_keys({_key(t) for t in texts})


def _mark_keys(new: set[str]) -> None:
    """Caller holds the lock."""
    keys = _reviewed() | new
    tmp = reviewed_path().with_name(REVIEWED_NAME + ".tmp")
    tmp.write_text(json.dumps(sorted(keys)), encoding="utf-8")
    tmp.replace(reviewed_path())


def mark_reviewed(texts: list[str]) -> None:
    """Record that the owner has seen these facts and decided; they leave the backlog."""
    with _locked():
        _mark(texts)


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def _similar(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= SIMILAR or wa <= wb or wb <= wa


def graded_path() -> Path:
    return path().with_name(GRADED_NAME)


def _grades() -> dict:
    return statefile.read_json(graded_path(), {})


def _grade(answer: str) -> dict:
    """`junk: reason`, or anything else, which keeps: an undecided model archives nothing."""
    head, _, why = answer.strip().partition(":")
    if head.strip().strip("*'\" ").lower() == "junk":
        return {"junk": True, "why": " ".join(why.split())[:120] or "no reason given"}
    return {"junk": False}


def grade(ask: Callable[[str, str], str], limit: int = GRADE_PER_RUN) -> int:
    """Have the model grade the facts a review would still show and none has graded;
    returns how many. `ask(system, user)` is one model call. The calls run outside the
    store's lock, which the engine needs to keep writing; each grade is saved as it lands."""
    with _locked():
        records = _records()
        seen = _reviewed()
    grades = _grades()
    todo = [t for t in dict.fromkeys(str(r["text"]) for r in records)
            if _key(t) not in grades and _key(t) not in seen][:limit]
    for text in todo:
        grades[_key(text)] = _grade(ask(GRADE_SYSTEM + stages.DATA_RULE, stages.data("fact", text)))
        statefile.write_json(graded_path(), grades)
    return len(todo)


def _suggest(record: dict, older: list[dict], grades: dict) -> dict:
    text = str(record["text"])
    if any(_similar(text, str(o["text"])) for o in older):
        return {"action": "archive", "why": "near-duplicate of an older fact"}
    if len(text) > LONG_FACT:
        return {"action": "archive", "why": f"long ({len(text)} characters)"}
    if _TRANSIENT.search(text):
        return {"action": "archive", "why": "reads as transient"}
    if record.get("trust") == "auto" and len(_words(text)) < 4:
        return {"action": "archive", "why": "automatic and says little"}
    if (grades.get(_key(text)) or {}).get("junk"):
        return {"action": "archive", "why": f"likely junk: {grades[_key(text)]['why']}"}
    return {"action": "keep", "why": ""}


def _at(record: dict) -> float:
    """created_at as a number; a missing or unreadable one counts as 0 (oldest)."""
    try:
        return float(record.get("created_at") or 0)
    except (TypeError, ValueError):
        return 0.0


def review(now: float | None = None) -> dict:
    """Today's facts (local midnight to midnight; `now` names another day), each with
    a suggestion; the older facts no review has shown yet (`backlog`, oldest first, one
    page of `backlog_total`); and the load the whole store puts on every prompt
    (quarantined facts are never recalled)."""
    now = time.time() if now is None else now
    day = time.localtime(now)
    start = time.mktime(day[:3] + (0, 0, 0, 0, 0, -1))
    # mktime normalises day 32, so this is the next local midnight: a past day ends there.
    end = time.mktime((day[0], day[1], day[2] + 1, 0, 0, 0, 0, 0, -1))
    with _locked():
        records = _records()
        seen = _reviewed()
    grades = _grades()
    recalled = [r for r in records if r.get("trust") != "untrusted"]
    ranked = sorted(enumerate(records), key=lambda p: (_at(p[1]), p[0]))
    ordered = [r for _, r in ranked]

    def row(i: int) -> dict:
        r = ordered[i]
        return {"text": str(r["text"]), "chars": len(str(r["text"])),
                "source": r.get("source"), "trust": r.get("trust"),
                **_suggest(r, ordered[:i], grades)}

    new = [i for i, r in enumerate(ordered) if start <= _at(r) < end]
    old = [i for i, r in enumerate(ordered) if _at(r) < start
           and _key(str(r["text"])) not in seen]
    return {"today": [row(i) for i in new], "backlog": [row(i) for i in old[:BACKLOG_PAGE]],
            "backlog_total": len(old), "total": len(recalled),
            "chars": sum(len(str(r["text"])) for r in recalled)}


def _rewrite(file: Path, records: list[dict]) -> None:
    tmp = file.with_name(file.name + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
                   encoding="utf-8")
    tmp.replace(file)


def _archived() -> list[dict]:
    try:
        lines = archive_path().read_text(encoding="utf-8").split("\n")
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


def _archive(texts: list[str], at: float) -> int:
    """Caller holds the lock."""
    moved, kept = _move(texts, _records())
    if moved:
        # Archive first: a crash between the two leaves a copy, never a loss.
        _rewrite(archive_path(), _archived() + [{**r, "archived_at": at} for r in moved])
        _rewrite(path(), kept)
        _mark(texts)  # a restore later leaves it out of the backlog
    return len(moved)


def _restore(texts: list[str], at: float) -> int:
    """Caller holds the lock."""
    moved, kept = _move(texts, _archived())
    if moved:
        _rewrite(path(), _records() + [{k: v for k, v in r.items() if k != "archived_at"}
                                       for r in moved])
        _rewrite(archive_path(), kept)
        back = {_key(r["text"]): at for r in moved}
        statefile.write_json(restored_path(), {**_restores(), **back})
        _mark(texts)
    return len(moved)


def archive(texts: list[str]) -> int:
    """Move every fact whose text is in `texts` to the archive; return how many."""
    with _locked():
        return _archive(texts, time.time())


def restore(texts: list[str]) -> int:
    """Move archived facts back into the store as they came; return how many."""
    with _locked():
        return _restore(texts, time.time())


def _restores() -> dict[str, float]:
    return statefile.read_json(restored_path(), {})


def _decided() -> dict:
    """Caller holds the lock."""
    archived: dict[str, float] = {}
    for r in _archived():
        k = _key(str(r["text"]))
        archived[k] = max(archived.get(k, 0.0), float(r.get("archived_at") or 0))
    return {"reviewed": sorted(_reviewed()), "archived": archived, "restored": _restores()}


def decisions() -> dict:
    """What this box has decided, for the other box's `merge`: {reviewed: [key],
    archived: {key: at}, restored: {key: at}}, keyed like the reviewed set."""
    with _locked():
        return _decided()


def _checked(other: object) -> dict:
    """The other box's file is data that crossed a sync: its exact shape or nothing."""
    key = re.compile(r"[0-9a-f]{16}")
    if not isinstance(other, dict):
        raise ValueError("not a facts decisions file")
    ok = (isinstance(other.get("reviewed"), list)
          and all(isinstance(k, str) and key.fullmatch(k) for k in other["reviewed"])
          and all(isinstance(other.get(f), dict)
                  and all(isinstance(k, str) and key.fullmatch(k)
                          and isinstance(t, int | float) and not isinstance(t, bool)
                          for k, t in other[f].items())
                  for f in ("archived", "restored")))
    if not ok:
        raise ValueError("not a facts decisions file")
    return other


def merge(other: object) -> dict[str, int]:
    """Take the other box's `decisions()`; return how many keys and facts it changed here."""
    other = _checked(other)
    with _locked():
        mine = _decided()

        def last(k: str) -> float:
            return max(mine["archived"].get(k, 0.0), mine["restored"].get(k, 0.0))

        # A fact's latest call wins on both boxes; an equal time is the same call come back.
        out = [str(r["text"]) for r in _records()
               if other["archived"].get(_key(str(r["text"])), 0) > last(_key(str(r["text"])))]
        back = [str(r["text"]) for r in _archived()
                if other["restored"].get(_key(str(r["text"])), 0) > last(_key(str(r["text"])))]
        new = set(other["reviewed"]) - set(mine["reviewed"])
        if new:
            _mark_keys(new)
        archived = sum(_archive([t], other["archived"][_key(t)]) for t in dict.fromkeys(out))
        restored = sum(_restore([t], other["restored"][_key(t)]) for t in dict.fromkeys(back))
    return {"reviewed": len(new), "archived": archived, "restored": restored}


def archived_texts() -> set[str]:
    """The texts in this box's archive: the other box's copy of one must not bring
    it back, since only a later restore may (`merge`)."""
    with _locked():
        return {str(r["text"]) for r in _archived()}


__all__ = ["QUARANTINED", "archive", "archived_texts", "decisions", "grade", "mark_reviewed",
           "merge", "path", "read", "restore", "review", "write"]

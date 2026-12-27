"""Past conversations of the Talk panel, kept so a new one can start without losing the last.

The gateway holds one live thread (`SurfaceState.messages`); this module is where
a thread goes when the owner starts another, and where it comes back from when
they open it again. One JSON file per talk under
`$XDG_STATE_HOME/pronis/talks/<id>.json`, or `$PRONIS_TALKS_DIR/<id>.json` when two
boxes share their talks: `{id, title, updated, messages}`, the
messages in the same `{id, role, content}` shape `MESSAGES_SNAPSHOT` carries, a reply
with the `tools` it called. A talk may carry metadata beside them (`local_only`, `agent_id`,
`source`, see `jarvis_turn`); a later save keeps it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

from surface.pronis_env import env as read_env
from surface.transcripts import to_trash

logger = logging.getLogger(__name__)

#: A listed title is the first thing the owner said, cut to fit a row.
TITLE_CHARS = 80
_ID = re.compile(r"^[0-9a-f]{12}$")
#: What one search hands a small model: this many talks, excerpts of each, characters of each.
RESULTS, EXCERPTS, EXCERPT_CHARS = 8, 3, 200
_SPEAKERS = ("user", "assistant")


def talks_dir() -> Path:
    """`PRONIS_TALKS_DIR` when set (a folder two boxes share, so each lists the other's
    talks), else this box's own state. Talks saved before the setting are moved
    into the shared folder the first time it is used."""
    folder, *rest = folders()
    if not rest:
        return folder
    local = rest[0]
    for old in local.glob("*.json") if local.is_dir() else ():
        folder.mkdir(parents=True, exist_ok=True)
        if not (folder / old.name).exists():
            old.rename(folder / old.name)
    return folder


def folders() -> list[Path]:
    """Where talks are, moving nothing: the shared folder first when set, then this box's own."""
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    local = Path(base).expanduser() / "pronis" / "talks"
    shared = read_env("PRONIS_TALKS_DIR")
    return [Path(shared).expanduser(), local] if shared else [local]


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _path(talk_id: str) -> Path:
    # The id arrives off the socket: only our own shape may become a path.
    if not _ID.fullmatch(talk_id):
        raise ValueError(f"not a talk id: {talk_id!r}")
    return talks_dir() / f"{talk_id}.json"


def title_of(messages: list[dict], name: str | None = None) -> str:
    # A name the talk was given (the tour's) outlasts what is said in it later.
    if name:
        return name[:TITLE_CHARS]
    first = next((m for m in messages if m.get("role") == "user"), None)
    text = " ".join(str(first.get("content", "")).split()) if first else ""
    return text[:TITLE_CHARS] or "(untitled talk)"


#: The keys a saved talk owns; any other key in its file is metadata a save keeps.
_OWN = ("id", "title", "updated", "messages")


def _said(messages: list[dict]) -> list[dict]:
    return [m for m in messages if m.get("role") != "note"]


def save(talk_id: str, messages: list[dict], meta: dict | None = None) -> None:
    """Writes the talk whole, atomically. An empty talk is never written, and
    `updated` moves only when a message is said in it: the list is ordered by it, and
    opening, reading or a run's note is not using the talk. The metadata the file already holds
    stays (`meta` adds to it), so a save that knows nothing of it cannot drop `local_only`."""
    if not messages:
        return
    path = _path(talk_id)
    kept: dict = {}
    updated = datetime.now().astimezone().isoformat()
    try:
        old = load(talk_id)
        kept = {k: v for k, v in old.items() if k not in _OWN}
        if old["messages"] == messages and not (meta and {**kept, **meta} != kept):
            return
        if _said(old["messages"]) == _said(messages):
            updated = old["updated"]  # a read mark or a run's note is not using the talk
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # new, or unreadable: written whole below
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {**kept, **(meta or {})}
    body.update({"id": talk_id, "title": title_of(messages, body.get("name")),
                 "updated": updated, "messages": messages})
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    temp.rename(path)


def load(talk_id: str) -> dict:
    """One talk. A missing or corrupt file raises rather than reading as empty."""
    return json.loads(_path(talk_id).read_text(encoding="utf-8"))


def trash(talk_id: str) -> None:
    """Move one talk's file to the desktop Trash, so a click too many can be undone.
    A shared folder carries the removal to the other box like any delete."""
    path = _path(talk_id)
    if not path.exists():
        raise FileNotFoundError(f"no talk {talk_id}")
    to_trash(path)


def listing() -> dict:
    """Every saved talk, newest first, without its messages."""
    rows = []
    folder = talks_dir()
    for path in folder.glob("*.json") if folder.is_dir() else ():
        if not _ID.match(path.stem):  # a sync tool's conflict copy, not a talk of its own
            continue
        try:
            talk = json.loads(path.read_text(encoding="utf-8"))
            rows.append({"id": talk["id"], "title": talk["title"], "updated": talk["updated"],
                         "count": len(talk["messages"]),
                         **{k: talk[k] for k in ("local_only", "secret", "source", "unread") if k in talk}})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # One half-synced file must not take the whole list down; `load` still raises on it.
            logger.error("talks: skipping unreadable %s: %r", path, exc)
    rows.sort(key=lambda r: r["updated"], reverse=True)
    return {"talks": rows}


# --- reading past talks, for the engine's `past_talks` tool -----------------------
# It runs from the engine's process, so it only reads: `talks_dir` moves files.


def _fold(text: str) -> tuple[str, list[int]]:
    """`text` without case or accents, and for each of its characters where it came from."""
    out, at = [], []
    for i, char in enumerate(text):
        for part in unicodedata.normalize("NFKD", char.casefold()):
            if not unicodedata.combining(part):
                out.append(part)
                at.append(i)
    return "".join(out), at


def _spoken(talk: dict) -> list[dict]:
    return [{"who": m["role"], "text": " ".join(m["content"].split())}
            for m in talk["messages"]
            if m.get("role") in _SPEAKERS and isinstance(m.get("content"), str) and m["content"].strip()]


def _read_file(path: Path) -> dict:
    """One talk as `{id, title, updated, messages}`; raises on a file that is not one."""
    talk = json.loads(path.read_text(encoding="utf-8"))
    return {"id": path.stem, "title": str(talk["title"]), "updated": str(talk["updated"]),
            "messages": _spoken(talk)}


def _files() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for folder in folders():
        for path in folder.glob("*.json") if folder.is_dir() else ():
            if _ID.fullmatch(path.stem):
                found.setdefault(path.stem, path)
    return found


def _excerpt(text: str, words: list[str]) -> str:
    folded, at = _fold(text)
    hits = [folded.find(w) for w in words if w in folded]
    start = max(0, at[min(hits)] - EXCERPT_CHARS // 3) if hits else 0
    end = start + EXCERPT_CHARS
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def search(query: str, skip: str = "") -> dict:
    """The talks holding every word of `query` (in any message or the title), those with the
    most of them in one message first, then the newest; no word lists the newest talks.
    `skip` is the talk asking. A file that cannot be read is counted, never fatal."""
    words = list(dict.fromkeys(re.findall(r"\w+", _fold(query)[0])))
    if query.strip() and not words:
        words = [_fold(query.strip())[0]]  # "??" is looked for as typed, never "list all"
    hits, searched, unreadable = [], 0, 0
    for talk_id, path in _files().items():
        if talk_id == skip:
            continue
        try:
            talk = _read_file(path)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("talks: search skipped unreadable %s: %s", path, type(exc).__name__)
            unreadable += 1
            continue
        searched += 1
        if not words:  # listing the newest needs no reading of what was said
            hits.append((0, talk["updated"], {
                "id": talk_id, "title": talk["title"], "updated": talk["updated"], "excerpts": []}))
            continue
        scored = []
        for message in talk["messages"]:
            folded = _fold(message["text"])[0]
            scored.append((sum(w in folded for w in words), message))
        whole = _fold(" ".join([talk["title"], *(m["text"] for m in talk["messages"])]))[0]
        if not all(w in whole for w in words):
            continue
        best = sorted((pair for pair in scored if pair[0]), key=lambda pair: -pair[0])[:EXCERPTS]
        hits.append((best[0][0] if best else 0, talk["updated"], {
            "id": talk_id, "title": talk["title"], "updated": talk["updated"],
            "excerpts": [{"who": m["who"], "text": _excerpt(m["text"], words)} for _, m in best]}))
    hits.sort(key=lambda hit: hit[:2], reverse=True)
    return {"searched": searched, "unreadable": unreadable, "matched": len(hits),
            "results": [hit[2] for hit in hits[:RESULTS]]}


def read(talk_id: str) -> dict:
    """What was said in one talk, or `{"error": "unknown" | "unreadable"}`."""
    path = _files().get(talk_id)  # only an id shaped like ours is ever in there
    if path is None:
        return {"error": "unknown"}
    try:
        return _read_file(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"error": "unreadable"}


if __name__ == "__main__":
    # The words arrive as one argument after the flag, so a query starting with `-` is a query.
    if sys.argv[1:2] == ["--search"] and len(sys.argv) == 4:
        print(json.dumps(search(sys.argv[2], skip=sys.argv[3])))
    elif sys.argv[1:2] == ["--read"] and len(sys.argv) == 3:
        print(json.dumps(read(sys.argv[2])))
    else:
        raise SystemExit("usage: python -m surface.talks --search <words> <talk to skip> | --read <id>")

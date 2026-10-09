"""Past conversations of the Talk panel, kept so a new one can start without losing the last.

The gateway holds one live thread (`SurfaceState.messages`); this module is where
a thread goes when the owner starts another, and where it comes back from when
they open it again. One JSON file per talk under
`$XDG_STATE_HOME/hai/talks/<id>.json`: `{id, title, updated, messages}`, the
messages in the same `{id, role, content}` shape `MESSAGES_SNAPSHOT` carries.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

#: A listed title is the first thing the owner said, cut to fit a row.
TITLE_CHARS = 80
_ID = re.compile(r"^[0-9a-f]{12}$")


def talks_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "hai" / "talks"


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _path(talk_id: str) -> Path:
    # The id arrives off the socket: only our own shape may become a path.
    if not _ID.match(talk_id):
        raise ValueError(f"not a talk id: {talk_id!r}")
    return talks_dir() / f"{talk_id}.json"


def title_of(messages: list[dict]) -> str:
    first = next((m for m in messages if m.get("role") == "user"), None)
    text = " ".join(str(first.get("content", "")).split()) if first else ""
    return text[:TITLE_CHARS] or "(untitled talk)"


def save(talk_id: str, messages: list[dict]) -> None:
    """Writes the talk whole, atomically. An empty talk is never written."""
    if not messages:
        return
    path = _path(talk_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"id": talk_id, "title": title_of(messages),
            "updated": datetime.now().astimezone().isoformat(), "messages": messages}
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    temp.rename(path)


def load(talk_id: str) -> dict:
    """One talk. A missing or corrupt file raises rather than reading as empty."""
    return json.loads(_path(talk_id).read_text(encoding="utf-8"))


def listing() -> dict:
    """Every saved talk, newest first, without its messages."""
    rows = []
    folder = talks_dir()
    for path in folder.glob("*.json") if folder.is_dir() else ():
        talk = json.loads(path.read_text(encoding="utf-8"))
        rows.append({"id": talk["id"], "title": talk["title"], "updated": talk["updated"],
                     "count": len(talk["messages"])})
    rows.sort(key=lambda r: r["updated"], reverse=True)
    return {"talks": rows}

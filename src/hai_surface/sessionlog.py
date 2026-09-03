"""PRD R8's accountability log: every model-visible event, persisted for replay.

The gateway already numbers events per thread (`Sequencer`); this module is
where that numbered stream is made durable. One row per event — the live
events `Gateway.emit` fans out, and the `STATE_SNAPSHOT`/`MESSAGES_SNAPSHOT`
pair handed to a connecting or resyncing client — appended in the order they
were produced, under one session id (`Translator.session_id`, one per gateway
run). `replay(session_id)` returns that exact order back, so a past session
scrubs deterministically in the cockpit.

SQLite, size-capped: pruning drops the oldest whole session, never a partial
one, so every session that survives is still a complete, replayable recording.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path

DEFAULT_MAX_BYTES = 64 * 1024 * 1024


class SessionLog:
    def __init__(
        self, path: str | Path = ":memory:", *, max_bytes: int = DEFAULT_MAX_BYTES
    ) -> None:
        self.max_bytes = max_bytes
        self._path = str(path)
        if self._path != ":memory:":
            resolved = Path(path).expanduser()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            self._path = str(resolved)
        self._lock = threading.Lock()
        # auto_vacuum must be set before any table exists to shrink the file on delete.
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.execute("PRAGMA auto_vacuum = FULL")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "session_id TEXT NOT NULL,"
            "payload TEXT NOT NULL)"
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS events_session ON events (session_id, id)")
        self._conn.commit()

    def append(self, session_id: str, event: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (session_id, payload) VALUES (?, ?)",
                (session_id, json.dumps(event)),
            )
            self._conn.commit()
            self._prune()

    def replay(self, session_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT payload FROM events WHERE session_id = ? ORDER BY id", (session_id,)
        ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def sessions(self) -> list[str]:
        """Every recorded session, oldest first."""
        rows = self._conn.execute(
            "SELECT session_id FROM events GROUP BY session_id ORDER BY MIN(id)"
        ).fetchall()
        return [row[0] for row in rows]

    def close(self) -> None:
        self._conn.close()

    # -- pruning --------------------------------------------------------------

    def _size_bytes(self) -> int:
        if self._path == ":memory:":
            page_count = self._conn.execute("PRAGMA page_count").fetchone()[0]
            page_size = self._conn.execute("PRAGMA page_size").fetchone()[0]
            return page_count * page_size
        return os.path.getsize(self._path)

    def _prune(self) -> None:
        while self._size_bytes() > self.max_bytes:
            sessions = self.sessions()
            if len(sessions) <= 1:
                return
            self._conn.execute("DELETE FROM events WHERE session_id = ?", (sessions[0],))
            self._conn.commit()
            self._conn.execute("VACUUM")

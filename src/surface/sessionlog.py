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
import sqlite3
import threading
from pathlib import Path

DEFAULT_MAX_BYTES = 64 * 1024 * 1024
LOW_WATER = 0.8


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
        if self._conn.execute("PRAGMA auto_vacuum").fetchone()[0] != 1:
            # A store made before the pragma was set: only a VACUUM applies it, and
            # without it a delete never shrinks the file and pruning would drop everything.
            self._conn.execute("VACUUM")
        # Every streamed token is one append, on the event loop: without WAL each waits for the disk.
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        # A prune or a slow outside reader grows the -wal file past the cap, and it never shrinks by itself.
        self._conn.execute("PRAGMA journal_size_limit = 4194304")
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
        # Not the file's size: in WAL mode it lags until the next checkpoint.
        page_count = self._conn.execute("PRAGMA page_count").fetchone()[0]
        return page_count * self._conn.execute("PRAGMA page_size").fetchone()[0]

    def _prune(self) -> None:
        if self._size_bytes() <= self.max_bytes:
            return
        # Down to a low-water mark, not just under the cap, or every append at the cap
        # prunes again. No VACUUM: auto_vacuum=FULL gives the pages back on each commit,
        # and a VACUUM rewrote the whole file on the event loop (0.4s to 5.8s measured).
        while self._size_bytes() > self.max_bytes * LOW_WATER:
            sessions = self.sessions()
            if len(sessions) <= 1:
                return
            self._conn.execute("DELETE FROM events WHERE session_id = ?", (sessions[0],))
            self._conn.commit()

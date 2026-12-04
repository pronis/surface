"""R8's accountability log: append-only, replays a session's exact order, size-capped."""

from __future__ import annotations

from pronis_surface.sessionlog import SessionLog


def test_replay_returns_the_appended_sequence_in_order():
    log = SessionLog()
    events = [{"type": "RUN_STARTED", "seq": i} for i in range(1, 6)]
    for ev in events:
        log.append("session-a", ev)
    assert log.replay("session-a") == events


def test_sessions_never_seen_are_never_replayed():
    log = SessionLog()
    assert log.replay("nope") == []
    assert log.sessions() == []


def test_sessions_list_in_first_seen_order():
    log = SessionLog()
    log.append("first", {"seq": 1})
    log.append("second", {"seq": 1})
    log.append("first", {"seq": 2})
    assert log.sessions() == ["first", "second"]


def test_pruning_drops_the_oldest_whole_session_and_respects_the_cap(tmp_path):
    path = tmp_path / "sessions.db"
    log = SessionLog(path, max_bytes=32_000)
    padding = "x" * 200
    for session in range(30):
        session_id = f"session-{session}"
        for i in range(5):
            log.append(session_id, {"seq": i, "padding": padding})

    assert path.stat().st_size <= 32_000
    remaining = log.sessions()
    assert 1 < len(remaining) < 30
    assert "session-0" not in remaining
    # The newest session is intact: nothing pruned it partially.
    newest = remaining[-1]
    assert newest == "session-29"
    assert len(log.replay(newest)) == 5


def test_a_single_oversized_session_is_kept_whole_even_over_cap():
    log = SessionLog(max_bytes=1)
    events = [{"seq": i, "padding": "x" * 200} for i in range(10)]
    for ev in events:
        log.append("only-one", ev)
    assert log.replay("only-one") == events


def test_a_prune_never_vacuums_and_leaves_headroom_below_the_cap(tmp_path):
    """A VACUUM per dropped session rewrote the whole file on the event loop."""
    path = tmp_path / "sessions.db"
    log = SessionLog(path, max_bytes=100_000)
    statements: list[str] = []
    log._conn.set_trace_callback(statements.append)
    padding = "x" * 200
    pruned_at = []
    for session in range(300):
        for i in range(5):
            mark = len(statements)
            log.append(f"session-{session}", {"seq": i, "padding": padding})
            if any(st.startswith("DELETE") for st in statements[mark:]):
                pruned_at.append(session * 5 + i)
    assert pruned_at, "the cap was never reached, so nothing was graded"
    assert not [s for s in statements if s.strip().upper().startswith("VACUUM")]
    # Low water: after a prune the next one is not due at once.
    gaps = [b - a for a, b in zip(pruned_at, pruned_at[1:], strict=False)]
    assert gaps and min(gaps) >= 40, gaps
    assert path.stat().st_size <= 100_000


def test_a_store_made_without_auto_vacuum_is_converted_on_open(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "session_id TEXT NOT NULL, payload TEXT NOT NULL)")
    old.execute("INSERT INTO events (session_id, payload) VALUES ('a', '{}')")
    old.commit()
    old.close()
    log = SessionLog(path)
    assert log._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 1
    assert log.replay("a") == [{}]

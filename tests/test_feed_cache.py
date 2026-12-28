"""The Activity feed crosses a gateway restart through $XDG_RUNTIME_DIR."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

from surface.state import MAX_FEED, SurfaceState

NOTICE = {"type": "CUSTOM", "name": "notification", "value": {"summary": "hi"}, "timestamp": 1.0}


def test_the_feed_round_trips_and_the_cache_is_taken_once(tmp_path):
    cache = tmp_path / "feed.json"
    before = SurfaceState()
    before.apply(NOTICE)
    before.save_feed(cache)
    after = SurfaceState()
    after.load_feed(cache)
    assert after.feed == [NOTICE]
    assert not cache.exists()


def test_a_messenger_notice_saved_before_the_flag_gets_it_back(tmp_path):
    cache = tmp_path / "feed.json"
    old = {"type": "CUSTOM", "name": "notification", "timestamp": 2.0,
           "value": {"app": "Messages", "summary": "Collab2", "body": "hi"}}
    cache.write_text(json.dumps([NOTICE, old]))
    state = SurfaceState()
    state.load_feed(cache)
    assert [ev["value"].get("message") for ev in state.feed] == [None, True]


def test_a_slack_notice_saved_before_work_gets_it_back(tmp_path):
    cache = tmp_path / "feed.json"
    def notice(summary, sender, app="Messages"):
        return {"type": "CUSTOM", "name": "notification", "timestamp": 3.0,
                "value": {"app": app, "summary": summary, "body": "hi", "message": True},
                "redacted": {"app": app, "summary": sender, "body": "New message"}}
    cache.write_text(json.dumps([
        notice("#general", "slack_t01-u02"), notice("Collab2", "signal_ab12"),
        notice("Slack", "Slack", app="Slack")]))
    state = SurfaceState()
    state.load_feed(cache)
    assert [ev["value"].get("work") for ev in state.feed] == [True, None, True]
    assert state.feed[0]["redacted"]["work"] is True


def test_a_corrupt_cache_is_dropped_not_fatal(tmp_path):
    cache = tmp_path / "feed.json"
    cache.write_text("{not json")
    state = SurfaceState()
    state.load_feed(cache)
    assert state.feed == [] and not cache.exists()


def test_an_oversized_cache_keeps_the_newest(tmp_path):
    cache = tmp_path / "feed.json"
    cache.write_text(json.dumps([{"n": i} for i in range(MAX_FEED + 5)]))
    state = SurfaceState()
    state.load_feed(cache)
    assert len(state.feed) == MAX_FEED and state.feed[-1] == {"n": MAX_FEED + 4}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_sigterm_leaves_the_feed_for_the_next_gateway(tmp_path):
    """The real entry point: load at start, write on SIGTERM, still exit by the signal."""
    runtime, tokens = tmp_path / "run", tmp_path / "tokens"
    runtime.mkdir(mode=0o700)  # a real XDG_RUNTIME_DIR is owner-only; the clipboard refuses any other
    tokens.mkdir()
    (tokens / "surface").write_text("t")
    (runtime / "pronis-surface-feed.json").write_text(json.dumps([NOTICE]))
    port = _free_port()
    # A unix socket path holds 107 bytes; pytest's tmp_path under a long $TMPDIR (a gate's) is past it, the
    # clipboard then fails to bind and the gateway adds a "Terminal clipboard is off" notice to the feed.
    sockdir = tempfile.mkdtemp(prefix="pc", dir="/tmp")
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "XDG_RUNTIME_DIR": str(runtime),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "TMUX_TMPDIR": str(tmp_path),
        "PRONIS_TOKEN_DIR": str(tokens),
        "PRONIS_TOKEN_FILE": str(tokens / "surface"),
        "PRONIS_CLIPBOARD_SOCKET": f"{sockdir}/c.sock",
        "PRONIS_SURFACE_PORT": str(port),
        "PRONIS_SURFACE_UPSTREAM": "http://127.0.0.1:1",
        "PRONIS_SURFACE_NOTIFICATIONS_ROUTE": "off",
    }
    proc = subprocess.Popen([sys.executable, "-m", "surface"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 15
        while True:
            assert proc.poll() is None, proc.communicate()[1].decode()
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            assert time.monotonic() < deadline, "gateway never listened"
            time.sleep(0.1)
        assert not (runtime / "pronis-surface-feed.json").exists(), "the cache was not taken at start"
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(10) == -signal.SIGTERM
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        shutil.rmtree(sockdir, ignore_errors=True)
    assert json.loads((runtime / "pronis-surface-feed.json").read_text()) == [NOTICE]

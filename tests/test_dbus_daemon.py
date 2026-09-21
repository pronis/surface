"""The dbus_daemon owner: RequestName conflict handling, Notify handling, the real thing.

Same AF_UNIX caveat as `test_dbus_notify.py`: some sandboxes block unix-domain
sockets outright, so the end-to-end test skips itself there rather than
failing for a reason that has nothing to do with the daemon.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import socket
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from hai_surface.dbus_daemon import own_notifications

REPO_SRC = str(Path(__file__).resolve().parents[1] / "src")


async def test_request_name_conflict_is_retried_not_fatal(monkeypatch):
    """A name already held elsewhere (dunst, until stopped by hand) must not be fatal:
    the daemon keeps retrying so it starts working the moment the name frees up,
    with no restart needed."""
    import hai_surface.dbus_daemon as mod

    class _FakeConn:
        async def close(self):
            pass

    async def fake_open(bus):
        return _FakeConn()

    calls = 0

    async def losing_request_name(conn):
        nonlocal calls
        calls += 1
        return False

    monkeypatch.setattr(mod, "open_dbus_connection", fake_open)
    monkeypatch.setattr(mod, "_request_name", losing_request_name)
    monkeypatch.setattr(mod, "REQUEST_NAME_RETRY_DELAY", 0)
    gen = own_notifications()
    task = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await gen.aclose()
    assert calls >= 2


async def test_a_connection_failure_is_retried_not_fatal(monkeypatch):
    """No real bus needed: a failing connect takes the same reconnect-forever
    path route 2's monitor takes when the session bus is down."""
    calls = 0

    async def failing_open(bus):
        nonlocal calls
        calls += 1
        raise OSError("no such bus")

    import hai_surface.dbus_daemon as mod

    monkeypatch.setattr(mod, "open_dbus_connection", failing_open)
    monkeypatch.setattr(mod, "RECONNECT_DELAY", 0)
    gen = own_notifications()
    task = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await gen.aclose()
    assert calls >= 2


def _af_unix_available() -> bool:
    if shutil.which("dbus-run-session") is None:
        return False
    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
        return True
    except PermissionError:
        return False


# A fresh private bus (dbus-run-session) has no existing notification owner, so
# RequestName wins immediately here — the "dunst already owns it" conflict path
# is covered above, mocked, since reproducing a real competing owner needs a
# second daemon racing the same private bus for no extra coverage.
_DRIVER = textwrap.dedent("""
    import asyncio, json, sys, threading
    sys.path.insert(0, sys.argv[1])
    import os
    import hai_surface.dbus_daemon as daemon
    from hai_surface.dbus_daemon import own_notifications
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection

    # The sender below is this very process, standing in for a program inside
    # a cockpit terminal: the daemon has to find it by the pid the bus reports
    # for the caller, never by anything the notification itself says.
    daemon.pane_sessions = lambda: {os.getpid(): "hai-claude-9"}

    # The blocking sender runs in its own thread so its synchronous
    # send_and_get_reply never starves the asyncio daemon that must answer it
    # (both in one event loop deadlocks). It calls the two non-yielding methods
    # first and Notify last, because the daemon parks at the first Notify frame
    # it yields and stops servicing the bus until driven again.
    owned = threading.Event()
    result = {}

    def send():
        owned.wait(10)
        notifications = DBusAddress(
            "/org/freedesktop/Notifications", bus_name="org.freedesktop.Notifications",
            interface="org.freedesktop.Notifications",
        )
        sender = open_dbus_connection(bus="SESSION")
        try:
            caps = sender.send_and_get_reply(new_method_call(notifications, "GetCapabilities"))
            info = sender.send_and_get_reply(new_method_call(notifications, "GetServerInformation"))
            reply = sender.send_and_get_reply(
                new_method_call(
                    notifications, "Notify", "susssasa{sv}i",
                    ("TestApp", 0, "", "Summary text", "Body text", [], {"urgency": ("y", 2)}, -1),
                )
            )
            result["data"] = (reply.body[0], list(caps.body[0]), list(info.body))
        finally:
            sender.close()

    async def main():
        gen = own_notifications(on_owned=owned.set)
        sender_thread = threading.Thread(target=send)
        sender_thread.start()
        frame = await asyncio.wait_for(gen.__anext__(), 10)
        await gen.aclose()
        sender_thread.join(10)
        notify_id, caps, info = result["data"]
        print(json.dumps([frame, notify_id, caps, info]))

    asyncio.run(main())
    """)


_SKIP_REASON = "AF_UNIX sockets unavailable — D-Bus needs them"


@pytest.mark.skipif(not _af_unix_available(), reason=_SKIP_REASON)
def test_a_real_notify_is_owned_and_answered(tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(_DRIVER)
    result = subprocess.run(
        ["dbus-run-session", "--", sys.executable, str(driver), REPO_SRC],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    frame, notify_id, caps, info = json.loads(result.stdout.strip().splitlines()[-1])
    assert frame == {
        "type": "notification",
        "data": {
            "app_name": "TestApp",
            "summary": "Summary text",
            "body": "Body text",
            "urgency": 2,
            "terminal": "hai-claude-9",
        },
    }
    assert notify_id == 1
    assert caps == ["body"]
    assert info[0] == "hai-surface"


def test_a_notification_from_a_hook_is_traced_to_its_terminal():
    """`notify-send` run by a hook of the program in the pane: two parents up."""
    from hai_surface.dbus_daemon import session_of

    parents = {900: 800, 800: 700, 700: 1}  # notify-send -> hook shell -> claude
    assert session_of(900, {700: "hai-claude-1"}, parents.get) == "hai-claude-1"


def test_a_notification_from_outside_every_terminal_has_none():
    from hai_surface.dbus_daemon import session_of

    parents = {900: 800, 800: 1}
    assert session_of(900, {700: "hai-claude-1"}, parents.get) is None
    assert session_of(900, {}, lambda _pid: None) is None


def test_a_parent_loop_ends_the_walk():
    from hai_surface.dbus_daemon import session_of

    assert session_of(900, {700: "hai-claude-1"}, {900: 800, 800: 900}.get) is None

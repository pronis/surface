"""The dbus_daemon owner: RequestName conflict handling, Notify handling, the real thing.

Same AF_UNIX caveat as `test_dbus_notify.py`: some sandboxes block unix-domain
sockets outright, so the end-to-end test skips itself there rather than
failing for a reason that has nothing to do with the daemon.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from surface.dbus_daemon import own_notifications, tcp_peer_pid

REPO_SRC = str(Path(__file__).resolve().parents[1] / "src")


async def test_request_name_conflict_is_retried_not_fatal(monkeypatch):
    """A name already held elsewhere (dunst, until stopped by hand) must not be fatal:
    the daemon keeps retrying so it starts working the moment the name frees up,
    with no restart needed."""
    import surface.dbus_daemon as mod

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

    import surface.dbus_daemon as mod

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
    import surface.dbus_daemon as daemon
    from surface.dbus_daemon import own_notifications
    from jeepney import DBusAddress, MatchRule, message_bus, new_method_call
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
    framed = threading.Event()
    result = {}

    def send():
        owned.wait(10)
        notifications = DBusAddress(
            "/org/freedesktop/Notifications", bus_name="org.freedesktop.Notifications",
            interface="org.freedesktop.Notifications",
        )
        sender = open_dbus_connection(bus="SESSION")
        # What an app does to hear its card was clicked: subscribe to the
        # server's ActionInvoked before it notifies.
        clicked = MatchRule(type="signal", interface="org.freedesktop.Notifications",
                            member="ActionInvoked")
        sender.send_and_get_reply(message_bus.AddMatch(clicked))
        try:
            caps = sender.send_and_get_reply(new_method_call(notifications, "GetCapabilities"))
            info = sender.send_and_get_reply(new_method_call(notifications, "GetServerInformation"))
            reply = sender.send_and_get_reply(
                new_method_call(
                    notifications, "Notify", "susssasa{sv}i",
                    ("TestApp", 0, "", "Summary text", "Body text", ["default", "Open"],
                     {"urgency": ("y", 2)}, -1),
                )
            )
            result["data"] = (reply.body[0], list(caps.body[0]), list(info.body))
            with sender.filter(clicked) as signals:
                framed.set()
                result["clicked"] = list(sender.recv_until_filtered(signals, timeout=10).body)
            # Read in the app itself: the app takes its card back.
            sender.send_and_get_reply(
                new_method_call(notifications, "CloseNotification", "u", (reply.body[0],)))
        finally:
            sender.close()

    async def main():
        gen = own_notifications(on_owned=owned.set)
        sender_thread = threading.Thread(target=send)
        sender_thread.start()
        frame = await asyncio.wait_for(gen.__anext__(), 10)
        await asyncio.to_thread(framed.wait, 10)
        invoked = await daemon.invoke_default(frame["data"]["id"])
        closed = await asyncio.wait_for(gen.__anext__(), 10)
        await asyncio.to_thread(sender_thread.join, 10)
        await gen.aclose()
        notify_id, caps, info = result["data"]
        print(json.dumps([frame, notify_id, caps, info, invoked, result.get("clicked"), closed]))

    asyncio.run(main())
    """)


_SKIP_REASON = "AF_UNIX sockets unavailable — D-Bus needs them"


@pytest.mark.skipif(not _af_unix_available(), reason=_SKIP_REASON)
def test_a_real_notify_is_owned_and_answered(tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(_DRIVER)
    started = int(time.time())
    result = subprocess.run(
        ["dbus-run-session", "--", sys.executable, str(driver), REPO_SRC],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    frame, notify_id, caps, info, invoked, clicked, closed = json.loads(
        result.stdout.strip().splitlines()[-1])
    # Ids count from the run's start in seconds, so a run started later never
    # reuses one an earlier run handed out (an Activity row replayed after a restart).
    assert started <= notify_id <= time.time()
    assert frame == {
        "type": "notification",
        "data": {
            "app_name": "TestApp",
            "summary": "Summary text",
            "body": "Body text",
            "urgency": 2,
            "id": notify_id,
            "action": "default",
            "terminal": "hai-claude-9",
        },
    }
    assert caps == ["actions", "body"]
    assert info[0] == "pronis-surface"
    # A click on the card reached the app as its own default action.
    assert invoked is True
    assert clicked == [notify_id, "default"]
    # The app closing its own card is the owner having read it there.
    assert closed == {"type": "notification_closed", "data": {"id": notify_id}}


def test_a_notification_from_a_hook_is_traced_to_its_terminal():
    """`notify-send` run by a hook of the program in the pane: two parents up."""
    from surface.dbus_daemon import session_of

    parents = {900: 800, 800: 700, 700: 1}  # notify-send -> hook shell -> claude
    assert session_of(900, {700: "hai-claude-1"}, parents.get) == "hai-claude-1"


def test_a_notification_from_outside_every_terminal_has_none():
    from surface.dbus_daemon import session_of

    parents = {900: 800, 800: 1}
    assert session_of(900, {700: "hai-claude-1"}, parents.get) is None
    assert session_of(900, {}, lambda _pid: None) is None


def test_a_notification_from_outside_every_terminal_carries_its_process_chain():
    """What the window walks to the sender's own window (`hypr.focus_nearest`)."""
    from surface.dbus_daemon import traced

    parents = {900: 800, 800: 700, 700: 1}  # notify-send -> hook shell -> alacritty
    assert traced(900, {}, parents.get) == {"pids": [900, 800, 700]}
    # A cockpit terminal wins: the card opens its tab, and no chain goes out.
    assert traced(900, {800: "hai-claude-1"}, parents.get) == {"terminal": "hai-claude-1"}
    assert traced(900, {}, {900: 800, 800: 900}.get) == {"pids": [900, 800]}
    assert traced(1, {}, parents.get) == {}


def test_a_socket_is_traced_though_a_file_of_its_process_closes_during_the_scan():
    """Listing a process's open files opens one more, closed again before it is read when the
    process lists itself: it sits before the socket whenever a lower number was free."""
    lower = os.open(os.devnull, os.O_RDONLY)
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port)) as client:
            os.close(lower)
            assert tcp_peer_pid(client.getsockname()[1], port) == os.getpid()


def test_a_parent_loop_ends_the_walk():
    from surface.dbus_daemon import session_of

    assert session_of(900, {700: "hai-claude-1"}, {900: 800, 800: 900}.get) is None


# -- takeover: the avatar as the one notification surface, on any desktop ----

from surface.dbus_daemon import (  # noqa: E402
    restore_holder,
    silence_holder,
    takeover_notifications,
)


async def test_silence_waits_for_a_holder_then_records_how_to_undo_it(tmp_path):
    holders = iter([None, "shell"])
    ran = []

    async def run(argv):
        ran.append(argv)
        return True

    silenced = tmp_path / "silenced.json"
    await silence_holder(
        lambda: _value(next(holders)), lambda: False,
        silencers={"shell": ((("true", "off"),), ("true", "on"))},
        silenced_file=silenced, run=run, delay=0,
    )
    assert ran == [("true", "off")]
    assert json.loads(silenced.read_text()) == ["true", "on"]


async def test_omarchy_restarts_its_shell_so_the_name_comes_free(tmp_path, monkeypatch):
    """quickshell keeps the name for its whole life once it registered it, so
    switching the plugin off alone leaves every notification untraceable."""
    from surface import dbus_daemon

    monkeypatch.setattr(dbus_daemon.shutil, "which", lambda name: "/usr/bin/" + name)
    ran = []

    async def run(argv):
        ran.append(argv)
        return True

    await silence_holder(lambda: _value("quickshell"), lambda: False,
                         silenced_file=tmp_path / "s.json", run=run, delay=0)
    assert ran == [("omarchy-plugin-disable", "omarchy.notifications"),
                   ("omarchy-restart-shell",)]


async def test_a_failed_step_stops_the_rest_and_is_retried(tmp_path, monkeypatch):
    from surface import dbus_daemon

    monkeypatch.setattr(dbus_daemon.shutil, "which", lambda name: "/usr/bin/" + name)
    ran = []

    async def run(argv):
        ran.append(argv)
        return argv != ("fails-once",) or len(ran) > 1

    silenced = tmp_path / "silenced.json"
    await silence_holder(
        lambda: _value("shell"), lambda: False,
        silencers={"shell": ((("fails-once",), ("true",)), ("true", "on"))},
        silenced_file=silenced, run=run, delay=0,
    )
    assert ran == [("fails-once",), ("fails-once",), ("true",)]  # no step after a failure
    assert silenced.exists()


async def test_an_unknown_holder_is_left_alone(tmp_path):
    ran = []
    silenced = tmp_path / "silenced.json"
    await silence_holder(
        lambda: _value("plasmashell"), lambda: False,
        silencers={"shell": ((("true",),), ("true",))}, silenced_file=silenced,
        run=lambda argv: ran.append(argv), delay=0,
    )
    assert ran == [] and not silenced.exists()


async def test_owning_the_name_needs_no_silencing(tmp_path):
    asked = []
    await silence_holder(lambda: asked.append(1), lambda: True,
                         silenced_file=tmp_path / "s.json", delay=0)
    assert asked == []


def test_restore_undoes_only_what_was_silenced(tmp_path):
    silenced = tmp_path / "silenced.json"
    assert restore_holder(silenced) == 0  # nothing silenced: nothing to do
    silenced.write_text(json.dumps(["false"]))
    assert restore_holder(silenced) != 0 and silenced.exists()  # kept for the next stop
    silenced.write_text(json.dumps(["true"]))
    assert restore_holder(silenced) == 0 and not silenced.exists()


async def test_takeover_drops_the_monitors_copies_once_the_name_is_owned():
    watched = asyncio.Event()
    owned_now = asyncio.Event()
    monitor_may_go_on = asyncio.Event()

    async def own(on_owned):
        await watched.wait()  # the shell held the name first; then it came free
        on_owned()
        owned_now.set()
        yield {"from": "daemon"}

    async def watch():
        yield {"from": "monitor-while-held-elsewhere"}
        watched.set()
        await owned_now.wait()
        yield {"from": "monitor-copy-of-a-daemon-call"}
        monitor_may_go_on.set()
        await asyncio.Event().wait()

    async def silence(is_owned):
        return None

    source = takeover_notifications(own=own, watch=watch, silence=silence)
    got = [await asyncio.wait_for(anext(source), 2) for _ in range(2)]
    await asyncio.wait_for(monitor_may_go_on.wait(), 2)
    with pytest.raises(TimeoutError):  # the copy was offered and dropped
        await asyncio.wait_for(anext(source), 0.2)
    await source.aclose()
    assert [f["from"] for f in got] == ["monitor-while-held-elsewhere", "daemon"]


async def _value(v):
    return v


async def test_the_restore_record_exists_before_the_first_step_runs(tmp_path):
    silenced = tmp_path / "silenced.json"
    seen = []

    async def run(argv):
        seen.append(silenced.exists())  # a crash after this step must leave a way back
        return False

    owned = iter([False, True])
    await silence_holder(
        lambda: _value("shell"), lambda: next(owned),
        silencers={"shell": ((("true", "off"),), ("true", "on"))},
        silenced_file=silenced, run=run, delay=0,
    )
    assert seen == [True] and json.loads(silenced.read_text()) == ["true", "on"]


async def test_an_unwritable_record_runs_no_step_and_does_not_kill_the_task(tmp_path):
    blocker = tmp_path / "state"
    blocker.write_text("a file where the folder should be")
    ran = []

    async def run(argv):
        ran.append(argv)
        return True

    owned = iter([False, False, True])
    await silence_holder(
        lambda: _value("shell"), lambda: next(owned),
        silencers={"shell": ((("true", "off"),), ("true", "on"))},
        silenced_file=blocker / "silenced.json", run=run, delay=0,
    )
    assert ran == []  # silencing with no record to undo it would strand the owner


_MALFORMED = textwrap.dedent("""
    import asyncio, json, sys, threading
    sys.path.insert(0, sys.argv[1])
    from surface.dbus_daemon import own_notifications
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection

    owned = threading.Event()
    result = {}

    def send():
        owned.wait(10)
        notifications = DBusAddress(
            "/org/freedesktop/Notifications", bus_name="org.freedesktop.Notifications",
            interface="org.freedesktop.Notifications")
        sender = open_dbus_connection(bus="SESSION")
        try:
            for name, signature, body in (
                    ("Notify", "s", ("only one",)),
                    ("Notify", "uuuuuuuu", (1, 2, 3, 4, 5, 6, 7, 8)),
                    ("CloseNotification", "ss", ("a", "b"))):
                reply = sender.send_and_get_reply(
                    new_method_call(notifications, name, signature, body), timeout=10)
                result[name + signature] = reply.header.message_type.name
            reply = sender.send_and_get_reply(new_method_call(
                notifications, "Notify", "susssasa{sv}i",
                ("TestApp", 0, "", "Summary", "Body", [], {}, -1)), timeout=10)
            result["good"] = reply.header.message_type.name
        finally:
            sender.close()

    async def main():
        gen = own_notifications(on_owned=owned.set)
        thread = threading.Thread(target=send)
        thread.start()
        frame = await asyncio.wait_for(gen.__anext__(), 20)
        await asyncio.to_thread(thread.join, 10)
        await gen.aclose()
        print(json.dumps([result, frame["data"]["summary"]]))

    asyncio.run(main())
    """)


@pytest.mark.skipif(not _af_unix_available(), reason=_SKIP_REASON)
def test_a_malformed_call_gets_an_error_and_the_daemon_keeps_serving(tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(_MALFORMED)
    run = subprocess.run(["dbus-run-session", "--", sys.executable, str(driver), REPO_SRC],
                         capture_output=True, text=True, timeout=40)
    assert run.returncode == 0, run.stderr
    result, summary = json.loads(run.stdout.strip().splitlines()[-1])
    assert result == {"Notifys": "error", "Notifyuuuuuuuu": "error",
                      "CloseNotificationss": "error", "good": "method_return"}
    assert summary == "Summary"

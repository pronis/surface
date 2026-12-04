"""The dbus_notify monitor: hint-to-urgency mapping, framing, and the real thing.

The end-to-end case needs a session bus (`dbus-run-session`), so nothing here
ever touches the real desktop bus. Some sandboxes block AF_UNIX sockets
outright — D-Bus is unix-domain-socket-only — so that one test skips itself
where the socket family isn't available: a limitation of the box, not the
monitor (hai-senses' `tests/test_dbus_notify.py` hit the same wall and made
the same call).

It does not shell out to `notify-send`: the only activatable
`org.freedesktop.Notifications` daemon on this machine is X11-only and dies
without a display, which the gate's own `unset DISPLAY` guarantees. Instead
the driver owns the bus name itself with a stub `RequestName` call and sends
the `Notify` method call directly, so the test proves the monitor's own
`BecomeMonitor` path without depending on a desktop notification server.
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

from pronis_surface.dbus_notify import dbus_notifications, urgency_of

REPO_SRC = str(Path(__file__).resolve().parents[1] / "src")


@pytest.mark.parametrize(
    ("hints", "expected"),
    [
        ({}, 1),
        ({"urgency": ("y", 0)}, 0),
        ({"urgency": ("y", 1)}, 1),
        ({"urgency": ("y", 2)}, 2),
    ],
)
def test_urgency_of_reads_the_hint_byte(hints, expected):
    assert urgency_of(hints) == expected


def _af_unix_available() -> bool:
    if shutil.which("dbus-run-session") is None:
        return False
    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
        return True
    except PermissionError:
        return False


# Waits on the monitor's own readiness signal (set once BecomeMonitor has
# actually registered) instead of sleeping a guessed duration before firing
# the toast — service activation latency on top of registration made a fixed
# sleep an intermittent race.
_DRIVER = textwrap.dedent("""
    import asyncio, json, sys, threading
    sys.path.insert(0, sys.argv[1])
    from pronis_surface.dbus_notify import dbus_notifications
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection

    async def main():
        ready = asyncio.Event()
        loop = asyncio.get_running_loop()
        gen = dbus_notifications(on_ready=lambda: loop.call_soon_threadsafe(ready.set))

        async def send_once():
            await asyncio.wait_for(ready.wait(), 10)
            bus = DBusAddress(
                "/org/freedesktop/DBus", bus_name="org.freedesktop.DBus",
                interface="org.freedesktop.DBus",
            )
            stub = open_dbus_connection(bus="SESSION")
            reply = stub.send_and_get_reply(
                new_method_call(bus, "RequestName", "su", ("org.freedesktop.Notifications", 0))
            )
            if reply.body[0] != 1:  # 1 == DBUS_REQUEST_NAME_REPLY_PRIMARY_OWNER
                print(json.dumps([]))
                sys.exit(1)
            notifications = DBusAddress(
                "/org/freedesktop/Notifications", bus_name="org.freedesktop.Notifications",
                interface="org.freedesktop.Notifications",
            )
            sender = open_dbus_connection(bus="SESSION")
            notify = new_method_call(
                notifications, "Notify", "susssasa{sv}i",
                ("TestApp", 0, "", "Summary text", "Body text", [], {"urgency": ("y", 2)}, -1),
            )
            sender.send(notify)

        asyncio.create_task(send_once())
        frame = await asyncio.wait_for(gen.__anext__(), 10)
        print(json.dumps([frame]))

    asyncio.run(main())
    """)


_SKIP_REASON = "AF_UNIX sockets unavailable — D-Bus needs them"


@pytest.mark.skipif(not _af_unix_available(), reason=_SKIP_REASON)
def test_a_real_toast_is_monitored_and_forwarded(tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(_DRIVER)
    result = subprocess.run(
        ["dbus-run-session", "--", sys.executable, str(driver), REPO_SRC],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    frames = json.loads(result.stdout.strip().splitlines()[-1])
    assert len(frames) == 1
    assert frames[0] == {
        "type": "notification",
        "data": {
            "app_name": "TestApp",
            "summary": "Summary text",
            "body": "Body text",
            "urgency": 2,
        },
    }


async def test_a_connection_failure_is_retried_not_fatal(monkeypatch):
    """No real bus needed: a failing connect takes the same reconnect-forever
    path `sources.bus_events` takes when the engine is down — proven here by
    watching it actually try more than once rather than giving up."""
    calls = 0

    async def failing_open(bus):
        nonlocal calls
        calls += 1
        raise OSError("no such bus")

    import pronis_surface.dbus_notify as mod

    monkeypatch.setattr(mod, "open_dbus_connection", failing_open)
    monkeypatch.setattr(mod, "RECONNECT_DELAY", 0)
    gen = dbus_notifications()
    task = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await gen.aclose()
    assert calls >= 2


async def test_a_refused_become_monitor_is_not_taken_for_success():
    """The bus can answer BecomeMonitor with an error (a policy that forbids monitors):
    reading that reply as success would report a live monitor that sees nothing."""
    import itertools

    from jeepney import new_error

    from pronis_surface import dbus_notify

    class Refusing:
        outgoing_serial = itertools.count(1)

        async def send(self, msg, serial=None):
            msg.header.serial = serial
            self.sent = msg

        async def receive(self):
            return new_error(self.sent, "org.freedesktop.DBus.Error.AccessDenied", "s", ("no",))

    with pytest.raises(OSError, match="AccessDenied"):
        await dbus_notify._become_monitor(Refusing())

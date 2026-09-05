"""Session-bus notification daemon: V2-5c route 1 — own the name, don't just watch.

`org.freedesktop.DBus.RequestName("org.freedesktop.Notifications", REPLACE_EXISTING)`
makes this connection the notification server itself, the way dunst/mako already
are. Per the D-Bus spec ("Message Bus Names"), `REPLACE_EXISTING` only succeeds
against a current owner that itself asked `ALLOW_REPLACEMENT` — dunst does not,
so taking the name over requires dunst stopped first (`~/.local/share/dbus-1/
services/org.freedesktop.Notifications.service`, installed by a human outside
any sandboxed task, is what makes this process win future activation too).
Until that manual step happens, `RequestName` simply keeps losing to dunst and
this pump forwards nothing — a no-op, not a crash, so it is safe to leave
running by default.

Once the name is owned, every `Notify` call is answered directly (no existing
daemon left to pop it) and forwarded as the same `{"type": "notification",
"data": {...}}` bus frame route 2's monitor already produced, so `translate.py`
and the avatar need no change. This is the only route that can make the avatar
the *sole* notification surface; route 2 (`dbus_notify.py`) stays as the
shadow-mode fallback.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import AsyncIterator, Callable

from jeepney import (
    DBusAddress,
    HeaderFields,
    MessageType,
    new_error,
    new_method_call,
    new_method_return,
)
from jeepney.io.asyncio import open_dbus_connection

from hai_surface.dbus_notify import urgency_of

logger = logging.getLogger(__name__)

RECONNECT_DELAY = 2.0
REQUEST_NAME_RETRY_DELAY = 5.0
NAME_FLAG_REPLACE_EXISTING = 0x2
REQUEST_NAME_REPLY_PRIMARY_OWNER = 1

NOTIFICATIONS_PATH = "/org/freedesktop/Notifications"
NOTIFICATIONS_NAME = "org.freedesktop.Notifications"
NOTIFICATIONS_INTERFACE = "org.freedesktop.Notifications"

_BUS = DBusAddress(
    "/org/freedesktop/DBus", bus_name="org.freedesktop.DBus", interface="org.freedesktop.DBus"
)

# GetServerInformation reply: (name, vendor, version, spec_version).
_SERVER_INFO = ("hai-surface", "HAI OS", "0.1", "1.2")
# No "actions"/"sound" etc.: nothing here renders a button or plays audio yet.
_CAPABILITIES = ("body",)


async def _request_name(conn) -> bool:
    """Ask to own the well-known name; True only if we became the primary owner."""
    serial = next(conn.outgoing_serial)
    request = new_method_call(
        _BUS, "RequestName", "su", (NOTIFICATIONS_NAME, NAME_FLAG_REPLACE_EXISTING)
    )
    await conn.send(request, serial=serial)
    while True:
        msg = await conn.receive()
        if msg.header.fields.get(HeaderFields.reply_serial) == serial:
            return msg.body[0] == REQUEST_NAME_REPLY_PRIMARY_OWNER


def _is_notifications_call(msg) -> bool:
    fields = msg.header.fields
    return (
        msg.header.message_type == MessageType.method_call
        and fields.get(HeaderFields.path) == NOTIFICATIONS_PATH
        and fields.get(HeaderFields.interface) in (None, NOTIFICATIONS_INTERFACE)
    )


async def _reply(conn, msg, signature: str | None, body: tuple) -> None:
    await conn.send(new_method_return(msg, signature, body))


async def _handle_call(conn, msg, next_id: Callable[[], int]) -> dict | None:
    """Answer one `org.freedesktop.Notifications` call; return a bus frame if it was `Notify`."""
    member = msg.header.fields.get(HeaderFields.member)
    if member == "Notify":
        app_name, _replaces_id, _icon, summary, body, _actions, hints, _expire = msg.body
        notification_id = next_id()
        await _reply(conn, msg, "u", (notification_id,))
        return {
            "type": "notification",
            "data": {
                "app_name": app_name,
                "summary": summary,
                "body": body,
                "urgency": urgency_of(hints),
            },
        }
    if member == "GetCapabilities":
        await _reply(conn, msg, "as", (list(_CAPABILITIES),))
    elif member == "GetServerInformation":
        await _reply(conn, msg, "ssss", _SERVER_INFO)
    elif member == "CloseNotification":
        await _reply(conn, msg, None, ())
    else:
        error = new_error(
            msg, "org.freedesktop.DBus.Error.UnknownMethod", "s", (f"Unknown method {member}",)
        )
        await conn.send(error)
    return None


async def own_notifications(
    bus: str = "SESSION", *, on_owned: Callable[[], None] | None = None
) -> AsyncIterator[dict]:
    """Every desktop `Notify` call, forever, answered directly as the notification server.

    Reconnects on any bus failure; retries `RequestName` on its own delay when
    the name is still held elsewhere (dunst, until stopped by hand) rather than
    treating that as fatal — the daemon is meant to sit idle until the manual
    takeover step happens, then start working without a restart.
    """
    next_id = itertools.count(1).__next__
    while True:
        try:
            conn = await open_dbus_connection(bus)
            try:
                if not await _request_name(conn):
                    logger.info(
                        "%s already owned elsewhere (dunst?); retrying in %ss",
                        NOTIFICATIONS_NAME,
                        REQUEST_NAME_RETRY_DELAY,
                    )
                    await conn.close()
                    await asyncio.sleep(REQUEST_NAME_RETRY_DELAY)
                    continue
                if on_owned is not None:
                    on_owned()
                while True:
                    msg = await conn.receive()
                    if not _is_notifications_call(msg):
                        continue
                    frame = await _handle_call(conn, msg, next_id)
                    if frame is not None:
                        yield frame
            finally:
                await conn.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no session bus is normal, not fatal
            logger.info("dbus notification daemon disconnected (%s); retrying", exc)
        await asyncio.sleep(RECONNECT_DELAY)

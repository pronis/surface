"""Session-bus notification monitor: V2-5b route 2 (shadow), never route 1.

`org.freedesktop.DBus.Monitoring.BecomeMonitor` puts this connection into the
bus daemon's read-only monitor mode, so every `Notify` call to
`org.freedesktop.Notifications` is observed without this sidecar owning that
name — whatever already answers it (dunst, mako, the DE) keeps popping,
unchanged. Each call is forwarded as the same `{"type": "notification", "data":
{...}}` bus frame `translate.Translator.named` already turns into the avatar
toast (V2-5a); suppressing the desktop's own popup is route 1, V2-5c, and does
not happen here.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable

from jeepney import DBusAddress, HeaderFields, MessageType, new_method_call
from jeepney.io.asyncio import open_dbus_connection

logger = logging.getLogger(__name__)

RECONNECT_DELAY = 2.0

_MONITORING = DBusAddress(
    "/org/freedesktop/DBus",
    bus_name="org.freedesktop.DBus",
    interface="org.freedesktop.DBus.Monitoring",
)
# No eavesdrop= match keyword: BecomeMonitor rejects one, monitors eavesdrop implicitly.
_NOTIFY_RULE = "interface='org.freedesktop.Notifications',member='Notify'"


def urgency_of(hints: dict) -> int:
    """The `Notify` hints dict's `urgency` byte (0/1/2), or 1 (normal) if absent."""
    urgency = hints.get("urgency")
    return urgency[1] if urgency else 1


async def _become_monitor(conn) -> None:
    """Register as a monitor and consume its own reply.

    No filter is registered for it: a fresh connection sees nothing before the
    daemon has processed this call, so the first message after the matching
    reply is always the reply itself, and everything after that is a
    monitored `Notify` copy.
    """
    serial = next(conn.outgoing_serial)
    await conn.send(
        new_method_call(_MONITORING, "BecomeMonitor", "asu", ([_NOTIFY_RULE], 0)), serial=serial
    )
    while True:
        msg = await conn.receive()
        if msg.header.fields.get(HeaderFields.reply_serial) == serial:
            if msg.header.message_type == MessageType.error:
                name = msg.header.fields.get(HeaderFields.error_name, "an error")
                raise OSError(f"BecomeMonitor refused: {name}")  # the reconnect loop logs it
            return


async def dbus_notifications(
    bus: str = "SESSION", *, on_ready: Callable[[], None] | None = None
) -> AsyncIterator[dict]:
    """Every desktop `Notify` call, forever, as a `notification` bus frame.

    Reconnects on any failure — no session bus at all, the daemon restarting —
    the same way `sources.bus_events` does: a monitor with nothing to watch is
    not fatal to the gateway. `on_ready` fires once `BecomeMonitor` has
    actually registered, so a test can wait for the monitor to be live instead
    of guessing with a sleep.
    """
    while True:
        try:
            conn = await open_dbus_connection(bus)
            try:
                await _become_monitor(conn)
                if on_ready is not None:
                    on_ready()
                while True:
                    msg = await conn.receive()
                    if msg.header.message_type != MessageType.method_call:
                        continue
                    if msg.header.fields.get(HeaderFields.member) != "Notify":
                        continue
                    app_name, _replaces_id, _icon, summary, body, _actions, hints, _expire = (
                        msg.body
                    )
                    yield {
                        "type": "notification",
                        "data": {
                            "app_name": app_name,
                            "summary": summary,
                            "body": body,
                            "urgency": urgency_of(hints),
                        },
                    }
            finally:
                await conn.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no session bus is normal, not fatal
            logger.info("dbus notification monitor disconnected (%s); retrying", exc)
        await asyncio.sleep(RECONNECT_DELAY)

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

from hai_surface import terminal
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


#: How long the bus may take to name a sender's pid before its notification
#: goes out without a terminal.
LOOKUP_TIMEOUT = 1.0


async def _call(conn, request):
    """Send one method call and return its reply, dropping whatever arrives first."""
    serial = next(conn.outgoing_serial)
    await conn.send(request, serial=serial)
    while True:
        msg = await conn.receive()
        if msg.header.fields.get(HeaderFields.reply_serial) == serial:
            return msg


async def _request_name(conn) -> bool:
    """Ask to own the well-known name; True only if we became the primary owner."""
    reply = await _call(conn, new_method_call(
        _BUS, "RequestName", "su", (NOTIFICATIONS_NAME, NAME_FLAG_REPLACE_EXISTING)
    ))
    return reply.body[0] == REQUEST_NAME_REPLY_PRIMARY_OWNER


async def _owner_pid(conn) -> int | None:
    """The pid currently holding the notifications name, or None if it cannot be asked.

    The guess this used to log ("dunst?") sent a whole debugging session after the
    wrong process: on a Plasma desktop the holder is plasmashell, which keeps the
    name whether or not its tray applet exists and never allows replacement.
    """
    try:
        owner = await _call(conn, new_method_call(_BUS, "GetNameOwner", "s", (NOTIFICATIONS_NAME,)))
        if owner.header.message_type is MessageType.error:
            return None
        pid = await _call(
            conn, new_method_call(_BUS, "GetConnectionUnixProcessID", "s", (owner.body[0],))
        )
        if pid.header.message_type is MessageType.error:
            return None
        return pid.body[0]
    except Exception:  # the bus went away mid-question; the retry below is the answer
        return None


def pane_sessions() -> dict[int, str]:
    """Every cockpit terminal's pane process, by pid, to its session name."""
    result = terminal._tmux("list-panes", "-a", "-F", "#{pane_pid}\t#{session_name}")
    if result.returncode != 0:
        return {}  # no tmux server yet: no terminal is open
    panes = {}
    for line in result.stdout.splitlines():
        pid, _, name = line.partition("\t")
        if pid.isdigit() and terminal.SESSION_RE.match(name):
            panes[int(pid)] = name
    return panes


def parent_pid(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as status:
            for line in status:
                if line.startswith("PPid:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def session_of(
    pid: int, panes: dict[int, str], parent_of: Callable[[int], int | None]
) -> str | None:
    """The terminal `pid` runs in: its own pane, or the nearest ancestor's.

    A notification is rarely sent by the pane's own program — Claude Code's
    hooks run `notify-send` as a grandchild — so the whole ancestry counts.
    """
    seen = set()
    while pid and pid > 1 and pid not in seen:
        if pid in panes:
            return panes[pid]
        seen.add(pid)
        pid = parent_of(pid)
    return None


async def _sender_terminal(msg, bus: str) -> str | None:
    """Which cockpit terminal sent `msg`, or None.

    Read off the process tree of the pid the bus itself reports for the caller,
    never off anything in the notification, so a notification cannot point a
    click at a terminal it did not come from. Asked before the reply goes out:
    `notify-send` waits for that reply, so its pid is still alive to be walked.
    """
    sender = msg.header.fields.get(HeaderFields.sender)
    if not sender:
        return None
    try:
        # ponytail: one bus connection per Notify, which keeps the reply loop
        # above free of interleaved lookups; hold one open if bursts ever matter.
        lookup = await open_dbus_connection(bus)
        try:
            reply = await asyncio.wait_for(_call(lookup, new_method_call(
                _BUS, "GetConnectionUnixProcessID", "s", (sender,)
            )), LOOKUP_TIMEOUT)
        finally:
            await lookup.close()
        if reply.header.message_type != MessageType.method_return:
            return None
        pid = int(reply.body[0])
        return await asyncio.to_thread(lambda: session_of(pid, pane_sessions(), parent_pid))
    except Exception as exc:  # noqa: BLE001 - an untagged notification beats a lost one
        logger.info("could not tell which terminal sent a notification (%s)", exc)
        return None


def _is_notifications_call(msg) -> bool:
    fields = msg.header.fields
    return (
        msg.header.message_type == MessageType.method_call
        and fields.get(HeaderFields.path) == NOTIFICATIONS_PATH
        and fields.get(HeaderFields.interface) in (None, NOTIFICATIONS_INTERFACE)
    )


async def _reply(conn, msg, signature: str | None, body: tuple) -> None:
    await conn.send(new_method_return(msg, signature, body))


async def _handle_call(
    conn, msg, next_id: Callable[[], int], bus: str = "SESSION"
) -> dict | None:
    """Answer one `org.freedesktop.Notifications` call; return a bus frame if it was `Notify`."""
    member = msg.header.fields.get(HeaderFields.member)
    if member == "Notify":
        app_name, _replaces_id, _icon, summary, body, _actions, hints, _expire = msg.body
        sent_from = await _sender_terminal(msg, bus)
        notification_id = next_id()
        await _reply(conn, msg, "u", (notification_id,))
        data = {
            "app_name": app_name,
            "summary": summary,
            "body": body,
            "urgency": urgency_of(hints),
        }
        if sent_from:
            data["terminal"] = sent_from
        return {"type": "notification", "data": data}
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
                        "%s is held by pid %s; retrying in %ss",
                        NOTIFICATIONS_NAME,
                        await _owner_pid(conn),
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
                    frame = await _handle_call(conn, msg, next_id, bus)
                    if frame is not None:
                        yield frame
            finally:
                await conn.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no session bus is normal, not fatal
            logger.info("dbus notification daemon disconnected (%s); retrying", exc)
        await asyncio.sleep(RECONNECT_DELAY)

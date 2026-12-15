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
import contextlib
import itertools
import json
import logging
import os
import shutil
import subprocess
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from jeepney import (
    DBusAddress,
    HeaderFields,
    MessageType,
    new_error,
    new_method_call,
    new_method_return,
    new_signal,
)
from jeepney.io.asyncio import open_dbus_connection

from surface import statefile, terminal
from surface.dbus_notify import urgency_of
from surface.name import NAME
from surface.pick_path import state_file
from surface.pronis_env import env as read_env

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
_SERVER_INFO = ("pronis-surface", NAME, "0.1", "1.2")
# "actions" so an app hands over its "default" action: a click on its card
# invokes it (`invoke_default`), which is how WhatsApp in Brave opens its own
# tab. No other action is drawn as a button, and nothing plays a sound.
_CAPABILITIES = ("actions", "body")
_SIGNALS = DBusAddress(NOTIFICATIONS_PATH, interface=NOTIFICATIONS_INTERFACE)
# The connection that owns the name while it does: signals about a notification
# must come from the server that answered its Notify, or its app ignores them.
_OWNER: dict = {"conn": None}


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
    return next((panes[p] for p in ancestry(pid, parent_of) if p in panes), None)


def ancestry(pid: int, parent_of: Callable[[int], int | None]) -> list[int]:
    """`pid` and its ancestors, nearest first, short of pid 1; a loop ends it."""
    chain: list[int] = []
    while pid and pid > 1 and pid not in chain:
        chain.append(pid)
        pid = parent_of(pid)
    return chain


def traced(pid: int, panes: dict[int, str], parent_of: Callable[[int], int | None]) -> dict:
    """Where a notification from `pid` leads: its cockpit terminal, else the
    sender's process chain, which the window walks to the nearest process that
    owns a window (`hypr.focus_nearest`) — `notify-send` itself never does."""
    chain = ancestry(pid, parent_of)
    name = next((panes[p] for p in chain if p in panes), None)
    return {"terminal": name} if name else {"pids": chain} if chain else {}


def tcp_peer_pid(port: int, server_port: int) -> int | None:
    """The local process holding the client end of a TCP connection to this
    process: the `/proc/net` row whose local port is the peer's, then the pid
    with that row's socket inode among its open files."""
    inode = None
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(table).read_text(encoding="ascii").splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            if (int(fields[1].rsplit(":", 1)[1], 16) == port
                    and int(fields[2].rsplit(":", 1)[1], 16) == server_port):
                inode = fields[9]
                break
        if inode:
            break
    if not inode or inode == "0":
        return None
    target = f"socket:[{inode}]"
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            fds = list((proc / "fd").iterdir())
        except OSError:
            continue  # another user's process, or gone mid-scan
        for fd in fds:
            # A file closed since the listing is skipped alone, never its whole process.
            with contextlib.suppress(OSError):
                if os.readlink(fd) == target:
                    return int(proc.name)
    return None


def socket_terminal(port: int, server_port: int) -> str | None:
    """Which cockpit terminal opened a socket to this process, or None: the
    same pane walk as a bus caller's, from the pid the kernel reports."""
    panes = pane_sessions()
    if not panes:
        return None
    pid = tcp_peer_pid(port, server_port)
    return session_of(pid, panes, parent_pid) if pid else None


async def _sender(msg, bus: str) -> dict:
    """Where `msg` came from (`traced`), or {} when the bus cannot say.

    Read off the process tree of the pid the bus itself reports for the caller,
    never off anything in the notification, so a notification cannot point a
    click at a terminal it did not come from. Asked before the reply goes out:
    `notify-send` waits for that reply, so its pid is still alive to be walked.
    """
    sender = msg.header.fields.get(HeaderFields.sender)
    if not sender:
        return {}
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
            return {}
        pid = int(reply.body[0])
        return await asyncio.to_thread(lambda: traced(pid, pane_sessions(), parent_pid))
    except Exception as exc:  # noqa: BLE001 - an untagged notification beats a lost one
        logger.info("could not tell which terminal sent a notification (%s)", exc)
        return {}


def _is_notifications_call(msg) -> bool:
    fields = msg.header.fields
    return (
        msg.header.message_type == MessageType.method_call
        and fields.get(HeaderFields.path) == NOTIFICATIONS_PATH
        and fields.get(HeaderFields.interface) in (None, NOTIFICATIONS_INTERFACE)
    )


async def _reply(conn, msg, signature: str | None, body: tuple) -> None:
    await conn.send(new_method_return(msg, signature, body))


#: The argument signatures of the calls whose body `_handle_call` unpacks.
_SIGNATURES = {"Notify": "susssasa{sv}i", "CloseNotification": "u"}


async def _handle_call(
    conn, msg, next_id: Callable[[], int], bus: str = "SESSION"
) -> dict | None:
    """Answer one `org.freedesktop.Notifications` call; return a bus frame for
    `Notify` and `CloseNotification`."""
    member = msg.header.fields.get(HeaderFields.member)
    signature = msg.header.fields.get(HeaderFields.signature)
    if member in _SIGNATURES and signature != _SIGNATURES[member]:
        # A wrong call is that caller's error, never a reason to drop the connection
        # (and the name) every other app's notifications ride on.
        await conn.send(new_error(
            msg, "org.freedesktop.DBus.Error.InvalidArgs", "s",
            (f"{member} takes ({_SIGNATURES[member]})",)))
        return None
    if member == "Notify":
        app_name, _replaces_id, _icon, summary, body, actions, hints, _expire = msg.body
        sent_from = await _sender(msg, bus)
        notification_id = next_id()
        await _reply(conn, msg, "u", (notification_id,))
        data = {
            "app_name": app_name,
            "summary": summary,
            "body": body,
            "urgency": urgency_of(hints),
            "id": notification_id,
        }
        # Actions come as (key, label) pairs; only the default one is offered.
        if "default" in actions[::2]:
            data["action"] = "default"
        data.update(sent_from)
        return {"type": "notification", "data": data}
    if member == "GetCapabilities":
        await _reply(conn, msg, "as", (list(_CAPABILITIES),))
    elif member == "GetServerInformation":
        await _reply(conn, msg, "ssss", _SERVER_INFO)
    elif member == "CloseNotification":
        await _reply(conn, msg, None, ())
        # An app takes its own card back once the owner has read it there (a
        # messenger whose chat was opened): the cockpit fades that notice.
        (notification_id,) = msg.body
        return {"type": "notification_closed", "data": {"id": notification_id}}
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
    # Counted from now in seconds, not from 1: an Activity row replayed after a
    # restart still names its own notification, never one this run handed out.
    # shortcut: assumes a run averaged under one notification a second; a saved
    # counter if that ever stops holding.
    next_id = itertools.count(int(time.time())).__next__
    last_holder = None
    while True:
        try:
            conn = await open_dbus_connection(bus)
            try:
                if not await _request_name(conn):
                    holder = await _owner_pid(conn)
                    # Once per holder, not once per retry: on Omarchy's takeover
                    # route losing to the shell is the steady state.
                    if holder != last_holder:
                        logger.info(
                            "%s is held by pid %s; retrying every %ss",
                            NOTIFICATIONS_NAME, holder, REQUEST_NAME_RETRY_DELAY,
                        )
                        last_holder = holder
                    await conn.close()
                    await asyncio.sleep(REQUEST_NAME_RETRY_DELAY)
                    continue
                _OWNER["conn"] = conn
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
                _OWNER["conn"] = None
                await conn.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no session bus is normal, not fatal
            logger.info("dbus notification daemon disconnected (%s); retrying", exc)
        await asyncio.sleep(RECONNECT_DELAY)



async def invoke_default(notification_id: int) -> bool:
    """Tell the app behind `notification_id` its card was clicked, then close it.

    The app does what a click means to it: a browser raises the tab that sent
    the notification, a messenger opens the chat. False when this process does
    not own the name (route `monitor`, or the desktop kept it), since a signal
    from anyone but the server is ignored.
    """
    conn = _OWNER["conn"]
    if conn is None:
        return False
    await conn.send(new_signal(_SIGNALS, "ActionInvoked", "us", (notification_id, "default")))
    # Reason 2: dismissed by the user. The app forgets the notification.
    await conn.send(new_signal(_SIGNALS, "NotificationClosed", "uu", (notification_id, 2)))
    return True


#: How to stop the popups of whichever desktop holds the notifications name
#: without taking the name from it, keyed by the holder's process name. Each
#: entry is (silence argv, restore argv); it applies only where its command is
#: installed. Each entry is (the commands that silence it, run in order; the
#: command that restores it). An owner not listed here keeps popping beside the
#: avatar.
#: - quickshell on Omarchy: once registered, the shell holds the name for its
#:   whole lifetime, even with its plugin off (measured 2026-09-25). A shell
#:   restarted with the plugin off never registers it, so the daemon takes the
#:   name and can trace each sender to its terminal (measured 2026-09-29).
SILENCERS: dict[str, tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]] = {
    "quickshell": (
        (("omarchy-plugin-disable", "omarchy.notifications"), ("omarchy-restart-shell",)),
        ("omarchy-plugin-enable", "omarchy.notifications"),
    ),
}
#: Where the restore argv waits for `pronis-surface --restore-notifications`, which
#: `pronis-surface.service` runs as ExecStopPost — after a crash too.
def silenced_path() -> Path:
    return Path(read_env("PRONIS_SURFACE_SILENCED_FILE") or state_file("surface", "silenced.json")).expanduser()


SILENCE_RETRY_DELAY = 5.0


def _comm(pid: int | None) -> str | None:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip() if pid else None
    except OSError:
        return None


async def _run(argv) -> bool:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
    except OSError:
        return False
    return await proc.wait() == 0


async def silence_holder(
    holder, is_owned, *, silencers=SILENCERS, silenced_file=None, run=_run,
    delay: float = SILENCE_RETRY_DELAY,
) -> None:
    """Stop the current holder's popups, once, recording how to undo it.

    `holder()` names the process holding the notifications name (None when
    nobody does yet); retried until there is one, since at login this process
    can start before the desktop's shell. Returns without doing anything once
    this process owns the name itself, or for a holder with no known silencer.
    """
    silenced_file = silenced_file or silenced_path()
    while not is_owned():
        comm = await holder()
        if comm is not None:
            entry = silencers.get(comm)
            if entry is None or shutil.which(entry[0][0][0]) is None:
                logger.info("no known way to silence %s's popups; they continue beside "
                            "the avatar", comm)
                return
            steps, restore = entry
            # The way back is on disk before the first step: a crash between a step
            # and the record would leave the owner's popups off for good.
            try:
                statefile.write_json(silenced_file, list(restore))
            except OSError as exc:
                logger.warning("cannot record how to restore %s's popups (%s); not "
                               "silencing them", comm, exc)
                await asyncio.sleep(delay)
                continue
            for step in steps:
                if not await run(step):
                    break
            else:
                logger.info("%s's popups switched off; the avatar shows notifications", comm)
                return
        await asyncio.sleep(delay)


def restore_holder(silenced_file: Path | None = None) -> int:
    """Undo `silence_holder`, if it did anything: the desktop pops again."""
    silenced_file = silenced_file or silenced_path()
    try:
        restore = json.loads(silenced_file.read_text())
    except (OSError, ValueError):
        return 0
    rc = subprocess.run(restore, check=False).returncode
    if rc == 0:
        silenced_file.unlink(missing_ok=True)
    return rc


async def takeover_notifications(
    bus: str = "SESSION", *, own=None, watch=None, silence=None,
) -> AsyncIterator[dict]:
    """Every notification on the avatar and only there, whatever the desktop.

    The daemon asks for the name; where nothing holds it (or a holder allows
    replacement), that is the whole story. Where a desktop's shell holds it and
    will not let go — Plasma, the Omarchy shell — its popups are switched off
    (`silence_holder`) and the bus is watched instead, as route 2 does. The
    monitor's copies are dropped while the daemon owns the name, because the
    monitor sees the calls the daemon answers too.
    """
    from surface.dbus_notify import dbus_notifications

    owned = False

    def mark_owned() -> None:
        nonlocal owned
        owned = True

    async def holder() -> str | None:
        conn = await open_dbus_connection(bus)
        try:
            return _comm(await _owner_pid(conn))
        finally:
            await conn.close()

    # ponytail: `owned` is never cleared; losing the name to someone else
    # mid-session would drop the monitor's copies until restart.
    own = own or (lambda on_owned: own_notifications(bus, on_owned=on_owned))
    watch = watch or (lambda: dbus_notifications(bus))
    silence = silence or (lambda is_owned: silence_holder(holder, is_owned))
    queue: asyncio.Queue = asyncio.Queue()

    async def pump(source, from_monitor: bool) -> None:
        async for frame in source:
            if not (from_monitor and owned):
                await queue.put(frame)

    tasks = [
        asyncio.create_task(pump(own(mark_owned), False)),
        asyncio.create_task(pump(watch(), True)),
        asyncio.create_task(silence(lambda: owned)),
    ]
    try:
        while True:
            yield await queue.get()
    finally:
        for task in tasks:
            task.cancel()

"""Whether someone is using this desktop, from the compositor's own idle clock.

The shutdown watch reads the cockpit's terminals, which say nothing about a person
playing, browsing or streaming the desktop through Moonlight (2026-11-10: the box
powered off under the owner mid-session). Every keyboard, mouse or gamepad event the
compositor receives, Sunshine's injected input included, resets its idle clock; this
module asks for that clock over the Wayland `ext-idle-notify-v1` protocol (KWin 6,
Hyprland), spoken directly on the socket since it is a handful of messages and the
stdlib is all the gateway carries. An inhibitor (a playing video) also keeps it
`resumed`, which is wanted: someone watching is someone using the box.

`Desk.in_use()` is True while input came within `IDLE_S`, False once the compositor
said `idled`, and None while no compositor answers (no session, a compositor without
the protocol): the caller then falls back to the terminals alone, never holds forever.
"""

from __future__ import annotations

import logging
import os
import socket
import struct
import threading
import time

logger = logging.getLogger(__name__)

IDLE_S = 60
RETRY_S = 30.0
_DISPLAY, _REGISTRY, _SYNC, _SEAT, _NOTIFIER, _NOTE = 1, 2, 3, 4, 5, 6


def _string(text: str) -> bytes:
    raw = text.encode() + b"\0"
    return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


def _message(obj: int, opcode: int, body: bytes) -> bytes:
    return struct.pack("=II", obj, (8 + len(body)) << 16 | opcode) + body


def _read_string(body: bytes, at: int) -> tuple[str, int]:
    (n,) = struct.unpack_from("=I", body, at)
    text = body[at + 4 : at + 4 + n - 1].decode(errors="replace")
    return text, at + 4 + n + (-n % 4)


def _messages(sock: socket.socket, fds: list[int] | None = None):
    """Yield (object, opcode, body) for each event; ends when the socket closes.
    `fds` collects the descriptors that came with them, in order."""
    buf = b""
    while True:
        if fds is None:
            chunk = sock.recv(65536)
        else:
            chunk, came, _flags, _addr = socket.recv_fds(sock, 65536, 28)  # libwayland sends at most 28
            fds += came
        if not chunk:
            return
        buf += chunk
        while len(buf) >= 8:
            obj, word = struct.unpack_from("=II", buf)
            size = word >> 16
            if size < 8 or len(buf) < size:
                break
            yield obj, word & 0xFFFF, buf[8:size]
            buf = buf[size:]


def socket_path(env: dict[str, str]) -> str | None:
    name = env.get("WAYLAND_DISPLAY")
    if not name:
        return None
    if name.startswith("/"):
        return name
    runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(runtime, name)


class Desk:
    """The compositor's idle verdict, kept current by a daemon thread."""

    def __init__(self, env_reader, idle_s: int = IDLE_S) -> None:
        self._env_reader = env_reader  # called per connect: the desktop can start after us
        self.idle_s = idle_s
        self._state: bool | None = None  # True idle, False in use, None unknown
        self._idle_since = 0.0  # wall time of the last input, valid while _state is True

    def in_use(self) -> bool | None:
        return None if self._state is None else not self._state

    def idle_for(self, now: float) -> float | None:
        """Seconds since the last input while idle, 0 while in use, None while unknown."""
        if self._state is None:
            return None
        return max(0.0, now - self._idle_since) if self._state else 0.0

    def start(self) -> None:
        threading.Thread(target=self._loop, name="desk-idle", daemon=True).start()

    def _loop(self) -> None:
        said = None
        while True:
            try:
                self.watch_once()
                why = "compositor closed the connection"
            except (OSError, ValueError, struct.error) as exc:
                why = str(exc)
            if self._state is not None:
                said = None  # it was connected: the next failure is news again
            self._state = None
            if why != said:
                logger.info("desk idle: no idle clock (%s); the terminals alone decide", why)
                said = why
            time.sleep(RETRY_S)

    def watch_once(self) -> None:
        path = socket_path({**os.environ, **self._env_reader()})
        if path is None:
            raise ValueError("no WAYLAND_DISPLAY")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect(path)
            self.speak(sock)

    def speak(self, sock: socket.socket) -> None:
        sock.sendall(
            _message(_DISPLAY, 1, struct.pack("=I", _REGISTRY))  # get_registry
            + _message(_DISPLAY, 0, struct.pack("=I", _SYNC))  # sync: globals end at done
        )
        found: dict[str, tuple[int, int]] = {}
        for obj, op, body in _messages(sock):
            if obj == _DISPLAY and op == 0:
                raise ValueError("compositor sent a protocol error")
            if obj == _REGISTRY and op == 0:
                (name,) = struct.unpack_from("=I", body)
                iface, at = _read_string(body, 4)
                (version,) = struct.unpack_from("=I", body, at)
                if iface in ("wl_seat", "ext_idle_notifier_v1") and iface not in found:
                    found[iface] = (name, version)
            elif obj == _SYNC and op == 0:
                if len(found) < 2:
                    raise ValueError("compositor lacks ext_idle_notifier_v1")
                bind = b""
                for iface, new in (("wl_seat", _SEAT), ("ext_idle_notifier_v1", _NOTIFIER)):
                    name, _ = found[iface]
                    body = struct.pack("=I", name) + _string(iface) + struct.pack("=II", 1, new)
                    bind += _message(_REGISTRY, 0, body)
                # get_idle_notification(id, timeout ms, seat)
                bind += _message(_NOTIFIER, 1, struct.pack("=III", _NOTE, self.idle_s * 1000, _SEAT))
                # The timer starts with this send: in use until it says idled. Set first, so a
                # reader that saw the request never reads the state from before it; a failed
                # send ends the watch and `_loop` sets None.
                self._state = False
                sock.sendall(bind)
                # Said once per connection, so the journal shows the watch came back after a failure.
                logger.info("desk idle: watching the compositor's idle clock (%s s)", self.idle_s)
            elif obj == _NOTE:
                if op == 0:  # idled: the compositor waited idle_s since the last input
                    self._idle_since = time.time() - self.idle_s
                self._state = op == 0  # 0 idled, 1 resumed



_shared: Desk | None = None


def shared(env_reader) -> Desk:
    """The one started Desk of this process: one compositor connection for every reader."""
    global _shared
    if _shared is None:
        _shared = Desk(env_reader)
        _shared.start()
    return _shared


def unattended() -> bool:
    """Nobody is at this desktop, by the running process's own Desk. False while that is not
    known, and in a process that started none."""
    return _shared is not None and _shared.in_use() is False


if __name__ == "__main__":
    # Live check: prints the verdict every 5 s; leave the keyboard alone for IDLE_S to see it flip.
    logging.basicConfig(level=logging.INFO)
    desk = Desk(dict, idle_s=int(os.environ.get("IDLE_S", "10")))
    desk.start()
    for _ in range(int(os.environ.get("ROUNDS", "6"))):
        time.sleep(5)
        print("in use:", desk.in_use(), flush=True)

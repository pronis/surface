"""`wl-paste` and `wl-copy` that never open a window, for `terminals/clipboard.py`.

wl-clipboard 2.2.1 (Ubuntu 26.04) knows only the older `zwlr_data_control` protocol. KWin 6.6
offers `ext_data_control_v1` instead, so there wl-paste and wl-copy open a small window and take
the focus to reach the clipboard. The cockpit lost its focus at each read, and the next read of
the same paste was refused as "not in focus" (2026-12-29). This speaks `ext_data_control_v1`
itself, on the socket like `desk_idle.py`; a compositor without it gets the real program.

    python -m surface.wlclip wl-paste [--primary] [--list-types | --no-newline] [--type MIME]
    python -m surface.wlclip wl-copy [--primary] --type MIME < data

The copy forks and serves its data until another copy replaces it, as wl-copy does.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import struct
import sys
import threading

from surface.desk_idle import _message, _messages, _read_string, _string, socket_path

MANAGER = "ext_data_control_manager_v1"
_DISPLAY, _REGISTRY, _SYNC, _SEAT, _MANAGER, _DEVICE, _SOURCE, _SYNC2 = range(1, 9)
#: What a text copy is offered as, wl-copy's own list; the first is what a read without a type prefers.
TEXT = ("text/plain;charset=utf-8", "text/plain", "UTF8_STRING", "STRING", "TEXT")


class Unsupported(Exception):
    """The compositor has no `ext_data_control_v1`."""


def _sync(new: int) -> bytes:
    return _message(_DISPLAY, 0, struct.pack("=I", new))


def _until(events, sync: int):
    """The events up to `sync`'s answer; an error or a closed socket raises."""
    for obj, op, body in events:
        if obj == _DISPLAY and op == 0:
            _object, _code = struct.unpack_from("=II", body)
            raise OSError(f"the compositor refused: {_read_string(body, 8)[0]}")
        if obj == sync:
            return
        yield obj, op, body
    raise OSError("the compositor closed the connection")


def _bind(sock: socket.socket, events) -> None:
    """Get the seat's clipboard device as object `_DEVICE`."""
    sock.sendall(_message(_DISPLAY, 1, struct.pack("=I", _REGISTRY)) + _sync(_SYNC))
    found: dict[str, int] = {}
    for obj, op, body in _until(events, _SYNC):
        if obj == _REGISTRY and op == 0:
            found.setdefault(_read_string(body, 4)[0], struct.unpack_from("=I", body)[0])
    if MANAGER not in found or "wl_seat" not in found:
        raise Unsupported
    for iface, new in (("wl_seat", _SEAT), (MANAGER, _MANAGER)):
        sock.sendall(_message(_REGISTRY, 0, struct.pack("=I", found[iface]) + _string(iface)
                              + struct.pack("=II", 1, new)))
    sock.sendall(_message(_MANAGER, 1, struct.pack("=II", _DEVICE, _SEAT)))  # get_data_device


def _wanted(offered: list[str], mime: str | None) -> str | None:
    if mime:
        return mime if mime in offered else None
    text = [m for m in TEXT if m in offered] + [m for m in offered if m.startswith("text/")]
    return (text + offered + [None])[0]


def paste(sock: socket.socket, args) -> int:
    events = _messages(sock)
    _bind(sock, events)
    done = _SOURCE  # no source here, and the compositor refuses an id that skips one
    sock.sendall(_sync(done))
    offers: dict[int, list[str]] = {}
    chosen = 0
    for obj, op, body in _until(events, done):
        if obj == _DEVICE and op == 0:  # data_offer
            offers[struct.unpack("=I", body)[0]] = []
        elif obj == _DEVICE and op == (3 if args.primary else 1):  # primary_selection, selection
            chosen = struct.unpack("=I", body)[0]
        elif obj in offers and op == 0:  # offer: one type
            offers[obj].append(_read_string(body, 0)[0])
    offered = offers.get(chosen, [])
    if not offered:
        print("Nothing is copied", file=sys.stderr)
        return 1
    if args.list_types:
        print("\n".join(offered))
        return 0
    mime = _wanted(offered, args.type)
    if mime is None:
        print(f"Clipboard content is not available as requested type \"{args.type}\"", file=sys.stderr)
        return 1
    ours, theirs = os.pipe()
    socket.send_fds(sock, [_message(chosen, 0, _string(mime))], [theirs])  # receive
    os.close(theirs)  # else the read below never ends
    with os.fdopen(ours, "rb") as data:
        shutil.copyfileobj(data, sys.stdout.buffer)
    sys.stdout.flush()
    return 0


def _give(fd: int, data: bytes) -> None:
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
    except OSError:
        pass  # the reader left


def copy(sock: socket.socket, args) -> int:
    data = sys.stdin.buffer.read()
    fds: list[int] = []
    events = _messages(sock, fds)
    _bind(sock, events)
    mimes = dict.fromkeys([args.type, *(TEXT if args.type.startswith("text/plain") else ())])
    sock.sendall(
        _message(_MANAGER, 0, struct.pack("=I", _SOURCE))  # create_data_source
        + b"".join(_message(_SOURCE, 0, _string(m)) for m in mimes)
        + _message(_DEVICE, 2 if args.primary else 0, struct.pack("=I", _SOURCE))  # set_(primary_)selection
        + _sync(_SYNC2))
    early = [(op, body) for obj, op, body in _until(events, _SYNC2) if obj == _SOURCE]
    if os.fork():
        os._exit(0)  # the clipboard is ours: the caller goes on, the child serves it
    os.setsid()
    null = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1, 2):
        os.dup2(null, stream)

    def serve(op: int) -> bool:
        if op == 0:  # send
            # A thread each: a reader that stalls must not hold the next one.
            threading.Thread(target=_give, args=(fds.pop(0), data), daemon=True).start()
        return op == 0  # else cancelled: someone else copied

    if all(serve(op) for op, _body in early):
        for obj, op, _body in events:
            if obj == _SOURCE and not serve(op):
                break
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="wlclip")
    parser.add_argument("program", choices=("wl-paste", "wl-copy"))
    parser.add_argument("--primary", action="store_true")
    parser.add_argument("--list-types", action="store_true")
    parser.add_argument("--no-newline", action="store_true")  # never added here; wl-paste adds one
    parser.add_argument("--type")
    args = parser.parse_args(argv)
    try:
        path = socket_path(dict(os.environ))
        if path is None:
            raise Unsupported
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            try:
                sock.connect(path)
            except OSError as exc:
                print(f"Failed to connect to a Wayland server: {exc}", file=sys.stderr)
                return 1
            return paste(sock, args) if args.program == "wl-paste" else copy(sock, args)
    except Unsupported:
        os.execvp(args.program, argv)
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

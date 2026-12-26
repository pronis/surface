#!/usr/bin/env python3
"""`xclip`, `xsel`, `wl-copy` and `wl-paste` for a cockpit pane, answered by the gateway.

Run it under one of those names (the symlinks beside it): a pane has no display, so the real
tools cannot reach the clipboard from there. This asks the gateway's socket (`$PRONIS_CLIPBOARD_SOCKET`),
which runs the real tool only while the cockpit window has the focus (`surface/terminals/clipboard.py`).
Only the options a program uses to copy and paste are read; anything else is ignored.
Exit 1 with a line on stderr when refused, as the real tools do for a clipboard they cannot read.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import sys

TIMEOUT_S = 8.0
CHUNK = 65536


def parse_xclip(args: list[str]) -> tuple[str, str, str, bytes | None]:
    op, selection, mime, files, i = "write", "clipboard", "", [], 0
    tail = False
    while i < len(args):
        a = args[i]
        if tail or not a.startswith("-") or a == "-":
            files.append(a)
        elif a in ("-o", "-out"):
            op = "read"
        elif a in ("-i", "-in"):
            op = "write"
        elif a in ("-selection", "-sel") and i + 1 < len(args):
            selection, i = args[i + 1], i + 1
        elif a in ("-t", "-target") and i + 1 < len(args):
            mime, i = args[i + 1], i + 1
        elif a in ("-display", "-d", "-loops", "-l") and i + 1 < len(args):
            i += 1
        elif a == "--":
            tail = True
        i += 1
    return op, selection, mime, _stdin_or(files) if op == "write" else None


def parse_xsel(args: list[str]) -> tuple[str, str, str, bytes | None]:
    op, selection = "read", "primary"
    for a in args:
        if a in ("-b", "--clipboard"):
            selection = "clipboard"
        elif a in ("-s", "--secondary"):
            selection = "secondary"
        elif a in ("-p", "--primary"):
            selection = "primary"
        elif a in ("-i", "--input", "-a", "--append"):
            op = "write"
        elif a in ("-o", "--output"):
            op = "read"
        elif a in ("-c", "--clear", "-d", "--delete"):
            return "write", selection, "", b""
    return op, selection, "", _stdin_or([]) if op == "write" else None


def parse_wl_copy(args: list[str]) -> tuple[str, str, str, bytes | None]:
    selection, mime, text, i = "clipboard", "", [], 0
    while i < len(args):
        a = args[i]
        if a in ("-p", "--primary"):
            selection = "primary"
        elif a in ("-t", "--type") and i + 1 < len(args):
            mime, i = args[i + 1], i + 1
        elif a in ("-c", "--clear"):
            return "write", selection, "", b""
        elif not a.startswith("-"):
            text.append(a)
        i += 1
    return "write", selection, mime, " ".join(text).encode() if text else sys.stdin.buffer.read()


def parse_wl_paste(args: list[str]) -> tuple[str, str, str, bytes | None]:
    selection, mime, i = "clipboard", "", 0
    while i < len(args):
        a = args[i]
        if a in ("-p", "--primary"):
            selection = "primary"
        elif a in ("-t", "--type") and i + 1 < len(args):
            mime, i = args[i + 1], i + 1
        elif a in ("-l", "--list-types"):
            mime = "TARGETS"
        i += 1
    return "read", selection, mime, None


PARSERS = {"xclip": parse_xclip, "xsel": parse_xsel, "wl-copy": parse_wl_copy, "wl-paste": parse_wl_paste}


def _stdin_or(files: list[str]) -> bytes:
    if not files:
        return sys.stdin.buffer.read()
    out = b""
    for name in files:
        with open(name, "rb") as f:
            out += f.read()
    return out


def ask(request: dict) -> dict:
    path = os.environ.get("PRONIS_CLIPBOARD_SOCKET")
    if not path:
        return {"error": "this pane has no clipboard connection"}
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(TIMEOUT_S)
            s.connect(path)
            s.sendall(json.dumps(request).encode() + b"\n")
            s.shutdown(socket.SHUT_WR)
            buf = b""
            while chunk := s.recv(CHUNK):
                buf += chunk
        return json.loads(buf)
    except (OSError, ValueError) as exc:
        return {"error": f"the cockpit's clipboard is not reachable ({exc})"}


def main(argv: list[str]) -> int:
    name = os.path.basename(argv[0])
    if name not in PARSERS:
        print(f"clipshim: run as one of {', '.join(PARSERS)}", file=sys.stderr)
        return 2
    op, selection, mime, data = PARSERS[name](argv[1:])
    reply = ask({"op": op, "selection": selection, "mime": mime,
                 "data": base64.b64encode(data).decode() if data is not None else ""})
    if not reply.get("ok"):
        print(f"{name}: {reply.get('error', 'refused')}", file=sys.stderr)
        return 1
    if op == "read":
        sys.stdout.buffer.write(base64.b64decode(reply.get("data", "")))
        sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

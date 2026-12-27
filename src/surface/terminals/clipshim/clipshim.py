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
import getopt
import json
import os
import socket
import sys

#: Longer than the gateway's worst case for one request (it reads the request for up to
#: `clipboard.TOOL_TIMEOUT_S`, then runs the tool for as long again), so a write that lands is never reported failed.
TIMEOUT_S = 12.0
CHUNK = 65536


HELP = {"xsel": ("-h", "--help"), "wl-copy": ("-h", "--help"), "wl-paste": ("-h", "--help")}
VERSION = {"xsel": ("--version",), "wl-copy": ("-v", "--version"), "wl-paste": ("-v", "--version")}


XSEL_REFUSED = {"a": "append (-a)", "x": "exchange (-x)", "d": "delete (-d)"}

Parsed = tuple[str, str, str, bytes | None, bool]  # op, selection, mime, data, no_newline


class Unsupported(Exception):
    """An option that changes what the clipboard holds in a way the shim does not carry out."""


class Info(Exception):
    """Help or version text: printed, exit 0, nothing asked of the gateway."""


class Unreadable(Exception):
    """An input file that cannot be read."""


def _selection(word: str) -> str:
    """xclip, like the real tool, reads the first letter: `c`, `clip`, `p`, `prim`, `s`, `sec`."""
    return {"c": "clipboard", "p": "primary", "s": "secondary"}.get(word[:1].lower(), "primary")


#: xclip's options: it takes an exact name or a prefix only one name starts with (`-vers`, `-di`,
#: `-sel`); an ambiguous one (`-s`, `-v`, `-ve`, `-ver`) is, to xclip, a file name.
XCLIP_OPTIONS = ("i", "in", "o", "out", "l", "loops", "d", "display", "h", "help", "selection", "noutf8",
                 "target", "rmlastnl", "version", "silent", "quiet", "verbose", "filter")
XCLIP_LONG = {"i": "in", "o": "out", "l": "loops", "d": "display", "h": "help"}


def _xclip_name(arg: str) -> str:
    word = arg[1:]
    if word in XCLIP_OPTIONS:
        return XCLIP_LONG.get(word, word)
    hits = [n for n in XCLIP_OPTIONS if word and n.startswith(word)]
    return XCLIP_LONG.get(hits[0], hits[0]) if len(hits) == 1 else ""


def parse_xclip(args: list[str]) -> Parsed:
    # xclip's default selection is PRIMARY and its default mode is input, as the real tool's.
    op, selection, mime, files, i, tail, trim = "write", "primary", "", [], 0, False, False
    while i < len(args):
        a = args[i]
        if tail or not a.startswith("-") or a == "-":
            files.append(a)
        elif a == "--":
            tail = True
        else:
            name = _xclip_name(a)
            if not name:
                files.append(a)  # xclip reads an unknown or ambiguous option as an input file
            elif name in ("in", "out"):
                op = "write" if name == "in" else "read"
            elif name == "selection" and i + 1 < len(args):
                selection, i = _selection(args[i + 1]), i + 1
            elif name == "target" and i + 1 < len(args):
                mime, i = args[i + 1], i + 1
            elif name == "filter":
                raise Unsupported("filter (-f) is not carried by the clipboard shim")
            elif name == "rmlastnl":
                trim = True
            elif name in ("display", "loops") and i + 1 < len(args):
                i += 1
            elif name == "help":
                raise Info("usage: xclip [copy and paste options]. This is the cockpit's clipboard shim for tabs: "
                           "it carries only the options programs use to copy and paste, and only while the "
                           "cockpit window is in focus.")
            elif name == "version":
                raise Info("xclip (the cockpit's clipboard shim)")
        i += 1
    data = _stdin_or(files) if op == "write" else None
    if trim and data is not None:
        data = data.removesuffix(b"\n")
    return op, selection, mime, data, trim and op == "read"


def parse_xsel(args: list[str]) -> Parsed:
    op, selection, mode = "", "primary", ""
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            break
        if a.startswith("--"):
            word = a[2:].split("=")[0]
            names = {"clipboard": "b", "secondary": "s", "primary": "p", "input": "i", "output": "o", "append": "a",
                     "clear": "c", "delete": "d", "exchange": "x"}
            hit = [k for k in names if k.startswith(word)]
            letters = names[hit[0]] if len(hit) == 1 else ""
            if word in ("display", "logfile", "selectionTimeout") and "=" not in a:
                i += 1
        elif a.startswith("-") and a != "-":
            letters = a[1:]
            if letters[-1:] in ("t", "l"):  # -t and -l take the next word
                i += 1
        else:
            continue
        for c in letters:
            if c == "b":
                selection = "clipboard"
            elif c == "s":
                selection = "secondary"
            elif c == "p":
                selection = "primary"
            elif c in ("i", "o", "c"):
                mode = c
            elif c in ("a", "x", "d"):
                raise Unsupported(f"{XSEL_REFUSED[c]} is not carried by the clipboard shim")
    if mode == "c":
        return "write", selection, "", b"", False
    # With neither -i nor -o xsel writes when stdin is a pipe or a file, and reads on a terminal.
    op = "read" if mode == "o" else "write" if mode == "i" else ("read" if sys.stdin.isatty() else "write")
    return op, selection, "", _stdin_or([]) if op == "write" else None, False


def _wl_options(args: list[str], short: str, long: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    try:
        return getopt.gnu_getopt(args, short, long)
    except getopt.GetoptError as exc:
        raise Unsupported(str(exc)) from exc


def parse_wl_copy(args: list[str]) -> Parsed:
    opts, rest = _wl_options(args, "pnofct:s:", ["primary", "trim-newline", "paste-once", "foreground",
                                                  "clear", "type=", "seat="])
    selection, mime, trim = "clipboard", "", False
    for flag, value in opts:
        if flag in ("-p", "--primary"):
            selection = "primary"
        elif flag in ("-t", "--type"):
            mime = value
        elif flag in ("-n", "--trim-newline"):
            trim = True
        elif flag in ("-c", "--clear"):
            return "write", selection, "", b"", False
    data = " ".join(rest).encode() if rest else sys.stdin.buffer.read()
    if trim:
        data = data.removesuffix(b"\n")
    return "write", selection, mime, data, False


def parse_wl_paste(args: list[str]) -> Parsed:
    opts, _ = _wl_options(args, "npt:lws:", ["no-newline", "primary", "type=", "list-types", "watch", "seat="])
    selection, mime, trim = "clipboard", "", False
    for flag, value in opts:
        if flag in ("-p", "--primary"):
            selection = "primary"
        elif flag in ("-t", "--type"):
            mime = value
        elif flag in ("-l", "--list-types"):
            mime = "TARGETS"
        elif flag in ("-n", "--no-newline"):
            trim = True
        elif flag in ("-w", "--watch"):
            raise Unsupported("--watch is not carried by the clipboard shim")
    return "read", selection, mime, None, trim


PARSERS = {"xclip": parse_xclip, "xsel": parse_xsel, "wl-copy": parse_wl_copy, "wl-paste": parse_wl_paste}


def _stdin_or(files: list[str]) -> bytes:
    if not files:
        return sys.stdin.buffer.read()
    out = b""
    for name in files:
        try:
            with open(name, "rb") as f:
                out += f.read()
        except OSError as exc:
            raise Unreadable(f"{name}: {exc.strerror or exc}") from exc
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
    flags = argv[1:argv.index("--")] if "--" in argv else argv[1:]
    if any(a in HELP.get(name, ()) for a in flags):
        print(f"usage: {name} [copy and paste options]. This is the cockpit's clipboard shim for tabs: "
              "it carries only the options programs use to copy and paste, and only while the cockpit window is in focus.")
        return 0
    if any(a in VERSION.get(name, ()) for a in flags):
        print(f"{name} (the cockpit's clipboard shim)")
        return 0
    try:
        op, selection, mime, data, no_newline = PARSERS[name](argv[1:])
    except Info as exc:
        print(exc)
        return 0
    except Unsupported as exc:
        print(f"{name}: {exc}", file=sys.stderr)
        return 2
    except Unreadable as exc:
        print(f"{name}: {exc}", file=sys.stderr)
        return 1
    reply = ask({"op": op, "selection": selection, "mime": mime, "no_newline": no_newline,
                 "data": base64.b64encode(data).decode() if data is not None else ""})
    if not reply.get("ok"):
        print(f"{name}: {reply.get('error', 'refused')}", file=sys.stderr)
        return 1
    if op == "read":
        try:
            sys.stdout.buffer.write(base64.b64decode(reply.get("data", "")))
            sys.stdout.buffer.flush()
        except BrokenPipeError:  # `| head`: the reader had enough
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())  # so exit does not flush into it
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

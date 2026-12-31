#!/usr/bin/env python3
"""A stand-in for the programs the cockpit terminal runs, for the terminal checks.

Two shapes, because the cockpit hosts both and they break differently:

- `fullscreen` is Claude Code as `"tui": "fullscreen"` runs it (measured
  2026-09-21 against v2.1.278 inside this repo's tmux config): alternate
  screen, SGR any-event mouse, bracketed paste, and on a drag-release it copies
  the dragged text the three ways Claude Code does — `xclip` when the pane has
  a display or the clipboard shim, tmux's paste buffer, and an OSC 52 written to its terminal. Its
  Ctrl+V (^V) reads an image out of the clipboard with `xclip`, as Claude
  Code's image paste does.
- `classic` is everything else (omp, the one-shot launchers, Claude Code's
  classic renderer): the normal screen, no mouse, 300 numbered lines of output
  so there is history above the prompt to scroll back to.

Every byte the program reads is appended to `$TUI_LOG`, and its own
`DISPLAY`/`XAUTHORITY` are written to `$TUI_LOG.env` at start — the checks
assert on what actually arrived, not on what the page believes it sent.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import sys
import termios
import time
import tty

SELECTION = "fixture-selection-text"
SGR = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])")


def main() -> None:
    mode = sys.argv[1]
    log_path = os.environ["TUI_LOG"]
    with open(log_path + ".env", "w") as env:
        for name in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "PRONIS_CLIPBOARD_SOCKET", "BROWSER"):
            env.write(f"{name}={os.environ.get(name, '')}\n")
    with open(log_path + ".env.path", "w") as path:
        path.write(os.environ.get("PATH", ""))
    log = open(log_path, "ab", buffering=0)  # noqa: SIM115 - held for the process's life
    saved = termios.tcgetattr(0)
    tty.setraw(0)
    try:
        if mode == "fullscreen":
            os.write(1, b"\x1b[?1049h\x1b[?1003h\x1b[?1006h\x1b[?2004h\x1b[H\x1b[2J")
            os.write(1, b"FULLSCREEN READY\r\n")
        else:
            os.write(1, b"".join(b"history line %d\r\n" % n for n in range(1, 301)))
            os.write(1, b"CLASSIC READY\r\n")
        pressed = False
        while data := os.read(0, 4096):
            log.write(data)
            if mode != "fullscreen":
                continue
            if b"\x16" in data:
                paste_image(log_path)
            for button, _col, _row, kind in SGR.findall(data):
                if kind == b"M" and int(button) == 0:
                    pressed = True
                elif kind == b"m" and pressed:
                    pressed = False
                    if os.path.exists(log_path + ".slow"):
                        time.sleep(1.5)  # a busy box: the copy comes well after the release
                    copy(SELECTION)
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, saved)


def has_clipboard() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("PRONIS_CLIPBOARD_SOCKET"))


def paste_image(log_path: str) -> None:
    """Claude Code's Ctrl+V: ask the clipboard for an image with xclip, which
    in a pane is the shim and answers only while the cockpit window is focused
    (or when the pane has the desktop's display). What it got is written beside
    the log for the check to compare."""
    if not (has_clipboard() and shutil.which("xclip")):
        return
    targets = subprocess.run(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
                             capture_output=True, timeout=5, check=False).stdout
    if b"image/png" in targets:
        image = subprocess.run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"],
                               capture_output=True, timeout=5, check=False).stdout
        with open(log_path + ".image", "wb") as out:
            out.write(image)


def copy(text: str) -> None:
    """What Claude Code's copy-on-release does inside tmux, all three routes."""
    if has_clipboard() and shutil.which("xclip"):
        subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(),
                       timeout=5, check=False)
    if os.environ.get("TMUX"):
        subprocess.run(["tmux", "load-buffer", "-w", "-"], input=text.encode(),
                       timeout=5, check=False)
    os.write(1, b"\x1b]52;c;" + base64.b64encode(text.encode()) + b"\x07")


if __name__ == "__main__":
    main()

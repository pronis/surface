#!/bin/sh
# A screenshot pasted into Messages reaching Cinny as a file (pastecheck.py), on its own
# X server and session bus so the clipboard is never the desktop's.
set -eu
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS
export GDK_BACKEND=x11
cd "$(dirname "$0")"
exec dbus-run-session --config-file=private-bus.conf -- xvfb-run -a -n "${XVFB_FROM:-230}" -s "-screen 0 1024x768x24 -extension GLX" \
  python3 pastecheck.py

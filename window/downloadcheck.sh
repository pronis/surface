#!/bin/sh
# A page's download saved and shown in the file manager (downloadcheck.py), on its own
# X server and session bus so no desktop file manager is asked.
set -eu
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS
export GDK_BACKEND=x11
cd "$(dirname "$0")"
exec dbus-run-session --config-file=private-bus.conf -- xvfb-run -a -n "${XVFB_FROM:-210}" -s "-screen 0 1024x768x24 -extension GLX" \
  python3 downloadcheck.py

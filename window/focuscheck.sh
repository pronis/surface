#!/bin/sh
# The cockpit terminal's keyboard around a floated approval, in the real window
# under kwin_x11 on a virtual display (focuscheck.py). Never the real display.
set -eu
unset DISPLAY WAYLAND_DISPLAY XAUTHORITY
# A run started from the owner's shell inherits the desktop session: with
# Hyprland's signature set the window places itself through hyprctl on the
# real desktop, and GDK_SCALE=2 doubles every size the check measures.
unset HYPRLAND_INSTANCE_SIGNATURE GDK_SCALE GDK_DPI_SCALE
export GDK_BACKEND=x11
cd "$(dirname "$0")"

for t in xvfb-run xdotool kwin_x11 dbus-run-session import; do
  command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed, focus check not run"; exit 0; }
done
exec xvfb-run -a -s "-screen 0 1600x1000x24 -extension GLX" python3 focuscheck.py

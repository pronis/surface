#!/bin/sh
# The cockpit terminal's keyboard around a floated approval, in the real window
# under openbox (kwin_x11 fallback) on a virtual display (focuscheck.py). Never
# the real display.
set -eu
unset DISPLAY WAYLAND_DISPLAY XAUTHORITY
# A run started from the owner's shell inherits the desktop session: with
# Hyprland's signature set the window places itself through hyprctl on the
# real desktop, and GDK_SCALE=2 doubles every size the check measures.
unset HYPRLAND_INSTANCE_SIGNATURE GDK_SCALE GDK_DPI_SCALE
# A test window binds no global key: on Plasma the session bus is the desktop's, and
# binding F10 there rewrote the live shortcut and ran kbuildsycoca6 (slow under load).
export PRONIS_VOICE_KEY= PRONIS_SUMMON_KEY=
export GDK_BACKEND=x11
cd "$(dirname "$0")"
. ../gpu-quiet.sh

for t in xvfb-run xdotool import; do
  command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed, focus check not run"; exit 0; }
done
if ! command -v openbox >/dev/null 2>&1 \
  && { ! command -v kwin_x11 >/dev/null 2>&1 || ! command -v dbus-run-session >/dev/null 2>&1; }; then
  echo "SKIP: no window manager (openbox, or kwin_x11 + dbus-run-session) installed, focus check not run"
  exit 0
fi
exec xvfb-run -a -s "-screen 0 1600x1000x24 -extension GLX -noreset" python3 focuscheck.py

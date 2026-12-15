#!/bin/sh
# The window options (optionscheck.py), in the real window on a virtual display. Never the real one.
set -eu
unset DISPLAY WAYLAND_DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS
unset HYPRLAND_INSTANCE_SIGNATURE GDK_SCALE GDK_DPI_SCALE
# A test window binds no global key: on Plasma the session bus is the desktop's, and
# binding F10 there rewrote the live shortcut and ran kbuildsycoca6 (slow under load).
export PRONIS_VOICE_KEY= PRONIS_SUMMON_KEY=
export GDK_BACKEND=x11
cd "$(dirname "$0")"
. ../gpu-quiet.sh

for t in xvfb-run xauth xprop xdotool; do
  command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed, options check not run"; exit 0; }
done
python3 -c "import gi; gi.require_version('Gtk','3.0'); gi.require_version('WebKit2','4.1')" \
  2>/dev/null || { echo "SKIP: GTK3/WebKit2 typelib missing, options check not run"; exit 0; }
[ -w /tmp ] || { echo "SKIP: /tmp is read-only, no X server can start here"; exit 0; }
command -v dbus-run-session >/dev/null 2>&1 \
  || { echo "SKIP: dbus-run-session missing, the tray needs a private bus"; exit 0; }
if ! command -v openbox >/dev/null 2>&1 \
  && { ! command -v kwin_x11 >/dev/null 2>&1 || ! command -v dbus-run-session >/dev/null 2>&1; }; then
  echo "SKIP: no window manager installed, options check not run"
  exit 0
fi
# The tray leg speaks D-Bus: a private bus, never the owner's session.
export PRONIS_CHECK_PRIVATE_BUS=1
# -noreset: else the server forgets the scale the check sets on it the moment no client is
# connected, which is whenever the window manager did not come up.
exec xvfb-run -a -n "${XVFB_FROM:-99}" -s "-screen 0 1280x900x24 -extension GLX -noreset" dbus-run-session --config-file=private-bus.conf -- python3 optionscheck.py

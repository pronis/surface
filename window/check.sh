#!/bin/sh
# Gate for the always-on avatar window: runs it on a virtual display and reads
# its X properties back from outside. Never the real display — how the window
# feels is review day's job, that it holds its properties is this script's.
set -eu
unset DISPLAY WAYLAND_DISPLAY
# A run started from the owner's shell inherits the desktop session: with
# Hyprland's signature set the window places itself through hyprctl on the
# real desktop, and GDK_SCALE=2 doubles every size the check measures.
unset HYPRLAND_INSTANCE_SIGNATURE GDK_SCALE GDK_DPI_SCALE
export GDK_BACKEND=x11
cd "$(dirname "$0")"
. ../gpu-quiet.sh

for t in xvfb-run xauth xprop xdotool; do
  command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed, window check not run"; exit 0; }
done
python3 -c "import gi; gi.require_version('Gtk','3.0'); gi.require_version('WebKit2','4.1')" \
  2>/dev/null || { echo "SKIP: GTK3/WebKit2 typelib missing, window check not run"; exit 0; }
# An X server needs /tmp for its lock file and its socket dir. A conductor
# task's sandbox mounts /tmp read-only, so no X server can start inside one;
# the runner's gate is unsandboxed and does run this.
[ -w /tmp ] || { echo "SKIP: /tmp is read-only, no X server can start here"; exit 0; }

# The music player, on a silent sink (musiccheck.py): needs no display.
if command -v ffmpeg >/dev/null 2>&1 && python3 -c "import gi; gi.require_version('Gst','1.0')" 2>/dev/null; then
  python3 musiccheck.py
else
  echo "SKIP: ffmpeg or the GStreamer typelib missing, music check not run"
fi

# GLX off: Xvfb segfaults in this box's EGL stack while initialising it, and
# nothing here needs it — the page renders in software.
xvfb-run -a -s "-screen 0 1280x900x24 -extension GLX" python3 selftest.py
# Messages (Cinny) keeps its storage across a window restart (cinnycheck.py).
[ -x ../.venv/bin/python ] || { echo "FAIL: ../.venv/bin/python missing — run uv sync in hai-surface"; exit 1; }
xvfb-run -a -s "-screen 0 1280x900x24 -extension GLX" \
  dbus-run-session -- env CINNYCHECK_BUS=private ../.venv/bin/python cinnycheck.py
# The cockpit page staying loaded, and seeing itself hidden, while the window is
# closed to the orb (keepcheck.py).
./keepcheck.sh
# The window's mini orb, stays-put and minimise options (optionscheck.py).
./optionscheck.sh
# A notification's app brought forward by a KWin script (kwinfocuscheck.sh).
./kwinfocuscheck.sh
# The window pinned against KWin's drag-to-edge tiling, unpinned for the grip (kwintilecheck.sh).
./kwintilecheck.sh
# The cockpit terminal inside this same window: wheel, copy and paste through
# tmux to a program and the clipboard (termcheck.py).
exec ./termcheck.sh

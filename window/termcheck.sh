#!/bin/sh
# Gate for the cockpit terminal as it is actually used: the real window, page,
# socket and tmux, a stand-in program, real X input and the virtual display's
# own clipboard (termcheck.py). Never the real display or clipboard.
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

for t in xvfb-run xauth xdotool xclip tmux; do
  command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed, terminal check not run"; exit 0; }
done
python3 -c "import gi; gi.require_version('Gtk','3.0'); gi.require_version('WebKit2','4.1')" \
  2>/dev/null || { echo "SKIP: GTK3/WebKit2 typelib missing, terminal check not run"; exit 0; }
[ -w /tmp ] || { echo "SKIP: /tmp is read-only, no X server can start here"; exit 0; }
PY=../.venv/bin/python
[ -x "$PY" ] || { echo "FAIL: $PY missing — run uv sync in hai-surface"; exit 1; }

exec xvfb-run -a -n "${XVFB_FROM:-99}" -s "-screen 0 1280x900x24 -extension GLX" "$PY" termcheck.py

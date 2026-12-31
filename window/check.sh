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
# A test window binds no global key: on Plasma the session bus is the desktop's, and
# binding F10 there rewrote the live shortcut and ran kbuildsycoca6 (slow under load).
export PRONIS_VOICE_KEY= PRONIS_SUMMON_KEY=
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

# Each check below runs its own X server, window state and bus, so they run side by side:
# one after another they took 200 s of the gate. xvfb-run -a takes the first free display
# from -n, and two started together can pick the same one, so each starts its search apart.
[ -x ../.venv/bin/python ] || { echo "FAIL: ../.venv/bin/python missing — run uv sync in surface"; exit 1; }
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
sub() {
  name=$1; shift
  ( if "$@"; then rc=0; else rc=$?; fi; echo "$rc" >"$out/$name.rc" ) >"$out/$name.log" 2>&1 &
}
# The music player, on a silent sink (musiccheck.py): needs no display.
if command -v ffmpeg >/dev/null 2>&1 && python3 -c "import gi; gi.require_version('Gst','1.0')" 2>/dev/null; then
  sub music python3 musiccheck.py
else
  echo "SKIP: ffmpeg or the GStreamer typelib missing, music check not run"
fi
# GLX off: Xvfb segfaults in this box's EGL stack while initialising it, and
# nothing here needs it — the page renders in software.
# -noreset: else the server resets when its last client leaves. That can kill openbox as it
# connects, and the scale the check set is then forgotten.
sub window xvfb-run -a -n 110 -s "-screen 0 1280x900x24 -extension GLX -noreset" python3 selftest.py
# Messages (Cinny) storage across a window restart is the messages addon's check, hand-run from
# texting (integration/cinnycheck.py): core's gate does not depend on an addon.
# The cockpit page staying loaded, and seeing itself hidden, while the window is
# closed to the orb (keepcheck.py).
sub keep env XVFB_FROM=150 ./keepcheck.sh
# Private-send preview and decision buttons at both scales.
sub consent xvfb-run -a -n 130 -s "-screen 0 1280x900x24 -extension GLX" python3 consentcheck.py
# The window's mini orb, stays-put and minimise options (optionscheck.py).
sub options env XVFB_FROM=170 ./optionscheck.sh
# A notification's app brought forward by a KWin script (kwinfocuscheck.sh).
sub kwinfocus ./kwinfocuscheck.sh
# The native window placed, kept above and pinned against tiling by KWin scripts (kwinplacecheck.sh).
sub kwinplace ./kwinplacecheck.sh
# The page told by KWin whether the owner is in the window: its clipboard rule, and
# the clipboard read and written without taking its focus (kwinactivecheck.py).
sub kwinactive ./kwinplacecheck.sh kwinactivecheck.py
# The cockpit terminal inside this same window: wheel, copy and paste through
# tmux to a program and the clipboard (termcheck.py).
sub term env XVFB_FROM=190 ./termcheck.sh
# A page's download saved under a free name and shown in the file manager (downloadcheck.py).
sub download env XVFB_FROM=210 ./downloadcheck.sh
# A screenshot pasted into Messages reaching Cinny as a file (pastecheck.py).
sub paste env XVFB_FROM=230 ./pastecheck.sh
wait
failed=""
for name in music window keep consent options kwinfocus kwinplace kwinactive term download paste; do
  [ -f "$out/$name.log" ] || continue
  cat "$out/$name.log"
  [ "$(cat "$out/$name.rc" 2>/dev/null)" = 0 ] || failed="$failed $name"
done
[ -z "$failed" ] || { echo "FAIL: window checks failed:$failed"; exit 1; }

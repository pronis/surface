#!/bin/sh
# kwin.focus_nearest against a real KWin: a private virtual kwin_wayland that draws
# nowhere, with its own HOME, config, runtime dir and session bus (kwinprobe.sh's
# isolation), two native Wayland windows in two processes, and the real gdbus.
# Each window prints when it becomes active; the check activates one, then the other.
#
#     sh window/kwinfocuscheck.sh
set -u
for t in kwin_wayland dbus-run-session gdbus; do
  command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed, KWin focus check not run"; exit 0; }
done
python3 -c 'import gi; gi.require_version("Gtk", "3.0")' 2>/dev/null \
  || { echo "SKIP: no system GTK3 python, KWin focus check not run"; exit 0; }
HS=$(cd "$(dirname "$0")/.." && pwd)
ISO=$(mktemp -d)
mkdir -p "$ISO/home" "$ISO/config" "$ISO/cache" "$ISO/data" "$ISO/run"
chmod 700 "$ISO/run"
env -i PATH="$PATH" HOME="$ISO/home" XDG_CONFIG_HOME="$ISO/config" XDG_CACHE_HOME="$ISO/cache" \
  XDG_DATA_HOME="$ISO/data" XDG_RUNTIME_DIR="$ISO/run" LANG=C.UTF-8 HS="$HS" \
  dbus-run-session --config-file="$HS/window/private-bus.conf" -- sh -c '
    kwin_wayland --virtual --width 1200 --height 800 --socket focus-0 >"$XDG_RUNTIME_DIR/kwin.log" 2>&1 &
    K=$!
    for i in $(seq 50); do [ -S "$XDG_RUNTIME_DIR/focus-0" ] && break; sleep 0.2; done
    [ -S "$XDG_RUNTIME_DIR/focus-0" ] || { echo "FAIL: kwin did not start"; cat "$XDG_RUNTIME_DIR/kwin.log"; kill $K; exit 1; }
    win() {
      WAYLAND_DISPLAY=focus-0 GDK_BACKEND=wayland python3 -u -c "
import sys, gi
gi.require_version(\"Gtk\", \"3.0\")
from gi.repository import Gtk
w = Gtk.Window(title=sys.argv[1]); w.set_default_size(300, 200)
w.connect(\"notify::is-active\", lambda w, _: w.is_active() and print(\"active\", sys.argv[1]))
w.connect(\"map-event\", lambda *_: print(\"mapped\", sys.argv[1]))
w.show_all(); Gtk.main()" "$1" >"$XDG_RUNTIME_DIR/$1.out" 2>&1 &
    }
    # 30 s: the gate runs this under strace, one tracer for the whole window leg; a window
    # that maps in 0.6 s alone took 5 to 6.6 s there, and over 10 s in full gates (2026-12-02).
    until_in() { for i in $(seq 150); do grep -q "$2" "$XDG_RUNTIME_DIR/$1.out" 2>/dev/null && return 0; sleep 0.2; done; return 1; }
    focus() { WAYLAND_DISPLAY=focus-0 python3 -c "
import sys; sys.path.insert(0, \"$HS/window\"); import kwin
kwin.focus_nearest([int(p) for p in sys.argv[1:]])" "$@"; }
    # A window that never maps names its own output and KWin'"'"'s.
    unmapped() { echo "FAIL: window $1 never mapped"; tail -20 "$XDG_RUNTIME_DIR/$1.out"; tail -20 "$XDG_RUNTIME_DIR/kwin.log"; }
    win A; A=$!; until_in A mapped || { unmapped A; kill $A $K; exit 1; }
    win B; B=$!; until_in B mapped || { unmapped B; kill $A $B $K; exit 1; }
    : >"$XDG_RUNTIME_DIR/A.out"; : >"$XDG_RUNTIME_DIR/B.out"
    rc=0
    # B mapped last, so it holds the focus: A first, then back to B, where the
    # nearest pid with a window wins (99999 has none, B ranks above A).
    focus $A || rc=1
    until_in A "active A" && echo "ok: A activated" || { echo "FAIL: A never active"; rc=1; }
    focus 99999 $B $A || rc=1
    until_in B "active B" && echo "ok: B activated" || { echo "FAIL: B never active"; rc=1; }
    [ $rc = 0 ] || tail -20 "$XDG_RUNTIME_DIR/kwin.log"
    kill $A $B $K; wait $K 2>/dev/null
    exit $rc
  '
rc=$?
rm -rf "$ISO"
exit $rc

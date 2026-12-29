#!/bin/sh
# Placement on KDE against a real KWin: a private virtual kwin_wayland that draws
# nowhere, with its own HOME, config, runtime dir and session bus (kwinprobe.sh's
# isolation). kwinplacecheck.py runs as its session app, a native Wayland window
# placed by kwin.Session's scripts, and reads KWin's view of it through a probe script.
#
#     sh window/kwinplacecheck.sh                      # the placement
#     sh window/kwinplacecheck.sh kwinactivecheck.py   # another check, in the same private KWin
set -u
for t in kwin_wayland dbus-run-session gdbus; do
  command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed, KWin placement check not run"; exit 0; }
done
python3 -c 'import gi; gi.require_version("Gtk", "3.0")' 2>/dev/null \
  || { echo "SKIP: no system GTK3 python, KWin placement check not run"; exit 0; }
W=$(cd "$(dirname "$0")" && pwd)
ISO=$(mktemp -d)
mkdir -p "$ISO/home" "$ISO/config" "$ISO/cache" "$ISO/data" "$ISO/run"
chmod 700 "$ISO/run"
env -i PATH="$PATH" HOME="$ISO/home" XDG_CONFIG_HOME="$ISO/config" XDG_CACHE_HOME="$ISO/cache" \
  XDG_DATA_HOME="$ISO/data" XDG_RUNTIME_DIR="$ISO/run" LANG=C.UTF-8 W="$W" CHECK="${1:-kwinplacecheck.py}" \
  KWINPLACE_TIMEOUT="${KWINPLACE_TIMEOUT:-}" KWIN_LOG="$ISO/run/kwin.log" GDK_BACKEND=wayland XDG_CURRENT_DESKTOP=KDE \
  dbus-run-session --config-file="$W/private-bus.conf" -- sh -c '
    : >"$KWIN_LOG"
    # The session app gets DISPLAY from KWin; its exit ends KWin, and its status is
    # written out because kwin_wayland does not pass it on.
    printf "#!/bin/sh\ncd \"%s\" && python3 -u \"%s\"\necho \$? >\"%s/rc\"\n" \
      "$W" "$CHECK" "$XDG_RUNTIME_DIR" >"$XDG_RUNTIME_DIR/session.sh"
    chmod +x "$XDG_RUNTIME_DIR/session.sh"
    # Only a hang guard: 18 s on a quiet box, past 60 beside the gate'"'"'s other browser checks.
    timeout "${KWINPLACE_TIMEOUT:-240}" kwin_wayland --virtual --width 1200 --height 800 --socket place-0 \
      --exit-with-session "$XDG_RUNTIME_DIR/session.sh" >>"$KWIN_LOG" 2>&1
    ended=$?
    grep -E "^(ok|FAIL)" "$KWIN_LOG"
    [ "$ended" != 124 ] || echo "FAIL: stopped by its time limit after the last step above"
    rc=$(cat "$XDG_RUNTIME_DIR/rc" 2>/dev/null || echo 1)
    [ "$rc" = 0 ] || grep -E "js:|qml|rror|Trace|File \"" "$KWIN_LOG" | grep -v PLACEPROBE | tail -30
    exit "$rc"
  '
rc=$?
fusermount3 -u "$ISO/run/doc" 2>/dev/null  # the document portal leaves its FUSE mount behind
rm -rf "$ISO"
exit $rc

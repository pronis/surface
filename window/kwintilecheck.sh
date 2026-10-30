#!/bin/sh
# Placement.pin against a real KWin: a private virtual kwin_wayland with Xwayland that
# draws nowhere, with its own HOME, config, runtime dir and session bus (kwinprobe.sh's
# isolation). kwintilecheck.py runs as its session app and reads, through a KWin script,
# whether KWin would snap the window into a tile when it is dragged to a screen edge.
#
#     sh window/kwintilecheck.sh
set -u
for t in kwin_wayland Xwayland dbus-run-session gdbus; do
  command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed, KWin tile check not run"; exit 0; }
done
python3 -c 'import gi; gi.require_version("Gtk", "3.0")' 2>/dev/null \
  || { echo "SKIP: no system GTK3 python, KWin tile check not run"; exit 0; }
W=$(cd "$(dirname "$0")" && pwd)
ISO=$(mktemp -d)
mkdir -p "$ISO/home" "$ISO/config" "$ISO/cache" "$ISO/data" "$ISO/run"
chmod 700 "$ISO/run"
env -i PATH="$PATH" HOME="$ISO/home" XDG_CONFIG_HOME="$ISO/config" XDG_CACHE_HOME="$ISO/cache" \
  XDG_DATA_HOME="$ISO/data" XDG_RUNTIME_DIR="$ISO/run" LANG=C.UTF-8 W="$W" \
  KWIN_LOG="$ISO/run/kwin.log" GDK_BACKEND=x11 \
  dbus-run-session -- sh -c '
    : >"$KWIN_LOG"
    # The session app gets DISPLAY from KWin; its exit ends KWin, and its status is
    # written out because kwin_wayland does not pass it on.
    printf "#!/bin/sh\ncd \"%s\" && python3 -u kwintilecheck.py\necho \$? >\"%s/rc\"\n" \
      "$W" "$XDG_RUNTIME_DIR" >"$XDG_RUNTIME_DIR/session.sh"
    chmod +x "$XDG_RUNTIME_DIR/session.sh"
    timeout 60 kwin_wayland --virtual --xwayland --width 1200 --height 800 --socket tile-0 \
      --exit-with-session "$XDG_RUNTIME_DIR/session.sh" >>"$KWIN_LOG" 2>&1
    grep -E "^(ok|FAIL)" "$KWIN_LOG"
    rc=$(cat "$XDG_RUNTIME_DIR/rc" 2>/dev/null || echo 1)
    [ "$rc" = 0 ] || tail -30 "$KWIN_LOG"
    exit "$rc"
  '
rc=$?
rm -rf "$ISO"
exit $rc

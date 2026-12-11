#!/bin/sh
# The F11 cockpit after another window's fullscreen takeover (fullcheck.py), on the
# live Hyprland session: the pin rule and the takeover exist only in the compositor.
# By hand, at the desk: it switches to an empty workspace for ~20 s and back.
set -eu
# A test window binds no global key: the live session's binds are the owner's.
export PRONIS_VOICE_KEY= PRONIS_SUMMON_KEY=
unset GDK_BACKEND
cd "$(dirname "$0")"
if [ -z "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]; then
  sig=$(ls "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/hypr/" 2>/dev/null | head -1)
  [ -n "$sig" ] || { echo "SKIP: no Hyprland session, full check not run"; exit 0; }
  export HYPRLAND_INSTANCE_SIGNATURE="$sig"
fi
command -v hyprctl >/dev/null 2>&1 || { echo "SKIP: hyprctl missing, full check not run"; exit 0; }
python3 -c "import gi; gi.require_version('Gtk','3.0'); gi.require_version('WebKit2','4.1')" \
  2>/dev/null || { echo "SKIP: GTK3/WebKit2 typelib missing, full check not run"; exit 0; }
exec python3 fullcheck.py

#!/bin/sh
# Manual takeover step for V2-5c (route 1) — never run by a conductor task,
# only by hand once the daemon side (dbus_daemon.py) is reviewed and wanted.
#
# Stops dunst and installs a user D-Bus service file that makes hai-surface
# win org.freedesktop.Notifications activation from now on (user dir outranks
# /usr/share). Reverse with uninstall.sh in this directory.
set -eu
cd "$(dirname "$0")/.."
REPO="$(pwd)"
EXEC="$REPO/.venv/bin/hai-surface"
if [ ! -x "$EXEC" ]; then
  echo "install.sh: $EXEC not found — run 'uv sync --all-extras' first" >&2
  exit 1
fi

DEST_DIR="$HOME/.local/share/dbus-1/services"
DEST="$DEST_DIR/org.freedesktop.Notifications.service"
mkdir -p "$DEST_DIR"
sed "s|@HAI_SURFACE_EXEC@|$EXEC|" dbus/org.freedesktop.Notifications.service.in > "$DEST"
echo "installed: $DEST"

if systemctl --user is-enabled dunst >/dev/null 2>&1 || systemctl --user is-active dunst >/dev/null 2>&1; then
  systemctl --user stop dunst || true
  systemctl --user mask dunst
  echo "dunst stopped and masked (undo: dbus/uninstall.sh)"
fi

echo "start hai-surface (uv run hai-surface, or systemd) to take ownership of the name."

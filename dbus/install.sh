#!/bin/sh
# Manual takeover step for V2-5c (route 1) — never run by a conductor task,
# only by hand once the daemon side (dbus_daemon.py) is reviewed and wanted.
#
# Stops dunst and installs a user D-Bus service file that makes pronis-surface
# win org.freedesktop.Notifications activation from now on (user dir outranks
# /usr/share). Reverse with uninstall.sh in this directory.
set -eu
cd "$(dirname "$0")/.."
REPO="$(pwd)"

# On Omarchy the name is held by the Omarchy shell — one quickshell process
# that is also the bar, the launcher, the lock screen and the idle handling.
# Taking the name means stopping all of that, which is not a trade this script
# gets to make on the owner's behalf. Route 2 gets the notifications to the
# avatar without it, and is already the default there (config.py).
if [ -d /usr/share/omarchy ]; then
  cat >&2 <<'OMARCHY'
install.sh: Omarchy detected — refusing.

org.freedesktop.Notifications is owned by the Omarchy shell (quickshell),
which also draws the bar, the launcher and the lock screen. Taking the name
from it means stopping the desktop, not just its popups.

Use route 2 instead — the avatar sees every notification, Omarchy keeps
showing them:

    PRONIS_SURFACE_NOTIFICATIONS_ROUTE=monitor hai-surface

which is what hai-surface already defaults to on Omarchy. If you really do
want the takeover, stop the shell yourself first and re-run with
PRONIS_SURFACE_FORCE_NOTIFICATION_TAKEOVER=1.
OMARCHY
  [ "${PRONIS_SURFACE_FORCE_NOTIFICATION_TAKEOVER:-${HAI_SURFACE_FORCE_NOTIFICATION_TAKEOVER:-}}" = "1" ] || exit 1
  echo "install.sh: forced past the Omarchy guard." >&2
fi

EXEC="$REPO/.venv/bin/hai-surface"
if [ ! -x "$EXEC" ]; then
  echo "install.sh: $EXEC not found — run 'uv sync --all-extras' first" >&2
  exit 1
fi

DEST_DIR="$HOME/.local/share/dbus-1/services"
DEST="$DEST_DIR/org.freedesktop.Notifications.service"
mkdir -p "$DEST_DIR"
sed "s|@PRONIS_SURFACE_EXEC@|$EXEC|" dbus/org.freedesktop.Notifications.service.in > "$DEST"
echo "installed: $DEST"

if systemctl --user is-enabled dunst >/dev/null 2>&1 || systemctl --user is-active dunst >/dev/null 2>&1; then
  systemctl --user stop dunst || true
  systemctl --user mask dunst
  echo "dunst stopped and masked (undo: dbus/uninstall.sh)"
fi

echo "start hai-surface (uv run hai-surface, or systemd) to take ownership of the name."

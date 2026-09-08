#!/bin/sh
# Reverses install.sh: drop the service file, re-enable dunst.
set -eu
rm -f "$HOME/.local/share/dbus-1/services/org.freedesktop.Notifications.service"
echo "service file removed"
# install.sh only ever masks dunst where dunst is the popup daemon; on a
# desktop with another one (Omarchy's shell) there is nothing to unmask, and
# `unmask` on a unit that does not exist would take this script down with it.
if systemctl --user list-unit-files dunst.service >/dev/null 2>&1 &&
   systemctl --user list-unit-files dunst.service | grep -q dunst; then
  systemctl --user unmask dunst
  systemctl --user start dunst
  echo "dunst re-enabled"
else
  echo "no dunst unit here — nothing else to undo"
fi

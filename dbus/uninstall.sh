#!/bin/sh
# Reverses install.sh: drop the service file, re-enable dunst.
set -eu
rm -f "$HOME/.local/share/dbus-1/services/org.freedesktop.Notifications.service"
echo "service file removed"
systemctl --user unmask dunst
systemctl --user start dunst
echo "dunst re-enabled"

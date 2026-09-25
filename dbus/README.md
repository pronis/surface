# Owning `org.freedesktop.Notifications` (V2-5c, route 1)

`hai_surface.dbus_daemon` calls `RequestName` for the well-known notifications
name instead of only monitoring it (route 2, `dbus_notify.py`). It is the
default pump (`HAI_SURFACE_NOTIFICATIONS_ROUTE=daemon`) and safe to leave
running as-is: `RequestName` only succeeds against an owner that itself asked
`ALLOW_REPLACEMENT`, and dunst does not, so until dunst is stopped this pump
just keeps losing the request and retrying — no notifications reach the
avatar, but nothing else changes either.

**Not on Omarchy.** There the name is owned by the Omarchy shell — one
quickshell process that is also the bar, the launcher and the lock screen — so
taking it means stopping the desktop, not just its popups. `install.sh` detects
`/usr/share/omarchy` and refuses; `hai-surface` defaults to route `off` there:
the desktop's notifications stay Omarchy's alone, and HAI OS's own notices
reach the avatar through the socket's `notify` message instead of the bus.
Route 2 (`monitor`) is still available, but it copies every Omarchy popup
onto the avatar, so each one shows twice. The refusal is overridable with
`HAI_SURFACE_FORCE_NOTIFICATION_TAKEOVER=1`, once the shell is stopped by hand.

To actually take over on a dunst desktop (the avatar becomes the sole
notification surface, dunst stops popping):

```sh
dbus/install.sh
```

Stops and masks the `dunst` user service, and installs
`~/.local/share/dbus-1/services/org.freedesktop.Notifications.service`
pointing at this checkout's `.venv/bin/hai-surface` — a user-dir service file
outranks dunst's own `/usr/share` one for future activation too, so a fresh
login also lands on hai-surface. Then start (or restart) `hai-surface` itself;
it will win `RequestName` immediately since nothing else holds the name.

`dbus/uninstall.sh` reverses both steps: removes the service file, unmasks and
restarts dunst.

This step is deliberately never run by a conductor task — it changes what pops
on the live desktop, and no sandboxed task can even reach the real session bus
(`AF_UNIX` is blocked there) to do it. It is the one manual action this
feature needs from here on.

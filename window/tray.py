"""A tray icon that brings the hidden window back: a StatusNotifierItem over Gio.

A minimised window has no pixels left to click, so while it is hidden the window
shows this icon in the system tray (Omarchy's quickshell `Tray` widget, KDE
Plasma's tray) and a left click summons it. The protocol is two D-Bus calls: own
`org.kde.StatusNotifierItem-<pid>-1`, export `/StatusNotifierItem`, then tell the
`org.kde.StatusNotifierWatcher` the name, again for each watcher that appears: a bar
that restarts starts with an empty list. Dropping the name is how the icon goes away,
so nothing here draws or keeps state beyond one bus connection.

No watcher on the bus means no tray: `show` logs one line and the other ways back
(key, signal, timer, a question) are untouched. Never raises, never blocks: every
bus call is asynchronous.
"""

from __future__ import annotations

import math
import os
import sys

from name import NAME
from pick_path import program_name

BUS_NAME = "org.kde.StatusNotifierItem-{pid}-1"
ITEM_PATH = "/StatusNotifierItem"
WATCHER = ("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
           "org.kde.StatusNotifierWatcher")
#: The orb's own teal (`--teal` in cockpit/style.css), so the icon reads as the face.
TEAL = (0, 229, 204)
#: Sizes offered; the bar picks the nearest to its slot.
SIZES = (22, 32, 48)

_PROPS = (("Category", "s"), ("Id", "s"), ("Title", "s"), ("Status", "s"), ("WindowId", "u"),
          ("IconName", "s"), ("IconPixmap", "a(iiay)"), ("ItemIsMenu", "b"))
_XY = (("x", "i"), ("y", "i"))
_METHODS = (("ContextMenu", _XY), ("Activate", _XY), ("SecondaryActivate", _XY),
            ("Scroll", (("delta", "i"), ("orientation", "s"))))


def _node_xml():
    props = "".join(f'<property name="{n}" type="{t}" access="read"/>' for n, t in _PROPS)
    methods = "".join(
        f'<method name="{m}">' + "".join(
            f'<arg type="{t}" name="{n}" direction="in"/>' for n, t in args) + "</method>"
        for m, args in _METHODS)
    return f'<node><interface name="org.kde.StatusNotifierItem">{props}{methods}</interface></node>'


NODE_XML = _node_xml()


def icon_pixmap(size):
    """The orb as a ring round a dot, `(width, height, bytes)` in the ARGB32,
    network byte order the protocol asks for. Edges are anti-aliased by coverage
    so it reads on a dark bar without a halo; drawn here because the face itself
    is a Rive animation and the repo ships no still image of it."""
    r_out, r_in, r_dot = size * 0.46, size * 0.34, size * 0.17
    mid = (size - 1) / 2
    out = bytearray()
    for y in range(size):
        for x in range(size):
            d = math.hypot(x - mid, y - mid)
            # 1.0 inside the shape, ramping to 0 over one pixel at each edge
            ring = min(1.0, r_out + 0.5 - d, d - r_in + 0.5)
            dot = r_dot + 0.5 - d
            a = max(0.0, min(1.0, max(ring, dot)))
            out += bytes((round(a * 255), *TEAL))
    return size, size, bytes(out)


def item_properties():
    """Every property of the item as `{name: (signature, python value)}`."""
    return {
        "Category": ("s", "ApplicationStatus"),
        "Id": ("s", program_name()),
        "Title": ("s", NAME),
        "Status": ("s", "Active"),
        "WindowId": ("u", 0),
        "IconName": ("s", ""),  # empty: the bar falls back to the pixmap
        "IconPixmap": ("a(iiay)", [icon_pixmap(s) for s in SIZES]),
        "ItemIsMenu": ("b", False),
    }


class Tray:
    """Shows `item_properties` on the session bus until `hide`; a click calls `on_activate`."""

    def __init__(self, on_activate, log=None):
        self.on_activate = on_activate
        self.log = log or (lambda msg: print(f"window: {msg}", file=sys.stderr))
        self.conn = None
        self.reg = None
        self.owner = None
        self.watch = None
        self.props = None

    def show(self):
        if self.owner is not None:
            return
        try:
            from gi.repository import Gio, GLib
            self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            info = Gio.DBusNodeInfo.new_for_xml(NODE_XML).interfaces[0]
            self.props = {k: GLib.Variant(sig, v) for k, (sig, v) in item_properties().items()}
            self.reg = self.conn.register_object(
                ITEM_PATH, info, self._on_call, lambda *a: self.props.get(a[-1]), None)
            self.owner = Gio.bus_own_name_on_connection(
                self.conn, BUS_NAME.format(pid=os.getpid()), Gio.BusNameOwnerFlags.NONE,
                self._follow_watcher, None)
        except Exception as exc:  # no session bus, or no GLib: carry on without a tray
            self.log(f"no tray icon: {exc}")
            self.hide()

    def hide(self):
        from gi.repository import Gio
        if self.watch is not None:
            Gio.bus_unwatch_name(self.watch)
            self.watch = None
        if self.owner is not None:
            Gio.bus_unown_name(self.owner)
            self.owner = None
        if self.conn is not None and self.reg is not None:
            self.conn.unregister_object(self.reg)
        self.reg = self.conn = None

    def _follow_watcher(self, conn, name):
        """Name owned: only now can a watcher follow it, so tell each one that appears."""
        from gi.repository import Gio

        self.watch = Gio.bus_watch_name_on_connection(
            conn, WATCHER[0], Gio.BusNameWatcherFlags.AUTO_START,
            lambda *_: self._announce(conn, name),
            lambda *_: self.log("no tray to show the icon in, until one starts"))

    def _announce(self, conn, name):
        from gi.repository import Gio, GLib

        def done(_conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error as exc:
                self.log(f"the tray did not take the icon: {exc.message}")

        conn.call(*WATCHER[:3], "RegisterStatusNotifierItem", GLib.Variant("(s)", (name,)),
                  None, Gio.DBusCallFlags.NONE, 2000, None, done)

    def _on_call(self, _conn, _sender, _path, _iface, method, _params, invocation):
        invocation.return_value(None)
        if method == "Activate":  # a left click; the menu, middle click and wheel do nothing
            self.on_activate()

"""A tray icon that brings the hidden window back: a StatusNotifierItem over Gio.

A minimised window has no pixels left to click, so while it is hidden the window
shows this icon in the system tray (Omarchy's quickshell `Tray` widget, KDE
Plasma's tray) and a left click summons it. The protocol is two D-Bus calls: own
`org.kde.StatusNotifierItem-<pid>-1`, export `/StatusNotifierItem`, then tell the
`org.kde.StatusNotifierWatcher` the name. Dropping the name is how the icon goes
away, so nothing here draws or keeps state beyond one bus connection.

No watcher on the bus means no tray: `show` logs one line and the other ways back
(key, signal, timer, a question) are untouched. Never raises, never blocks: every
bus call is asynchronous.
"""

from __future__ import annotations

import math
import os
import sys

BUS_NAME = "org.kde.StatusNotifierItem-{pid}-1"
ITEM_PATH = "/StatusNotifierItem"
WATCHER = ("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
           "org.kde.StatusNotifierWatcher")
#: The orb's own teal (`--teal` in cockpit/style.css), so the icon reads as the face.
TEAL = (0, 229, 204)
#: Sizes offered; the bar picks the nearest to its slot.
SIZES = (22, 32, 48)

NODE_XML = """<node><interface name="org.kde.StatusNotifierItem">
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="WindowId" type="u" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="IconPixmap" type="a(iiay)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <method name="ContextMenu"><arg type="i" name="x" direction="in"/><arg type="i" name="y" direction="in"/></method>
  <method name="Activate"><arg type="i" name="x" direction="in"/><arg type="i" name="y" direction="in"/></method>
  <method name="SecondaryActivate"><arg type="i" name="x" direction="in"/><arg type="i" name="y" direction="in"/></method>
  <method name="Scroll"><arg type="i" name="delta" direction="in"/><arg type="s" name="orientation" direction="in"/></method>
</interface></node>"""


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
        "Id": ("s", "hai-window"),
        "Title": ("s", "HAI OS"),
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
        self.log = log or (lambda msg: print(f"hai-window: {msg}", file=sys.stderr))
        self.conn = None
        self.reg = None
        self.owner = None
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
                self._announce, None)
        except Exception as exc:  # no session bus, or no GLib: carry on without a tray
            self.log(f"no tray icon: {exc}")
            self.hide()

    def hide(self):
        from gi.repository import Gio
        if self.owner is not None:
            Gio.bus_unown_name(self.owner)
            self.owner = None
        if self.conn is not None and self.reg is not None:
            self.conn.unregister_object(self.reg)
        self.reg = self.conn = None

    def _announce(self, conn, name):
        """Name owned: only now can the watcher follow it, so tell it."""
        from gi.repository import Gio, GLib

        def done(_conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error as exc:  # nothing owns the watcher name: there is no tray
                self.log(f"no tray to show the icon in: {exc.message}")

        conn.call(*WATCHER[:3], "RegisterStatusNotifierItem", GLib.Variant("(s)", (name,)),
                  None, Gio.DBusCallFlags.NONE, 2000, None, done)

    def _on_call(self, _conn, _sender, _path, _iface, method, _params, invocation):
        invocation.return_value(None)
        if method == "Activate":  # a left click; the menu, middle click and wheel do nothing
            self.on_activate()

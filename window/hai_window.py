#!/usr/bin/env python3
"""HAI OS always-on avatar window: GTK3 + WebKit2, X11.

One undecorated, always-on-top, skip-taskbar window holding a WebKit2 view on
the avatar page, anchored to the top-right of a monitor's work area and
transparent wherever the toolkit allows it (an RGBA visual under a running
compositor, plus a transparent WebKit background).

X11 only. `_NET_WM_STATE_ABOVE` is what KDE/X11 honours; the Wayland path is
gtk-layer-shell and is documented, not built — see the README.

    python3 window/hai_window.py --url http://127.0.0.1:8080/avatar/index.html
"""

from __future__ import annotations

import argparse
import os
import sys

TITLE = "HAI OS avatar"
DEFAULT_URL = "http://127.0.0.1:8080/avatar/index.html"
# Long enough for the page to paint its first frames before the pixbuf grab.
SCREENSHOT_SETTLE_MS = 1200
AVATAR_MARKERS = ("/avatar/index.html", "/avatar/rive/index.html")


def derive_cockpit_url(avatar_url):
    """The cockpit URL that sits beside `avatar_url` on the same server, if any."""
    for marker in AVATAR_MARKERS:
        idx = avatar_url.find(marker)
        if idx != -1:
            return avatar_url[:idx] + "/cockpit/index.html"
    return None


def top_right(workarea, size, margin):
    """Position of a `size` window in the top-right of `workarea`, `margin` in.

    `workarea` is (x, y, w, h), `size` is (w, h); the result is clamped to the
    area's own origin so an oversized window still lands on the monitor.
    """
    ax, ay, aw, ah = workarea
    w, h = size
    return ax + max(aw - w - margin, 0), ay + max(min(margin, ah - h), 0)


def parse_size(text):
    w, _, h = text.lower().partition("x")
    return int(w), int(h)


def parse_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", default=env("HAI_WINDOW_URL", DEFAULT_URL))
    p.add_argument("--size", type=parse_size, default=env("HAI_WINDOW_SIZE", "320x320"))
    p.add_argument("--margin", type=int, default=int(env("HAI_WINDOW_MARGIN", "24")))
    p.add_argument(
        "--monitor",
        type=int,
        default=int(env("HAI_WINDOW_MONITOR", "-1")),
        help="monitor index to anchor to; -1 is the primary one",
    )
    p.add_argument("--screenshot", metavar="PNG", help="write the window's pixels here once loaded")
    p.add_argument(
        "--exit-after", type=float, default=0.0, help="quit after N seconds; 0 runs until closed"
    )
    p.add_argument(
        "--cockpit-url",
        default=env("HAI_WINDOW_COCKPIT_URL"),
        help="opened on click; derived from --url (avatar -> cockpit) when unset",
    )
    p.add_argument(
        "--dashboard-size",
        type=parse_size,
        default=env("HAI_WINDOW_DASHBOARD_SIZE", "1280x800"),
        help="window size grown to on click, before loading the cockpit",
    )
    return p.parse_args(argv)  # argparse runs `type` over a string default too


def main(argv=None):
    args = parse_args(argv)

    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, WebKit2  # noqa: F401

    if Gdk.Display.get_default() is None:
        print("hai-window: no display — set DISPLAY (X11) and retry", file=sys.stderr)
        return 2

    GLib.set_prgname("hai-window")  # the WM_CLASS a KDE window rule would match
    width, height = args.size

    win = Gtk.Window(title=TITLE)
    win.set_decorated(False)
    win.set_resizable(False)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    # Both hints must be set before the window is mapped: with a WM, GTK sends
    # the client message either way; with none (xvfb) it only writes
    # _NET_WM_STATE itself, from the pre-map state, as the window is mapped.
    win.set_keep_above(True)
    win.set_app_paintable(True)  # skips the theme's opaque background
    win.set_size_request(width, height)
    win.set_default_size(width, height)
    win.connect("destroy", Gtk.main_quit)

    screen = win.get_screen()
    visual = screen.get_rgba_visual()
    if visual is not None and screen.is_composited():
        win.set_visual(visual)

    view = WebKit2.WebView()
    view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
    win.add(view)

    def anchor(*_):
        display = Gdk.Display.get_default()
        monitor = display.get_monitor(args.monitor) if args.monitor >= 0 else None
        monitor = monitor or display.get_primary_monitor() or display.get_monitor(0)
        area = monitor.get_workarea()
        x, y = top_right(
            (area.x, area.y, area.width, area.height), win.get_size(), args.margin
        )
        win.move(x, y)
        return False

    anchor()
    win.connect("map-event", anchor)  # a WM that ignored the initial position

    # Click transitions the small chromeless avatar into the full cockpit
    # dashboard: grow the window first, then load the dashboard page into the
    # same view, rather than navigating in place at the idle size — the
    # cockpit is a multi-panel layout that a 320x320 avatar window cannot show.
    cockpit_url = args.cockpit_url or derive_cockpit_url(args.url)
    ui = {"dashboard": False}

    def show_dashboard():
        if ui["dashboard"] or not cockpit_url:
            return
        ui["dashboard"] = True
        width, height = args.dashboard_size
        win.set_size_request(width, height)
        win.resize(width, height)
        anchor()
        view.load_uri(cockpit_url)

    def on_click(_widget, event):
        if event.button == 1:
            show_dashboard()
        return False

    view.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
    view.connect("button-press-event", on_click)

    def screenshot_path():
        if not args.screenshot:
            return None
        if not ui["dashboard"]:
            return args.screenshot
        stem, dot, ext = args.screenshot.rpartition(".")
        return f"{stem}-dashboard.{ext}" if dot else args.screenshot + "-dashboard"

    def grab():
        gdk_window = win.get_window()
        path = screenshot_path()
        if gdk_window is None or path is None:
            return False
        pixbuf = Gdk.pixbuf_get_from_window(
            gdk_window, 0, 0, gdk_window.get_width(), gdk_window.get_height()
        )
        if pixbuf is not None:
            pixbuf.savev(path, "png", [], [])
        return False

    def on_load(_view, event):
        # Only a finished load earns a screenshot, so a missing file is a failed
        # page and not a slow one.
        if args.screenshot and event == WebKit2.LoadEvent.FINISHED:
            GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)

    view.connect("load-changed", on_load)

    if args.exit_after > 0:
        GLib.timeout_add(int(args.exit_after * 1000), lambda: (Gtk.main_quit(), False)[1])

    view.load_uri(args.url)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())

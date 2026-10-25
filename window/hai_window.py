#!/usr/bin/env python3
"""HAI OS always-on avatar window: GTK3 + WebKit2, X11 or Hyprland.

One undecorated, always-on-top, skip-taskbar window holding two WebKit2 views
(the avatar page and, once first opened, the cockpit), anchored to the top-right
of a monitor's work area and transparent wherever the toolkit allows it (an RGBA
visual under a running compositor, plus a transparent WebKit background).

Two placement backends, picked from the session rather than from a flag:

* **X11** — `_NET_WM_STATE_ABOVE` and `gtk_window_move`, which KDE/X11 honours.
  The hints go on the window before it is mapped, so they hold even with no
  window manager running (that is what `window/check.sh` grades under Xvfb).
* **Hyprland** (so, Omarchy) — none of that exists on Wayland: a client cannot
  position itself or ask to stay on top. `hypr.py` asks the compositor for the
  equivalent instead, `float` + `pin` + a move dispatch. Every X11 call below
  is left in place and is simply inert there.

Another Wayland compositor (KDE's, the only session Plasma 6 installs) is given
the X11 backend through XWayland, where the window manager honours the same
calls as on a real X server (`gdk_backend`). As a native Wayland window it
opened wherever the compositor put it, under other windows, and grew off the
right edge. `gtk-layer-shell` is the native answer and is a package to install
(`extra/gtk-layer-shell` on Arch); neither route here needs one.

    python3 window/hai_window.py --url http://127.0.0.1:18704/avatar/index.html
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import signal
import socket
import sys
import threading
import urllib.parse

# Run as a script, `window/` is already sys.path[0]; loaded any other way
# (tests import this file by path) it is not, and the sibling import fails.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hypr  # noqa: E402  (the path above has to be set first)
import tray  # noqa: E402
from shared import (  # noqa: E402,F401  (re-exported: the tests and checks read these off this module)
    ASK_TITLE,
    AVATAR_MARKERS,
    COCKPIT,
    DEFAULT_PORTS,
    DEFAULT_TOKEN_DIR,
    DEFAULT_TOKEN_FILE,
    DEFAULT_URL,
    DOCK_MAX,
    DOCK_STRIP,
    FACE_RATIO,
    IDLE_DIVISOR,
    IDLE_MAX,
    IDLE_MIN,
    JSC_GC_SIGNAL,
    MIN_DASHBOARD,
    MINI_CSS,
    MINIMISE_MINUTES,
    OPTION_NAMES,
    ORB_CENTRE,
    PLACEMENT_RETRY_MS,
    PLACEMENT_TRIES,
    PROJECT_MAX,
    REVEAL_MS,
    SCREENSHOT_SETTLE_MS,
    STATE_SAVE_DEBOUNCE_MS,
    SWAP_BLANK_MS,
    TITLE,
    TOAST_CSS,
    TOAST_GAP,
    TOAST_MS,
    TOAST_STACK_MAX,
    TOAST_TITLE,
    TOAST_WIDTH,
    WINDOW_STATE_FILE,
    WindowState,
    anchored,
    beside,
    checkout_head,
    cinny_bases,
    coalesced,
    default_dashboard_size,
    default_token_file,
    derive_cockpit_url,
    dock_height,
    external_url,
    fullscreen_zoom,
    guarded,
    has_other_account,
    head_moved,
    idle_size,
    loopback_base,
    mini_size,
    navigation_verdict,
    own_origin,
    own_pages,
    parse_size,
    read_token,
    read_window_options,
    read_window_size,
    token_script,
    top_right,
    window_title,
    write_window_options,
    write_window_size,
)


def parse_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", default=env("HAI_WINDOW_URL", DEFAULT_URL))
    # 256, not the avatar body's own 320: the orb and its label only fill the
    # middle ~64% of the raster, so a 320 window puts 60px of nothing down each
    # side. The canvas scales to whatever this is (avatar/index.html).
    p.add_argument("--size", type=parse_size, default=env("HAI_WINDOW_SIZE", "auto"))
    p.add_argument("--margin", type=int, default=int(env("HAI_WINDOW_MARGIN", "24")))
    p.add_argument(
        "--monitor",
        type=int,
        default=int(env("HAI_WINDOW_MONITOR", "-1")),
        help="monitor index to anchor to; -1 is the primary one",
    )
    p.add_argument("--screenshot", metavar="PNG", help="write the window's pixels here once loaded")
    p.add_argument("--mute", action="store_true", help="play no sound (the checks)")
    p.add_argument(
        "--exit-after", type=float, default=0.0, help="quit after N seconds; 0 runs until closed"
    )
    p.add_argument(
        "--cockpit-url",
        default=env("HAI_WINDOW_COCKPIT_URL"),
        help="opened on click; derived from --url (avatar -> cockpit) when unset",
    )
    p.add_argument(
        "--token-file",
        default=env("HAI_TOKEN_FILE") or default_token_file(),
        help="the cockpit's own token, handed to its pages as window.haiToken",
    )
    p.add_argument(
        "--other-file",
        default="~/.config/hai/matrix_other",
        help="setup's answer on a second Matrix account; yes loads its Messages view at start",
    )
    p.add_argument(
        "--dashboard-size",
        type=parse_size,
        default=default_dashboard_size(env),
        help="window size grown to on click, before loading the cockpit",
    )
    p.add_argument(
        "--voice-key",
        default=env("HAI_VOICE_KEY", "F10"),
        help="bound in Hyprland to toggle the microphone from anywhere; empty binds nothing",
    )
    p.add_argument(
        "--summon-key",
        default=env("HAI_SUMMON_KEY", "SUPER + F10"),
        help="bound in Hyprland to hide the window or bring it back; empty binds nothing",
    )
    p.add_argument(
        "--minimise-minutes",
        type=float,
        default=float(env("HAI_WINDOW_MINIMISE_MINUTES", str(MINIMISE_MINUTES))),
        help="a minimised window returns after this long; 0 never",
    )
    return p.parse_args(argv)  # argparse runs `type` over a string default too


def gdk_backend(env):
    """The GDK backend to ask for, or None to leave GTK's own choice alone.

    A Wayland session that is not Hyprland goes through XWayland: a native
    Wayland client cannot position itself or stay on top, and only Hyprland has
    `hypr.py` to ask the compositor instead. `wayland` stays as the fallback for
    a session with no XWayland; an explicit `GDK_BACKEND` always wins.

    A Wayland session with no `DISPLAY` yet (the unit started before Plasma
    exported it) asks for x11 alone: GTK would otherwise find `wayland-0` by
    itself and open the native window, while a failed start is retried by
    systemd with the full environment.
    """
    wayland = env.get("WAYLAND_DISPLAY") or env.get("XDG_SESSION_TYPE") == "wayland"
    if env.get("GDK_BACKEND") or not wayland or hypr.active(env):
        return None
    return "x11,wayland" if env.get("DISPLAY") else "x11"


def mesa_egl_vendor(sys_root, glvnd_dirs):
    """The Mesa EGL vendor file, when an NVIDIA card sits beside a display GPU Mesa drives.

    glvnd hands WebKit's EGL to NVIDIA's library whenever it is installed, so the web
    processes held the discrete GPU awake while the display ran on the integrated
    one; `WEBKIT_WEB_RENDER_DEVICE_FILE` did not move them. None when the boot
    display is NVIDIA's, or there is no NVIDIA card, or no Mesa vendor file.
    """
    drivers, display = set(), None
    for card in pathlib.Path(sys_root, "class/drm").glob("card[0-9]*"):
        driver = card / "device/driver"
        if not driver.exists():
            continue
        drivers.add(driver.resolve().name)
        vga = card / "device/boot_vga"
        if vga.is_file() and vga.read_text().strip() == "1":
            display = driver.resolve().name
    if "nvidia" not in drivers or display in (None, "nvidia"):
        return None
    for d in glvnd_dirs:
        found = sorted(pathlib.Path(d).glob("*mesa*.json"))
        if found:
            return str(found[0])
    return None


def feed_watchdog(glib, env=os.environ):
    """Tell systemd the GTK main loop is alive, at half its `WatchdogSec`.

    A wedged main loop leaves the window taking no input while the unit still
    reads as running (JavaScriptCore's GC deadlocked it twice on 2026-10-22,
    see `JSC_GC_SIGNAL`). The ping runs on the main loop, so a wedged loop stops
    it and systemd restarts the window. Without the unit's watchdog (a check,
    a terminal) this does nothing.
    Returns the source id, or None when there is no watchdog to feed."""
    addr, usec = env.get("NOTIFY_SOCKET"), env.get("WATCHDOG_USEC")
    if not addr or not usec:
        return None
    if addr.startswith("@"):  # an abstract socket
        addr = "\0" + addr[1:]
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)

    def ping():
        try:
            sock.sendto(b"WATCHDOG=1", addr)
        except OSError as exc:
            print(f"hai-window: watchdog ping failed: {exc}", file=sys.stderr)
        return True

    ping()
    return glib.timeout_add(max(1, int(usec) // 2000), ping)


def main(argv=None):
    args = parse_args(argv)

    backend = gdk_backend(os.environ)
    if backend:  # before gi opens the display
        os.environ["GDK_BACKEND"] = backend
        # Under XWayland the DMA-BUF renderer kept Xwayland at 80-100% of a core
        # while typing in Messages and the keys queued behind it; shared memory
        # measured 5-30%. Inherited by the web processes; an explicit value wins.
        os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
        mesa = mesa_egl_vendor("/sys", ("/etc/glvnd/egl_vendor.d", "/usr/share/glvnd/egl_vendor.d"))
        if mesa:
            os.environ.setdefault("__EGL_VENDOR_LIBRARY_FILENAMES", mesa)

    # JavaScriptCore pauses threads for its GC with SIGUSR1 unless told otherwise,
    # and the toggle below takes SIGUSR1 after WebKit has installed it: the GC's
    # pause then reached the toggle, never acked, and the main loop deadlocked
    # waiting on the collector. Read once when WebKit first loads; each web
    # process still logs "invalid option" for it (JSC's option parser), harmless.
    os.environ.setdefault("JSC_SIGNAL_FOR_GC", str(int(JSC_GC_SIGNAL)))

    import gi
    from gi.repository import GLib

    # Before Gtk is imported: its init freezes the X11 res_class from the
    # prgname, and the class is what a KDE window rule matches.
    GLib.set_prgname("hai-window")

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, WebKit2  # noqa: F401

    # The window's parts import gi at their top, so they load here, after the
    # environment above is set, and not at the top of this file.
    from placement import Placement

    if Gdk.Display.get_default() is None:
        print(
            "hai-window: no display — set DISPLAY (X11) or WAYLAND_DISPLAY and retry",
            file=sys.stderr,
        )
        return 2

    if args.size is None:
        display = Gdk.Display.get_default()
        monitor = display.get_monitor(args.monitor) if args.monitor >= 0 else None
        monitor = monitor or display.get_primary_monitor() or display.get_monitor(0)
        args.size = idle_size(monitor.get_geometry().width)
    width, height = args.size

    win = Gtk.Window(title=TITLE)
    win.set_decorated(False)
    # Resizable, even though every ordinary size change is this file's own
    # `win.resize()` call: `set_resizable(False)` makes GTK pin the WM size
    # hints' min and max to the current size, and a WM honours those hints
    # over a `begin_resize_drag` request — the edit-mode grip would ask and
    # be silently clamped straight back. Nothing else here gives the WM a way
    # to resize the window (it is undecorated, so there are no border handles
    # to grab), so this widens nothing outside the grip's own gesture.
    win.set_resizable(True)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    # Both hints must be set before the window is mapped: with a WM, GTK sends
    # the client message either way; with none (xvfb) it only writes
    # _NET_WM_STATE itself, from the pre-map state, as the window is mapped.
    win.set_keep_above(True)
    # KWin activates a window that maps with no user time, and an activated
    # keep-above window drops a fullscreen video under it: every restart
    # (git_sync's included) put the avatar over the owner's film. The
    # Hyprland twin of this is `hypr.no_initial_focus`.
    win.set_focus_on_map(False)
    win.set_app_paintable(True)  # skips the theme's opaque background
    win.set_size_request(width, height)
    win.set_default_size(width, height)
    win.connect("destroy", Gtk.main_quit)

    screen = win.get_screen()

    def css_scale():
        """Window pixels per CSS pixel: Xft.dpi/96 under XWayland, where GTK lengths are
        device pixels and CSS `px` is not dpi-scaled; 1 on Hyprland, where GTK scales for us.
        Read at every use, never once: the dpi is not yet set when the window starts at login."""
        if (not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
                and "X11" in type(screen.get_display()).__name__):
            return max(1.0, Gtk.Settings.get_default().props.gtk_xft_dpi / 1024 / 96)
        return 1.0

    # The closed window's size is `args.size` from here on; `normal_size` is what the owner's
    # `--size` (or the monitor) asked for, which the mini orb replaces while it is on.
    options = read_window_options()
    normal_size = args.size
    if options["mini"]:
        args.size = mini_size(css_scale())
        win.set_size_request(*args.size)
        win.set_default_size(*args.size)

    # What the window's parts share (`shared.WindowState`); the dicts are named here
    # as well, so the code still in `main()` reads them as it always did.
    wstate = WindowState(args, options)
    minimised = wstate.minimised
    quiet = wstate.quiet
    ui = wstate.ui
    keyboard = wstate.keyboard
    cinny = wstate.cinny
    cockpit = wstate.cockpit
    loaded_at = wstate.loaded_at
    cover = wstate.cover
    press = wstate.press
    cards = wstate.card_metrics
    # While minimised the tray icon is the one thing on screen: a click calls `summon`.
    tray_icon = tray.Tray(lambda: summon())

    visual = screen.get_rgba_visual()
    # No `is_composited()` gate: this window starts with the session, and KWin
    # answers False until its compositor is up, which left the window on a
    # depth-24 visual for the rest of its life — an opaque black slab behind a
    # page that is transparent everywhere but the orb. An RGBA visual with no
    # compositor running costs nothing: the alpha is composited against black,
    # which is what a depth-24 window shows there anyway.
    if visual is not None:
        win.set_visual(visual)

    page_origins = {own_origin(u) for u in (
        args.url, args.cockpit_url or derive_cockpit_url(args.url))} - {None}

    def on_own_page(view):
        """Whether the view now shows one of this window's own pages."""
        return own_origin(view.get_uri()) in page_origins

    def on_permission(view, request):
        """Grant capture to our own page, refuse everything else explicitly."""
        if isinstance(request, WebKit2.UserMediaPermissionRequest) and on_own_page(view):
            request.allow()
        else:
            request.deny()
        return True

    # One context for both views, so storage, cookies and the cockpit token in
    # localStorage are shared exactly as they were when one view held both pages.
    context = WebKit2.WebContext.get_default()
    # No HTTP cache. `python3 -m http.server` (what hai-cockpit.service runs)
    # sends Last-Modified and no Cache-Control, so WebKit caches heuristically
    # and keeps serving the avatar page it read the first time — an edit to
    # avatar/index.html then does nothing here until that expires, however
    # many times the window is restarted.
    context.set_cache_model(WebKit2.CacheModel.DOCUMENT_VIEWER)
    # Cinny notifies only where `Notification.permission` already reads "granted" (it
    # never asks), so the other account's origin is granted as each web process starts.
    # Not the HAI account's: its notices come from matrix_notify through the gateway.
    hai_base, other_base = cinny_bases(args.cockpit_url or derive_cockpit_url(args.url))
    context.connect("initialize-notification-permissions", lambda ctx: (
        ctx.initialize_notification_permissions(
            [WebKit2.SecurityOrigin.new_for_uri(other_base)] if other_base else [], [])))

    def launch_external(uri):
        if not uri:
            return
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error as exc:
            print(f"hai-window: could not open {uri}: {exc.message}", flush=True)

    def on_policy(_view, decision, kind):
        """A link asking for a new window opens in the default browser, never in here."""
        if kind != WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            return False
        launch_external(external_url(decision.get_navigation_action().get_request().get_uri()))
        decision.ignore()
        return True

    def on_view_policy(view, decision, kind):
        """`on_policy` for the orb and the cockpit, which stay on this window's own origins."""
        if kind == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            uri = decision.get_navigation_action().get_request().get_uri()
            verdict = navigation_verdict(uri, page_origins)
            if verdict == "allow":
                return False
            if verdict == "external":
                launch_external(uri)
            decision.ignore()
            return True
        return on_policy(view, decision, kind)

    # The script runs only in the top frame and only where `location.origin` is one of
    # this window's own, so neither a frame inside the cockpit nor a page on another
    # port of the same host (the pattern below ignores ports) can read the token.
    hand_token = token_script(read_token(args.token_file), sorted(page_origins))
    token_pages = own_pages(args.url, args.cockpit_url or derive_cockpit_url(args.url))

    def make_view():
        manager = WebKit2.UserContentManager()
        if hand_token:
            manager.add_script(WebKit2.UserScript.new(
                hand_token, WebKit2.UserContentInjectedFrames.TOP_FRAME,
                WebKit2.UserScriptInjectionTime.START, token_pages, None))
        view = WebKit2.WebView(web_context=context, user_content_manager=manager)
        view.set_is_muted(args.mute)
        # The page records the microphone itself and sends the samples over the
        # socket it already holds (hai_surface/voice.py) — the same path the cockpit
        # uses in a browser. WebKitGTK keeps capture off unless asked, and there is
        # no chrome here to answer a permission prompt with, so this window answers
        # for the two pages it ever loads: its own.
        view.get_settings().set_property("enable-media-stream", True)
        # This window has no inspector, so the page's console (a failed play(),
        # a script error) goes to stdout and from there to the unit's journal.
        view.get_settings().set_property("enable-write-console-messages-to-stdout", True)
        view.connect("permission-request", on_permission)
        view.connect("decide-policy", on_view_policy)
        view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        return view

    # Two views, one shown at a time: the orb's page and the cockpit's. Closing
    # to the orb hides the cockpit's view instead of loading the orb into it, so
    # the cockpit document (its terminals, its sockets, the Messages iframe)
    # survives the close. A hidden view is unmapped, which WebKit reports to the
    # page as `visibilityState: "hidden"`: that is how the cockpit knows nobody
    # is looking (notifications dim only when seen).
    orb_view = make_view()
    cockpit_view = make_view()
    holder = Gtk.Stack()
    holder.add(orb_view)
    holder.add(cockpit_view)
    # An overlay so Messages can be a second view over the cockpit (see `on_cinny`).
    overlay = Gtk.Overlay()
    overlay.add(holder)
    win.add(overlay)

    on_hyprland = hypr.active()
    placement = Placement(win, wstate, on_hyprland, normal_size)

    def set_rules():
        """Before the window is shown: the rule has to be in place by the time
        the compositor first composites it, or the avatar flashes as a grey
        slab. `set_prgname` above is what makes the class match."""
        try:
            hypr.no_blur("hai-window")
        except hypr.HyprError as exc:
            print(f"hai-window: could not turn off the backdrop blur: {exc}", file=sys.stderr)
        try:
            hypr.no_initial_focus("hai-window")
        except hypr.HyprError as exc:
            print(f"hai-window: could not map without focus: {exc}", file=sys.stderr)
        # The avatar too: mapped tiled, WebKit paints a tile-sized frame, and
        # when the dispatch shrinks it before the page repaints, Hyprland keeps
        # squeezing that frame into 120x188 (seen at boot and after the
        # screensaver, whose fullscreen hides and re-maps the avatar).
        try:
            hypr.popup_rule(TOAST_TITLE, ASK_TITLE, TITLE)
        except hypr.HyprError as exc:
            print(f"hai-window: could not float the avatar and its stack: {exc}", file=sys.stderr)

    if on_hyprland:
        set_rules()

    def bind_voice():
        """The page's own keydown only hears the key while this window has
        focus; the compositor's binding is what makes it work from anywhere."""
        if not args.voice_key:
            return
        toggle = str(pathlib.Path(__file__).resolve().parent / "hai-voice-toggle")
        try:
            hypr.bind(args.voice_key, toggle, "Toggle HAI voice")
        except hypr.HyprError as exc:
            print(f"hai-window: could not bind {args.voice_key}: {exc}", file=sys.stderr)

    def bind_summon():
        """The compositor's key that hides the window and brings it back: the one
        way to the window that needs nothing on screen, as the window is hidden."""
        if not args.summon_key:
            return
        toggle = str(pathlib.Path(__file__).resolve().parent / "hai-window-toggle")
        try:
            hypr.bind(args.summon_key, toggle, "Hide or show HAI OS")
        except hypr.HyprError as exc:
            print(f"hai-window: could not bind {args.summon_key}: {exc}", file=sys.stderr)

    if on_hyprland:
        bind_voice()
        bind_summon()

    # A Messages view whose page could not load is retried after this many seconds,
    # doubling up to the cap: the window can start before hai-cinny does (a boot, an
    # install), and a box with Messages off has no Cinny at all, so it stays quiet.
    CINNY_RETRY_S, CINNY_RETRY_MAX_S = 5, 300

    def shown():
        """The view on screen: the cockpit's at level 1, the orb's otherwise."""
        return cockpit_view if ui["level"] == 1 else orb_view

    def name_project(project):
        """Put the focused terminal's "<dir> : <launcher>" in front of the title.

        ActivityWatch records the focused window's title, and this window is where
        the terminals live, so the title is what lets per-project time be counted
        (batman-time reads "<dir> : <cmd> — <app>"). Empty puts the plain title back.
        """
        title = window_title(project)
        if win.get_title() != title:
            win.set_title(title)

    if not on_hyprland:
        placement.anchor()  # a position asked for before the map, so there is no jump
    win.connect("map-event", placement.anchor)  # a WM that ignored the initial position

    # Notifications sit beside the orb, never over it. Their own window rather
    # than a wider one: a transparent strip next to the orb would still swallow
    # every click meant for the desktop under it. The page posts them
    # (avatar/index.html's `showToast`) because only this side knows where the
    # orb is on screen.
    # Under XWayland (KDE) GTK lengths are device pixels and CSS `px` is not
    # dpi-scaled, so the cards draw at 1/scale of the desktop: grow them by
    # Xft.dpi/96. Hyprland is native Wayland, where GTK scales for us. Read
    # again at every card, never once at start: the dpi is not yet set when the
    # window starts at login, and a scale change later has to reach the cards.
    style_css = Gtk.CssProvider()
    Gtk.StyleContext.add_provider_for_screen(
        screen, style_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    def rescale():
        k = css_scale()
        if k == cards["k"]:
            return
        cards.update(k=k, width=round(TOAST_WIDTH * k), gap=round(TOAST_GAP * k))
        style_css.load_from_data(
            re.sub(rb"(\d+)px", lambda m: b"%dpx" % round(int(m[1]) * k), TOAST_CSS))
        stack.set_size_request(cards["width"], -1)

    # One window holding a stack of cards, newest at the top: a notification
    # and a question waiting on him are the same surface, so a question can
    # never be hidden behind a toast that landed on the same spot, and two
    # notifications arriving together pile up instead of replacing each other.
    # TOPLEVEL, not an override-redirect POPUP: a question's message box has to
    # be typed into, and the keyboard is never given to an override-redirect
    # window.
    notif_win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL, title=TOAST_TITLE)
    notif_win.set_decorated(False)
    notif_win.set_keep_above(True)
    notif_win.set_skip_taskbar_hint(True)
    notif_win.set_skip_pager_hint(True)
    notif_win.set_type_hint(Gdk.WindowTypeHint.UTILITY)
    # It appears while he is working in another window: taking the keyboard
    # would put his next sentence into it. A click gives it focus, which is
    # what typing an answer already costs.
    notif_win.set_focus_on_map(False)
    notif_win.set_app_paintable(True)  # transparent round the cards' corners
    if visual is not None:
        notif_win.set_visual(visual)
    stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    notif_win.add(stack)
    stack.show()
    rescale()

    def restack():
        """Re-place the window around what the stack now holds, or hide it."""
        if not stack.get_children():
            notif_win.hide()
            return False
        if on_hyprland:
            notif_win.show()  # a Wayland window is placed once it has mapped
            placement.place_beside_hyprland(notif_win)
            return False
        placement.place_beside(notif_win)
        notif_win.show()
        return False

    def new_card(*classes):
        rescale()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for name in ("hai-toast", *classes):
            card.get_style_context().add_class(name)
        card.set_size_request(cards["width"], -1)
        return card

    def add_line(card, name, lines):
        label = Gtk.Label(xalign=0)
        label.get_style_context().add_class(name)
        label.set_line_wrap(lines > 1)
        label.set_lines(lines)
        label.set_ellipsize(3)  # Pango.EllipsizeMode.END, without importing Pango
        card.pack_start(label, False, False, 0)
        return label

    toast_text = {}  # card -> (app, summary, body), to spot the same notice again

    def drop_card(card):
        toast_text.pop(card, None)
        if card.get_parent() is None:
            return False  # already gone (a timer after a click): nothing to restack
        stack.remove(card)
        card.destroy()
        restack()
        return False

    def clear_toasts():
        """Every card that leaves on its own; a question stays until answered."""
        for card in stack.get_children():
            if card is not ask["card"]:
                drop_card(card)
        return False

    def open_notice(notice, card):
        if "key" in notice:
            orb_view.run_javascript(
                f"window.openNotice && window.openNotice({json.dumps(notice)})", None, None, None)
        drop_card(card)
        if notice.get("cinny"):
            open_messages(notice["cinny"])
        if notice.get("notification") is not None:
            # Cinny's own click handler takes it to the message.
            notice["notification"].clicked()
        elif not focus_source(notice.get("pids")) and not notice.get("id"):
            # Nothing on screen sent it (HAI OS's own notices, a job's) and no
            # app takes the click: the cockpit is where it can be read.
            show(1)
        return False

    def focus_source(pids):
        """Focus the window of the process a notice came from (Hyprland).
        False when none owns one, or the nearest is this window itself."""
        if not (on_hyprland and isinstance(pids, list)) or os.getpid() in pids:
            return False
        try:
            return hypr.focus_nearest(pids)
        except hypr.HyprError as exc:
            print(f"hai-window: focusing the sender failed: {exc}", file=sys.stderr)
            return False

    def show_toast(said):
        # A minimised window asked for quiet: the notice stays in the cockpit's Activity.
        # `anywhere`: one with no Activity row (the other Matrix account's) shows over
        # the cockpit too.
        if minimised["on"] or (ui["level"] != 0 and not said.get("anywhere")):
            return
        if win.get_window() is None:
            return
        # The same notice sent again is one card, the newest (as the Activity
        # row and the orb's line): the older one goes once this one is in the stack.
        same = tuple(str(said.get(name) or "") for name in ("app", "summary", "body"))
        olds = [c for c, t in toast_text.items() if t == same]
        card = new_card()
        if said.get("theme") == "light-blue":
            card.get_style_context().add_class("light")
        empty = []
        for name, lines in (("app", 1), ("summary", 1), ("body", 2)):
            text = str(said.get(name) or "")
            label = add_line(card, name, lines)
            label.set_text(text.upper() if name == "app" else text)
            if not text:
                empty.append(label)
        # `show_all` first, then hide what has no text: it shows every child,
        # so a line hidden before it would come back with the card.
        card.show_all()
        for label in empty:
            label.set_visible(False)
        terminal = said.get("terminal")
        notice = said.get("open")
        # A Box has no window to take a click, so every card is wrapped, in an
        # input-only one that paints nothing round the card's corners. A right
        # click puts any card away; a left click opens what it came from.
        wrapped = Gtk.EventBox()
        wrapped.set_visible_window(False)
        wrapped.add(card)

        # On idle: opening the cockpit clears the stack, and this card must
        # not be destroyed inside its own signal handler.
        def on_card_click(w, event, name=terminal, n=notice):
            if event.button == 3:
                GLib.idle_add(drop_card, w)
                return True
            if event.button != 1:
                return False
            if name or n:
                placement.uncover()
            if name:
                # Sent from inside a cockpit terminal: the card leads back to it.
                GLib.idle_add(open_terminal, name)
            elif n:
                # Anything else: the page marks it seen and, when its app took
                # a default action, hands the click to that app (link.js); the
                # sender's window comes forward, or the cockpit opens.
                GLib.idle_add(open_notice, n, w)
            return True

        wrapped.connect("button-release-event", on_card_click)
        if terminal or notice:
            wrapped.set_tooltip_text("Open this terminal" if terminal else "Open it")
            wrapped.connect("realize", lambda w: w.get_window().set_cursor(
                Gdk.Cursor.new_from_name(w.get_display(), "pointer")))
        wrapped.show()
        card = wrapped
        toast_text[card] = same
        stack.pack_start(card, False, False, 0)
        # Newest on top, but never above a question: that one is what he has to
        # answer, and a toast pushing it down the pile is how it gets missed.
        stack.reorder_child(card, 1 if ask["card"] is not None else 0)
        # Dropped only now, so the stack never empties and the popup is not hidden
        # and shown again in one breath (which left it unmapped under the pointer).
        for old in olds:
            drop_card(old)
        # A stack taller than the screen is nobody's notification centre: the
        # oldest thing that leaves on its own goes when the pile gets there.
        while len(stack.get_children()) > TOAST_STACK_MAX:
            oldest = [c for c in stack.get_children() if c is not ask["card"]][-1]
            drop_card(oldest)
        GLib.timeout_add(TOAST_MS, drop_card, card)
        restack()

    # A question waiting on him is a card in the same stack, with the answer on
    # it: the one surface that reaches him while he is working in another
    # window, with nothing to open first. A toast says a thing once and goes;
    # this one stays until the question is answered anywhere.
    ask = {"card": None, "widgets": (), "id": None, "lines": ()}

    def answer_ask(decision, message=""):
        """Hand the answer to the page, which owns the socket and the queue.

        Nothing is decided here and the card holds no credentials: this window
        only draws the question and takes the click. The controls go dead until
        the page says what happened — resolved takes the card down, and a
        failure re-raises the same question with them live again.
        """
        for widget in ask["widgets"]:
            widget.set_sensitive(False)
        orb_view.run_javascript(
            f"window.answerAsk && window.answerAsk({json.dumps(decision)}, {json.dumps(message)})",
            None, None, None,
        )

    def hide_ask():
        if ask["card"] is not None:
            card, ask["card"], ask["widgets"] = ask["card"], None, ()
            notif_win.set_title(TOAST_TITLE)
            drop_card(card)
        return False

    def show_ask(asked):
        """`{ask: {...}}` from the page: the question it is showing, or None."""
        if not asked or ui["level"] != 0 or win.get_window() is None:
            hide_ask()
            return
        # An agent is blocked on this answer: a hidden window must not hide it.
        summon()
        if ask["card"] is not None and asked.get("id") is not None and asked["id"] == ask["id"]:
            # The page reposts the question it is already showing (the queue count moved,
            # or an answer failed): redraw its lines, keep what was typed and the focus.
            what, detail, more = ask["lines"]
            what.set_text(str(asked.get("what") or "a tool call"))
            detail.set_text(str(asked.get("detail") or ""))
            detail.set_visible(bool(asked.get("detail")))
            waiting = int(asked.get("more") or 0)
            more.set_text(f"{waiting} more waiting" if waiting > 0 else "")
            more.set_visible(waiting > 0)
            for widget in ask["widgets"]:
                widget.set_sensitive(True)  # a failed answer re-raises it with the controls live
            restack()  # a line may have appeared or gone
            return
        hide_ask()  # the previous question, answered or superseded
        card = new_card("hai-ask")
        what = add_line(card, "what", 1)
        what.set_text(str(asked.get("what") or "a tool call"))
        detail = add_line(card, "detail", 2)
        detail.set_text(str(asked.get("detail") or ""))
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
        for decision, label in (("approve", "Approve"), ("deny", "Deny")):
            button = Gtk.Button(label=label)
            button.get_style_context().add_class(decision)
            button.connect("clicked", lambda _b, d=decision: answer_ask(d))
            buttons.pack_start(button, True, True, 0)
        card.pack_start(buttons, False, False, 0)
        message = Gtk.Entry()
        message.set_placeholder_text("…or say what to do instead")
        message.connect("activate", lambda entry: entry.get_text().strip()
                        and answer_ask("deny", entry.get_text().strip()))
        card.pack_start(message, False, False, 0)
        more = add_line(card, "more", 1)
        waiting = int(asked.get("more") or 0)
        more.set_text(f"{waiting} more waiting" if waiting > 0 else "")
        card.show_all()  # every control, then the lines with nothing in them
        detail.set_visible(bool(asked.get("detail")))
        more.set_visible(waiting > 0)
        stack.pack_start(card, False, False, 0)
        stack.reorder_child(card, 0)  # the one thing here that is waiting on him
        ask["card"], ask["widgets"] = card, (*buttons.get_children(), message)
        ask["id"], ask["lines"] = asked.get("id"), (what, detail, more)
        notif_win.set_title(ASK_TITLE)
        restack()

    def on_notif_key(_widget, event):
        # Escape puts the stack away without answering: a question is still
        # waiting in the cockpit's queue, which is where it lives.
        if Gdk.keyval_name(event.keyval) == "Escape":
            hide_ask()
            clear_toasts()
            return True
        return False

    notif_win.connect("key-press-event", on_notif_key)

    # Phase 5: the owner drags the cockpit's own resize grip and the new size
    # outlives this run. `configure-event` carries it directly — never
    # `win.get_size()`, which answers with the size the window just *left*
    # until the resize has been through the compositor, the same gotcha
    # `anchor()` above is built around.

    win.connect("configure-event", placement.on_configure)

    # Click transitions the small chromeless avatar into the full cockpit
    # dashboard: grow the window first, then show the cockpit's view (loading it
    # on the first open), rather than laying the cockpit out at the idle size —
    # it is a multi-panel layout that a 320x320 avatar window cannot show.
    cockpit_url = args.cockpit_url or derive_cockpit_url(args.url)
    # Two states, and only the second loads another page: the closed window —
    # an orb over its dock, which is where a notification lands and where a
    # sentence is typed or spoken — and the cockpit. There is no step in
    # between: growing to chat would be growing to what is already on screen.
    LEVELS = 2

    # A page swap and a resize land together, and WebKit keeps painting the
    # document it already has while the window changes size under it: growing
    # left the orb stranded against the left edge of a cockpit-wide window for
    # a beat, and shrinking drew the cockpit into the orb's window. Neither is
    # a better thing to show than nothing — the window is transparent, so a
    # hidden view is simply not there — so the view goes away for the swap and
    # comes back when the new page has loaded (the cockpit: placed its panels
    # — see `on_load`).

    # Both pages are loaded once and stay loaded: same document, same socket,
    # same conversation — growing must not drop the reply you were reading, and
    # closing must not drop the cockpit's terminals and Messages.

    def cockpit_stale():
        return cockpit["state"] != "ready" or head_moved(checkout_head(), loaded_at["cockpit"])

    def load_cockpit(terminal, messages):
        url = cockpit_url
        asked = {k: v for k, v in (("terminal", terminal), ("messages", messages)) if v}
        if asked:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(asked)}"
        cockpit["state"] = "loading"
        loaded_at["cockpit"] = checkout_head()
        cockpit_view.load_uri(url)

    def show(level, terminal=None, messages=None):
        """Switch to `level`. The cockpit is loaded by its first open only
        (with `?terminal=` when `terminal` names a tab to select, `?messages=`
        when `messages` is a Cinny route to open); later opens show the
        document that is already there."""
        level = max(0, min(LEVELS - 1, level))
        if level == 1 and not cockpit_url:
            return
        if level == ui["level"]:
            # Already open, but a tab or a Messages route was asked for of a cockpit that
            # is not loaded (or is stale): load it with the ask, or the click does nothing.
            if level == 1 and (terminal or messages) and cockpit_stale():
                load_cockpit(terminal, messages)
            return
        placement.set_full(False)
        ui["level"] = level
        # The stack belongs beside the orb, and the orb is changing size. The
        # question goes with it: the cockpit has its own approval bars, and the
        # orb page that posts this one is hidden (its messages are dropped).
        hide_ask()
        clear_toasts()
        # A claim belongs to the page on screen: the view that just left cannot
        # report the blur it gets from being hidden (its messages are dropped).
        keyboard["claimed"] = False
        if level == 1:
            # The cockpit never reports an orb, and a stale one from the avatar
            # page would turn the dashboard's top strip into a drag handle.
            ui["orb"] = None
            fresh = cockpit_stale()
            placement.resize_to(args.dashboard_size, SWAP_BLANK_MS if fresh else REVEAL_MS)
            holder.set_visible_child(cockpit_view)
            if fresh:
                load_cockpit(terminal, messages)
            else:
                # The page may still hold a dialog or a focused terminal.
                cockpit_view.run_javascript(
                    "window.haiKeyboard && window.haiKeyboard.refresh()", None, None, None)
                if args.screenshot:
                    GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)
        else:
            name_project("")  # the orb shows no terminal
            ui["orb"] = wstate.orb_edge()
            stale = head_moved(checkout_head(), loaded_at["orb"])
            placement.resize_to(args.size, SWAP_BLANK_MS if stale else REVEAL_MS)
            holder.set_visible_child(orb_view)
            # The cockpit stays loaded, so its load never takes Messages away:
            # the view over it goes now and returns when chat.js posts a rect.
            cinny_hide()
            # Nothing in the hidden cockpit keeps the keyboard: a terminal left
            # focused would claim Escape again on return, and Escape closes.
            cockpit_view.run_javascript(
                "document.activeElement && document.activeElement.blur()", None, None, None)
            # What the orb page told the window while it was hidden was dropped:
            # it says it again (the dock's height, its button, a waiting question).
            if stale:
                loaded_at["orb"] = checkout_head()
                orb_view.load_uri(args.url)
            else:
                orb_view.run_javascript(
                    "window.haiShown && window.haiShown()", None, None, None)
            if args.screenshot and not stale:
                GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)

    def open_terminal(name):
        """Open the cockpit on the terminal a notification came from.

        The name is the tmux session the surface traced the sender to
        (`dbus_daemon.session_of`). A cockpit not loaded yet is loaded with
        `?terminal=`, which `cockpit/terminal.js` reads; a loaded one is told
        through the page's own `window.openTerminal`, which switches to the
        mode carrying the terminal panel and selects the tab.
        """
        if not (isinstance(name, str) and name.startswith("hai-") and cockpit_url):
            return
        if cockpit_stale():
            show(1, terminal=name)
            return
        show(1)
        cockpit_view.run_javascript(
            f"window.openTerminal && window.openTerminal({json.dumps(name)})", None, None, None)

    def open_messages(path):
        """Open the cockpit's Messages on a message, as `open_terminal` does a tab.

        `path` is a Messages notice's Cinny route (`matrix_notify.route`), or "other:"
        for the owner's other account; the page's `window.openMessages` opens the
        dialog and hands it to `on_cinny`."""
        if not (isinstance(path, str) and (path.startswith("/") or path == "other:")
                and cockpit_url):
            return
        if cockpit_stale():
            show(1, messages=path)
            return
        show(1)
        cockpit_view.run_javascript(
            f"window.openMessages && window.openMessages({json.dumps(path)})", None, None, None)

    def tell_pages():
        """Say the options to both pages: the orb draws its mini look, the cockpit's
        window controls show what is on. Both are loaded whether or not one is on screen."""
        state = json.dumps({**options, "summon": args.summon_key if on_hyprland else "",
                            "minutes": args.minimise_minutes})
        orb_view.run_javascript(
            f"window.haiMini && window.haiMini({json.dumps(wstate.small())})", None, None, None)
        cockpit_view.run_javascript(
            f"window.haiWindowOptions && window.haiWindowOptions({state})", None, None, None)

    def set_quiet(on):
        was = wstate.small()
        quiet["on"] = on is True
        placement.fit_orb(was)

    def set_options(new):
        was = wstate.small()
        for name in OPTION_NAMES:
            if name in new:
                options[name] = new[name] is True
        try:
            write_window_options(options)
        except OSError as exc:
            print(f"hai-window: could not save the window options: {exc}", file=sys.stderr)
        placement.fit_orb(was)

    def summon():
        if not minimised["on"]:
            return
        minimised["on"] = False
        tray_icon.hide()
        if minimised["timer"] is not None:
            GLib.source_remove(minimised["timer"])
            minimised["timer"] = None
        cover["hidden"] = False  # summoned wins over a fullscreen's hide
        win.show()  # its map-event places it again

    def minimise():
        """Hide the whole window until `summon`: the key, a SIGUSR1, a question an
        agent is blocked on, or `args.minimise_minutes` — never only a click on the
        window, which is gone. It comes back as the orb, not the cockpit."""
        if minimised["on"] or ask["card"] is not None:  # a waiting question stays on screen
            return
        show(0)
        clear_toasts()
        minimised["on"] = True
        win.hide()
        tray_icon.show()
        if args.minimise_minutes > 0:
            def back():
                minimised["timer"] = None
                summon()
            minimised["timer"] = GLib.timeout_add(
                round(args.minimise_minutes * 60000), guarded(back, False))

    def on_window_message(asked):
        if not isinstance(asked, dict):
            return
        if isinstance(asked.get("options"), dict):
            set_options(asked["options"])
        if asked.get("minimise") is True:
            minimise()
        # The cockpit's module script can run after the load's FINISHED, whose
        # tell_pages then found no handler: the page asks again once it has one.
        if asked.get("state") is True:
            tell_pages()

    # `hai-window-toggle` sends this, from the compositor's key or a terminal: the
    # same on every desktop, since it needs neither a compositor nor xdotool.
    GLib.unix_signal_add(
        GLib.PRIORITY_HIGH, signal.SIGUSR1,
        guarded(lambda: summon() if minimised["on"] else minimise(), True))

    def show_dashboard():
        show(1)

    def show_avatar():
        show(0)

    # Left click on the orb opens the dashboard; right click closes it again.
    # It cannot be the same button in both directions: past the orb every left
    # click belongs to the page — the compose box, the microphone, the cockpit's
    # own controls — and a left-click toggle would collapse the window out from
    # under whatever the owner was actually clicking.
    #
    # The orb is also the drag handle, which is why growing moved to the button
    # coming *up*: a press that turns into a drag must not also grow the window.
    #
    # What else drags is the page's own answer, not a guess from here. This
    # window is undecorated at every size, so each page has to say which of its
    # pixels are its title bar — the cockpit's header, the dock's status line —
    # and which belong to a control that a drag would ruin (a text box being
    # selected in, a button being pressed). `{"drag": true}` on mousedown is
    # that answer, and it only arms the gesture: the slop below still decides
    # whether the press was a move or a click.
    DRAG_SLOP = 6  # px of travel before a press is a move, not a click

    def on_orb(event):
        if any(x <= event.x < x + w and y <= event.y < y + h for x, y, w, h in ui["hole"]):
            return False
        return ui["orb"] is not None and event.y <= ui["orb"]

    def on_press(_widget, event):
        if event.button == 1:
            # The orb is a handle without being told; anything else has to ask.
            # `resize` always starts False here too: it is armed only by the
            # grip's own message (below), never by where the press landed.
            press.update(x=event.x_root, y=event.y_root, armed=True,
                         drag=on_orb(event), resize=False)
        elif event.button == 3:
            # On the closed orb a right click switches the small and the normal orb;
            # anywhere in the cockpit it closes back to the orb.
            if ui["level"] == 0 and on_orb(event):
                set_options({"mini": not options["mini"]})
            else:
                show_avatar()
            # Swallowed, not passed on: an open terminal's app has mouse
            # reporting on (Claude Code sets SGR any-event), so a right click
            # that reaches the page is forwarded into the pane as a button-2
            # press — which the agent reads as "paste", and the owner's
            # clipboard lands in its prompt box. Nothing else here wants a
            # right click.
            return True
        return False

    def on_motion(_widget, event):
        if not (press["armed"] and (press["drag"] or press["resize"])):
            return False
        if abs(event.x_root - press["x"]) + abs(event.y_root - press["y"]) < DRAG_SLOP:
            return False
        # Hand the gesture to the window manager: it owns the pointer grab,
        # the snapping and the multi-monitor edges, and on Wayland it is the
        # only thing that may move or resize a window at all.
        press["armed"] = False
        if press["resize"]:
            press["resize"] = False
            # SOUTH_WEST: the grip sits at the bottom-left, and the corner
            # this window is anchored from — the top-right — must not move
            # under a resize the way it would if the WM picked any other edge.
            win.begin_resize_drag(
                Gdk.WindowEdge.SOUTH_WEST, 1, int(event.x_root), int(event.y_root), event.time
            )
        else:
            ui["dragged"] = True
            win.begin_move_drag(1, int(event.x_root), int(event.y_root), event.time)
        return True

    def on_release(_widget, event):
        if event.button == 3:
            return True  # its press was swallowed; the release goes with it
        if event.button == 1 and press["armed"]:
            press["armed"] = False
            if ui["level"] == 0 and on_orb(event):
                show_dashboard()
        return False

    # Messages is Cinny in a view of its own, stacked over the cockpit view. WebKitGTK
    # keeps a cross-origin frame's localStorage and IndexedDB in memory only, so Cinny
    # inside the cockpit's frame signed in as a new Matrix device on every restart
    # (docs/MESSAGING.md B13, DECISIONS.md D.81). As a top-level view in the same
    # persistent web context its storage is saved. The cockpit's `cockpit/chat.js`
    # posts {"cinny": {"base", "rect": [x, y, w, h] | null, "hash", "token", "off"}}:
    # the dialog's content box in device pixels (null: hidden), a room to open, and
    # the sign-in answer. The view is made hidden when the window starts (on the
    # cockpit URL's `cinny` base, as chat.js reads it), then only shown and hidden, so
    # Cinny's first catch-up runs before Messages is opened and it keeps syncing with
    # the dialog closed or the window an orb. The owner's other Matrix account (B11) is
    # a second view on its own origin, so both stay signed in and switching is instant;
    # it is made at start too once setup says there is one (`--other-file`), so it
    # syncs and notifies from the start. It has no `haiCinny` handler and is never
    # handed a token; its notices are Cinny's own web notifications, shown as cards.
    def cinny_path(v=None):
        return urllib.parse.urlsplit((v or cinny["view"]).get_uri() or "").path

    def cinny_js(source, v=None):
        (v or cinny["view"]).run_javascript(source, None, None, None)

    def cinny_hide():
        v = cinny["view"]
        if v is not None and v.get_visible():
            v.hide()
            shown().grab_focus()

    def cinny_apply_hash():
        if cinny["ready"] and cinny["hash"]:
            cinny_js(f"location.hash = {json.dumps(cinny['hash'])}")
            cinny["hash"] = None

    def cinny_answer(token=None, off=None):
        """Hand the sign-in answer to the HAI view's start page, and only while it is the
        page. Never to any other view: the token signs in the owner's HAI account."""
        hai = cinny["hai"]
        if hai is None or cinny_path(hai) != "/hai-start.html":
            return
        if isinstance(token, str):
            cinny_js(f"window.haiCinnyToken && window.haiCinnyToken({json.dumps(token)})", hai)
        else:
            # Asked before the cockpit could sign it in (it loads at window start): the
            # start page asks again when Messages is next shown.
            cinny["stale"] = True
            cinny_js(f"window.haiCinnyOff && window.haiCinnyOff({json.dumps(str(off))})", hai)

    def on_cinny_message(_manager, message):
        """The start page asks to be signed in; the cockpit page holds the means to."""
        try:
            asked = json.loads(message.get_js_value().to_json(0))
        except (ValueError, AttributeError):
            return
        hai = cinny["hai"]
        if not (isinstance(asked, dict) and asked.get("login") is True
                and hai is not None and cinny_path(hai) == "/hai-start.html"):
            return
        if ui["level"] != 1:
            return cinny_answer(off="Open the cockpit to sign Messages in.")
        cockpit_view.run_javascript(
            "window.haiChat ? window.haiChat.signIn() : window.webkit.messageHandlers.hai"
            ".postMessage({cinny: {off: 'The cockpit has not loaded yet; reopen Messages.'}})",
            None, None, None)

    def served(v):
        """Whether the view holds a page the server sent. A failed load is followed by
        a second, clean-looking load of WebKit's own error page, which has no response."""
        resource = v.get_main_resource()
        response = resource.get_response() if resource is not None else None
        return response is not None and 0 < response.get_status_code() < 400

    def on_cinny_load(v, event):
        if event == WebKit2.LoadEvent.FINISHED and served(v):
            if cinny["retry"].pop(v, None) is not None:
                print(f"hai-window: the Messages view loaded {v.get_uri()}", flush=True)
        if v is not cinny["view"]:
            return
        if event == WebKit2.LoadEvent.STARTED:
            cinny["ready"] = False
        elif event == WebKit2.LoadEvent.FINISHED:
            cinny["ready"] = served(v) and urllib.parse.urlsplit(v.get_uri() or "").path == "/"
            cinny_apply_hash()

    def on_cinny_failed(v, _event, uri, error):
        """Cinny not answering yet leaves WebKit's "connection refused" page in the view
        for good: nothing reloads it until the window restarts (seen 2026-10-14, when
        Messages was installed after the window had started). Load it again, backing
        off, and at once when Messages is next opened (`on_cinny`)."""
        if error.matches(WebKit2.NetworkError.quark(), WebKit2.NetworkError.CANCELLED):
            return False  # a newer load replaced it: not a failure
        delay = cinny["retry"].get(v)
        if delay is None:
            print(f"hai-window: the Messages view could not load {uri} ({error.message});"
                  " trying again until it answers", flush=True)
        delay = min(CINNY_RETRY_MAX_S, (delay or CINNY_RETRY_S / 2) * 2)
        cinny["retry"][v] = delay

        def again():
            if cinny["retry"].get(v) == delay and not v.is_loading():
                v.load_uri(uri)
            return False
        GLib.timeout_add_seconds(int(delay), again)
        return False

    def on_cinny_gone(v, reason, base):
        # A dead web process leaves the view its bare background, a black panel that
        # never recovers on its own: say why in the journal, then load Cinny again.
        print(f"hai-window: the Messages view's web process ended ({reason.value_nick}); "
              "reloading it", flush=True)
        if v is cinny["view"]:
            cinny["ready"] = False
        v.load_uri(f"{base}/hai-start.html" if v is cinny["hai"] else f"{base}/")

    def make_cinny(base, hai):
        manager = WebKit2.UserContentManager()
        if hai:  # only this view may ask to be signed in
            manager.register_script_message_handler("haiCinny")
            manager.connect("script-message-received::haiCinny", on_cinny_message)
        # The same web context as the cockpit's: one persistent store on disk.
        v = WebKit2.WebView(web_context=context, user_content_manager=manager)
        if not hai:
            v.connect("permission-request", on_cinny_permission)
            v.connect("show-notification", on_cinny_notification)
        v.set_is_muted(args.mute)
        # Not Cinny's console: matrix-js-sdk logs every sync request at debug, ~3k journal
        # lines an hour (measured 2026-10-21). Its load failures and crashes still print below.
        v.get_settings().set_property("enable-write-console-messages-to-stdout", False)
        v.connect("web-process-terminated", on_cinny_gone, base)
        v.set_background_color(Gdk.RGBA(0.1, 0.1, 0.1, 1))
        v.set_zoom_level(cockpit_view.get_zoom_level())
        v.connect("decide-policy", on_policy)
        v.connect("context-menu", lambda *_: True)
        v.connect("load-changed", on_cinny_load)
        v.connect("load-failed", on_cinny_failed)
        v.set_no_show_all(True)
        overlay.add_overlay(v)
        cinny["views"][base] = v
        if hai:
            cinny["hai"] = cinny["view"] = v
        v.load_uri(f"{base}/hai-start.html" if hai else f"{base}/")
        return v

    def on_cinny_permission(_view, request):
        """The other account's Cinny may notify; it gets nothing else."""
        if isinstance(request, WebKit2.NotificationPermissionRequest):
            request.allow()
        else:
            request.deny()
        return True

    def on_cinny_notification(v, notification):
        """A web notification from the other account's Cinny is a card, unless that
        view is the one on screen."""
        if v.get_visible() and ui["level"] == 1:
            return True
        show_toast({"app": "Messages", "summary": notification.get_title(),
                    "body": notification.get_body(), "anywhere": True,
                    "open": {"cinny": "other:", "notification": notification}})
        return True

    def cinny_place(*_):
        """Pin the shown view to the rect on all four sides. Aligned to the start with a
        size request, a view that had been laid out larger kept its natural size and
        spilled past the dialog (2026-10-14)."""
        v, rect = cinny["view"], cinny["rect"]
        if v is None or rect is None:
            return
        x, y, w, h = rect
        want = (x, y, max(0, overlay.get_allocated_width() - x - w),
                max(0, overlay.get_allocated_height() - y - h))
        if (v.get_margin_start(), v.get_margin_top(), v.get_margin_end(),
                v.get_margin_bottom()) != want:
            v.set_margin_start(want[0])
            v.set_margin_top(want[1])
            v.set_margin_end(want[2])
            v.set_margin_bottom(want[3])

    overlay.connect("size-allocate", cinny_place)

    def cinny_activate(v):
        """Make `v` the view Messages shows; the one it replaces goes."""
        old = cinny["view"]
        if v is old:
            return
        if old is not None and old.get_visible():
            old.hide()
        cinny["view"] = v
        cinny["ready"] = not v.is_loading() and cinny_path(v) == "/"

    def on_cinny(asked):
        if ui["level"] != 1:
            return
        if "rect" in asked:
            rect, base = asked["rect"], asked.get("base")
            if rect is None:
                cinny_hide()
            elif (isinstance(rect, list) and len(rect) == 4 and isinstance(base, str)
                  and all(isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0
                          for n in rect)):
                base = loopback_base(base)
                if base is None:
                    return
                # The HAI view is made at window start; any other base is the owner's
                # other account, made now if setup's answer did not, and never signed in by us.
                v = cinny["views"].get(base) or make_cinny(base, False)
                cinny_activate(v)
                cinny["rect"] = tuple(int(round(n / win.get_scale_factor())) for n in rect)
                cinny_place()
                if not v.get_visible():
                    if v in cinny["retry"] and not v.is_loading():
                        v.load_uri(f"{base}/hai-start.html" if v is cinny["hai"] else f"{base}/")
                    if cinny["stale"] and cinny_path() == "/hai-start.html":
                        cinny["stale"] = False
                        v.reload()
                    v.show()
                    v.grab_focus()
        if isinstance(asked.get("hash"), str) and asked["hash"].startswith("/"):
            cinny["hash"] = asked["hash"]
            cinny_apply_hash()
        if isinstance(asked.get("token"), str):
            cinny_answer(token=asked["token"])
        elif "off" in asked:
            cinny_answer(off=asked["off"])

    # The page asks for the cockpit; the window is what can grow to hold it.
    # `avatar/link.js` posts {"open": "cockpit"} on the dock's own button,
    # and {"hole": [[x, y, w, h], ...]} for its buttons drawn over the orb,
    # Phase 4's `cockpit/edit.js` posts {"resize": "corner"} on its resize
    # grip, `cockpit/terminal.js` posts {"keyboard": "claim"|"free"} as a
    # terminal takes and gives up focus, and `cockpit/layout.js` posts
    # {"placed": true} once its first page is laid out — a page-to-window seam
    # narrow enough to name in one line each.
    def on_page_message(_manager, message):
        try:
            asked = json.loads(message.get_js_value().to_json(0))
        except (ValueError, AttributeError):
            return
        if not isinstance(asked, dict):
            return
        if asked.get("open") == "cockpit":
            show_dashboard()
        elif asked.get("window") is not None:
            on_window_message(asked["window"])
        elif isinstance(asked.get("dnd"), bool):
            set_quiet(asked["dnd"])
        elif asked.get("drag") is True:
            press["drag"] = True
        elif asked.get("resize") == "corner":
            press["resize"] = True
        elif asked.get("keyboard") in ("claim", "free"):
            keyboard["claimed"] = asked["keyboard"] == "claim"
        # Both arrive in device pixels; GTK's are those divided by its own
        # whole-number scale (1 on X11, 2 on a scaled Wayland output).
        elif isinstance(asked.get("orb"), (int, float)):
            if wstate.small():
                return  # the page's dock is hidden, so its top is not where the orb ends
            ui["orb"] = asked["orb"] / win.get_scale_factor()
        elif "hole" in asked:
            holes = asked["hole"] if isinstance(asked["hole"], list) else []
            ui["hole"] = [
                [v / win.get_scale_factor() for v in hole] for hole in holes
                if isinstance(hole, list) and len(hole) == 4
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in hole)
            ]
        elif isinstance(asked.get("dock"), (int, float)):  # grow_dock drops it when mini
            placement.grow_dock(asked["dock"] / win.get_scale_factor())
        elif "ask" in asked:
            show_ask(asked["ask"] if isinstance(asked["ask"], dict) else None)
        elif isinstance(asked.get("toast"), dict):
            show_toast(asked["toast"])
        elif isinstance(asked.get("project"), str):
            name_project(asked["project"])
        elif isinstance(asked.get("terminal"), str):
            open_terminal(asked["terminal"])  # the page's own toast, clicked (Hyprland)
        elif isinstance(asked.get("messages"), str):
            open_messages(asked["messages"])  # the same, for a Messages notice
        elif isinstance(asked.get("cinny"), dict):
            on_cinny(asked["cinny"])
        elif asked.get("placed") is True:
            placement.unblank()  # the cockpit's panels are laid out: see `on_load`
        elif isinstance(asked.get("music"), dict) and music is not None:
            music.handle(asked["music"])

    # The music outlives the page that started it (`music.py`): a right click
    # or Escape loads the avatar page and would end an <audio> element with it.
    def to_page(state):
        # The ring's spectrum is drawn only by the cockpit; the orb has no use for it.
        if "bands" in state and ui["level"] == 0:
            return
        js = f"window.haiMusic && window.haiMusic({json.dumps(state)})"
        # Both pages stay loaded, so both hear it; the spectrum is the cockpit's alone.
        for page in ((cockpit_view,) if "bands" in state else (orb_view, cockpit_view)):
            page.run_javascript(js, None, None, None)

    music = None
    # A muted window (the checks) gets no player: `set_is_muted` reaches only the page.
    if not args.mute:
        try:
            import music as music_module
            music = music_module.Music(pathlib.Path(__file__).resolve().parent.parent / "cockpit",
                                       to_page)
        except (ImportError, ValueError) as exc:  # no GStreamer typelib: the page plays it itself
            print(f"hai-window: no music player: {exc}", file=sys.stderr)

    def wire(view):
        content = view.get_user_content_manager()
        content.register_script_message_handler("hai")
        # Only the page on screen speaks for the window: the hidden one is still
        # running (its sockets, its timers) and must not move the window.
        content.connect(
            "script-message-received::hai",
            lambda manager, message: (
                view is shown() and on_own_page(view) and on_page_message(manager, message)))

        view.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
        )
        view.connect("button-press-event", on_press)
        view.connect("motion-notify-event", on_motion)
        view.connect("button-release-event", on_release)
        # No WebKit context menu: a right click is the shrink gesture here, and a
        # chromeless HUD has no use for "Reload"/"Inspect Element" anyway.
        view.connect("context-menu", lambda *_: True)
        view.connect("load-changed", on_load)

    # Escape shrinks too, and is the gesture that matters: the window has no
    # chrome, so there is nothing on screen to tell anyone which mouse button
    # closes it, and Escape is what a person presses when a panel has taken
    # over the screen. It is not consumed — the cockpit still sees the key, so
    # an open palette closes on the same press.
    # Escape only, deliberately: there is no keyboard way *in*. The window
    # takes focus when it maps, so a key that grows it would turn a stray
    # keystroke after launch into a screen-filling dashboard. Growing stays a
    # click, which nobody does by accident.
    # WebKitGTK hands a key the page did not use *back* to the toplevel, so one
    # Escape arrives here twice carrying the same timestamp — which shrank two
    # levels at once and took the cockpit straight past the dock to the orb.
    # The timestamp is the whole guard: no two real presses share one.
    handled = {"escape": 0}

    def on_key(_widget, event):
        # F11 toggles the cockpit fullscreen, focused terminal or not, and is
        # consumed so the page never sees it and WebKit never hands it back.
        if event.keyval == Gdk.KEY_F11 and ui["level"] == 1:
            placement.set_full(not ui["full"])
            return True
        # A page that has claimed the keyboard gets Escape untouched. This
        # handler is on the toplevel and runs *before* GTK's default handler
        # propagates the key to the focused child, so the page cannot decline
        # it after the fact: preventDefault() in the document is downstream of
        # this decision and never reaches it. The claim is the only way a
        # terminal — where Escape leaves an editor's insert mode or cancels a
        # prompt — can keep a keystroke the window would otherwise spend.
        # Messages' Cinny view holds the focus while it is up, so Escape goes to
        # Cinny and never reaches the cockpit's dialog, which keeps its claim:
        # the window could not be closed from the keyboard. Cinny gets first
        # use (its own menus); handed back unused, Escape closes Messages.
        v = cinny["view"]
        if event.keyval == Gdk.KEY_Escape and v is not None and v.get_visible() and v.has_focus():
            if event.time == handled["escape"]:
                cockpit_view.run_javascript(
                    "document.getElementById('chat')?.close()", None, None, None)
            handled["escape"] = event.time
            return False
        if keyboard["claimed"]:
            return False
        if event.keyval == Gdk.KEY_Escape and event.time != handled["escape"]:
            handled["escape"] = event.time
            show_avatar()
        return False

    win.connect("key-press-event", on_key)

    # A close collapses to the orb; it must never end the process. GTK3 destroys
    # the window on the default `delete-event`, the `destroy` handler above then
    # quits the main loop, and the unit's `Restart=on-failure` does not bring an
    # exit 0 back — which is how the window went away on 2026-09-11 and stayed
    # away. Collapsing rather than hiding is what keeps the orb on screen, which
    # is the only handle this window has: it is skip-taskbar and skip-pager by
    # design, and the avatar and the cockpit are one window, so anything that
    # takes the window off screen takes the avatar with it.
    win.connect("delete-event", lambda _w, _e: (show_avatar(), True)[1])

    #: One file per state, because the states look different and a check that
    #: overwrote one with the next could only ever grade the last of them.
    SHOT_SUFFIX = {1: "-dashboard"}

    def screenshot_path():
        if not args.screenshot:
            return None
        suffix = SHOT_SUFFIX.get(ui["level"])
        if suffix is None:
            return args.screenshot
        stem, dot, ext = args.screenshot.rpartition(".")
        return f"{stem}{suffix}.{ext}" if dot else args.screenshot + suffix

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

    def on_load(view, event):
        # A new cockpit document has no Messages dialog open: the view over it goes.
        if view is cockpit_view and event == WebKit2.LoadEvent.STARTED:
            cinny_hide()
        # Only a finished load earns a screenshot, so a missing file is a failed
        # page and not a slow one.
        if event != WebKit2.LoadEvent.FINISHED:
            return
        if view is cockpit_view:
            cockpit["state"] = "ready"
        tell_pages()
        # The cockpit finishes loading as an empty grid and places its panels
        # only once its layout is in (up to 0.8s later, measured); `layout.js`
        # posts {"placed": true} then, and that is what ends its blank. The
        # avatar never posts it, so its blank ends here as before.
        if view is orb_view and ui["level"] == 0:
            placement.unblank()  # the new page is on screen; the swap's blank is over
        if args.screenshot and view is shown():
            GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)

    def on_load_failed(_view, *_):
        # A dead server's error page is not a cockpit to keep: the next open loads again.
        cockpit["state"] = None
        return False

    placement.holder = holder
    placement.cockpit_view = cockpit_view
    placement.css_scale = css_scale
    placement.shown = shown
    placement.tell_pages = tell_pages
    placement.set_rules = set_rules
    placement.bind_voice = bind_voice
    placement.bind_summon = bind_summon
    placement.stack = stack
    placement.restack = restack
    if on_hyprland:
        threading.Thread(target=placement.watch_fullscreen, daemon=True).start()

    cockpit_view.connect("load-failed", on_load_failed)
    wire(orb_view)
    wire(cockpit_view)

    if args.exit_after > 0:
        GLib.timeout_add(int(args.exit_after * 1000), lambda: (Gtk.main_quit(), False)[1])

    loaded_at["orb"] = checkout_head()
    orb_view.load_uri(args.url)
    win.show_all()
    # Messages starts syncing now, not on its first open: a first catch-up over
    # hundreds of bridged rooms took long enough to be noticed (MESSAGING.md B13).
    if hai_base:
        make_cinny(hai_base, True)
    if other_base and other_base != hai_base and has_other_account(args.other_file):
        make_cinny(other_base, False)
    feed_watchdog(GLib)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Messages: Cinny in views of its own, stacked over the cockpit view.

One class, `Messages`, built by `window.main()` with the window, the shared
`WindowState`, the WebKit context and the overlay the views sit in. It owns the
views' loading, retrying and placement; what it needs from parts built after it is a
hook attribute `main()` assigns before the first view is made.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import urllib.parse

from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2
from pronis_env import env as read_env
from shared import loopback_base

# The gateway's do-not-disturb switch (`src/surface/dnd.py` writes it). The window
# reads the file itself: the cockpit page that shows the switch is not loaded while the
# window is an orb, and Cinny must stay silent then too.
DND_FILE = os.path.expanduser(read_env("PRONIS_DND_FILE") or "~/.local/state/pronis/dnd.json")

# A Messages view whose page could not load is retried after this many seconds,
# doubling up to the cap: the window can start before hai-cinny does (a boot, an
# install), and a box with Messages off has no Cinny at all, so it stays quiet.
CINNY_RETRY_S, CINNY_RETRY_MAX_S = 5, 300

FILE_MANAGER = "org.freedesktop.FileManager1"


def free_download_uri(suggested):
    """The downloads folder's URI for `suggested`, numbered like a browser's `name (1).pdf`
    when taken: WebKit's own choice overwrites, so two attachments of one name kept one."""
    folder = pathlib.Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
                          or GLib.get_home_dir())
    name = pathlib.PurePath(suggested or "").name or "download"
    path, n = folder / name, 0
    while path.exists():
        n += 1
        path = folder / f"{pathlib.PurePath(name).stem} ({n}){pathlib.PurePath(name).suffix}"
    return Gio.File.new_for_path(str(path)).get_uri()


# Cinny uploads a paste only from `clipboardData.files`, and WebKitGTK hands a page no file for
# an image on the clipboard: a Spectacle screenshot (image/png only) pasted nothing (2026-11-27).
# In a world of its own, so Cinny's page cannot read the clipboard through the handler.
PASTE_WORLD, PASTE_MAX_BYTES = "hai-paste", 50 * 1024 * 1024
PASTE_SCRIPT = """
document.addEventListener('paste', ev => {
  const d = ev.clipboardData;
  if (!ev.isTrusted || !d || d.files.length || d.getData('text/plain')) return;
  // Nothing for WebKit's own paste to insert: the image arrives through the window.
  ev.preventDefault();
  const target = ev.target;
  window.webkit.messageHandlers.haiPaste.postMessage(null).then(async b64 => {
    if (!b64) return;
    const blob = await (await fetch('data:image/png;base64,' + b64)).blob();
    const dt = new DataTransfer();
    dt.items.add(new File([blob], 'pasted-image.png', {type: 'image/png'}));
    target.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
  });
}, true);
"""


def add_image_paste(manager):
    """A paste with no file and no text in a Cinny view gets the clipboard's PNG, read by the
    window (GTK reads it), re-sent to the page as a pasted file."""
    manager.add_script(WebKit2.UserScript.new_for_world(
        PASTE_SCRIPT, WebKit2.UserContentInjectedFrames.TOP_FRAME,
        WebKit2.UserScriptInjectionTime.START, PASTE_WORLD, None, None))
    manager.register_script_message_handler_with_reply("haiPaste", PASTE_WORLD)

    def asked(_manager, value, reply):
        # JSC's class off the value: importing JavaScriptCore here loads 6.0 unless pinned first.
        ctx, jsc = value.get_context(), type(value)

        def got(_clipboard, data):
            raw = data.get_data() if data is not None and data.get_length() > 0 else b""
            if raw and len(raw) <= PASTE_MAX_BYTES:
                reply.return_value(jsc.new_string(ctx, base64.b64encode(raw).decode()))
            else:
                reply.return_value(jsc.new_null(ctx))

        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).request_contents(Gdk.Atom.intern("image/png", False), got)
        return True

    manager.connect("script-message-with-reply-received::haiPaste", asked)


def watch_download(download, open_folder, bus=None):
    """WebKit saves a download (Cinny's Download button) into the downloads folder with no
    sign at all, so the click looked dead (2026-11-27). Once saved, the file manager shows
    the file selected; the file itself is never opened, as it came from a chat. Without a
    FileManager1 service, `open_folder` gets the folder's URI instead."""
    download.connect("decide-destination", lambda d, name: (d.set_destination(free_download_uri(name)), True)[1])
    download.connect("failed", lambda _d, err: print(
        f"hai-window: a download failed: {err.message}", flush=True))

    def finished(d):
        uri = d.get_destination()
        if not uri or not Gio.File.new_for_uri(uri).query_exists(None):
            return  # failed, said above
        folder = Gio.File.new_for_uri(uri).get_parent().get_uri()

        def shown(conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error:
                open_folder(folder)

        (bus or Gio.bus_get_sync(Gio.BusType.SESSION)).call(
            FILE_MANAGER, "/org/freedesktop/FileManager1", FILE_MANAGER, "ShowItems",
            GLib.Variant("(ass)", ([uri], "")), None, Gio.DBusCallFlags.NONE, 5000, None, shown)

    download.connect("finished", finished)


class Messages:
    """Hooks, set by `main()` before a view is made: `cockpit_view`, `shown`, `pages`,
    `cards`."""

    def __init__(self, win, state, context, overlay):
        self.win = win
        self.state = state
        self.context = context
        self.overlay = overlay
        self.args = state.args
        self.ui = state.ui
        self.cinny = state.cinny
        context.connect("download-started", lambda _c, d: watch_download(
            d, lambda uri: self.pages.launch_external(uri)))

    # Messages is Cinny in a view of its own, stacked over the cockpit view. WebKitGTK
    # keeps a cross-origin frame's localStorage and IndexedDB in memory only, so Cinny
    # inside the cockpit's frame signed in as a new Matrix device on every restart
    # (docs/MESSAGING.md B13, DECISIONS.md D.81). As a top-level view in the same
    # persistent web context its storage is saved. The cockpit's the Messages addon's `cockpit/messages.js`
    # posts {"cinny": {"base", "rect": [x, y, w, h] | null, "hash", "token", "off"}}:
    # the dialog's content box in device pixels (null: hidden), a room to open, and
    # the sign-in answer. The view is made hidden when the window starts (on the
    # cockpit URL's `cinny` base, as messages.js reads it), then only shown and hidden, so
    # Cinny's first catch-up runs before Messages is opened and it keeps syncing with
    # the dialog closed or the window an orb. The owner's other Matrix account (B11) is
    # a second view on its own origin, so both stay signed in and switching is instant;
    # it is made at start too once setup says there is one (`--other-file`), so it
    # syncs and notifies from the start. It has no `haiCinny` handler and is never
    # handed a token; its notices are Cinny's own web notifications, sent over D-Bus.
    def cinny_path(self, v=None):
        return urllib.parse.urlsplit((v or self.cinny["view"]).get_uri() or "").path

    def cinny_js(self, source, v=None):
        (v or self.cinny["view"]).run_javascript(source, None, None, None)

    def cinny_hide(self):
        v = self.cinny["view"]
        if v is not None and v.get_visible():
            v.hide()
            self.shown().grab_focus()

    def cinny_apply_hash(self):
        if self.cinny["ready"] and self.cinny["hash"]:
            self.cinny_js(f"location.hash = {json.dumps(self.cinny['hash'])}")
            self.cinny["hash"] = None

    def cinny_answer(self, token=None, off=None):
        """Hand the sign-in answer to the HAI view's start page, and only while it is the
        page. Never to any other view: the token signs in the owner's HAI account."""
        hai = self.cinny["hai"]
        if hai is None or self.cinny_path(hai) != "/hai-start.html":
            return
        if isinstance(token, str):
            self.cinny_js(f"window.haiCinnyToken && window.haiCinnyToken({json.dumps(token)})", hai)
        else:
            # Asked before the cockpit could sign it in (it loads at window start): the
            # start page asks again when Messages is next shown.
            self.cinny["stale"] = True
            self.cinny_js(f"window.haiCinnyOff && window.haiCinnyOff({json.dumps(str(off))})", hai)

    def on_cinny_message(self, _manager, message):
        """The start page asks to be signed in; the cockpit page holds the means to."""
        try:
            asked = json.loads(message.get_js_value().to_json(0))
        except (ValueError, AttributeError):
            return
        hai = self.cinny["hai"]
        if not (isinstance(asked, dict) and asked.get("login") is True
                and hai is not None and self.cinny_path(hai) == "/hai-start.html"):
            return
        if self.ui["level"] != 1:
            return self.cinny_answer(off="Open the cockpit to sign Messages in.")
        self.cockpit_view.run_javascript(
            "window.haiChat ? window.haiChat.signIn() : window.webkit.messageHandlers.hai"
            ".postMessage({cinny: {off: 'The cockpit has not loaded yet; reopen Messages.'}})",
            None, None, None)

    def on_cinny_load(self, v, event):
        if event == WebKit2.LoadEvent.FINISHED and self.pages.served(v):
            if self.cinny["retry"].pop(v, None) is not None:
                print(f"hai-window: the Messages view loaded {v.get_uri()}", flush=True)
        if v is not self.cinny["view"]:
            return
        if event == WebKit2.LoadEvent.STARTED:
            self.cinny["ready"] = False
        elif event == WebKit2.LoadEvent.FINISHED:
            self.cinny["ready"] = (self.pages.served(v)
                              and urllib.parse.urlsplit(v.get_uri() or "").path == "/")
            self.cinny_apply_hash()

    def on_cinny_failed(self, v, _event, uri, error):
        """Cinny not answering yet leaves WebKit's "connection refused" page in the view
        for good: nothing reloads it until the window restarts (seen 2026-10-14, when
        Messages was installed after the window had started). Load it again, backing
        off, and at once when Messages is next opened (`on_cinny`)."""
        if error.matches(WebKit2.NetworkError.quark(), WebKit2.NetworkError.CANCELLED):
            return False  # a newer load replaced it: not a failure
        delay = self.cinny["retry"].get(v)
        if delay is None:
            print(f"hai-window: the Messages view could not load {uri} ({error.message});"
                  " trying again until it answers", flush=True)
        delay = min(CINNY_RETRY_MAX_S, (delay or CINNY_RETRY_S / 2) * 2)
        self.cinny["retry"][v] = delay

        def again():
            if self.cinny["retry"].get(v) == delay and not v.is_loading():
                v.load_uri(uri)
            return False
        GLib.timeout_add_seconds(int(delay), again)
        return False

    def on_cinny_gone(self, v, reason, base):
        # A dead web process leaves the view its bare background, a black panel that
        # never recovers on its own: say why in the journal, then load Cinny again.
        print(f"hai-window: the Messages view's web process ended ({reason.value_nick}); "
              "reloading it", flush=True)
        if v is self.cinny["view"]:
            self.cinny["ready"] = False
        v.load_uri(f"{base}/hai-start.html" if v is self.cinny["hai"] else f"{base}/")

    def make_cinny(self, base, hai):
        manager = WebKit2.UserContentManager()
        add_image_paste(manager)
        if hai:  # only this view may ask to be signed in
            manager.register_script_message_handler("haiCinny")
            manager.connect("script-message-received::haiCinny", self.on_cinny_message)
        else:
            # Cinny closes its last notification each time it shows the next one, and
            # the gateway reads an app's close as read: a room's second message then
            # began a new Activity line (2026-10-28). A click there still reads it.
            manager.add_script(WebKit2.UserScript.new(
                "Notification.prototype.close = function () {};",
                WebKit2.UserContentInjectedFrames.TOP_FRAME,
                WebKit2.UserScriptInjectionTime.START, None, None))
        # The same web context as the cockpit's: one persistent store on disk.
        v = WebKit2.WebView(web_context=self.context, user_content_manager=manager)
        if not hai:
            v.connect("permission-request", self.on_cinny_permission)
            v.connect("show-notification", self.on_cinny_notification)
        v.set_is_muted(self.args.mute or self.cinny.get("quiet", False))
        # Not Cinny's console: matrix-js-sdk logs every sync request at debug, ~3k journal
        # lines an hour (measured 2026-10-21). Its load failures and crashes still print below.
        v.get_settings().set_property("enable-write-console-messages-to-stdout", False)
        v.connect("web-process-terminated", self.on_cinny_gone, base)
        v.set_background_color(Gdk.RGBA(0.1, 0.1, 0.1, 1))
        v.set_zoom_level(self.cockpit_view.get_zoom_level())
        v.connect("decide-policy", self.pages.on_policy)
        v.connect("context-menu", lambda *_: True)
        v.connect("load-changed", self.on_cinny_load)
        v.connect("load-failed", self.on_cinny_failed)
        v.set_no_show_all(True)
        self.overlay.add_overlay(v)
        self.cinny["views"][base] = v
        if hai:
            self.cinny["hai"] = self.cinny["view"] = v
        v.load_uri(f"{base}/hai-start.html" if hai else f"{base}/")
        return v

    def watch_dnd(self):
        """Do not disturb mutes every Cinny view. Cinny's new-message sound is an <audio>
        in its own page (its web notifications are silent), so the gateway's quiet flag
        never reached it: it chimed over a film with do not disturb on (2026-11-16)."""
        self.dnd_monitor = Gio.File.new_for_path(DND_FILE).monitor_file(
            Gio.FileMonitorFlags.NONE, None)
        self.dnd_monitor.connect("changed", lambda *_: self.apply_dnd())
        self.apply_dnd()

    def apply_dnd(self):
        try:
            with open(DND_FILE, encoding="utf-8") as fh:
                on = json.load(fh).get("on") is True
        except FileNotFoundError:
            on = False
        except (OSError, ValueError, AttributeError):
            on = True  # half-written or corrupt: silence, as dnd.read never reads it as off
        self.cinny["quiet"] = on
        for v in self.cinny["views"].values():
            v.set_is_muted(self.args.mute or on)

    def on_cinny_permission(self, _view, request):
        """The other account's Cinny may notify; it gets nothing else."""
        if isinstance(request, WebKit2.NotificationPermissionRequest):
            request.allow()
        else:
            request.deny()
        return True

    def on_cinny_notification(self, v, notification):
        """A web notification from the other account's Cinny goes to WebKit, which
        sends it to the desktop's notification service, so the gateway holds it like
        any app's: do not disturb, Activity, the orange line. Dropped while that view
        is the one on screen."""
        if v.get_visible() and self.ui["level"] == 1:
            return True
        # A click on its card or its Activity row comes back as "clicked" (D-Bus
        # ActionInvoked); Cinny's own onclick then takes that view to the message.
        notification.connect("clicked", lambda *_: self.cards.open_messages("other:"))
        return False

    def cinny_place(self, *_):
        """Pin the shown view to the rect on all four sides. Aligned to the start with a
        size request, a view that had been laid out larger kept its natural size and
        spilled past the dialog (2026-10-14)."""
        v, rect = self.cinny["view"], self.cinny["rect"]
        if v is None or rect is None:
            return
        x, y, w, h = rect
        want = (x, y, max(0, self.overlay.get_allocated_width() - x - w),
                max(0, self.overlay.get_allocated_height() - y - h))
        if (v.get_margin_start(), v.get_margin_top(), v.get_margin_end(),
                v.get_margin_bottom()) != want:
            v.set_margin_start(want[0])
            v.set_margin_top(want[1])
            v.set_margin_end(want[2])
            v.set_margin_bottom(want[3])

    def cinny_check_size(self, v, tries=5):
        """WebKitGTK sizes a view it has not allocated yet from its toplevel (WebKit bug 226320),
        and now and then the allocation that follows never reaches the web process, so Cinny
        stays laid out at the window's size, cropped to the dialog (1 run in ~15 under load,
        2026-11-18). Its own size is read back, and a mismatch is nudged a pixel and back, so
        a fresh allocation is sent."""
        def got(view, task):
            rect = self.cinny["rect"]
            if view is not self.cinny["view"] or not view.get_visible() or rect is None:
                return
            try:
                size = view.run_javascript_finish(task).get_js_value().to_string()
            except GLib.Error:
                return
            zoom = view.get_zoom_level() or 1
            if size == f"{round(rect[2] / zoom)}x{round(rect[3] / zoom)}" or tries <= 1:
                return
            x, y, w, h = rect
            self.cinny["rect"] = (x, y, max(1, w - 1), h)
            self.cinny_place()

            def back():
                if self.cinny["rect"] == (x, y, max(1, w - 1), h):
                    self.cinny["rect"] = rect
                    self.cinny_place()
                GLib.timeout_add(1000, lambda: self.cinny_check_size(view, tries - 1) and False)
                return False
            GLib.timeout_add(100, back)
        v.run_javascript("innerWidth + 'x' + innerHeight", None, got)
        return False

    def cinny_activate(self, v):
        """Make `v` the view Messages shows; the one it replaces goes."""
        old = self.cinny["view"]
        if v is old:
            return
        if old is not None and old.get_visible():
            old.hide()
        self.cinny["view"] = v
        self.cinny["ready"] = not v.is_loading() and self.cinny_path(v) == "/"

    def on_cinny(self, asked):
        if self.ui["level"] != 1:
            return
        if "rect" in asked:
            rect, base = asked["rect"], asked.get("base")
            if rect is None:
                self.cinny_hide()
            elif (isinstance(rect, list) and len(rect) == 4 and isinstance(base, str)
                  and all(isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0
                          for n in rect)):
                base = loopback_base(base)
                if base is None:
                    return
                # The HAI view is made at window start; any other base is the owner's
                # other account, made now if setup's answer did not, and never signed in
                # by us.
                v = self.cinny["views"].get(base) or self.make_cinny(base, False)
                self.cinny_activate(v)
                self.cinny["rect"] = tuple(
                    int(round(n / self.win.get_scale_factor())) for n in rect)
                self.cinny_place()
                if not v.get_visible():
                    if v in self.cinny["retry"] and not v.is_loading():
                        v.load_uri(f"{base}/hai-start.html" if v is self.cinny["hai"]
                                   else f"{base}/")
                    if self.cinny["stale"] and self.cinny_path() == "/hai-start.html":
                        self.cinny["stale"] = False
                        v.reload()
                    v.show()
                    v.grab_focus()
                    # Past the toplevel-sized first layout, which settles at once when it does.
                    GLib.timeout_add(500, self.cinny_check_size, v)
        if isinstance(asked.get("hash"), str) and asked["hash"].startswith("/"):
            self.cinny["hash"] = asked["hash"]
            self.cinny_apply_hash()
        if isinstance(asked.get("token"), str):
            self.cinny_answer(token=asked["token"])
        elif "off" in asked:
            self.cinny_answer(off=asked["off"])

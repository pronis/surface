"""The window's two web pages: the orb's and the cockpit's, and everything that
decides what they may do and says what they send.

One class, `Pages`: it makes the views (one web context, one token script), vets
every navigation, permission and external link, reads the messages the pages post
(`on_page_message`), loads and reloads the cockpit, and tells the pages what the
window knows (`tell_pages`). What it needs from the parts built after it is a hook
attribute `main()` assigns before the pages load.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.parse

import hypr
import kde
from gi.repository import Gdk, GLib, WebKit2
from pick_path import program_name
from shared import (
    ASK_TITLE,
    SCREENSHOT_SETTLE_MS,
    TITLE,
    TOAST_TITLE,
    external_url,
    face_script,
    head_moved,
    navigation_verdict,
    own_origin,
    own_scope,
    page_version,
    read_face,
    write_face,
)


class Pages:
    """Hooks, set by `main()` before the pages load: `orb_view`, `cockpit_view`,
    `cockpit_url`, `placement`, `shown`, `music`, `show_dashboard`, `show_ask`,
    `show_toast`, `focus_source`, `cinny_hide`, `on_cinny`, `open_terminal`, `open_messages`,
    `open_talk`, `name_project`, `on_window_message`, `grab`, `on_press`,
    `on_motion`, `on_release`, `tell_active`."""

    def __init__(self, win, state, context, page_origins, hand_token, token_pages, on_hyprland):
        self.win = win
        self.state = state
        self.context = context
        self.page_origins = page_origins
        self.hand_token = hand_token
        self.token_pages = token_pages
        self.on_hyprland = on_hyprland
        self.summon = ""  # the key bind_summon bound, named by the hide dialog and the orb's buttons
        self.args = state.args
        self.options = state.options
        self.ui = state.ui
        self.keyboard = state.keyboard
        self.cockpit = state.cockpit
        self.loaded_at = state.loaded_at
        self.press = state.press
        self.face_scripts = {}  # each view's UserContentManager -> its face script, for set_face

    def on_own_page(self, view):
        """Whether the view now shows one of this window's own pages."""
        return own_origin(view.get_uri()) in self.page_origins

    def on_permission(self, view, request):
        """Grant capture to our own page, refuse everything else explicitly."""
        if isinstance(request, WebKit2.UserMediaPermissionRequest) and self.on_own_page(view):
            request.allow()
        else:
            request.deny()
        return True

    def launch_external(self, uri):
        if not uri:
            return
        # `gio open` is the same default-handler lookup as Gio.AppInfo, run in a
        # scope of its own so the browser outlives a restart of this unit.
        try:
            subprocess.Popen(own_scope(["gio", "open", uri]), stdin=subprocess.DEVNULL,  # noqa: S603 - fixed argv, uri vetted by the caller
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError as exc:
            print(f"window: could not open {uri}: {exc}", flush=True)

    def on_policy(self, _view, decision, kind):
        """A link asking for a new window opens in the default browser, never in here."""
        if kind != WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            return False
        self.launch_external(external_url(decision.get_navigation_action().get_request().get_uri()))
        decision.ignore()
        return True

    def on_view_policy(self, view, decision, kind):
        """`on_policy` for the orb and the cockpit, which stay on this window's own origins."""
        if kind == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            uri = decision.get_navigation_action().get_request().get_uri()
            verdict = navigation_verdict(uri, self.page_origins)
            if verdict == "allow":
                return False
            if verdict == "external":
                self.launch_external(uri)
            decision.ignore()
            return True
        return self.on_policy(view, decision, kind)

    def on_view_gone(self, view, reason):
        """A dead web process leaves the view drawing nothing, and the window is
        transparent: the orb vanished with the process still running (2026-11-28 and
        -29). Say why in the journal, then load the page again a second later, so a
        process that dies on every load costs one reload a second, not a spin."""
        uri = view.get_uri()
        print(f"window: a page's web process ended ({reason.value_nick}); "
              f"{'reloading it' if uri else 'it had no page loaded'}", flush=True)
        if uri:
            def again():
                view.reload()
                return False
            GLib.timeout_add(1000, again)

    def on_create(self, _view, action):
        """`window.open()` never reaches `on_policy`: WebKitGTK asks for the new view
        straight away. The link goes to the default browser and no view is made."""
        self.launch_external(external_url(action.get_request().get_uri()))

    def make_view(self):
        manager = WebKit2.UserContentManager()
        if self.hand_token:
            manager.add_script(WebKit2.UserScript.new(
                self.hand_token, WebKit2.UserContentInjectedFrames.TOP_FRAME,
                WebKit2.UserScriptInjectionTime.START, self.token_pages, None))
        self.face_scripts[manager] = None
        self.script_face(manager)
        view = WebKit2.WebView(web_context=self.context, user_content_manager=manager)
        view.set_is_muted(self.args.mute)
        # The page records the microphone itself and sends the samples over the
        # socket it already holds (surface/voice.py) — the same path the cockpit
        # uses in a browser. WebKitGTK keeps capture off unless asked, and there is
        # no chrome here to answer a permission prompt with, so this window answers
        # for the two pages it ever loads: its own.
        view.get_settings().set_property("enable-media-stream", True)
        # This window has no inspector, so the page's console (a failed play(),
        # a script error) goes to stdout and from there to the unit's journal.
        view.get_settings().set_property("enable-write-console-messages-to-stdout", True)
        view.connect("permission-request", self.on_permission)
        view.connect("decide-policy", self.on_view_policy)
        view.connect("create", self.on_create)
        view.connect("web-process-terminated", self.on_view_gone)
        view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        return view

    def set_rules(self):
        """Before the window is shown: the rule has to be in place by the time
        the compositor first composites it, or the avatar flashes as a grey
        slab. `set_prgname` above is what makes the class match."""
        try:
            hypr.no_blur(program_name())
        except hypr.HyprError as exc:
            print(f"window: could not turn off the backdrop blur: {exc}", file=sys.stderr)
        try:
            hypr.no_initial_focus(program_name())
        except hypr.HyprError as exc:
            print(f"window: could not map without focus: {exc}", file=sys.stderr)
        # The avatar too: mapped tiled, WebKit paints a tile-sized frame, and
        # when the dispatch shrinks it before the page repaints, Hyprland keeps
        # squeezing that frame into 120x188 (seen at boot and after the
        # screensaver, whose fullscreen hides and re-maps the avatar).
        try:
            hypr.popup_rule(TOAST_TITLE, ASK_TITLE, TITLE)
        except hypr.HyprError as exc:
            print(f"window: could not float the avatar and its stack: {exc}", file=sys.stderr)

    def wire(self, view):
        content = view.get_user_content_manager()
        # `hai` too: a page loaded before the rename posts to it.
        for handler in ("pronis", "hai"):
            content.register_script_message_handler(handler)
            # Only the page on screen speaks for the window: the hidden one is still
            # running (its sockets, its timers) and must not move the window.
            content.connect(
                f"script-message-received::{handler}",
                lambda manager, message: (
                    view is self.shown() and self.on_own_page(view)
                    and self.on_page_message(manager, message)))

        view.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
        )
        view.connect("button-press-event", self.on_press)
        view.connect("motion-notify-event", self.on_motion)
        view.connect("button-release-event", self.on_release)
        # No WebKit context menu: a right click is the shrink gesture here, and a
        # chromeless HUD has no use for "Reload"/"Inspect Element" anyway.
        view.connect("context-menu", lambda *_: True)
        view.connect("load-changed", self.on_load)

    # The page asks for the cockpit; the window is what can grow to hold it.
    # `avatar/link.js` posts {"open": "cockpit"} on the dock's own button,
    # and {"hole": [[x, y, w, h], ...]} for its buttons drawn over the orb,
    # Phase 4's `cockpit/edit.js` posts {"resize": "corner"} on its resize
    # grip, `cockpit/terminal.js` posts {"keyboard": "claim"|"free"} as a
    # terminal takes and gives up focus, and `cockpit/layout.js` posts
    # {"placed": true} once its first page is laid out — a page-to-window seam
    # narrow enough to name in one line each.
    def on_page_message(self, _manager, message):
        try:
            asked = json.loads(message.get_js_value().to_json(0))
        except (ValueError, AttributeError):
            return
        if not isinstance(asked, dict):
            return
        if asked.get("open") == "cockpit":
            self.show_dashboard()
        elif asked.get("window") is not None:
            self.on_window_message(asked["window"])
        elif asked.get("drag") is True:
            self.press["drag"] = True
        elif asked.get("resize") == "corner":
            self.press["resize"] = True
        elif asked.get("keyboard") in ("claim", "free"):
            self.keyboard["claimed"] = asked["keyboard"] == "claim"
        elif asked.get("osk") is True:
            # Off the main loop: two gdbus calls, and the watchdog must keep being fed.
            threading.Thread(target=kde.show_keyboard, daemon=True).start()
        # Both arrive in device pixels; GTK's are those divided by its own
        # whole-number scale (1 on X11, 2 on a scaled Wayland output).
        elif isinstance(asked.get("orb"), (int, float)):
            if self.state.small():
                return  # the page's dock is hidden, so its top is not where the orb ends
            self.ui["orb"] = asked["orb"] / self.win.get_scale_factor()
        elif "hole" in asked:
            holes = asked["hole"] if isinstance(asked["hole"], list) else []
            self.ui["hole"] = [
                [v / self.win.get_scale_factor() for v in hole] for hole in holes
                if isinstance(hole, list) and len(hole) == 4
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in hole)
            ]
        elif isinstance(asked.get("dock"), (int, float)):  # grow_dock drops it when mini
            self.placement.grow_dock(asked["dock"] / self.win.get_scale_factor())
        elif "ask" in asked:
            self.show_ask(asked["ask"] if isinstance(asked["ask"], dict) else None)
        elif isinstance(asked.get("toast"), dict):
            self.show_toast(asked["toast"])
        elif isinstance(asked.get("project"), str):
            self.name_project(asked["project"])
        elif isinstance(asked.get("terminal"), str):
            self.open_terminal(asked["terminal"])  # the page's own toast, clicked (Hyprland)
        elif isinstance(asked.get("messages"), str):
            self.open_messages(asked["messages"])  # the same, for a Messages notice
        elif isinstance(asked.get("talk"), str):
            self.open_talk(asked["talk"])  # the same, for an answer's notice
        elif isinstance(asked.get("focus"), list):
            self.focus_source(asked["focus"], True)  # an Activity row whose app took the click
        elif isinstance(asked.get("cinny"), dict):
            self.on_cinny(asked["cinny"])
        elif asked.get("placed") is True:
            self.placement.unblank()  # the cockpit's panels are laid out: see `on_load`
        elif isinstance(asked.get("music"), dict) and self.music is not None:
            self.music.handle(asked["music"])

    # The music outlives the page that started it (`music.py`): a right click
    # or Escape loads the avatar page and would end an <audio> element with it.
    def to_page(self, state):
        # The ring's spectrum is drawn only by the cockpit; the orb has no use for it.
        if "bands" in state and self.ui["level"] == 0:
            return
        js = f"window.pronisMusic && window.pronisMusic({json.dumps(state)})"
        # Both pages stay loaded, so both hear it; the spectrum is the cockpit's alone.
        for page in ((self.cockpit_view,) if "bands" in state
                     else (self.orb_view, self.cockpit_view)):
            page.run_javascript(js, None, None, None)

    def script_face(self, manager):
        """Hand the saved face to `manager`'s next page load, in place of the one it had."""
        if self.face_scripts[manager] is not None:
            manager.remove_script(self.face_scripts[manager])
        js = face_script()
        self.face_scripts[manager] = js and WebKit2.UserScript.new(
            js, WebKit2.UserContentInjectedFrames.TOP_FRAME,
            WebKit2.UserScriptInjectionTime.START, self.token_pages, None)
        if js:
            manager.add_script(self.face_scripts[manager])

    def set_face(self, face):
        """The window menu's face picker: saved for this box, redrawn on both pages at
        once, and handed to their next load (a reload would otherwise bring the old one)."""
        try:
            write_face(face)
        except OSError as exc:
            print(f"window: could not save the face: {exc}", file=sys.stderr)
            return
        for manager in self.face_scripts:
            self.script_face(manager)
        for page in (self.orb_view, self.cockpit_view):
            page.run_javascript(
                f"window.pronisSetFace && window.pronisSetFace({json.dumps(face)})", None, None, None)
        self.tell_pages()

    def tell_pages(self):
        """Say the options to both pages: the orb draws its mini look and names
        the summon key, the cockpit's window controls show what is on. Both are
        loaded whether or not one is on screen."""
        state = json.dumps({
            **self.options, "summon": self.summon,
            "minutes": self.args.minimise_minutes, "face": read_face()})
        self.orb_view.run_javascript(
            f"window.pronisMini && window.pronisMini({json.dumps(self.state.small())})", None, None, None)
        for page in (self.orb_view, self.cockpit_view):
            page.run_javascript(
                f"window.pronisWindowOptions && window.pronisWindowOptions({state})", None, None, None)
        self.tell_active()  # a page that just loaded knows nothing yet

    def on_load(self, view, event):
        # A new cockpit document has no Messages dialog open: the view over it goes.
        if view is self.cockpit_view and event == WebKit2.LoadEvent.STARTED:
            self.cinny_hide()
        # Only a finished load earns a screenshot, so a missing file is a failed
        # page and not a slow one.
        if event != WebKit2.LoadEvent.FINISHED:
            return
        if view is self.cockpit_view:
            self.cockpit["state"] = "ready"
        # A reload the page made itself (the refresh button) loaded the code on disk too.
        self.loaded_at["cockpit" if view is self.cockpit_view else "orb"] = page_version()
        self.tell_pages()
        # The cockpit finishes loading as an empty grid and places its panels
        # only once its layout is in (up to 0.8s later, measured); `layout.js`
        # posts {"placed": true} then, and that is what ends its blank. The
        # avatar never posts it, so its blank ends here as before.
        if view is self.orb_view and self.ui["level"] == 0:
            self.placement.unblank()  # the new page is on screen; the swap's blank is over
        if self.args.screenshot and view is self.shown():
            GLib.timeout_add(SCREENSHOT_SETTLE_MS, self.grab)

    def on_load_failed(self, _view, *_):
        # A dead server's error page is not a cockpit to keep: the next open loads again.
        self.cockpit["state"] = None
        return False

    def served(self, v):
        """Whether the view holds a page the server sent. A failed load is followed by
        a second, clean-looking load of WebKit's own error page, which has no response."""
        resource = v.get_main_resource()
        response = resource.get_response() if resource is not None else None
        return response is not None and 0 < response.get_status_code() < 400

    def cockpit_stale(self):
        return (self.cockpit["state"] != "ready"
                or head_moved(page_version(), self.loaded_at["cockpit"]))

    def load_cockpit(self, terminal, messages):
        url = self.cockpit_url
        asked = {k: v for k, v in (("terminal", terminal), ("messages", messages)) if v}
        if asked:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(asked)}"
        self.cockpit["state"] = "loading"
        self.loaded_at["cockpit"] = page_version()
        self.cockpit_view.load_uri(url)

"""A screenshot pasted into Messages reaches Cinny as a file. Spectacle's Win+Shift+S puts
only image/png on the clipboard, and WebKitGTK hands the page's paste event no file for it,
so Cinny (which uploads `clipboardData.files` only) did nothing (2026-11-27). The window
reads the image itself and re-sends the paste with the file (`messages.add_image_paste`).
WebKitGTK 2.54 gives the file itself; the window then must not send a second one.

Run by pastecheck.sh under its own X server and session bus: the clipboard is the virtual
display's own, never the desktop's.
"""

import faulthandler
import json
import os
import subprocess
import sys
import tempfile

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("WebKit2", "4.1")
gi.require_version("JavaScriptCore", "4.1")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, WebKit2  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from messages import add_image_paste  # noqa: E402

OWNER = """
import sys, gi
gi.require_version("Gtk", "3.0"); gi.require_version("Gdk", "3.0"); gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gtk
clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
kind, arg = sys.argv[1:3]
clip.set_image(GdkPixbuf.Pixbuf.new_from_file(arg)) if kind == "image" else clip.set_text(arg, -1)
Gtk.main()
"""

# Cinny's composer: a contenteditable, and React's root listener reading `clipboardData.files`.
PAGE = """<div id=e contenteditable>x</div><script>
window.got = [];
document.getElementById('root-listener') || document.addEventListener('paste', ev => {
  const d = ev.clipboardData;
  window.got.push({trusted: ev.isTrusted, text: d.getData('text/plain'),
                   files: [...d.files].map(f => [f.name, f.type, f.size])});
});
e.focus();
</script>"""


def main() -> int:
    faulthandler.dump_traceback_later(60, exit=True)
    failed = []

    def check(ok, message):
        print(("ok " if ok else "FAIL ") + message, flush=True)
        if not ok:
            failed.append(message)

    def until(test, seconds=40):
        end = GLib.get_monotonic_time() + seconds * 1_000_000
        while not test() and GLib.get_monotonic_time() < end:
            GLib.MainContext.default().iteration(False)
            GLib.usleep(10_000)
        return test()

    def js(source):
        out = []
        view.evaluate_javascript(source, -1, None, None, None,
                                 lambda v, r, _: out.append(v.evaluate_javascript_finish(r).to_json(0)), None)
        until(lambda: out)
        return json.loads(out[0]) if out else None

    owners = []

    def set_clipboard(path, kind):
        """A GTK process owns the clipboard, as Spectacle's Qt does: xclip leaves a request
        for a type it does not hold unanswered, and GTK waits 30 s on each."""
        for old in owners:
            old.kill()
        owners.append(subprocess.Popen([sys.executable, "-c", OWNER, kind, path]))
        until(lambda: Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_is_target_available(
            Gdk.Atom.intern("image/png" if kind == "image" else "UTF8_STRING", False)), 10)

    def paste():
        js("window.got = []")
        view.execute_editing_command(WebKit2.EDITING_COMMAND_PASTE)

    # A real-sized screenshot: 1920x1080, as PNG.
    shot = os.path.join(tempfile.mkdtemp(prefix="pronis-paste-"), "shot.png")
    # Noise, so the PNG is screenshot-sized (megabytes), not a solid fill compressed to 8 KB.
    pb = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(os.urandom(1920 * 1080 * 3)),
                                         GdkPixbuf.Colorspace.RGB, False, 8, 1920, 1080, 1920 * 3)
    pb.savev(shot, "png", [], [])
    with open(shot, "rb") as fh:
        png = fh.read()

    manager = WebKit2.UserContentManager()
    asked = []  # connected first: the window's own handler ends the emission
    manager.connect("script-message-with-reply-received::pronisPaste", lambda *_: asked.append(1))
    add_image_paste(manager)
    win = Gtk.Window()
    view = WebKit2.WebView(user_content_manager=manager)
    win.add(view)
    win.set_default_size(400, 200)
    win.show_all()
    loaded = []
    view.connect("load-changed", lambda _v, e: e == WebKit2.LoadEvent.FINISHED and loaded.append(1))
    view.load_html(PAGE, "http://127.0.0.1/")
    check(until(lambda: loaded), "the page loaded")
    view.grab_focus()

    def set_focus(into):
        """The page's focus, as a window manager would give it: this virtual display has none."""
        event = Gdk.Event.new(Gdk.EventType.FOCUS_CHANGE)
        event.focus_change.window, event.focus_change.in_, event.focus_change.send_event = win.get_window(), into, 1
        win.event(event)
        if into:
            view.grab_focus()
            js("document.getElementById('e').focus() || 1")
        return until(lambda: js("document.hasFocus()") is bool(into), 10)

    check(js("typeof (window.webkit && window.webkit.messageHandlers.pronisPaste)") == "undefined",
          "the page itself cannot ask the window for the clipboard")

    # An image on the clipboard while the window is out of focus: the paste script must not ask
    # the window for it (a background window cannot read what was copied elsewhere).
    check(set_focus(0), "the window is out of focus")
    set_clipboard(shot, "image")
    paste()
    until(lambda: asked or [g for g in js("window.got") if not g["trusted"]], 3)
    check(not asked and not [g for g in js("window.got") if not g["trusted"]],
          f"an unfocused window's paste never reads the clipboard image (asked {len(asked)}x)")
    check(set_focus(1), "the window is in focus again")

    t0 = GLib.get_monotonic_time()
    paste()
    got = until(lambda: [g for g in js("window.got") if g["files"]], 20) or js("window.got")
    took = (GLib.get_monotonic_time() - t0) / 1e6
    files = [f for g in got for f in g["files"]]
    # WebKitGTK 2.54 (Omarchy, 2026-12-08) hands the page the file itself, as `image.png` on the
    # trusted event, and the window stays out; older ones give none and the window re-sends it.
    native = [g for g in got if g["trusted"] and g["files"]]
    name = "image.png" if native else "pasted-image.png"
    # The owner re-encodes the PNG, as Spectacle does: the type and a screenshot's size, not the bytes.
    check(len(files) == 1 and files[0][:2] == [name, "image/png"] and files[0][2] > len(png) * 0.9,
          f"the screenshot reaches the page as one PNG file of its size ({files}, source {len(png)} bytes)")
    # The bound catches the 30 s GTK waits on a target nobody answers (864b4d96). 1.6 s alone,
    # 2.5 to 3 s under the gate's strace, 5.3 and 6.1 s in loaded gates (2026-12-02).
    check(took < 15, f"within seconds ({took:.1f} s)")
    check(sum(1 for g in js("window.got") if not g["trusted"]) == (0 if native else 1),
          "the paste is re-sent once when WebKit gave no file, never when it did, never looped")

    set_clipboard("hello", "text")
    paste()
    until(lambda: js("window.got"), 3)
    GLib.usleep(500_000)
    for _ in range(50):
        GLib.MainContext.default().iteration(False)
    texts = js("window.got")
    check([g["text"] for g in texts] == ["hello"], f"the text itself reaches the page ({texts})")
    check(not [g for g in texts if g["files"]], "pasted text adds no file")

    for owner in owners:
        owner.kill()
    print("paste check: " + ("FAIL" if failed else "ok"), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

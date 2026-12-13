"""A download from a page in the window (Cinny's Download button) is saved and then
shown: the file manager gets ShowItems with the saved file, or, with no file manager
on the bus, the folder goes to `open_folder`. WebKit saved silently before, so the
click looked dead (2026-11-27).

Run by downloadcheck.sh under its own X server and session bus, with HOME in a
temporary folder: no file manager on the desktop is asked, nothing lands in ~/Downloads.
"""

import faulthandler
import os
import pathlib
import sys
import tempfile

# GLib reads the downloads folder once per process, so HOME is set before gi loads.
ROOT = pathlib.Path(tempfile.mkdtemp(prefix="pronis-download-"))
os.environ["HOME"] = str(ROOT)
os.environ["XDG_CONFIG_HOME"] = str(ROOT / ".config")
(ROOT / ".config").mkdir()
(ROOT / ".config" / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Downloads"\n')
DOWNLOADS = ROOT / "Downloads"
DOWNLOADS.mkdir()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gio, GLib, Gtk, WebKit2  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from messages import FILE_MANAGER, watch_download  # noqa: E402

NAME = "Briefing – Mobile data-capture app.pdf"  # the en dash Slack's file names carry
BODY = "%PDF-1.4\\n" + "x" * 87000
PAGE = f"""<html><body><script>
window.save = () => {{
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(["{BODY}"], {{type: 'application/pdf'}}));
  a.download = {NAME!r};
  document.body.append(a); a.click(); a.remove();
}};
</script></body></html>"""
XML = f"""<node><interface name="{FILE_MANAGER}">
<method name="ShowItems"><arg type="as" direction="in"/><arg type="s" direction="in"/></method>
</interface></node>"""


def main() -> int:
    faulthandler.dump_traceback_later(60, exit=True)
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    shown, folders, failed = [], [], []

    def call(_c, _sender, _path, _iface, _method, params, invocation):
        shown.append(params.unpack()[0])
        invocation.return_value(None)

    reg = bus.register_object("/org/freedesktop/FileManager1",
                              Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], call)
    owner = Gio.bus_own_name_on_connection(bus, FILE_MANAGER, Gio.BusNameOwnerFlags.NONE)

    context = WebKit2.WebContext.get_default()
    context.connect("download-started", lambda _c, d: watch_download(d, folders.append, bus))
    win = Gtk.OffscreenWindow()
    view = WebKit2.WebView(web_context=context)
    win.add(view)
    win.show_all()

    def check(ok, message):
        print(("ok " if ok else "FAIL ") + message, flush=True)
        if not ok:
            failed.append(message)

    def until(test, seconds=20):
        end = GLib.get_monotonic_time() + seconds * 1_000_000
        while not test() and GLib.get_monotonic_time() < end:
            GLib.MainContext.default().iteration(True)
        return test()

    loaded = []
    view.connect("load-changed", lambda _v, e: e == WebKit2.LoadEvent.FINISHED and loaded.append(1))
    view.load_html(PAGE, "http://127.0.0.1/")
    until(lambda: loaded)

    def save():
        view.evaluate_javascript("save()", -1, None, None, None, None, None)

    save()
    check(until(lambda: len(shown) == 1), f"the file manager is asked to show the download ({shown})")
    files = sorted(DOWNLOADS.iterdir())
    check(len(files) == 1 and files[0].stat().st_size == len(BODY) - 1,
          f"one file of the page's size is saved ({[(f.name, f.stat().st_size) for f in files]})")
    check(bool(shown) and shown[0] == [Gio.File.new_for_path(str(files[0])).get_uri()] if files else False,
          "ShowItems names the saved file")

    save()  # the same file again: a second name, never the first overwritten or the click dead
    check(until(lambda: len(shown) == 2), "a second download of the same name is shown too")
    check(len(list(DOWNLOADS.iterdir())) == 2, f"both are kept ({sorted(p.name for p in DOWNLOADS.iterdir())})")

    Gio.bus_unown_name(owner)
    bus.unregister_object(reg)
    save()
    check(until(lambda: folders), f"with no file manager, the folder is opened ({folders})")
    check(folders[:1] == [Gio.File.new_for_path(str(DOWNLOADS)).get_uri()], "the folder is the downloads folder")
    check(len(shown) == 2, "no ShowItems answered once the file manager is gone")

    print("download check: " + ("FAIL" if failed else "ok"), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

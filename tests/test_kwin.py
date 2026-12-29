"""The KWin focus step, against a fake gdbus; `window/kwinfocuscheck.sh` runs it
against a real, private KWin.

A Thunderbird notice's double-click opened the mail and left Thunderbird behind
(2026-10-28): on Wayland an app raises itself only with an activation token, and
our notification server cannot mint one, so the window asks KWin to.
"""

from __future__ import annotations

import importlib
import importlib.util
import pathlib
import subprocess
import sys
import types

import pytest

WINDOW = pathlib.Path(__file__).resolve().parents[1] / "window"
SPEC = importlib.util.spec_from_file_location("kwin", WINDOW / "kwin.py")
kwin = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(kwin)


class FakeRun:
    """Stands in for subprocess.run: KWin hands back script number 7."""

    def __init__(self, returncode=0):
        self.returncode = returncode
        self.calls = []

    def __call__(self, cmd, **_kwargs):
        self.calls.append(cmd)
        out = "(7,)" if "org.kde.kwin.Scripting.loadScript" in cmd else "()"
        return subprocess.CompletedProcess(cmd, self.returncode, out, "no KWin")


def method(cmd):
    return cmd[cmd.index("--method") + 1]


def test_the_script_activates_the_nearest_normal_window(tmp_path):
    run = FakeRun()
    kwin.focus_nearest([900, 800], run=run, script_dir=str(tmp_path))
    assert [method(c) for c in run.calls] == [
        "org.kde.kwin.Scripting.unloadScript", "org.kde.kwin.Scripting.unloadScript",
        "org.kde.kwin.Scripting.loadScript", "org.kde.kwin.Scripting.start"]
    script = pathlib.Path(run.calls[2][-2]).read_text()
    assert "const rank = {900: 0, 800: 1};" in script
    assert "w.normalWindow && r !== undefined && r < at" in script
    assert "workspace.activeWindow = best;" in script


def test_no_pids_asks_nothing(tmp_path):
    run = FakeRun()
    kwin.focus_nearest([], run=run, script_dir=str(tmp_path))
    assert run.calls == []


def test_a_pid_that_is_not_one_never_reaches_the_script():
    for bad in ("1: 0}; workspace.activeWindow = null; //", True, 1, 0, 7.0):
        with pytest.raises(kwin.KWinError):
            kwin._focus_js([900, bad])


def test_kwin_refusing_is_an_error(tmp_path):
    with pytest.raises(kwin.KWinError):
        kwin.focus_nearest([900], run=FakeRun(returncode=1), script_dir=str(tmp_path))


def test_active_only_in_a_plasma_session(monkeypatch):
    monkeypatch.setattr(kwin.shutil, "which", lambda _name: "/usr/bin/gdbus")
    assert kwin.active({"XDG_CURRENT_DESKTOP": "KDE"})
    assert not kwin.active({"XDG_CURRENT_DESKTOP": "Hyprland"})
    assert not kwin.active({})


@pytest.fixture
def cards(monkeypatch):
    if importlib.util.find_spec("gi") is None:
        repository = types.ModuleType("gi.repository")
        repository.Gdk = repository.Gio = repository.GLib = repository.Gtk = None
        repository.WebKit2 = None
        gi = types.ModuleType("gi")
        gi.repository = repository
        monkeypatch.setitem(sys.modules, "gi", gi)
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.syspath_prepend(str(WINDOW))
    monkeypatch.delitem(sys.modules, "cards", raising=False)
    return importlib.import_module("cards")


def test_kde_focuses_only_an_app_that_took_the_click(cards, monkeypatch):
    """Without a readback, a windowless sender (a job) must still open the cockpit."""
    asked = []
    monkeypatch.setattr(cards.kwin, "active", lambda: True)
    monkeypatch.setattr(cards.kwin, "focus_nearest", asked.append)
    card = cards.Cards.__new__(cards.Cards)
    card.on_hyprland = False
    assert card.focus_source([900, 800], took_click=True) is True
    assert card.focus_source([900, 800]) is False
    assert card.focus_source("900") is False
    assert asked == [[900, 800]]


# The window's own placement on KDE (`kwin.Session`); `window/kwinplacecheck.sh`
# runs the same scripts in a private KWin with the real window.

TITLES = ["Window avatar", "Window toast"]


def test_the_watcher_reports_to_the_window_alone():
    script = kwin.watch_js(4242, ":1.57", TITLES)
    assert script.startswith('const pid = 4242, me = ":1.57", titles = ["Window avatar", "Window toast"];')
    assert '"/pronis/window/Frames", "pronis.window.Frames", "Report"' in script
    assert "w.noBorder = true; w.keepAbove = true; w.skipTaskbar = true; w.skipPager = true;" in script
    assert "workspace.activeWindow = before;" in script
    # Born on another KDE activity, the orb stayed there, out of sight (2026-12-11).
    assert "w.activities = [];" in script
    # A panel appearing on a new screen changes the work area with no screen signal.
    assert "function dock(w) { if (w && w.dock) { w.frameGeometryChanged.connect(areas); areas(); } }" in script
    assert "workspace.windowAdded.connect(w => { adopt(w, true); dock(w); });" in script
    assert "if (now !== said) { said = now; send({kind: 'areas', screens: screens}); }" in script


def test_no_value_escapes_into_the_scripts():
    for bad in ("org.kde.KWin", ':1.5"); evil(); ("', ":1.5\n", 15):
        with pytest.raises(kwin.KWinError):
            kwin.watch_js(4242, bad, TITLES)
    for bad in ("4242", True, 1, 7.0):
        with pytest.raises(kwin.KWinError):
            kwin.watch_js(bad, ":1.5", TITLES)
    for bad in ("0", True, 7.0, None):
        with pytest.raises(kwin.KWinError):
            kwin.place_js(4242, bad, 0, (10, 10), "Window avatar")
    for bad in ([], [""], [None], ""):
        with pytest.raises(kwin.KWinError):
            kwin.watch_js(4242, ":1.5", bad)
    with pytest.raises(kwin.KWinError):
        kwin.place_js(4242, 0, 0, (10,), "Window avatar")
    # A quote in a title stays inside its JSON string.
    assert 'titles = ["a\\"); evil(); (\\""]' in kwin.place_js(4242, 0, 0, (1, 1), 'a"); evil(); ("')


def test_a_placement_moves_the_window_now_and_whenever_it_maps(tmp_path):
    run = FakeRun()
    session = kwin.Session(TITLES, run=run, script_dir=str(tmp_path))
    assert session.place(4242, 1500, 40, (320, 400), "Window toast") is True
    assert [method(c) for c in run.calls] == [
        "org.kde.kwin.Scripting.unloadScript", "org.kde.kwin.Scripting.unloadScript",
        "org.kde.kwin.Scripting.loadScript", "org.kde.kwin.Scripting.start"]
    assert run.calls[0][-1] == "pronis-window-place-1"  # one name per title: the stack's never drops the avatar's
    assert run.calls[1][-1] == "hai-window-place-1"  # the id an older window loaded it under, once unloaded
    script = pathlib.Path(run.calls[2][-2]).read_text()
    assert "w.frameGeometry = {x: 1500, y: 40, width: 320, height: 400};" in script
    assert "workspace.windowAdded.connect(put);" in script


def test_reports_fill_the_cache_the_placement_reads():
    session = kwin.Session(TITLES)
    assert session.geometry(4242, "Window avatar") is None
    assert session.take('{"kind": "frame", "title": "Window avatar", "frame": [1400, 40, 200, 300]}')[0] == "frame"
    assert session.geometry(4242, "Window avatar") == (1400, 40, 200, 300)
    session.take('{"kind": "frame", "title": "Window avatar", "frame": null}')
    assert session.geometry(4242, "Window avatar") is None
    assert session.workarea((0, 0, 1536, 960)) is None
    assert session.take('{"kind": "areas", "screens": [{"geometry": [0, 0, 1536, 960],'
                        ' "area": [0, 0, 1536, 916]}]}')[0] == "areas"
    assert session.workarea((0, 0, 1536, 960)) == (0, 0, 1536, 916)
    assert session.workarea((1536, 0, 1920, 1080)) is None
    for bad in ("", "[]", '{"kind": "frame", "title": "x", "frame": [1, 2]}',
                '{"kind": "frame", "title": "x", "frame": [1, 2, 3, "4"]}', '{"kind": "other"}'):
        with pytest.raises(kwin.KWinError):
            session.take(bad)


def test_the_owner_is_in_the_window_only_while_kwin_says_so_and_the_screen_is_unlocked():
    """The page's own `document.hasFocus()` said no while he typed there, and his pastes were refused (2026-12-29)."""
    changes = []
    session = kwin.Session(TITLES, on_change=changes.append)
    assert not session.is_in("Window avatar")  # nothing said yet
    assert session.take('{"kind": "active", "title": "Window avatar"}') == ("active", "Window avatar")
    assert session.is_in("Window avatar") and not session.is_in("Window toast")
    session.lock(True)
    assert not session.is_in("Window avatar")
    session.lock(False)
    assert session.is_in("Window avatar")
    assert changes == [("active", "Window avatar")] * 2  # the lock and the unlock are both passed on
    session.take('{"kind": "active", "title": null}')
    assert not session.is_in("Window avatar")


def test_a_report_from_anyone_but_kwin_is_ignored():
    changes = []
    session = kwin.Session(TITLES, on_change=changes.append)
    session.kwin_owner = ":1.3"

    class Params:
        def unpack(self):
            return ('{"kind": "frame", "title": "Window avatar", "frame": [0, 0, 9, 9]}',)

    class Invocation:
        def return_value(self, _value):
            pass

    session._on_call(None, ":1.99", "", "", "Report", Params(), Invocation())
    assert changes == [] and session.frames == {}
    session._on_call(None, ":1.3", "", "", "Report", Params(), Invocation())
    assert changes == [("frame", "Window avatar", (0, 0, 9, 9))] and session.frames == {"Window avatar": (0, 0, 9, 9)}

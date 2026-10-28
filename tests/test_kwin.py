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
        "org.kde.kwin.Scripting.unloadScript", "org.kde.kwin.Scripting.loadScript",
        "org.kde.kwin.Script.run"]
    assert run.calls[2][run.calls[2].index("--object-path") + 1] == "/Scripting/Script7"
    script = pathlib.Path(run.calls[1][-2]).read_text()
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

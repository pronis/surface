"""The window's file names: `window.py`, `voice-toggle`, `window-toggle`, and the one start path the unit uses."""

from __future__ import annotations

import importlib.util
import os
import pathlib
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
WINDOW = REPO / "window"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.path.insert(0, str(WINDOW))  # as a script run has it
    spec.loader.exec_module(module)
    return module


def python(code, cwd, window_first=True):
    """`code` run in a fresh interpreter whose cwd is `cwd`, with window/ on sys.path as a script run has it."""
    prefix = f"import sys; sys.path.insert({0 if window_first else 'len(sys.path)'}, {str(WINDOW)!r});"
    return subprocess.run([sys.executable, "-I", "-c", prefix + code], cwd=cwd, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("window_first", [True, False])
def test_window_py_wins_over_the_window_folder_whatever_the_path_order(window_first):
    # From the repository root, `window` is also the folder `window/` (a namespace package): the file must win.
    done = python("import window; print(window.__file__, hasattr(window, 'main'))", REPO, window_first)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [str(WINDOW / "window.py"), "True"]


def test_the_file_run_as_a_script_runs_the_real_main():
    # `--help` is answered by main()'s own argument parser, so the unit's start path reaching it proves it starts the real window.
    done = subprocess.run([sys.executable, str(WINDOW / "window.py"), "--help"], cwd="/", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "--summon-key" in done.stdout and "--voice-key" in done.stdout


def test_the_window_binds_the_toggle_scripts_under_neutral_names():
    shared = load("shared_toggles", WINDOW / "shared.py")
    for toggle, script in {shared.VOICE_TOGGLE: "voice-toggle", shared.SUMMON_TOGGLE: "window-toggle"}.items():
        assert toggle.script == script and toggle.desktop_id == f"{script}.desktop"
        assert os.access(WINDOW / toggle.script, os.X_OK)
        assert "HAI" not in toggle.name + toggle.description  # a sidecar never spells the product's name


def test_a_box_that_ran_the_old_window_ends_with_one_holder_per_key_on_the_new_names(tmp_path):
    shared = load("shared_f4e2", WINDOW / "shared.py")
    kde = load("kde_f4e", WINDOW / "kde.py")
    sys.path.insert(0, str(REPO / "tests"))
    from test_kde import FakeAccel  # noqa: E402

    keys = {shared.VOICE_TOGGLE: ("F10", 0x01000039), shared.SUMMON_TOGGLE: ("SUPER + F10", 0x10000000 | 0x01000039)}
    held = {qt: [(t.old_desktop_id, "_launch")] for t, (_, qt) in keys.items()}
    fake = FakeAccel(held)
    for toggle, (key, _) in keys.items():
        (tmp_path / toggle.old_desktop_id).write_text(kde._desktop_text(str(WINDOW / toggle.old_script), toggle.old_name))
        kde.bind(key, str(WINDOW / toggle.script), toggle.name, toggle.desktop_id, run=fake, apps_dir=tmp_path,
                 legacy=kde.Retired(toggle.old_desktop_id, str(WINDOW / toggle.old_script), toggle.old_name))
    assert {qt: fake.held[qt] for _, qt in keys.values()} == {qt: [(t.desktop_id, "_launch")] for t, (_, qt) in keys.items()}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["voice-toggle.desktop", "window-toggle.desktop"]

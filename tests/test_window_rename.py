"""The window's file names after the F4e rename: `window.py`, `voice-toggle`, `window-toggle`.

The unit still starts `window/hai_window.py` by path on a box that pulled this repository before the root,
and a compositor binding or a `.desktop` file written earlier still runs `hai-voice-toggle` and
`hai-window-toggle`, so each old name stays, one line long, until R7.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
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


def test_the_old_module_name_carries_the_real_modules_names_when_imported():
    done = python("import hai_window, window; print(hai_window.main is window.main, hai_window.TOAST_TITLE == window.TOAST_TITLE)", REPO)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["True", "True"]


def test_the_old_file_loaded_by_path_exposes_the_real_names():
    # selftest.py loads it this way, under its own module name.
    old = load("hai_window", WINDOW / "hai_window.py")
    assert callable(old.main) and old.TOAST_TITLE and old.top_right((0, 0, 1280, 900), (320, 320), 24) == (936, 24)


@pytest.mark.parametrize("script", ["window.py", "hai_window.py"])
def test_each_file_run_as_a_script_runs_the_real_main(script):
    # `--help` is answered by main()'s own argument parser, so the old path reaching it proves it starts the real window.
    done = subprocess.run([sys.executable, str(WINDOW / script), "--help"], cwd="/", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "--summon-key" in done.stdout and "--voice-key" in done.stdout


@pytest.mark.parametrize("old, new", [("hai-voice-toggle", "voice-toggle"), ("hai-window-toggle", "window-toggle")])
def test_an_old_toggle_runs_the_new_one_beside_it_with_its_arguments(tmp_path, old, new):
    for name in (old, new):
        assert os.access(WINDOW / name, os.X_OK), name
    # The real shim next to a stub for the real script, reached through a symlink as a launcher may hold it.
    shutil.copy(WINDOW / old, tmp_path / old)
    stub = tmp_path / new
    stub.write_text('#!/bin/sh\necho "ran $0 $*"\n')
    stub.chmod(0o755)
    link = tmp_path / "elsewhere"
    link.symlink_to(tmp_path / old)
    for path in (tmp_path / old, link):
        done = subprocess.run([str(path), "a", "b"], capture_output=True, text=True, timeout=10)
        assert done.returncode == 0 and done.stdout.strip() == f"ran {tmp_path / new} a b", done


@pytest.mark.parametrize("old", ["hai-voice-toggle", "hai-window-toggle"])
def test_an_old_toggle_is_a_one_line_shim(old):
    lines = [line for line in (WINDOW / old).read_text().splitlines() if line.strip() and not line.startswith("#")]
    assert len(lines) <= 2 and lines[-1].startswith("exec "), lines


def test_the_window_binds_the_new_scripts_and_retires_exactly_the_old_ones():
    shared = load("shared_f4e", WINDOW / "shared.py")
    for toggle, (script, old) in {shared.VOICE_TOGGLE: ("voice-toggle", "hai-voice-toggle"),
                                  shared.SUMMON_TOGGLE: ("window-toggle", "hai-window-toggle")}.items():
        assert (toggle.script, toggle.old_script) == (script, old)
        assert toggle.desktop_id == f"{script}.desktop" and toggle.old_desktop_id == f"{old}.desktop"
        assert (WINDOW / toggle.script).is_file() and (WINDOW / toggle.old_script).is_file()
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

"""A moved folder is read at the spelling the box has, per file, at each use (rename plan F9a, F9b)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from surface import pick_path

ROOT = Path(__file__).resolve().parents[1]


def test_window_copy_matches_the_package_copy():
    def body(p: str) -> str:
        t = (ROOT / p).read_text()
        return re.split(r"\n\n\n(?=\S)", t[t.index("def pick("):])[0].rstrip()

    assert body("window/pick_path.py") == body("src/surface/pick_path.py")


def test_pick_covers_only_old_only_new_both_and_neither(tmp_path):
    new, old = tmp_path / "new", tmp_path / "old"
    assert pick_path.pick(new, old) == new  # neither: a fresh box
    old.write_text("x")
    assert pick_path.pick(new, old) == old  # only old: pulled, not yet moved
    new.write_text("y")
    assert pick_path.pick(new, old) == new  # both
    old.unlink()
    assert pick_path.pick(new, old) == new  # only new


def test_a_link_counts_as_existing_even_when_dangling(tmp_path):
    new, old = tmp_path / "new", tmp_path / "old"
    old.write_text("x")
    new.symlink_to(tmp_path / "nowhere")
    assert pick_path.pick(new, old) == new


def test_the_pick_is_made_at_each_call(tmp_path):
    new, old = tmp_path / "new", tmp_path / "old"
    old.write_text("x")
    assert pick_path.pick(new, old) == old
    os.rename(old, new)  # setup moves it while the process runs
    assert pick_path.pick(new, old) == new


def test_state_file_follows_the_file_not_the_folder(tmp_path, monkeypatch):
    """`~/.local/state/pronis/surface` already exists with `model.json`; `sessions.db` is still in the old folder."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    (tmp_path / "pronis/surface").mkdir(parents=True)
    (tmp_path / "pronis/surface/model.json").write_text("{}")
    (tmp_path / "hai-surface").mkdir()
    (tmp_path / "hai-surface/sessions.db").write_text("")
    assert pick_path.state_file("surface", "model.json") == tmp_path / "pronis/surface/model.json"
    assert pick_path.state_file("surface", "sessions.db") == tmp_path / "hai-surface/sessions.db"
    assert pick_path.state_file("surface", "silenced.json") == tmp_path / "pronis/surface/silenced.json"


def test_shared_dir_takes_the_new_folder_when_it_exists(tmp_path):
    assert pick_path.shared_dir(tmp_path) == tmp_path / ".pronis-shared"
    (tmp_path / ".hai-shared").mkdir()
    assert pick_path.shared_dir(tmp_path) == tmp_path / ".hai-shared"
    (tmp_path / ".pronis-shared").mkdir()
    assert pick_path.shared_dir(tmp_path) == tmp_path / ".pronis-shared"


def _window_pick():
    import importlib.util
    spec = importlib.util.spec_from_file_location("window_pick_path", ROOT / "window" / "pick_path.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_window_class_is_pronis_only_once_setup_wrote_its_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    window = _window_pick()
    assert window.program_name() == "hai-window"  # pulled, setup not run: the owner's KWin rule still matches this
    marker = tmp_path / "pronis" / "migrated-2"
    marker.parent.mkdir()
    marker.write_text("")
    assert window.program_name() == "pronis"


def test_the_window_keeps_the_folders_holding_the_token_until_they_are_moved(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    window = _window_pick()
    share, cache = tmp_path / "share", tmp_path / "cache"
    assert window.window_dirs() == (share / "pronis/window", cache / "pronis/window")  # fresh box
    (share / "hai-window/localstorage").mkdir(parents=True)
    (cache / "hai-window").mkdir(parents=True)
    assert window.window_dirs() == (share / "hai-window", cache / "hai-window")  # the login lives here
    (share / "pronis/window").mkdir(parents=True)
    assert window.window_dirs() == (share / "pronis/window", cache / "hai-window")  # per folder

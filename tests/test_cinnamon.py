"""The Cinnamon summon key, against a fake gsettings.

`window/cinnamon.py` is a script-directory module, loaded by path like
`test_hypr.py` loads `hypr.py`. What is graded is what gsettings is asked to
write: the entry, and a `custom-list` change Cinnamon rebinds on.
"""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess

import pytest

SPEC = importlib.util.spec_from_file_location(
    "cinnamon", pathlib.Path(__file__).resolve().parents[1] / "window" / "cinnamon.py"
)
cinnamon = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cinnamon)

ENTRY = f"{cinnamon.ENTRY_SCHEMA}:{cinnamon.ENTRY_PATH}"


class FakeGSettings:
    """A dconf in a dict, answering `get`, `set` and `writable` the way gsettings prints."""

    def __init__(self, store=None, schema=True):
        self.store = dict(store or {})
        self.schema = schema
        self.sets = []

    def __call__(self, argv, **kwargs):
        assert argv[0] == "gsettings"
        verb, schema, key, *value = argv[1:]
        if not self.schema:
            return subprocess.CompletedProcess(argv, 1, "", f"No such schema “{schema}”")
        if verb == "set":
            self.store[(schema, key)] = value[0]
            self.sets.append((key, value[0]))
            return subprocess.CompletedProcess(argv, 0, "", "")
        default = "@as []" if key in ("custom-list", "binding") else "''"
        out = "true" if verb == "writable" else self.store.get((schema, key), default)
        return subprocess.CompletedProcess(argv, 0, out + "\n", "")


@pytest.mark.parametrize("key,want", [
    ("SUPER + F10", "<Super>F10"),
    ("F9", "F9"),
    ("CTRL + SHIFT + h", "<Control><Shift>h"),
])
def test_accelerator(key, want):
    assert cinnamon.accelerator(key) == want


def test_accelerator_refuses_unknown_modifier():
    with pytest.raises(cinnamon.CinnamonError):
        cinnamon.accelerator("HYPER + F10")


def test_first_bind_writes_entry_and_appends_to_list():
    fake = FakeGSettings({(cinnamon.LIST_SCHEMA, "custom-list"): "['custom0']"})
    cinnamon.bind("SUPER + F10", "/x/window-toggle", "Toggle", run=fake)
    assert fake.store[(ENTRY, "binding")] == "['<Super>F10']"
    assert fake.store[(ENTRY, "command")] == "'/x/window-toggle'"
    assert fake.sets[-1] == ("custom-list", "['custom0', 'custom-pronis-window']")


def test_unchanged_entry_writes_nothing():
    fake = FakeGSettings()
    cinnamon.bind("SUPER + F10", "/x/t", "Toggle", run=fake)
    fake.sets.clear()
    cinnamon.bind("SUPER + F10", "/x/t", "Toggle", run=fake)
    assert fake.sets == []


def test_changed_key_takes_entry_out_of_list_and_back():
    """Cinnamon reads an entry only when custom-list changes."""
    fake = FakeGSettings()
    cinnamon.bind("SUPER + F10", "/x/t", "Toggle", run=fake)
    fake.sets.clear()
    cinnamon.bind("F9", "/x/t", "Toggle", run=fake)
    lists = [v for k, v in fake.sets if k == "custom-list"]
    assert lists == ["[]", "['custom-pronis-window']"]


def test_inactive_without_the_schema():
    assert cinnamon.active(run=FakeGSettings(schema=False)) is False
    assert cinnamon.active(run=FakeGSettings()) is (cinnamon.shutil.which("gsettings") is not None)


def test_the_renamed_toggle_replaces_the_command_of_the_entry_an_older_window_wrote():
    fake = FakeGSettings()
    cinnamon.bind("SUPER + F10", "/x/window-toggle", "Hide or show the window", run=fake)
    cinnamon.bind("SUPER + F10", "/x/window-toggle", "Hide or show the window", run=fake)
    assert fake.store[(ENTRY, "command")] == "'/x/window-toggle'"
    assert fake.store[(cinnamon.LIST_SCHEMA, "custom-list")].count("custom-pronis-window") == 1


def test_the_entry_an_older_window_listed_under_its_old_id_is_dropped_once():
    fake = FakeGSettings({(cinnamon.LIST_SCHEMA, "custom-list"): "['custom0', 'custom-hai-window']"})
    cinnamon.bind("SUPER + F10", "/x/t", "Toggle", run=fake)
    assert fake.store[(cinnamon.LIST_SCHEMA, "custom-list")] == "['custom0', 'custom-pronis-window']"
    fake.sets.clear()
    cinnamon.bind("SUPER + F10", "/x/t", "Toggle", run=fake)
    assert fake.sets == []

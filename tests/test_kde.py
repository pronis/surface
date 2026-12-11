"""The KDE Plasma 6 keys, against a fake kglobalaccel.

`window/kde.py` is a script-directory module, loaded by path like `test_cinnamon.py`
loads `cinnamon.py`. What is graded is the `.desktop` file written and what
kglobalaccel is asked: a dead khotkeys holder freed, anyone else's key refused.
The GVariant text the fake prints is what `gdbus call` printed on Plasma 6.6.6.
"""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess

import pytest

SPEC = importlib.util.spec_from_file_location(
    "kde", pathlib.Path(__file__).resolve().parents[1] / "window" / "kde.py"
)
kde = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(kde)

F10 = 0x01000039


class FakeAccel:
    """kglobalaccel as {key: [(component, action)]}, answering through `gdbus call`. Like the real one, it
    ignores `setForeignShortcutKeys` for an action it does not know: one it loaded (a holder here) or one
    `doRegister` named; `unregister` forgets it (2026-12-08: F9/F10 ended bound to nothing)."""

    def __init__(self, held=None):
        self.held = {k: list(v) for k, v in (held or {}).items()}
        self.known = {h for v in self.held.values() for h in v}
        self.calls = []

    def __call__(self, argv, **kwargs):
        if argv[0] != "gdbus":
            return subprocess.CompletedProcess(argv, 0, "", "")
        method = argv[argv.index("--method") + 1].rsplit(".", 1)[1]
        args = argv[argv.index("--method") + 2:]
        self.calls.append((method, args))
        out = "()"
        if method == "getGlobalShortcutsByKey":
            rows = ", ".join(
                f"('{a}', 'x', '{c}', 'y', 'default', 'Default Context', [{args[0]}], @ai [])"
                for c, a in self.held.get(int(args[0]), []))
            out = f"([{rows}],)" if rows else "(@a(ssssssaiai) [],)"
        elif method == "unregister":
            for k, v in self.held.items():
                self.held[k] = [h for h in v if h != (args[0], args[1])]
            self.known.discard((args[0], args[1]))
            out = "(true,)"
        elif method == "doRegister":
            self.known.add(tuple(eval(args[0])[:2]))  # noqa: S307 - the module's own repr of a list
        elif method == "setForeignShortcutKeys":
            component = eval(args[0])[0]  # noqa: S307 - the module's own repr of a list
            if (component, "_launch") not in self.known:
                return subprocess.CompletedProcess(argv, 0, "()\n", "")
            self.held.setdefault(int(args[1].split("[")[2].split(",")[0]), []).append(
                (component, "_launch"))
        return subprocess.CompletedProcess(argv, 0, out + "\n", "")


@pytest.mark.parametrize("key,want", [
    ("F10", F10),
    ("SUPER + F10", 0x10000000 | F10),
    ("CTRL + SHIFT + h", 0x04000000 | 0x02000000 | ord("H")),
])
def test_qt_key(key, want):
    assert kde.qt_key(key) == want


@pytest.mark.parametrize("key", ["HYPER + F10", "F99", "Return", ""])
def test_qt_key_refuses(key):
    with pytest.raises(kde.KdeError):
        kde.qt_key(key)


def test_a_dead_khotkeys_entry_is_freed_and_the_key_bound(tmp_path):
    fake = FakeAccel({F10: [("khotkeys", "{ba3d}")]})
    kde.bind("F10", "/x/hai voice", "Voice toggle", "voice-toggle.desktop",
             run=fake, apps_dir=tmp_path)
    assert fake.held[F10] == [("voice-toggle.desktop", "_launch")]
    assert ("unregister", ["khotkeys", "{ba3d}"]) in fake.calls
    text = (tmp_path / "voice-toggle.desktop").read_text()
    assert 'Exec="/x/hai voice"\n' in text
    assert "X-KDE-GlobalAccel-CommandShortcut=true" in text


def test_an_existing_binding_asks_nothing_more(tmp_path):
    fake = FakeAccel({F10: [("voice-toggle.desktop", "_launch")]})
    kde.bind("F10", "/x/t", "HAI", "voice-toggle.desktop", run=fake, apps_dir=tmp_path)
    assert [m for m, _ in fake.calls] == ["getGlobalShortcutsByKey"]


def test_a_key_another_app_holds_is_refused_not_taken(tmp_path):
    fake = FakeAccel({F10: [("org.kde.spectacle.desktop", "_launch")]})
    with pytest.raises(kde.KdeError, match="spectacle"):
        kde.bind("F10", "/x/t", "HAI", "voice-toggle.desktop", run=fake, apps_dir=tmp_path)
    assert fake.held[F10] == [("org.kde.spectacle.desktop", "_launch")]


def test_a_bind_kglobalaccel_does_not_take_is_an_error(tmp_path):
    class Deaf(FakeAccel):
        def __call__(self, argv, **kwargs):
            if "org.kde.KGlobalAccel.setForeignShortcutKeys" in argv:
                return subprocess.CompletedProcess(argv, 0, "()\n", "")
            return super().__call__(argv, **kwargs)

    with pytest.raises(kde.KdeError, match="did not take"):
        kde.bind("F10", "/x/t", "HAI", "voice-toggle.desktop", run=Deaf(), apps_dir=tmp_path)


def test_a_slow_kbuildsycoca6_is_a_kde_error_not_a_crash(tmp_path, monkeypatch):
    # The window catches KdeError only: a TimeoutExpired ended it before it mapped (gate, 2026-11-24).
    monkeypatch.setattr(kde.shutil, "which", lambda _: "/usr/bin/kbuildsycoca6")
    fake = FakeAccel()

    def slow(argv, **kwargs):
        if argv[0] == "kbuildsycoca6":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return fake(argv, **kwargs)

    with pytest.raises(kde.KdeError, match="kbuildsycoca6"):
        kde.bind("F10", "/x/t", "HAI", "voice-toggle.desktop", run=slow, apps_dir=tmp_path)
    assert fake.calls == []


def test_inactive_without_kglobalaccel(monkeypatch):
    monkeypatch.setattr(kde.shutil, "which", lambda _: "/usr/bin/gdbus")
    gone = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "ServiceUnknown")  # noqa: E731
    assert kde.active(gone) is False


@pytest.mark.parametrize("owned, want", [("(true,)", True), ("(false,)", False)])
def test_active_asks_the_bus_and_never_starts_kglobalaccel(monkeypatch, owned, want):
    # A call to kglobalaccel itself D-Bus-activates it outside Plasma; only the bus is asked.
    monkeypatch.setattr(kde.shutil, "which", lambda _: "/usr/bin/gdbus")
    asked = []

    def bus(argv, **kw):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, owned + "\n", "")

    assert kde.active(bus) is want
    assert [a[a.index("--dest") + 1] for a in asked] == ["org.freedesktop.DBus"]
    assert asked[0][-2:] == ["org.freedesktop.DBus.NameHasOwner", "org.kde.kglobalaccel"]


class FakeKwinKeyboard:
    """KWin's /VirtualKeyboard; `will` is what `willShowOnActive` printed on Plasma 6.6.7."""

    def __init__(self, will="(true,)", code=0):
        self.will, self.code, self.methods = will, code, []

    def __call__(self, argv, **kwargs):
        assert argv[argv.index("--dest") + 1] == "org.kde.KWin"
        assert argv[argv.index("--object-path") + 1] == "/VirtualKeyboard"
        self.methods.append(argv[argv.index("--method") + 1])
        out = self.will if self.methods[-1].endswith("willShowOnActive") else "()"
        return subprocess.CompletedProcess(argv, self.code, out + "\n", "ServiceUnknown" if self.code else "")


def test_the_keyboard_is_forced_open_after_a_touch():
    fake = FakeKwinKeyboard("(true,)")
    assert kde.show_keyboard(fake) is True
    assert fake.methods == ["org.kde.kwin.VirtualKeyboard.willShowOnActive",
                            "org.kde.kwin.VirtualKeyboard.forceActivate"]


def test_a_mouse_click_or_a_disabled_keyboard_opens_nothing():
    fake = FakeKwinKeyboard("(false,)")
    assert kde.show_keyboard(fake) is False
    assert fake.methods == ["org.kde.kwin.VirtualKeyboard.willShowOnActive"]


def test_off_plasma_the_keyboard_is_quietly_not_asked():
    fake = FakeKwinKeyboard(code=1)
    assert kde.show_keyboard(fake) is False
    assert len(fake.methods) == 1


@pytest.mark.parametrize("answer,code,want", [
    ("(true,)", 0, True),     # what ksmserver printed mid-logout on Plasma 6, 2026-11-27
    ("(false,)", 0, False),
    ("", 1, False),           # no ksmserver: off Plasma, or the session already gone
])
def test_logging_out_reads_ksmserver(answer, code, want):
    # KWin asks every window to close at logout and waits two minutes for any that
    # refuses; the window lets the close through only while this says True.
    asked = []

    def bus(argv, **kw):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, code, answer + "\n", "no such name")

    assert kde.logging_out(bus) is want
    assert asked[0][asked[0].index("--dest") + 1] == "org.kde.ksmserver"
    assert asked[0][-1] == "org.kde.KSMServerInterface.isShuttingDown"


def test_logging_out_is_false_when_gdbus_hangs():
    def hung(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

    assert kde.logging_out(hung) is False


# The rename of the toggle scripts (F4e): a box whose window ran the old code holds its key under the old
# component `hai-voice-toggle.desktop`, which the new start moves to `voice-toggle.desktop`.
OLD = kde.Retired("hai-voice-toggle.desktop", "/x/hai-voice-toggle", "HAI voice toggle")
NEW = ("F10", "/x/voice-toggle", "Voice toggle", "voice-toggle.desktop")


def old_file(apps):
    path = apps / OLD.desktop_id
    path.write_text(kde._desktop_text(OLD.command, OLD.name))
    return path


def test_a_key_the_old_component_holds_moves_to_the_new_one_with_no_second_holder(tmp_path):
    fake = FakeAccel({F10: [(OLD.desktop_id, "_launch")]})
    gone = old_file(tmp_path)
    kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    assert fake.held[F10] == [("voice-toggle.desktop", "_launch")]
    assert ("unregister", [OLD.desktop_id, "_launch"]) in fake.calls
    assert not gone.exists()
    assert (tmp_path / "voice-toggle.desktop").is_file()


def test_the_key_is_never_released_before_the_new_component_can_take_it(tmp_path):
    class Deaf(FakeAccel):
        def __call__(self, argv, **kwargs):
            if "org.kde.KGlobalAccel.setForeignShortcutKeys" in argv and argv[-2].startswith("['voice-toggle.desktop'"):
                return subprocess.CompletedProcess(argv, 0, "()\n", "")
            return super().__call__(argv, **kwargs)

    fake = Deaf({F10: [(OLD.desktop_id, "_launch")]})
    old_file(tmp_path)
    with pytest.raises(kde.KdeError, match="did not take"):
        kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    assert fake.held[F10] == [(OLD.desktop_id, "_launch")]  # handed back: the key still works
    assert (tmp_path / OLD.desktop_id).is_file()


def test_a_fresh_box_gets_only_the_new_names(tmp_path):
    fake = FakeAccel()
    kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    assert fake.held[F10] == [("voice-toggle.desktop", "_launch")]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["voice-toggle.desktop"]
    assert not any(m == "unregister" for m, _ in fake.calls)


def test_a_second_start_changes_nothing(tmp_path):
    fake = FakeAccel({F10: [(OLD.desktop_id, "_launch")]})
    old_file(tmp_path)
    kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    fake.calls.clear()
    before = {p.name: p.read_text() for p in tmp_path.iterdir()}
    kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    assert [m for m, _ in fake.calls] == ["getGlobalShortcutsByKey"]
    assert {p.name: p.read_text() for p in tmp_path.iterdir()} == before


def test_a_box_holding_both_components_keeps_only_the_new_one(tmp_path):
    fake = FakeAccel({F10: [(OLD.desktop_id, "_launch"), ("voice-toggle.desktop", "_launch")]})
    old_file(tmp_path)
    kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    assert fake.held[F10] == [("voice-toggle.desktop", "_launch")]


def test_an_old_file_someone_else_wrote_is_left_and_only_the_shortcut_moves(tmp_path):
    fake = FakeAccel({F10: [(OLD.desktop_id, "_launch")]})
    theirs = tmp_path / OLD.desktop_id
    theirs.write_text("[Desktop Entry]\nType=Application\nName=Mine\nExec=\"/home/me/x\"\n")
    kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    assert fake.held[F10] == [("voice-toggle.desktop", "_launch")]
    assert "Name=Mine" in theirs.read_text()


def test_an_old_file_naming_another_checkouts_script_is_still_ours_to_remove(tmp_path):
    # The Exec path is wherever the window that wrote it lived; what makes the file ours is the text
    # `_desktop_text` writes for the old script's name and display name.
    fake = FakeAccel({F10: [(OLD.desktop_id, "_launch")]})
    path = tmp_path / OLD.desktop_id
    path.write_text(kde._desktop_text("/home/someone/old checkout/window/hai-voice-toggle", OLD.name))
    kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    assert not path.exists()


def test_a_third_party_holder_is_refused_and_the_old_component_left_alone(tmp_path):
    fake = FakeAccel({F10: [(OLD.desktop_id, "_launch"), ("org.kde.spectacle.desktop", "_launch")]})
    old_file(tmp_path)
    with pytest.raises(kde.KdeError, match="spectacle"):
        kde.bind(*NEW, run=fake, apps_dir=tmp_path, legacy=OLD)
    assert (OLD.desktop_id, "_launch") in fake.held[F10]
    assert (tmp_path / OLD.desktop_id).is_file()


def test_the_new_name_alone_and_the_old_name_alone_both_still_bind(tmp_path):
    only_new = FakeAccel({F10: [("voice-toggle.desktop", "_launch")]})
    kde.bind(*NEW, run=only_new, apps_dir=tmp_path, legacy=OLD)
    assert [m for m, _ in only_new.calls] == ["getGlobalShortcutsByKey"]
    only_old = FakeAccel({F10: [(OLD.desktop_id, "_launch")]})
    kde.bind(*NEW, run=only_old, apps_dir=tmp_path, legacy=OLD)
    assert only_old.held[F10] == [("voice-toggle.desktop", "_launch")]

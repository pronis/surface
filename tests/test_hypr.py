"""The Hyprland placement backend, against a fake hyprctl.

`window/hypr.py` is a script-directory module like `window.py`, loaded by
path for the same reason (see test_window.py). Nothing here starts a
compositor: what is graded is the Lua the module builds, how it reads an
answer back, and that a window Hyprland has not mapped yet reports as pending
rather than as a failure.
"""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess

import pytest

SPEC = importlib.util.spec_from_file_location(
    "hypr", pathlib.Path(__file__).resolve().parents[1] / "window" / "hypr.py"
)
hypr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hypr)


class FakeRun:
    """Stands in for subprocess.run, recording the Lua it was handed."""

    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr
        self.calls = []

    def __call__(self, cmd, **_kwargs):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


def test_active_needs_a_running_compositor_not_just_a_desktop_name(monkeypatch):
    monkeypatch.setattr(hypr.shutil, "which", lambda _name: "/usr/bin/hyprctl")
    assert hypr.active({"HYPRLAND_INSTANCE_SIGNATURE": "abc"})
    # XDG_CURRENT_DESKTOP is inherited by anything started from the session and
    # survives into places the compositor cannot be reached from.
    assert not hypr.active({"XDG_CURRENT_DESKTOP": "Hyprland"})


def test_active_is_false_without_hyprctl(monkeypatch):
    monkeypatch.setattr(hypr.shutil, "which", lambda _name: None)
    assert not hypr.active({"HYPRLAND_INSTANCE_SIGNATURE": "abc"})


def test_workarea_subtracts_the_reserved_zone_and_scales_down():
    # 1920x1080 at scale 1.25 is 1536x864 logical; the Lua does that division,
    # so what is graded here is that its four integers survive the round trip.
    run = FakeRun(stdout="0 40 1536 824\n")
    assert hypr.workarea(run=run) == (0, 40, 1536, 824)
    assert "hl.get_active_monitor()" in run.calls[0][-1]


def test_a_timeout_is_told_from_a_refusal_so_placement_can_ask_again():
    def wedged(cmd, **_):
        raise subprocess.TimeoutExpired(cmd, 3)

    for call in (lambda: hypr.workarea(run=wedged), lambda: hypr.geometry(1, "t", run=wedged)):
        with pytest.raises(hypr.HyprTimeout):
            call()
    assert issubclass(hypr.HyprTimeout, hypr.HyprError)  # every old handler still catches it
    with pytest.raises(hypr.HyprError) as refused:
        hypr.workarea(run=FakeRun(stdout="error: no monitor"))
    assert not isinstance(refused.value, hypr.HyprTimeout)


def test_a_monitor_index_picks_that_monitor_one_based_in_lua():
    run = FakeRun(stdout="1536 0 1536 864")
    hypr.workarea(1, run=run)
    assert "hl.get_monitors()[2]" in run.calls[0][-1]


def test_a_monitor_that_is_not_there_is_an_error_not_a_zero_area():
    with pytest.raises(hypr.HyprError):
        hypr.workarea(run=FakeRun(stdout="none"))
    # A monitor whose reserved zones swallow it whole would otherwise anchor
    # the window at a negative coordinate, i.e. off screen.
    with pytest.raises(hypr.HyprError):
        hypr.workarea(run=FakeRun(stdout="0 0 0 864"))


def test_place_reports_pending_until_the_compositor_maps_the_window():
    assert hypr.place(42, 10, 20, run=FakeRun(stdout="pending")) is False


def test_place_confirms_the_window_is_both_floating_and_pinned():
    assert hypr.place(42, 10, 20, (320, 320), run=FakeRun(stdout="floating pinned")) is True


def test_a_window_that_stayed_tiled_is_a_failure_not_a_success():
    # Pinned-but-tiled is what a Hyprland that refused the float dispatch
    # leaves behind, and it would sit in the layout instead of over it.
    with pytest.raises(hypr.HyprError):
        hypr.place(42, 10, 20, run=FakeRun(stdout="tiled pinned"))


def test_a_hyprctl_error_is_raised_not_parsed():
    with pytest.raises(hypr.HyprError):
        hypr.lua("return 1", run=FakeRun(stdout="error: no such window"))
    with pytest.raises(hypr.HyprError):
        hypr.lua("return 1", run=FakeRun(returncode=1, stderr="Couldn't connect to socket"))


def test_hyprctl_missing_entirely_is_a_hypr_error():
    def explode(*_args, **_kwargs):
        raise FileNotFoundError("hyprctl")

    with pytest.raises(hypr.HyprError):
        hypr.lua("return 1", run=explode)


def test_the_placement_names_the_window_by_pid_and_carries_the_size():
    run = FakeRun(stdout="floating pinned")
    hypr.place(4242, 1192, 24, (320, 320), run=run)
    code = run.calls[0][-1]
    # The *targeted* window, not just some mention of the pid later on: a title
    # selector would match a second avatar window, and there is no other way to
    # tell two of them apart.
    assert "if c.pid == 4242 then return c end" in code
    assert "local w = find() " in code
    assert "x = 1192, y = 24" in code
    assert "hl.dsp.window.resize({x = 320, y = 320" in code
    assert "'noborder'" in code


def test_the_placement_asks_for_every_property_the_x11_hints_cover():
    # float+pin is the _NET_WM_STATE_ABOVE equivalent, and dropping either one
    # leaves the avatar in the tiling layout or stuck on one workspace.
    code = hypr._place_lua(1, 0, 0, None)
    assert "hl.dsp.window.float({action = 'set'" in code
    assert "hl.dsp.window.pin({action = 'set'" in code


def test_the_layout_dispatches_are_guarded_on_the_state_they_ask_for():
    # `action = 'set'` toggles in Hyprland 0.56.2, so an unguarded placement
    # undoes the one before it: the second call — the one that grows the orb
    # into the dashboard — tiled the window back into the layout and unpinned
    # it, which is an avatar sharing the screen instead of sitting over it.
    code = hypr._place_lua(1, 0, 0, None)
    assert "if not w.floating then hl.dispatch(hl.dsp.window.float(" in code
    assert "if not w.pinned then hl.dispatch(hl.dsp.window.pin(" in code
    # The handle is re-read after each one: the window that just changed
    # layout is not the object the dispatch was handed.
    assert code.count("find()") == 6  # the definition, then five reads


def test_the_placement_leaves_its_own_fullscreen_before_pinning():
    # Hyprland pins no fullscreen window: leaving F11 re-placed the cockpit
    # while it was still fullscreen, and it came back unpinned.
    code = hypr._place_lua(1, 0, 0, None)
    leave = "if w.fullscreen == 2 then hl.dispatch(hl.dsp.window.fullscreen({mode = 'fullscreen'"
    assert leave in code
    assert code.index(leave) < code.index("hl.dsp.window.pin(")


def test_unpin_is_guarded_and_names_the_avatar_by_pid_and_title():
    # Hyprland ignores a pinned window's fullscreen request: F11 did nothing on
    # the cockpit until it was unpinned (2026-11-23). `pin` toggles, so the
    # dispatch only runs on a pinned window.
    run = FakeRun(stdout="ok")
    assert hypr.unpin(4242, "HAI OS avatar", run=run) is True
    code = run.calls[0][-1]
    assert "c.pid == 4242 and string.sub(c.title or '', -13) == 'HAI OS avatar'" in code
    assert "if w.pinned then hl.dispatch(hl.dsp.window.pin(" in code
    # Before the map there is no window to unpin: the caller retries, as for `place`.
    assert hypr.unpin(4242, "HAI OS avatar", run=FakeRun(stdout="pending")) is False


def test_the_blur_opt_out_is_a_rule_and_names_the_class():
    # `set_prop` takes 'noblur'/'no_blur' without complaining and does nothing
    # with either; a window rule is the only form Hyprland acts on. Without it
    # the compositor fills the transparent avatar with a blurred copy of the
    # desktop and it reads as an opaque grey square.
    run = FakeRun(stdout="ok")
    hypr.no_blur("hai-window", run=run)
    code = run.calls[0][-1]
    assert code.startswith("hl.window_rule(")
    assert "class = 'hai-window'" in code
    assert "no_blur = true" in code
    # One field only: Hyprland drops a whole rule that carries a name it does
    # not know, silently, and the blur comes back.
    assert code.count("=") == 3


def test_the_avatar_maps_without_taking_focus():
    # Under Omarchy's `on_focus_under_fullscreen = 1` a window mapped with
    # focus over a fullscreen video takes the fullscreen: the avatar, restarted
    # mid-video, filled the screen. One field, as with the blur rule.
    run = FakeRun(stdout="ok")
    hypr.no_initial_focus("hai-window", run=run)
    code = run.calls[0][-1]
    assert code.startswith("hl.window_rule(")
    assert "class = 'hai-window'" in code
    assert "no_initial_focus = true" in code
    assert code.count("=") == 3


def test_a_class_that_could_carry_lua_is_refused():
    run = FakeRun(stdout="ok")
    with pytest.raises(hypr.HyprError):
        hypr.no_blur("x'} ) os.execute('rm -rf /", run=run)
    assert run.calls == []


def test_the_voice_key_is_bound_in_the_compositor_and_only_once():
    # The page's own F10 handler only hears the key while a hai window has
    # focus. On Hyprland nothing else ever bound it, so the key did nothing
    # from anywhere else — which is where it is wanted.
    run = FakeRun(stdout="ok")
    hypr.bind("F10", "/opt/hai/window/voice-toggle", "HAI voice", run=run)
    code = run.calls[0][-1]
    assert "hl.bind('F10', hl.dsp.exec_cmd('/opt/hai/window/voice-toggle')" in code
    assert "description = 'HAI voice'" in code
    # Unbound first: the window binds on every start, and a key bound twice
    # runs the toggle twice — a recording that starts and stops on one press.
    assert code.index("hl.unbind('F10')") < code.index("hl.bind(")


@pytest.mark.parametrize("keys, command", [
    ("F10') os.execute('x", "/opt/hai/window/voice-toggle"),
    ("F10", "true') os.execute('x"),
    ("", "/opt/hai/window/voice-toggle"),
])
def test_a_binding_that_could_carry_lua_or_names_no_key_is_refused(keys, command):
    run = FakeRun(stdout="ok")
    with pytest.raises(hypr.HyprError):
        hypr.bind(keys, command, "HAI voice", run=run)
    assert run.calls == []


def test_the_title_tells_the_avatar_from_the_notification_stack():
    # Both windows belong to one process on Hyprland, so the pid alone matched
    # whichever the compositor listed first — and the avatar's placement could
    # have moved the stack instead of itself.
    code = hypr._place_lua(4242, 0, 0, None, "HAI OS toast")
    assert ("if c.pid == 4242 and string.sub(c.title or '', -12) == 'HAI OS toast'"
            " then return c end") in code
    with pytest.raises(hypr.HyprError):
        hypr._place_lua(4242, 0, 0, None, "x' end os.exit() --")


def test_geometry_reads_the_window_or_none_before_it_maps():
    assert hypr.geometry(42, "HAI OS avatar", run=FakeRun(stdout="1392 24 120 188")) == (
        1392, 24, 120, 188)
    assert hypr.geometry(42, "HAI OS avatar", run=FakeRun(stdout="none")) is None


def test_the_popup_rule_floats_pins_and_never_focuses_by_exact_title():
    # Both titles: the stack maps as "HAI OS asks" when a question is the
    # first thing in it, and a static rule only sees the title it maps with.
    run = FakeRun(stdout="ok")
    hypr.popup_rule("HAI OS toast", "HAI OS asks", run=run)
    code = run.calls[0][-1]
    assert "title = '^(' .. 'HAI OS toast' .. '|' .. 'HAI OS asks' .. ')$'" in code
    for field in ("float = true", "pin = true", "no_initial_focus = true"):
        assert field in code


def _client(pid, title, monitor, workspace, fullscreen=0):
    return {"pid": pid, "title": title, "monitor": monitor,
            "workspace": {"id": workspace}, "fullscreen": fullscreen}


def test_another_window_fullscreen_on_the_visible_workspace_covers_that_monitor():
    monitors = [{"id": 0, "activeWorkspace": {"id": 2}}, {"id": 1, "activeWorkspace": {"id": 5}}]
    clients = [_client(42, "HAI OS avatar", 0, 2), _client(7, "mpv", 0, 2, fullscreen=2)]
    assert hypr.covering(clients, monitors, 42, "HAI OS avatar") == (0, {0})


def test_the_avatar_is_found_while_its_title_names_a_project():
    monitors = [{"id": 0, "activeWorkspace": {"id": 2}}]
    clients = [_client(42, "hai-os : claude — HAI OS avatar", 0, 2)]
    assert hypr.covering(clients, monitors, 42, "HAI OS avatar") == (0, set())
    toast = [_client(42, "HAI OS toast", 0, 2)]
    assert hypr.covering(toast, monitors, 42, "HAI OS avatar") == (None, set())


def test_maximize_a_hidden_workspace_and_our_own_f11_cover_nothing():
    monitors = [{"id": 0, "activeWorkspace": {"id": 2}}]
    clients = [
        _client(42, "HAI OS avatar", 0, 2, fullscreen=2),  # the cockpit's own F11
        _client(7, "browser", 0, 2, fullscreen=1),  # maximized, not fullscreen
        _client(8, "mpv", 0, 3, fullscreen=2),  # fullscreen, but off screen
    ]
    assert hypr.covering(clients, monitors, 42, "HAI OS avatar") == (0, set())


def test_an_unmapped_avatar_has_no_monitor_of_its_own():
    assert hypr.covering([], [{"id": 0, "activeWorkspace": {"id": 1}}], 42, "HAI OS avatar") == (
        None, set())


def test_a_card_click_unfullscreens_only_what_covers_the_orbs_monitor():
    monitors = [{"id": 0, "activeWorkspace": {"id": 2}}, {"id": 1, "activeWorkspace": {"id": 5}}]
    clients = [
        {**_client(42, "HAI OS avatar", 0, 2, fullscreen=2), "address": "0x1"},  # our own F11
        {**_client(7, "mpv", 0, 2, fullscreen=2), "address": "0xa7"},
        {**_client(8, "browser", 0, 2, fullscreen=1), "address": "0xb8"},  # maximized
        {**_client(9, "mpv", 1, 5, fullscreen=2), "address": "0xc9"},  # the other monitor
    ]
    assert hypr.fullscreen_over(clients, monitors, 42, 0) == ["0xa7"]
    code = hypr._leave_fullscreen_lua(["0xa7"])
    assert "['0xa7'] = true" in code
    # `fullscreen` toggles: unguarded, a window already out of it would go back in.
    assert "c.fullscreen == 2 then hl.dispatch(hl.dsp.window.fullscreen(" in code


def test_leave_fullscreen_refuses_an_address_that_is_not_one():
    with pytest.raises(hypr.HyprError):
        hypr._leave_fullscreen_lua(["0xa7'] = true} os.exit() --"])


def test_a_card_click_focuses_the_nearest_sender_that_owns_a_window():
    # notify-send -> hook shell -> claude -> alacritty: the terminal's window, not the hook's.
    run = FakeRun(stdout="focused")
    assert hypr.focus_nearest([900, 800, 700, 600], run=run) is True
    code = run.calls[0][-1]
    assert "[900] = 0, [800] = 1, [700] = 2, [600] = 3" in code
    assert "if r and r < at then best, at = c, r end" in code
    # No process in the chain owns a window: the caller opens the cockpit instead.
    assert hypr.focus_nearest([900], run=FakeRun(stdout="none")) is False
    nothing = FakeRun()
    assert hypr.focus_nearest([], run=nothing) is False
    assert nothing.calls == []


def test_focus_nearest_refuses_a_pid_that_is_not_one():
    for bad in ("1] = 0} os.exit() --", True, 1, 0):
        with pytest.raises(hypr.HyprError):
            hypr._focus_lua([900, bad])


def test_the_renamed_toggle_replaces_the_binding_an_older_window_made():
    # The compositor still holds the old script's binding until the new window starts; its first bind unbinds
    # the key, so the key runs one script, the new one, never both (F4e).
    run = FakeRun(stdout="ok")
    hypr.bind("SUPER + F10", "/opt/window/hai-window-toggle", "Hide or show HAI OS", run=run)
    hypr.bind("SUPER + F10", "/opt/window/window-toggle", "Hide or show the window", run=run)
    new = run.calls[-1][-1]
    assert new.startswith("hl.unbind('SUPER + F10') hl.bind('SUPER + F10', hl.dsp.exec_cmd('/opt/window/window-toggle')")
    assert "hai-window-toggle" not in new

"""The window's anchoring math, the one part of it that runs without a display.

`window/window.py` is a script, not a package module, and it imports gi
lazily so this test works on a box with no GTK at all.
"""

import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time

import pytest

SPEC = importlib.util.spec_from_file_location(
    "window_mod", pathlib.Path(__file__).resolve().parents[1] / "window" / "window.py"
)
window_mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(window_mod)
import shared  # noqa: E402  (window/ is on sys.path once window_mod is loaded)


def test_top_right_of_a_single_screen():
    assert window_mod.top_right((0, 0, 1280, 900), (320, 320), 24) == (936, 24)


def test_anchors_inside_the_work_area_not_the_monitor():
    # A panel at the top of the screen shrinks the work area; the window follows.
    assert window_mod.top_right((0, 40, 1920, 1040), (320, 320), 16) == (1584, 56)


def test_follows_a_monitor_to_the_right_of_the_primary():
    assert window_mod.top_right((1920, 0, 2560, 1440), (400, 400), 20) == (4060, 20)


def test_oversized_window_still_lands_on_the_monitor():
    assert window_mod.top_right((0, 0, 300, 200), (320, 320), 24) == (0, 0)


def test_a_dragged_window_keeps_the_corner_it_was_dropped_at():
    """The inset is the whole placement: growing keeps that corner.

    Re-deriving a position from the toolkit's idea of the current size is what
    walked the window across the screen on every resize (2026-09-09).
    """
    dropped = (200, 300)  # 200px in from the right, 300px down from the top
    assert window_mod.anchored((0, 0, 1920, 1200), (150, 150), dropped) == (1570, 300)
    # Grown into the cockpit at the same anchor: the right edge has not moved.
    assert window_mod.anchored((0, 0, 1920, 1200), (340, 360), dropped) == (1380, 300)
    assert 1380 + 340 == 1570 + 150


def test_a_window_dragged_off_an_edge_still_lands_on_the_monitor():
    # Dropped past the right edge, so the inset is negative; and past the
    # bottom, so the top offset is larger than the area can hold.
    assert window_mod.anchored((0, 0, 1280, 900), (320, 320), (-90, 40)) == (960, 40)
    assert window_mod.anchored((0, 0, 1280, 900), (320, 320), (24, 4000)) == (936, 580)


def test_the_dashboard_is_wider_than_the_area_it_is_anchored_in():
    # 1280 window, 1280 work area: the margin cannot be honoured, and the
    # window goes to the origin rather than off the left edge.
    assert window_mod.anchored((0, 0, 1280, 900), (1280, 800), (24, 24)) == (0, 24)


def test_a_toast_beside_the_top_right_orb_goes_on_its_left():
    assert window_mod.beside((0, 0, 1920, 1200), (1576, 24, 320, 280), 300, 12) == 1264


def test_a_toast_beside_an_orb_dragged_left_goes_on_its_right():
    assert window_mod.beside((0, 0, 1920, 1200), (24, 24, 320, 280), 300, 12) == 356


def test_a_toast_follows_the_room_on_a_second_monitor():
    # 400px of room on the left, 1200 on the right: the right has more.
    assert window_mod.beside((1920, 0, 1920, 1200), (2320, 0, 320, 280), 300, 12) == 2652


def test_a_toast_with_no_room_either_side_stays_on_the_area():
    assert window_mod.beside((0, 0, 500, 400), (100, 0, 320, 280), 300, 12) == 0


def test_a_toast_is_level_with_the_ring_where_it_fits():
    # The orb at the top right (1746, 24), 150 wide: the ring's centre is 60 below its top.
    assert shared.level_with((0, 0, 1920, 1080), (1746, 24, 150, 209), 88) == 40


def test_a_toast_taller_than_the_room_above_the_ring_starts_at_the_top():
    assert shared.level_with((0, 0, 1920, 1080), (1746, 24, 150, 209), 400) == 0


def test_a_toast_beside_a_low_orb_stays_above_the_bottom_edge():
    assert shared.level_with((0, 0, 1920, 1080), (1746, 1000, 150, 209), 300) == 780


def test_parse_size():
    assert window_mod.parse_size("320x240") == (320, 240)
    assert window_mod.parse_size("300X300") == (300, 300)
    # "auto" is not a size yet: it is resolved once there is a monitor to
    # measure, which argparse has no way of knowing about.
    assert window_mod.parse_size("auto") is None


def test_the_idle_orb_is_the_same_share_of_every_screen():
    """Width over 12.8 in logical pixels — the owner's ratio, 2026-09-08, and
    2026-09-28's "same proportion, not the same px".

    The window is exactly the orb's width; the height is the face at its own
    ratio plus the dock, a fixed strip: type does not get bigger with the panel.
    """
    strip = window_mod.DOCK_STRIP
    def closed(orb):
        return orb, round(orb * window_mod.FACE_RATIO) + strip

    # 1920x1080 at Hyprland's 1.25 is a 1536 desktop: 120, not the 180 that
    # GTK's rounded-up scale of 2 made of it.
    assert window_mod.idle_size(1536) == closed(120)
    assert window_mod.idle_size(1920) == closed(150) == (150, 109 + strip)
    assert window_mod.idle_size(3840) == closed(300)
    # Clamped at both ends; a width of 0 is a display that has not answered.
    assert window_mod.idle_size(800) == closed(100)
    assert window_mod.idle_size(7680) == closed(300)
    assert window_mod.idle_size(0) == closed(100)


def test_defaults_survive_argparse():
    args = window_mod.parse_args([])
    assert args.size is None, "the default idle size is the panel's, not a constant"
    assert args.margin == 24
    assert args.url.endswith("/avatar/index.html")


def test_the_cockpit_is_the_server_root_beside_the_avatar():
    # `pronis-cockpit.service` serves `cockpit/` as the document root and reaches
    # the avatar through the `cockpit/avatar` symlink, so the page one level up
    # from the avatar is the cockpit. Deriving `/cockpit/index.html` instead
    # 404s against every server this project actually starts.
    assert (
        window_mod.derive_cockpit_url("http://127.0.0.1:18704/avatar/index.html")
        == "http://127.0.0.1:18704/index.html"
    )
    assert (
        window_mod.derive_cockpit_url("http://127.0.0.1:18704/avatar/rive/index.html")
        == "http://127.0.0.1:18704/index.html"
    )
    # A query string on the avatar page is not carried over to the cockpit.
    assert (
        window_mod.derive_cockpit_url("http://h/avatar/index.html?state=speaking")
        == "http://h/index.html"
    )


def test_a_url_that_is_not_an_avatar_page_derives_nothing():
    assert window_mod.derive_cockpit_url("http://127.0.0.1:18704/") is None


def test_the_token_reaches_the_page_as_a_script_not_in_the_url():
    # WebKit names the URL a page loaded with as the source of each console
    # line the window writes to the journal, so `?token=` put the token there.
    script = window_mod.token_script('ab"c', ["http://127.0.0.1:18704"])
    assert script == ('if (["http://127.0.0.1:18704"].includes(location.origin)) '
                      'window.pronisToken = window.haiToken = "ab\\"c";')


def test_no_token_hands_the_page_nothing():
    # An empty token would sign the socket in as nobody over a good stored one.
    assert window_mod.token_script("", ["http://127.0.0.1:18704"]) is None


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_token_script_assigns_only_on_an_exact_origin():
    # The URL pattern ignores ports, so the script is what keeps another loopback
    # port (a page the cockpit navigated to, a dev server) from reading the token.
    script = window_mod.token_script("t0k", ["http://127.0.0.1:18704"])

    def pronisToken(origin):
        js = (f"var location = {{origin: {origin!r}}}, window = {{}}; {script}; "
              "console.log(window.pronisToken)")
        return subprocess.run(["node", "-e", js], capture_output=True, text=True).stdout.strip()

    assert pronisToken("http://127.0.0.1:18704") == "t0k"
    assert pronisToken("http://127.0.0.1:9999") == "undefined"
    assert pronisToken("http://127.0.0.1") == "undefined"
    assert pronisToken("https://127.0.0.1:18704") == "undefined"


def test_a_raising_main_loop_callback_is_logged_and_its_source_kept(capsys):
    def boom():
        raise RuntimeError("summon failed")

    assert window_mod.guarded(boom, True)() is True  # SIGUSR1's source stays installed
    assert window_mod.guarded(boom, False)() is False  # a timer still fires once only
    assert "summon failed" in capsys.readouterr().err
    assert window_mod.guarded(lambda: None, True)() is True


def test_a_burst_of_events_queues_one_main_loop_call():
    queued, ran = [], []
    request = window_mod.coalesced(queued.append, lambda: ran.append(1) or False)
    for _ in range(50):  # a workspace switch
        request()
    assert len(queued) == 1
    assert queued[0]() is False and ran == [1]  # the idle source's value passes through
    request()  # an event after the work started queues the next one
    assert len(queued) == 2


def test_a_git_failure_is_not_a_moved_head():
    assert window_mod.head_moved("b" * 40, "a" * 40)
    assert not window_mod.head_moved("a" * 40, "a" * 40)
    assert not window_mod.head_moved("", "a" * 40)  # a timeout must not reload the cockpit
    # A page loaded while its version could not be read is not stale once one is read: it adopts it.
    assert not window_mod.head_moved("b" * 40, "")
    loaded = {"orb": "", "cockpit": "a" * 40}
    window_mod.adopt_version(loaded, "")
    assert loaded == {"orb": "", "cockpit": "a" * 40}
    window_mod.adopt_version(loaded, "b" * 40)
    assert loaded == {"orb": "b" * 40, "cockpit": "a" * 40}


def test_an_origin_is_spelled_as_a_page_s_location_origin():
    assert window_mod.own_origin("http://127.0.0.1:18704/avatar/index.html?x=1") == "http://127.0.0.1:18704"
    assert window_mod.own_origin("http://Example.org:80/") == "http://example.org"
    assert window_mod.own_origin("https://x.org:443/") == "https://x.org"
    assert window_mod.own_origin("http://[::1]:8000/") == "http://[::1]:8000"
    for uri in ("about:blank", "", None, "file:///etc/passwd", "http://x:notaport/"):
        assert window_mod.own_origin(uri) is None, uri


def test_the_orb_and_cockpit_views_stay_on_the_window_s_own_origins():
    own = {"http://127.0.0.1:18704"}
    verdict = lambda uri: window_mod.navigation_verdict(uri, own)  # noqa: E731
    # the cockpit reloaded onto a terminal or Messages, its docs reader's srcdoc, an error page
    for uri in ("http://127.0.0.1:18704/index.html?terminal=t1", "http://127.0.0.1:18704/",
                "about:blank", "about:srcdoc", "blob:http://127.0.0.1:18704/abc"):
        assert verdict(uri) == "allow", uri
    # another port of the same host is another origin: it would get the handler and the mic
    assert verdict("http://127.0.0.1:9999/") == "external"
    assert verdict("https://evil.example/") == "external"
    assert verdict("obsidian://open?vault=v") == "external"
    for uri in ("file:///etc/passwd", "javascript:alert(1)", "data:text/html,x", "smb://h/s",
                "", None):
        assert verdict(uri) == "block", uri


def test_the_token_goes_only_to_the_window_s_own_hosts():
    assert window_mod.own_pages(
        "http://127.0.0.1:18704/avatar/index.html", "http://127.0.0.1:18704/index.html", None,
    ) == ["http://127.0.0.1/*"]


def test_an_unreadable_token_file_reads_as_no_token(tmp_path, capsys):
    assert window_mod.read_token(str(tmp_path / "nope")) == ""
    assert "will not connect" in capsys.readouterr().err


def test_the_token_is_read_off_the_file_it_is_written_to(tmp_path):
    path = tmp_path / "token"
    path.write_text("shared-local-token\n", encoding="utf-8")
    assert window_mod.read_token(str(path)) == "shared-local-token"


def test_the_window_presents_the_cockpit_token_not_the_gateway_s(tmp_path):
    """The page this window opens holds its token in a URL and then in
    localStorage. Handing it the gateway's secret there would put the one
    principal allowed to drive the cloud escalation lane into the most exposed
    place any of these secrets lives."""
    (tmp_path / "tokens").mkdir()
    (tmp_path / "tokens" / "cockpit").write_text("cockpit-secret\n", encoding="utf-8")
    (tmp_path / "tokens" / "gateway").write_text("gateway-secret\n", encoding="utf-8")
    legacy = tmp_path / "token"
    legacy.write_text("gateway-secret\n", encoding="utf-8")

    chosen = window_mod.default_token_file(str(tmp_path / "tokens"), str(legacy))

    assert window_mod.read_token(chosen) == "cockpit-secret"


def test_a_box_with_no_token_store_still_gets_the_shared_file(tmp_path):
    """Before `install.sh` mints the set there is only the one shared secret,
    which every caller already presents. Falling back keeps that box opening a
    working cockpit instead of failing on a directory that does not exist yet."""
    legacy = tmp_path / "token"
    legacy.write_text("shared-local-token\n", encoding="utf-8")

    chosen = window_mod.default_token_file(str(tmp_path / "tokens"), str(legacy))

    assert chosen == str(legacy)
    assert window_mod.read_token(chosen) == "shared-local-token"


# -- Phase 5: the resize grip's saved size -----------------------------------


def test_a_saved_size_reads_back_what_was_written(tmp_path):
    path = tmp_path / "state" / "window.json"  # a directory that does not exist yet

    window_mod.write_window_size((1400, 900), path=str(path))

    assert window_mod.read_window_size(path=str(path)) == (1400, 900)


def test_a_size_dragged_on_the_laptop_fits_the_tv(tmp_path):
    # 2026-11-15: dragged at 2880x1661 on the 1.875 panel, the cockpit opened past a
    # 1920x1080 TV at 1.35 (XWayland window pixels are device pixels).
    path = tmp_path / "window.json"
    window_mod.write_window_size((2880, 1661), path=str(path), scale=1.875)
    saved = window_mod.read_window_size(path=str(path))
    scale = window_mod.read_window_scale(path=str(path))

    assert scale == 1.875
    assert window_mod.fitted_size(saved, scale, 1.125, (1920, 1080)) == (1728, 997)
    assert window_mod.fitted_size(saved, scale, 1.35, (1920, 1036)) == (1920, 1036)
    assert window_mod.fitted_size(saved, scale, 1.875, (2880, 1800)) == (2880, 1661)


def test_a_size_saved_without_its_scale_is_taken_as_it_stands(tmp_path):
    path = tmp_path / "window.json"
    path.write_text('{"width": 1400, "height": 900, "scale": true}', encoding="utf-8")

    assert window_mod.read_window_scale(path=str(path)) is None
    assert window_mod.fitted_size((1400, 900), None, 1.35, (1920, 1080)) == (1400, 900)


def test_a_size_dragged_on_the_laptop_keeps_its_share_and_shape_on_the_tv(tmp_path):
    # 2026-12-25: the cockpit dragged on the laptop opened as a small window in the TV's
    # corner. Saved as a share of the screen's width and its own aspect, it takes the same
    # part of any screen, shrunk whole (never squashed) where the screen is too short.
    path = tmp_path / "window.json"
    shared.write_window_size((768, 600), path=str(path), share=768 / 1536)
    share = shared.read_window_share(path=str(path))

    assert share == 0.5
    assert shared.shared_size((768, 600), share, (1707, 960)) == (854, 667)
    assert shared.shared_size((768, 600), share, (1536, 960)) == (768, 600)
    assert shared.shared_size((768, 600), share, (2560, 960)) == (1229, 960)
    assert shared.shared_size((1400, 900), None, (1707, 960)) is None


def test_a_share_outside_zero_to_one_reads_as_none(tmp_path):
    path = tmp_path / "window.json"
    for bad in ("0", "1.5", "true", '"half"'):
        path.write_text(f'{{"width": 1400, "height": 900, "share": {bad}}}', encoding="utf-8")
        assert shared.read_window_share(path=str(path)) is None, bad


def test_a_dragged_corner_keeps_its_place_on_another_screen():
    """The inset from the top right, dragged on one screen, is the same share of another."""
    assert shared.shared_inset((16, 16), None, (1707, 960)) == (16, 16)
    assert shared.shared_inset((16, 16), (0.25, 0.1), (1707, 960)) == (427, 96)


def test_a_missing_state_file_reads_as_no_saved_size(tmp_path, capsys):
    # The ordinary case on a box where the grip has never been dragged: this
    # must not stop the window opening, so it comes back as None rather than
    # raising. Silent, unlike a corrupt file below — a box's very first run
    # is not a warning.
    assert window_mod.read_window_size(path=str(tmp_path / "nope.json")) is None
    assert capsys.readouterr().err == ""


def test_a_corrupt_state_file_reads_as_no_saved_size(tmp_path, capsys):
    path = tmp_path / "window.json"
    path.write_text("{not json", encoding="utf-8")

    assert window_mod.read_window_size(path=str(path)) is None
    assert "not a saved window size" in capsys.readouterr().err


def test_a_state_file_missing_a_dimension_reads_as_no_saved_size(tmp_path, capsys):
    path = tmp_path / "window.json"
    path.write_text('{"width": 1400}', encoding="utf-8")

    assert window_mod.read_window_size(path=str(path)) is None
    assert "not a saved window size" in capsys.readouterr().err


def test_a_non_positive_saved_size_is_rejected(tmp_path, capsys):
    # A size of 0 or less is not a window anyone could see; trusting it would
    # hand `--dashboard-size` a value `parse_size`'s own callers never produce.
    path = tmp_path / "window.json"
    path.write_text('{"width": 0, "height": 800}', encoding="utf-8")

    assert window_mod.read_window_size(path=str(path)) is None
    assert "non-positive size" in capsys.readouterr().err


def test_default_dashboard_size_prefers_the_env_over_the_saved_size(tmp_path):
    path = tmp_path / "window.json"
    window_mod.write_window_size((1400, 900), path=str(path))

    assert window_mod.default_dashboard_size(
        lambda k: "1600x1000" if k == "PRONIS_WINDOW_DASHBOARD_SIZE" else None, path=str(path)
    ) == "1600x1000"


def test_default_dashboard_size_falls_back_to_the_saved_size(tmp_path):
    path = tmp_path / "window.json"
    window_mod.write_window_size((1400, 900), path=str(path))

    assert window_mod.default_dashboard_size(lambda _k: None, path=str(path)) == "1400x900"


def test_default_dashboard_size_falls_back_to_the_shipped_constant(tmp_path):
    # Neither an env override nor a save yet — the box's very first run.
    assert (
        window_mod.default_dashboard_size(lambda _k: None, path=str(tmp_path / "nope.json"))
        == "1280x800"
    )


def test_a_dock_that_fits_its_strip_leaves_the_closed_window_alone():
    # 280 closed = a 180 face plus the 100 strip; a card needing less than the
    # strip must not shrink the window under the layout it was drawn for.
    assert window_mod.dock_height(280, 60) == 280


def test_a_card_taller_than_the_strip_grows_the_closed_window():
    assert window_mod.dock_height(280, 240) == 180 + 240


def test_a_dock_asking_for_the_screen_is_capped():
    assert window_mod.dock_height(280, 4000) == 180 + window_mod.DOCK_MAX


def test_comfortable_zoom_holds_the_target_width():
    w = window_mod.DASHBOARD_TARGET_WIDTH
    assert window_mod.comfortable_zoom(w, 1.0) == 1.0
    assert window_mod.comfortable_zoom(int(w * 1.5), 1.0) == 1.5


def test_comfortable_zoom_never_shrinks_overzooms_or_divides_by_zero():
    assert window_mod.comfortable_zoom(480, 1.0) == 1.0
    assert window_mod.comfortable_zoom(10_000, 1.0) == window_mod.DASHBOARD_MAX_ZOOM
    assert window_mod.comfortable_zoom(0, 1.0) == 1.0


def test_zoom_reads_the_window_width_in_css_pixels(monkeypatch):
    """Under XWayland at 1.875 a 2880-pixel window is 1536 CSS pixels wide: zoom 1.2,
    not the 2.0 cap the raw device width gave (the cockpit at 768 CSS pixels)."""
    import types
    # The gate's venv has no gi: placement.py needs only the names at import time.
    if importlib.util.find_spec("gi") is None:
        repository = types.ModuleType("gi.repository")
        repository.Gdk = repository.GLib = None
        gi = types.ModuleType("gi")
        gi.repository = repository
        monkeypatch.setitem(sys.modules, "gi", gi)
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.delitem(sys.modules, "placement", raising=False)
    Placement = importlib.import_module("placement").Placement

    levels = []

    class View:
        def set_zoom_level(self, level):
            levels.append(level)

    fake = types.SimpleNamespace(
        css_scale=lambda: 1.875, cockpit_view=View(), cinny={"view": View()},
        set_zoom=None,
    )
    Placement.zoom(fake, 2880)
    assert levels == [1.2, 1.2]

    # A zoom the owner set with Ctrl +/- wins over the default, whatever the width.
    levels.clear()
    fake.set_zoom = 0.9
    Placement.zoom(fake, 2880)
    assert levels == [0.9, 0.9]


def test_only_the_grips_drag_is_remembered_as_the_cockpit_size(monkeypatch):
    """Hyprland shrank the open cockpit to its floor across a lid close and lock, and
    every open after that, a reboot included, came back at 480x320."""
    import types
    if importlib.util.find_spec("gi") is None:
        repository = types.ModuleType("gi.repository")
        repository.Gdk = repository.GLib = None
        gi = types.ModuleType("gi")
        gi.repository = repository
        monkeypatch.setitem(sys.modules, "gi", gi)
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.delitem(sys.modules, "placement", raising=False)
    Placement = importlib.import_module("placement").Placement

    saved = []
    fake = types.SimpleNamespace(
        ui={"level": 1, "full": False, "size": (1886, 1064), "resizing": False},
        args=types.SimpleNamespace(dashboard_size=(1886, 1064), dashboard_scale=1.0, dashboard_share=None),
        css_scale=lambda: 1.0, persist_size_soon=lambda size, _share: saved.append(size), zoom=lambda _w: None,
        workarea=lambda: (0, 38, 2800, 990),
    )
    Placement.on_configure(fake, None, types.SimpleNamespace(width=480, height=320))
    assert fake.ui["size"] == (480, 320)  # the window's real size is still followed
    assert fake.args.dashboard_size == (1886, 1064) and saved == []

    fake.ui["resizing"] = True
    Placement.on_configure(fake, None, types.SimpleNamespace(width=1400, height=900))
    assert fake.args.dashboard_size == (1400, 900) and saved == [(1400, 900)]
    assert fake.args.dashboard_share == 0.5


def test_the_closed_orb_follows_the_screen_it_closes_on(monkeypatch):
    """Started with the TV alone (1920 window pixels wide) the orb was 150 and stayed 150
    back on the 2880 laptop panel, about half its size there (2026-11-24): the size is
    now the screen's at every close, unless the owner gave `--size`."""
    import types
    if importlib.util.find_spec("gi") is None:
        repository = types.ModuleType("gi.repository")
        repository.Gdk = repository.GLib = None
        gi = types.ModuleType("gi")
        gi.repository = repository
        monkeypatch.setitem(sys.modules, "gi", gi)
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.delitem(sys.modules, "placement", raising=False)
    Placement = importlib.import_module("placement").Placement

    screen = {"width": 1920}
    monitor = types.SimpleNamespace(
        get_geometry=lambda: types.SimpleNamespace(width=screen["width"]))
    mini = {"on": False}
    fake = types.SimpleNamespace(
        normal_size=None, css_scale=lambda: 1.875, anchor_monitor=lambda: monitor,
        state=types.SimpleNamespace(small=lambda: mini["on"]),
    )
    assert Placement.closed_size(fake) == shared.idle_size(1920)
    screen["width"] = 2880
    assert Placement.closed_size(fake) == shared.idle_size(2880) != shared.idle_size(1920)
    mini["on"] = True
    assert Placement.closed_size(fake) == shared.mini_size(1.875)
    mini["on"] = False
    fake.normal_size = (200, 180)  # the owner's own --size is never overridden
    assert Placement.closed_size(fake) == (200, 180)


def test_unplugging_the_tv_refits_only_a_closed_orb_that_changed(monkeypatch):
    import types
    if importlib.util.find_spec("gi") is None:
        repository = types.ModuleType("gi.repository")
        repository.Gdk = repository.GLib = None
        gi = types.ModuleType("gi")
        gi.repository = repository
        monkeypatch.setitem(sys.modules, "gi", gi)
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.delitem(sys.modules, "placement", raising=False)
    Placement = importlib.import_module("placement").Placement

    sizes = []
    fake = types.SimpleNamespace(
        ui={"level": 0, "orb": None}, args=types.SimpleNamespace(size=shared.idle_size(1920)),
        closed_size=lambda: shared.idle_size(2880), resize_to=sizes.append,
        state=types.SimpleNamespace(orb_edge=lambda: 1), tell_pages=lambda: None,
    )
    fake.ui["level"] = 1  # the open cockpit keeps its own size
    assert Placement.refit_closed(fake) is False and sizes == []
    fake.ui["level"] = 0
    Placement.refit_closed(fake)
    assert sizes == [shared.idle_size(2880)] and fake.args.size == shared.idle_size(2880)
    Placement.refit_closed(fake)  # nothing changed since: no resize, the dock keeps its height
    assert sizes == [shared.idle_size(2880)]


def test_zoom_steps_like_a_browser_and_stops_at_the_ends():
    step = shared.step_zoom
    assert step(1.0, 1) == 1.1 and step(1.0, -1) == 0.9
    # a default between two steps goes to the nearer one in that direction
    assert step(1.2, 1) == 1.25 and step(1.2, -1) == 1.1
    assert step(shared.ZOOM_STEPS[-1], 1) == shared.ZOOM_STEPS[-1]
    assert step(shared.ZOOM_STEPS[0], -1) == shared.ZOOM_STEPS[0]


def test_the_set_zoom_is_saved_per_box_and_ctrl_0_drops_it(tmp_path):
    path = str(tmp_path / "window.json")
    assert shared.read_window_zoom(path) is None
    window_mod.write_window_size((1400, 900), path=path)
    shared.write_window_zoom(1.25, path)
    assert shared.read_window_zoom(path) == 1.25
    assert window_mod.read_window_size(path=path) == (1400, 900)
    shared.write_window_zoom(None, path)
    assert shared.read_window_zoom(path) is None
    assert "zoom" not in __import__("json").loads((tmp_path / "window.json").read_text())


def test_a_hand_edited_zoom_out_of_range_reads_as_the_default(tmp_path):
    path = tmp_path / "window.json"
    for bad in ('"big"', "true", "0", "40", "null"):
        path.write_text(f'{{"zoom": {bad}}}', encoding="utf-8")
        assert shared.read_window_zoom(str(path)) is None, bad


def test_a_wayland_session_neither_hyprland_nor_kde_goes_through_xwayland(monkeypatch):
    """A native window cannot place itself or stay on top where no script asks the compositor.

    Reported 2026-09-30, after the Plasma 6 upgrade took the X11 session away:
    other windows covered the orb and the cockpit opened off the right edge.
    """
    monkeypatch.setattr(window_mod.kwin.shutil, "which", lambda _name: "/usr/bin/gdbus")
    gnome = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "GNOME"}
    assert window_mod.gdk_backend(gnome) == "x11,wayland"
    # An X11 session and an explicit choice are both left alone.
    assert window_mod.gdk_backend({"DISPLAY": ":0"}) is None
    assert window_mod.gdk_backend({**gnome, "GDK_BACKEND": "wayland"}) is None


def test_kde_keeps_a_native_wayland_window(monkeypatch):
    """KWin scripts place it (`kwin.Session`); through XWayland every frame was a CPU
    copy at the desktop's fractional scale (2026-11-25)."""
    monkeypatch.setattr(window_mod.kwin.shutil, "which", lambda _name: "/usr/bin/gdbus")
    kde = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "KDE"}
    assert window_mod.gdk_backend(kde) is None


def test_a_wayland_session_without_display_yet_waits_for_xwayland():
    """At login the unit can start before Plasma exports DISPLAY and WAYLAND_DISPLAY.

    GTK then found the default `wayland-0` socket on its own and opened a native
    Wayland window: no keep-above, no placement (reported 2026-10-08). Asking for
    x11 alone makes the start fail, and systemd retries with the full environment.
    """
    assert window_mod.gdk_backend({"XDG_SESSION_TYPE": "wayland"}) == "x11"
    assert window_mod.gdk_backend({"WAYLAND_DISPLAY": "wayland-0"}) == "x11"


def test_hyprland_keeps_its_native_wayland_window(monkeypatch):
    monkeypatch.setattr(window_mod.hypr, "active", lambda env=None: True)
    assert window_mod.gdk_backend({"WAYLAND_DISPLAY": "wayland-1"}) is None


def test_only_http_links_leave_the_window_for_the_browser():
    assert window_mod.external_url("https://slack.com/terms") == "https://slack.com/terms"
    assert window_mod.external_url("HTTP://x.org/") == "HTTP://x.org/"
    assert window_mod.external_url("obsidian://open?vault=v&file=Prospects") == (
        "obsidian://open?vault=v&file=Prospects")
    for uri in ("file:///etc/passwd", "javascript:alert(1)", "about:blank", "", None,
                "data:text/html,x", "smb://host/share"):
        assert window_mod.external_url(uri) is None, uri


def test_a_cinny_view_loads_only_a_loopback_http_origin():
    assert window_mod.loopback_base("http://127.0.0.1:18708") == "http://127.0.0.1:18708"
    assert window_mod.loopback_base("http://localhost:18709/x?y=1") == "http://localhost:18709"
    assert window_mod.loopback_base("http://127.0.0.1") == "http://127.0.0.1"
    for refused in ("https://127.0.0.1:18708", "http://example.org:18709", "http://127.0.0.1.evil.test",
                    "file:///etc/passwd", "", None, 18709):
        assert window_mod.loopback_base(refused) is None


def test_the_cinny_base_follows_the_cockpit_url_as_messages_js_does():
    """The view is made at start on the same base messages.js will ask for."""
    assert window_mod.cinny_base(None) == "http://127.0.0.1:18708"
    assert window_mod.cinny_base("http://localhost:1/?cinny=http://localhost:5") == "http://localhost:5"
    assert window_mod.cinny_base("http://x/?cinny=http://evil.example") is None


def _drm(root, cards):
    """A fake /sys with one DRM card per (driver, boot_vga) pair."""
    for i, (driver, vga) in enumerate(cards):
        dev = root / f"devices/pci{i}"
        (root / "bus/pci/drivers" / driver).mkdir(parents=True, exist_ok=True)
        dev.mkdir(parents=True)
        (dev / "driver").symlink_to(root / "bus/pci/drivers" / driver)
        (dev / "boot_vga").write_text(f"{vga}\n")
        (root / "class/drm" / f"card{i}").mkdir(parents=True)
        (root / "class/drm" / f"card{i}" / "device").symlink_to(dev)


def test_mesa_egl_only_when_nvidia_is_beside_another_display_gpu(tmp_path):
    glvnd = tmp_path / "glvnd"
    glvnd.mkdir()
    (glvnd / "10_nvidia.json").write_text("{}")
    (glvnd / "50_mesa.json").write_text("{}")
    hybrid, nvidia_only, intel_only = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    _drm(hybrid, [("i915", 1), ("nvidia", 0)])
    _drm(nvidia_only, [("nvidia", 1)])
    _drm(intel_only, [("i915", 1)])
    found = window_mod.mesa_egl_vendor(hybrid, [tmp_path / "none", glvnd])
    assert found == str(glvnd / "50_mesa.json")
    assert window_mod.mesa_egl_vendor(nvidia_only, [glvnd]) is None
    assert window_mod.mesa_egl_vendor(intel_only, [glvnd]) is None
    assert window_mod.mesa_egl_vendor(hybrid, [tmp_path / "none"]) is None


# Run on the system interpreter: the window runs there, and this venv has no gi.
TOAST_COLOURS = """
import importlib.util, sys
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
spec = importlib.util.spec_from_file_location("hw", sys.argv[1])
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)
for card in (["toast"], ["toast", "light"]):
    for line in ("app", "summary", "body"):
        path = Gtk.WidgetPath()
        path.append_type(Gtk.Box)
        for name in card:
            path.iter_add_class(0, name)
        path.append_type(Gtk.Label)
        path.iter_set_object_name(1, "label")
        path.iter_add_class(1, line)
        ctx = Gtk.StyleContext()
        ctx.set_path(path)
        theme, ours = Gtk.CssProvider(), Gtk.CssProvider()
        theme.load_from_data(b"label:backdrop { color: #d3dae3; }")
        ours.load_from_data(hw.TOAST_CSS)
        ctx.add_provider(theme, Gtk.STYLE_PROVIDER_PRIORITY_THEME)
        ctx.add_provider(ours, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        ctx.set_state(Gtk.StateFlags.BACKDROP)
        print(" ".join(card), line, ctx.get_color(Gtk.StateFlags.BACKDROP).to_string())
"""


# What .conductor-check sets so a software-rendered window never wakes the NVIDIA card;
# a bare env would drop it.
GPU_QUIET = {k: os.environ[k] for k in ("VK_LOADER_DRIVERS_DISABLE",
             "__EGL_VENDOR_LIBRARY_FILENAMES", "GST_REGISTRY") if k in os.environ}


def test_toast_text_keeps_its_own_colour_when_the_popup_is_unfocused():
    """Light cards read pale grey on white (reported 2026-10-14).

    The popup never takes focus, and Breeze-Dark's `label:backdrop` gives every
    label its own colour, which beats the colour a card hands down.
    """
    xvfb = shutil.which("xvfb-run")
    if not xvfb:
        pytest.skip("no xvfb-run: a style context needs a display, never the desktop's")
    python = shutil.which("python3", path="/usr/bin") or sys.executable
    window = pathlib.Path(window_mod.__file__)
    run = subprocess.run([xvfb, "-a", python, "-c", TOAST_COLOURS, str(window)],
                         capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "GDK_BACKEND": "x11", **GPU_QUIET})
    if "No module named 'gi'" in run.stderr:
        pytest.skip("no PyGObject on this box")
    assert run.returncode == 0, run.stderr
    seen = dict(line.rsplit(" ", 1) for line in run.stdout.splitlines())
    assert len(seen) == 6, seen
    assert seen == {
        "toast app": "rgb(143,216,204)",
        "toast summary": "rgb(232,235,238)",
        "toast body": "rgb(232,235,238)",
        "toast light app": "rgb(15,118,110)",
        "toast light summary": "rgb(22,50,74)",
        "toast light body": "rgb(22,50,74)",
    }


def test_window_options_default_off_and_keep_the_saved_size(tmp_path):
    path = str(tmp_path / "window.json")
    assert window_mod.read_window_options(path) == {"mini": False, "full": False}
    window_mod.write_window_size((1400, 900), path=path)
    window_mod.write_window_options({"mini": True}, path)

    assert window_mod.read_window_options(path) == {"mini": True, "full": False}
    assert window_mod.read_window_size(path=path) == (1400, 900)
    window_mod.write_window_size((1300, 800), path=path)
    assert window_mod.read_window_options(path)["mini"] is True


def test_only_a_true_option_is_on(tmp_path):
    path = tmp_path / "window.json"
    path.write_text('{"options": {"mini": "yes", "still": true}}', encoding="utf-8")

    # "still" is the retired option: a saved one loads fine and is dropped
    assert window_mod.read_window_options(str(path)) == {"mini": False, "full": False}


def test_f11_fullscreen_is_saved_beside_the_size(tmp_path):
    path = str(tmp_path / "window.json")
    window_mod.write_window_size((1400, 900), path=path)
    window_mod.write_window_options({"mini": False, "full": True}, path)

    assert window_mod.read_window_options(path)["full"] is True
    assert window_mod.read_window_size(path=path) == (1400, 900)


def test_the_saved_face_reaches_the_page_and_survives_an_options_write(tmp_path):
    path = str(tmp_path / "window.json")
    assert window_mod.face_script(path) is None  # never chosen: the classic face
    (tmp_path / "window.json").write_text('{"face": "axela"}', encoding="utf-8")
    assert window_mod.face_script(path) == 'window.pronisFace = "axela";'
    window_mod.write_window_options({"mini": True}, path)
    window_mod.write_window_size((1400, 900), path=path)
    assert window_mod.face_script(path) == 'window.pronisFace = "axela";'


def test_an_unknown_face_hands_the_page_nothing(tmp_path):
    path = tmp_path / "window.json"
    for face in ('"</script>"', '"Axela"', "true", "null"):
        path.write_text(f'{{"face": {face}}}', encoding="utf-8")
        assert window_mod.face_script(str(path)) is None, face


def test_a_picked_face_is_saved_beside_the_rest_and_an_unknown_one_refused(tmp_path):
    path = tmp_path / "window.json"
    window_mod.write_window_size((1400, 900), path=str(path))
    window_mod.write_window_options({"mini": True}, str(path))
    shared.write_face("lantern", str(path))
    assert shared.read_face(str(path)) == "lantern"
    assert window_mod.read_window_options(str(path))["mini"] is True
    assert window_mod.read_window_size(path=str(path)) == (1400, 900)
    saved = path.read_text(encoding="utf-8")
    for face in ("Axela", "</script>", None, ["axela"]):
        with pytest.raises(ValueError):
            shared.write_face(face, str(path))
    assert path.read_text(encoding="utf-8") == saved


def test_picking_a_face_redraws_both_pages_and_their_next_load(tmp_path, monkeypatch):
    """The window menu's face picker: saved, drawn at once on the orb and the cockpit, and
    the start script swapped, or a reload (restart what changed) brought the old face back."""
    pages = _import_pages(monkeypatch)
    path = str(tmp_path / "window.json")
    monkeypatch.setattr(pages, "write_face", lambda face: shared.write_face(face, path))
    monkeypatch.setattr(pages, "face_script", lambda: shared.face_script(path))
    monkeypatch.setattr(pages, "read_face", lambda: shared.read_face(path))

    class Script:
        new = staticmethod(lambda js, *rest: ("script", js))

    class Enum:
        TOP_FRAME = START = None

    monkeypatch.setattr(pages, "WebKit2", type("WebKit2", (), {
        "UserScript": Script, "UserContentInjectedFrames": Enum, "UserScriptInjectionTime": Enum}))

    class Manager:
        def __init__(self):
            self.scripts = []

        def add_script(self, script):
            self.scripts.append(script)

        def remove_script(self, script):
            self.scripts.remove(script)

    class View:
        def __init__(self):
            self.ran = []

        def run_javascript(self, js, *rest):
            self.ran.append(js)

    page = pages.Pages.__new__(pages.Pages)
    page.token_pages = ["http://127.0.0.1:1/*"]
    page.orb_view, page.cockpit_view = View(), View()
    told = []
    page.tell_pages = lambda: told.append(True)
    managers = [Manager(), Manager()]
    page.face_scripts = dict.fromkeys(managers)
    for manager in managers:
        page.script_face(manager)
    assert [m.scripts for m in managers] == [[], []]  # never chosen: the classic face, no script

    page.set_face("lantern")
    assert shared.read_face(path) == "lantern"
    assert [m.scripts for m in managers] == [[("script", 'window.pronisFace = "lantern";')]] * 2
    assert page.orb_view.ran == page.cockpit_view.ran == [
        'window.pronisSetFace && window.pronisSetFace("lantern")']
    page.set_face("axela")
    assert [m.scripts for m in managers] == [[("script", 'window.pronisFace = "axela";')]] * 2
    assert told == [True, True]


def test_the_mini_orb_is_the_headers_face_at_the_screens_scale():
    assert window_mod.mini_size(1.0) == (51, 41)
    assert window_mod.mini_size(1.5) == (76, 61)


def test_the_tray_item_names_every_property_it_exports():
    tray = _load_tray()
    props = tray.item_properties()
    assert props["Title"] == ("s", shared.NAME) and props["Status"] == ("s", "Active")
    assert props["ItemIsMenu"] == ("b", False)
    declared = set(re.findall(r'<property name="(\w+)"', tray.NODE_XML))
    assert declared and declared == set(props)


def test_the_tray_icon_is_visible_argb_in_every_size():
    tray = _load_tray()
    pixmaps = tray.item_properties()["IconPixmap"][1]
    assert [w for w, _, _ in pixmaps] == list(tray.SIZES)
    for w, h, data in pixmaps:
        assert w == h and len(data) == w * h * 4
        alphas = data[0::4]
        assert alphas[0] == 0 and max(alphas) == 255  # transparent corner, opaque ring
        assert {tuple(data[i + 1:i + 4]) for i in range(0, len(data), 4) if data[i]} == {tray.TEAL}


def _load_tray():
    spec = importlib.util.spec_from_file_location(
        "hai_tray", pathlib.Path(__file__).resolve().parents[1] / "window" / "tray.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Glib:
    def __init__(self):
        self.timers = []

    def timeout_add(self, ms, fn):
        self.timers.append((ms, fn))
        return 7


def test_the_watchdog_pings_systemd_from_the_main_loop_at_half_its_interval(tmp_path):
    import socket
    path = str(tmp_path / "notify")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    listener.bind(path)
    listener.settimeout(2)
    glib = _Glib()
    env = {"NOTIFY_SOCKET": path, "WATCHDOG_USEC": "30000000"}
    assert window_mod.feed_watchdog(glib, env) == 7
    assert listener.recv(64) == b"WATCHDOG=1"  # one at once, before the loop starts
    [(ms, ping)] = glib.timers
    assert ms == 15000
    assert ping() is True  # a GLib source that returns True keeps repeating
    assert listener.recv(64) == b"WATCHDOG=1"
    listener.close()


def test_no_watchdog_without_the_units_environment():
    glib = _Glib()
    assert window_mod.feed_watchdog(glib, {}) is None
    assert window_mod.feed_watchdog(glib, {"NOTIFY_SOCKET": "/x"}) is None
    assert glib.timers == []


def test_the_window_unit_restarts_a_silent_main_loop():
    unit = (pathlib.Path(__file__).resolve().parents[2]
            / "machine" / "boot" / "units" / "pronis-window.service").read_text()
    for line in ("WatchdogSec=30", "WatchdogSignal=SIGKILL", "NotifyAccess=main",
                 "Restart=on-failure"):
        assert re.search(rf"^{line}$", unit, re.M), line


# Which library's handler a signal reaches, after a WebView has started WebKit
# and the window has taken SIGUSR1 for its toggle — the order `main` runs them in.
SIGNAL_OWNERS = r'''
import ctypes, json, signal, sys
import gi
gi.require_version("Gtk", "3.0"); gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, WebKit2
libc = ctypes.CDLL(None)
class Info(ctypes.Structure):
    _fields_ = [("fname", ctypes.c_char_p), ("fbase", ctypes.c_void_p),
                ("sname", ctypes.c_char_p), ("saddr", ctypes.c_void_p)]
def owner(sig):
    act = (ctypes.c_char * 256)()
    libc.sigaction(sig, None, act)
    info = Info()
    libc.dladdr(ctypes.c_void_p(ctypes.c_void_p.from_buffer(act).value or 0), ctypes.byref(info))
    return (info.fname or b"").decode()
WebKit2.WebView()
GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGUSR1, lambda: True)
print(json.dumps({"toggle": owner(signal.SIGUSR1), "gc": owner(int(sys.argv[1]))}))
'''


def _signal_owners(env, gc_signal):
    import json
    if not shutil.which("xvfb-run"):
        pytest.skip("no xvfb-run")
    run = subprocess.run(["xvfb-run", "-a", "/usr/bin/python3", "-c", SIGNAL_OWNERS,
                          str(int(gc_signal))],
                         env=env, capture_output=True, text=True, timeout=60)
    if "ValueError: Namespace WebKit2" in run.stderr:
        pytest.skip("no WebKit2 4.1 typelib")
    # xvfb-run puts stderr on stdout, and some WebKit builds warn after the answer.
    return json.loads(next(line for line in run.stdout.splitlines() if line.startswith("{")))


def test_the_toggle_signal_steals_javascriptcores_gc_signal_by_default():
    # The 2026-10-22 freezes: the GC's thread pause reached the toggle and was
    # never acknowledged. Pins the mechanism the variable below moves away from.
    env = {k: v for k, v in os.environ.items() if k != "JSC_SIGNAL_FOR_GC"}
    env["JSC_SIGNAL_FOR_GC"] = str(int(window_mod.signal.SIGUSR1))
    owners = _signal_owners(env, window_mod.signal.SIGUSR1)
    assert "libglib" in owners["gc"]  # JavaScriptCore's handler is gone


def test_javascriptcore_keeps_its_gc_signal_beside_the_toggle():
    env = {k: v for k, v in os.environ.items() if k != "JSC_SIGNAL_FOR_GC"}
    env["JSC_SIGNAL_FOR_GC"] = str(int(window_mod.JSC_GC_SIGNAL))
    owners = _signal_owners(env, window_mod.JSC_GC_SIGNAL)
    assert window_mod.JSC_GC_SIGNAL != window_mod.signal.SIGUSR1
    assert "libglib" in owners["toggle"]
    assert "libjavascriptcoregtk" in owners["gc"]


def test_main_moves_the_gc_signal_before_webkit_loads():
    source = (pathlib.Path(window_mod.__file__)).read_text()
    body = source[source.index("def main("):]
    assert body.index('"JSC_SIGNAL_FOR_GC"') < body.index("import gi")


def test_the_title_names_the_focused_terminal_for_activitywatch():
    assert window_mod.window_title("pronis : claude") == f"pronis : claude — {shared.TITLE}"
    assert window_mod.window_title("") == shared.TITLE
    # The page's words reach the compositor: no control characters, capped length.
    assert window_mod.window_title("a\x1b]0;x\x07 : b\n") == f"a]0;x : b — {shared.TITLE}"
    assert window_mod.window_title("x" * 500) == "x" * window_mod.PROJECT_MAX + f" — {shared.TITLE}"


def test_a_missing_gstreamer_element_is_a_value_error_the_window_survives():
    # `Gst.ElementFactory.make` answers None without the plugin; the window catches
    # ImportError and ValueError only, and restart-looped on the AttributeError.
    code = """
import sys
sys.path.insert(0, sys.argv[1])
import music
music.Gst.init(None)
real = music.Gst.ElementFactory.make
music.Gst.ElementFactory.make = lambda name, *a: None if name == "spectrum" else real(name, *a)
try:
    music.Music(__import__("pathlib").Path("."), print)
except ValueError as exc:
    print("ValueError", exc)
"""
    window_dir = str(pathlib.Path(__file__).resolve().parent.parent / "window")
    # The gates' shared registry (gpu-quiet.sh): a fresh one rescans every plugin and
    # starts CUDA on a suspended NVIDIA card.
    registry = pathlib.Path(os.environ.get("XDG_CACHE_HOME", "~/.cache")).expanduser()
    env = {**os.environ, "VK_LOADER_DRIVERS_DISABLE": "*nvidia*",
           "GST_REGISTRY": str(registry / "pronis" / "gate" / "gst-registry.bin")}
    run = subprocess.run(["python3", "-c", code, window_dir], capture_output=True, text=True,
                         env=env)
    if "No module named 'gi'" in run.stderr or "Namespace Gst" in run.stderr:
        pytest.skip("GStreamer typelib not installed")
    assert run.stdout.startswith("ValueError"), run.stderr


def test_a_launched_program_gets_a_scope_of_its_own(monkeypatch):
    """A browser in pronis-window.service's cgroup dies with every restart of the unit."""
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemd-run")
    assert window_mod.own_scope(["gio", "open", "https://x.org/"]) == [
        "/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect", "--",
        "gio", "open", "https://x.org/",
    ]
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert window_mod.own_scope(["gio", "open", "https://x.org/"]) == ["gio", "open", "https://x.org/"]


def _import_pages(monkeypatch):
    # The gate's venv has no gi: pages.py needs only the names at import time.
    if importlib.util.find_spec("gi") is None:
        import types
        repository = types.ModuleType("gi.repository")
        repository.Gdk = repository.Gio = repository.GLib = repository.WebKit2 = None
        gi = types.ModuleType("gi")
        gi.repository = repository
        monkeypatch.setitem(sys.modules, "gi", gi)
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.delitem(sys.modules, "pages", raising=False)
    pages = importlib.import_module("pages")
    return pages


def test_an_external_link_opens_through_the_scope(monkeypatch):
    pages = _import_pages(monkeypatch)
    launched = []
    monkeypatch.setattr(pages, "own_scope", lambda argv: ["scope", *argv])
    monkeypatch.setattr(pages.subprocess, "Popen", lambda argv, **kw: launched.append(argv))
    pages.Pages.launch_external(None, "https://x.org/")
    assert launched == [["scope", "gio", "open", "https://x.org/"]]


def test_window_open_goes_to_the_browser(monkeypatch):
    """A calendar reminder's double-click calls `window.open`, which WebKitGTK sends to
    `create`, never to `decide-policy`: unhandled, the link went nowhere."""
    pages = _import_pages(monkeypatch)

    class Action:
        def __init__(self, uri):
            self.uri = uri

        def get_request(self):
            return self

        def get_uri(self):
            return self.uri

    launched = []
    page = pages.Pages.__new__(pages.Pages)
    page.launch_external = launched.append
    assert page.on_create(None, Action("https://meet.google.com/kht-uqwm-ygc")) is None
    page.on_create(None, Action("file:///etc/passwd"))
    assert launched == ["https://meet.google.com/kht-uqwm-ygc", None]


def test_a_talk_id_a_page_hands_the_cockpit_is_one_the_gateway_mints():
    """`open_talk` puts the id in the cockpit's JS: only `talks.py`'s own shape passes."""
    from surface import talks

    assert window_mod.TALK_ID.pattern == talks._ID.pattern
    assert window_mod.TALK_ID.fullmatch("843532e1710b")
    assert not window_mod.TALK_ID.fullmatch('a"); alert(1); ("')


def test_a_toast_is_drawn_light_by_the_key_the_orb_page_sends():
    """The orb page tells the window its mode; `cards.show_toast` reads that same key and value."""
    root = pathlib.Path(__file__).resolve().parents[1]
    page = (root / "avatar" / "index.html").read_text()
    sent = re.search(r"var said = \{(.*?)\};", page, re.S)
    assert sent, "avatar/index.html lost its toast payload"
    assert 'mode: document.documentElement.dataset.mode || ""' in sent.group(1)
    assert 'html[data-mode="light"]' in page
    assert 'said.get("mode") == "light"' in (root / "window" / "cards.py").read_text()


def test_the_page_version_moves_with_any_served_page_file_committed_or_not(tmp_path, monkeypatch):
    def put(rel, text):
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    panels = [str(tmp_path / "prospects/cockpit/prospects.css"), str(tmp_path / "machine/backup/panel.js")]
    put("machine/addons/addons.py", "import json, pathlib\n"
        "print(pathlib.Path(__file__).with_name('panels.json').read_text())\n")
    put("machine/addons/panels.json", json.dumps({"panels": [{"addon": "prospects", "css": panels[0]},
                                                            {"addon": "backup", "js": panels[1], "html": None}]}))
    put("state/snapshot.json", "{}")
    for rel in ("NAME", "surface/cockpit/header.js", "surface/avatar/orb.js", "surface/avatar/rive/face.riv",
                "prospects/cockpit/prospects.css", "machine/backup/panel.js", "prospects/cockpit/notes.txt",
                "prospects/prospect_sources.py", "surface/cockpit/selftest.py", "surface/cockpit/PAGE_FORMAT.md",
                "surface/cockpit/__pycache__/selftest.cpython-312.js", "surface/cockpit/.claude/x.json",
                "surface/cockpit/fixtures/layout-gate.json", "surface/cockpit/header.js.swp",
                "surface/avatar/shots/orb.png", "surface/avatar/rive/body.json", "surface/avatar/state.check.mjs", "surface/avatar/package.json", "surface/avatar/rive/body.next.json"):
        put(rel, "a")
    (tmp_path / "surface/cockpit/data").mkdir()
    (tmp_path / "surface/cockpit/data/snapshot.json").symlink_to(tmp_path / "state/snapshot.json")
    # A symlink loop is no page file and no reason to blank the version.
    (tmp_path / "surface/cockpit/loop.js").symlink_to(tmp_path / "surface/cockpit/loop.js")
    # A folder linked in is not walked: only cockpit/ and avatar/ themselves are the page.
    (tmp_path / "surface/cockpit/linked").symlink_to(tmp_path / "prospects/cockpit")
    surface = tmp_path / "surface"
    version = lambda: shared.page_version(tmp_path, surface)  # noqa: E731
    shared._PANEL_CACHE.clear()
    first = version()
    assert first and version() == first
    # Live state, tests, notes, generated and tool files, an editor's swap file: never page code.
    for rel in ("state/snapshot.json", "surface/cockpit/selftest.py", "surface/cockpit/PAGE_FORMAT.md",
                "surface/cockpit/__pycache__/selftest.cpython-312.js", "surface/cockpit/.claude/x.json",
                "surface/cockpit/fixtures/layout-gate.json", "surface/cockpit/header.js.swp",
                "surface/avatar/shots/orb.png", "prospects/prospect_sources.py", "prospects/cockpit/notes.txt", "surface/avatar/state.check.mjs", "surface/avatar/package.json", "surface/avatar/rive/body.next.json",
                "prospects/cockpit/extra.js"):
        put(rel, "edited")
        assert version() == first, rel
    # A panel outside any cockpit/ folder (the backup add-on's) counts as much as the cockpit's own files.
    for rel in ("machine/backup/panel.js", "prospects/cockpit/prospects.css", "surface/cockpit/header.js",
                "surface/avatar/orb.js", "surface/avatar/rive/face.riv", "surface/avatar/rive/body.json", "NAME"):
        before = version()
        put(rel, "edited, not committed")
        assert version() != before, rel
    before = version()
    (tmp_path / "surface/cockpit/header.js").unlink()
    assert version() != before

    # Only the first listing runs on the caller's thread; later ones run on a thread once a minute old.
    asked = []
    real_ask = shared._ask_panels
    monkeypatch.setattr(shared, "_ask_panels", lambda *a: asked.append(threading.get_ident()))
    before = version()
    assert asked == []
    key = str(tmp_path)
    shared._PANEL_CACHE[key] = (shared._PANEL_CACHE[key][0] - shared.PANEL_LIST_TTL_S, shared._PANEL_CACHE[key][1])
    assert version() == before  # the old list answers while the new one is asked
    deadline = time.monotonic() + 5
    while not asked and time.monotonic() < deadline:
        time.sleep(0.01)
    assert asked and asked[0] != threading.get_ident()
    shared._PANEL_ASKING.discard(key)
    # A thread that ends before start() returns (a fast failure) still leaves refreshes possible.
    monkeypatch.setattr(shared, "_ask_panels", lambda script, k: shared._PANEL_ASKING.discard(k))
    monkeypatch.setattr(shared.threading, "Thread", lambda target, args, daemon: type(
        "Fastest", (), {"start": lambda self: target(*args)})())
    shared._PANEL_CACHE[key] = (shared._PANEL_CACHE[key][0] - shared.PANEL_LIST_TTL_S, shared._PANEL_CACHE[key][1])
    version()
    assert key not in shared._PANEL_ASKING
    monkeypatch.undo()
    monkeypatch.setattr(shared, "_ask_panels", real_ask)

    # An add-on switched off changes what the page loads, once the list is asked again.
    put("machine/addons/panels.json", json.dumps({"panels": [{"addon": "prospects", "css": panels[0]}]}))
    shared._ask_panels(tmp_path / "machine/addons/addons.py", key)
    switched = version()
    assert switched != before
    # A listing that fails keeps the last answer, so the version never flaps.
    put("machine/addons/addons.py", "raise SystemExit(3)\n")
    shared._ask_panels(tmp_path / "machine/addons/addons.py", key)
    assert version() == switched
    # One that never answered is no version at all, never a version without the add-ons, and
    # only that first ask waits on the caller: the next ones go through the thread.
    shared._PANEL_CACHE.clear()
    assert version() == ""
    monkeypatch.setattr(shared, "_ask_panels", lambda *a: asked.append(threading.get_ident()))
    asked.clear()
    assert version() == "" and asked == []

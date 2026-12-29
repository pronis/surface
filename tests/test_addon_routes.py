"""`/addons/...`: only a panel file an enabled addon declares is served (D.152, chunk 3)."""

from __future__ import annotations

import json

import pytest

from surface import addon_routes
from tests.support.addon_kit import add_addon, enable, make_box


@pytest.fixture
def box(tmp_path, monkeypatch):
    root = make_box(tmp_path, monkeypatch)
    add_addon(tmp_path, "prospects")
    add_addon(tmp_path, "money", image=True)
    enable(tmp_path, "prospects")
    return tmp_path, root


def get(root, path, token=True):
    return addon_routes.respond(root, path, token)


def test_a_declared_file_is_served_with_its_content_type(box):
    _, root = box
    population = []
    for ext, kind in (("html", "text/html"), ("js", "text/javascript"), ("css", "text/css")):
        status, ctype, body = get(root, f"/addons/prospects/prospects.{ext}")
        population.append(status)
        assert status == 200 and ctype.startswith(kind) and body == f"/* prospects {ext} */".encode()
    assert population == [200, 200, 200]


@pytest.mark.parametrize("path", [
    "/addons/prospects/secret.js",              # in the addon dir, declared nowhere
    "/addons/prospects/../money/money.js",      # traversal
    "/addons/prospects/%2e%2e/money/money.js",  # encoded traversal
    "/addons/prospects/..%2fmoney%2fmoney.js",
    "/addons/prospects/addon.toml",         # the manifest
    "/addons/prospects/",                       # no listing
    "/addons/prospects",
    "/addons/money/money.js",                   # declared, but its addon is disabled
    "/addons/nobody/prospects.js",
    "/addons/prospects/cockpit/prospects.js",   # a path, not a basename
    "/addons//etc/passwd",
])
def test_anything_not_declared_by_an_enabled_addon_is_404(box, path):
    _, root = box
    assert get(root, path)[0] == 404


def test_the_panels_route_lists_urls_not_filesystem_paths(box):
    _, root = box
    status, ctype, body = get(root, "/addons/panels.json")
    assert (status, ctype) == (200, "application/json")
    assert json.loads(body) == [{
        "addon": "prospects", "id": "prospects", "category": "world",
        "html": "/addons/prospects/prospects.html", "js": "/addons/prospects/prospects.js",
        "css": "/addons/prospects/prospects.css"}]
    assert str(root.parent) not in body.decode()


def test_a_page_panel_tells_the_cockpit_to_place_it_in_the_page(box):
    tmp, root = box
    manifest = tmp / "repos/money/addon.toml"
    manifest.write_text(manifest.read_text() + 'place = "page"\n')
    enable(tmp, "prospects", "money")
    rows = {p["id"]: p for p in json.loads(get(root, "/addons/panels.json")[2])}
    assert (rows["money"].get("place"), "place" in rows["prospects"]) == ("page", False)


def test_the_panels_route_needs_the_token_and_follows_disable(box):
    tmp, root = box
    assert get(root, "/addons/panels.json", token=False)[0] == 401
    enable(tmp)
    assert json.loads(get(root, "/addons/panels.json")[2]) == []
    assert get(root, "/addons/prospects/prospects.js")[0] == 404


def test_a_failing_addons_py_is_a_503_with_the_error_not_a_crash(box):
    tmp, root = box
    enable(tmp, "prospects", "ghost")  # on, but in no catalogue: the one state addons.py still refuses whole
    for path in ("/addons/panels.json", "/addons/prospects/prospects.js"):
        status, _, body = get(root, path)
        assert status == 503 and "not in the catalogue" in json.loads(body)["error"]


def test_other_paths_are_not_ours(box):
    _, root = box
    assert get(root, "/index.html") is None


def test_an_image_is_served_for_an_addon_that_is_switched_off(box):
    """The Marketplace shows the cards of addons that are off, so their picture must load too."""
    _, root = box
    assert get(root, "/addons/money/shot.png") == (200, "image/png", b"\x89PNG money")
    for path in ("/addons/prospects/shot.png",         # no image declared
                 "/addons/money/addon.toml",       # the image is the one extra file
                 "/addons/money/cockpit/money.js",     # a disabled addon's panel stays unserved
                 "/addons/money/%2e%2e/shot.png"):
        assert get(root, path)[0] == 404, path


def test_the_cockpit_server_loads_the_routes_by_path_without_this_package(box):
    """The cockpit's static server runs the system python, with no `surface` to import,
    and loads addon_routes.py by its path; a package import in addon_seam.py broke
    every addon panel (2026-12-08)."""
    import os
    import subprocess
    from pathlib import Path

    import surface

    python = Path("/usr/bin/python3")
    if not python.is_file():
        pytest.skip("no system python to run the cockpit server's way")
    _, root = box
    routes = Path(surface.__file__).with_name("addon_routes.py")
    script = (
        "import importlib.util, sys\n"
        "spec = importlib.util.spec_from_file_location('addon_routes', sys.argv[1])\n"
        "routes = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(routes)\n"
        "print(routes.respond(__import__('pathlib').Path(sys.argv[2]), '/addons/panels.json', True)[0])\n")
    done = subprocess.run([str(python), "-I", "-c", script, str(routes), str(root)], cwd=root,
                          env=dict(os.environ), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "200"


def test_a_panel_title_reaches_the_cockpit_and_a_missing_one_is_left_out(monkeypatch):
    # addons.py adds `title` only when the manifest has one; an older addons.py has none at all.
    rows = [{"addon": "a", "id": "with", "category": "System", "title": "Disk space", "js": None},
            {"addon": "a", "id": "without", "category": "System"}]
    monkeypatch.setattr(addon_routes.addon_seam, "contributions", lambda root: {"panels": rows})
    got = {p["id"]: p for p in addon_routes.panels("/unused")}
    assert got["with"]["title"] == "Disk space" and "title" not in got["without"]
    assert got["with"]["js"] is None

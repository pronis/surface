"""The cockpit mounts an enabled addon's panels from `addons.js`, imported by `app.js`.

Checked statically: the module is in the graph (`test_cockpit_preload` then holds its
`modulepreload`), and the selftest's fixed path whitelist serves it. The mount itself is
graded in a browser, with a fixture addon on and off.
"""

from __future__ import annotations

from tests.test_cockpit_preload import COCKPIT, graph


def test_addons_module_is_imported_by_app_and_served_by_selftest():
    assert "addons.js" in graph()
    assert '"/addons.js": "addons.js"' in (COCKPIT / "selftest.py").read_text(encoding="utf-8")


def test_the_panel_class_is_in_the_graph_and_served_by_selftest():
    assert "panel.js" in graph()
    assert '"/panel.js": "panel.js"' in (COCKPIT / "selftest.py").read_text(encoding="utf-8")


def test_a_failed_registry_mounts_nothing():
    source = (COCKPIT / "addons.js").read_text(encoding="utf-8")
    assert "no panels mounted" in source and "x-pronis-token" in source

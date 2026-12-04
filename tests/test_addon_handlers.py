"""An enabled addon's `[surface] handlers` modules join the gateway's table at startup (D.152, chunk 4)."""

from __future__ import annotations

import sys

import pytest

from pronis_surface import (  # noqa: F401  (the gateway import registers core's handlers)
    addon_seam,
    gateway,
)
from pronis_surface.handlers import HANDLERS
from tests.support.addon_kit import add_addon, enable, make_box

CORE_KIND = "layout"  # a kind core handles; the assertions below read it from HANDLERS, not from here

OK = ('from pronis_surface.handlers import OWNER, handles\n\n'
      '@handles("zz.ping", principal=OWNER)\nasync def ping(gw, connection, client, message):\n    pass\n')
BROKEN = 'raise RuntimeError("addon does not import")\n'
ANY_KIND = ('from pronis_surface.handlers import ANY, handles\n\n'
            '@handles("zz.open", principal=ANY)\nasync def open_(gw, connection, client, message):\n    pass\n')
COLLIDES = ('from pronis_surface.handlers import OWNER, handles\n\n'
            '@handles("zz.first", principal=OWNER)\nasync def first(gw, connection, client, message):\n    pass\n\n'
            f'@handles("{CORE_KIND}", principal=OWNER)\nasync def second(gw, connection, client, message):\n    pass\n')

REGISTERS_THEN_COLLIDES = ('from pronis_surface import suggestions\n'
                           'suggestions.register(events_on=lambda day: [{"title": "x"}])\n' + COLLIDES)

REGISTERS_PICKS_THEN_COLLIDES = ('from pronis_surface import mail_picks\n'
                                 'mail_picks.register(important=lambda shown=None: {"at": "x"})\n' + COLLIDES)


@pytest.fixture
def box(tmp_path, monkeypatch):
    """The gateway's table and sys.path are restored whatever an addon module did to them."""
    before, path = dict(HANDLERS), list(sys.path)
    modules = set(sys.modules)
    yield tmp_path, make_box(tmp_path, monkeypatch)
    HANDLERS.clear()
    HANDLERS.update(before)
    sys.path[:] = path
    for name in set(sys.modules) - modules:
        del sys.modules[name]


def load(tmp, root, **addons):
    for aid, handlers in addons.items():
        add_addon(tmp, aid, panel=False, handlers=handlers)
    enable(tmp, *addons)
    return addon_seam.load_handlers(root)


def test_an_enabled_addons_handler_joins_the_table_with_its_principal(box):
    tmp, root = box
    assert CORE_KIND in HANDLERS, "core's handlers are not registered; the collision tests prove nothing"
    assert load(tmp, root, alpha={"zz_ok": OK}) == ["zz_ok"]
    assert HANDLERS["zz.ping"].principal == "owner"


def test_a_disabled_addon_or_one_without_a_surface_table_adds_nothing(box):
    tmp, root = box
    add_addon(tmp, "alpha", panel=False, handlers={"zz_ok": OK})
    enable(tmp)
    assert addon_seam.load_handlers(root) == []
    add_addon(tmp, "beta")  # a panel and no [surface]
    enable(tmp, "beta")
    assert addon_seam.load_handlers(root) == []
    assert "zz.ping" not in HANDLERS


def test_a_module_that_fails_to_import_is_skipped_and_the_rest_still_load(box, caplog):
    tmp, root = box
    assert load(tmp, root, alpha={"zz_broken": BROKEN}, beta={"zz_ok": OK}) == ["zz_ok"]
    assert "zz.ping" in HANDLERS
    assert "zz_broken" in caplog.text


def test_a_kind_core_already_handles_is_refused_whole_and_core_keeps_its_handler(box):
    tmp, root = box
    core = HANDLERS[CORE_KIND]
    assert load(tmp, root, alpha={"zz_collides": COLLIDES}) == []
    assert HANDLERS[CORE_KIND] is core
    assert "zz.first" not in HANDLERS, "all or nothing: the kind registered before the collision is taken back"
    assert "zz_collides" not in sys.modules


def test_a_kind_open_to_every_token_is_refused(box):
    tmp, root = box
    assert load(tmp, root, alpha={"zz_open": ANY_KIND}) == []
    assert "zz.open" not in HANDLERS


def test_a_refused_module_takes_its_suggestion_providers_back_with_it(box):
    from datetime import date

    from pronis_surface import suggestions
    tmp, root = box
    before = suggestions.snapshot()
    assert load(tmp, root, alpha={"zz_reg": REGISTERS_THEN_COLLIDES}) == []
    assert suggestions.snapshot() == before
    assert suggestions.events_on(date.today()) == [e for p in before[0] for e in p(date.today())]


def test_a_refused_module_takes_its_mail_provider_back_with_it(box):
    from pronis_surface import mail_picks
    tmp, root = box
    before = mail_picks.snapshot()
    assert load(tmp, root, alpha={"zz_picks": REGISTERS_PICKS_THEN_COLLIDES}) == []
    assert mail_picks.snapshot() == before

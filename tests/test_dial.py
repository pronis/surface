"""Writing the owner's trust dial into his overlay, never the tracked dream.toml."""

from __future__ import annotations

import pytest

from pronis_surface.dial import DialError, write
from pronis_surface.sources import read_dial


def test_write_lands_in_the_overlay_and_leaves_the_tracked_file_alone(tmp_path, unsafe_unlocked):
    target = tmp_path / "dream.toml"
    tracked = '[operator.gates]\n# keep me\ndial = "assistant"\ntrigger = "cron"\n'
    target.write_text(tracked)

    assert write(str(target), "experimental") == "experimental"
    assert write(str(target), "partner") == "partner"

    assert target.read_text() == tracked
    assert (tmp_path / "dream.local.toml").read_text() == '[operator.gates]\ndial = "partner"\n'
    assert read_dial(str(target)) == "partner"


@pytest.mark.parametrize("bad", ["root", "", 3, None])
def test_write_refuses_a_dial_trust_py_does_not_know(tmp_path, bad):
    target = tmp_path / "dream.toml"
    original = 'dial = "assistant"\n'
    target.write_text(original)

    with pytest.raises(DialError):
        write(str(target), bad)
    assert target.read_text() == original
    assert not (tmp_path / "dream.local.toml").exists()


GATES = '[operator.gates]\n# keep me\ndial = "assistant"\ntrigger = "cron"\n'


def test_nothing_but_the_dial_is_writable(tmp_path):
    """There is no spend line to write any more (2026-09-17): the dial's own
    `daily_usd` is the cap, so `dream.toml` carries no `cost_ceiling_usd` for
    the cockpit to set and `dial.py` offers no way to put one back."""
    import pronis_surface.dial as dial_module

    assert dial_module.__all__ == ["DIALS", "DialError", "write"]
    assert not hasattr(dial_module, "write_ceiling")
    target = tmp_path / "dream.toml"
    target.write_text(GATES)
    write(str(target), "partner")
    assert "cost_ceiling_usd" not in target.read_text()


def test_unsafe_is_refused_until_the_unlock_command_has_run_and_the_refusal_names_it(tmp_path):
    target = tmp_path / "dream.toml"
    target.write_text(GATES)

    with pytest.raises(DialError, match="pronis trust unlock-unsafe"):
        write(str(target), "experimental")
    assert not (tmp_path / "dream.local.toml").exists()
    assert write(str(target), "partner") == "partner"


def test_a_box_left_on_unsafe_without_the_unlock_reads_as_partner(tmp_path):
    target = tmp_path / "dream.toml"
    target.write_text('[operator.gates]\ndial = "experimental"\n')

    assert read_dial(str(target)) == "partner"
    (tmp_path / "unsafe-unlocked").write_text("unlocked\n")
    assert read_dial(str(target)) == "experimental"

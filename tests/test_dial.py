"""Writing the owner's trust dial into dream.toml, one line at a time."""

from __future__ import annotations

import pytest

from hai_surface.dial import DialError, write


def test_write_replaces_only_the_dial_line(tmp_path):
    target = tmp_path / "dream.toml"
    target.write_text('[operator.gates]\n# keep me\ndial = "assistant"\ntrigger = "cron"\n')

    assert write(str(target), "experimental") == "experimental"

    assert target.read_text() == (
        '[operator.gates]\n# keep me\ndial = "experimental"\ntrigger = "cron"\n'
    )


@pytest.mark.parametrize("bad", ["root", "", 3, None])
def test_write_refuses_a_dial_trust_py_does_not_know(tmp_path, bad):
    target = tmp_path / "dream.toml"
    original = 'dial = "assistant"\n'
    target.write_text(original)

    with pytest.raises(DialError):
        write(str(target), bad)
    assert target.read_text() == original


def test_write_refuses_a_missing_file():
    with pytest.raises(DialError):
        write("/no/such/dream.toml", "partner")


GATES = '[operator.gates]\n# keep me\ndial = "assistant"\ntrigger = "cron"\n'


def test_nothing_but_the_dial_is_writable(tmp_path):
    """There is no spend line to write any more (2026-09-17): the dial's own
    `daily_usd` is the cap, so `dream.toml` carries no `cost_ceiling_usd` for
    the cockpit to set and `dial.py` offers no way to put one back."""
    import hai_surface.dial as dial_module

    assert dial_module.__all__ == ["DIALS", "DialError", "write"]
    assert not hasattr(dial_module, "write_ceiling")
    target = tmp_path / "dream.toml"
    target.write_text(GATES)
    write(str(target), "partner")
    assert "cost_ceiling_usd" not in target.read_text()

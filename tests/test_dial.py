"""Writing the owner's trust dial into dream.toml, one line at a time."""

from __future__ import annotations

import pytest

from hai_surface.dial import DialError, write, write_ceiling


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


def test_a_ceiling_is_inserted_then_replaced_then_cleared(tmp_path):
    """Cleared by removing the line, not by writing the dial's own number back:
    `dream_tick.py` resolves an absent line from `TRUST_TABLE` per tick, so a
    number written there would pin the ceiling to whatever dial was lit then."""
    target = tmp_path / "dream.toml"
    target.write_text(GATES)

    assert write_ceiling(str(target), 2.5) == 2.5
    assert target.read_text() == GATES.replace("dial = ", "cost_ceiling_usd = 2.5\ndial = ")

    assert write_ceiling(str(target), 0.4) == 0.4
    assert "cost_ceiling_usd = 0.4\n" in target.read_text()
    assert target.read_text().count("cost_ceiling_usd") == 1

    assert write_ceiling(str(target), None) is None
    assert target.read_text() == GATES


def test_clearing_a_ceiling_that_was_never_set_changes_nothing(tmp_path):
    target = tmp_path / "dream.toml"
    target.write_text(GATES)
    assert write_ceiling(str(target), None) is None
    assert target.read_text() == GATES


@pytest.mark.parametrize("bad", ["2.5", -1, 0, 5000.0, True, float("inf"), float("nan"), []])
def test_a_ceiling_the_loop_could_not_be_held_to_is_refused(tmp_path, bad):
    """The bound is a fat-finger guard, not a spending policy: this is the
    number `CostLedger` stops an unattended tick at."""
    target = tmp_path / "dream.toml"
    target.write_text(GATES)
    with pytest.raises(DialError):
        write_ceiling(str(target), bad)
    assert target.read_text() == GATES

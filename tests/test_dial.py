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

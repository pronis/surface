"""The self-compact setting the terminal's heading writes and the owner's Stop hook reads."""

from __future__ import annotations

import json

import pytest

from pronis_surface import self_compact


def test_no_file_reads_as_on_at_the_hook_default():
    assert not self_compact.path().exists()
    assert self_compact.read() == {"on": True, "tokens": 170_000}


def test_a_write_is_the_shape_the_hook_reads():
    assert self_compact.write(False, 150_000) == {"on": False, "tokens": 150_000}
    assert json.loads(self_compact.path().read_text()) == {"on": False, "tokens": 150_000}
    assert self_compact.read() == {"on": False, "tokens": 150_000}


@pytest.mark.parametrize("tokens", [None, "170000", 170_000.5, True, 19_999, 1_000_001])
def test_a_threshold_off_the_range_is_refused_and_nothing_is_written(tokens):
    with pytest.raises(ValueError, match="whole number of tokens"):
        self_compact.write(True, tokens)
    assert not self_compact.path().exists()


def test_a_corrupt_file_raises_rather_than_reading_as_default():
    self_compact.path().write_text('{"on":tru')
    with pytest.raises(ValueError):
        self_compact.read()


def test_the_profile_is_the_claude_config_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("HAI_SELF_COMPACT_FILE")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "profile"))
    assert self_compact.path() == tmp_path / "profile" / "self-compact.json"

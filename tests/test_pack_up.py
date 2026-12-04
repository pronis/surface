"""The soft shutdown the power drawer writes and the owner's context-rules hook reads."""

from __future__ import annotations

import json

import pytest

from pronis_surface import pack_up


def test_no_file_reads_as_off_like_the_hook():
    assert not pack_up.path().exists()
    assert pack_up.read()["at"] is None


def test_a_time_writes_the_hour_the_hook_reads_and_keeps_other_keys():
    pack_up.path().write_text('{"on": false, "hour": 19, "until": 4}')
    assert pack_up.write("21:45")["at"] == "21:00"
    assert json.loads(pack_up.path().read_text()) == {"on": True, "hour": 21, "until": 4}


def test_turning_it_off_keeps_the_hour():
    pack_up.write("18:00")
    assert pack_up.write(None)["at"] is None
    assert json.loads(pack_up.path().read_text()) == {"on": False, "hour": 18}


def test_off_still_names_the_hour_one_click_turns_back_on():
    assert pack_up.read()["hour"] == "19:00"
    pack_up.write("22:00")
    off = pack_up.write(None)
    assert (off["at"], off["hour"]) == (None, "22:00")


@pytest.mark.parametrize("at", ["24:00", "7pm", "19", 19])
def test_a_malformed_time_is_refused_and_nothing_is_written(at):
    with pytest.raises(ValueError, match="HH:MM"):
        pack_up.write(at)
    assert not pack_up.path().exists()


def test_a_corrupt_file_reads_as_off():
    pack_up.path().write_text('{"on":tru')
    assert pack_up.read()["at"] is None


def test_the_row_shows_only_where_the_hook_is_installed(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "profile"))
    assert pack_up.read()["hooked"] is False
    (tmp_path / "profile" / "hooks").mkdir(parents=True)
    (tmp_path / "profile" / "hooks" / "context-rules.sh").write_text("")
    assert pack_up.read()["hooked"] is True

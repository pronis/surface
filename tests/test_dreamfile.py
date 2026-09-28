"""The tracked dream.toml with the owner's overlay on top (D.59)."""

from __future__ import annotations

from hai_surface import caps, dreamfile

TRACKED = (
    '[operator.gates]\n# the default a fresh box starts on\ndial = "assistant"\n'
    "afk_minutes = 10.0\n"
)


def test_the_overlay_wins_key_by_key_and_leaves_the_rest(tmp_path):
    tracked = tmp_path / "dream.toml"
    tracked.write_text(TRACKED)
    (tmp_path / "dream.local.toml").write_text('[operator.gates]\ndial = "experimental"\n')

    gates = dreamfile.load(tracked)["operator"]["gates"]

    assert gates == {"dial": "experimental", "afk_minutes": 10.0}


def test_no_overlay_reads_the_tracked_file_alone(tmp_path):
    tracked = tmp_path / "dream.toml"
    tracked.write_text(TRACKED)
    assert dreamfile.load(tracked)["operator"]["gates"]["dial"] == "assistant"


def test_a_cap_is_set_and_cleared_in_the_overlay_only(tmp_path):
    tracked = tmp_path / "dream.toml"
    tracked.write_text(TRACKED)

    caps.write_override(tracked, "experimental", "per_day_usd", 2)
    caps.write_override(tracked, "experimental", "per_task_usd", 0.5)
    assert caps.read_overrides(tracked) == {
        "experimental": {"per_day_usd": 2.0, "per_task_usd": 0.5}}

    caps.write_override(tracked, "experimental", "per_day_usd", None)
    assert caps.read_overrides(tracked) == {"experimental": {"per_task_usd": 0.5}}
    assert tracked.read_text() == TRACKED


def test_clearing_a_cap_nobody_set_creates_nothing(tmp_path):
    tracked = tmp_path / "dream.toml"
    tracked.write_text(TRACKED)
    caps.write_override(tracked, "partner", "per_day_usd", None)
    assert not (tmp_path / "dream.local.toml").exists()

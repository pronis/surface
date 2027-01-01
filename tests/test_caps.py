"""The dial's money: the overrides file, the per-field fallback, and what is published."""

from __future__ import annotations

import json

import pytest

from surface import caps


def dream(tmp_path, body: str = '[operator.gates]\ndial = "partner"\n'):
    path = tmp_path / "dream.toml"
    path.write_text(body)
    return path


def test_an_untouched_level_runs_on_its_preset(tmp_path):
    path = dream(tmp_path)
    in_force = caps.caps_for("partner", caps.read_overrides(path))
    assert in_force["caps"] == caps.PRESETS["partner"]
    assert in_force["set_here"] == []


def test_editing_one_cap_leaves_the_other_two_on_the_preset(tmp_path):
    """The bug the per-tick override had: one edit must not freeze the rest
    where the preset happened to be that day."""
    path = dream(tmp_path)
    assert caps.write_override(path, "partner", "per_day_usd", 4.0) == 4.0
    in_force = caps.caps_for("partner", caps.read_overrides(path))
    assert in_force["caps"]["per_day_usd"] == 4.0
    assert in_force["caps"]["per_task_usd"] == caps.PRESETS["partner"]["per_task_usd"]
    assert in_force["caps"]["per_month_usd"] == caps.PRESETS["partner"]["per_month_usd"]
    assert in_force["set_here"] == ["per_day_usd"]


def test_a_cleared_cap_goes_back_to_the_preset_and_leaves_no_section(tmp_path):
    path = dream(tmp_path)
    before = path.read_text()
    caps.write_override(path, "partner", "per_task_usd", 0.5)
    assert caps.write_override(path, "partner", "per_task_usd", None) is None
    assert caps.read_overrides(path) == {}
    assert "operator.budget" not in path.read_text()
    # Byte-identical, not merely equivalent: a blank line left behind shows up
    # as a diff on the owner's checkout every time he touches a cap.
    assert path.read_text() == before


def test_an_unreadable_dream_toml_gives_every_level_the_lowest_caps(tmp_path, caplog):
    path = dream(tmp_path, body="[operator.budget.partner\nper_day_usd = ")
    with caplog.at_level("ERROR"):
        overrides = caps.read_overrides(path)
    assert "unreadable" in caplog.text
    assert set(overrides) == set(caps.PRESETS)
    for dial in caps.PRESETS:
        assert caps.caps_for(dial, overrides)["caps"] == {
            "per_task_usd": 0.05, "per_day_usd": 0.25, "per_month_usd": 2.0}
    assert caps.read_overrides(tmp_path / "absent.toml") == {}


def test_one_levels_cap_never_moves_another(tmp_path):
    path = dream(tmp_path)
    caps.write_override(path, "partner", "per_day_usd", 4.0)
    caps.write_override(path, "observer", "per_day_usd", 0.1)
    overrides = caps.read_overrides(path)
    assert overrides == {"partner": {"per_day_usd": 4.0}, "observer": {"per_day_usd": 0.1}}
    assert caps.caps_for("observer", overrides)["caps"]["per_day_usd"] == 0.1
    assert caps.caps_for("assistant", overrides)["caps"] == caps.PRESETS["assistant"]


@pytest.mark.parametrize("bad", [0, -1, "2", True, caps.MAX_CAP_USD + 1, float("nan")])
def test_a_number_that_is_not_a_cap_is_refused(tmp_path, bad):
    path = dream(tmp_path)
    with pytest.raises(caps.CapError):
        caps.write_override(path, "partner", "per_day_usd", bad)
    assert "operator.budget" not in path.read_text()


def test_an_unknown_dial_or_field_is_refused(tmp_path):
    path = dream(tmp_path)
    with pytest.raises(caps.CapError):
        caps.write_override(path, "sideways", "per_day_usd", 1.0)
    with pytest.raises(caps.CapError):
        caps.write_override(path, "partner", "per_year_usd", 1.0)


def test_an_unusable_line_leaves_that_field_alone_without_losing_the_rest(tmp_path):
    path = dream(tmp_path, '[operator.budget.partner]\nper_day_usd = "lots"\nper_task_usd = 0.5\n')
    overrides = caps.read_overrides(path)
    assert overrides == {"partner": {"per_task_usd": 0.5}}
    assert caps.caps_for("partner", overrides)["caps"]["per_day_usd"] == (
        caps.PRESETS["partner"]["per_day_usd"]
    )


def test_an_unknown_dial_has_no_caps_rather_than_another_levels(tmp_path):
    assert caps.caps_for("sideways", {})["caps"] is None
    assert caps.caps_for(None, {})["caps"] is None


def test_publishing_writes_the_three_caps_where_the_proxy_reads_them(tmp_path):
    target = tmp_path / "nested" / "cloud-caps.json"
    caps.publish(caps.PRESETS["observer"], target)
    assert json.loads(target.read_text()) == caps.PRESETS["observer"]
    # An unreadable level publishes nothing rather than a guess, so whatever
    # context was configured with keeps standing.
    caps.publish(None, target)
    assert json.loads(target.read_text()) == caps.PRESETS["observer"]


def test_a_cap_changed_on_the_other_box_is_enforced_here(tmp_path):
    """Syncthing brings the overlay; the file context reads is this box's own."""
    from types import SimpleNamespace

    from surface.handlers import policy

    dream = tmp_path / "dream.toml"
    dream.write_text('[operator.gates]\ndial = "partner"\n')
    published = tmp_path / "cloud-caps.json"
    gw = SimpleNamespace(config=SimpleNamespace(dream_toml=str(dream), caps_file=str(published)))
    caps.publish({**caps.PRESETS["partner"], "per_day_usd": 6.0}, published)

    (tmp_path / "dream.local.toml").write_text("[operator.budget.partner]\nper_day_usd = 2.0\n")
    policy.publish_synced_caps(gw)
    assert json.loads(published.read_text())["per_day_usd"] == 2.0

    before = published.stat().st_mtime_ns, published.stat().st_ino
    policy.publish_synced_caps(gw)
    assert (published.stat().st_mtime_ns, published.stat().st_ino) == before

    dream.write_text("")  # a dial nobody can read moves nothing
    policy.publish_synced_caps(gw)
    assert json.loads(published.read_text())["per_day_usd"] == 2.0

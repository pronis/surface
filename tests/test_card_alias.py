"""The card's alias: `own-local` is the plain name, `hai-local` is read until R7 (plan F4b)."""

from __future__ import annotations

from pathlib import Path

import pytest

from surface import agent_spend, choices, coding, llm

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["own-local", "hai-local"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("prefix", ["", "hai/"])
def test_each_spelling_is_the_card_whatever_its_provider_prefix(name, prefix):
    tier = {"name": "t", "runner": "omp", "model": prefix + name}
    assert choices.tier_kind(tier) == "local" and choices.on_llama(tier)


@pytest.mark.parametrize("name", NAMES)
def test_a_local_tier_on_the_card_asks_the_door_by_the_plain_name(monkeypatch, name):
    monkeypatch.setattr(coding, "tiers", lambda: [{"name": "t", "runner": "omp", "model": f"hai/{name}"}])
    assert llm._local("t") == llm.LOCAL_MODEL == "own-local"


@pytest.mark.parametrize("name", NAMES + ["any-local"])
def test_an_omp_turn_on_either_card_name_is_local_spend(name):
    assert agent_spend._omp_local(name, "hai")


def test_omp_lists_both_ids_and_swaps_the_edit_tool_for_both():
    models = (ROOT / "omp-door-models.yml").read_text()
    assert models.index("- id: own-local") < models.index("- id: hai-local")
    config = (ROOT / "omp-door-config.yml").read_text()
    assert all(f"    hai/{name}: replace\n" in config for name in NAMES)

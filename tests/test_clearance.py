"""The Local model panel's clearance section: the three hai-os tools are replaced by
tests/support/clearance_stub.py, which logs every argv it is spawned with. Models and runs are
made up."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from hai_surface import clearance
from tests.test_gateway import TOKEN, ask_over_the_socket

STUB = Path(__file__).parent / "support" / "clearance_stub.py"
NANO, BIG = "NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL", "Qwen3.6-35B-A3B"


@pytest.fixture
def stub(monkeypatch, tmp_path):
    log = tmp_path / "argv.jsonl"
    run = tmp_path / "clearance-20261120-190000"
    run.mkdir()
    (run / "results.jsonl").write_text("{}\n")
    monkeypatch.setenv("STUB_LOG", str(log))
    monkeypatch.setenv("STUB_RUN_DIR", str(run))
    monkeypatch.delenv("STUB_FAIL", raising=False)
    for tool, (_script, env) in clearance.TOOLS.items():
        monkeypatch.setenv(env, f"{sys.executable} {STUB} {tool}")

    def calls() -> list[list[str]]:
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    calls.run_dir = run
    return calls


async def test_read_merges_kinds_source_and_measured_rate(stub):
    state = await clearance.read([NANO, BIG])
    assert state["errors"] == {}
    assert set(state["models"]) == {NANO, BIG}, "the population is the listed models"
    assert state["models"][NANO]["source"] == "table" and state["models"][NANO]["measured"] is None
    big = state["models"][BIG]
    assert big["source"] == "size"
    assert big["measured"]["setups"]["agent/told"]["code"] == {"runs": 11, "passes": 8}
    assert [r["state"] for r in state["runs"]] == ["queued", "finished"]
    assert state["kinds"] == ["code", "research", "reasoning", "human", "memory"]


async def test_read_folds_a_finished_runs_rows_with_the_published_ones(stub):
    await clearance.read([BIG])
    fold = next(c for c in stub() if c[0] == "clearance")
    assert fold[1] == "--json" and fold[2] == "--results"
    assert fold[3].endswith("results.jsonl") and "2026-11-local-coding-bench" in fold[3]
    assert fold[4] == str(stub.run_dir / "results.jsonl"), "the queued run has no rows, only the finished one joins"


async def test_every_spawn_is_an_argv_list_with_each_value_one_element(stub):
    awkward = "Org/Model; rm -rf $HOME"
    with pytest.raises(ValueError):
        await clearance.cost([], [awkward], None)
    await clearance.queue([BIG], ["Qwen/Qwen3.6-35B-A3B"], "02:00", "tiiny", 20)
    await clearance.set_kinds([BIG], BIG, ["code", "human"])
    queued = next(c for c in stub() if c[:2] == ["bench", "queue"])
    assert queued == ["bench", "queue", "Qwen/Qwen3.6-35B-A3B", "--at", "02:00", "--box", "tiiny",
                      "--tasks", "20"]
    assert next(c for c in stub() if c[:2] == ["capabilities", "set"]) == [
        "capabilities", "set", BIG, "code", "human"]
    assert all(isinstance(a, str) for c in stub() for a in c)
    assert not any(awkward in " ".join(c) for c in stub())


@pytest.mark.parametrize(("check", "value"), [
    (clearance.kinds_of, ["code", "poetry"]), (clearance.kinds_of, "code"),
    (clearance.model_id, "--help"), (clearance.model_id, "a b"), (clearance.model_id, "x" * 200),
    (clearance.stamp_of, "../../etc"), (clearance.stamp_of, "20261122-19000"),
    (clearance.model_ids, ["a", "a"]),
])
def test_a_value_off_the_fixed_shapes_is_refused(check, value):
    with pytest.raises(ValueError):
        check(value)


@pytest.mark.parametrize("message", [
    {"type": "clearance.set", "model": BIG, "kinds": ["code", "poetry"]},
    {"type": "clearance.set", "model": "--help", "kinds": ["code"]},
    {"type": "clearance.set", "model": BIG, "kinds": "code"},
    {"type": "clearance.reset", "model": "a b"},
    {"type": "clearance.cancel", "stamp": "../../etc"},
    {"type": "clearance.cancel", "stamp": "20261122-19000"},
    {"type": "clearance.queue", "bench": ["x"], "at": "-1", "box": "tiiny"},
    {"type": "clearance.queue", "bench": ["x"], "at": "02:00", "box": "ti iny"},
    {"type": "clearance.queue", "bench": [], "at": "02:00", "box": "tiiny"},
    {"type": "clearance.cost", "bench": ["-x"]},
    {"type": "clearance", "models": ["ok", "-flag"]},
])
async def test_a_bad_message_is_refused_over_the_socket_before_spawning(stub, message):
    answer = await ask_over_the_socket(message)
    assert answer["name"] == "clearance.state" and answer["value"]["error"], answer
    assert stub() == []


@pytest.mark.parametrize("message", [
    {"type": "clearance"},
    {"type": "clearance.set", "model": BIG, "kinds": ["code"]},
    {"type": "clearance.reset", "model": BIG},
    {"type": "clearance.cost", "bench": [BIG]},
    {"type": "clearance.queue", "bench": [BIG], "at": "02:00", "box": "tiiny"},
    {"type": "clearance.cancel", "stamp": "20261122-190000"},
])
async def test_a_token_that_is_not_the_cockpits_is_refused_and_spawns_nothing(stub, message):
    answer = await ask_over_the_socket(message, token="surface-secret")
    assert answer["name"] == "refused"
    assert stub() == []


async def test_a_good_set_over_the_socket_answers_the_state_read_back(stub):
    answer = await ask_over_the_socket(
        {"type": "clearance.set", "model": BIG, "kinds": ["human", "code"], "models": [BIG]}, TOKEN)
    value = answer["value"]
    assert answer["name"] == "clearance.state" and "error" not in value
    assert ["capabilities", "set", BIG, "code", "human"] in stub(), "kinds go in the fixed order"
    assert BIG in value["models"] and value["done"]["source"] == "yours"
    assert any(c[:2] == ["capabilities", "list"] for c in stub()), "the state is read after the write"


async def test_a_tool_that_fails_is_an_error_field_and_the_state_still_comes_back(stub, monkeypatch):
    monkeypatch.setenv("STUB_FAIL", "capabilities:set")
    state = await clearance.set_kinds([BIG], BIG, ["code"])
    assert state["error"] == "capabilities: it broke"
    assert BIG in state["models"], "the panel keeps its rows"


async def test_a_failed_read_shows_per_tool_errors_not_a_crash(stub, monkeypatch):
    monkeypatch.setenv("STUB_FAIL", "capabilities")
    state = await clearance.read([BIG])
    assert state["errors"]["kinds"] == "capabilities: it broke" and state["models"] == {}
    monkeypatch.setenv("STUB_FAIL", "bench")
    state = await clearance.read([BIG])
    assert state["errors"] == {"runs": "bench: it broke"}
    assert state["runs"] == [] and BIG in state["models"]


async def test_cost_returns_the_estimate_for_exactly_the_ticked_models(stub):
    state = await clearance.cost([BIG], ["Qwen/Qwen3.6-35B-A3B"], None)
    assert state["models_costed"] == ["Qwen/Qwen3.6-35B-A3B"]
    assert (state["done"]["cells"], state["done"]["hours"]) == (24, 4.0)
    assert ["bench", "cost", "Qwen/Qwen3.6-35B-A3B", "--tasks", "20"] in stub()


async def test_no_measured_rows_yet_is_an_empty_table_not_an_error(stub, monkeypatch):
    async def none(*_a, **_k):
        raise clearance.setup.SetupError("no measured runs found")

    real = clearance._tool

    async def tool(name, *a, **k):
        return await none() if name == "clearance" else await real(name, *a, **k)

    monkeypatch.setattr(clearance, "_tool", tool)
    assert (await clearance.read([BIG]))["errors"] == {}

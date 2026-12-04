"""The Local model panel's clearance section: the three hai-os tools are replaced by
tests/support/clearance_stub.py, which logs every argv it is spawned with. Models and runs are
made up."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import httpx
import pytest

from pronis_surface import clearance, models, sources
from pronis_surface.config import Config
from tests.test_gateway import TOKEN, ask_over_the_socket

STUB = Path(__file__).parent / "support" / "clearance_stub.py"
NANO, SMALL = "NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL", "Qwen3-0.6B-Q8_0"
CAT = "Qwen/Qwen3.6-35B-A3B"
#: Qualified ids: how the panel keys a row.
LNANO, LSMALL, BIG = f"local/{NANO}", f"local/{SMALL}", f"box/tiiny/{CAT}"
CONFIG = Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"}, host="127.0.0.1", port=0)


@pytest.fixture(autouse=True)
def job_files(monkeypatch, tmp_path):
    """The jobs and tiers a remove checks, never the owner's: no tier and no job names a model."""
    root = tmp_path / "background"
    root.mkdir()
    (root / "jobs.toml").write_text("[jobs]\n")
    (root / "tiers.toml").write_text('[tiers.cloud]\nmodel = "claude-opus"\n')
    monkeypatch.setattr(sys.modules[__name__], "CONFIG",
                        dataclasses.replace(CONFIG, jobs_toml=str(root / "jobs.toml")))
    return root


@pytest.fixture
def fleet(monkeypatch, tmp_path):
    """This computer's models directory (tiny fake files, never a real model) and a fake
    hai-context's `?shared=boxes` answer. No model menu is ever opened."""
    root = tmp_path / "models"
    root.mkdir()
    for name in (NANO, SMALL, "bge-m3-embed-Q8_0"):
        (root / f"{name}.gguf").write_bytes(b"x" * 10)
    monkeypatch.setattr(models, "MODELS_DIR", root)
    running = {"path": str(root / f"{NANO}.gguf")}

    async def loaded():
        return running["path"]

    async def shared(config, *, boxes=False, installed=False, transport=None):
        assert installed, "the boxes' installed list, never the friends' list"
        return [{"id": BIG, "hai_box": {"box": "tiiny", "available": True, "loaded": True}},
                {"id": "box/tiiny/Qwen/Qwen3.8-27B", "hai_box": {"box": "tiiny", "available": True, "loaded": False}},
                {"id": "box/spare", "hai_box": {"box": "spare", "available": False, "reason": "no key"}}]

    monkeypatch.setattr(models, "loaded_model", loaded)
    monkeypatch.setattr(sources, "shared_models", shared)
    return root, running


@pytest.fixture
def stub(monkeypatch, tmp_path, fleet):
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


async def test_a_read_with_no_menu_ever_opened_lists_the_boxes_models(stub):
    """The bug: the panel only knew a box's models from the answer a model menu triggers."""
    state = await clearance.read(CONFIG)
    assert state["errors"] == {}
    assert list(state["models"]) == [LNANO, LSMALL, BIG, "box/tiiny/Qwen/Qwen3.8-27B"], (
        "this computer's chat GGUFs, then the box's; no embedder, no box that offers nothing")
    big = state["models"][BIG]
    assert (big["name"], big["where"], big["loaded"], big["size_bytes"]) == (CAT, "tiiny", True, None)
    nano = state["models"][LNANO]
    assert (nano["name"], nano["where"], nano["loaded"], nano["size_bytes"]) == (
        NANO, "this computer", True, 10)
    assert state["models"][LSMALL]["loaded"] is False


async def test_a_box_model_that_does_not_chat_has_no_kinds_and_is_never_judged(stub, monkeypatch):
    """hai-context's `chat` decides: a tts/image/music model is not sized into kinds of work."""
    async def shared(config, *, boxes=False, installed=False, transport=None):
        return [{"id": BIG, "hai_box": {"box": "tiiny", "available": True, "loaded": True,
                                        "chat": True, "type": "main"}},
                {"id": "box/tiiny/hexgrad/Kokoro-82M",
                 "hai_box": {"box": "tiiny", "available": True, "loaded": False, "chat": False,
                             "type": "tts"}}]

    monkeypatch.setattr(sources, "shared_models", shared)
    rows = (await clearance.read(CONFIG))["models"]
    kokoro = rows["box/tiiny/hexgrad/Kokoro-82M"]
    assert (kokoro["chat"], kokoro["kinds"], kokoro["outclassed"], kokoro["measured"]) == (False, [], False, None)
    assert rows[BIG]["chat"] is True and rows[BIG]["kinds"]
    listed = next(c for c in reversed(stub()) if c[:2] == ["capabilities", "list"])
    assert "hexgrad/Kokoro-82M" not in listed


async def test_the_capabilities_tool_gets_bare_ids_once_each(stub):
    await clearance.read(CONFIG)
    listed = next(c for c in stub() if c[:2] == ["capabilities", "list"])
    assert listed[2:] == [NANO, SMALL, CAT, "Qwen/Qwen3.8-27B"]


async def test_a_model_the_fleet_outclasses_is_marked_and_a_sizeless_one_never_is(stub):
    rows = (await clearance.read(CONFIG))["models"]
    assert rows[LSMALL]["params_b"] == 0.6 and rows[LNANO]["params_b"] == 4.0
    # all three have the same four kinds; the 35B has 35 so it is the larger of all
    assert (rows[LSMALL]["outclassed"], rows[LNANO]["outclassed"], rows[BIG]["outclassed"]) == (
        True, True, False)
    assert rows["box/tiiny/Qwen/Qwen3.8-27B"]["params_b"] is None


def test_outclassed_needs_every_kind_covered_by_a_strictly_larger_model():
    row = lambda kinds, size: {"kinds": kinds, "params_b": size}  # noqa: E731
    rows = {"a": row(["human", "code"], 4), "b": row(["human"], 30), "c": row(["code"], 30),
            "d": row([], 1), "e": row(["human"], 30)}
    clearance.outclassed(rows)
    assert rows["a"]["outclassed"] is True, "each kind is covered by a strictly larger model"
    assert rows["c"]["outclassed"] is False
    assert rows["d"]["outclassed"] is False, "a model with no kinds is not outclassed: it has no job"
    assert rows["b"]["outclassed"] is False and rows["e"]["outclassed"] is False, "equal size is not larger"


def test_a_mixture_of_experts_is_only_weighed_against_another():
    # The Tiiny's fleet, 2026-11-23: a 35B with 3B active is no stronger than a dense 27B
    row = lambda name, size: {"name": name, "kinds": ["code"], "params_b": size}  # noqa: E731
    rows = {"dense": row("Qwen/Qwen3.8-27B", 27), "moe": row("Qwen/Qwen3.6-35B-A3B", 35),
            "small": row("Qwen3-4B", 4), "small-moe": row("Some-30B-A3B", 30)}
    clearance.outclassed(rows)
    assert rows["dense"]["outclassed"] is False, "a 35B-A3B counts as about 10B against a dense 27B"
    assert rows["small"]["outclassed"] is True, "both the 27B and the 35B-A3B (about 10B) beat a 4B"
    assert rows["small-moe"]["outclassed"] is True, "a larger MoE outclasses a smaller MoE"
    assert rows["moe"]["outclassed"] is False, "a dense model never outclasses a faster MoE"
    alone = {"small": row("Qwen3-4B", 4), "moe": row("Qwen/Qwen3.6-35B-A3B", 35)}
    clearance.outclassed(alone)
    assert alone["small"]["outclassed"] is True, "the MoE alone, at about 10B, still beats a 4B"
    tiny = {"mid": row("Dense-12B", 12), "moe": row("Qwen/Qwen3.6-35B-A3B", 35)}
    clearance.outclassed(tiny)
    assert tiny["mid"]["outclassed"] is False, "about 10B does not beat a dense 12B"


async def test_read_merges_kinds_source_and_measured_rate(stub):
    state = await clearance.read(CONFIG)
    assert state["errors"] == {}
    assert state["models"][LNANO]["source"] == "table" and state["models"][LNANO]["measured"] is None
    big = state["models"][BIG]
    assert big["source"] == "size"
    assert big["measured"]["setups"]["agent/told"]["code"] == {"runs": 11, "passes": 8}
    assert [r["state"] for r in state["runs"]] == ["queued", "finished"]
    assert state["kinds"] == ["code", "research", "reasoning", "human", "memory"]


async def test_read_folds_a_finished_runs_rows_with_the_published_ones(stub):
    await clearance.read(CONFIG)
    fold = next(c for c in stub() if c[0] == "clearance")
    assert fold[1] == "--json" and fold[2] == "--results"
    assert fold[3].endswith("results.jsonl") and "2026-11-local-coding-bench" in fold[3]
    assert fold[4] == str(stub.run_dir / "results.jsonl"), "the queued run has no rows, only the finished one joins"


async def test_every_spawn_is_an_argv_list_with_each_value_one_element(stub):
    awkward = "Org/Model; rm -rf $HOME"
    with pytest.raises(ValueError):
        await clearance.cost(CONFIG, [awkward], None)
    await clearance.queue(CONFIG, ["Qwen/Qwen3.6-35B-A3B"], "02:00", "tiiny", 20)
    await clearance.set_kinds(CONFIG, BIG, ["code", "human"])
    queued = next(c for c in stub() if c[:2] == ["bench", "queue"])
    assert queued == ["bench", "queue", "Qwen/Qwen3.6-35B-A3B", "--at", "02:00", "--box", "tiiny",
                      "--tasks", "20"]
    assert next(c for c in stub() if c[:2] == ["capabilities", "set"]) == [
        "capabilities", "set", CAT, "code", "human"]
    assert all(isinstance(a, str) for c in stub() for a in c)
    assert not any(awkward in " ".join(c) for c in stub())


@pytest.mark.parametrize(("check", "value"), [
    (clearance.kinds_of, ["code", "poetry"]), (clearance.kinds_of, "code"),
    (clearance.model_id, "--help"), (clearance.model_id, "a b"), (clearance.model_id, "x" * 200),
    (clearance.stamp_of, "../../etc"), (clearance.stamp_of, "20261122-19000"),
    (clearance.model_ids, ["a", "a"]),
    (clearance.qualified, "Qwen3"), (clearance.qualified, "box/tiiny"), (clearance.qualified, "local/-x"),
    (clearance.qualified, "box/ti iny/x"), (clearance.judge_of, "gpt"), (clearance.judge_of, "box/tiiny"),
])
def test_a_value_off_the_fixed_shapes_is_refused(check, value):
    with pytest.raises(ValueError):
        check(value)


@pytest.mark.parametrize("message", [
    {"type": "clearance.set", "model": BIG, "kinds": ["code", "poetry"]},
    {"type": "clearance.set", "model": "--help", "kinds": ["code"]},
    {"type": "clearance.set", "model": NANO, "kinds": ["code"]},
    {"type": "clearance.set", "model": BIG, "kinds": "code"},
    {"type": "clearance.reset", "model": "a b"},
    {"type": "clearance.remove", "model": "../../etc/passwd"},
    {"type": "clearance.remove", "model": "local/../x"},
    {"type": "clearance.estimate.cost", "model": "gpt-5"},
    {"type": "clearance.estimate.start", "model": "--help"},
    {"type": "clearance.cancel", "stamp": "../../etc"},
    {"type": "clearance.cancel", "stamp": "20261122-19000"},
    {"type": "clearance.queue", "bench": ["x"], "at": "-1", "box": "tiiny"},
    {"type": "clearance.queue", "bench": ["x"], "at": "02:00", "box": "ti iny"},
    {"type": "clearance.queue", "bench": [], "at": "02:00", "box": "tiiny"},
    {"type": "clearance.cost", "bench": ["-x"]},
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
    {"type": "clearance.remove", "model": BIG},
    {"type": "clearance.estimate.cost", "model": "reason"},
    {"type": "clearance.estimate.start", "model": "reason"},
])
async def test_a_token_that_is_not_the_cockpits_is_refused_and_spawns_nothing(stub, message):
    answer = await ask_over_the_socket(message, token="surface-secret")
    assert answer["name"] == "refused"
    assert stub() == []


async def test_a_good_set_over_the_socket_answers_the_state_read_back(stub):
    answer = await ask_over_the_socket(
        {"type": "clearance.set", "model": BIG, "kinds": ["human", "code"]}, TOKEN)
    value = answer["value"]
    assert answer["name"] == "clearance.state" and "error" not in value
    assert ["capabilities", "set", CAT, "code", "human"] in stub(), "kinds go in the fixed order"
    assert BIG in value["models"] and value["done"]["source"] == "yours"
    assert any(c[:2] == ["capabilities", "list"] for c in stub()), "the state is read after the write"


async def test_a_tool_that_fails_is_an_error_field_and_the_state_still_comes_back(stub, monkeypatch):
    monkeypatch.setenv("STUB_FAIL", "capabilities:set")
    state = await clearance.set_kinds(CONFIG, BIG, ["code"])
    assert state["error"] == "capabilities: it broke"
    assert BIG in state["models"], "the panel keeps its rows"


async def test_a_failed_read_shows_per_tool_errors_not_a_crash(stub, monkeypatch):
    monkeypatch.setenv("STUB_FAIL", "capabilities")
    state = await clearance.read(CONFIG)
    assert state["errors"]["kinds"] == "capabilities: it broke" and state["models"] == {}
    monkeypatch.setenv("STUB_FAIL", "bench")
    state = await clearance.read(CONFIG)
    assert state["errors"] == {"runs": "bench: it broke"}
    assert state["runs"] == [] and BIG in state["models"]


async def test_cost_returns_the_estimate_for_exactly_the_ticked_models(stub):
    state = await clearance.cost(CONFIG, ["Qwen/Qwen3.6-35B-A3B"], None)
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
    assert (await clearance.read(CONFIG))["errors"] == {}


# --- remove --------------------------------------------------------------------------------

def _box(handler):
    return httpx.MockTransport(handler)


def _real_box_remove(monkeypatch, handler):
    real = sources.box_remove

    async def through(config, box, model, *, transport=None):
        return await real(config, box, model, transport=_box(handler))
    monkeypatch.setattr(sources, "box_remove", through)


def _bench_runs(monkeypatch, runs):
    real = clearance._tool

    async def tool(name, *a, **k):
        if (name, a[:1]) == ("bench", ("list",)):
            return {"runs": runs}
        return await real(name, *a, **k)

    monkeypatch.setattr(clearance, "_tool", tool)


def test_remove_local_deletes_only_a_file_the_directory_holds(fleet):
    root, _ = fleet
    freed = models.remove_local(f"local:{root / (SMALL + '.gguf')}", active=str(root / (NANO + '.gguf')))
    assert freed == 10 and not (root / f"{SMALL}.gguf").exists()
    assert (root / f"{NANO}.gguf").exists()


def test_remove_local_refuses_the_model_the_server_runs(fleet):
    root, _ = fleet
    with pytest.raises(ValueError, match="load another first"):
        models.remove_local(f"local:{root / (NANO + '.gguf')}", active=str(root / (NANO + '.gguf')))
    assert (root / f"{NANO}.gguf").exists()


def test_remove_local_refuses_a_path_outside_the_directory(fleet, tmp_path):
    outside = tmp_path / "keep.gguf"
    outside.write_bytes(b"y")
    for bad in (str(outside), str(fleet[0] / ".." / "keep.gguf"), "/etc/passwd"):
        with pytest.raises(ValueError, match="no such local model"):
            models.remove_local(f"local:{bad}")
    assert outside.exists()


async def test_box_remove_sends_the_delete_with_the_id_as_a_path_and_the_surface_token():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"removed": "Qwen/x", "box": "tiiny", "freed_bytes": 5})

    got = await sources.box_remove(CONFIG, "tiiny", "Qwen/Qwen3.8-27B", transport=_box(handler))
    assert got["freed_bytes"] == 5
    request = seen[0]
    assert (request.method, request.url.path) == ("DELETE", "/v1/boxes/tiiny/models/Qwen/Qwen3.8-27B")
    assert request.headers["authorization"] == "Bearer surface-secret"


@pytest.mark.parametrize(("status", "code"), [(404, "model_not_found"), (409, "box_busy"),
                                              (409, "model_running"), (502, "box_refused")])
async def test_box_remove_raises_hai_contexts_sentence_on_a_refusal(status, code):
    def handler(request):
        return httpx.Response(status, json={"error": {"code": code, "message": f"said {code}"}})

    with pytest.raises(ValueError, match=f"said {code}"):
        await sources.box_remove(CONFIG, "tiiny", "m", transport=_box(handler))


async def test_remove_routes_a_local_model_to_the_disk_and_reads_the_state_back(stub, fleet):
    root, _ = fleet
    state = await clearance.remove(CONFIG, LSMALL)
    assert state["done"] == {"removed": LSMALL, "freed_bytes": 10} and "error" not in state
    assert not (root / f"{SMALL}.gguf").exists() and LSMALL not in state["models"]


async def test_remove_refuses_the_running_local_model(stub, fleet):
    root, _ = fleet
    state = await clearance.remove(CONFIG, LNANO)
    assert "load another first" in state["error"] and "done" not in state
    assert (root / f"{NANO}.gguf").exists() and LNANO in state["models"]


async def test_remove_routes_a_box_model_through_hai_context(stub, monkeypatch):
    sent = []
    _bench_runs(monkeypatch, [])

    def handler(request):
        sent.append(request.url.path)
        return httpx.Response(200, json={"removed": CAT, "box": "tiiny", "freed_bytes": 21_000_000_000})

    _real_box_remove(monkeypatch, handler)
    state = await clearance.remove(CONFIG, "box/tiiny/Qwen/Qwen3.8-27B")
    assert sent == ["/v1/boxes/tiiny/models/Qwen/Qwen3.8-27B"]
    assert state["done"] == {"removed": "box/tiiny/Qwen/Qwen3.8-27B", "freed_bytes": 21_000_000_000}


@pytest.mark.parametrize("run_state", ["queued", "running"])
async def test_remove_is_refused_on_a_box_with_a_queued_or_running_bench(stub, monkeypatch, run_state):
    called = []
    _real_box_remove(monkeypatch, lambda r: called.append(r) or httpx.Response(200, json={}))
    _bench_runs(monkeypatch, [{"stamp": "20261122-190000", "state": run_state, "box": "tiiny",
                               "models": [CAT]}])
    state = await clearance.remove(CONFIG, BIG)
    assert state["error"] == f"a benchmark queued or running on tiiny runs {CAT}; cancel it first"
    assert "done" not in state and called == [], "hai-context is never asked"


async def test_a_bench_leaves_the_models_it_does_not_run_removable(stub, monkeypatch):
    sent = []
    _real_box_remove(monkeypatch, lambda r: sent.append(r) or httpx.Response(
        200, json={"removed": CAT, "box": "tiiny", "freed_bytes": 1}))
    _bench_runs(monkeypatch, [{"stamp": "20261122-190000", "state": "running", "box": "tiiny",
                               "models": ["Qwen/Qwen3.8-27B"]}])
    state = await clearance.remove(CONFIG, BIG)
    assert "error" not in state and len(sent) == 1


@pytest.mark.parametrize(("tiers", "jobs", "needed_by"), [
    (f'[tiers.tiiny]\nmodel = "hai/{BIG}"\n', "[jobs]\n", "tier tiiny"),
    ("", f'[jobs.brief]\nmodel = "{BIG}"\n', "job brief"),
    (f'[tiers.tiiny]\nmodel = "hai/{BIG}"\n', '[jobs.dream]\nmodel = "tiiny"\n', "tier tiiny, job dream"),
    ("", f'[jobs.meet]\nmodel = "ctx-any-local"\n[jobs.meet.env]\nLLM_MODEL = "{BIG}"\n', "job meet"),
])
async def test_a_model_a_tier_or_an_enabled_job_needs_is_refused(stub, monkeypatch, job_files,
                                                                  tiers, jobs, needed_by):
    called = []
    _real_box_remove(monkeypatch, lambda r: called.append(r) or httpx.Response(200, json={}))
    _bench_runs(monkeypatch, [])
    (job_files / "tiers.toml").write_text(tiers)
    (job_files / "jobs.toml").write_text(jobs)
    state = await clearance.remove(CONFIG, BIG)
    assert state["error"] == f"{CAT} is needed by {needed_by}; point them at another model first"
    assert called == []


async def test_a_disabled_job_does_not_hold_a_model(stub, monkeypatch, job_files):
    sent = []
    _real_box_remove(monkeypatch, lambda r: sent.append(r) or httpx.Response(
        200, json={"removed": CAT, "box": "tiiny", "freed_bytes": 1}))
    _bench_runs(monkeypatch, [])
    (job_files / "jobs.toml").write_text(f'[jobs.brief]\nenabled = false\nmodel = "{BIG}"\n')
    state = await clearance.remove(CONFIG, BIG)
    assert "error" not in state and len(sent) == 1


async def test_remove_is_refused_when_the_bench_list_cannot_be_read(stub, monkeypatch):
    monkeypatch.setenv("STUB_FAIL", "bench")
    state = await clearance.remove(CONFIG, BIG)
    assert "cannot be told whether a benchmark is queued" in state["error"]


async def test_a_boxs_refusal_comes_back_as_the_error_field(stub, monkeypatch):
    _bench_runs(monkeypatch, [])
    _real_box_remove(monkeypatch, lambda r: httpx.Response(
        409, json={"error": {"code": "model_running", "message": "it is running"}}))
    state = await clearance.remove(CONFIG, BIG)
    assert "it is running" in state["error"] and BIG in state["models"]


async def test_remove_over_the_socket_is_only_the_cockpits_and_deletes_after_the_second_press(stub, fleet):
    root, _ = fleet
    answer = await ask_over_the_socket({"type": "clearance.remove", "model": LSMALL}, TOKEN)
    assert answer["value"]["done"]["removed"] == LSMALL
    assert not (root / f"{SMALL}.gguf").exists()


# --- estimate ------------------------------------------------------------------------------

async def test_the_estimate_is_read_into_the_state_and_a_failure_is_an_error_entry(stub, monkeypatch):
    assert (await clearance.read(CONFIG))["estimate"] == {"state": "none"}
    monkeypatch.setenv("STUB_ESTIMATE", json.dumps({"state": "done", "stamp": "s", "verdict": "v"}))
    assert (await clearance.read(CONFIG))["estimate"]["verdict"] == "v"
    monkeypatch.setenv("STUB_FAIL", "estimate")
    state = await clearance.read(CONFIG)
    assert state["errors"]["estimate"] == "estimate: it broke" and state["estimate"] is None


async def test_estimate_cost_and_start_pass_every_listed_qualified_id_after_the_model(stub):
    state = await clearance.estimate_cost(CONFIG, "reason")
    assert state["judged"] == "reason" and state["done"]["calls"] == 7
    await clearance.estimate_start(CONFIG, BIG)
    cost = next(c for c in stub() if c[:2] == ["estimate", "cost"])
    assert cost[2:] == ["--model", "reason", LNANO, LSMALL, BIG, "box/tiiny/Qwen/Qwen3.8-27B"]
    start = next(c for c in stub() if c[:2] == ["estimate", "start"])
    assert start[2:4] == ["--model", BIG]


async def test_estimate_start_that_the_tool_refuses_is_an_error_field(stub, monkeypatch):
    monkeypatch.setenv("STUB_FAIL", "estimate:start")
    assert (await clearance.estimate_start(CONFIG, "cheap"))["error"] == "estimate: it broke"

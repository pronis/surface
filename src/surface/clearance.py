"""The Local model panel's clearance section: the models this computer and the boxes plugged in
here hold, what each may be given, the coding rate measured for it, the benches queued to measure
more, a model's verdict on the whole fleet, and removing a model.

Nothing here decides or stores anything. hai-os's `machine/install/capabilities.py` is the one
writer of the owner's `capabilities.json` (and says which rule decided: `yours`, `table`, `size`,
`default`, and the size it judged from, `params_b`), `machine/bench/clearance.py` folds the measured
rates, `machine/bench/clearance_bench.py` estimates, queues, lists and cancels a bench on a model
box, and `machine/bench/estimate.py` has a model research each listed model and judge the fleet.
Each is spawned as an argv list through `setup._json` (timeout, process group killed, one JSON value
read), the way `setup.py` spawns `engine_config.py`; a tool that fails shows as an `errors` entry,
never a dead panel.

The gateway lists the models itself (`listing`): this computer's chat GGUFs and every model of
the boxes (`sources.shared_models(installed=True)`, which says which ones chat), so the panel needs
no menu opened first. A row is keyed by a qualified id, `local/<gguf stem>` or `box/<box>/<catalogue id>`; the capabilities tool and the
bench still get the bare id (stem, catalogue id).

Every id comes off the socket: it is matched here before it reaches an argv, and a model id never
begins with `-`, so no tool reads it as a flag.
"""

from __future__ import annotations

import asyncio
import re
import shlex
from pathlib import Path

import httpx

from surface import choices, jobs, models, setup, sources
from surface.pronis_env import env as read_env

#: The five kinds of work hai-context routes by (`hai_context.identity.KINDS`). Copied, not imported:
#: a lane's code stays out of the others' imports (RULES.md). The tool refuses a sixth too.
KINDS = ("code", "research", "reasoning", "human", "memory")
#: `machine/bench/clearance_bench.py`'s own MODEL_ID. A box catalogue id has slashes (`Org/Model`).
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
#: A mixture of experts names its active size after its total (`Qwen3.6-35B-A3B`).
MOE = re.compile(r"\d(?:\.\d+)?b-a(\d+(?:\.\d+)?)b(?![a-z0-9])", re.IGNORECASE)
#: The panel's row keys: this computer's GGUF stem, or a box's catalogue id under the box's name.
LOCAL = "local/"
QUALIFIED = re.compile(r"^(?:local/[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
                       r"|box/[A-Za-z0-9_-]{1,32}/[A-Za-z0-9][A-Za-z0-9._/-]{0,127})$")
#: Who writes the estimate: a cloud tier, this computer's model, or one installed on a box.
JUDGE = re.compile(r"^(?:reason|cheap|local|box/[A-Za-z0-9_-]{1,32}/[A-Za-z0-9][A-Za-z0-9._/-]{0,127})$")
STAMP = re.compile(r"^\d{8}-\d{6}$")
BOX = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
#: `HH:MM`, or an ISO time with an optional zone; the tool parses it and refuses the past.
AT = re.compile(r"^\d[0-9T:.+Z-]{2,34}$")
MAX_MODELS = 64
MAX_TASKS = 200
DEFAULT_TASKS = 20
#: A read spawns hai-context's tables and the bench state; a queue asks the box for its catalogue.
READ_TIMEOUT_S = 60.0
WRITE_TIMEOUT_S = 90.0

DEFAULT_PYTHON = "EvolveJarvis/.venv/bin/python"
#: Each tool's script under the composition root, and the env var that replaces its whole argv
#: (how a test points this at a stand-in).
TOOLS = {
    "capabilities": ("machine/install/capabilities.py", "HAI_CAPABILITIES_CLI"),
    "clearance": ("machine/bench/clearance.py", "HAI_CLEARANCE_CLI"),
    "bench": ("machine/bench/clearance_bench.py", "HAI_CLEARANCE_BENCH_CLI"),
    "estimate": ("machine/bench/estimate.py", "HAI_ESTIMATE_CLI"),
}
PUBLISHED = "docs/research/data/2026-11-local-coding-bench/results.jsonl"
NO_RUNS = "no measured runs found"


def _root() -> Path:
    return Path(__file__).resolve().parent.parent.parent.parent


def command(tool: str, root: Path | None = None) -> list[str]:
    script, env = TOOLS[tool]
    override = read_env(env)
    if override:
        return shlex.split(override)
    base = root or _root()
    return [str(base / DEFAULT_PYTHON), str(base / script)]


def model_id(value: object) -> str:
    if not isinstance(value, str) or not MODEL_ID.fullmatch(value):
        raise ValueError(f"not a model id: {str(value)[:40]!r}")
    return value


def model_ids(value: object, *, most: int = MAX_MODELS) -> list[str]:
    if not isinstance(value, list) or len(value) > most:
        raise ValueError(f"a list of at most {most} model ids is needed")
    ids = [model_id(v) for v in value]
    if len(set(ids)) != len(ids):
        raise ValueError("each model is named once")
    return ids


def qualified(value: object) -> str:
    if not isinstance(value, str) or not QUALIFIED.fullmatch(value):
        raise ValueError(f"not a model of the panel: {str(value)[:40]!r}")
    return value


def bare(qid: str) -> str:
    """The id the capabilities tool and a box know: a GGUF stem, or a catalogue id."""
    return qid.removeprefix(LOCAL) if qid.startswith(LOCAL) else qid.split("/", 2)[2]


def judge_of(value: object) -> str:
    if not isinstance(value, str) or not JUDGE.fullmatch(value):
        raise ValueError("the judging model is reason, cheap, local or a model on a box")
    return value


def kinds_of(value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(k, str) and k in KINDS for k in value):
        raise ValueError(f"kinds are drawn from {', '.join(KINDS)}")
    return [k for k in KINDS if k in value]


def stamp_of(value: object) -> str:
    if not isinstance(value, str) or not STAMP.fullmatch(value):
        raise ValueError("a run is named by its stamp, such as 20261122-190000")
    return value


async def _tool(tool: str, *args: str, timeout: float = READ_TIMEOUT_S, array: bool = False):
    return await setup._json([*command(tool), *args], timeout=timeout,
                             what=f"{tool} tool", array=array)


def _key(model: str) -> str:
    # hai-context's `modeltier._name`: the last path part, lower case.
    return model.strip().lower().rsplit("/", 1)[-1]


async def listing(config) -> tuple[list[dict], dict[str, str]]:
    """What the panel lists: this computer's chat GGUFs, then every model of the boxes
    plugged in here (`chat` false for a speech, image or music one), each {id, name, label, where, loaded, size_bytes}; a box that cannot be
    asked is an `errors.boxes` entry. Embedding GGUFs are left out as the header leaves them."""
    errors: dict[str, str] = {}
    rows: list[dict] = []
    active = await models.loaded_model()
    for m in models.local_models(active):
        stem = Path(m["name"]).stem
        # shortcut: a GGUF whose stem is off the id shape is not listed, until one turns up.
        if choices.is_embedder(m["name"]) or not MODEL_ID.fullmatch(stem):
            continue
        try:
            size = Path(m["path"]).stat().st_size
        except OSError:
            size = None
        rows.append({"id": LOCAL + stem, "name": stem, "label": choices.short_model(m["name"]),
                     "where": "this computer", "loaded": bool(m["active"]), "size_bytes": size,
                     "chat": True})
    try:
        listed = await sources.shared_models(config, installed=True)
    except (httpx.HTTPError, ValueError) as exc:
        errors["boxes"] = f"the model boxes could not be asked: {exc}"
        listed = []
    for entry in listed:
        lent = entry.get("hai_box")
        ident = str(entry.get("id") or "")
        parts = ident.split("/", 2)
        if not (isinstance(lent, dict) and lent.get("available") and len(parts) == 3
                and parts[0] == "box" and QUALIFIED.fullmatch(ident)):
            continue
        size = lent.get("size_bytes")
        rows.append({"id": ident, "name": parts[2], "label": parts[2].rsplit("/", 1)[-1],
                     "where": parts[1], "loaded": bool(lent.get("loaded")),
                     "size_bytes": size if type(size) is int else None,
                     # hai-context's word (the catalogue's type); a bare server's rows carry
                     # none, and all such a box serves is chat
                     "chat": lent.get("chat") is not False})
    return rows, errors


def _active_b(row: dict) -> float | None:
    """The active size a mixture of experts names (`35B-A3B` is 3), None for a dense model."""
    found = MOE.search(str(row.get("name") or ""))
    return float(found.group(1)) if found else None


def _beats(other: dict, row: dict) -> bool:
    """Whether `other` is the stronger model, by size. A mixture of experts counts as
    sqrt(total x active) against a dense model (a 35B-A3B as about a dense 10B), a rule of
    thumb; a dense model never beats a mixture of experts, which answers several times faster."""
    size, mine = other["params_b"] or 0, row["params_b"] or 0
    theirs, own = _active_b(other), _active_b(row)
    if (theirs is None) == (own is None):
        return size > mine
    if theirs is None:
        return False
    return (size * theirs) ** 0.5 > mine


def outclassed(rows: dict[str, dict]) -> None:
    """Set `outclassed` on each row: it has kinds, and for every kind it has, a stronger model
    (`_beats`) has that kind too. Advice only: routing never reads it."""
    for row in rows.values():
        row["outclassed"] = row.get("chat", True) and bool(row["kinds"]) and all(
            any(o is not row and o.get("chat", True) and _beats(o, row) and kind in o["kinds"]
                for o in rows.values())
            for kind in row["kinds"])


async def read(config) -> dict:
    """The panel's state: per listed model its place, size, the kinds it may take, the rule that
    decided and its measured rates; every bench run; the model estimate; and an `errors` entry
    for each tool that failed."""
    listed, errors = await listing(config)
    ids = list(dict.fromkeys(bare(r["id"]) for r in listed if r["chat"]))
    runs: list[dict] = []
    try:
        runs = (await _tool("bench", "list")).get("runs") or []
    except setup.SetupError as exc:
        errors["runs"] = str(exc)
    # A finished run's rows join the published ones, so a measurement the owner queued shows here.
    extra = [str(Path(r["dir"]) / "results.jsonl") for r in runs
             if r.get("state") == "finished" and isinstance(r.get("dir"), str)
             and (Path(r["dir"]) / "results.jsonl").is_file()]
    fold = ["--json", *(["--results", str(_root() / PUBLISHED), *extra] if extra else [])]
    got = await asyncio.gather(
        _tool("capabilities", "list", *ids, array=True) if ids else _nothing(),
        _tool("clearance", *fold),
        _tool("estimate", "show"),
        return_exceptions=True)
    caps: dict[str, dict] = {}
    if isinstance(got[0], BaseException):
        errors["kinds"] = _said(got[0])
    else:
        caps = {row["id"]: row for row in got[0] if isinstance(row, dict) and isinstance(row.get("id"), str)}
    rated = {}
    if isinstance(got[1], BaseException):
        if NO_RUNS not in str(got[1]):  # no rows yet is an empty table, not a failure
            errors["rates"] = _said(got[1])
    else:
        rated = got[1].get("models") or {}
    estimate = None
    if isinstance(got[2], BaseException):
        errors["estimate"] = _said(got[2])
    else:
        estimate = got[2]
    rows: dict[str, dict] = {}
    for r in listed:
        if not r["chat"]:  # no kinds, no rule, no rate: only its status and the remove button
            rows[r["id"]] = {**r, "kinds": [], "source": None, "params_b": None, "measured": None}
            continue
        cap = caps.get(bare(r["id"]))
        if cap is None:
            continue
        found = rated.get(_key(bare(r["id"])))
        params = cap.get("params_b")
        rows[r["id"]] = {
            **r, "kinds": cap.get("kinds") or [], "source": cap.get("source"),
            "params_b": params if isinstance(params, (int, float)) and not isinstance(params, bool) else None,
            "measured": {"setups": found.get("setups") or {}, "verdict": found.get("verdict"),
                         "suggested": found.get("suggested")} if isinstance(found, dict) else None}
    outclassed(rows)
    return {"kinds": list(KINDS), "models": rows, "runs": runs, "estimate": estimate, "errors": errors}


async def _nothing() -> list:
    return []


def _said(exc: BaseException) -> str:
    if isinstance(exc, setup.SetupError):
        return str(exc)
    raise exc  # a bug, not a tool failure: the gateway logs it and the panel shows its error


async def answer(config, **extra) -> dict:
    return {**await read(config), **extra}


async def change(config, tool: str, *args: str, timeout: float = WRITE_TIMEOUT_S,
                 **extra) -> dict:
    """Run one write, then read the state back; a refusal comes back in `error` beside the state
    the panel keeps showing."""
    try:
        done = await _tool(tool, *args, timeout=timeout)
    except setup.SetupError as exc:
        return await answer(config, error=str(exc))
    return await answer(config, **extra, done=done)


async def set_kinds(config, model: str, kinds: list[str]) -> dict:
    return await change(config, "capabilities", "set", bare(qualified(model)), *kinds)


async def reset(config, model: str) -> dict:
    return await change(config, "capabilities", "reset", bare(qualified(model)))


def _tasks(value: object) -> str:
    if value is None:
        return str(DEFAULT_TASKS)
    if type(value) is not int or not 1 <= value <= MAX_TASKS:
        raise ValueError(f"tasks is a whole number from 1 to {MAX_TASKS}")
    return str(value)


async def cost(config, bench: list[str], tasks: object) -> dict:
    """What a bench of `bench` would take, shown before it can be queued."""
    ids = model_ids(bench, most=8)
    if not ids:
        raise ValueError("tick at least one model to estimate")
    return await change(config, "bench", "cost", *ids, "--tasks", _tasks(tasks),
                        timeout=READ_TIMEOUT_S, models_costed=ids)


async def queue(config, bench: list[str], at: object, box: object, tasks: object) -> dict:
    ids = model_ids(bench, most=8)
    if not ids:
        raise ValueError("tick at least one model to queue")
    if not isinstance(at, str) or not AT.fullmatch(at):
        raise ValueError("start time is HH:MM or an ISO time")
    if not isinstance(box, str) or not BOX.fullmatch(box):
        raise ValueError("a box is named by letters, digits, _ and -")
    return await change(config, "bench", "queue", *ids, "--at", at, "--box", box,
                        "--tasks", _tasks(tasks))


async def cancel(config, stamp: str) -> dict:
    return await change(config, "bench", "cancel", stamp)


async def estimate_cost(config, judge: object) -> dict:
    """What a model's judgement of every listed model would take, shown before it can start."""
    judge = judge_of(judge)
    ids = [r["id"] for r in (await listing(config))[0] if r["chat"]]
    return await change(config, "estimate", "cost", "--model", judge, *ids,
                        timeout=READ_TIMEOUT_S, judged=judge)


async def estimate_start(config, judge: object) -> dict:
    """Launch the judgement (a transient unit: the panel never waits); the state read back
    carries `estimate.state` once it has begun."""
    judge = judge_of(judge)
    ids = [r["id"] for r in (await listing(config))[0] if r["chat"]]
    return await change(config, "estimate", "start", "--model", judge, *ids, started=judge)


async def _bench_busy(box: str, model: str) -> str | None:
    """A queued or running benchmark on `box` that runs `model`; a bench list that cannot be
    read refuses too."""
    try:
        runs = (await _tool("bench", "list")).get("runs") or []
    except setup.SetupError as exc:
        return f"it cannot be told whether a benchmark is queued on {box}: {exc}"
    if any(r.get("box") == box and r.get("state") in ("queued", "running")
           and model in (r.get("models") or []) for r in runs):
        return f"a benchmark queued or running on {box} runs {model}; cancel it first"
    return None


async def remove(config, model: object) -> dict:
    """Delete a model from this disk or from a box; the answer is the state read back with
    `done: {removed, freed_bytes}` or `error`. The page asks twice (its own arming); every
    refusal that depends on the live state is made here and by hai-context, never trusted to it."""
    qid = qualified(model)
    try:
        if qid.startswith(LOCAL):
            choice = models.LOCAL_PREFIX + str(models.MODELS_DIR / f"{bare(qid)}.gguf")
            freed = models.remove_local(choice, await models.loaded_model())
        else:
            box = qid.split("/", 2)[1]
            if busy := await _bench_busy(box, bare(qid)):
                raise ValueError(busy)
            if needed := jobs.needing(config.jobs_toml, qid):
                raise ValueError(f"{bare(qid)} is needed by {', '.join(needed)}; point them at "
                                 "another model first")
            freed = (await sources.box_remove(config, box, bare(qid))).get("freed_bytes")
    except (ValueError, httpx.HTTPError, jobs.JobsError) as exc:
        return await answer(config, error=str(exc))
    return await answer(config, done={"removed": qid, "freed_bytes": freed})

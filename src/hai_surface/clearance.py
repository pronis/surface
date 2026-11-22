"""The Local model panel's clearance section: what each model may be given, the coding
rate measured for it, and the benches queued to measure more.

Nothing here decides or stores anything. hai-os's `machine/install/capabilities.py` is the one
writer of the owner's `capabilities.json` (and says which rule decided: `yours`, `table`, `size`,
`default`), `machine/bench/clearance.py` folds the measured rates and `machine/bench/clearance_bench.py`
estimates, queues, lists and cancels a bench on a model box. Each is spawned as an argv list through
`setup._json` (timeout, process group killed, one JSON value read), the way `setup.py` spawns
`engine_config.py`; a tool that fails shows as an `errors` entry, never a dead panel.

Every id comes off the socket: it is matched here before it reaches an argv, and a model id never
begins with `-`, so no tool reads it as a flag.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
from pathlib import Path

from hai_surface import setup

#: The five kinds of work hai-context routes by (`hai_context.identity.KINDS`). Copied, not imported:
#: a lane's code stays out of the others' imports (RULES.md). The tool refuses a sixth too.
KINDS = ("code", "research", "reasoning", "human", "memory")
#: `machine/bench/clearance_bench.py`'s own MODEL_ID. A box catalogue id has slashes (`Org/Model`).
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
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
}
PUBLISHED = "docs/research/data/2026-11-local-coding-bench/results.jsonl"
NO_RUNS = "no measured runs found"


def _root() -> Path:
    return Path(__file__).resolve().parent.parent.parent.parent


def command(tool: str, root: Path | None = None) -> list[str]:
    script, env = TOOLS[tool]
    override = os.environ.get(env)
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


async def read(models: list[str]) -> dict:
    """The panel's state for `models` (ids as the model list names them): per model the kinds it
    may take, the rule that decided and its measured rates; every bench run; and an `errors`
    entry for each tool that failed."""
    errors: dict[str, str] = {}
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
        _tool("capabilities", "list", *models, array=True),
        _tool("clearance", *fold),
        return_exceptions=True)
    rows: dict[str, dict] = {}
    if isinstance(got[0], BaseException):
        errors["kinds"] = _said(got[0])
    else:
        for row in got[0]:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                rows[row["id"]] = {"kinds": row.get("kinds") or [], "source": row.get("source"),
                                   "measured": None}
    rated = {}
    if isinstance(got[1], BaseException):
        if NO_RUNS not in str(got[1]):  # no rows yet is an empty table, not a failure
            errors["rates"] = _said(got[1])
    else:
        rated = got[1].get("models") or {}
    for model, row in rows.items():
        found = rated.get(_key(model))
        if isinstance(found, dict):
            row["measured"] = {"setups": found.get("setups") or {}, "verdict": found.get("verdict"),
                               "suggested": found.get("suggested")}
    return {"kinds": list(KINDS), "models": rows, "runs": runs, "errors": errors}


def _said(exc: BaseException) -> str:
    if isinstance(exc, setup.SetupError):
        return str(exc)
    raise exc  # a bug, not a tool failure: the gateway logs it and the panel shows its error


async def answer(models: list[str], **extra) -> dict:
    return {**await read(models), **extra}


async def change(models: list[str], tool: str, *args: str, timeout: float = WRITE_TIMEOUT_S,
                 **extra) -> dict:
    """Run one write, then read the state back; a refusal comes back in `error` beside the state
    the panel keeps showing."""
    try:
        done = await _tool(tool, *args, timeout=timeout)
    except setup.SetupError as exc:
        return await answer(models, error=str(exc))
    return await answer(models, **extra, done=done)


async def set_kinds(models: list[str], model: str, kinds: list[str]) -> dict:
    return await change(models, "capabilities", "set", model, *kinds)


async def reset(models: list[str], model: str) -> dict:
    return await change(models, "capabilities", "reset", model)


def _tasks(value: object) -> str:
    if value is None:
        return str(DEFAULT_TASKS)
    if type(value) is not int or not 1 <= value <= MAX_TASKS:
        raise ValueError(f"tasks is a whole number from 1 to {MAX_TASKS}")
    return str(value)


async def cost(models: list[str], bench: list[str], tasks: object) -> dict:
    """What a bench of `bench` would take, shown before it can be queued."""
    ids = model_ids(bench, most=8)
    if not ids:
        raise ValueError("tick at least one model to estimate")
    return await change(models, "bench", "cost", *ids, "--tasks", _tasks(tasks),
                        timeout=READ_TIMEOUT_S, models_costed=ids)


async def queue(models: list[str], bench: list[str], at: object, box: object, tasks: object) -> dict:
    ids = model_ids(bench, most=8)
    if not ids:
        raise ValueError("tick at least one model to queue")
    if not isinstance(at, str) or not AT.fullmatch(at):
        raise ValueError("start time is HH:MM or an ISO time")
    if not isinstance(box, str) or not BOX.fullmatch(box):
        raise ValueError("a box is named by letters, digits, _ and -")
    return await change(models, "bench", "queue", *ids, "--at", at, "--box", box,
                        "--tasks", _tasks(tasks))


async def cancel(models: list[str], stamp: str) -> dict:
    return await change(models, "bench", "cancel", stamp)

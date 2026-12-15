"""The coder panel's only door into the composition's coding lane: a subprocess, never an import.

`background/coder.py --goal` plans a goal with the planner tier (opus), runs each
task on the tier the plan names, judges it and commits it, all on a branch of its
own (`hai-coder/<run>`) cut from the repository's HEAD, so the owner's checkout is
never touched. It prints one JSON object on stdout and exits 1 when the run did
not finish, 2 when it could not start (`{"error": ...}`). This module runs that
command the way `research.py` runs research's, and reads past runs straight
off the disk.

A run spends money (a planner call plus one agent per task) and writes to a
repository, so the gateway checks everything a run could be refused for before a
process exists: the goal's length, a repository that is a git checkout under
`REPOS_ROOT`, and one run at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
from pathlib import Path

from surface.pronis_env import env as read_env

from .terminal import USER_BIN

#: The interpreter and script, resolved against the composition root (the directory
#: above `surface/`). `PRONIS_CODER_CLI` replaces the whole argv, which is how a
#: test points this at a stand-in.
DEFAULT_PYTHON = "engine/.venv/bin/python"
DEFAULT_SCRIPT = "background/coder.py"
#: Every repository a run may be pointed at sits under here (the owner's choice,
#: 2026-09-27): his projects, the composition and its sidecars. It is the folder the
#: The composition checkout sits in, wherever that is.
REPOS_ROOT = Path(__file__).resolve().parents[4]
#: `coder.GOAL_RUNS`, restated: each run's `result.json` is read from here.
RUNS = Path.home() / ".local" / "state" / "pronis" / "coder" / "runs"
MAX_GOAL = 4000
MAX_CHECK = 300
#: A plan holds up to eight tasks of up to fifteen minutes each, plus the clean-up;
#: past this the run is killed and reported, never left holding the slot.
TIMEOUT_S = 3 * 3600.0
#: How many past runs the panel lists.
LISTED = 10
#: A tier name as `background/tiers.toml` writes them. The lane checks the name against
#: its catalogue; this only keeps the page from handing it anything else.
TIER_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
#: `coder.py --list-tiers` loads one TOML file; past this the panel offers "auto" alone.
TIERS_TIMEOUT_S = 30.0


class CodingError(RuntimeError):
    """The run could not start, or did not answer with something usable."""


def command(root: Path | None = None) -> list[str]:
    override = read_env("PRONIS_CODER_CLI")
    if override:
        return shlex.split(override)
    base = root or Path(__file__).resolve().parent.parent.parent.parent
    return [str(base / DEFAULT_PYTHON), str(base / DEFAULT_SCRIPT)]


def repository(path: str, root: Path | None = None) -> Path:
    """The checkout a run may work on, or `CodingError` saying why not."""
    top = (root or REPOS_ROOT).resolve()
    here = Path(path).expanduser().resolve()
    if not here.is_relative_to(top):
        raise CodingError(f"a coding run works only on a repository under {top}")
    if not (here / ".git").exists():
        raise CodingError(f"{here} is not the top of a git repository")
    return here


def validate(
    goal: str,
    repo: str,
    check: str,
    root: Path | None = None,
    *,
    planner: str = "",
    coder: str = "",
) -> Path:
    if not goal or len(goal) > MAX_GOAL:
        raise CodingError(f"a coding goal must be 1-{MAX_GOAL} characters")
    if len(check) > MAX_CHECK:
        raise CodingError(f"a check command must be at most {MAX_CHECK} characters")
    for pick in (planner, coder):
        if pick and not TIER_NAME.fullmatch(pick):
            raise CodingError(f"{pick[:64]!r} is not a tier name")
    return repository(repo, root)


def _runner_path() -> str:
    # The service PATH alone misses programs installed under the owner's home.
    return os.pathsep.join([*(str(d) for d in USER_BIN), os.environ.get("PATH") or os.defpath])


def runner_notes() -> dict[str, str]:
    """Executable lookup only. A replacement lane may run on another machine."""
    if read_env("PRONIS_CODER_CLI"):
        return {}
    # background/coder.py checks these locations before searching the run's PATH.
    home = Path.home()
    mise = Path(os.environ.get("MISE_DATA_DIR") or home / ".local/share/mise")
    preferred = {
        "claude": (home / ".local/bin/claude",),
        "omp": (home / ".bun/bin/omp", mise / "installs/github-can1357-oh-my-pi/latest/omp"),
    }
    notes = {}
    for name, paths in preferred.items():
        program = next((str(p) for p in paths if p.exists()), name)
        found = shutil.which(program, path=_runner_path())
        notes[name] = f"{name} found" if found else f"{name} not found"
    return notes


def tiers(argv: list[str] | None = None) -> list[dict]:
    """The tiers a run may be given (`coder.py --list-tiers`), or none when the lane
    cannot say: the panel then offers only "auto", which is the run as it always was."""
    try:
        proc = subprocess.run(
            [*(argv or command()), "--list-tiers"],
            capture_output=True, text=True, timeout=TIERS_TIMEOUT_S, stdin=subprocess.DEVNULL,
        )
        listed = json.loads(proc.stdout).get("tiers")
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return []
    return listed if isinstance(listed, list) else []


def kill_group(proc: asyncio.subprocess.Process) -> None:
    """SIGKILL a child started with `start_new_session=True` and everything it forked.

    `proc.kill()` reaches only the child: a grandchild keeps the output pipe open
    and keeps running after its caller reported the timeout.
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


async def run(
    goal: str,
    repo: Path,
    check: str = "",
    *,
    token: str = "",
    planner: str = "",
    coder: str = "",
    web: bool = False,
    argv: list[str] | None = None,
    timeout: float = TIMEOUT_S,
) -> dict:
    """One `coder.py --goal` run; its JSON object back, or `CodingError`.

    `token` is the agents' own credential (principal `omp`), handed over as `PRONIS_TOKEN`: the omp
    executor reaches its model through context and asks the engine's gate
    before each tool call, and both authenticate it by that variable, exactly as
    the `omp-door` terminal does. `planner` and `coder` are tier names the owner picked;
    empty leaves the catalogue's planner and lets the plan pick each task's tier.
    `web` passes `--web`, opening the internet to the editing agents; off, they have no network."""
    tail = [
        f"--goal={goal}", "--cwd", str(repo), *([f"--check={check}"] if check else []),
        *([f"--planner={planner}"] if planner else []),
        *([f"--coder={coder}"] if coder else []), *(["--web"] if web else []),
    ]
    env = {**os.environ, **({"PRONIS_TOKEN": token} if token else {})}
    env["PATH"] = _runner_path()
    try:
        proc = await asyncio.create_subprocess_exec(
            *(argv or command()), *tail,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise CodingError(f"no coding lane at {exc.filename}") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        kill_group(proc)
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        raise CodingError(f"the coding run was stopped after {timeout / 3600:.0f}h") from None
    try:
        parsed = json.loads(out.decode(errors="replace"))
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
        raise CodingError(parsed["error"])
    if not isinstance(parsed, dict):
        detail = err.decode(errors="replace").strip().splitlines()
        raise CodingError(detail[-1] if detail else f"the coding lane exited {proc.returncode}")
    return parsed


def summary(result: dict) -> dict:
    """What the panel shows of one run: never the plan's full text."""
    tasks = result.get("tasks") or []
    return {
        "goal": str(result.get("goal") or "")[:200],
        "ok": bool(result.get("ok")),
        "reason": str(result.get("reason") or ""),
        "cost_usd": result.get("cost_usd"),
        "repo": result.get("repo"),
        "branch": result.get("branch"),
        "run": Path(str(result.get("run_dir") or "")).name,
        "tasks": len(tasks),
        "kept": sum(1 for t in tasks if isinstance(t, dict) and t.get("status") == "done"),
        "planner": result.get("planner"),
        "coder": result.get("coder"),
    }


def listing(runs: Path | None = None) -> dict:
    """The newest runs' summaries; a run with no readable `result.json` is still going or died."""
    found = []
    for path in sorted((runs or RUNS).glob("*/result.json"), reverse=True)[:LISTED]:
        with contextlib.suppress(OSError, ValueError):
            found.append(summary(json.loads(path.read_text(encoding="utf-8"))))
    return {"runs": found}

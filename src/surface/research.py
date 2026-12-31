"""The research tab's only door into research: a subprocess, never an import.

RULES.md keeps a lane's own code out of every other lane's imports, so the
gateway does not `import research` — it spawns research's own CLI, the
same way `voice.py` spawns voice's, and reads the one JSON object that CLI
promises on stdout. That keeps surface installable, and its own tests
runnable, on a box with no wiki, no model, and no `research` package at
all.

Every subcommand of `research` prints exactly one JSON object on stdout
and exits 1 with `{"error": ...}` on failure (research's own contract) —
this module trusts that shape rather than re-deriving it, and turns every way
that trust could be broken (a missing binary, a non-zero exit with nothing
parseable, a hung process) into one `ResearchError` the gateway can hand back
to the page that asked.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
import shutil
import signal
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from surface.pronis_env import env as read_env

logger = logging.getLogger(__name__)

#: research lives in its own venv and is deliberately not imported (see
#: module docstring) — a command, not a package, is what keeps pronis-surface
#: installable without it. Overridden whole with `PRONIS_RESEARCH_CLI`, which is
#: also how a test points this at a stand-in that needs no wiki.
DEFAULT_COMMAND = "../research/.venv/bin/pronis-research"
#: research's own cap on a question (piece A's contract). Read by the
#: gateway so a question too long to ever succeed is refused before a process
#: exists for it, rather than after one has been spawned and asked to fail.
MAX_QUESTION = 500
#: research's `synth.DEFAULT_MAX_SOURCES` and `synth.MAX_SOURCES`: how many
#: pages one run reads when the asker does not say, and the most it may ask for.
DEFAULT_SOURCES = 3
MAX_SOURCES = 12
#: A run can read the web and a model; a page holding a socket open on it
#: needs a bound, not a call that waits forever for one CLI invocation.
TIMEOUT_S = 600.0
#: research makes one model call per source, so a deeper run gets longer:
#: the bound is the larger of `TIMEOUT_S` and this much per source asked for. It is
#: research's longest wait for one model call (`synth.DEFAULT_TIMEOUT`, 240 s,
#: and `PRONIS_RESEARCH_MODEL_TIMEOUT_S` when set), so a run whose every call is slow
#: but inside that wait is not killed from here.
PER_SOURCE_S = 240.0
MODEL_TIMEOUT_ENV = "PRONIS_RESEARCH_MODEL_TIMEOUT_S"
#: research's `synth.MODEL_ENV`: the model its calls name; unset, this box's own card.
MODEL_ENV = "PRONIS_RESEARCH_MODEL"
#: research's opt-in that sends every call of a run to a cloud model (its `synth.ESCALATE_ENV`).
ESCALATE_ENV = "PRONIS_RESEARCH_ESCALATE"
#: The purposes that opt-in takes (its `synth.ESCALATABLE`).
ESCALATABLE = ("reason", "cheap")
#: Asks the CLI to print each step on stderr, prefixed, as it happens.
PROGRESS_ENV = "PRONIS_RESEARCH_PROGRESS"
PROGRESS_PREFIX = "progress: "
#: The places research's `--where` knows, and the one it searches when the
#: asker does not say (the CLI's own default too). `vault` is the owner's private
#: notes: the gateway admits it only from the cockpit or the engine after approval.
PLACES = ("web", "code", "docs", "vault")
DEFAULT_WHERE = ("web",)
#: research's selections (`synth.SELECTIONS`). With no `where`, the CLI's selection
#: picks the places (evidence weighs web, code and docs); the places it may pick at most.
SELECTIONS = ("fixed", "evidence")
MOST_PLACES = 3
#: research's depths (`synth.DEPTHS`). `extended` splits the question into at
#: most `synth.MAX_ANGLES` angles and reads the web once per angle.
DEPTHS = ("normal", "extended")
MAX_ANGLES = 4
#: `list` and `show` only read files off the disk. They get their own, far
#: shorter bound: sharing a run's ten minutes would leave a page that clicked a
#: row waiting that long on a CLI that has hung, for a read that should take
#: milliseconds.
READ_TIMEOUT_S = 30.0


class ResearchError(RuntimeError):
    """The CLI could not be run, or did not answer with something usable."""


def _resolve(env_var: str, default: str, repo_root: Path | None) -> list[str]:
    argv = shlex.split(read_env(env_var) or default)
    if not argv:
        raise ResearchError(f"{env_var} is empty")
    root = repo_root or Path(__file__).resolve().parent.parent.parent
    first = Path(argv[0])
    if not first.is_absolute():
        # Normalised, never `resolve()`d: a venv's `bin/research` can be a
        # symlink, and following it can land outside the venv whose
        # site-packages its shebang depends on — the same reasoning
        # `voice._resolve` carries for `bin/python`.
        candidate = Path(os.path.normpath(root / first))
        argv[0] = str(candidate) if os.sep in argv[0] else (shutil.which(argv[0]) or argv[0])
    return argv


def command(repo_root: Path | None = None) -> list[str]:
    """The research CLI's argv, resolved against this repo's own location.

    A relative default is resolved from `surface/`, so the composition
    works from a checkout without anything configured — and an absolute
    `PRONIS_RESEARCH_CLI` overrides it for a deployment laid out differently.
    """
    return _resolve("PRONIS_RESEARCH_CLI", DEFAULT_COMMAND, repo_root)


async def _invoke(
    argv: list[str],
    timeout: float,
    env: dict[str, str] | None = None,
    on_progress: Callable[[str], Awaitable[None]] | None = None,
) -> dict:
    """Run one subcommand, parse its one JSON object, or raise `ResearchError`.

    A stderr line carrying `PROGRESS_PREFIX` goes to ``on_progress`` as it arrives and is
    kept out of the error text; every other line is kept for the failure fallback.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Its own session, so a stop reaches the agents and model calls it started.
            start_new_session=True,
            env=env,
        )
    except FileNotFoundError as exc:
        raise ResearchError(f"no research CLI at {argv[0]} — is research installed?") from exc

    async def errors() -> bytes:
        kept = []
        async for raw in proc.stderr:
            line = raw.decode(errors="replace").rstrip()
            if on_progress is not None and line.startswith(PROGRESS_PREFIX):
                await on_progress(line.removeprefix(PROGRESS_PREFIX))
            else:
                kept.append(raw)
        return b"".join(kept)

    async def finish() -> tuple[bytes, bytes]:
        out, err = await asyncio.gather(proc.stdout.read(), errors())
        await proc.wait()
        return out, err

    try:
        out, err = await asyncio.wait_for(finish(), timeout)
    except TimeoutError:
        proc.kill()
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        raise ResearchError(f"research CLI timed out after {timeout:.0f}s") from None
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        raise
    stdout = out.decode(errors="replace").strip()
    try:
        parsed = json.loads(stdout) if stdout else None
    except ValueError:
        parsed = None
    if proc.returncode != 0:
        # research's own contract is `{"error": ...}` on stdout for a
        # failure it saw coming; fall back to stderr's last line for one it
        # did not, the same fallback `voice.transcribe` uses.
        if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
            raise ResearchError(parsed["error"])
        detail = err.decode(errors="replace").strip().splitlines()
        raise ResearchError(detail[-1] if detail else f"research CLI exited {proc.returncode}")
    if not isinstance(parsed, dict):
        raise ResearchError("research CLI printed something that was not one JSON object")
    return parsed


async def listing(argv: list[str] | None = None) -> dict:
    """The wiki's pages, newest first — `research list`."""
    return await _invoke([*(argv or command()), "list"], READ_TIMEOUT_S)


async def read(slug: str, argv: list[str] | None = None) -> dict:
    """One page by slug, panel and markdown both — `research show`."""
    return await _invoke([*(argv or command()), "show", slug], READ_TIMEOUT_S)


async def run(
    question: str,
    argv: list[str] | None = None,
    timeout: float | None = None,
    *,
    sources: int = DEFAULT_SOURCES,
    where: Sequence[str] | None = DEFAULT_WHERE,
    selection: str | None = None,
    depth: str | None = None,
    model: str | None = None,
    escalate: str | None = None,
    on_progress: Callable[[str], Awaitable[None]] | None = None,
    asked_by: str = "",
    local_models: bool = False,
) -> dict:
    """Ask a new question and write its answer into the wiki — `research ask`.

    Whether the question is one this should even be spawned for is the
    gateway's call (`MAX_QUESTION` and `MAX_SOURCES`, checked before a run
    starts, not here) — this function's job is only to run the CLI and hand
    back what it says. ``model``, when given, is the one every model call names;
    ``escalate``, one of ``ESCALATABLE``, sends every call to that cloud model instead, which
which
    research refuses unless ``where`` is the web alone, and "" sends none there;
    ``on_progress``, when given, gets each step of the run as it happens.
    ``local_models`` keeps every call on the owner's own computers: no critic, which ranks
    the search results on a cloud model in a research not yet updated (pronis D.207), and no `PRONIS_RESEARCH_ESCALATE` (a run Talk starts
    under the Talk limit, pronis D.207).
    """
    # One pass per place, plus one model call for the presentation step; an
    # extended run reads the web once per angle, and one more call splits them.
    # Each web pass also ranks its search results in one call.
    passes = len(where) if where else MOST_PLACES
    rankings = 1 if not where or "web" in where else 0
    if depth == "extended":
        passes += MAX_ANGLES - 1
        rankings *= MAX_ANGLES
    try:
        per = float(read_env(MODEL_TIMEOUT_ENV))
    except (TypeError, ValueError):  # unset, or text the CLI itself will refuse
        per = PER_SOURCE_S
    bound = timeout if timeout is not None else max(
        TIMEOUT_S, per * (sources * passes + rankings + (2 if depth == "extended" else 1))
    )
    tail = ["ask", "--max-sources", str(sources)]
    if where:  # none named: the CLI's selection picks the places
        tail += ["--where", ",".join(where)]
    if selection:
        tail += ["--selection", selection]
    if depth:
        tail += ["--depth", depth]
    if asked_by:  # "owner": the page goes in his Talk list
        tail += ["--asked-by", asked_by]
    if local_models:
        tail += ["--no-critic"]
    # `--` ends the options, so a question that starts with a dash is still the question.
    tail += ["--", question]
    extra = {MODEL_ENV: model} if model else {}
    if escalate is not None:  # "" keeps a purpose set in the environment off this run
        extra[ESCALATE_ENV] = escalate
    if local_models:
        extra[ESCALATE_ENV] = ""  # research reads an empty value as off
    if on_progress is not None:
        extra[PROGRESS_ENV] = "1"
    env = {**os.environ, **extra} if extra else None
    return await _invoke([*(argv or command()), *tail], bound, env, on_progress)

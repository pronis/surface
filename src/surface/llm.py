"""One completion, on whichever model the owner picked for the caller.

`brief.chat` (the Morning page) and `inbox.chat` (reply drafts) each posted to context's
local model. They now share this, so a picker steers both: the Morning picker's saved choice,
and a background job's `PRONIS_JOB_MODEL` (the tier the Background panel set; the runner exports
it). With no choice the request is the one they always sent, tuning included.

A tier is answered by the coding lane's `coder.py --ask`: one read-only call with no tools,
which records its run like any tier's.

A job that names a kind of work (`PRONIS_RUNNER_KIND`) sends it as `x-pronis-kind`, and context then
serves it only from a model cleared for that kind. When none it can reach is, the call raises as
before, and `exit_status` turns the job script's failure into exit 75, which the runner reads as
"wait for the inference box" rather than a failure: a briefing never falls back to the small model.
A model the job's own setting names that is not cleared never clears by waiting, so it ends the job
as exit 76 and a line saying which model and what to change.

The tuning the local 4B model needs (a frequency penalty, thinking off) is sent to the local model
only; another model gets the plain request.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time

import httpx

from surface import choices, desk_idle
from surface.pronis_env import env as read_env

logger = logging.getLogger(__name__)

CONTEXT_URL = "http://127.0.0.1:18701"
JOB_ENV = "PRONIS_JOB_MODEL"
ASK_TIMEOUT_S = 300.0
LOCAL_MODEL = "own-local"
# What a call with no model picked asks for: context's "whichever local model", the owner's
# inference box first, else this box's llama-server, so a box without one answers as before and
# one with a Tiiny never wakes the small model (the owner, 2026-11-12).
DEFAULT_MODEL = "any-local"
# context records it on the exchange, so the bar's GPU label can say which caller is
# using the model; the cloud ledger reads the same header.
TASK_HEADER = "x-pronis-task"
# Set by the job runner (the composition's background/runner.py) in every job it starts: a call made
# inside one is marked background, and the model's gate holds it behind the owner's own
# requests and, as `sharing.json` `background_yield` says, guests'. So is one made with nobody at
# the desktop: a Morning page left open writes the new day's text at 04:00, and as the owner's
# own request it cut a coding agent mid-reply (2026-12-11).
RUNNER_JOB_ENV = "PRONIS_RUNNER_JOB"
PRIORITY_HEADER = "x-pronis-priority"
# The kind of work a scheduled job sends (`kind` in the composition's `background/jobs.toml`),
# which the runner exports and context checks against the model's clearance (D.150). A call
# outside a job sends none, so a chat is served as before.
KIND_ENV = "PRONIS_RUNNER_KIND"
KIND_HEADER = "x-pronis-kind"
# context's 422 when no model it can reach is cleared for that kind: the small laptop model is
# not cleared for briefings, so the job waits for the inference box instead (owner, 2026-12-26).
NOT_CLEARED = "model_not_cleared"
# The exit status a job script ends with then: the runner's `NOT_CLEARED_EXIT` (sysexits'
# EX_TEMPFAIL). A job script imports nothing from the runner, so the number is written twice.
NOT_CLEARED_EXIT = 75
# A named model refused the same way: the runner's `NOT_CLEARED_NAMED_EXIT`, a failure with its own notice.
NOT_CLEARED_NAMED_EXIT = 76
# context cuts a running background request when the owner's arrives (D.166): 503, this
# error code, a Retry-After. The gate holds the asked-again request until the owner is done.
OWNER_FIRST = "owner_first"
CUT_TRIES = 4
CUT_WAIT_CAP_S = 300.0
CUT_WAIT_DEFAULT_S = 60.0
# A call that met a restart of context (500, a refused or dropped connection) or outran its
# read timeout behind the box's queue is posted again after these waits, then raises: one such
# call failed a whole morning brief that the next call would have served (2026-12-12).
TRANSIENT_WAITS_S = (30.0, 90.0)
TRANSIENT_STATUSES = (500, 502, 504)
# How long a background call may wait in the model box's gate before its own `timeout` starts to
# count: the call ahead (a Tiiny cuts a reply at 600 s) and the box's rest after it (context's
# `REST_MAX_S`, 300 s), twice, since a coding lane's next request can be queued ahead of it. A
# shorter wait ran out in the queue and the retry rejoined its back (work-summary, 2026-12-13).
BOX_TURN_S = 1800.0


# The latest call of this run that context refused as not cleared: (the model asked for, the kind).
# A job is one process, so this is the run's; `exit_status` reads and clears it.
_refusal: tuple[str, str] | None = None


def exit_status(code: int) -> int:
    """A job script's exit status: `code`, unless the run's last call was refused as
    `model_not_cleared`. `any-local` refused means no reachable model is cleared for the kind, which
    the box's return cures (75, wait). A model named outright refused is the job's own setting:
    the line printed says which, and it fails (76) instead of waiting for nothing."""
    global _refusal
    refusal, _refusal = _refusal, None
    if not code or refusal is None:
        return code
    model, kind = refusal
    if model == DEFAULT_MODEL:
        return NOT_CLEARED_EXIT
    print(f"{model} is not cleared for {kind} work: pick another model in the Background panel "
          "for this job, or clear it in the clearance panel")
    return NOT_CLEARED_NAMED_EXIT


def refused() -> bool:
    """Whether this run's latest call was refused as `model_not_cleared`. A refusal does not clear
    in seconds, so a caller stops asking instead of retrying; `exit_status` still reads it."""
    return _refusal is not None


class AskError(RuntimeError):
    """The tier did not answer; the message is what the lane said."""


def pick(*, settings: bool = False) -> str:
    """The id picked for this caller: a job's tier first, then the Morning setting."""
    job = read_env(JOB_ENV, "").strip()
    if job:
        return job if ":" in job or job.startswith(choices.BOX) else choices.TIER + job
    return choices.read_pick("morning") if settings else ""


def ask(tier: str, prompt: str, *, parent: str, timeout: float = ASK_TIMEOUT_S) -> dict:
    """`coder.py --ask <tier>`: its JSON answer, or `AskError`. `parent` tags the
    `runs.jsonl` row (`PRONIS_RUN_PARENT`), which is how the trust panel tells a chat turn
    from a coding run."""
    # Imported here: coding -> terminal -> sources -> llm would be a cycle at import time.
    from surface import coding
    if not coding.TIER_NAME.fullmatch(tier):
        raise AskError(f"{tier[:64]!r} is not a tier name")
    try:
        proc = subprocess.run(
            [*coding.command(), "--ask", tier], input=prompt, capture_output=True, text=True,
            timeout=timeout, env={**os.environ, "PRONIS_RUN_PARENT": parent},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AskError(f"the coding lane did not run: {exc}") from exc
    try:
        answer = json.loads(proc.stdout)
    except ValueError as exc:
        raise AskError(f"the coding lane answered no JSON (exit {proc.returncode})") from exc
    if not isinstance(answer, dict) or answer.get("error") or not answer.get("ok"):
        why = answer.get("error") if isinstance(answer, dict) else ""
        raise AskError(str(why or "the tier gave no answer"))
    return answer


def _local(tier: str) -> str:
    """The name to ask context for when this tier is a local model, which keeps the direct
    request and its tuning: `own-local`, or `any-local` (the owner's box first); else ""."""
    from surface import coding
    listed = next((t for t in coding.tiers() if t.get("name") == tier), None)
    if listed is None or choices.tier_kind(listed) != "local":
        return ""
    return LOCAL_MODEL if choices.on_llama(listed) else str(listed["model"]).removeprefix("hai/")


class LocalOnly(RuntimeError):
    """A call that must stay on the owner's computers met a cloud pick."""


def local_name(chosen: str) -> str:
    """The name to ask context for when `chosen` is a model on the owner's own computers
    (his box, or a local tier), with the local tuning; "" for the default and for anything else."""
    if chosen.startswith(choices.BOX):
        return chosen
    return _local(chosen.removeprefix(choices.TIER)) if chosen.startswith(choices.TIER) else ""


def _box_gone(token: str, model: str) -> bool:
    """True when the box lists its models and `model` is not one. A saved pick outlives the
    model it named: context stops the running model to start the missing one (2026-12-12).
    A list that cannot be read says nothing, so the pick stands."""
    try:
        response = httpx.get(f"{CONTEXT_URL}/v1/models", params={"shared": "boxes"},
                             headers={"Authorization": f"Bearer {token}"}, timeout=15.0)
        response.raise_for_status()
        return model not in {m.get("id") for m in response.json().get("data") or []}
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def _cut(response: httpx.Response) -> bool:
    if response.status_code != 503:
        return False
    try:
        return response.json()["error"]["code"] == OWNER_FIRST
    except (ValueError, KeyError, TypeError):
        return False


def _not_cleared(response: httpx.Response) -> bool:
    if response.status_code != 422:
        return False
    try:
        return response.json()["error"]["code"] == NOT_CLEARED
    except (ValueError, KeyError, TypeError):
        return False


def _wait(response: httpx.Response) -> float:
    try:
        return min(float(response.headers["Retry-After"]), CUT_WAIT_CAP_S)
    except (KeyError, ValueError):
        return CUT_WAIT_DEFAULT_S


def complete(token: str, system: str, user: str, *, max_tokens: int, local_extra: dict,
             timeout: float, settings: bool = False, parent: str = "surface",
             local_only: bool = False, waited_on: bool = False, sleep=time.sleep) -> str:
    """`waited_on`: a person asked from elsewhere (a chat on their phone) and waits for this, so
    an empty desk does not make it background work.

    The cloud-tier path sends no `x-pronis-kind`: it goes through `coder.py --ask`, which runs
    the tier with `kind=None`, and context never checks a cloud tier for clearance."""
    global _refusal
    _refusal = None  # this call's own answer decides, whichever path it takes
    chosen = pick(settings=settings)
    local = local_name(chosen)
    if local.startswith(choices.BOX) and _box_gone(token, local):
        logger.warning("%s is not on its box any more; asking for any-local instead", local)
        local = ""
    if chosen.startswith(choices.TIER) and not local:
        # Checked on the pick this call uses: the owner can change it mid-run.
        if local_only:
            raise LocalOnly("the pick names a cloud model")
        answer = ask(chosen.removeprefix(choices.TIER), f"{system}\n\n---\n\n{user}", parent=parent)
        return str(answer["text"])
    cuts = failures = 0
    kind = read_env(KIND_ENV, "").strip()
    while True:
        background = bool(read_env(RUNNER_JOB_ENV, "").strip()) or (
            not waited_on and desk_idle.unattended())
        try:
            response = httpx.post(
                f"{CONTEXT_URL}/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}", TASK_HEADER: parent,
                         **({PRIORITY_HEADER: "background"} if background else {}),
                         **({KIND_HEADER: kind} if kind else {})},
                json={
                    "model": local or DEFAULT_MODEL,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    "stream": False,
                    "max_tokens": max_tokens,
                    **local_extra,
                },
                timeout=timeout + (BOX_TURN_S if background else 0.0),
            )
        except httpx.TransportError:
            if failures == len(TRANSIENT_WAITS_S):
                raise
            sleep(TRANSIENT_WAITS_S[failures])
            failures += 1
            continue
        if response.status_code in TRANSIENT_STATUSES and failures < len(TRANSIENT_WAITS_S):
            sleep(TRANSIENT_WAITS_S[failures])
            failures += 1
            continue
        cuts += 1
        if not _cut(response) or cuts == CUT_TRIES:
            break
        sleep(_wait(response))
    _refusal = (local or DEFAULT_MODEL, kind) if kind and _not_cleared(response) else None
    response.raise_for_status()
    return str(response.json()["choices"][0]["message"].get("content") or "")

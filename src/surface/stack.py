"""Take the whole HAI OS interface down, from the cockpit's "Shut down HAI OS" button.

`pronis down` stops the window, the cockpit, the gateway (this process's own
parent unit among them) and the background jobs, and closes the terminals. It
runs as its own transient user unit, never as a child of the gateway, which
would die with `pronis-surface.service` before it reached the units after it, and
after a short pause so the page is answered first. `PRONIS_STACK_DOWN_CLI` replaces
the whole argv (a test's stand-in), as `PRONIS_RUNNER_CLI` does for jobs.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

from surface.pronis_env import env as read_env

#: Seconds between the answer going out and the first unit stopping.
PAUSE_S = 2
#: Where install.sh writes the wrapper when it is not on the service's PATH;
#: `haictl` is its old name, still the only one on a box that has not rerun install.sh.
HAICTL_FALLBACKS = (Path("~/.local/bin/pronis"), Path("~/.local/bin/haictl"))


class StackError(Exception):
    """The stop could not be started; the message is shown to the owner."""


def down() -> None:
    argv = shlex.split(read_env("PRONIS_STACK_DOWN_CLI", ""))
    if not argv:
        found = [shutil.which(p.name) or str(p.expanduser()) for p in HAICTL_FALLBACKS]
        haictl = next((f for f in found if Path(f).exists()), "")
        if not haictl or not shutil.which("systemd-run"):
            raise StackError("pronis or systemd-run is missing: run `pronis down` yourself")
        argv = ["systemd-run", "--user", "--collect", "--quiet", "--unit=hai-stack-down",
                "sh", "-c", f"sleep {PAUSE_S}; exec \"$0\" down", haictl]
    try:
        child = subprocess.Popen(  # noqa: S603
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise StackError(f"could not start pronis down: {exc}") from exc
    threading.Thread(target=child.wait, daemon=True).start()


#: git_sync, resolved against the composition root (the directory above `surface/`)
#: and run with the interpreter its own unit uses. `PRONIS_STACK_REFRESH_CLI` replaces it.
SYNC_PYTHON = "engine/.venv/bin/python"
SYNC_SCRIPT = "machine/sync/git_sync.py"
#: The dry run reads each unit's start time and diffs the checkouts; past this it is stuck.
SYNC_TIMEOUT_S = 60
#: The dry run's line for a unit whose code changed after it started (`_restart_units`).
WOULD_RESTART = re.compile(r"^([\w@.-]+): would restart — ")
#: Its tail when work in that unit holds a timer's restart, which the forced button cuts.
WOULD_CUT = re.compile(r"; would cut off: (.+)$")


def _sync_argv() -> tuple[list[str], bool]:
    """git_sync's argv, and whether it is a test's stand-in (`PRONIS_STACK_REFRESH_CLI`)."""
    override = shlex.split(read_env("PRONIS_STACK_REFRESH_CLI", ""))
    base = Path(__file__).resolve().parent.parent.parent.parent
    return override or [str(base / SYNC_PYTHON), str(base / SYNC_SCRIPT)], bool(override)


def check() -> dict:
    """What the button would do now: the units git_sync's dry run would restart, and the
    work in them it would cut off, one `unit: reason` each (empty when nothing would)."""
    argv, _ = _sync_argv()
    try:
        done = subprocess.run(  # noqa: S603
            [*argv, "--restart-only", "--dry-run"], capture_output=True, text=True,
            timeout=SYNC_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StackError(f"git_sync's check did not run: {exc}") from exc
    if done.returncode != 0:
        raise StackError(f"git_sync's check failed: {done.stderr.strip()[-300:]}")
    units, cuts = [], []
    for line in done.stdout.splitlines():
        if m := WOULD_RESTART.match(line):
            units.append(m.group(1))
            if cut := WOULD_CUT.search(line):
                cuts += [f"{m.group(1)}: {reason}" for reason in cut.group(1).split("; ")]
    return {"restarting": units, "cuts": cuts}


def refresh() -> dict:
    """Bring the running interface up to the code on disk, the smallest step that does it.

    git_sync's own check (`--restart-only --dry-run`) names the units whose committed
    code changed since they started; git_sync then restarts those alone, in a
    transient unit after a pause, since restarting `hai-surface` would kill a child
    of this process. The page reloads itself after the answer, which is all a
    change under `cockpit/` needs. Uncommitted edits are not seen, as git_sync
    does not see them. The restart is forced (`--force`): the owner pressed the button, so
    work in flight that holds a tick's restart is cut, and git_sync's line names it.
    """
    argv, override = _sync_argv()
    units = check()["restarting"]
    if not units:
        return {"restarting": []}
    if override:
        launch = [*argv, "--restart-only", "--force"]
    elif shutil.which("systemd-run"):
        launch = ["systemd-run", "--user", "--collect", "--quiet", "--unit=hai-stack-refresh",
                  "sh", "-c", f"sleep {PAUSE_S}; exec \"$@\" --restart-only --force", "sh", *argv]
    else:
        raise StackError("systemd-run is missing: restart the units yourself")
    try:
        child = subprocess.Popen(  # noqa: S603
            launch, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise StackError(f"could not start the restart: {exc}") from exc
    threading.Thread(target=child.wait, daemon=True).start()
    return {"restarting": units}

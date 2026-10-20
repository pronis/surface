"""Take the whole HAI OS interface down, from the cockpit's "Shut down HAI OS" button.

`haictl down` stops the window, the cockpit, the gateway (this process's own
parent unit among them) and the background jobs, and closes the terminals. It
runs as its own transient user unit, never as a child of the gateway, which
would die with `hai-surface.service` before it reached the units after it, and
after a short pause so the page is answered first. `HAI_STACK_DOWN_CLI` replaces
the whole argv (a test's stand-in), as `HAI_RUNNER_CLI` does for jobs.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

#: Seconds between the answer going out and the first unit stopping.
PAUSE_S = 2
#: Where install.sh writes the wrapper when it is not on the service's PATH.
HAICTL_FALLBACK = Path("~/.local/bin/haictl")


class StackError(Exception):
    """The stop could not be started; the message is shown to the owner."""


def down() -> None:
    argv = shlex.split(os.environ.get("HAI_STACK_DOWN_CLI", ""))
    if not argv:
        haictl = shutil.which("haictl") or str(HAICTL_FALLBACK.expanduser())
        if not Path(haictl).exists() or not shutil.which("systemd-run"):
            raise StackError("haictl or systemd-run is missing: run `haictl down` yourself")
        argv = ["systemd-run", "--user", "--collect", "--quiet", "--unit=hai-stack-down",
                "sh", "-c", f"sleep {PAUSE_S}; exec \"$0\" down", haictl]
    try:
        child = subprocess.Popen(  # noqa: S603
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise StackError(f"could not start haictl down: {exc}") from exc
    threading.Thread(target=child.wait, daemon=True).start()

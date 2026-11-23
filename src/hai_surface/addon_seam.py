"""What the enabled addons contribute, read from hai-os's `machine/addons/addons.py`.

hai-surface's venv lacks hai-os's `background/` and `machine/` packages, so the
seam is reached the one way every reader of it may: run `addons.py contributions`
and parse its JSON (`machine/addons/README.md`). Stdlib only, so the cockpit's
static server can load this file by path too.

A failing `addons.py` raises `AddonSeamError`; callers show it. Nothing here
swallows it into "no addons", because that would silently drop an addon's jobs
and panels. The one exception is a tree with no `addons.py` at all (a bare
`jobs.toml` in a test or a hand-made folder): there is no seam to ask.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

#: A panel poll and a Background poll arrive together; a few seconds of reuse
#: keeps that to one subprocess, and an enable shows within the same few seconds.
TTL = 3.0
TIMEOUT = 10
_cache: dict[tuple, tuple[float, dict]] = {}


class AddonSeamError(RuntimeError):
    """`addons.py contributions` did not answer with usable JSON."""


def root_of(jobs_toml: str | Path) -> Path:
    """The hai-os root: `jobs.toml` lives in `<root>/background/` (the composition root may be a symlink)."""
    return Path(jobs_toml).expanduser().resolve().parents[1]


def contributions(root: str | Path) -> dict:
    """The enabled addons' contributions, `{}` when `root` carries no addons seam."""
    script = Path(root) / "machine/addons/addons.py"
    if not script.is_file():
        return {}
    # The state file, catalogue and repos root are all found through these.
    key = (str(script), *(os.environ.get(n) for n in ("HOME", "HAI_ADDONS_CATALOGUE", "HAI_REPOS")))
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < TTL:
        return hit[1]
    try:
        done = subprocess.run([sys.executable, str(script), "contributions"], capture_output=True,
                              text=True, timeout=TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AddonSeamError(f"addons.py contributions did not run: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stdout.strip() or done.stderr.strip())[:300]
        raise AddonSeamError(f"addons.py contributions failed ({done.returncode}): {detail}")
    try:
        found = json.loads(done.stdout)
    except ValueError as exc:
        raise AddonSeamError(f"addons.py contributions printed no JSON: {exc}") from exc
    if not isinstance(found, dict):
        raise AddonSeamError("addons.py contributions printed no object")
    _cache[key] = (now, found)
    return found


def clear_cache() -> None:
    _cache.clear()

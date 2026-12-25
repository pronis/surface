"""What the enabled addons contribute, read from the composition's `machine/addons/addons.py`.

surface's venv lacks the composition's `background/` and `machine/` packages, so the
seam is reached the one way every reader of it may: run `addons.py contributions`
and parse its JSON (`machine/addons/README.md`). Stdlib only, so the cockpit's
static server can load this file by path too.

A failing `addons.py` raises `AddonSeamError`; callers show it. Nothing here
swallows it into "no addons", because that would silently drop an addon's jobs
and panels. The one exception is a tree with no `addons.py` at all (a bare
`jobs.toml` in a test or a hand-made folder): there is no seam to ask.

`load_handlers` is the one function here that is not stdlib-only in effect: it imports the
enabled addons' surface handler modules (`[surface]` in `addon.toml`) and runs only
inside the gateway process, never in the cockpit's static server.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

try:
    from surface.pronis_env import env as read_env
except ImportError:  # loaded by path by the cockpit's static server, beside pronis_env.py
    _spec = importlib.util.spec_from_file_location("pronis_env", Path(__file__).with_name("pronis_env.py"))
    _pronis_env = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_pronis_env)
    read_env = _pronis_env.env

#: A panel poll and a Background poll arrive together; a few seconds of reuse
#: keeps that to one subprocess, and an enable shows within the same few seconds.
logger = logging.getLogger(__name__)
TTL = 3.0
TIMEOUT = 10
_cache: dict[tuple, tuple[float, dict]] = {}
#: The handler modules `load_handlers` imported and kept, for `pumps`.
_loaded: list[str] = []


class AddonSeamError(RuntimeError):
    """`addons.py contributions` did not answer with usable JSON."""


def root_of(jobs_toml: str | Path) -> Path:
    """The composition root: `jobs.toml` lives in `<root>/background/` (the composition root may be a symlink)."""
    return Path(jobs_toml).expanduser().resolve().parents[1]


def contributions(root: str | Path) -> dict:
    """The enabled addons' contributions, `{}` when `root` carries no addons seam."""
    return _ask(root, "contributions")


def images(root: str | Path) -> dict:
    """`{addon id: image file}` for every checked-out addon that has one, enabled or not."""
    return _ask(root, "images")


def _ask(root: str | Path, command: str) -> dict:
    script = Path(root) / "machine/addons/addons.py"
    if not script.is_file():
        return {}
    # The state file, catalogue and repos root are all found through these.
    key = (str(script), command, os.environ.get("HOME"), read_env("PRONIS_ADDONS_CATALOGUE"), read_env("PRONIS_REPOS"))
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < TTL:
        return hit[1]
    try:
        done = subprocess.run([sys.executable, str(script), command], capture_output=True,
                              text=True, timeout=TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AddonSeamError(f"addons.py {command} did not run: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stdout.strip() or done.stderr.strip())[:300]
        raise AddonSeamError(f"addons.py {command} failed ({done.returncode}): {detail}")
    try:
        found = json.loads(done.stdout)
    except ValueError as exc:
        raise AddonSeamError(f"addons.py {command} printed no JSON: {exc}") from exc
    if not isinstance(found, dict):
        raise AddonSeamError(f"addons.py {command} printed no object")
    _cache[key] = (now, found)
    return found


def clear_cache() -> None:
    _cache.clear()


def pumps(gateway) -> list:
    """The background loops the loaded handler modules ask the gateway to run: a module may define
    `pumps(gateway) -> list[async callable]`, and `__main__` supervises each beside core's own.
    A module that raises here is logged and contributes none; core's loops are unaffected."""
    found = []
    for name in _loaded:
        make = getattr(sys.modules.get(name), "pumps", None)
        if make is None:
            continue
        try:
            found.extend(make(gateway))
        except Exception:  # noqa: BLE001 - a broken addon must not take the gateway down
            logger.exception("addon module %r: its pumps were not started", name)
    return found


def load_handlers(root: str | Path) -> list[str]:
    """Import every enabled addon's `[surface] handlers` modules into the gateway's `HANDLERS`.

    Called once at startup, after core's own handlers are registered. A module is all or nothing:
    one that raises on import, names a kind core (or an earlier addon) already handles
    (`handles` refuses a duplicate; there is no override, an addon cannot replace a core kind),
    or registers a kind open to `ANY` token (an agent's token must not reach an addon's
    handler) is logged, its kinds are taken back out of the table, and core keeps running.
    Returns the modules that loaded; `pumps` then asks them for their background loops. An addons seam that fails is logged and loads nothing.
    """
    from surface import chats, mail_picks, panels, suggestions
    from surface.handlers import ANY, HANDLERS

    try:
        entries = contributions(root).get("surface", [])
    except AddonSeamError as exc:
        logger.error("addon handlers not loaded: %s", exc)
        return []
    loaded = []
    _loaded.clear()
    for entry in entries:
        for directory in entry["pythonpath"]:
            if directory not in sys.path:
                sys.path.append(directory)  # last: an addon never shadows core or the stdlib
        for name in entry["handlers"]:
            before, providers, hooks = dict(HANDLERS), suggestions.snapshot(), chats.snapshot()
            picks, answers = mail_picks.snapshot(), panels.snapshot()
            try:
                importlib.import_module(name)
                bad = [k for k, h in HANDLERS.items() if k not in before and h.principal == ANY]
                if bad:
                    raise ValueError(f"kinds {bad} are open to every token; an addon may not do that")
            except Exception:  # noqa: BLE001 - a broken addon must not take the gateway down
                logger.exception("addon %r: handler module %r refused, skipped", entry["addon"], name)
                HANDLERS.clear()
                HANDLERS.update(before)
                suggestions.restore(providers)  # a refused module's providers go with its kinds
                chats.restore(hooks)
                mail_picks.restore(picks)
                panels.restore(answers)
                sys.modules.pop(name, None)
            else:
                loaded.append(name)
                _loaded.append(name)
    return loaded

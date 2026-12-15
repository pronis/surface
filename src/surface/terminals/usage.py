"""How much of this computer each Claude Code tab uses, and which one uses the most.

tmux puts every pane in a systemd scope of its own, so the kernel already counts what a tab and
everything it started hold. A box where it does not (no user systemd) has no figures here: a
shared cgroup would put one tab's use on another's name.
"""

from __future__ import annotations

import time
from pathlib import Path

from surface.terminals import tmux

PROC, CGROUPS = Path("/proc"), Path("/sys/fs/cgroup")
#: The processor's share is the difference of two readings this far apart.
SAMPLE_S = 0.5
#: Under this a tab is not the cause, whichever comes first: bytes, and processor cores.
LEAST = {"memory": 1e9, "cpu": 1.0}


def _scope(pid: str) -> Path | None:
    """The pane's own scope. A program in it can have made groups of its own further down
    (a nested systemd does), and the scope counts those too."""
    try:
        lines = (PROC / pid / "cgroup").read_text().splitlines()
    except OSError:
        return None
    parts = next((line[3:].strip("/").split("/") for line in lines if line.startswith("0::")), [])
    for i, part in enumerate(parts):
        if part.startswith("tmux-spawn-") and part.endswith(".scope"):
            return CGROUPS.joinpath(*parts[: i + 1])
    return None


def _scopes() -> dict[str, Path]:
    """Every live Claude Code tab and its scope."""
    listed = tmux._tmux("list-panes", "-a", "-F", "#{session_name}\t#{pane_pid}\t#{pane_dead}")
    out = {}
    for line in listed.stdout.splitlines() if listed.returncode == 0 else ():
        name, pid, dead = (line.split("\t") + ["", ""])[:3]
        match = tmux.SESSION_RE.match(name)
        if match and dead != "1" and tmux.canonical_key(match.group("key")) in tmux.CLAUDE_KEYS:
            if scope := _scope(pid):
                out[name] = scope
    return out


def _memory(scope: Path) -> float:
    """RAM and swap the tab's programs hold. `memory.current` would add the files they read,
    which the kernel drops by itself: a tab that only searched a repository looks like the worst."""
    stat = dict(line.split() for line in (scope / "memory.stat").read_text().splitlines())
    swap = scope / "memory.swap.current"
    return float(stat["anon"]) + (float(swap.read_text()) if swap.exists() else 0.0)


def _cpu_s(scope: Path) -> float:
    stat = dict(line.split() for line in (scope / "cpu.stat").read_text().splitlines())
    return float(stat["usage_usec"]) / 1e6


def _each(read, scopes: dict[str, Path]) -> dict[str, float]:
    out = {}
    for name, scope in scopes.items():
        try:
            out[name] = read(scope)
        except (OSError, KeyError, ValueError):
            continue  # closed meanwhile, or a kernel that does not count this
    return out


def used(kind: str) -> dict[str, float]:
    """What each tab uses now: bytes of memory, or processor cores."""
    scopes = _scopes()
    if kind == "memory":
        return _each(_memory, scopes)
    before, began = _each(_cpu_s, scopes), time.monotonic()
    if not before:
        return {}
    time.sleep(SAMPLE_S)
    after, took = _each(_cpu_s, scopes), time.monotonic() - began
    return {name: (after[name] - before[name]) / took for name in after if name in before}


def heaviest(kind: str) -> tuple[str, float] | None:
    """The tab that uses the most, or None when none uses enough to be the cause."""
    figures = used(kind)
    name = max(figures, key=figures.__getitem__, default=None)
    return (name, figures[name]) if name and figures[name] >= LEAST[kind] else None

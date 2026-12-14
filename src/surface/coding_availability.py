"""Non-invasive coding availability for the cockpit.

This is deliberately not a readiness check: it performs no provider request,
credential inspection, installation, or executable invocation.  It publishes
only fixed enums, never command output or paths.
"""

from __future__ import annotations

import shutil
from typing import Any

from surface.terminals import records, tmux

AGENTS = ("claude", "omp")
AVAILABLE = "available"
UNAVAILABLE = "unavailable"
NOT_CHECKED = "not_checked"
NOT_VERIFIED = "not_verified"


def _agent_for_launcher(key: str) -> str | None:
    if key in tmux.CLAUDE_KEYS:
        return "claude"
    if key in records.OMP_KEYS:
        return "omp"
    return None


def _valid_launcher_table(table: Any) -> dict[str, dict[str, Any]]:
    """Keep only records that `_terminal_agents` can safely inspect.

    The loaded table is normally validated by `load_table`, but availability is
    a read-only status endpoint and must fail closed if that contract is broken.
    Validate data here instead of catching errors from launcher processing, so
    faults in that processing remain visible.
    """
    if not isinstance(table, dict):
        return {}
    valid: dict[str, dict[str, Any]] = {}
    for key, spec in table.items():
        if not isinstance(key, str) or not isinstance(spec, dict):
            continue
        argv = spec.get("argv")
        env = spec.get("env")
        token_env = spec.get("token_env")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(arg, str) for arg in argv)
            or not isinstance(env, dict)
            or not all(isinstance(name, str) and isinstance(value, str) for name, value in env.items())
            or token_env is not None and not isinstance(token_env, str)
        ):
            continue
        valid[key] = spec
    return valid


def _terminal_agents(table: Any) -> list[dict[str, str]]:
    """Return PATH-presence only for the first supported launcher per agent.

    `which` is a filesystem/PATH lookup.  In particular, this function must
    never run `--version`: command output may contain private data and a launch
    is neither configuration nor provider readiness evidence.
    """
    availability = {agent: NOT_CHECKED for agent in AGENTS}
    table = _valid_launcher_table(table)
    launchers = records.launchers_taking_prefill(table)
    for key in launchers:
        agent = _agent_for_launcher(key)
        if agent is None or availability[agent] != NOT_CHECKED:
            continue
        spec = table[key]
        argv = spec["argv"]
        env = tmux._child_env(spec, "")
        found = shutil.which(argv[0], path=env.get("PATH"))
        availability[agent] = AVAILABLE if found else UNAVAILABLE
    return [{"agent": agent, "availability": availability[agent]} for agent in AGENTS]


def _report(agents: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "terminal": {"readiness": NOT_VERIFIED, "agents": agents},
        # The coding lane's configured tiers, account and provider reachability
        # are intentionally not inferred from terminal launchers.
        "coder": {"availability": NOT_CHECKED, "readiness": NOT_VERIFIED},
        # A future provider request must be a separate, owner-consented feature.
        "live_probe": {"state": "not_available", "call_made": False},
    }


def not_checked() -> dict[str, Any]:
    """The safe reply when the local launcher table cannot be read."""
    return _report([{"agent": agent, "availability": NOT_CHECKED} for agent in AGENTS])


def from_terminal_table(table: Any) -> dict[str, Any]:
    """Describe static availability without making any readiness claim."""
    return _report(_terminal_agents(table))

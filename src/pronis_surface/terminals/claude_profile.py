"""A launcher's shared Claude Code setup, loaded from a checkout instead of a config folder.

`[terminals.claude-hai]` names `claude_profile`, the `hai-memoryfield/claude` folder
that `install-profile.sh` would otherwise copy into a `CLAUDE_CONFIG_DIR` of its own.
A config folder of its own means a second login and sessions where nothing in the
cockpit reads them, so the tab keeps `~/.claude` and is handed the profile as flags:

- its `--settings` file becomes the profile's `settings.json` with the launcher's own
  file laid over it (hooks appended, `claudeMdExcludes` unioned, other keys replaced);
- `--append-system-prompt-file` carries the profile's `CLAUDE.md` and the rule it loads
  every session.

The profile's hook and status-line commands say `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/…`,
which outside a profile is the person's own folder and holds none of those scripts on
another box, so they are rewritten to the checkout. Built at every spawn: a pull that
changes the profile reaches the next tab with nothing to regenerate.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pronis_surface import statefile

#: How the profile's commands name their own folder (`install-profile.sh` layout).
CONFIG_DIR_REF = "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
#: Rules Claude Code would load from a config folder's `rules/` every session; the
#: situational ones arrive through the profile's own `context-rules.sh`.
ALWAYS_RULES = ("memory.md",)
#: Characters that would end or expand the double-quoted path inside a command.
UNSAFE = set('"$`\\')


def out_dir() -> Path:
    """Per box and never synced: the files name this checkout's absolute paths."""
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "hai" / "claude-hai"


def _rewrite(value: Any, profile: str) -> Any:
    if isinstance(value, str):
        return value.replace(CONFIG_DIR_REF, profile)
    if isinstance(value, list):
        return [_rewrite(v, profile) for v in value]
    if isinstance(value, dict):
        return {k: _rewrite(v, profile) for k, v in value.items()}
    return value


def merged_settings(profile: Path, overlay: Path) -> dict[str, Any]:
    """The profile's settings with the launcher's file over them."""
    if UNSAFE & set(str(profile)):
        raise ValueError(f"profile path {profile} cannot be quoted inside a hook command")
    base = json.loads((profile / "settings.json").read_text())
    over = json.loads(overlay.read_text())
    for key in ("hooks", "statusLine"):
        if key in base:
            base[key] = _rewrite(base[key], str(profile))
    out = {**base, **{k: v for k, v in over.items() if k not in ("hooks", "claudeMdExcludes")}}
    hooks = {event: list(groups) for event, groups in (base.get("hooks") or {}).items()}
    for event, groups in (over.get("hooks") or {}).items():
        hooks.setdefault(event, []).extend(groups)
    out["hooks"] = hooks
    excludes = [*(base.get("claudeMdExcludes") or []), *(over.get("claudeMdExcludes") or [])]
    out["claudeMdExcludes"] = list(dict.fromkeys(excludes))
    return out


def merged_prompt(profile: Path) -> str:
    parts = [(profile / "CLAUDE.md").read_text()]
    parts += [(profile / "rules" / name).read_text() for name in ALWAYS_RULES if (profile / "rules" / name).is_file()]
    return "\n\n".join(p.rstrip() for p in parts) + "\n"


def apply(argv: list[str], profile: str) -> list[str]:
    """`argv` with its `--settings` value swapped for the merged file and the prompt flag added.

    A missing or unreadable profile raises, so the tab fails to open with the reason
    rather than starting a Claude Code that silently lacks the setup.
    """
    root = Path(profile)
    argv = list(argv)
    if "--settings" not in argv:
        raise ValueError("a launcher with a claude_profile needs a --settings file to lay over it")
    i = argv.index("--settings") + 1
    target = out_dir()
    target.mkdir(parents=True, exist_ok=True)
    settings_path, prompt_path = target / "settings.json", target / "prompt.md"
    statefile.write_json(settings_path, merged_settings(root, Path(argv[i])), indent=2)
    statefile.write_text(prompt_path, merged_prompt(root))
    argv[i] = str(settings_path)
    return [*argv, "--append-system-prompt-file", str(prompt_path)]

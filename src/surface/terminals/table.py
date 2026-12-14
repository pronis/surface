"""The launcher allowlist: what a terminal may start, and the custom entries the cockpit adds."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from surface import statefile
from surface.config import DEFAULT_DREAM_TOML
from surface.pronis_env import env as read_env
from surface.sources import read_dial

DEFAULT_TABLE = Path(__file__).resolve().parent.parent.parent.parent / "terminals.toml"


class TerminalError(RuntimeError):
    """The launcher table cannot be used as given.

    `install` names the composition companion app that would provide a missing
    program, so the tab can offer to install it."""

    def __init__(self, message: str, install: str | None = None) -> None:
        super().__init__(message)
        self.install = install


#: A custom terminal's own key: lowercase, short, no path or shell characters
#: — it becomes both a TOML table name and a tmux session-name component
#: (`SESSION_RE`), so the same shape that keeps a launcher key safe there
#: keeps one typed in from the cockpit safe here too.
CUSTOM_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")

#: The programs that run whatever text arrives on the socket with nobody asking
#: first. `claude` and `omp` ask the owner before each command, so a stolen
#: token still needs him in the loop; these do not, and so they exist in the
#: table only for a run that opted in with PRONIS_TERMINAL_SHELL=1 — whether the
#: entry is the shipped `shell` or one typed into the cockpit's "+".
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "fish", "ksh"})


#: Shipped launchers that reach a shell from inside (`nvim`'s `:!` and `:terminal`;
#: 0.12 has no `-Z` restricted mode), dropped from the table like `shell` itself.
OPT_IN_LAUNCHERS = ("shell", "nvim")


def shell_opted_in() -> bool:
    if read_env("PRONIS_TERMINAL_SHELL") == "1":
        return True
    # On the experimental dial `claude` runs with --dangerously-skip-permissions
    # (`tmux._argv_for`): a token holder already has an unasked shell there.
    dream = read_env("PRONIS_SURFACE_DREAM_TOML", DEFAULT_DREAM_TOML)
    return read_dial(dream) == "experimental"


def reads_commands_interactively(argv: list[str]) -> bool:
    """A shell with nothing to run but what is typed into it. `sh -c '...'` is
    a fixed script, the documented way to put a pipe or a static file in a
    tab, and runs only what was frozen, so it passes.

    shortcut: `sh -c 'bash'` still opens a shell; the owner typed that one
    on purpose and the gate is for the one-click entry, not for him."""
    if Path(argv[0]).name not in SHELLS:
        return False
    return not any(
        a == "--command" or (a.startswith("-") and not a.startswith("--") and "c" in a)
        for a in argv[1:]
    )


def _expand_home(arg: str) -> str:
    """`~/x` expanded — in a bare argument, and after a `--flag=` too.

    `--hook=~/…` is one argv entry, so testing only the first character left it
    unexpanded and the table had to carry an absolute path, which is then the
    author's home directory on everyone else's box.
    """
    if arg.startswith("~"):
        return str(Path(arg).expanduser())
    flag, sep, rest = arg.partition("=")
    if sep and rest.startswith("~"):
        return f"{flag}={Path(rest).expanduser()}"
    return arg


def _parse_terms(raw_terms: Any) -> dict[str, dict[str, Any]]:
    """One file's `[terminals.*]` tables, expanded and checked.

    Shared by `terminals.toml` and the custom table so both are held to the
    one rule that makes either trustworthy: an entry that cannot be parsed
    raises rather than being dropped.
    """
    if not isinstance(raw_terms, dict):
        raise TerminalError("terminals must be a table")
    table: dict[str, dict[str, Any]] = {}
    for key, spec in raw_terms.items():
        if not isinstance(spec, dict):
            raise TerminalError(f"terminals.{key} must be a table")
        argv = spec.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise TerminalError(f"terminals.{key}.argv must be a non-empty list of strings")
        env = spec.get("env")
        if env is not None and not isinstance(env, dict):
            raise TerminalError(f"terminals.{key}.env must be a table")
        token_env = spec.get("token_env")
        if token_env is not None and not isinstance(token_env, str):
            raise TerminalError(f"terminals.{key}.token_env must be a string")
        table[key] = {
            # `~` expanded here rather than written out, so the table is the
            # same file on every box, not only the one it was written on.
            "argv": [_expand_home(a) for a in argv],
            # Resolved: the table names the root link, and a tab started in the
            # link would key its Claude and omp sessions by a second path.
            "cwd": str(Path(spec.get("cwd", "~")).expanduser().resolve()),
            # TOML values were deliberately coerced to strings before this
            # validation existed; keep that table contract while requiring env
            # itself to be a table before calling `.items()` on it.
            "env": {str(k): str(v) for k, v in (env or {}).items()},
            "title": spec.get("title") or key,
            # Named rather than pasted, so the table never holds the secret and
            # a reader of this file can see exactly which launchers get it.
            "token_env": token_env,
            # A shared Claude Code setup handed over as flags (`claude_profile.py`).
            "claude_profile": _expand_home(spec["claude_profile"]) if spec.get("claude_profile") else None,
            # The launcher script the agent runs inside (the composition's `machine/policy/tab_sandbox.py`).
            "sandbox": _expand_home(spec["sandbox"]) if spec.get("sandbox") else None,
        }
    return table


def profile_launchers(table: dict[str, dict[str, Any]]) -> dict[str, str]:
    """omp profile name to the first launcher that passes `--profile <name>`:
    the key that resumes a session found under that profile."""
    out: dict[str, str] = {}
    for key, spec in table.items():
        argv = spec["argv"]
        for flag, value in zip(argv, [*argv[1:], ""], strict=True):
            if flag == "--profile" and value:
                out.setdefault(value, key)
            elif flag.startswith("--profile="):
                out.setdefault(flag.partition("=")[2], key)
    return out


def _user_table_path(default_path: Path) -> Path:
    """Beside `terminals.toml` itself, never a fixed repo path: a test that
    points `load_table` at a `tmp_path` copy must not also pick up whatever
    custom entries this machine's real cockpit has saved."""
    return default_path.parent / "user_terminals.toml"


def _load_user_terms(user_path: Path) -> dict[str, Any]:
    if not user_path.exists():
        return {}
    try:
        raw = tomllib.loads(user_path.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise TerminalError(f"{user_path} is not valid TOML: {exc}") from exc
    return raw.get("terminals", {})


def load_table(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The allowlist, parsed and checked: the shipped table plus whatever the
    cockpit has frozen into the custom one beside it (`add_custom_terminal`).

    Raises rather than silently dropping a malformed entry: a launcher table
    that half-loads is a table whose contents nobody can predict from reading
    it, which is the one property it exists to have.
    """
    path = path or Path(read_env("PRONIS_SURFACE_TERMINALS") or DEFAULT_TABLE)
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError as exc:
        raise TerminalError(f"no launcher table at {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise TerminalError(f"{path} is not valid TOML: {exc}") from exc

    table = _parse_terms(raw.get("terminals", {}))
    # A custom key never shadows a shipped one: the shipped table is edited by
    # hand and reviewed like any other file here, the custom one is written by
    # this process on the owner's own say-so, and the two must never resolve
    # to the same launcher by write order.
    user_terms = _parse_terms(_load_user_terms(_user_table_path(path)))
    table.update({k: v for k, v in user_terms.items() if k not in table})
    # `shell` runs a login shell with no allowlist inside it (`SHELLS`): it
    # stays in the table only when the owner has opted in for this run.
    if not shell_opted_in():
        for key in OPT_IN_LAUNCHERS:
            table.pop(key, None)
    return table


def _render_user_table(terms: dict[str, Any]) -> str:
    parts = [
        "# Custom terminals, added from the cockpit's own \"+\" and frozen here.\n"
        "# Edited by surface when you add or remove one there — hand-editing\n"
        "# this file works too, but the cockpit never re-reads a key it already\n"
        "# wrote, so change a command by removing the entry and adding it again.\n"
    ]
    for key in sorted(terms):
        spec = terms[key]
        argv_toml = ", ".join(json.dumps(a, ensure_ascii=False) for a in spec["argv"])
        parts.append(
            f"\n[terminals.{key}]\n"
            f"title = {json.dumps(spec.get('title') or key, ensure_ascii=False)}\n"
            f"argv = [{argv_toml}]\n"
            f"cwd = {json.dumps(spec.get('cwd') or '~', ensure_ascii=False)}\n"
        )
    return "".join(parts)


def _save_user_table(user_path: Path, terms: dict[str, Any]) -> None:
    """Write the custom table, only if what is written reads back: a file
    `load_table` cannot parse leaves no terminal able to open on any connect."""
    text = _render_user_table(terms)
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise TerminalError(f"refusing to write a custom table that does not parse: {exc}") from exc
    statefile.write_text(user_path, text)


def add_custom_terminal(
    key: str, title: str, argv: list[str], *, default_path: Path | None = None
) -> dict[str, dict[str, Any]]:
    """Freeze one fixed command into the custom table, once.

    There is deliberately no "edit": a key already in the shipped or the
    custom table is refused outright, so the only way to change a command is
    `remove_custom_terminal` then this again — "set once, cancel after" is a
    write-then-frozen entry, not an editable one, since an editable command
    reopens the exact hole `terminals.toml`'s own header warns about: the
    socket choosing what runs rather than only which allowed thing does.
    """
    default_path = default_path or Path(read_env("PRONIS_SURFACE_TERMINALS") or DEFAULT_TABLE)
    if not CUSTOM_KEY_RE.match(key):
        raise TerminalError(f"{key!r} is not a valid terminal name")
    if not argv or not all(isinstance(a, str) and a.strip() for a in argv):
        raise TerminalError("a custom terminal needs a command")
    # The same gate the shipped `shell` entry passes: a custom `bash` is that
    # entry under another name, and the "+" must not be the way around it.
    if reads_commands_interactively(argv) and not shell_opted_in():
        raise TerminalError(
            f"{argv[0]!r} is a shell, which runs commands with nobody asking first; "
            "give it a fixed script with -c, or set PRONIS_TERMINAL_SHELL=1 in the "
            "gateway's environment to allow one"
        )
    if key in load_table(default_path):
        raise TerminalError(f"{key!r} is already a terminal")
    user_path = _user_table_path(default_path)
    terms = _load_user_terms(user_path)
    terms[key] = {"title": (title or key).strip()[:80], "argv": argv, "cwd": "~"}
    _save_user_table(user_path, terms)
    return load_table(default_path)


def remove_custom_terminal(
    key: str, *, default_path: Path | None = None
) -> dict[str, dict[str, Any]]:
    """Drop one entry the cockpit itself added. Never touches `terminals.toml`
    — a custom terminal is the only kind the socket may ever remove."""
    default_path = default_path or Path(read_env("PRONIS_SURFACE_TERMINALS") or DEFAULT_TABLE)
    user_path = _user_table_path(default_path)
    terms = _load_user_terms(user_path)
    if key not in terms:
        raise TerminalError(f"{key!r} is not a custom terminal")
    del terms[key]
    _save_user_table(user_path, terms)
    return load_table(default_path)

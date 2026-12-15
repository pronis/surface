"""What was open: the per-box session record, resume flags and the restore after a restart."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from surface import transcripts
from surface.pick_path import shared_dir
from surface.pronis_env import env as read_env
from surface.terminals import tmux
from surface.terminals.table import (
    OPT_IN_LAUNCHERS,
    TerminalError,
    load_table,
    reads_commands_interactively,
    shell_opted_in,
)

logger = logging.getLogger(__name__)


#: Where a terminal's own resumable state lives: the record of what was open
#: (`sessions-<hostname>.json`, plus the old shared `sessions.json` read once
#: as a migration) and, for omp, one session directory per tab. It sits
#: inside the composition root rather than under `~/.local/state/pronis` because
#: this directory is a Syncthing folder and that one is not — omp's
#: transcripts have to reach the other box for `--resume` to have anything to
#: read there. Claude Code needs
#: nothing here: `~/.claude/projects` already syncs.
#: `STATE_DIR` is only an override (a check or a test sets it); `state_dir()` is what every reader
#: calls, so the shared folder is picked at each use (`.pronis-shared`, else `.hai-shared`).
STATE_DIR: Path | None = None


def state_dir() -> Path:
    return (STATE_DIR or (Path(read_env("PRONIS_TERMINAL_STATE")) if read_env("PRONIS_TERMINAL_STATE") else None)
            or shared_dir(Path(__file__).resolve().parents[4]) / "terminals")

#: Name to `{key, cwd, session_id}` for every session meant to survive the
#: tmux server dying. tmux itself is still the truth about what is *live*
#: (`_list_sessions`); this file only says what should be brought back.
#: The pre-per-host name; only ever read, as a one-time migration.
SESSIONS_FILE = "sessions.json"

#: A pasted image's own directory, one per live session so two tabs' pastes
#: can never land in, or overwrite, the same place.
PASTE_DIR = "pastes"

#: The launchers that carry a conversation worth resuming. Everything else in
#: the table is a command that is cheap to simply run again.
OMP_KEYS = frozenset({"omp", "omp-door", "omp-cloud"})

#: The hook that places an ask's text (`PRONIS_PREFILL`) in an omp tab's input box.
PREFILL_HOOK = "omp_state_hook.js"


def takes_prefill(key: str, spec: dict[str, Any]) -> bool:
    """Whether a launch of `key` may carry an ask's text: Claude Code by a paste
    into its box, an omp launcher by `PRONIS_PREFILL`, which only the state hook reads,
    so one table entry without it is refused as any other launcher is."""
    return key in tmux.CLAUDE_KEYS or (
        key in OMP_KEYS and any(PREFILL_HOOK in str(arg) for arg in spec["argv"])
    )


def launchers_taking_prefill(table: dict[str, dict[str, Any]]) -> list[str]:
    """The keys a launch may hand an ask's or a Talk task's text, in table order: the
    cockpit's ask setting offers them and `terminal.spawn` accepts nothing else."""
    return [key for key, spec in table.items() if takes_prefill(key, spec)]


def _record_open_tabs(tabs: dict[str, dict[str, Any]]) -> None:
    """Make the file agree with the tabs that are open: `{key, cwd, session_id}` by name,
    `session_id` being the conversation the pane says it is in, empty when it says none.

    Called from the once-a-second list every open socket makes, and it writes only when
    a record disagrees with its tab, so not on every poll. A live tab with no record gets
    one back: whatever dropped it, the next reboot must not lose the tab (2026-12-15,
    five of seven gone). `stop` kills the session before it forgets it, so a tab the owner
    closed is never in this list.
    """
    records = _records()
    changed = False
    for name, tab in tabs.items():
        if name not in records:
            logger.warning("terminal: %s was open with no record; written again", name)
            records[name] = {k: v for k, v in tab.items() if v}
            changed = True
        elif tab["session_id"] and records[name].get("session_id") != tab["session_id"]:
            records[name]["session_id"] = tab["session_id"]
            changed = True
    if changed:
        _write_records(records)


def session_ending() -> bool:
    """Whether systemd is taking this login down (a poweroff, a reboot, a logout): a tab
    that ends now was not closed by the owner. No answer in time counts as yes, since a
    record kept by mistake costs one tab to close and one dropped costs the tab."""
    try:
        done = subprocess.run(["systemctl", "--user", "is-system-running"],
                              capture_output=True, text=True, timeout=2, check=False)
    except subprocess.TimeoutExpired:
        return True
    except OSError:  # no systemd on this box
        return False
    return done.stdout.strip() == "stopping"


def _host_records_file() -> Path:
    """This box's own record file. The folder is shared over Syncthing, so a
    file both boxes write is a race and a restore of the other box's live tabs;
    one file per hostname has exactly one writer."""
    host = re.sub(r"[^A-Za-z0-9._-]", "_", socket.gethostname()) or "host"
    return state_dir() / f"sessions-{host}.json"


class _Unreadable(dict):
    """Stands for a record file that is there but could not be read: empty to
    every reader, and `_write_records` refuses it, so no write replaces the
    file with what a failed read could not see."""


def _read_record_file(path: Path) -> dict[str, dict[str, Any]] | None:
    """The records in `path`, `None` when it does not exist. A file that cannot
    be read is logged loudly and, if it parsed wrong, set aside as `<name>.corrupt`
    for the owner: reading it as empty would let the next write replace it and
    drop every tab, and raising would stop the gateway's connect over a record."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.error("terminal: cannot read %s, not writing over it: %s", path, exc)
        return _Unreadable()
    try:
        loaded = json.loads(text)
        if not isinstance(loaded, dict):
            raise ValueError("not a JSON object")
    except ValueError as exc:
        aside = path.with_name(path.name + ".corrupt")
        logger.error("terminal: %s is corrupt (%s); kept as %s, starting empty", path, exc, aside)
        with contextlib.suppress(OSError):
            os.replace(path, aside)
        return {}
    return loaded


def _records() -> dict[str, dict[str, Any]]:
    """What was open last time the cockpit was up on *this* box.

    Before this box has a file of its own, the old shared `sessions.json` is read
    for the sessions live on this box's tmux server only, so the tabs open at the
    upgrade survive and the other box, rebooted onto an empty server, never
    restores them; it is never deleted.

    The migration is written as this box's file the moment it is read: the live
    filter only means something while the tabs are live, and waiting for the
    next tab change lost every tab to a reboot that came first.
    """
    found = _read_record_file(_host_records_file())
    if found is None:
        try:
            live = tmux._list_sessions()
        except TerminalError as exc:
            logger.warning("terminal: tmux unreachable, old records not migrated yet: %s", exc)
            return {}
        found = {name: record
                 for name, record in (_read_record_file(state_dir() / SESSIONS_FILE) or {}).items()
                 if name in live}
        _write_records(found)
    return found


def _write_records(records: dict[str, dict[str, Any]]) -> None:
    if isinstance(records, _Unreadable):
        return
    path = _host_records_file()
    tmp = path.with_name(path.name + ".tmp")
    try:
        state_dir().mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(records, indent=2, sort_keys=True))
        os.replace(tmp, path)
    except OSError as exc:
        logger.error("terminal: cannot write %s: %s", path, exc)


def _remember(name: str, record: dict[str, Any]) -> None:
    records = _records()
    records[name] = record
    _write_records(records)


def _forget(name: str) -> None:
    """Dropped the moment a session ends on purpose or on its own: what stays
    in the file is only what the owner would expect back. Its pastes go with
    it — a session that is gone can never be typed into again, so there is
    nothing left for those files' paths to reach."""
    records = _records()
    if records.pop(name, None) is not None:
        _write_records(records)
    with contextlib.suppress(OSError):
        shutil.rmtree(state_dir() / PASTE_DIR / name)


def _newest_session(directory: Path) -> Path | None:
    """omp names a session file `<ISO timestamp>_<id>.jsonl`, so the newest is
    the last by name — no stat call, and no tie for two written in one second."""
    with contextlib.suppress(OSError):
        if files := sorted(directory.rglob("*.jsonl")):
            return files[-1]
    return None


def _resume_args(key: str, name: str, record: dict[str, Any], *, resuming: bool) -> list[str]:
    """The flags that make this tab the same conversation it was before.

    Claude Code is given a session id we mint, so resuming it is that id again
    — and because `~/.claude/projects` is a Syncthing folder, the id resolves on
    the other box too. omp has no such flag, so each tab gets a session
    directory of its own under `STATE_DIR`, and resumes the file its pane
    reported (the record's `session_id`, found across every omp root: the tab
    may have moved on to a file outside its directory), the newest file in the
    directory only when there is no id or it is gone; that directory syncs for
    the same reason.

    Mutates `record` for Claude Code: the minted id has to be written down, and
    this is the one place that knows it.
    """
    if key in tmux.CLAUDE_KEYS:
        record["session_id"] = record.get("session_id") or str(uuid.uuid4())
        return ["--resume" if resuming else "--session-id", record["session_id"]]
    if key in OMP_KEYS:
        directory = state_dir() / "omp" / name
        with contextlib.suppress(OSError):
            directory.mkdir(parents=True, exist_ok=True)
        args = ["--session-dir", str(directory)]
        previous = None
        if resuming and record.get("session_id"):
            with contextlib.suppress(transcripts.TranscriptError):
                previous, _ = transcripts._find("oh-my-pi", record["session_id"])
        if resuming and (previous := previous or _newest_session(directory)):
            args += ["--resume", str(previous)]
        return args
    return []


def _launch_args(key: str, name: str, record: dict[str, Any], resume: Any) -> list[str]:
    """`_resume_args` for a fresh launch, or for a launch that reopens a past
    session. The id is validated and only ever becomes an argv element."""
    if resume is None:
        return _resume_args(key, name, record, resuming=False)
    if not isinstance(resume, str) or not transcripts.SAFE_ID.match(resume):
        raise TerminalError("not a session id")
    if key in tmux.CLAUDE_KEYS:
        # The restore path resumes record["session_id"], so the tab outlives a restart.
        record["session_id"] = resume
        return ["--resume", resume]
    if key in OMP_KEYS:
        path, _ = transcripts._find("oh-my-pi", resume)
        return [*_resume_args(key, name, record, resuming=False), "--resume", str(path)]
    raise TerminalError(f"{key!r} cannot resume a session")


def launch_session(
    key: str,
    spec: dict[str, Any],
    token: str,
    cwd: str,
    cols: int,
    rows: int,
    *,
    dream_toml: str | None = None,
    resume: Any = None,
    prefill: str | None = None,
    task: str | None = None,
    on_launch: Callable[[str], None] | None = None,
) -> str:
    """The one start of a tab: a free name, the record, the resume flags, the tmux
    session, the remembered record and the launch trail. The `/terminal` socket's
    `launch` and `terminal.spawn` both come through here, so they cannot drift apart.

    `task` is a spawn's first message, put on the argv and never in the record: a
    restore rebuilds the argv from the record and must not send it a second time.
    Raises `TerminalError` with the sentence the caller shows, nothing started.
    """
    # A page's table is loaded once per connection; the dial may have left
    # experimental since, so the shell gate is asked again at every start.
    is_shell = key in OPT_IN_LAUNCHERS or reads_commands_interactively(spec["argv"])
    if is_shell and not shell_opted_in():
        raise TerminalError(
            f"{key!r} runs commands with nobody asking first; it opens only on the "
            "experimental dial or with PRONIS_TERMINAL_SHELL=1"
        )
    name = tmux._next_name(key, tmux._list_sessions())
    record: dict[str, Any] = {"key": key, "cwd": cwd}
    try:
        extra = _launch_args(key, name, record, resume)
    except (TerminalError, transcripts.TranscriptError) as exc:
        raise TerminalError(f"cannot resume: {exc}") from exc
    try:
        tmux._create_session(
            name, spec, token, cwd, cols, rows,
            key=key, dream_toml=dream_toml, extra=extra, prefill=prefill, task=task,
        )
    except TerminalError as exc:
        raise TerminalError(f"could not start {key}: {exc}", install=exc.install) from exc
    _remember(name, record)
    if on_launch:
        on_launch(key)
    return name


def restore_sessions(
    table: dict[str, dict[str, Any]],
    token: str,
    *,
    dream_toml: str | None = None,
    cols: int = 80,
    rows: int = 24,
) -> list[str]:
    """Start again every remembered session tmux does not already have.

    Called on every connect rather than once at boot: the tmux server dies with
    a reboot or a logout, and the first page to open afterwards is exactly when
    the tabs should come back. The second socket of that page finds a server
    that is no longer empty and does nothing, so two connects cannot double a
    tab; tmux refusing a name it already has is the backstop.

    A launcher that has since left the table, or a name that is not ours, is
    forgotten. A session that simply fails to start (a cwd that exists only on
    the other box) is kept and tried again next time.

    Nothing is restored while the tmux server still holds a session: a
    remembered name missing from a *live* server is one whose program ended
    with nobody attached to notice, and bringing that back would be resurrecting
    a terminal the owner watched finish. A server with nothing in it is the only
    unambiguous "this box was restarted".

    A name an older surface minted (`hai-claude-1`) comes back under its plain
    name (`claude-1`), its record and omp session folder moved with it; that is
    how setup's switch to the new tmux server renames the open tabs (plan F5).
    """
    records = _records()
    try:
        live = tmux._list_sessions()
    except TerminalError as exc:
        # Not "empty": a server may be alive behind it, and starting the tabs again
        # would run every agent twice.
        logger.warning("terminal: tmux unreachable, restoring nothing: %s", exc)
        return []
    if live:
        return []
    restored: list[str] = []
    for name, record in sorted(records.items()):
        key = tmux.canonical_key(str(record.get("key", "")))
        record["key"] = key
        if not tmux.SESSION_RE.match(name) or key not in table:
            _forget(name)
            continue
        if (plain := tmux.plain_name(name)) != name and plain not in records:
            name = _rename(name, plain, record)
            records[name] = record
        cwd = str(record.get("cwd") or table[key]["cwd"])
        try:
            tmux._create_session(
                name, table[key], token, cwd, cols, rows,
                key=key, dream_toml=dream_toml,
                extra=_resume_args(key, name, record, resuming=True),
            )
        except TerminalError as exc:
            logger.warning("terminal: could not restore %s: %s", name, exc)
            continue
        restored.append(name)
    return restored


def _rename(old: str, new: str, record: dict[str, Any]) -> str:
    """Move `old`'s record and its omp session folder to `new`; `old` if the
    record could not be written, so the tab still comes back under that name."""
    records = _records()
    if isinstance(records, _Unreadable):
        return old
    records.pop(old, None)
    records[new] = record
    _write_records(records)
    folder = state_dir() / "omp"
    if (folder / old).is_dir() and not (folder / new).exists():
        with contextlib.suppress(OSError):
            os.rename(folder / old, folder / new)
    with contextlib.suppress(OSError):
        shutil.rmtree(state_dir() / PASTE_DIR / old)
    return new


#: omp is a bun script, and its `--version` took 3-6 s cold on the owner's laptop (2026-11-12).
VERSION_TIMEOUT_S = 10.0


#: A launcher's program states, worst last: one not installed is an optional companion
#: never added (Claude Code, omp), one installed that fails to start is broken.
UP, MISSING, BROKEN = "up", "missing", "broken"
_RANK = {BROKEN: 0, MISSING: 1, UP: 2}
#: `--check`'s exit status per state, which the doctor's row reads (the composition's `machine/doctor`).
CHECK_EXIT = {UP: 0, BROKEN: 1, MISSING: 3}


def _try_program(program: str, keys: list[str], env: dict[str, str]) -> tuple[str, str]:
    tabs = ", ".join(keys)
    found = shutil.which(program, path=env["PATH"])
    if not found:
        return MISSING, f"{program}: not installed where the cockpit looks, so the {tabs} tabs cannot open"
    try:
        done = subprocess.run([found, "--version"], env=env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=VERSION_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return BROKEN, f"{program}: {found} --version failed ({type(exc).__name__}), so the {tabs} tabs cannot start"
    first = next((line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()), "")
    if done.returncode != 0:
        return BROKEN, f"{program}: {found} --version exit {done.returncode} {first}, so the {tabs} tabs cannot start"
    return UP, f"{program} {first} ({tabs})"


def check_launchers(table: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """The worst state of the programs the agent launchers start (each found on the PATH
    its tab gets and answering `--version`), and one line, problems first: the doctor's
    row for the tabs a person, or Talk's `code` tool, opens (the composition's `machine/doctor`)."""
    programs: dict[str, list[str]] = {}
    for key in launchers_taking_prefill(table):
        programs.setdefault(table[key]["argv"][0], []).append(key)
    if not programs:
        return BROKEN, "no agent launcher in the table"
    # Concurrent, so two slow starts cost one: the doctor's whole run is on a 30 s budget.
    with ThreadPoolExecutor() as pool:
        results = sorted(pool.map(
            lambda item: _try_program(item[0], item[1], tmux._child_env(table[item[1][0]], "")),
            programs.items()), key=lambda r: _RANK[r[0]])
    return results[0][0], "; ".join(line for _, line in results)


def tab_replies(tabs: list[dict[str, Any]], name: str = "") -> list[dict[str, Any]]:
    """Each open tab (the `sessions` frame's rows) with its agent's newest reply, or only the
    tab called `name`; [] when no tab has that name. `reply` is None before the agent spoke."""
    return [{"name": t["name"], "title": t["title"], "task": t["task"], "state": t["state"],
             "cwd": t["cwd"], "reply": transcripts.last_reply(t["session_id"])}
            for t in tabs if not name or t["name"] == name]


if __name__ == "__main__":
    # The engine's `code` tool lists its runners from here, loading the table the
    # gateway loads, so the rule stays in this file and nothing repeats it.
    import sys

    if sys.argv[1:] == ["--check"]:
        _state, _line = check_launchers(load_table())
        print(_line)
        raise SystemExit(CHECK_EXIT[_state])
    if sys.argv[1:] == ["--tabs"]:
        # Talk's system_status: the open tabs exactly as the cockpit's tab row lists them.
        from surface.terminals import serve

        print(json.dumps(serve._sessions_frame(load_table())["sessions"]))
        raise SystemExit(0)
    if sys.argv[1:2] == ["--replies"] and len(sys.argv) <= 3:
        # Talk's tab_messages: what each open tab's agent said last, or one tab's.
        from surface.terminals import serve

        print(json.dumps(tab_replies(serve._sessions_frame(load_table())["sessions"],
                                     "".join(sys.argv[2:]))))
        raise SystemExit(0)
    if sys.argv[1:] == ["--places"]:
        # The `code` tool's folders for a tab: the ones the cockpit's folder row pins.
        from surface.terminals import serve

        print(json.dumps(serve._pins(serve.PRONIS_OS_ROOT)))
        raise SystemExit(0)
    if sys.argv[1:] != ["--launchers"]:
        raise SystemExit(
            "usage: python -m surface.terminals.records"
            " --launchers | --places | --check | --tabs | --replies [tab]")
    _table = load_table()
    print(json.dumps([{"key": k, "title": _table[k]["title"]}
                      for k in launchers_taking_prefill(_table)]))

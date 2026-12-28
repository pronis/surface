"""Past coding-agent sessions, read on demand over the authenticated socket.

The board can already say *how many* sessions each agent has left on this box.
It cannot say what happened in one, which is the thing you actually want at the
moment you go looking — the same job Claude Code's own session picker does.

Two decisions this module exists to hold:

  - **Transcripts never enter the snapshot.** `background/observe.py`
    writes `snapshot.json`, a plain file any local process can read; the
    static server asks the cockpit token for it only over HTTP. Counts and
    titles can live there; the turns cannot.
    They are read here instead, per request, over the gateway socket that is
    already authenticated — the same reasoning that put voice there.
  - **Read-only and bounded.** These files are the agents' own append-only
    logs. Nothing here writes to them — `trash` moves a whole session to the
    desktop Trash on the owner's click, and that is all — and every read is
    capped: a session log reaches tens of megabytes, and a dashboard that must
    page in 40 MB to draw a list is a dashboard that stops being opened.

Both agents log the same way — one JSONL per session under a per-project
directory — so one reader covers Claude Code and oh-my-pi, differing only in
which record types carry a turn.
"""

from __future__ import annotations

import contextlib
import functools
import json
import mmap
import os
import re
import shutil
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

from surface import statefile
from surface.pick_path import shared_dir
from surface.pronis_env import env as read_env

HOME = Path.home()

#: A session id is a filename, so it is checked like one: anything with a
#: separator, a dot-dot or an odd character is refused before it reaches a path.
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\Z")
#: The tail scanned for a title record, and the head scanned as a fallback.
#: Claude Code rewrites `ai-title` as the session goes, so the last one is the
#: current title; oh-my-pi writes its title near the top.
TAIL_BYTES = 96 * 1024
HEAD_BYTES = 16 * 1024
#: Enough of each end of a log to find its first and last timestamped record.
STAMP_BYTES = 8 * 1024
_STAMP = re.compile(rb'"timestamp":\s*"(\d{4}-\d\d-\d\dT[^"]{5,40})"')
#: Claude Code's exit record: untimestamped, written as the session closes.
_CLOSED = re.compile(rb'"type":\s*"cost-state"')
_ENTRYPOINT = re.compile(rb'"entrypoint":\s*"([^"]*)"')
#: One turn's text, and how many turns a read returns. A session with 1,500
#: turns is real; the reader shows the end of it and says so.
TEXT_CAP = 4000
TURN_CAP = 400
#: Past this a file is not read at all. The cap is deliberately generous — it
#: is here to stop a runaway log, not to trim a long day.
FILE_CAP = 48 * 1024 * 1024
#: A session Claude Code never titled is named by the owner's first prompt, cut here.
PROMPT_TITLE_CAP = 70
#: How far in that prompt is looked for: hooks write ~40 KB of context ahead of it.
PROMPT_BYTES = 256 * 1024
#: What the harness writes into a user turn; none of it is the owner speaking.
INJECTED = re.compile(r"<([\w-]+)>.*?</\1>", re.DOTALL)
#: A command the owner ran with `!`, which Claude Code logs as a user turn of its own.
_BANG = re.compile(r"\s*<bash-input>(.*?)</bash-input>", re.DOTALL)


def _once_per_version(read: Callable) -> Callable:
    """`read(path)`, remembered until the log is written again.

    Each order click read both ends of every log (1,360 here, 2026-12-11), a wait on the
    disk whenever they had left its cache; nearly all of them never change again.
    """
    # shortcut: 8192 versions per reader, past that many logs every listing reads them all again; raise it then.
    remembered = functools.lru_cache(maxsize=8192)(lambda path, _mtime_ns, _size: read(path))

    @functools.wraps(read)
    def current(path: Path):
        stat = path.stat()
        return remembered(path, stat.st_mtime_ns, stat.st_size)

    return current


class TranscriptError(LookupError):
    """No such session, or a session id that will not be turned into a path."""


class Root(NamedTuple):
    path: Path
    #: The `terminals.toml` key that resumes a session found here; None when no
    #: launcher passes this root's profile.
    launcher: str | None


def roots(profile_launchers: dict[str, str] | None = None) -> dict[str, list[Root]]:
    """Where each agent keeps its logs.

    Read every call rather than at import, so a test can point them at
    fixtures. There is no discovery: a guessed root is how a dashboard ends up
    reading somebody else's transcripts. oh-my-pi has three kinds: the default
    profile's, each named profile's, and the per-tab session directories the
    cockpit gives every omp tab (`STATE_DIR/omp/<tab>`), so a tab's session is
    listed whichever launcher started it. `profile_launchers` maps a profile
    name to the launcher that passes it, which only the launcher table knows.
    """
    # Lazy: records imports this module, and STATE_DIR has one definition there.
    from surface.terminals import records, tmux

    profiles = Path(read_env("PRONIS_OMP_PROFILES") or HOME / ".omp/profiles")
    omp = [Root(Path(read_env("PRONIS_OMP_SESSIONS") or HOME / ".omp/agent/sessions"), "omp")]
    # A profile renamed on this box keeps a link at its old name (`hai` -> `door`): the link is no second
    # root, and its real folder answers to the launcher that names either spelling.
    launchers = profile_launchers or {}
    folders = sorted(profiles.glob("*"))
    for d in (d for d in folders if not d.is_symlink()):
        names = [d.name, *(link.name for link in folders if link.is_symlink() and link.resolve() == d.resolve()),
                 *(new for new, old in tmux.RENAMED_PROFILES.items() if old == d.name)]
        omp.append(Root(d / "agent/sessions", next((launchers[n] for n in names if n in launchers), None)))
    omp += [Root(d, tmux.canonical_key(m["key"])) for d in sorted((records.state_dir() / "omp").glob("*"))
            if (m := tmux.SESSION_RE.match(d.name))]
    return {
        "claude-code": [Root(Path(read_env("PRONIS_CLAUDE_PROJECTS")
                                  or HOME / ".claude/projects"), "claude")],
        "oh-my-pi": omp,
    }


def _is_subagent(path: Path) -> bool:
    """Claude Code's `subagents/` logs, and oh-my-pi's `<session>/<child>.jsonl`:
    a log inside a directory named like the log beside it is that session's child."""
    return (path.parent.name == "subagents"
            or path.parent.with_name(path.parent.name + ".jsonl").exists())


@_once_per_version
def _summary(path: Path) -> tuple[str | None, str | None]:
    """The session's own name for itself and the directory it ran in.

    A title an agent chose wins, wherever in the log it was written. A session
    that never got one is named by the owner's first prompt, cut short: 7 of the
    newest 50 here showed "(untitled session)" (2026-10-15): Claude Code never
    titled six, and wrote the seventh's only title mid-file.

    The working directory is read from the records that carry it, because it is
    the only unambiguous answer to "which project was this": the directory a log
    sits in encodes the path
    lossily, and for a subagent it does not encode it at all.
    """
    size = path.stat().st_size
    title = custom = cwd = None
    with path.open("rb") as handle:
        # The head holds oh-my-pi's title record and the first `cwd`, the tail
        # Claude Code's latest `ai-title`; between them is the transcript,
        # which is not read here.
        head = handle.read(min(HEAD_BYTES, size))[:-1].split(b"\n")
        tail: list[bytes] = []
        if size > HEAD_BYTES:
            handle.seek(max(size - TAIL_BYTES, HEAD_BYTES))
            tail = handle.read().split(b"\n")[1:]
    # Head first, then tail, so a title rewritten late in the session wins.
    for chunk in (head, tail):
        for line in chunk:
            try:
                record = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(record, dict):
                continue
            name = record.get("aiTitle") or (
                record.get("title") if record.get("type") in ("title", "session") else None
            )
            if isinstance(name, str) and name.strip():
                title = name.strip()
            # `/rename` writes `customTitle`; the owner's name outranks the
            # `ai-title` Claude Code keeps rewriting after it.
            if isinstance(record.get("customTitle"), str) and record["customTitle"].strip():
                custom = record["customTitle"].strip()
            if cwd is None and isinstance(record.get("cwd"), str):
                cwd = record["cwd"]
    if not (custom or title) and size > HEAD_BYTES:
        # Claude Code can stop rewriting `ai-title` (one 20 MB session wrote it once,
        # 276 KB in): find the last title record anywhere, scanning bytes, not lines.
        title = _last_title(path)
    prompt = None if custom or title else _first_prompt(path)
    if prompt:
        cut = " ".join(prompt.split())
        title = cut if len(cut) <= PROMPT_TITLE_CAP else cut[: PROMPT_TITLE_CAP - 1].rstrip() + "…"
    return custom or title, cwd


def _first_prompt(path: Path) -> str | None:
    """The owner's first words, or the first `!` command of a session that holds no words."""
    command = None
    with path.open("rb") as handle:
        while handle.tell() < PROMPT_BYTES:
            line = handle.readline()
            if not line:
                break
            try:
                record = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            found = _prompt(record) if isinstance(record, dict) else None
            if found:
                return found
            if command is None and isinstance(record, dict) and record.get("type") == "user":
                message = record.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                bang = _BANG.match(content) if isinstance(content, str) else None
                if bang and bang[1].strip():
                    command = f"! {bang[1].strip()}"
    return command


def _prompt(record: dict) -> str | None:
    """The owner's own words in a user turn, with what the harness injected taken out."""
    message = record.get("message")
    # Claude Code types the record `user`; oh-my-pi types it `message` and puts the role inside.
    if not isinstance(message, dict) or not (
        record.get("type") == "user" or (record.get("type") == "message" and message.get("role") == "user")
    ):
        return None
    content = message.get("content")
    parts = [content] if isinstance(content, str) else [
        p.get("text", "") for p in content or () if isinstance(p, dict) and p.get("type") == "text"]
    text = INJECTED.sub("", "\n".join(p for p in parts if isinstance(p, str))).strip()
    return text or None


def _last_title(path: Path) -> str | None:
    with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        for key in (b'"customTitle"', b'"aiTitle"'):
            at = data.rfind(key)
            if at < 0:
                continue
            start = data.rfind(b"\n", 0, at) + 1
            end = data.find(b"\n", at)
            try:
                record = json.loads(data[start : end if end >= 0 else len(data)])
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(record, dict):
                continue
            name = record.get("customTitle") or record.get("aiTitle")
            if isinstance(name, str) and name.strip():
                return name.strip()
    return None


def _project(agent: str, path: Path, root: Path, cwd: str | None) -> str:
    """The directory the session ran in, as a person would recognise it.

    The log's own `cwd` is the answer whenever it wrote one. Failing that,
    Claude Code's per-project directory name is a path with every separator
    turned into a dash, which is lossy — a dash inside a directory name is the
    same character — so it is only trusted where it lands on a directory that
    exists, and shown raw otherwise, which is at least honest about what is
    known.
    """
    if cwd:
        return cwd
    parent = path.parent.name if path.parent != root else ""
    if agent == "claude-code" and parent.startswith("-"):
        candidate = Path(parent.replace("-", "/"))
        if candidate.is_dir():
            return str(candidate)
    return parent


def _mtimes(paths: Iterable[Path]) -> list[tuple[float, Path]]:
    """`(mtime, path)` for each one still there: a file deleted between a
    listing and its `stat` is gone, not an error."""
    found = []
    for p in paths:
        with contextlib.suppress(OSError):
            found.append((p.stat().st_mtime, p))
    return found


def _subagents(path: Path) -> list[dict]:
    """The subagents one session spawned, in the order they last wrote.

    Claude Code logs each one as `<session>/subagents/agent-<id>.jsonl` beside
    the parent's own log, with no title record of its own; the `.meta.json`
    next to it carries the one-line description the parent gave the task,
    which is the only name it has. oh-my-pi writes `<session>/<id>.jsonl` with
    a session header of its own, and its ids (`0-Explore`) repeat across
    sessions, so a child's row id is `<parent stem>.<id>`, which `_find` splits again.
    """
    artifacts = path.parent / path.stem
    out = []
    for at, log in sorted(_mtimes([*(artifacts / "subagents").glob("*.jsonl"),
                                   *artifacts.glob("*.jsonl")])):
        omp = log.parent == artifacts
        try:
            meta = json.loads(log.with_suffix(".meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        title = meta.get("description") if isinstance(meta.get("description"), str) else None
        kind = meta.get("agentType") if isinstance(meta.get("agentType"), str) else None
        if omp:
            with contextlib.suppress(OSError):
                title = _summary(log)[0]
            kind = log.stem.partition("-")[2].lower() or None
        out.append({"id": f"{path.stem}.{log.stem}" if omp else log.stem,
                    "title": title, "kind": kind, "at": at})
    return out


def recent_cwds(limit: int = 200) -> list[str]:
    """The directory each of the newest sessions a person started ran in, newest first.

    A script's runs are not where the owner works: the PBR lanes' folders filled the
    cockpit's pins (owner, 2026-12-09). Claude Code marks `claude -p` and the SDK
    with an `entrypoint` of `sdk-…` on the record carrying `cwd`; oh-my-pi marks
    nothing, so only the cockpit tabs' own session directories count, as a bench or
    lane run writes to its profile's directory like a hand-run `omp` would.

    Only the head is read: the first `cwd` sits in it in every log measured here
    (40 of the newest 40, 2026-10-23), so a log that lacks one is skipped rather
    than scanned.
    """
    from surface.terminals import records  # lazy, as in roots()

    tabs = records.state_dir() / "omp"
    found: list[tuple[float, Path]] = []
    for agent, rs in roots().items():
        for root in rs:
            if root.path.is_dir() and (agent != "oh-my-pi" or root.path.parent == tabs):
                found += _mtimes(p for p in root.path.rglob("*.jsonl") if not _is_subagent(p))
    found.sort(key=lambda row: row[0], reverse=True)
    out = []
    for _, path in found[:limit]:
        try:
            with path.open("rb") as handle:
                head = handle.read(HEAD_BYTES).split(b"\n")
        except OSError:
            continue
        for line in head:
            try:
                record = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(record, dict) and isinstance(record.get("cwd"), str):
                if not str(record.get("entrypoint", "")).startswith("sdk"):
                    out.append(record["cwd"])
                break
    return out


def _epoch(stamp: bytes, fallback: float) -> float:
    try:
        return datetime.fromisoformat(stamp.decode()).timestamp()
    except ValueError:
        return fallback


@_once_per_version
def _stamps(path: Path) -> tuple[float, float]:
    """When a session started and when it was last used: its first and last
    timestamped records, each falling back to the file's mtime; a session
    closed after its last record was last used when it was closed.

    The mtime is neither: Claude Code keeps rewriting an open session's log
    long after its last turn (five of the newest seven here were written at
    17:03 with last turns between 12:42 and 15:04, 2026-10-23), so a list
    ordered by it put every open tab on top whatever was used last.
    """
    stat = path.stat()
    with path.open("rb") as handle:
        head = handle.read(min(STAMP_BYTES, stat.st_size))
        handle.seek(max(stat.st_size - STAMP_BYTES, 0))
        tail = handle.read()
    first = _STAMP.search(head)
    stamps = list(_STAMP.finditer(tail))
    last = stamps[-1] if stamps else None
    used = _epoch(last.group(1), stat.st_mtime) if last else stat.st_mtime
    # A closed session's last write is its exit record, so then the mtime is
    # when it was closed: no live session ends on one (2026-11-21, 6 of 6).
    if _CLOSED.search(tail, last.end() if last else 0):
        used = max(used, stat.st_mtime)
    return (
        _epoch(first.group(1), stat.st_mtime) if first else stat.st_mtime,
        used,
    )


@_once_per_version
def _scripted(path: Path) -> bool:
    """Whether only a script ever ran this session (`claude -p`: a probe, a job).

    Not every `sdk-…` mark: an editor's conversations (`sdk-ts`, Zed) are a person's,
    and so is a script's session someone resumed in a terminal (`cli` at its end).
    """
    with path.open("rb") as handle:
        head = handle.read(HEAD_BYTES)
        handle.seek(max(path.stat().st_size - STAMP_BYTES, 0))
        return b"sdk-cli" in _ENTRYPOINT.findall(head) and b"cli" not in _ENTRYPOINT.findall(handle.read())


def saved_path() -> Path:
    """`PRONIS_SAVED_SESSIONS_FILE`, else `saved-sessions.json` in the composition's
    shared folder: a Syncthing folder, so both boxes keep one list, as they
    already share the sessions it names. Read at call time."""
    return Path(read_env("PRONIS_SAVED_SESSIONS_FILE")
                or shared_dir(Path(__file__).resolve().parents[3]) / "saved-sessions.json")


def legacy_saved_path() -> Path:
    """Where each box kept its own list before it was shared."""
    state = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state")
    return state / "hai/saved-sessions.json"


def _merge_legacy() -> None:
    """The ids a box saved before the list was shared join the shared list once;
    the old file is then renamed `.migrated`, kept as it came."""
    old = legacy_saved_path()
    if not old.exists():
        return
    with statefile.locked(saved_path()):
        if not old.exists():  # the other gateway call merged it while this one waited
            return
        ids = statefile.read_json(saved_path(), [])
        ids += [i for i in statefile.read_json(old, []) if i not in ids]
        statefile.write_json(saved_path(), ids)
        old.rename(old.with_name(old.name + ".migrated"))


def saved() -> list[str]:
    """The session ids the owner saved for later, oldest save first."""
    _merge_legacy()
    return statefile.read_json(saved_path(), [])


def save(session_id: str, on: bool) -> dict:
    """Mark one session saved for later, or unmark it. Only the id is kept: a
    session id is a uuid, unique across both agents, and the log stays where it is."""
    if not SAFE_ID.match(session_id or ""):
        raise TranscriptError(f"no session {session_id}")
    _merge_legacy()
    with statefile.locked(saved_path()):
        ids = [i for i in statefile.read_json(saved_path(), []) if i != session_id]
        ids += [session_id] if on else []
        statefile.write_json(saved_path(), ids)
    return {"saved": ids}


def sessions(limit: int = 50, order: str = "used", only_saved: bool = False,
             profile_launchers: dict[str, str] | None = None, query: str = "") -> list[dict]:
    """The newest sessions across both agents, by when each was last used or,
    with `order="started"`, by when it began; `at` is the time it was ordered by.
    `only_saved` lists the saved ones alone, however old. Each row's `launcher`
    is the terminals.toml key that resumes it (`roots`). `query` keeps the sessions
    whose title and folder hold every one of its words, looked for in all of them
    and not only in the newest `limit`. A script's run (`_scripted`) is a row only
    when saved or searched for: six `claude -p "say ok"` probes topped the list
    (owner, 2026-12-28).

    Deliberately no turn count: that needs a pass over every line of every
    file, and this list exists to be drawn quickly. The reader counts what it
    actually read. A subagent's log is never a row of its own: it is listed
    under the session that spawned it.
    """
    key = 0 if order == "started" else 1
    keep = set(saved())
    # One row per session: a resumed tab's file can sit in its tab dir and in a
    # profile, and the copy used last is the one that shows.
    found: dict[tuple[str, str], tuple[tuple[float, float], Path, Root]] = {}
    for agent, agent_roots in roots(profile_launchers).items():
        for root in agent_roots:
            if not root.path.is_dir():
                continue
            for p in root.path.rglob("*.jsonl"):
                if not _is_subagent(p) and (not only_saved or p.stem in keep):
                    with contextlib.suppress(OSError):
                        stamps = _stamps(p)
                        if (agent, p.stem) not in found or stamps[1] > found[agent, p.stem][0][1]:
                            found[agent, p.stem] = (stamps, p, root)
    ordered = sorted(((agent, *row) for (agent, _), row in found.items()),
                     key=lambda row: row[1][key], reverse=True)
    out = []
    # Every log gives up its two ends for the ordering (16 KB each, 581 logs
    # here); only the ones that will be drawn, or searched, are read for a title.
    words = query.casefold().split()
    for agent, (started, used), path, root in ordered:
        if len(out) == limit:
            break
        try:
            if not words and path.stem not in keep and _scripted(path):
                continue
            title, cwd = _summary(path)
            project = _project(agent, path, root.path, cwd)
            named = f"{title or ''} {project}".casefold()
            if not all(word in named for word in words):
                continue
            row = {
                "agent": agent,
                "id": path.stem,
                "project": project,
                "title": title,
                "at": (started, used)[key],
                "started": started,
                "used": used,
                "megabytes": round(path.stat().st_size / 1e6, 2),
                "subagents": _subagents(path),
                "launcher": root.launcher,
            }
        except OSError:  # deleted since the listing
            continue
        out.append(row)
    return out


def _blocks(content, at: str | None, role: str, tool: str | None = None) -> list[dict]:
    """One message's content as display turns: text, thinking, tool, result.

    Two agents, two vocabularies for the same four things. Claude Code puts a
    call and its result in the content as `tool_use` and `tool_result` blocks;
    oh-my-pi writes the call as a `toolCall` block and gives the result a
    message of its own, `role: "toolResult"`, whose content is plain text and
    whose tool name is on the message rather than the block. Both are handled
    here, because a reader that knows only one silently drops half of the other
    agent's session — which is what it did until this was written.
    """
    if role == "toolResult":
        text = content if isinstance(content, str) else "".join(
            b.get("text", "") for b in content or []
            if isinstance(b, dict) and b.get("type") == "text"
        )
        return [{"role": role, "kind": "result", "tool": tool or "?",
                 "text": text[:TEXT_CAP], "at": at}]
    if isinstance(content, str):
        return [{"role": role, "kind": "text", "text": content[:TEXT_CAP], "at": at}]
    out = []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "toolCall":
            arguments = json.dumps(block.get("arguments") or {}, ensure_ascii=False)
            out.append({
                "role": role, "kind": "tool", "tool": str(block.get("name") or "?"),
                # The intent is the agent's own sentence about why it made this
                # call, and it is the one line worth reading in a wall of them.
                "intent": str(block.get("intent") or "") or None,
                "text": arguments[:TEXT_CAP], "at": at,
            })
        elif kind == "text" and block.get("text"):
            out.append({"role": role, "kind": "text", "text": block["text"][:TEXT_CAP], "at": at})
        elif kind == "thinking" and block.get("thinking"):
            # The signature is a blob of base64 and never anything to read.
            out.append(
                {"role": role, "kind": "thinking", "text": block["thinking"][:TEXT_CAP], "at": at}
            )
        elif kind == "tool_use":
            arguments = json.dumps(block.get("input") or {}, ensure_ascii=False)
            out.append(
                {
                    "role": role,
                    "kind": "tool",
                    "tool": str(block.get("name") or "?"),
                    "text": arguments[:TEXT_CAP],
                    "at": at,
                }
            )
        elif kind == "tool_result":
            body = block.get("content")
            if isinstance(body, list):
                body = "".join(
                    b.get("text", "")
                    for b in body
                    if isinstance(b, dict) and b.get("type") == "text"
                )
            out.append(
                {"role": role, "kind": "result", "text": str(body or "")[:TEXT_CAP], "at": at}
            )
    return out


def _meter(replies: Iterable[dict]) -> dict:
    """Sum the replies' own accounting: a session's, or one answer's.

    Both agents already write what a turn cost — this reads it rather than
    estimating it. They disagree only on spelling: Claude Code writes
    `input_tokens` and never a price, oh-my-pi writes `input` and a `cost` in
    dollars its provider quoted. Where a number is not written it stays absent
    rather than becoming a zero, because a zero here reads as "free".
    """
    meter = {"replies": 0, "input": 0, "output": 0, "cached": 0,
             "cost": None, "seconds": None, "models": []}
    for reply in replies:
        usage = reply["usage"]
        meter["replies"] += 1
        for key, names in (
            # Text put in the cache was read in full, so it counts as input.
            ("input", ("input", "input_tokens", "cacheWrite", "cache_creation_input_tokens")),
            ("output", ("output", "output_tokens")),
            ("cached", ("cacheRead", "cache_read_input_tokens")),
        ):
            meter[key] += sum(usage[n] for n in names if isinstance(usage.get(n), int))
        cost = usage.get("cost")
        if isinstance(cost, dict) and isinstance(cost.get("total"), int | float):
            meter["cost"] = round((meter["cost"] or 0) + cost["total"], 4)
        if isinstance(reply["duration"], int | float):
            meter["seconds"] = round((meter["seconds"] or 0) + reply["duration"] / 1000, 1)
        # A basename, because a local model's name is its whole path on disk.
        model = str(reply["model"] or "").rsplit("/", 1)[-1]
        if model and model not in meter["models"]:
            meter["models"].append(model)
    return meter


def _turns(path: Path) -> tuple[list[dict], int, dict]:
    """Every displayable turn in one log, how many the file held, what it cost.

    Streamed a line at a time: these files are append-only and large, and the
    whole point of the cap is not to hold one in memory to draw a page.
    """
    turns: list[dict] = []
    total = tools = errors = 0
    # Each reply's own accounting by its id: Claude Code writes one reply as several records,
    # each repeating its usage, and the last one is whole. `answer` holds the ids since the
    # owner last spoke: an answer is every model call made for one message.
    replies: dict = {}
    answer: dict = {}
    last: dict | None = None  # the answer's last block, which carries what it took

    def close() -> None:
        if last is not None and answer:
            last["meter"] = _meter(replies[key] for key in answer)

    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            kind = record.get("type")
            message = record.get("message")
            if kind not in ("user", "assistant", "message") or not isinstance(message, dict):
                continue
            role = str(message.get("role") or kind)
            total += 1
            blocks = _blocks(message.get("content"), record.get("timestamp"), role,
                             tool=message.get("toolName"))
            # A subagent's own prompt, a reminder a hook adds and a local command's output land in
            # the middle of an answer and start none; a prompt the system sent does.
            aside = (record.get("isSidechain")
                     or (record.get("isMeta") and not record.get("promptSource"))
                     or any(block["text"].startswith(("<local-command-", "<bash-")) for block in blocks))
            if role == "user" and not aside and any(block["kind"] == "text" for block in blocks):
                close()
                answer, last = {}, None
            elif role == "assistant":
                if isinstance(message.get("usage"), dict):
                    key = message.get("id") or total
                    replies[key] = {k: message.get(k) for k in ("usage", "duration", "model")}
                    answer[key] = True
                last = blocks[-1] if blocks and not aside else last
            if message.get("isError"):
                errors += 1
                for block in blocks:
                    block["error"] = True
            if record.get("isSidechain"):
                for block in blocks:
                    block["sidechain"] = True
            tools += sum(1 for block in blocks if block["kind"] == "tool")
            turns.extend(blocks)
    close()
    return turns, total, {**_meter(replies.values()), "tools": tools, "errors": errors}


def _find(agent: str, session_id: str) -> tuple[Path, Path]:
    """The log one session id names, and the root it was found in. Raises `TranscriptError`.

    A row id is a file stem, or `<parent stem>.<child id>` for an oh-my-pi
    subagent, whose own ids repeat across sessions. A stem found under several
    roots is one session resumed elsewhere: the copy written last wins.
    """
    agent_roots = roots().get(agent)
    if agent_roots is None or not SAFE_ID.match(session_id or ""):
        raise TranscriptError(f"no session {agent}/{session_id}")
    parent, dot, child = session_id.partition(".")
    patterns = [f"{session_id}.jsonl", *([f"{parent}/{child}.jsonl"] if dot else [])]
    found = [(mtime, path, root.path) for root in agent_roots if root.path.is_dir()
             for pattern in patterns for mtime, path in _mtimes(root.path.rglob(pattern))
             # Containment, not trust: rglob cannot escape the root, but a symlink under
             # it can, and this reads the owner's own logs — the check costs one syscall.
             if path.resolve().is_relative_to(root.path.resolve())]
    if not found:
        raise TranscriptError(f"no session {agent}/{session_id}")
    _, path, root = max(found, key=lambda row: row[0])
    return path, root


def last_reply(session_id: str) -> dict | None:
    """The newest assistant text of the session a tab reports, `{agent, text, at}`, of
    whichever agent wrote it; None when no log has that id or the agent has said nothing yet.
    Talk's `tab_messages` reads a tab's answer here, since a tab sends nothing back by itself."""
    for agent in roots():
        try:
            path, _ = _find(agent, session_id)
        except TranscriptError:
            continue
        if path.stat().st_size > FILE_CAP:
            return None
        said = [t for t in _turns(path)[0] if t["role"] == "assistant" and t["kind"] == "text"]
        return {"agent": agent, "text": said[-1]["text"], "at": said[-1]["at"]} if said else None
    return None


def trash(agent: str, session_id: str) -> dict:
    """Move one session to the desktop Trash: its log and the folder of its subagents.

    The one write this module makes, and it is a move, never an unlink: the
    file manager's Trash can put it back, because each item gets the
    `.trashinfo` the freedesktop spec restores from.
    """
    path, _ = _find(agent, session_id)
    for item in (path, path.parent / path.stem):
        if item.exists():
            to_trash(item)
    return {"agent": agent, "id": session_id}


def to_trash(item: Path) -> None:
    """Move one file or folder to the desktop Trash, with the `.trashinfo` the
    freedesktop spec restores from (`talks.trash` throws a talk away the same way)."""
    trash_dir = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share") / "Trash"
    (trash_dir / "files").mkdir(parents=True, exist_ok=True)
    (trash_dir / "info").mkdir(parents=True, exist_ok=True)
    name, n = item.name, 1
    while ((trash_dir / "files" / name).exists()
           or (trash_dir / "info" / f"{name}.trashinfo").exists()):
        n += 1
        name = f"{item.name}.{n}"
    (trash_dir / "info" / f"{name}.trashinfo").write_text(
        "[Trash Info]\n"
        f"Path={quote(str(item.resolve()))}\n"
        f"DeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n"
    )
    shutil.move(item, trash_dir / "files" / name)


def read(agent: str, session_id: str, limit: int = TURN_CAP) -> dict:
    """One session, as turns a page can render. Raises `TranscriptError` if unknown."""
    path, root = _find(agent, session_id)
    if path.stat().st_size > FILE_CAP:
        raise TranscriptError(f"{session_id} is {path.stat().st_size // 1_000_000} MB — too large")

    turns, total, meter = _turns(path)
    shown = turns[-limit:]
    title, cwd = _summary(path)
    return {
        "agent": agent,
        "id": session_id,
        "title": title,
        "project": _project(agent, path, root, cwd),
        "at": path.stat().st_mtime,
        "messages": total,
        "turns": shown,
        "dropped": len(turns) - len(shown),
        "meter": meter,
    }

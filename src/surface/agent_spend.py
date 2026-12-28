"""What the agents cost, read off their own records. Two of them, kept apart.

`run_totals` is what the composition spent driving agents itself — the coder
lane's runs, `background/coder.py` recording each one as it ends. `AgentSpend`
is the other thing: what the owner's interactive Claude Code sessions would have
cost at list price. They are different questions and the panel never adds them,
because only the first is work this box decided to do.

## What the composition spent (`run_totals`)

The coder lane launches agents itself — `background/coder.py`, the bench arms in
`machine/evals/orchestra.py` — and records what each run cost as it ends. An
`omp` tier's row is real money on the owner's OpenRouter credit; a `claude`
tier's row is subscription work at list price. Since D.43 an `omp` tier reaches
its model through context, so that spend is also a fenced ledger row, and
each run says so in a `fenced` field.

The lane's spend is work this box decided to do, so it does count against the
day: the panel's total is the fenced ledger plus `unfenced_today_usd`, the part
of the runs no ledger row holds. The full run figure keeps its own line, because
adding it whole would charge an `omp` run twice.

## What the owner's own sessions would cost (`AgentSpend`)

The cloud ledger in context counts calls that left this box through the
egress fence. Interactive Claude Code never crosses it — it talks to Anthropic
directly, on the owner's subscription. This half prices the tokens those
sessions write into their own transcripts. Two things it is NOT, and the panel
says so:

* It is not money leaving an account. The subscription is flat; this is what
  the same tokens would have cost at list price on the API. Treat it as the
  size of the work, not as an invoice.
* It is not work the box decided to do, so it is not what the trust panel's
  budget is about. It sits on its own line, outside the day's total.

Neither half is enforced. `Ledger.over_cap` in context refuses a call before
it is sent and is charged against fenced rows only — deliberately, because a
number derived from a file on disk must never be able to refuse the engine's own
escalation. A cap this side is a display.

`AgentSpend`'s reads are incremental: a transcript only ever grows, so each file
is parsed from the offset the last pass stopped at. A record is counted once per
(requestId, message id) — a resumed or forked session replays earlier assistant
turns verbatim into the new file, and on 2026-09-18 that was 41% of the day's
records.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

#: `~/.claude/projects/<slug>/<session>.jsonl`, one line per record.
CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"

#: What the composition spent driving agents itself: one line per run, appended
#: by `background/coder.py`'s `run_tier` (its `RUNS`, written out again because
#: the composition is not importable from this sidecar). An `omp` tier's row is real money
#: on the owner's OpenRouter credit, spent through context; a `claude` tier's
#: row is subscription work at list price, the way the whole of this module is.
CODER_RUNS = Path.home() / ".local" / "state" / "pronis" / "coder" / "runs.jsonl"

#: The `parent` a cockpit chat turn on a subscription tier writes (sources.SUBSCRIPTION_PARENT).
CHAT_PARENT = "surface-chat"

#: USD per million tokens, from platform.claude.com/docs/en/about-claude/pricing
#: (read 2026-09-18). Order: input, 5m cache write, 1h cache write, cache read,
#: output. The two cache-write columns are separate because Claude Code uses
#: both and the 1h write is 2x base input against the 5m write's 1.25x.
PRICES: dict[str, tuple[float, float, float, float, float]] = {
    # Fable 5.1 reads cache at 0.025x base, not the 0.1x every other model uses.
    "claude-fable-5-1": (10.0, 12.50, 20.0, 0.25, 50.0),
    "claude-mythos-5-1": (10.0, 12.50, 20.0, 0.25, 50.0),
    "claude-fable-5": (10.0, 12.50, 20.0, 1.00, 50.0),
    "claude-mythos-5": (10.0, 12.50, 20.0, 1.00, 50.0),
    # Opus 5.5 reads cache at 0.05x base (read 2026-10-24).
    "claude-opus-5-5": (4.0, 5.0, 8.0, 0.20, 20.0),
    "claude-opus-5": (5.0, 6.25, 10.0, 0.50, 25.0),
    "claude-opus-4-8": (5.0, 6.25, 10.0, 0.50, 25.0),
    "claude-sonnet-5-5": (2.0, 2.50, 4.0, 0.20, 10.0),
    "claude-sonnet-5": (2.0, 2.50, 4.0, 0.20, 10.0),
    "claude-sonnet-4-6": (3.0, 3.75, 6.0, 0.30, 15.0),
    "claude-haiku-5-5": (0.10, 0.125, 0.20, 0.01, 0.50),
    "claude-haiku-4-5": (1.0, 1.25, 2.0, 0.10, 5.0),
}
#: Models whose whole record moves to a second row once its prompt (input plus
#: cache reads and writes) passes the threshold, in tokens.
LONG_PROMPT: dict[str, tuple[int, tuple[float, float, float, float, float]]] = {
    "claude-haiku-5-5": (100_000, (0.50, 0.625, 1.0, 0.05, 2.50)),
}
#: The bare family names Claude Code also writes, each meaning that family's
#: current generation. Written out rather than derived: "sonnet" is only
#: `claude-sonnet-5` until the next one ships, and a guess that ages badly
#: prices the day wrong without ever saying so.
ALIASES = {
    "opus": "claude-opus-5-5",
    "sonnet": "claude-sonnet-5-5",
    "haiku": "claude-haiku-5-5",
}
#: What the transcript writes when there is no billable model behind a record
#: (a local echo, a synthetic error turn). Skipped silently; anything else
#: unknown is reported, never quietly priced at zero.
UNBILLED = frozenset({"<synthetic>", ""})


def price_of(model: str) -> tuple[float, float, float, float, float] | None:
    """The row for a model id, or None if this table does not know it.

    Exact first, then the alias table, then the longest known id the name
    starts with — a dated id is the same model at the same price.
    """
    if model in PRICES:
        return PRICES[model]
    if model in ALIASES:
        return PRICES[ALIASES[model]]
    for known in sorted(PRICES, key=len, reverse=True):
        if model.startswith(known):
            return PRICES[known]
    return None


def cost_of(usage: dict, model: str) -> float | None:
    """One record's list-price cost in USD, or None for a model with no price."""
    row = price_of(model)
    if row is None:
        return None
    creation = usage.get("cache_creation") or {}
    # The split is the authority when present; `cache_creation_input_tokens` is
    # its total and stands in for transcripts written before the split existed.
    if creation:
        tokens_5m = creation.get("ephemeral_5m_input_tokens", 0) or 0
        tokens_1h = creation.get("ephemeral_1h_input_tokens", 0) or 0
    else:
        tokens_5m = usage.get("cache_creation_input_tokens", 0) or 0
        tokens_1h = 0
    tokens_in = usage.get("input_tokens", 0) or 0
    tokens_read = usage.get("cache_read_input_tokens", 0) or 0
    for known, (threshold, long_row) in LONG_PROMPT.items():
        if row is PRICES[known] and tokens_in + tokens_read + tokens_5m + tokens_1h > threshold:
            row = long_row
    base_in, write_5m, write_1h, read, out = row
    return (
        tokens_in * base_in
        + tokens_5m * write_5m
        + tokens_1h * write_1h
        + tokens_read * read
        + (usage.get("output_tokens", 0) or 0) * out
    ) / 1_000_000


def _local_day(stamp: str) -> str | None:
    """The transcript's UTC timestamp as the local calendar day.

    The panel counts a day the way context does — `datetime.now()` in this
    box's zone — so a UTC day boundary would move spend between days by the
    offset (two hours, here, every summer evening).
    """
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().date().isoformat()
    except (ValueError, AttributeError):
        return None


class AgentSpend:
    """Today's and this month's agent spend, recomputed cheaply on each call.

    The offsets, the spending by day and folder and the seen-record ids are what make a
    second call cost the bytes appended since the first rather than every transcript. They
    are kept in SQLite, not in memory: as Python objects they were 70 to 115 MB of the
    surface (242k turns, 2026-12-27).
    """

    def __init__(self, root: Path = CLAUDE_PROJECTS, keep: bool = False) -> None:
        self._root = root
        # `keep`: the state lives in a file, so a restarted process resumes at its offsets
        # instead of reading every transcript ever written again (12 GB, 42 s, measured
        # 2026-12-27); without it, in a database of this instance's own.
        self._keep = keep
        self._db: sqlite3.Connection | None = None
        # In memory too: every poll compares them with every transcript's size.
        self._offsets: dict[str, int] = {}
        # Where the transcript being read last worked: a turn that only thinks or answers
        # is charged there, so a session that moved to another repository stays
        # moved until a tool call says otherwise.
        self._last: tuple[str, ...] = ()
        # The budget poll and the Day panel read one instance from two threads.
        self._lock = threading.Lock()

    def _files(self) -> list[Path]:
        # A Syncthing conflict copy is the same session's records under a
        # second name; counting it would double every turn it holds.
        # A subagent's turns are only in its own file under the session's folder.
        return [
            path
            for pattern in ("*/*.jsonl", "*/*/subagents/*.jsonl")
            for path in self._root.glob(pattern)
            if "sync-conflict" not in path.name
        ]

    def _ingest(self, path: Path) -> bool:
        name = str(path)
        if path.stat().st_size == self._offsets.get(name, 0):
            return False
        # Binary, so the offset counts bytes on disk: a byte that is not UTF-8 reads as
        # U+FFFD (3 bytes) in text mode and would push the offset past the next record.
        # One transaction per transcript: its turns and its offset are kept together or not at all.
        with path.open("rb") as handle, self._db:
            # The write lock comes before the first read: another process on this file (the
            # evening journal) may have read the same lines, and moving a turn twice is for good.
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute("SELECT offset, last FROM files WHERE path = ?", (name,)).fetchone()
            offset, self._last = (row[0], tuple(json.loads(row[1]))) if row else (0, ())
            # A file that shrank was replaced, not appended to: start it over. Its size is read
            # under the lock: an older one would look shrunk beside what the other just counted.
            if path.stat().st_size < offset:
                offset = 0
            handle.seek(offset)
            for raw in handle:
                if not raw.endswith(b"\n"):  # a record still being written
                    break
                offset += len(raw)
                try:
                    self._count(raw.decode("utf-8", errors="replace"))
                # A record of another shape is passed over: raising would undo the whole
                # transcript and stop at the same line on every pass.
                except (AttributeError, TypeError, ValueError, OverflowError,
                        sqlite3.ProgrammingError) as exc:
                    logger.warning("agent spend: a record of %s not counted (%s)",
                                   path.name, type(exc).__name__)
            self._db.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?)",
                             (name, offset, json.dumps(self._last)))
        self._offsets[name] = offset
        return True

    def _count(self, line: str) -> None:
        if '"assistant"' not in line:
            return
        try:
            record = json.loads(line)
        except ValueError:
            return
        if record.get("type") != "assistant":
            return
        message = record.get("message") or {}
        usage = message.get("usage") or {}
        if not usage:
            return
        key = _seen_id((record.get("requestId"), message.get("id")))
        found = _places(record)
        turn = self._db.execute(
            "SELECT day, cwd, own, charged, usd FROM turns WHERE id = ?", (key,)).fetchone()
        if turn:
            # A response is written as one record per content block, so the tool call
            # that says where a turn worked can arrive after its cost was counted.
            day, cwd, cost = turn[0], turn[1], turn[4]
            own = tuple(dict.fromkeys((*json.loads(turn[2]), *found)))
            charged = tuple(json.loads(turn[3]))
            if own and own != charged:
                self._place(day, cwd, charged, -cost)
                self._place(day, cwd, own, cost)
                self._db.execute("UPDATE turns SET own = ?, charged = ? WHERE id = ?",
                                 (json.dumps(own), json.dumps(own), key))
                self._last = own
            return
        # A turn copied into another transcript must never count twice, however old.
        if not self._db.execute("INSERT OR IGNORE INTO seen VALUES (?)", (key,)).rowcount:
            return
        day = _local_day(record.get("timestamp", ""))
        if day is None:
            return
        model = message.get("model") or ""
        cost = cost_of(usage, model)
        if cost is None:
            if model not in UNBILLED:
                self._db.execute("INSERT OR IGNORE INTO unpriced VALUES (?)", (model,))
            return
        cwd, own = record.get("cwd") or "", tuple(dict.fromkeys(found))
        if own:
            self._last = own
        charged = own or self._last
        self._place(day, cwd, charged, cost)
        self._db.execute("INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?)",
                         (key, day, cwd, json.dumps(own), json.dumps(charged), cost))

    def _place(self, day: str, cwd: str, places: tuple[str, ...], usd: float) -> None:
        where = (day, cwd, json.dumps(places))
        self._db.execute("INSERT INTO place VALUES (?, ?, ?, ?) "
                         "ON CONFLICT DO UPDATE SET usd = usd + excluded.usd", (*where, usd))
        if usd < 0:
            self._db.execute("DELETE FROM place WHERE day = ? AND cwd = ? AND places = ? "
                             "AND abs(usd) < 1e-9", where)

    def _refresh(self) -> None:
        if self._db is None:
            db = self._open()
            self._offsets = dict(db.execute("SELECT path, offset FROM files"))
            self._db = db
        try:
            files = self._files()
        except OSError as exc:
            logger.info("agent spend scan incomplete (%s)", exc)
            return
        grew = False
        for path in files:
            try:
                grew = self._ingest(path) or grew
            # A vanished session file, a permission change, a full disk: tried again next pass.
            except (OSError, sqlite3.OperationalError) as exc:
                logger.info("agent spend skipped %s (%s)", path.name, exc)
        if grew:
            # A turn's late records arrive within seconds and the Day panel places today's
            # turns, so two days back is plenty; `seen` still stops an older one counting twice.
            floor = (datetime.now().astimezone().date() - timedelta(days=2)).isoformat()
            try:
                with self._db:
                    self._db.execute("DELETE FROM turns WHERE day < ?", (floor,))
                # After a first scan most of the file is the turns just dropped (65 MB for 12).
                free, pages = (self._db.execute(f"PRAGMA {n}").fetchone()[0]
                               for n in ("freelist_count", "page_count"))
                if free > pages / 2:
                    self._db.execute("VACUUM")
                    self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError as exc:
                logger.info("agent spend: old turns not dropped (%s)", exc)

    def _stamp(self) -> str:
        # A change to how a turn is priced or placed (this file) or another transcript
        # folder makes the kept state wrong.
        return hashlib.sha256(Path(__file__).read_bytes() + str(self._root).encode()).hexdigest()

    def _open(self) -> sqlite3.Connection:
        """The kept database, new when there is none for this code; in memory without `keep`,
        and when its folder cannot be written."""
        if not self._keep:
            return _database(":memory:")
        base = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "pronis"
        # The code's stamp is in the name: a cockpit run from a worktree opens its own file and
        # never empties the one a running cockpit counts in.
        path = base / f"agent-spend-{self._stamp()[:12]}.sqlite3"
        try:
            base.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                _drop_unused(base, keep=path.name)
            except OSError as exc:  # another process at the same work, a name that is a folder
                logger.info("agent spend: unused files not dropped (%s)", exc)
            path.touch(mode=0o600)
            try:
                return _first_open(str(path))
            except sqlite3.OperationalError:  # locked, a full disk: not a reason to drop it
                raise
            except sqlite3.DatabaseError as exc:
                logger.warning("agent spend: %s unreadable (%s), reading every transcript",
                               path.name, exc)
                for part in base.glob(f"{path.name}*"):
                    part.unlink()
                path.touch(mode=0o600)
                return _database(str(path))
        except (OSError, sqlite3.Error) as exc:
            logger.warning("agent spend is not kept across restarts (%s)", exc)
            return _database(":memory:")

    @contextmanager
    def _counted(self) -> Iterator[sqlite3.Connection]:
        """The database, up to date with the transcripts and held for one reader."""
        with self._lock:
            try:
                self._refresh()
                yield self._db
            except sqlite3.OperationalError:
                raise
            except sqlite3.DatabaseError:
                # Damaged since it was opened: the next read opens it again, which checks it.
                if self._db is not None:
                    self._db.close()
                    self._db = None
                raise

    def by_place(self, day: str) -> dict[tuple[str, tuple[str, ...]], float]:
        """`{(cwd, places): list-price USD}` for one local day (`YYYY-MM-DD`):
        `places` are the paths the turns read or edited and the directories their
        commands entered (`_places`), or where their transcript last worked,
        empty when it has worked nowhere yet."""
        with self._counted() as db:
            return {(cwd, tuple(json.loads(places))): usd for cwd, places, usd in db.execute(
                "SELECT cwd, places, usd FROM place WHERE day = ?", (day,))}

    def totals(self) -> dict:
        """`{spent_today_usd, spent_this_month_usd, unpriced}` for the local day."""
        with self._counted() as db:
            # After the scan, which can cross midnight.
            today = datetime.now().astimezone().date().isoformat()
            by_day = dict(db.execute("SELECT day, sum(usd) FROM place WHERE day BETWEEN "
                                           "? AND ? GROUP BY day", (today[:7], today[:7] + "-99")))
            unpriced = [model for model, in db.execute("SELECT model FROM unpriced")]
        return {
            "spent_today_usd": round(by_day.get(today, 0.0), 4),
            "spent_this_month_usd": round(sum(by_day.values()), 4),
            "unpriced": sorted(unpriced),
        }


#: What `AgentSpend` keeps. `seen` holds every turn ever counted, as a digest of its ids
#: (`_seen_id`); `turns` the last days' in full, for a record of theirs that arrives late;
#: `place` the list-price USD by where each turn worked, for the Day panel's per-repository
#: line (`day.priced`), its days summed for the totals. A list of paths is JSON.
SCHEMA = """
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, offset INTEGER, last TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS seen (id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, day TEXT, cwd TEXT, own TEXT,
                                  charged TEXT, usd REAL);
CREATE TABLE IF NOT EXISTS place (day TEXT, cwd TEXT, places TEXT, usd REAL,
                                  PRIMARY KEY (day, cwd, places)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS unpriced (model TEXT PRIMARY KEY) WITHOUT ROWID;
"""

#: Seconds a file of other code goes unused before it is deleted.
UNUSED_S = 7 * 86400


def _database(path: str) -> sqlite3.Connection:
    """An `AgentSpend` database, checked whole: a damaged one raises `sqlite3.DatabaseError`."""
    db = sqlite3.connect(path, check_same_thread=False, timeout=10)
    try:
        # Losing the last turns to a power cut costs nothing, they are read again; so no
        # commit waits for the disk.
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")
        if (found := db.execute("PRAGMA quick_check(1)").fetchone()[0]) != "ok":
            raise sqlite3.DatabaseError(found)
        db.executescript(SCHEMA)
    except sqlite3.Error:
        db.close()
        raise
    return db


def _first_open(path: str) -> sqlite3.Connection:
    """`_database`, tried again while another process creates the same file: turning WAL on
    answers "locked" at once, whatever the timeout."""
    for wait in (0.1, 0.3, 1.0):
        try:
            return _database(path)
        except sqlite3.OperationalError:
            time.sleep(wait)
    return _database(path)


def _drop_unused(folder: Path, keep: str) -> None:
    """Delete the state other code left here (`agent-spend.marshal` before 2026-12-28), once
    no file of its set (`-wal`, `-shm`) was written for `UNUSED_S`."""
    sets: dict[str, list[Path]] = {}
    for path in folder.glob("agent-spend*"):
        sets.setdefault(re.sub(r"-(wal|shm)$", "", path.name), []).append(path)
    for name, parts in sets.items():
        if name != keep and time.time() - max(p.stat().st_mtime for p in parts) > UNUSED_S:
            for path in parts:
                path.unlink(missing_ok=True)


#: The tools whose argument names a file or folder the turn worked on.
_PATHS = {"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path",
          "NotebookEdit": "notebook_path", "Read": "file_path", "Grep": "path",
          "Glob": "path"}

#: A directory a shell command entered: `cd X` opening a command or a chain, or `git -C X`.
_ENTERED = re.compile(r"(?:^|[;&|(])\s*cd\s+([^\s;&|)]+)|\bgit\s+-C\s+([^\s;&|)]+)")


def _places(record: dict) -> list[str]:
    """The absolute paths one record's tool calls read, edited or ran commands in.

    shortcut: a command is read for `cd X` and `git -C X` only, so `make -C`, a
    subshell's own cwd or a path in a variable is missed and the turn stays where
    its session last worked; widen `_ENTERED` if a repository keeps reading low."""
    content = (record.get("message") or {}).get("content")
    if not isinstance(content, list):
        return []
    cwd = record.get("cwd") or ""
    found = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        args = block.get("input") or {}
        if block.get("name") in _PATHS:
            paths = [args.get(_PATHS[block["name"]])]
        elif block.get("name") == "Bash":
            paths = [a or b for a, b in _ENTERED.findall(args.get("command") or "")]
        else:
            continue
        for path in paths:
            if not isinstance(path, str):
                continue
            path = os.path.expanduser(path.strip("'\""))
            if "$" in path or path.startswith("-") or not (os.path.isabs(path) or cwd):
                continue
            found.append(os.path.normpath(os.path.join(cwd, path)))
    return found


def _seen_id(key: tuple) -> int:
    return int.from_bytes(hashlib.blake2b(repr(key).encode(), digest_size=8).digest(), "big",
                          signed=True)  # as SQLite's integers are


#: One instance for the process: its offsets are what keep a pass cheap, and
#: its saved state what keeps the first pass after a restart cheap too.
SHARED = AgentSpend(keep=True)

#: omp's transcripts, the default profile's and each named profile's (`door`, once `hai`).
OMP_HOME = Path.home() / ".omp"


def _omp_local(model: str, provider: str) -> bool:
    # `own-local` is the card's alias (`hai-local` its name until R7, and the llama unit's); before it existed omp named the gguf path.
    # `any-local` is context's name for a model on one of the owner's own boxes.
    return model in ("own-local", "hai-local", "any-local") or model.endswith(".gguf") or provider == "ollama"


def omp_by_cwd(day: str, home: Path | None = None) -> dict[str, dict]:
    """`{cwd: {paid_usd, local_tokens}}` from omp's sessions on one local day.

    Read whole on each call: the folder is kilobytes. `paid_usd` is the cost omp
    itself writes; a cloud model reached through the `hai` provider writes 0, its
    money being in context's ledger, which keys a call by a hash and no cwd.
    """
    home = home or OMP_HOME
    out: dict[str, dict] = {}
    # A renamed profile keeps a link at its old name (`hai` -> `door`): one file, one count.
    found = {p.resolve(): p for p in [*home.glob("agent/sessions/*/*.jsonl"),
                                      *home.glob("profiles/*/agent/sessions/*/*.jsonl")]}
    for path in found.values():
        cwd = ""
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("type") == "session":
                cwd = record.get("cwd") or ""
            message = record.get("message") or {}
            usage = message.get("usage") if record.get("type") == "message" else None
            if not usage or _local_day(record.get("timestamp", "")) != day:
                continue
            row = out.setdefault(cwd, {"paid_usd": 0.0, "local_tokens": 0})
            if _omp_local(message.get("model") or "", message.get("provider") or ""):
                row["local_tokens"] += usage.get("totalTokens") or 0
            else:
                row["paid_usd"] += (usage.get("cost") or {}).get("total") or 0.0
    return out


def run_totals(path: Path = CODER_RUNS) -> dict:
    """`{spent_today_usd, spent_this_month_usd, unfenced_today_usd, runs_today}`.

    Read whole on every poll rather than incrementally: this file gains one line
    per agent run, which is minutes apart at best, so there is nothing to make
    cheaper. A row whose `at` carries no zone is this box's local time — the
    backfilled bench arms are written that way (`background/backfill_runs.py`).

    Money only: a `claude` tier's row counts as a run but adds no dollars, since
    the subscription bills none and its figure is list price.

    `chat_*` is the part of the claude rows the cockpit's chat made (`parent` is
    `surface-chat`): turns today and their list price, kept apart from coding runs.

    `unfenced_*` is the part of that spend the cloud ledger does not already
    hold: a row written before D.43 called OpenRouter directly, so it has no
    ledger row. It is the only part the day's total may add to the fenced
    figure — a row marked `fenced` is the same money seen from the lane's side.
    A row with no `fenced` key predates D.43 and counts as unfenced.
    """
    today = datetime.now().astimezone().date().isoformat()
    by_day: dict[str, float] = {}
    unfenced: dict[str, float] = {}
    runs_today = 0
    # The cockpit's subscription chat (sources.claude_frames) tags its rows `surface-chat`:
    # a count and a list-price figure of their own, since the subscription bills no dollars.
    chat_today = 0
    chat_usd = {"today": 0.0, "month": 0.0}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:  # no run has been recorded on this box yet
        lines = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        day = _local_day(row.get("at", ""))
        if day is None:
            continue
        if day == today:
            runs_today += 1
        if row.get("parent") == CHAT_PARENT:
            chat_today += day == today
            if day.startswith(today[:7]):
                chat_usd["month"] += row.get("cost_usd") or 0.0
                chat_usd["today"] += (row.get("cost_usd") or 0.0) if day == today else 0.0
        # A claude tier runs on the subscription: its figure is list price
        # nobody bills, and the owner does not count it (2026-09-27).
        if row.get("runner") == "claude":
            continue
        cost = row.get("cost_usd") or 0.0
        by_day[day] = by_day.get(day, 0.0) + cost
        if not row.get("fenced"):
            unfenced[day] = unfenced.get(day, 0.0) + cost
    month = today[:7]
    return {
        "spent_today_usd": round(by_day.get(today, 0.0), 4),
        "spent_this_month_usd": round(
            sum(usd for day, usd in by_day.items() if day.startswith(month)), 4
        ),
        "unfenced_today_usd": round(unfenced.get(today, 0.0), 4),
        "unfenced_this_month_usd": round(
            sum(usd for day, usd in unfenced.items() if day.startswith(month)), 4
        ),
        "runs_today": runs_today,
        "chat_today": chat_today,
        "chat_list_price_today_usd": round(chat_usd["today"], 4),
        "chat_list_price_month_usd": round(chat_usd["month"], 4),
    }


def demo() -> None:
    """Self-check: pricing, the cache split, dedupe, and the day boundary."""
    assert price_of("claude-opus-5") == PRICES["claude-opus-5"]
    assert price_of("claude-opus-5-20260401") == PRICES["claude-opus-5"]
    assert price_of("sonnet") == PRICES["claude-sonnet-5-5"], "bare alias must resolve"
    # A longer known id wins over its prefix: 5.5 is not priced as 5.
    assert price_of("claude-opus-5-5") == PRICES["claude-opus-5-5"]
    assert price_of("gpt-4") is None

    # 1M of each column, so the cost is the price row itself.
    million = {
        "input_tokens": 1_000_000,
        "output_tokens": 1_000_000,
        "cache_read_input_tokens": 1_000_000,
        "cache_creation": {
            "ephemeral_5m_input_tokens": 1_000_000,
            "ephemeral_1h_input_tokens": 1_000_000,
        },
    }
    assert cost_of(million, "claude-opus-5") == 5.0 + 6.25 + 10.0 + 0.50 + 25.0
    assert cost_of(million, "nothing-known") is None
    # No split: the total counts as a 5m write, never as free.
    assert cost_of({"cache_creation_input_tokens": 1_000_000}, "claude-opus-5") == 6.25
    # Haiku 5.5 bills the whole record at the long-prompt row past 100K tokens.
    short = {"input_tokens": 50_000, "cache_read_input_tokens": 50_000, "output_tokens": 1_000_000}
    assert abs((cost_of(short, "claude-haiku-5-5") or 0.0) - (0.005 + 0.0005 + 0.50)) < 1e-9
    long = {**short, "input_tokens": 50_001}
    assert abs((cost_of(long, "claude-haiku-5-5") or 0.0) - (0.0250005 + 0.0025 + 2.50)) < 1e-9

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "proj").mkdir()
        now = datetime.now().astimezone()
        turn = {
            "type": "assistant",
            "timestamp": now.astimezone(tz=None).isoformat(),
            "requestId": "req_1",
            "message": {
                "id": "msg_1",
                "model": "claude-opus-5",
                "usage": {"output_tokens": 1_000_000},
            },
        }
        session = root / "proj" / "a.jsonl"
        session.write_text(json.dumps(turn) + "\n")
        # The same turn replayed into a resumed session, and into a conflict copy.
        (root / "proj" / "b.jsonl").write_text(json.dumps(turn) + "\n")
        (root / "proj" / "a.sync-conflict-20260918-1-X.jsonl").write_text(
            json.dumps(turn) + "\n"
        )
        spend = AgentSpend(root)
        assert spend.totals()["spent_today_usd"] == 25.0, "counted once, not three times"

        # Appending is read from the offset, and adds.
        with session.open("a") as handle:
            handle.write(json.dumps({**turn, "requestId": "req_2"}) + "\n")
        assert spend.totals()["spent_today_usd"] == 50.0
        assert spend.totals()["spent_this_month_usd"] == 50.0

        # The coder lane's own record: a fenced row from today, an unfenced one
        # with no zone on it (this box's local time), a pre-D.43 row with no
        # `fenced` key at all, and one from another century.
        runs = root / "runs.jsonl"
        runs.write_text(
            "\n".join(
                json.dumps(row)
                for row in (
                    {"at": now.isoformat(), "tier": "opus", "cost_usd": 1.5, "fenced": True},
                    {"at": now.replace(microsecond=0).replace(tzinfo=None).isoformat(),
                     "tier": "gemma4", "cost_usd": 0.5, "fenced": False},
                    {"at": now.isoformat(), "tier": "before-d43", "cost_usd": 0.25},
                    {"at": now.isoformat(), "tier": "sonnet", "runner": "claude",
                     "cost_usd": 4.0, "fenced": False},
                    {"at": now.isoformat(), "tier": "haiku", "runner": "claude",
                     "cost_usd": 0.5, "fenced": False, "parent": CHAT_PARENT},
                    {"at": "2001-01-02T03:04:05+00:00", "tier": "old", "cost_usd": 9.0},
                )
            )
            + "\n"
        )
        totals = run_totals(runs)
        assert totals.pop("chat_today") == 1, "a surface-chat row is counted as chat"
        assert totals.pop("chat_list_price_today_usd") == 0.5
        assert totals.pop("chat_list_price_month_usd") == 0.5
        assert totals == {
            "spent_today_usd": 2.25,
            "spent_this_month_usd": 2.25,
            # The fenced $1.50 is already a cloud-ledger row; only the other two
            # may be added into the day's total. The claude row is a run, not money.
            "unfenced_today_usd": 0.75,
            "unfenced_this_month_usd": 0.75,
            "runs_today": 5,
        }, totals
        assert run_totals(root / "never-written.jsonl")["runs_today"] == 0
    print("OK: agent spend")


if __name__ == "__main__":
    demo()

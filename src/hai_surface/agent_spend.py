"""What the coding agents cost, read off their own transcripts.

The cloud ledger in hai-context counts one thing: calls that left this box
through the egress fence. The coding agents never cross it — Claude Code talks
to Anthropic directly, on the owner's subscription — so the panel read $0.00 on
days when the box had done nothing but agent work. The number was honest and
useless.

This module supplies the other half: the same day's agent spend, priced from
the token counts the agents write into their own session transcripts. Two
things it is NOT, and the panel says so:

* It is not money leaving an account. The subscription is flat; this is what
  the same tokens would have cost at list price on the API. Treat it as the
  size of the work, not as an invoice.
* It is not enforced. `Ledger.over_cap` in hai-context refuses a call before it
  is sent, and it is charged against fenced rows only — deliberately, because
  a number this module derives from a file on disk must never be able to
  refuse the engine's own escalation. A cap this side is a display.

Reads are incremental: a transcript only ever grows, so each file is parsed
from the offset the last pass stopped at. A record is counted once per
(requestId, message id) — a resumed or forked session replays earlier
assistant turns verbatim into the new file, and on 2026-09-18 that was 41% of
the day's records.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

#: `~/.claude/projects/<slug>/<session>.jsonl`, one line per record.
CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"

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
    "claude-opus-5": (5.0, 6.25, 10.0, 0.50, 25.0),
    "claude-opus-4-8": (5.0, 6.25, 10.0, 0.50, 25.0),
    "claude-sonnet-5": (2.0, 2.50, 4.0, 0.20, 10.0),
    "claude-sonnet-4-6": (3.0, 3.75, 6.0, 0.30, 15.0),
    "claude-haiku-4-5": (1.0, 1.25, 2.0, 0.10, 5.0),
}
#: The bare family names Claude Code also writes, each meaning that family's
#: current generation. Written out rather than derived: "sonnet" is only
#: `claude-sonnet-5` until the next one ships, and a guess that ages badly
#: prices the day wrong without ever saying so.
ALIASES = {
    "opus": "claude-opus-5",
    "sonnet": "claude-sonnet-5",
    "haiku": "claude-haiku-4-5",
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
    base_in, write_5m, write_1h, read, out = row
    creation = usage.get("cache_creation") or {}
    # The split is the authority when present; `cache_creation_input_tokens` is
    # its total and stands in for transcripts written before the split existed.
    if creation:
        tokens_5m = creation.get("ephemeral_5m_input_tokens", 0) or 0
        tokens_1h = creation.get("ephemeral_1h_input_tokens", 0) or 0
    else:
        tokens_5m = usage.get("cache_creation_input_tokens", 0) or 0
        tokens_1h = 0
    return (
        (usage.get("input_tokens", 0) or 0) * base_in
        + tokens_5m * write_5m
        + tokens_1h * write_1h
        + (usage.get("cache_read_input_tokens", 0) or 0) * read
        + (usage.get("output_tokens", 0) or 0) * out
    ) / 1_000_000


def _local_day(stamp: str) -> str | None:
    """The transcript's UTC timestamp as the local calendar day.

    The panel counts a day the way hai-context does — `datetime.now()` in this
    box's zone — so a UTC day boundary would move spend between days by the
    offset (two hours, here, every summer evening).
    """
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().date().isoformat()
    except (ValueError, AttributeError):
        return None


class AgentSpend:
    """Today's and this month's agent spend, recomputed cheaply on each call.

    One instance is kept for the life of the process: the offsets, the daily
    totals and the seen-record ids are what make a second call cost the bytes
    appended since the first rather than the whole 46MB day.
    """

    def __init__(self, root: Path = CLAUDE_PROJECTS) -> None:
        self._root = root
        self._offsets: dict[Path, int] = {}
        self._by_day: dict[str, float] = {}
        self._seen: set[tuple] = set()
        self._unpriced: set[str] = set()

    def _files(self) -> list[Path]:
        # A Syncthing conflict copy is the same session's records under a
        # second name; counting it would double every turn it holds.
        return [
            path
            for path in self._root.glob("*/*.jsonl")
            if "sync-conflict" not in path.name
        ]

    def _ingest(self, path: Path) -> None:
        offset = self._offsets.get(path, 0)
        size = path.stat().st_size
        if size == offset:
            return
        # A file that shrank was replaced, not appended to: start it over.
        if size < offset:
            offset = 0
        with path.open("r", errors="replace") as handle:
            handle.seek(offset)
            for line in handle:
                if not line.endswith("\n"):  # a record still being written
                    break
                offset += len(line.encode("utf-8", errors="replace"))
                self._count(line)
        self._offsets[path] = offset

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
        key = (record.get("requestId"), message.get("id"))
        if key in self._seen:
            return
        self._seen.add(key)
        day = _local_day(record.get("timestamp", ""))
        if day is None:
            return
        model = message.get("model") or ""
        cost = cost_of(usage, model)
        if cost is None:
            if model not in UNBILLED:
                self._unpriced.add(model)
            return
        self._by_day[day] = self._by_day.get(day, 0.0) + cost

    def totals(self) -> dict:
        """`{spent_today_usd, spent_this_month_usd, unpriced}` for the local day."""
        try:
            for path in self._files():
                self._ingest(path)
        except OSError as exc:  # a vanished session file, a permission change
            logger.info("agent spend scan incomplete (%s)", exc)
        today = datetime.now().astimezone().date().isoformat()
        return {
            "spent_today_usd": round(self._by_day.get(today, 0.0), 4),
            "spent_this_month_usd": round(
                sum(usd for day, usd in self._by_day.items() if day.startswith(today[:7])), 4
            ),
            "unpriced": sorted(self._unpriced),
        }


def demo() -> None:
    """Self-check: pricing, the cache split, dedupe, and the day boundary."""
    assert price_of("claude-opus-5") == PRICES["claude-opus-5"]
    assert price_of("claude-opus-5-20260401") == PRICES["claude-opus-5"]
    assert price_of("sonnet") == PRICES["claude-sonnet-5"], "bare alias must resolve"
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
    print("OK: agent spend")


if __name__ == "__main__":
    demo()

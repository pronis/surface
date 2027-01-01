"""An in-process stand-in for OpenJarvis: the bus frames and the chat SSE frames.

Spec 1's contract is a shape, not a socket — every test here drives the
translator and the gateway through this, so no engine has to be running.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx


def bus(type_: str, **data) -> dict:
    """One `/v1/agents/events` frame, exactly as `ws_bridge` writes it."""
    return {"type": type_, "timestamp": 1.0, "data": data}


def chunk(chunk_id: str, *, content: str | None = None, finish: str | None = None, **extra):
    """One unnamed `data:` chunk of `/v1/chat/completions` (`models.py:82-101`)."""
    delta = {}
    if content is not None:
        delta["content"] = content
    if content is None and finish is None:
        delta["role"] = "assistant"
    return {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "model": "test",
        "created": 0,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        **extra,
    }


def chat_source(frames: list[dict]):
    """A `ChatRunner` yielding a canned turn."""

    async def run(request: dict, **_) -> AsyncIterator[dict]:
        for frame in frames:
            yield frame

    return run


class FakeApprovals:
    """In-process stand-in for `/v1/approvals`: the pending list, and answers received."""

    def __init__(self) -> None:
        self.pending: dict[str, dict] = {}
        self.decisions: list[tuple[str, str, bool, str]] = []
        self.bearers: list[str] = []

    def queue(self, action_id: str, **fields) -> None:
        self.pending[action_id] = {"id": action_id, **fields}

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/approvals/pending":
            return httpx.Response(200, json={"actions": list(self.pending.values())})
        action_id, decision = request.url.path.split("/")[-2:]
        body = json.loads(request.content or b"{}")
        self.bearers.append(request.headers.get("authorization", ""))
        self.pending.pop(action_id, None)
        self.decisions.append(
            (action_id, decision, bool(body.get("always")), body.get("message", ""))
        )
        return httpx.Response(200, json={"status": decision, "id": action_id})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def approval_resolver(calls: list[tuple[str, str, bool, str]]):
    """An `ApprovalResolver` recording what it was asked to answer."""

    async def resolve(
        action_id: str, decision: str, *, always: bool = False, message: str = ""
    ) -> dict:
        calls.append((action_id, decision, always, message))
        return {"status": decision, "id": action_id}

    return resolve


def failing_approval_resolver(reason: str):
    """An `ApprovalResolver` that always raises, for the failure-event path."""

    async def resolve(
        action_id: str, decision: str, *, always: bool = False, message: str = ""
    ) -> dict:
        raise RuntimeError(reason)

    return resolve

    return resolve


#: context's two budget bodies, measured live 2026-09-07 (`:18701`).
TOKENS_SPENT_BODY = {
    "day": "2026-09-07",
    "since": "2026-09-06T22:00:00+00:00",
    "until": "2026-09-07T22:00:00+00:00",
    "tokens_spent": 2571,
}
CLOUD_LEDGER_BODY = {
    "caps": {"per_day_usd": 5.0, "per_task_usd": 1.0, "per_month_usd": 50.0},
    "spent_today_usd": 0.0,
    "spent_this_month_usd": 0.0,
    "other_boxes": [{"host": "desk", "spent_today_usd": 0.0, "spent_this_month_usd": 0.0}],
    "configured": False,
    "allow_auto": False,
    # Privacy mode off, as context's ledger reports it (`strict` only counts while it is on).
    "local_only": False,
    "strict": False,
    "routes": [],
}
#: `agent_spend.AgentSpend.totals` for a box with coding agents running. Fixed,
#: because the real reader walks the owner's own `~/.claude/projects`.
AGENT_SPEND_BODY = {
    "spent_today_usd": 114.24,
    "spent_this_month_usd": 2057.87,
    "unpriced": [],
}
#: `agent_spend.run_totals` for a box whose coder lane has run today. Fixed for
#: the same reason: the real reader walks this box's own run record.
#: Part fenced, part not, so a caller that adds the whole figure into the day's
#: total fails here rather than in the panel.
RUN_SPEND_BODY = {
    "spent_today_usd": 1.53,
    "spent_this_month_usd": 1.53,
    "unfenced_today_usd": 1.20,
    "unfenced_this_month_usd": 1.20,
    "runs_today": 6,
}


class FakeContext:
    """In-process stand-in for context's `/v1/tokens/spent` and `/v1/cloud/ledger`."""

    def __init__(self, spent: dict | None = None, ledger: dict | None = None) -> None:
        self.spent = dict(TOKENS_SPENT_BODY if spent is None else spent)
        self.ledger = dict(CLOUD_LEDGER_BODY if ledger is None else ledger)
        self.bearers: list[str | None] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.bearers.append(request.headers.get("Authorization"))
        if request.url.path == "/v1/tokens/spent":
            return httpx.Response(200, json=self.spent)
        if request.url.path == "/v1/cloud/ledger":
            return httpx.Response(200, json=self.ledger)
        return httpx.Response(404, json={})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def dream_toml(path, dial: str):
    """A `dream.toml` carrying only the one key this sidecar reads out of it."""
    path.write_text(f'[operator.gates]\ndial = "{dial}"\n')
    return str(path)



def hangs_with_a_grandchild(pidfile) -> list[str]:
    """An argv that leaves a `sleep` child behind and waits; the child's pid lands in `pidfile`."""
    return ["sh", "-c", 'sleep 60 & echo $! > "$0"; wait', str(pidfile)]


def assert_grandchild_killed(pidfile) -> None:
    """The `sleep` of `hangs_with_a_grandchild` is gone, whatever signalled its parent."""
    import os
    import time
    pid = int(pidfile.read_text())
    try:
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        raise AssertionError("the grandchild outlived the timeout")
    finally:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass

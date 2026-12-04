"""A replayed approval whose answer is in the same feed draws no card (2026-11-18).

The page reads each replayed frame as its own socket message, so a request drawn
before its resolution arrived flashed as a live Approve/Deny card on every open.
"""
from __future__ import annotations

from pronis_surface.config import COCKPIT
from pronis_surface.gateway import Gateway
from tests.test_models import config


def _custom(name: str, value: dict) -> dict:
    return {"type": "CUSTOM", "name": name, "value": value}


def test_a_replayed_request_already_answered_is_marked_settled():
    gw = Gateway(config())
    gw.state.feed = [
        _custom("approval.requested", {"id": "a1", "tool": "shell"}),
        _custom("approval.requested", {"approval_id": "a2", "tool": "send"}),
        _custom("approval.resolved", {"id": "a1", "status": "resolved"}),
    ]
    requests = {ev["value"].get("id") or ev["value"]["approval_id"]: ev
                for ev in gw._resume(COCKPIT) if ev.get("name") == "approval.requested"}
    assert sorted(requests) == ["a1", "a2"]
    assert requests["a1"].get("settled") is True
    assert "settled" not in requests["a2"]  # still waiting: its card must come back

"""Every gateway frame the cockpit's core reads reaches a listener: the property that keeps a
panel from going silently stale when its routing moves.

Core frames were routed by one if-chain in `cockpit/app.js` (`custom()`); each module now registers
its own with `panel.on("<name>", fn)` (`cockpit/panel.js`) or `seam.socket.on` (`cockpit/seam.js`).
`FRAMES` is that chain's list as it stood on 2026-12-25, plus the two `layout.*` frames its prefix
branch carried. A frame the gateway stops sending is taken out here in the same change; a new core
frame is added here and registered the same way.
"""

from __future__ import annotations

import re
from pathlib import Path

COCKPIT = Path(__file__).resolve().parents[1] / "cockpit"

FRAMES = {
    "a2ui.page", "a2ui.panel", "addons.read", "addons.run", "approval.failed", "approval.requested",
    "approval.resolved", "brief.read", "calendars.list", "cap.saved", "clearance.state",
    "coding.done", "coding.error", "coding.list", "coding.started", "day.read", "dial.saved",
    "dnd.read", "focus.read", "health.cleaned", "health.saved", "health.space", "health.state",
    "health.told", "held.answered", "held.message", "inbox.opened", "inbox.read", "jobs.read",
    "jobs.saved", "journal.read", "journal.saved", "layout.read", "layout.saved", "library.asked",
    "library.file", "library.index", "library.revealed", "library.saved", "library.shared",
    "mail.connected", "mail.ranked", "memory.archived", "memory.opened", "memory.reviewed",
    "models.list", "models.shared", "morning.read", "note.read", "notification",
    "notification.seen", "packup.state", "policy.read", "privacy.saved", "proposals.listed",
    "prospects.calendar", "prospects.read", "research.done", "research.error", "research.list",
    "research.progress", "research.read", "research.started", "security.event", "sense.listening",
    "sense.message", "session.list", "session.replay", "setup.finished", "setup.read",
    "sharing.state", "shutdown.read", "stack.check", "stack.refresh", "subscription.saved",
    "tailnet.read", "talk.list", "talk.meter", "talk.note", "talk.reading", "talk.routed",
    "talk.stopped", "talk.thinking", "tour.state", "transcript.deleted", "transcript.list",
    "transcript.read", "transcript.saved", "voice.partial", "voice.speaking", "voice.toggle",
    "voice.transcript", "work.read",
}

#: A registration is a literal name, so this file can read it: `.on("name", ...)`.
REGISTERED = re.compile(r"""\.on\(\s*["']([^"']+)["']""")


def registrations() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in sorted(COCKPIT.glob("*.js")):
        for name in REGISTERED.findall(path.read_text()):
            found.setdefault(name, []).append(path.name)
    return found


def test_every_core_frame_has_a_listener():
    assert len(FRAMES) > 90
    found = registrations()
    missing = sorted(FRAMES - set(found))
    assert not missing, f"no module listens for: {missing}"


def test_app_js_routes_no_frame_by_name():
    app = (COCKPIT / "app.js").read_text()
    assert "ev.name ===" not in app and "ev.name?.startsWith" not in app

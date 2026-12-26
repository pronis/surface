"""The socket's message handlers, one module per area, registered into one table.

A handler is `async def on_<kind>(gw, connection, client, message)` under `@handles(...)`:
`gw` is the `Gateway`. The table lives here, not in `gateway.py`, so an area module
imports it without importing the gateway (no cycle); `gateway.py` imports the areas.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import NamedTuple

# Who may send a kind: `ANY` is every token (the stream's own resync, the composition's notices
# from machine/notify.py and the omp gate, the engine's research tool), `OWNER` the
# cockpit or a box still on the one shared secret, `COCKPIT_ONLY` the cockpit's own
# socket alone, `GATEWAY_OR_COCKPIT` the engine's own token or the cockpit's (a kind that
# starts work on the owner's say, approved before the engine sends it), `TALK` the owner's
# page or his phone (asking in the Talk thread, moving between talks and answering an approval
# once; an addon may mark its own kinds `TALK`, as prospects does for the phone's Events and news
# page, and context's door must list them too). A kind
# with no handler is `OWNER`'s to send and is ignored.
OWNER, COCKPIT_ONLY, ANY = "owner", "cockpit", "any"
GATEWAY_OR_COCKPIT = "gateway_or_cockpit"
TALK = "talk"


class Handler(NamedTuple):
    fn: Callable[..., Awaitable[None]]
    principal: str


HANDLERS: dict[str, Handler] = {}


def handles(*kinds: str, principal: str = OWNER):
    """Register a handler function for message kinds.

    One table instead of an `if/elif` chain: the principal rule of every kind sits
    beside its handler and `_dispatch` enforces it in one place, so a kind added
    without a rule is the owner's by default, never open to an agent's token (an agent
    can read its own token off its environment), and the whole set can be enumerated
    by a test.
    """

    def register(fn):
        for kind in kinds:
            if kind in HANDLERS:
                raise ValueError(f"message kind {kind!r} is handled twice")
            HANDLERS[kind] = Handler(fn, principal)
        return fn

    return register

"""The `inbox-drafts` background job: draft a reply for every waiting Inbox thread.

Run by hai-os's `background/runner.py` (`background/jobs.toml`) in this repo's venv.
Drafts the threads of every app ticked in the Inbox menu, whatever its Instant draft
switch says (that switch is the gateway's immediate path), each thread at most once
per run, then exits. The page sees the drafts on its next inbox read. A draft that
fails is filed on its thread (the page offers Try again) and does not fail the run.
Prints one line.
"""

from __future__ import annotations

import asyncio
import sys

from pronis_surface import inbox, runs
from pronis_surface.config import SURFACE, Config, token_for
from pronis_surface.handlers import inbox as inbox_area


async def run(box: inbox.Inbox, token: str) -> int:
    """How many threads were drafted. A failed draft is filed on its thread and is not
    retried; a thread still moving is left for the next run."""
    tried: set[int] = set()
    drafted = 0
    while (job := box.next_draft(collected=True, skip=tried)) is not None:
        tried.add(job["id"])
        if job["quiet_s"] >= inbox_area.INBOX_SETTLE_S:
            await inbox.draft_thread(box, job, token)
            drafted += 1
    return drafted


def main() -> int:
    token = token_for(Config.from_env().tokens, SURFACE)
    drafted = asyncio.run(run(inbox.Inbox(), token))
    print(f"inbox-drafts: {drafted} waiting threads drafted")
    if drafted:
        runs.report(f"Inbox: {drafted} thread(s) drafted (a failed one offers Try again)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The `morning-brief` background job: rate the unread mail, then write the dawn text.

Run by the composition's `background/runner.py` (`background/jobs.toml`) in this repo's venv, on the
model the Jobs panel picks for it (`PRONIS_JOB_MODEL`). The mail rating (`mail_rank.grade`)
grades only mail not graded yet, so most runs ask the model nothing; the page reads what it
kept and never asks the model itself. The dawn text is written once a day (`brief.read`
caches it), so the page opens on it; the two chat parts (a local model only) follow it.
The job is `human` work (`jobs.toml`): it exits 75, waiting, while no reachable model is cleared
for it, and 76 when the model its own setting names is not. Prints one line, exits 1 on any other error.
"""

from __future__ import annotations

import sys

from morning import mail_rank
from surface import brief, llm, runs
from surface.config import SURFACE, Config, token_for


def chats_line(token: str, part: str = "chats") -> str:
    """A chat part, asked for after the dawn text: its failure is this line, never the
    job's. No chat text in it. In the morning `conduct` is last evening's, written here
    only when the 21:00 job did not run."""
    try:
        chats = brief.read(token, part)
    except Exception as exc:  # noqa: BLE001 - the dawn text is already kept
        return f"; the {part} part failed ({type(exc).__name__})"
    if chats.get("off"):
        return ""
    return (f"; the {part} part: " + chats["error"] if chats.get("error")
            else f"; the {part} part kept" if chats.get("cached") else f"; the {part} part read")


def main() -> int:
    token = token_for(Config.from_env().tokens, SURFACE)
    try:
        mail = mail_rank.grade(token)
    except mail_rank.RankError as exc:
        print(f"morning-brief: the mail rating: {exc}")
        return llm.exit_status(1)
    dawn = brief.read(token, "dawn")
    if dawn.get("error"):
        print(f"morning-brief: the dawn text: {dawn['error']}")
        return llm.exit_status(1)
    print(f"morning-brief: {mail['graded']} of {mail['unread']} unread mails graded"
          + (f" ({mail['failed']} batches failed, tried again next run)" if mail["failed"] else "")
          + f", {mail['important']} important, "
          f"the dawn text {'kept' if dawn.get('cached') else 'written'}"
          + (f"; the engine's mail could not be read ({mail['engine_error']}), Thunderbird's only"
             if mail.get("engine_error") else "")
          + chats_line(token) + chats_line(token, "conduct"))
    if not dawn.get("cached"):
        runs.report("The morning text is written")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The `morning-brief` background job: rate the unread mail, then write the dawn text.

Run by hai-os's `background/runner.py` (`background/jobs.toml`) in this repo's venv, on the
model the Jobs panel picks for it (`HAI_JOB_MODEL`). The mail rating (`mail_rank.grade`)
grades only mail not graded yet, so most runs ask the model nothing; the page reads what it
kept and never asks the model itself. The dawn text is written once a day (`brief.read`
caches it), so the page opens on it. Prints one line, exits 1 on an error.
"""

from __future__ import annotations

import sys

from hai_surface import brief, mail_rank, runs
from hai_surface.config import SURFACE, Config, token_for


def main() -> int:
    token = token_for(Config.from_env().tokens, SURFACE)
    try:
        mail = mail_rank.grade(token)
    except mail_rank.RankError as exc:
        print(f"morning-brief: the mail rating: {exc}")
        return 1
    dawn = brief.read(token, "dawn")
    if dawn.get("error"):
        print(f"morning-brief: the dawn text: {dawn['error']}")
        return 1
    print(f"morning-brief: {mail['graded']} of {mail['unread']} unread mails graded"
          + (f" ({mail['failed']} batches failed, tried again next run)" if mail["failed"] else "")
          + f", {mail['important']} important, "
          f"the dawn text {'kept' if dawn.get('cached') else 'written'}"
          + (f"; the engine's mail could not be read ({mail['engine_error']}), Thunderbird's only"
             if mail.get("engine_error") else ""))
    if not dawn.get("cached"):
        runs.report("The morning text is written")
    return 0


if __name__ == "__main__":
    sys.exit(main())

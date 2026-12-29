"""The `chat-review` background job: write the Morning page's "How you chatted" for today.

Run by the composition's `background/runner.py` (`background/jobs.toml`) in this repo's venv, on the
model the Jobs panel picks for it (`PRONIS_JOB_MODEL`). `brief.read(token, "conduct")` reads
nothing while the owner has not ticked it on, refuses unless the model is local, and keeps
only the final text, for `brief.CHAT_KEEP_DAYS` days; once written, every later run of the
day asks the model nothing. Prints one line without any chat text, exits 1 on an error.
"""

from __future__ import annotations

import sys

from surface import brief, llm, runs
from surface.config import SURFACE, Config, token_for


def main() -> int:
    token = token_for(Config.from_env().tokens, SURFACE)
    result = brief.read(token, "conduct")
    if result.get("off"):
        print(f"chat-review: off for {result['date']} (not ticked on the Morning page)")
        return 0
    if result.get("error"):
        print(f"chat-review: {result['date']}: {result['error']}")
        return llm.exit_status(1)
    print(f"chat-review: {result['date']} "
          f"{'kept' if result.get('cached') else 'written' if result.get('text') else 'no chat today'}")
    if result.get("text") and not result.get("cached"):
        runs.report("How you chatted today is written")
    return 0


if __name__ == "__main__":
    sys.exit(main())

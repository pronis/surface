"""The `week-review` background job: write the Morning page's look back at the last work week.

Run by the composition's `background/runner.py` (`background/jobs.toml`) in this repo's venv, on the
model the Jobs panel picks for it (`PRONIS_JOB_MODEL`). `week.read` keeps the text per week, so
every run after the first one of a week asks the model nothing; the page only reads it.
Prints one line, exits 1 on an error.
"""

from __future__ import annotations

import sys

from surface import llm, runs, week
from surface.config import SURFACE, Config, token_for


def main() -> int:
    token = token_for(Config.from_env().tokens, SURFACE)
    result = week.read(token)
    missing = (f", no note on {', '.join(result['missing'])}" if result.get("missing") else "")
    if result.get("error"):
        print(f"week-review: the week of {result['date']}: {result['error']}{missing}")
        return llm.exit_status(1)
    print(f"week-review: the week of {result['date']} "
          f"{'kept' if result.get('cached') else 'written'}{missing}")
    if not result.get("cached"):
        runs.report("The week review is written")
    return 0


if __name__ == "__main__":
    sys.exit(main())

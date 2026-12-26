"""The `work-summary` background job: summarise today's commits per repository.

Run by the composition's `background/runner.py` (`background/jobs.toml`) in this repo's
venv. Writes the cache the Morning page's Work list reads (`brief.work`); the
page itself never asks the model. Then the evening's reflection, once a day,
which writes the day's facts and the reflection into the journal note: an
evening never opened on the page still ends its note. Then the evening review's
grading: each remembered fact a review will show (`facts.grade`) and each change
the machine made or proposes (`proposals.review`), one call each, read once.
Prints one line, exits 1 on an error.
"""

from __future__ import annotations

import sys

from surface import brief, facts, llm, proposals, runs
from surface.config import SURFACE, Config, token_for


def main() -> int:
    token = token_for(Config.from_env().tokens, SURFACE)
    out = brief.work(token)
    if out.get("error"):
        print(f"work-summary: {out['error']}")
        return llm.exit_status(1)
    # Cached after its first writing: later runs only read it back.
    evening = brief.read(token, "dusk")
    if evening.get("error"):
        print(f"work-summary: the reflection: {evening['error']}")
        return llm.exit_status(1)
    def ask(system: str, user: str) -> str:
        return brief.chat(token, system, user)

    try:
        graded, reviewed = facts.grade(ask), proposals.review(ask)
    except Exception as exc:  # noqa: BLE001 - one plain line for the runner
        print(f"work-summary: the memory review: {type(exc).__name__}: {str(exc)[:160]}")
        return llm.exit_status(1)
    print(f"work-summary: {len(out['repos'])} repositories summarised, "
          f"the reflection {'kept' if evening.get('cached') else 'written'}, "
          f"{graded} facts graded, {reviewed} changes reviewed")
    if out.get("written"):
        runs.report(f"Work summary written for {', '.join(out['written'])}")
    if not evening.get("cached"):
        runs.report("The evening reflection is written")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The `work-summary` background job: summarise today's commits per repository.

Run by hai-os's `background/runner.py` (`background/jobs.toml`) in this repo's
venv. Writes the cache the Morning page's Work list reads (`brief.work`); the
page itself never asks the model. Then the evening's reflection, once a day,
which writes the day's facts and the reflection into the journal note: an
evening never opened on the page still ends its note. Prints one line, exits 1
on an error.
"""

from __future__ import annotations

import sys

from hai_surface import brief, runs
from hai_surface.config import SURFACE, Config, token_for


def main() -> int:
    token = token_for(Config.from_env().tokens, SURFACE)
    out = brief.work(token)
    if out.get("error"):
        print(f"work-summary: {out['error']}")
        return 1
    # Cached after its first writing: later runs only read it back.
    evening = brief.read(token, "dusk")
    if evening.get("error"):
        print(f"work-summary: the reflection: {evening['error']}")
        return 1
    print(f"work-summary: {len(out['repos'])} repositories summarised, "
          f"the reflection {'kept' if evening.get('cached') else 'written'}")
    if out.get("written"):
        runs.report(f"Work summary written for {', '.join(out['written'])}")
    if not evening.get("cached"):
        runs.report("The evening reflection is written")
    return 0


if __name__ == "__main__":
    sys.exit(main())

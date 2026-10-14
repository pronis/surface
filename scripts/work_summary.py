"""The `work-summary` background job: summarise today's commits per repository.

Run by hai-os's `background/runner.py` (`background/jobs.toml`) in this repo's
venv. Writes the cache the Morning page's Work list reads (`brief.work`); the
page itself never asks the model. Prints one line, exits 1 on an error.
"""

from __future__ import annotations

import sys

from hai_surface import brief
from hai_surface.config import SURFACE, Config, token_for


def main() -> int:
    out = brief.work(token_for(Config.from_env().tokens, SURFACE))
    if out.get("error"):
        print(f"work-summary: {out['error']}")
        return 1
    print(f"work-summary: {len(out['repos'])} repositories summarised")
    return 0


if __name__ == "__main__":
    sys.exit(main())

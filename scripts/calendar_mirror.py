"""The `calendar-mirror` background job: copy an iCal calendar into a CalDAV calendar.

Run by the composition's `background/runner.py` (`background/jobs.toml`) in this repo's venv. The
work is `surface.calendar_mirror`; this file exists because the runner starts a script
path, and that module's relative imports need it imported as part of the package.
Set up on Home, by an iCal calendar's Copy into choice. Prints one part per pairing; a failing
pairing makes the run exit 1 naming it, and the others still run. Turn the job on on one box only.
By hand, from this repo: `.venv/bin/python scripts/calendar_mirror.py`.
"""

from __future__ import annotations

import sys

from surface.calendar_mirror import main

if __name__ == "__main__":
    sys.exit(main())

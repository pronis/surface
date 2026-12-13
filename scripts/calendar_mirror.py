"""The `calendar-mirror` background job: copy an iCal calendar into a CalDAV calendar.

Run by the composition's `background/runner.py` (`background/jobs.toml`) in this repo's venv. The
work is `surface.calendar_mirror`; this file exists because the runner starts a script
path, and that module's relative imports need it imported as part of the package.
Set up by the PRONIS_CALENDAR_MIRROR_SOURCE, _ACCOUNT, _SERVER env vars. Prints one line.
"""

from __future__ import annotations

import sys

from surface.calendar_mirror import main

if __name__ == "__main__":
    sys.exit(main())

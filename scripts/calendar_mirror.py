"""The `calendar-mirror` background job: copy a paired iCal calendar into a CalDAV calendar.

Run by hai-os's `background/runner.py` (`background/jobs.toml`) in this repo's venv. The
work is `hai_surface.calendar_mirror`; this file exists because the runner starts a script
path, and that module's relative imports need it imported as part of the package.
Prints one line.
"""

from __future__ import annotations

import sys

from hai_surface.calendar_mirror import main

if __name__ == "__main__":
    sys.exit(main())

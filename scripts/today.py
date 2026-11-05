"""Print the day's plan as text: the engine's `today` tool runs this in this repo's venv.

The work is `hai_surface.today`; see there for what it reads and says.
"""

from __future__ import annotations

import sys

from hai_surface.today import main

if __name__ == "__main__":
    sys.exit(main())

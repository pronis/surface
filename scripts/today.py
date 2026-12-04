"""Print the day's plan as text: the engine's `today` tool runs this in this repo's venv.

The work is `pronis_surface.today`; see there for what it reads and says.
"""

from __future__ import annotations

import sys

from pronis_surface.today import main

if __name__ == "__main__":
    sys.exit(main())

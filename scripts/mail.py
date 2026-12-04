"""Print the owner's mail as text: the engine's `mail` tool runs this in this repo's venv.

The work is `pronis_surface.mail_text`; see there for what it reads and says.
"""

from __future__ import annotations

import sys

from pronis_surface.mail_text import main

if __name__ == "__main__":
    sys.exit(main())

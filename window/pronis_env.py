"""A copy of `src/surface/pronis_env.py`'s `env()`.

`window/` runs as a script with its own folder on the path, so it cannot import `surface`.
Callers ask by the full `PRONIS_*` name.
"""

from __future__ import annotations

import os


def env(name: str, default: str | None = None) -> str | None:
    """`os.environ.get`: a variable set to "" counts as set."""
    return os.environ.get(name, default)

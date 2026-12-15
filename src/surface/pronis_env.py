"""`env()` as `openjarvis/core/pronis.py` has it: this package cannot import openjarvis.

`env_in` is the same lookup over a mapping that is not `os.environ` (`Config.from_env`), the only
addition. Callers ask by the full `PRONIS_*` name.
"""

from __future__ import annotations

import os
from collections.abc import Mapping


def env(name: str, default: str | None = None) -> str | None:
    """`os.environ.get`: a variable set to "" counts as set."""
    return os.environ.get(name, default)


def env_in(environ: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    """`env` over `environ` instead of `os.environ`."""
    return environ.get(name, default)

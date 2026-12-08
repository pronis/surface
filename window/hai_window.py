#!/usr/bin/env python3
"""The old name of `window.py`, kept until R7.

The root's `pronis-window.service` starts `window/hai_window.py` by path, and a box pulls this repository before
it pulls or relinks the root unit, so the old path has to keep starting the real window. Run as a script it runs
`window.main()`; imported (selftest loads it by path) it carries `window`'s names.
"""

import importlib
import os
import sys

# The folder is already first on sys.path when run as a script; a by-path import has to add it.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
window = importlib.import_module("window")

if __name__ == "__main__":
    sys.exit(window.main())
# The importer holds this module object (selftest builds it from a spec), so it carries window's names itself.
globals().update({k: v for k, v in vars(window).items() if not k.startswith("__")})

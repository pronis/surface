"""The cockpit's module graph is fetched flat, not one import level at a time.

A module's imports are only found once it has been fetched and parsed, and on a
cold open that came after the classic scripts had run (about 40 ms of
`DOMContentLoaded`, measured with `cockpit/loadtime.py`). `index.html` names
every module `app.js` pulls in as `modulepreload`; a module added to the graph
without its link quietly puts the waterfall back.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

COCKPIT = Path(__file__).resolve().parent.parent / "cockpit"
#: Not a file in `cockpit/`: the static server answers it from the repo's `NAME` file (`machine/boot/cockpit_server.py`).
SERVED = "name.js"
IMPORT = re.compile(r"""^\s*(?:import|export)\b(?:[^;]*?\bfrom)?\s*["'](\.[^"']+)["']""", re.M)


def graph(entry: str = "app.js") -> set[str]:
    seen: set[str] = set()
    todo = [entry]
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        seen.add(module)
        if module == SERVED:
            continue
        source = (COCKPIT / module).read_text(encoding="utf-8")
        for target in IMPORT.findall(source):
            todo.append(posixpath.normpath(posixpath.join(posixpath.dirname(module), target)))
    return seen


def test_every_module_in_the_graph_is_preloaded():
    html = (COCKPIT / "index.html").read_text(encoding="utf-8")
    preloaded = set(re.findall(r'<link rel="modulepreload" href="([^"]+)"', html))
    modules = graph()
    assert len(modules) > 5  # the graph was actually walked
    assert modules - preloaded == set()
    assert preloaded - modules == set()

"""The words Pronis uses in its own sense, read for the library's hover text.

The composition's `docs/lexicon.md` is the one source (it is also a library page, and the
handbook's lexicon section is generated from it). One entry per line:

    - **word** (other forms) — one sentence. [Page](page.md)

The cockpit receives `{term, forms, text}` for each in the library index and marks those words
in every page it renders. A box whose composition has no such file simply marks nothing: a
checkout without it is a normal state, never an error for the reader.
"""

from __future__ import annotations

import re
from pathlib import Path

ENTRY = re.compile(
    r"^- \*\*(?P<term>[^*]+)\*\*(?: \((?P<forms>[^)]*)\))? — (?P<text>.+?)"
    r"(?: \[[^\]]+\]\([^)\s]+\))?$"
)


def terms(path: Path) -> list[dict]:
    """Every entry in the file, or an empty list when it is missing or unreadable."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    out = []
    for line in lines:
        match = ENTRY.match(line)
        if match:
            forms = [f.strip() for f in (match["forms"] or "").split(",") if f.strip()]
            out.append({"term": match["term"].strip(), "forms": forms, "text": match["text"].strip()})
    return out

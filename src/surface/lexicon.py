"""The words the system uses in its own sense, read for the library's hover text.

The composition's `docs/lexicon.md` is the one source (it is also a library page, and the
handbook's lexicon section is generated from it). One entry per line:

    - **word** (other forms; mark: no) — one sentence. [Page](page.md)

The cockpit receives `{term, forms, text, mark}` for each in the library index and marks those words
in every page it renders, except a word flagged `mark: no`, whose everyday sense is the common
one in prose (box, door): that stays defined in the lexicon and the handbook, not underlined. A box whose composition has no such file simply marks nothing: a
checkout without it is a normal state, never an error for the reader.
"""

from __future__ import annotations

import re
from pathlib import Path

ENTRY = re.compile(
    r"^- \*\*(?P<term>[^*]+)\*\*(?: \((?P<forms>[^)]*)\))? — (?P<text>.+?)"
    r"(?: \[[^\]]+\]\([^)\s]+\))?$"
)


def brackets(text: str | None) -> tuple[list[str], bool]:
    """The other forms and the `mark: no` flag from the bracketed part of an entry."""
    forms, mark = [], True
    for part in (text or "").split(";"):
        part = part.strip()
        if re.sub(r"\s", "", part).lower() == "mark:no":
            mark = False
        elif part:
            forms = [f.strip() for f in part.split(",") if f.strip()]
    return forms, mark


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
            forms, mark = brackets(match["forms"])
            out.append({"term": match["term"].strip(), "forms": forms, "text": match["text"].strip(),
                        "mark": mark})
    return out

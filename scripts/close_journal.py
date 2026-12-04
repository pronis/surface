"""Bring every past journal note to the current shape and end the ones left open.

Each note in `HAI_JOURNAL_DIR` is rewritten journal first (`day.compose`). A past
note missing its `## The day` or its reflection gets them the way an evening now
writes them (`day.set_evening`): the reflection kept for that day, or one the
local model writes now from that day's record. A section pasted in by hand that
repeats the reflection word for word is dropped. A morning or reflection still
as the brief kept it gets the time it was written from the brief's cache, as a
heading of a newer note carries it (`day.STAMP`). Notes are never created for
days that have none. Run once after upgrading from the save-only journal, with
the surface's environment as its unit reads it (a shell `source` splits values
with spaces), from this repo:

    systemd-run --user --quiet --wait --pipe -p WorkingDirectory=$PWD \
        -p EnvironmentFile=$HOME/.config/hai/surface.env \
        .venv/bin/python scripts/close_journal.py [--dry-run]
"""

from __future__ import annotations

import sys
from datetime import date, datetime, time

from pronis_surface import brief, day
from pronis_surface.config import SURFACE, Config, token_for


def _words(text: str) -> str:
    return " ".join(text.split())


def close(note_date: date, token: str | None, dry: bool) -> str:
    folder = day.journal_dir()
    note = folder / f"{note_date:%Y-%m-%d}.md"
    front, owner, sections, stamps = day.split(note.read_text(encoding="utf-8"))
    evening = datetime.combine(note_date, time(23, 59, 59)).astimezone()
    open_ = note_date < date.today() and not {day.THE_DAY, day.REFLECTION} <= sections.keys()
    reflection = brief.reflection(evening) if open_ else None
    if open_ and not reflection and token and not dry:
        written = brief.read(token, "dusk", now=evening).get("text")
        reflection = None if written == brief.NOTHING_RECORDED else written
    # A reflection pasted in by hand under a heading of its own: the reflection now has its place.
    pasted = [h for h in sections if h not in day.MACHINE and reflection
              and _words(sections[h]) == _words(reflection)]
    if dry:
        return f"{note.name}: {'close' if open_ else 'reorder'}, reflection " \
               f"{'found' if reflection else 'none'}, dropping {pasted or 'nothing'}"
    if pasted:
        day._write_atomic(note, day.compose(front, owner,
                                            {h: t for h, t in sections.items() if h not in pasted},
                                            stamps))
    if open_:
        day.set_evening(reflection if day.REFLECTION not in sections else None,
                        evening, brief.work_cached(evening))
    else:
        day._set_section({}, evening)
    _stamp_from_cache(note, note_date)
    return f"{note.name}: {'closed' if open_ else 'reordered'}"


def _stamp_from_cache(note, note_date: date) -> None:
    front, owner, sections, stamps = day.split(note.read_text(encoding="utf-8"))
    kept = brief.cached(f"{note_date:%Y-%m-%d}")
    for part, heading in (("dawn", day.MORNING), ("dusk", day.REFLECTION)):
        entry = kept.get(part) or {}
        if (heading in sections and heading not in stamps and entry.get("at")
                and _words(entry.get("text") or "") == _words(sections[heading])):
            stamps[heading] = day.stamp(datetime.fromisoformat(entry["at"]).astimezone(),
                                        note_date)
    day._write_atomic(note, day.compose(front, owner, sections, stamps))


def main(argv: list[str]) -> int:
    folder = day.journal_dir()
    if folder is None:
        print("close-journal: HAI_JOURNAL_DIR is not set")
        return 1
    dry = "--dry-run" in argv
    token = None if dry else token_for(Config.from_env().tokens, SURFACE)
    for note in sorted(folder.glob("????-??-??.md")):
        print(close(date.fromisoformat(note.stem), token, dry))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

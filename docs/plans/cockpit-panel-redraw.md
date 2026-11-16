# Cockpit: panel redraws and the edit-mode picker (2026-11-16)

The owner reported three things on 2026-11-16: moving or editing a job in the Background panel feels like the whole page redraws; edit mode's add list is one flat list that is hard to read; and the manual coder element should be gone, with any other panels that do the same job as another named.

Two chunks, disjoint files, run in parallel in the main hai-surface checkout (cockpit files are static, served on reload; no unit restart needed). Each commits with a pathspec; the gate runs once after both have landed.

## Chunk A: the Background panel redraws only what changed (main session)

- Files: `cockpit/jobs.js`, `../docs/background.md` (hai-os) if what the owner sees changes, `cockpit/selftest.py` only for the jobs leg.
- Cause: `render()` empties `#jobs-list`, `#jobs-timers` and `#jobs-head` with `replaceChildren()` and rebuilds every row on every `jobs.read`/`jobs.saved`, and the panel asks again every 60 s. Every save (a move, a toggle, a field) throws away and rebuilds the whole panel, which loses the scroll position and the focus.
- Change: keep a row's DOM node when what it shows is unchanged, move rows instead of rebuilding them, and keep the focus on the control the owner used.
- Done-check: a browser check moves a job and asserts the untouched rows are the same DOM nodes and the panel's scroll position held; seen failing on the old `render()`.

## Chunk B: the add list grouped, unused panels last (Opus subagent)

- Files: `cockpit/edit.js` (`availableSurfaces`, `openPicker`), the picker's rules in `cockpit/style.css`, `cockpit/layout-default.json` and `cockpit/fixtures/layout-gate.json` only if a category field lands there, `cockpit/LAYOUT.md`, `cockpit/selftest.py` only for an edit-picker leg.
- Change: the picker lists panels under category headings; panels the owner has placed on no page go in a group at the end.
- The manual coder panel was removed on 2026-11-15 (`1c1a995`); confirm nothing still offers it.
- Duplicates: list panels that do the same job as another one, with the evidence. Deleting a panel is the owner's call, so the list is reported, not acted on.
- Done-check: a browser check opens the picker and asserts the headings, the order and that an unplaced panel sits in the last group; seen failing before the change.

## State (2026-11-16)

- Chunk A landed as `967c7ac`, Chunk B as `406c7fa`; the full gate passed after both (`OK: ruff pytest ...`).
- Open, the owner's call: which duplicate panels to remove or merge. The audit found `operator` the same as `jobs`; `budget` largely inside `trust`; `day` and `dawn` both titled "Today"; partial overlaps in `managed`/`approvals`, `sessions`/`history`, `ingest`/`senses`, and the "Last said" list in both `gateway` and `thread`. Nothing was removed.

## Chunk C: act on the duplicate audit (owner agreed 2026-11-16, same subagent as B)

- Remove `operator` (the jobs panel already shows each job's last run, switch and gates).
- Move `budget`'s local/cloud token split into `trust`, then remove `budget`.
- Retitle `day` to "Time spent".
- Drop the "Last said" list from `gateway` (`thread` keeps it).
- Fold `sessions` into a header line on `history`, then remove `sessions`.
- Merge `ingest` into `senses` as a counts line above the table, then remove `ingest`.
- Drop the pending-approvals count from `managed` (`approvals` has the cards).
- Each removal reaches: `index.html`, `snapshot.js`, `layout-default.json` (items and `descriptions`), `fixtures/layout-gate.json`, `library.py` `panels`, the panel's `docs/*.md` page, `selftest.py`, tests. The owner's stored layout places none of the removed panels (checked 2026-11-16).
- Done-check: full gate OK; a screenshot of trust, history and senses with the moved lines.
- Chunk C landed as hai-surface `a556011` and hai-os `640cf54`; the full gate passed after it. The plan is complete.

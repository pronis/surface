# Cockpit items from Focus point, 2026-10-20

The interface items on the owner's Focus point (`## AI system`), run by Sonnet
subagents chunk by chunk. Each chunk works in its own worktree of hai-surface
under `hai-os/.claude/worktrees/<name>` (never on the live checkout: the window
runs from it), commits there, and the lead cherry-picks onto `main`. Tests in a
worktree run with `PYTHONPATH=<worktree>/src`; never symlink the live `.venv`.
Window checks only through their launchers (`./.conductor-check window`).
A chunk is ticked when it lands on `main`; this file is deleted when all land.

## Chunks

- [ ] **C1 small cockpit fixes** (`wt-small`): the Mail panel's "Add an inbox"
  becomes a `+` in its heading that opens the form, as the Agenda's `cal-plus`
  does for calendars; the run ledger shows a long message folded like a
  notification (one line, opens on click) instead of spilling across the table.
  Files: `cockpit/index.html`, `cockpit/morning.js`, `cockpit/app.js`,
  `cockpit/style.css`/`morning.css`. Done: `./.conductor-check` cockpit legs
  pass, one screenshot of each panel looked at.
- [ ] **C2 background jobs panel** (`wt-jobs`, plus hai-os `background/` if the
  runner needs it): list order is the priority (number kept in `jobs.toml`,
  hidden; reordering rewrites it); a "Run now" on each job; rows compacted into
  fewer lines; the dream knobs sit directly above the dream jobs; the settings
  that apply to every job (`afk_minutes`, `max_coding_sessions`) are labelled
  as general, not dream. Model picker on every job is C3's. Files:
  `cockpit/jobs.js`, `src/hai_surface/jobs.py`, its tests, the jobs section of
  `cockpit/index.html` and `style.css`. Done: gate passes, screenshot looked at.
- [ ] **C3 one model picker everywhere** (after C1 and C2 land): every model
  choice on the page (header, coder planner/coder, jobs, the new Morning
  analysis picker next to its refresh button) is built by one module from one
  list, and that list includes the subscription models so a chat can be
  answered by them. Design proposal first, owner decides, then build.
- [ ] **C4 orb options** (`wt-window`): two toggles in the cockpit's settings,
  both off by default: "mini orb" (the orb drawn as small as the face in the
  cockpit header's top-right corner) and "orb stays put" (no moving); plus a
  minimise that hides the window until summoned. Files: `window/`, `avatar/`,
  the settings card. Done: `./.conductor-check window` passes, a `grim`
  capture looked at by the owner.
- [ ] **C5 OpenJarvis tab on Omarchy**: clicking OpenJarvis in the cockpit
  does nothing on this box; find why from its own logs, fix at the cause.
- [ ] **C6 omp-hai context use**: why an omp-hai session takes so much of the
  context window, whether it differs per box; fix at the cause.
- [ ] **C7 the HTML blueprint** (hai-os `docs/HAI-OS.html`): a light mode, and
  one new section describing this system in full but shorter than the help
  sections, linking to the interface's other documents.
</content>
</invoke>

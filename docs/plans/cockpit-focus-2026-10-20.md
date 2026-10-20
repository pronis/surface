# Cockpit items from Focus point, 2026-10-20

The interface items on the owner's Focus point (`## AI system`), run by Sonnet
subagents chunk by chunk. Each chunk works in its own worktree of hai-surface
under `hai-os/.claude/worktrees/<name>` (never on the live checkout: the window
runs from it), commits there, and the lead cherry-picks onto `main`. Tests in a
worktree run with `PYTHONPATH=<worktree>/src`; never symlink the live `.venv`.
Window checks only through their launchers (`./.conductor-check window`).
A chunk is ticked when it lands on `main`; this file is deleted when all land.

## Chunks

- [x] **C1 small cockpit fixes** (`70a28d5`, `a9fdd82`, docs hai-os `88299f4`): the Mail panel's "Add an inbox"
  becomes a `+` in its heading that opens the form, as the Agenda's `cal-plus`
  does for calendars; the run ledger shows a long message folded like a
  notification (one line, opens on click) instead of spilling across the table.
  Files: `cockpit/index.html`, `cockpit/morning.js`, `cockpit/app.js`,
  `cockpit/style.css`/`morning.css`. Done: `./.conductor-check` cockpit legs
  pass, one screenshot of each panel looked at.
- [x] **C2 background jobs panel** (`20f74aa`, `4454dfc`, `1aa7eeb`; hai-os `8616d2b`; was `wt-jobs`, plus hai-os `background/` if the
  runner needs it): list order is the priority (number kept in `jobs.toml`,
  hidden; reordering rewrites it); a "Run now" on each job; rows compacted into
  fewer lines; the dream knobs sit directly above the dream jobs; the settings
  that apply to every job (`afk_minutes`, `max_coding_sessions`) are labelled
  as general, not dream. Model picker on every job is C3's. Files:
  `cockpit/jobs.js`, `src/hai_surface/jobs.py`, its tests, the jobs section of
  `cockpit/index.html` and `style.css`. Done: gate passes, screenshot looked at.
- [x] **C3 one model picker everywhere** (`e37c26b`, `660f10c`, `865f0c1`; hai-os `4d45ea7`, `f478081`): every model
  choice on the page (header, coder planner/coder, jobs, the new Morning
  analysis picker next to its refresh button) is built by one module from one
  list, and that list includes the subscription models so a chat can be
  answered by them. Owner decided 2026-10-20: subscription chat without tools
  or memory; the trust panel shows its spend plus an optional limit as a % of
  the subscription; pickers only on jobs that call a model; the header pick
  persists; new D.90 supersedes D.80.
- [x] **C4 orb options** (`85d6188`, `0c53824`, `98e67ed`): two toggles in the cockpit's settings,
  both off by default: "mini orb" (the orb drawn as small as the face in the
  cockpit header's top-right corner) and "orb stays put" (no moving); plus a
  minimise that hides the window until summoned. Do-not-disturb also draws
  the mini orb while it is on (owner, 2026-10-20). Files: `window/`, `avatar/`,
  the settings card. Done: `./.conductor-check window` passes, a `grim`
  capture looked at by the owner.
- [ ] **C8 tray restore, no stays-put** (`wt-tray`, owner 2026-10-20): while the
  window is hidden, a tray icon (StatusNotifierItem via AyatanaAppIndicator3;
  Omarchy's quickshell Tray, KDE's system tray) brings it back on a click and
  goes away again; the "Orb stays put" option is removed (a drag already snaps
  back on Hyprland, so it did almost nothing). No tray or no library: the key,
  the signal and the timer still work. Files: `window/hai_window.py`,
  `window/optionscheck.*`, the cockpit's window menu, `docs/window-options.md`,
  hai-os `machine/install/install.sh` for the package. Owner added 2026-10-20:
  the header's window menu becomes separate icons (mini orb, minimise), minimise
  asks first and names the ways back (SUPER+F10, tray, 30 min), and a third icon
  shuts the whole of HAI OS down (`haictl down`) after a confirm naming how to
  start it again. Done: window and cockpit legs pass, owner sees the icon.
- [x] **C5 OpenJarvis tab on Omarchy**: gateway crash-looped on a stale pid
  naming a thread id (EvolveJarvis `46ecf3e1`), web UI never built here
  (hai-os `a34d426`).
- [x] **C6 omp-hai context use**: trimmed the tab itself, owner's choice
  (`cfc55e1`), ~9.7k to ~5.7k tokens.
- [x] **C7 the HTML blueprint** (hai-os `d7fd3ca`) (hai-os `docs/HAI-OS.html`): a light mode, and
  one new section describing this system in full but shorter than the help
  sections, linking to the interface's other documents.
</content>
</invoke>

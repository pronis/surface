# A faster gate

The gate (`.conductor-check`) took about 12.5 minutes on GitHub (main, run 47890536411): setup 60 s, avatar 128 s, avatar/rive 14 s, window 91 s, cockpit 366 s, python and integration 63 s, one leg after another. The browser legs ran serially because side by side on one runner they starve each other of cores.

## Done (pronis/surface#10)

- The CI gate runs on four runners at once: cockpit; avatar with avatar/rive; window; python with integration. The wall clock is now the cockpit job's.
- The avatar job runs four Chromes at a time (`HAI_GATE_JOBS=4`): the default, a third of the cores, is one on a 4-core runner.
- Two setup tests stopped waiting 20 s: `setup._json` read its timeout when the module loaded, so a test's shorter one never applied.
- Six cockpit checks that wait for something to go away (a tour ended, edit mode left, a removed row) use `until_none`: `until` skips None as "not answered yet", so each sat out its whole 3 to 5 s timeout and passed anyway. The leg went from 419 s to 374 s on the Galaxy Book.
- Two of the window leg's three 13 s toast waits poll instead. The one before the orb drag stays a sleep: polled, the drag failed locally with the toast already gone, cause not found.

## Next

1. **The cockpit leg.** It is one `main()` of about 10,400 lines that drives a single page through every check in turn, each one starting from the state the last one left. Splitting it into parallel processes would mean giving each group its own server, browser and starting state, so the cheaper wins come first. A line-by-line trace of `main()` (Galaxy Book, 419 s for the leg; the CI runner took 366 s) puts the time here:
   - **The header fold walk, about 73 s.** At each of 26 width and edit-mode pairs (`FIT`), it replays the whole window-menu and fold-menu protocol: hover, pin, unpin, a held click during a refit, do-not-disturb on and off, with 0.5 s and 0.4 s sleeps. The protocol does not depend on the width, only on the fit step, and the pairs fall into about 11 distinct (edit, step) cases. Suggested: keep the layout checks (fit step, overlap, reachability, screenshot) at every width, and run the full click protocol once per distinct (edit, step). Estimated 35 to 40 s saved; it covers less, so it needs the owner's yes.
   - **The Marketplace looks loop, about 43 s.** 8 themes × 3 tabs × 2 widths = 48 passes, each with a 0.6 s sleep, a sideways-scroll check and a full-page screenshot. Suggested: poll for the layout instead of sleeping, keep the scroll check in every theme, and take screenshots in one light and one dark theme only (12 instead of 48).
   - **The addon chip loop, about 20 s.** Widths × 4 themes × names × new/not-new, each one a socket push and a poll for the redraw.
   - **The page's own clocks, about 30 s.** The fake install advances one step per Marketplace poll (`POLL_MS` 1500 ms, five steps per app), and the armed buttons fall back after `ARM_MS` (6 s): the checks wait for them in real time. A test-only override (as `answer-timeout` already is in the URL) would remove most of it; it is a change to the product code, so it needs the owner's yes.
   - **Six waits for something to go away, 28 s.** Fixed on this branch: see Done.
2. **Cockpit checks that fail under CI load.** On 2026-12-07 surface#9 failed twice, on two different checks, neither in code it touched: "closing the tab left the session's bin greyed out", then "the day line drew 1 times in 1s of scrolling, wanted 0". For the second one, a frame queued before the first synthetic scroll may land after the counter resets. Each needs a run that shows its cause before it is changed.
3. **Screenshots.** The cockpit leg takes 89, some of them the same view in light and dark. Keep one per view that a check reads.
4. **The avatar face × state loop** may repeat what `state.check.mjs` already covers (suspected, unverified). Compare the two before cutting either.
5. **The window leg passes when its tools are missing.** With no xvfb, xdotool or typelibs it prints SKIP and exits 0, so a runner without them is green with nothing run. On CI, a missing tool should fail the leg.
6. **Hand-run scripts.** `window/fullcheck`, `focuscheck` and the probes are not gate legs. Say so at the top of each, so nobody counts them as coverage.

# A faster gate

The gate (`.conductor-check`) took about 12.5 minutes on GitHub (main, run 47890536411): setup 60 s, avatar 128 s, avatar/rive 14 s, window 91 s, cockpit 366 s, python and integration 63 s, one leg after another. The browser legs ran serially because side by side on one runner they starve each other of cores.

## Done (pronis/surface#10)

- The CI gate runs on four runners at once: cockpit; avatar with avatar/rive; window; python with integration. The wall clock is now the cockpit job's.
- The avatar job runs four Chromes at a time (`HAI_GATE_JOBS=4`): the default, a third of the cores, is one on a 4-core runner.
- Two setup tests stopped waiting 20 s: `setup._json` read its timeout when the module loaded, so a test's shorter one never applied.
- Two of the window leg's three 13 s toast waits poll instead. The one before the orb drag stays a sleep: polled, the drag failed locally with the toast already gone, cause not found.

## Next

1. **Split the cockpit leg.** It is one 14k-line serial `cockpit/selftest.py`, and its fixed sleeps add up to only about 29 s, so the time is in the checks themselves. First time each section, then run two or three groups in parallel processes. The module globals they share (`PORT`, `DEBUG_PORT`, `MESSAGES_SERVED`, `PANELS_ASKED`) become per-process.
2. **Cockpit checks that fail under CI load.** On 2026-12-07 surface#9 failed twice, on two different checks, neither in code it touched: "closing the tab left the session's bin greyed out", then "the day line drew 1 times in 1s of scrolling, wanted 0". For the second one, a frame queued before the first synthetic scroll may land after the counter resets. Each needs a run that shows its cause before it is changed.
3. **Screenshots.** The cockpit leg takes 89, some of them the same view in light and dark. Keep one per view that a check reads.
4. **The avatar face × state loop** may repeat what `state.check.mjs` already covers (suspected, unverified). Compare the two before cutting either.
5. **The window leg passes when its tools are missing.** With no xvfb, xdotool or typelibs it prints SKIP and exits 0, so a runner without them is green with nothing run. On CI, a missing tool should fail the leg.
6. **Hand-run scripts.** `window/fullcheck`, `focuscheck` and the probes are not gate legs. Say so at the top of each, so nobody counts them as coverage.

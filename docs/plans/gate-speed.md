# A faster gate

The gate (`.conductor-check`) took about 12.5 minutes on GitHub (main, run 47890536411): setup 60 s, avatar 128 s, avatar/rive 14 s, window 91 s, cockpit 366 s, python and integration 63 s, one leg after another. The browser legs ran serially because side by side on one runner they starve each other of cores.

## Done (pronis/surface#10)

- The CI gate runs on four runners at once: cockpit; avatar with avatar/rive; window; python with integration. The wall clock is now the cockpit job's.
- The avatar job runs four Chromes at a time (`HAI_GATE_JOBS=4`): the default, a third of the cores, is one on a 4-core runner.
- Two setup tests stopped waiting 20 s: `setup._json` read its timeout when the module loaded, so a test's shorter one never applied.
- Six cockpit checks that wait for something to go away (a tour ended, edit mode left, a removed row) use `until_none`: `until` skips None as "not answered yet", so each sat out its whole 3 to 5 s timeout and passed anyway. The leg went from 419 s to 374 s on the Galaxy Book.
- The header fold walk runs its click protocol (hover, pin, unpin, a held click during a refit, do-not-disturb on and off) once per fit step and edit mode, not at each of the 26 widths; every width keeps its layout checks and screenshot (header walk 77 s to 42 s).
- The Marketplace takes its tab and details screenshots in one light and one dark look instead of all 16 (looks loop 42 s to 13 s).
- The selftest sets a test-only `poll-ms` (300 ms) in the cockpit's URL: the fake install advances one step per Marketplace poll, so each install no longer waits five 1.5 s polls (Marketplace 117 s to 53 s). The window never sets it. An `arm-ms` override was dropped: no check waits for an arm to fall back.
- With these, the leg went from 419 s to 275 s on the Galaxy Book, traced line by line.
- Two of the window leg's three 13 s toast waits poll instead. The one before the orb drag stays a sleep: polled, the drag failed locally with the toast already gone, cause not found.

## Done (skipping legs that already passed)

- A browser leg's pass is recorded per input key in the clone's shared git directory (`.git/pronis-gate/passed/<leg>/<key>`), not one key per worktree, so a branch worktree's first gate skips every leg whose files main already passed. Before, each new worktree ran every leg once.
- CI keeps the same record in the Actions cache and runs its named legs with `GATE_SKIP_PASSED=1`. Over the 80 commits before this change, the cockpit leg's inputs changed in 44, the window's in 45, the avatar's in 6 and avatar/rive's in 3, so about half of pull requests skip the cockpit job's 4-minute leg.
- What the keys leave out (the pronis checkout, the engine venv, the runner image, apt packages) is caught by a nightly run of every leg (`GATE_ALL=1`, 03:23 UTC), also runnable by hand from the Actions tab.
- A leg is keyed on the files it reads in the pronis checkout around this repo too (`../path` rows in `gate-inputs`), and its trace fails on any read there the rows miss. Before, the cockpit leg's reads of the root's `NAME`, blueprint and addon catalogue, and of the texting and prospects addons' pages, were in no key, so a change there left it skipped and green. Found by tracing the cockpit and window legs with the filter widened to the whole checkout.
- A traced leg whose strace lost a process runs once more (`scripts/gate_trace.py` `run_traced`). A tracee killed between its stop and strace releasing it makes the kernel answer EIO, which strace treats as fatal and which ends the whole leg: on this pull request's first CI run avatar/rive died at 7 s with `strace: ptrace(PTRACE_LISTEN,...): Input/output error` at 61% core wait. Seen once in the 60 CI runs before; a second loss in a row fails the leg.
- A review of the pull request found a red leg left skippable: nothing deleted a pass, so a nightly `GATE_ALL` run that failed on what no key covers left the next run skipping that leg green. A failing leg now deletes its pass and CI saves the record after a failure too. The same review: a leg's process left holding stderr open could hold the traced leg until its timeout (stderr is now read on a thread); a strace loss in a leg that still passed was judged as a full trace (it reruns now); a symlink inside a `../` row was not keyed (followed now); the texting rows ignored `HAI_MESSAGES_DIR` (followed now); a `../` file changing during the run got the old key stamped (the key is checked again before stamping); and `gate.yml`, which sets the legs' environment, was in no key (a `*` row now).
- Rejected: skipping a CI job's setup (about 2 minutes) when all its legs are unchanged. The python job always runs and needs the same setup, and the run lasts as long as its slowest job, so it would save runner minutes (free for a public repository) and no waiting.
- Rejected: choosing legs from `git diff` against the pull request's base. It is a second mechanism beside the stamps, and it trusts a diff where the stamps trust a pass on the exact bytes.

## Next

1. **The cockpit leg.** It is one `main()` of about 10,400 lines that drives a single page through every check in turn, each one starting from the state the last one left. Splitting it into parallel processes would mean giving each group its own server, browser and starting state, so the cheaper wins came first (see Done). What is left from the line trace:
   - **The addon chip loop, about 16 to 25 s.** Widths × 4 themes × names × new/not-new, each one a socket push and a poll for the redraw. It varied by 9 s between two runs on the same code.
2. **Cockpit checks that fail under CI load.** On 2026-12-07 surface#9 failed twice, on two different checks, neither in code it touched: "closing the tab left the session's bin greyed out", then "the day line drew 1 times in 1s of scrolling, wanted 0". For the second one, a frame queued before the first synthetic scroll may land after the counter resets. Each needs a run that shows its cause before it is changed.
3. **Screenshots.** The cockpit leg takes 89, some of them the same view in light and dark. Keep one per view that a check reads.
4. **The avatar face × state loop** may repeat what `state.check.mjs` already covers (suspected, unverified). Compare the two before cutting either.
5. **The window leg passes when its tools are missing.** With no xvfb, xdotool or typelibs it prints SKIP and exits 0, so a runner without them is green with nothing run. On CI, a missing tool should fail the leg.
6. **Hand-run scripts.** `window/fullcheck`, `focuscheck` and the probes are not gate legs. Say so at the top of each, so nobody counts them as coverage.

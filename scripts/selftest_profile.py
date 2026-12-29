"""Run cockpit/selftest.py and print which of its lines the wall time went to.

    env -u DISPLAY -u WAYLAND_DISPLAY nice -n 19 python3 scripts/selftest_profile.py > profile.log

For a page check past `.test-budget`: it samples the main thread every 50 ms and counts each selftest line on
the stack, so a line's figure includes what it called. It takes as long as the check itself.
What running it taught (2026-12-29, the gate's cockpit leg from 450 s to 383 s): nearly all the time is waiting, not work, and a figure
close to a wait's own limit is a wait that cannot succeed (`until` never accepts None; use `until_none`).
"""
import collections
import runpy
import sys
import threading
import time
from pathlib import Path

COCKPIT = Path(__file__).resolve().parent.parent / "cockpit"
SELFTEST = COCKPIT / "selftest.py"
lines: collections.Counter = collections.Counter()


def sample(thread: int, every: float = 0.05) -> None:
    while True:
        time.sleep(every)
        frame, seen = sys._current_frames().get(thread), set()
        while frame:
            path = Path(frame.f_code.co_filename)
            if path.parent == COCKPIT:
                seen.add((path.name, frame.f_lineno, frame.f_code.co_name))
            frame = frame.f_back
        for line in seen:
            lines[line] += every


if __name__ == "__main__":
    threading.Thread(target=sample, args=(threading.main_thread().ident,), daemon=True).start()
    sys.path.insert(0, str(COCKPIT))
    sys.argv = [str(SELFTEST)]
    code, start = 0, time.monotonic()
    try:
        runpy.run_path(str(SELFTEST), run_name="__main__")
    except SystemExit as done:
        code = done.code
    print(f"took {time.monotonic() - start:.0f} s, exit {code}")
    for (name, number, function), seconds in lines.most_common(100):
        text = (COCKPIT / name).read_text().splitlines()[number - 1].strip()
        print(f"{seconds:7.1f} s  {name}:{number} {function}  {text[:110]}")
    sys.exit(code)

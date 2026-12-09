"""Check that `gate-inputs` names every repo file a gate leg reads.

The gate (`.conductor-check`) skips a browser leg whose inputs are byte-for-byte the ones
it last passed on, and `gate-inputs` says which files those are. A file the leg reads
but the table leaves out is a change that would skip the leg grading it. So the gate
runs each such leg under strace and hands the trace to this script, which keeps every
tracked file the leg opened, stat'ed or executed and fails on any the table misses.

    python3 scripts/gate_trace.py cockpit window         # run and trace those legs
    python3 scripts/gate_trace.py                        # every leg gate-inputs names
    python3 scripts/gate_trace.py --from t.tr cockpit    # judge a trace already taken
    python3 scripts/gate_trace.py --list cockpit         # the files the table gives a leg

Run it unsandboxed. A traced leg must pass for its trace to count: one that stops early
has read less. `--verbose` also names table entries the run never read and the repo
directories it listed (a new file there could change the leg without rerunning it).
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "gate-inputs"
SYSCALLS = "openat,open,execve,newfstatat,statx,stat,lstat,readlink,access,faccessat2"
# pid name(dirfd<dir>, "path", ...) = result   — strace -f -y output.
LINE = re.compile(r'^\d+ +(\w+)\((?:(?:AT_FDCWD|\d+)<([^>]*)>, )?"([^"]*)"(.*)\) += (-?\d+)')


def table(path: Path = TABLE) -> dict[str, list[str]]:
    """`leg pathspec` per line; a `*` line is read by every leg, and `untraced leg` names a
    leg the gate keys without the audit. # starts a comment."""
    out: dict[str, list[str]] = {}
    for raw in path.read_text().splitlines():
        words = raw.split("#", 1)[0].split()
        if not words:
            continue
        if len(words) != 2:
            raise SystemExit(f"gate-inputs: want `leg pathspec`, got {raw!r}")
        out.setdefault(words[0], []).append(words[1])
    return out


def pathspecs(leg: str, rows: dict[str, list[str]]) -> list[str]:
    return rows.get("*", []) + rows[leg]


#: A row starting here names a file or folder of another checkout of the composition (the pronis
#: root this repo sits in), keyed on its content rather than through git.
OUTSIDE = "../"
#: What a leg reads outside this repo that is no one's input: installed packages and caches.
NOT_INPUTS = {".venv", "node_modules", ".git", "__pycache__"}


def inside(specs: list[str]) -> list[str]:
    return [s for s in specs if not s.startswith(OUTSIDE)]


def uncovered(beyond: set[str], specs: list[str], root: Path = ROOT) -> list[str]:
    """The outside reads (`../path`, resolved) that no outside row names, as a file or a folder above it."""
    top = root.resolve().parent
    # A row linked out of the composition (a worktree beside links to a checkout) is skipped,
    # as parse drops the reads that resolve there.
    paths = [(root / s).resolve(strict=False) for s in specs if s.startswith(OUTSIDE)]
    have = [OUTSIDE + str(p.relative_to(top)) for p in paths if p.is_relative_to(top)]
    return sorted(b for b in beyond if not any(b == h or b.startswith(h + "/") for h in have))


def files(specs: list[str] | None = None) -> set[str]:
    """Tracked files, all or those the pathspecs match: the very set the gate hashes."""
    cmd = ["git", "ls-files", "-z", "--", *(specs or [])]
    out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=True)
    return set(filter(None, out.stdout.split("\0")))


def parse(lines, root: Path, tracked: set[str]) -> tuple[set[str], set[str], set[str]]:
    """Tracked files a trace touched successfully, the repo directories it listed, and the files
    it touched in the composition around this repo, as `../path`."""
    read: set[str] = set()
    listed: set[str] = set()
    beyond: set[str] = set()
    top = root.parent
    dirs = {str(Path(f).parent) for f in tracked}
    pending: dict[str, str] = {}
    for line in lines:
        line = line.rstrip("\n")
        # Another process's call can land between a call and its result: strace splits it
        # in two, "pid call(args <unfinished ...>" then "pid <... call resumed>rest".
        pid, _, body = line.partition(" ")
        if body.endswith("<unfinished ...>"):
            pending[pid] = line[: -len("<unfinished ...>")].rstrip()
            continue
        if body.lstrip().startswith("<... ") and "resumed>" in body:
            if pid not in pending:
                continue
            line = pending.pop(pid) + body.split("resumed>", 1)[1]
        m = LINE.match(line)
        if not m or int(m[5]) < 0:
            continue
        call, base, arg, rest = m[1], m[2], m[3], m[4]
        if not arg.startswith("/") and not base:
            continue  # a bare relative path: its process's directory is not in the line
        path = Path(arg) if arg.startswith("/") else Path(base) / arg
        path = path.resolve(strict=False)
        try:
            rel = str(path.relative_to(root))
        except ValueError:
            directory = "O_DIRECTORY" in rest or "S_IFDIR" in rest
            if path.is_relative_to(top) and not directory and not NOT_INPUTS & set(path.parts):
                beyond.add(OUTSIDE + str(path.relative_to(top)))
            continue
        if call in ("openat", "open") and "O_DIRECTORY" in rest:
            if rel in dirs:
                listed.add(rel)
        elif rel in tracked:
            read.add(rel)
    return read, listed, beyond


def trace_command(leg: str, out: Path) -> list[str]:
    """The leg's check.sh under strace, the trace filtered to lines naming this tree as it
    is written: a browser leg's whole trace runs to gigabytes. --seccomp-bpf stops only on
    the traced calls, yet one strace serves every process of the leg: in the window leg it
    sat at 80-100% of a core while the checks started, and a GTK window that maps in 0.6 s
    alone took 5 to 6.6 s (2026-12-02). A check's waits poll, with deadlines that allow that."""
    keep = f"|grep -F -e {shlex.quote(str(ROOT.parent))} -e 'resumed>' > {shlex.quote(str(out))}"
    return ["strace", "-f", "--seccomp-bpf", "-qq", "-y", "-s", "400",
            "-e", f"trace={SYSCALLS}", "-o", keep, f"./{leg}/check.sh"]


#: Seconds the leg's last stderr lines get to arrive after it exits.
STDERR_GRACE = 5.0


def run_traced(cmd: list[str], tries: int = 2) -> int:
    """Run the traced leg, its stderr passed through, and once more if strace lost a process. A
    tracee killed between its stop and strace releasing it makes the kernel answer EIO, which
    strace treats as fatal: it ends the whole leg (surface#11 on CI, avatar/rive at 61% core wait,
    2026-12-08). That says nothing about the code, and even a leg that still exits 0 leaves a
    trace missing reads; a second loss fails the leg."""
    attempt = 0
    while True:
        attempt += 1
        p = subprocess.Popen(cmd, cwd=ROOT, stderr=subprocess.PIPE, text=True, errors="replace")
        lost: list[str] = []
        # A thread, so a child the leg left behind holding stderr open cannot hold the verdict.
        reader = threading.Thread(target=_relay, args=(p.stderr, lost), daemon=True)
        reader.start()
        rc = p.wait()
        reader.join(timeout=STDERR_GRACE)
        if not lost:
            return rc
        if attempt >= tries:
            print(f"FAIL: strace lost a process twice ({lost[0]}), so the trace is partial", flush=True)
            return rc or 1
        print(f"WARN: strace lost a process ({lost[0]}), so the leg ended without a verdict; running it again", flush=True)


def _relay(stream, lost: list[str]) -> None:
    for line in stream:
        sys.stderr.write(line)
        if line.startswith("strace: ptrace("):
            lost.append(line.strip())


def judge(leg: str, lines, rows: dict[str, list[str]], verbose: bool) -> bool:
    tracked = files()
    read, listed, beyond = parse(lines, ROOT, tracked)
    if not read:
        print(f"FAIL {leg}: the trace names no tracked file, so the leg did not run under it")
        return False
    have = files(inside(pathspecs(leg, rows)))
    missing = sorted(read - have) + uncovered(beyond, pathspecs(leg, rows))
    for p in missing:
        print(f"FAIL {leg}: reads {p}, which gate-inputs does not give it — add it there")
    if verbose:
        for spec in inside(rows[leg]):
            if not read & files([spec]):
                print(f"note {leg}: gate-inputs gives it {spec}, which this run never read")
        for d in sorted(listed):
            print(f"note {leg}: listed {d}/ — would a new file there change the leg?")
    if not missing:
        print(f"OK {leg}: the {len(read)} tracked files and {len(beyond)} outside this repo it read are all in gate-inputs")
    return not missing


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("legs", nargs="*")
    ap.add_argument("--from", dest="trace_file", type=Path, help="judge this trace instead of running the leg")
    ap.add_argument("--list", action="store_true", help="print the files gate-inputs gives each leg")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)
    rows = table()
    legs = a.legs or [leg for leg in rows if leg not in ("*", "untraced")]
    ok = True
    for leg in legs:
        if leg not in rows or leg in ("*", "untraced"):
            print(f"FAIL {leg}: no such leg in gate-inputs")
            ok = False
        elif a.list:
            specs = pathspecs(leg, rows)
            print("\n".join(sorted(files(inside(specs))) + [s for s in specs if s.startswith(OUTSIDE)]))
        elif a.trace_file:
            ok &= judge(leg, a.trace_file.open(errors="replace"), rows, a.verbose)
        else:
            # The leg's own output passes through: the gate runs a leg this way and logs it.
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "trace"
                sys.stdout.flush()
                rc = run_traced(trace_command(leg, out))
                if rc:
                    # Its trace is partial, and its own rc is what the gate must see.
                    return rc
                ok &= judge(leg, out.open(errors="replace"), rows, a.verbose)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

"""Stands in for the composition's capabilities.py, clearance.py and clearance_bench.py in the tests: logs
its argv to `$STUB_LOG` and prints what those tools print (shapes copied from their docstrings
and READMEs). `$STUB_FAIL` is `<tool>` or `<tool>:<verb>` to make that call exit 1 with a message;
`$STUB_RUN_DIR` is the directory a finished run reports."""

from __future__ import annotations

import json
import os
import sys

tool, args = sys.argv[1], sys.argv[2:]
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps([tool, *args]) + "\n")
verb = args[0] if args else ""
if os.environ.get("STUB_FAIL") in (tool, f"{tool}:{verb}"):
    print(f"{tool}: it broke", file=sys.stderr)
    sys.exit(1)

if tool == "capabilities":
    ids = [a for a in args[1:]]
    sources = {"nvidia-nemotron-3-nano-4b-ud-q4_k_xl": "table", "qwen3.6-35b-a3b": "size", "mystery": "default"}
    if verb == "list":
        sizes = {"qwen3.6-35b-a3b": 35.0, "qwen3-0.6b-q8_0": 0.6,
                 "nvidia-nemotron-3-nano-4b-ud-q4_k_xl": 4.0}
        out = [{"id": m, "kinds": ["research", "reasoning", "human", "memory"],
                "source": sources.get(m.lower().rsplit("/", 1)[-1], "yours"),
                "params_b": sizes.get(m.lower().rsplit("/", 1)[-1])} for m in ids]
    else:
        out = {"id": ids[0], "kinds": ids[1:], "source": "yours"}
    print(json.dumps(out))
elif tool == "clearance":
    print(json.dumps({"models": {"qwen3.6-35b-a3b": {
        "kinds": ["code", "research"], "source": "size",
        "setups": {"agent/told": {"code": {"runs": 11, "passes": 8}}},
        "verdict": "not enough runs to clear for code (need 20)", "suggested": None}}}))
elif tool == "estimate":
    if verb == "show":
        print(json.dumps(json.loads(os.environ.get("STUB_ESTIMATE", '{"state": "none"}'))))
    elif verb == "cost":
        print(json.dumps({"model": args[2], "cloud": True, "models": len(args) - 3, "calls": 7,
                          "reserve_usd": 0.42, "minutes": 9}))
    else:
        print(json.dumps({"stamp": "20261123-100000", "unit": "hai-estimate"}))
elif tool == "bench":
    if verb == "list":
        print(json.dumps({"runs": [
            {"stamp": "20261122-190000", "state": "queued", "start": "2026-11-23T02:00:00+01:00",
             "box": "tiiny", "models": ["qwen3.6-35b-a3b"], "tasks": 12, "dir": os.environ["STUB_RUN_DIR"],
             "status": None},
            {"stamp": "20261120-190000", "state": "finished", "start": "2026-11-20T19:00:00+01:00",
             "box": "tiiny", "models": ["qwen3.6-35b-a3b"], "tasks": 12, "dir": os.environ["STUB_RUN_DIR"],
             "status": {"state": "finished"}}], "units": []}))
    elif verb == "cost":
        print(json.dumps({"models": args[1:2], "tasks": 12, "tasks_requested": 20, "tasks_available": 12,
                          "repeats": 2, "cells": 24, "seconds_per_cell": 600.0,
                          "load_seconds_per_model": None, "hours": 4.0, "measured": ["x"],
                          "absent": ["load_seconds_per_model: none timed yet"]}))
    elif verb == "queue":
        print(json.dumps({"stamp": "20261122-200000", "unit": "u", "start": "s", "dir": "d", "cost": {}}))
    else:
        print(json.dumps({"stamp": args[1], "stopped": {}}))

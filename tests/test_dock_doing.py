"""The header's "what is running" line (cockpit/dock.js), against the real module with a fake page and clock.

A tool call often ends within milliseconds, so a line that followed every start and end blinked (2026-12-30)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

DOCK = Path(__file__).resolve().parents[1] / "cockpit" / "dock.js"

# dock.js's two imports are swapped for stand-ins: model.js needs the whole page and a generated name.js.
SCRIPT = """
import { mock } from "node:test";
import { readFileSync } from "node:fs";
mock.timers.enable({ apis: ["setTimeout"] });
const on = new Set(), line = { textContent: "", classList: { toggle: (c, v) => (v ? on.add(c) : on.delete(c)) } };
globalThis.page = { dockDoing: line };
globalThis.document = { addEventListener() {}, querySelector: () => null };
const js = (code) => "data:text/javascript," + encodeURIComponent(code);
const source = readFileSync(process.argv[1], "utf8")
  .replace('"./model.js"', JSON.stringify(js("export const el = globalThis.page")))
  .replace('"./wire.js"', JSON.stringify(js("export const link = null")));
const dock = await import(js(source));
const seen = [];
const wait = (ms) => { for (let t = 0; t < ms; t += 50) { mock.timers.tick(50);
  if (seen.at(-1) !== line.textContent) seen.push(line.textContent); } };
%s
console.log(JSON.stringify({ seen, busy: on.has("busy") }));
"""


def play(steps: str) -> dict:
    out = subprocess.run(["node", "--input-type=module", "-e", SCRIPT % steps, str(DOCK)],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def test_short_calls_never_reach_the_line():
    got = play("""for (let i = 0; i < 5; i++) {
      dock.startDoing("tool:" + i, "vault_read()"); wait(300); dock.endDoing("tool:" + i); wait(5000); }""")
    assert got == {"seen": [""], "busy": False}


def test_short_calls_leave_the_longer_work_on_the_line():
    got = play("""dock.startDoing("run:1", "run 1"); wait(3000);
      for (let i = 0; i < 5; i++) { dock.startDoing("tool:" + i, "vault_read()"); wait(300); dock.endDoing("tool:" + i); wait(300); }
      wait(3000);""")
    assert got == {"seen": ["", "run 1"], "busy": True}


def test_a_long_call_shows_and_clears_when_it_ends():
    got = play("""dock.startDoing("tool:1", "research()"); wait(9000); dock.endDoing("tool:1"); wait(3000);""")
    assert got == {"seen": ["", "research()", ""], "busy": False}


def test_a_reconnect_clears_a_call_whose_end_was_missed():
    got = play("""dock.startDoing("tool:1", "research()"); wait(9000); dock.resetDoing(); wait(3000);""")
    assert got == {"seen": ["", "research()", ""], "busy": False}

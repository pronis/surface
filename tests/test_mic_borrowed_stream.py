"""avatar/mic.js records on the wake word's open stream, without a second capture.

A wake used to call getUserMedia again, so "Listening…" waited on a second device
open and the words said in that gap were lost. Run in node against stubbed Web
Audio: the module is plain ES and touches the browser only through these globals.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

MIC = (Path(__file__).resolve().parent.parent / "avatar" / "mic.js").as_uri()

SCRIPT = """
const log = { gum: 0, stopped: 0 };
const stream = () => ({ getTracks: () => [{ stop: () => { log.stopped++; } }] });
Object.defineProperty(globalThis, "navigator", { configurable: true,
  value: { mediaDevices: { getUserMedia: async () => { log.gum++; return stream(); } } } });
globalThis.AudioContext = class {
  constructor() { this.sampleRate = 16000; this.destination = {}; }
  createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
  createScriptProcessor() { return { connect() {}, disconnect() {} }; }
  close() {}
};
const { createMicrophone } = await import(process.argv[1]);
const states = [];
const mic = createMicrophone({ send: () => true, report: (s) => states.push(s) });
await mic.start(stream());
const borrowed = { gum: log.gum, recording: mic.recording };
mic.stop();
const afterBorrowed = log.stopped;
await mic.toggle();
mic.stop();
console.log(JSON.stringify({ borrowed, afterBorrowed, gum: log.gum, stopped: log.stopped, states }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_wake_records_on_the_spotters_stream_and_leaves_it_open():
    out = subprocess.run(["node", "--input-type=module", "-e", SCRIPT, MIC],
                         capture_output=True, text=True, timeout=30, check=True)
    result = json.loads(out.stdout)
    assert result["states"], "the recorder reported nothing"
    # Borrowed: no getUserMedia, recording at once, and its tracks left running.
    assert result["borrowed"] == {"gum": 0, "recording": True}
    assert result["afterBorrowed"] == 0
    # A press still opens its own capture and closes it.
    assert result["gum"] == 1
    assert result["stopped"] == 1

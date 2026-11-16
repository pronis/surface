/* The microphone: Talk instead of type, the F10 key and the voice events. */

import { createMicrophone } from "./avatar/mic.js";
import { setSpeaking } from "./morning.js";
import { fitInput } from "./compose.js";
import { el } from "./model.js";
import { showSaid } from "./dock.js";
import { link } from "./wire.js";

// -- the microphone ---------------------------------------------------------

/* Talk instead of type. The capture, the downsample and the framing are shared
   with the always-on window (avatar/mic.js); what stays here is how this page
   draws it. What comes back lands in the compose box and leaves as a turn in
   the same breath: stopping the recording is the send gesture, so talking to
   the box never needs a second press. */
// Whatever was already in the box when the mic opened, frozen there so a
// growing partial — and then the final transcript — appends after it rather
// than after its own last partial, which would double it up.
let voicePrefix = null;
// The wake word's state (the "hey jarvis" section below), declared before the
// microphone whose report reads it.
let wake = null; // wake.js's instance, loaded the first time the control is on
let wakeQuiet = 0; // seconds; 0 is off
let woken = false; // the recording running now was started by the phrase

const microphone = createMicrophone({
  send: (message) => link.send(message),
  report: (state, detail) => {
    el.composeMic.classList.toggle("recording", state === "recording");
    el.composeMic.textContent = state === "recording" ? "Stop" : "Talk";
    // One microphone, two buttons: the header one is an icon with no label to
    // swap, so it only ever needs the state a glance can read from across the
    // page — recording or not.
    el.headMic.classList.toggle("recording", state === "recording");
    if (state === "recording") {
      voicePrefix = el.composeInput.value;
      showSaid("Listening…");
    } else if (state === "sending") showSaid("Transcribing…");
    else if (state === "error") showSaid(detail, true);
    else showSaid("");
    // Any end of a recording, by press, F10 or quiet, puts the wake word back to listening.
    if (state !== "recording") {
      woken = false;
      wake?.release();
    }
  },
});

el.composeMic.onclick = () => microphone.toggle();
el.headMic.onclick = () => microphone.toggle();

/* F10 starts and stops it from anywhere on the page, the compose box included:
   talking to the box must not need the pointer, and a function key is one of
   the few a textarea has no use of its own for. Consumed, always — WebKitGTK
   hands a key the page did not use back to the toplevel, and a press that
   arrives twice would start the recorder and stop it again. It only reaches
   the page that has focus; a key that works with another window in front is a
   compositor binding, not a line of JavaScript. */
document.addEventListener("keydown", (e) => {
  if (e.key !== "F10" || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
  e.preventDefault();
  microphone.toggle();
});

export function voiceToggle() {
  /* The global hotkey, arriving from the compositor by way of the gateway
     rather than as a key this page could see. Only a visible page answers:
     every attached body is asked, and a cockpit left open in a background
     tab must not start recording the room alongside the window in front. */
  if (document.visibilityState === "visible") microphone.toggle();
}

export function voicePartial(value) {
  // The growing hypothesis, into the box the final text lands in — and onto
  // the said line under the face, in the same "Heard: …" words the accurate
  // one uses. One line that refreshes: the partial is what the box has so
  // far, the final overwrites it in place, and the owner reads the same spot
  // throughout rather than watching two of them disagree.
  if (typeof value.text === "string") {
    const prefix = voicePrefix || "";
    el.composeInput.value = prefix && value.text ? `${prefix} ${value.text}` : (value.text || prefix);
    fitInput();
    if (value.text) showSaid(`Heard: ${value.text}`);
  }
}

export function voiceTranscript(value) {
  const prefix = voicePrefix || "";
  voicePrefix = null;
  if (value.error) {
    showSaid(`Could not transcribe that: ${value.error}`, true);
  } else if (value.text) {
    // Into the box and straight out as a turn: stopping the microphone is
    // the owner's send gesture, so nothing else has to be pressed. Whatever
    // was typed before the mic opened rides along in front of it.
    el.composeInput.value = prefix ? `${prefix} ${value.text}` : value.text;
    fitInput();
    // No "Heard: …" line of its own: the words are a turn now, and the reply
    // streaming onto this same line is what the owner is waiting for.
    el.composeForm.requestSubmit();
  } else {
    showSaid("Heard nothing.");
  }
}

export function voiceSpeaking(value) {
  /* The box is talking. `listen` is the gateway's open-mic setting: with it
     on the microphone opens by itself so talking over the reply is enough to
     cut it, and the first chunk of that recording is what stops the reply.
     Only a visible page, for the same reason the relayed hotkey checks. */
  showSaid(value.on ? "Speaking…" : "");
  // The music never plays under the box's voice (window/music.py's `hold`).
  window.webkit?.messageHandlers?.hai?.postMessage({ music: { hold: !!value.on } });
  setSpeaking(value.on);
  if (value.on && value.listen && !microphone.recording
      && document.visibilityState === "visible") {
    microphone.toggle();
  }
}

// -- "hey jarvis" -----------------------------------------------------------

/* The wake word (hai-os D.135). With the compose box's control on, this page
   listens for the phrase itself (hai-voice/web, served at ./wake/), presses
   Talk when it hears it, and presses it again once the owner has been quiet
   for the chosen seconds. A recording started by a press is never ended by
   quiet. It listens only while the page is visible: a cockpit left in a
   background tab must not hold the room's microphone. */

function reportWake(state, detail) {
  if (el.composeWake) el.composeWake.dataset.state = state;
  if (state === "error") showSaid(detail, true);
}

async function syncWake() {
  const want = () => wakeQuiet > 0 && document.visibilityState === "visible";
  if (!want()) {
    wake?.disarm();
    return;
  }
  if (!wake) {
    // Loaded on first use: 18 MB of spotter is not fetched by a box that never turns it on.
    const { createWake } = await import("./wake/wake.js");
    wake ??= createWake({
      onWake: () => {
        if (microphone.recording) return false;
        // On the spotter's own open stream: a second getUserMedia here was the pause
        // between the phrase and "Listening…", and the words said in it were lost.
        microphone.start(wake.stream);
        woken = true;
        return true;
      },
      onQuiet: () => {
        if (woken && microphone.recording) microphone.toggle();
      },
      report: reportWake,
    });
    if (!want()) return;
  }
  wake.setQuiet(wakeQuiet);
  // "off" only: an error stays shown until the owner turns the control off and on again,
  // rather than asking for the microphone again on every menu the gateway sends.
  if (wake.state === "off") wake.arm();
}

export function setWake(seconds) {
  const was = wakeQuiet;
  wakeQuiet = seconds;
  if (!seconds && was) wake?.disarm(); // off clears an error too
  syncWake();
}

document.addEventListener("visibilitychange", syncWake);

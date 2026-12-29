/* The microphone: Talk instead of type, the F10 key and the voice events. */

import { createMicrophone } from "./avatar/mic.js";
import { fitInput, setSpeaking } from "./compose.js";
import { el } from "./model.js";
import { showSaid } from "./dock.js";
import { link } from "./wire.js";
import { seam } from "./seam.js";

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
// The same for the wake word's service, which records with no page of its own: the
// box as it was when the phrase was heard, put back once the question has gone out.
let wakeDraft = null;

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
  },
});

/* A press while the wake word's service records ends that recording, which the
   lit buttons show as this page's: opening a second one only made it longer
   (2026-12-02). */
function press() {
  if (wakeDraft !== null && !microphone.recording) link.send({ type: "voice.wake.stop" });
  else microphone.toggle();
}

el.composeMic.onclick = press;
el.headMic.onclick = press;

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
  press();
});

function voiceToggle() {
  /* The global hotkey, arriving from the compositor by way of the gateway
     rather than as a key this page could see. Only a visible page answers:
     every attached body is asked, and a cockpit left open in a background
     tab must not start recording the room alongside the window in front. */
  if (document.visibilityState === "visible") press();
}

function voicePartial(value) {
  // The growing hypothesis, into the box the final text lands in — and onto
  // the said line under the face, in the same "Heard: …" words the accurate
  // one uses. One line that refreshes: the partial is what the box has so
  // far, the final overwrites it in place, and the owner reads the same spot
  // throughout rather than watching two of them disagree.
  const prefix = voicePrefix ?? wakeDraft;
  if (typeof value.text === "string" && prefix !== null) {
    el.composeInput.value = prefix && value.text ? `${prefix} ${value.text}` : (value.text || prefix);
    fitInput();
    // Past its few lines the box scrolls: the newest words are the ones to see.
    el.composeInput.scrollTop = el.composeInput.scrollHeight;
    if (value.text) showSaid(`Heard: ${value.text}`);
  }
}

function voiceTranscript(value) {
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

function voiceSpeaking(value) {
  /* The box is talking. `listen` is the gateway's open-mic setting: with it
     on the microphone opens by itself so talking over the reply is enough to
     cut it, and the first chunk of that recording is what stops the reply.
     Only a visible page, for the same reason the relayed hotkey checks. */
  showSaid(value.on ? "Speaking…" : "");
  // The music never plays under the box's voice (window/music.py's `hold`).
  window.webkit?.messageHandlers?.pronis?.postMessage({ music: { hold: !!value.on } });
  setSpeaking(value.on);
  if (value.on && value.listen && !microphone.recording
      && document.visibilityState === "visible") {
    microphone.toggle();
  }
}

// -- "hey jarvis" -----------------------------------------------------------

/* The wake word is voice's `pronis-wake.service`, not this page (the composition's D.145): it
   listens whether or not a page is open, on a microphone that is never a Bluetooth
   headset. Its recording has no page, so the gateway tells every page while one
   runs, and both microphone buttons light as if this page were recording; this
   page's own recording already lights them itself. */
function voiceListening(value) {
  if (microphone.recording) return;
  el.composeMic.classList.toggle("recording", !!value.active);
  el.headMic.classList.toggle("recording", !!value.active);
  if (value.active) wakeDraft ??= el.composeInput.value;
  else if (wakeDraft !== null) {
    el.composeInput.value = wakeDraft;
    fitInput();
    wakeDraft = null;
  }
  showSaid(value.active ? "Listening…" : "");
}

seam.socket.on("voice.toggle", () => voiceToggle());
seam.socket.on("voice.partial", voicePartial);
seam.socket.on("voice.transcript", voiceTranscript);
seam.socket.on("voice.speaking", voiceSpeaking);
seam.socket.on("sense.listening", voiceListening);

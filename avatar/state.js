// avatar/state.js — maps AG-UI events to the shared body contract
// (setAvatarState/fireCue/setViseme/setGaze) so both the Rive body and this
// one react the same way. Pure event -> global-call mapping: no DOM, no
// transport, so it works the same whether fed by a live socket or a fixture
// in a test.
//
// Mapping (BODY-PLAN.md): RUN_STARTED/inference -> thinking, TOOL_CALL_* with
// no speech -> working, speech start/stop -> speaking (+ visemes when the
// voice lane sends them), a listening flag from the voice/senses lane ->
// listening, run outcome -> cue, else idle.

const call = (fn, ...args) => {
  if (typeof window !== "undefined" && typeof window[fn] === "function") window[fn](...args);
};

export function createAvatarBridge() {
  let speaking = false;
  let listening = false;
  let toolsOpen = 0;

  function mode(name) { call("setAvatarState", name); }

  // Priority: speaking > listening > working (an open tool call) > idle.
  // Thinking is a transient push on RUN_STARTED/STEP_STARTED, not tracked
  // as a resting state, so it is not re-derived here.
  function resolve() {
    if (speaking) return mode("speaking");
    if (listening) return mode("listening");
    if (toolsOpen > 0) return mode("working");
    mode("idle");
  }

  function custom(ev) {
    const name = ev.name, value = ev.value || {};
    if (name === "sense.listening") {
      listening = !!value.active;
      resolve();
    } else if (name === "voice.gaze") {
      call("setGaze", value.x ?? 0, value.y ?? 0);
    } else if (name === "approval.requested") {
      call("fireCue", "uncertainty");
    }
  }

  function feed(ev) {
    if (!ev || typeof ev !== "object") return;
    switch (ev.type) {
      case "RUN_STARTED":
      case "STEP_STARTED":
        mode("thinking");
        break;
      case "TOOL_CALL_START":
        toolsOpen++;
        resolve();
        break;
      case "TOOL_CALL_RESULT":
        toolsOpen = Math.max(0, toolsOpen - 1);
        resolve();
        break;
      case "TEXT_MESSAGE_START":
        speaking = true;
        resolve();
        break;
      case "TEXT_MESSAGE_CONTENT":
        if (typeof ev.viseme === "number") call("setViseme", ev.viseme);
        break;
      case "TEXT_MESSAGE_END":
        speaking = false;
        resolve();
        break;
      case "RUN_FINISHED":
        call("fireCue", ev.result && ev.result.status === "error" ? "warning" : "success");
        resolve();
        break;
      case "RUN_ERROR":
        call("fireCue", "warning");
        resolve();
        break;
      case "CUSTOM":
        custom(ev);
        break;
      case "STATE_SNAPSHOT":
        if (ev.snapshot && ev.snapshot.avatar && ev.snapshot.avatar.mode) mode(ev.snapshot.avatar.mode);
        break;
      case "STATE_DELTA":
        for (const op of ev.delta || []) {
          if (op.path === "/avatar/mode" && op.value) mode(op.value);
        }
        break;
      default:
        break;
    }
  }

  return { feed };
}

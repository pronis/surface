// avatar/state.js — maps AG-UI events to the shared body contract
// (setAvatarState/fireCue/setViseme/setGaze) so both the Rive body and this
// one react the same way. Pure event -> global-call mapping: no DOM, no
// transport, so it works the same whether fed by a live socket or a fixture
// in a test.
//
// `createAvatarBridge` is the pure mapping; `attachAvatarBridge` is the one
// page-level entry point on top of it, shared by every body page (the blob
// face, the Rive body, the cockpit's embed) so one module drives them all.
//
// Mapping (BODY-PLAN.md): RUN_STARTED/inference -> thinking, TOOL_CALL_* with
// no speech -> working, the voice lane's own start/stop -> speaking (+ visemes
// when it sends them), a listening flag from the voice/senses lane ->
// listening, run outcome -> cue, a CUSTOM notification -> an on-screen toast
// plus an acknowledging cue, else idle. Longer-lived modes the server owns —
// `research` while a run is going — arrive as STATE_SNAPSHOT/STATE_DELTA on
// /avatar/mode, so the orb and the cockpit's badge read one source.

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
    } else if (name === "voice.speaking") {
      // The box's own voice, which is the only thing "speaking" ever meant —
      // and now the only thing that sets it. TEXT_MESSAGE_* used to as well,
      // which lit the orb amber the moment a reply began streaming (and on the
      // echo of the owner's own typed message, which carries role "user"),
      // minutes before a word was spoken: the whole reply is synthesized only
      // once it is written. A box that does not speak at all reads "thinking"
      // while it writes, which is what it is doing.
      speaking = !!value.on;
      resolve();
    } else if (name === "voice.gaze") {
      call("setGaze", value.x ?? 0, value.y ?? 0);
    } else if (name === "approval.requested") {
      if (ev.replay) return;
      call("fireCue", "uncertainty");
      // A question is the one thing that cannot wait to be noticed: the card in
      // the dock holds it until it is answered, and this is what makes the
      // owner look at the dock in the first place.
      // As `/v1/approvals/pending` serializes a row: the tool is in `payload`.
      const payload = value.payload || {};
      const what = payload.tool || value.tool || payload.action || value.action
        || value.description || "a tool call";
      const who = payload.agent || value.agent || value.agent_name || "";
      call("showToast", "HAI OS", `Approve ${what}?`,
           who ? `${who} is waiting on you` : "waiting on you", 2);
    } else if (name === "notification") {
      if (ev.replay) return;
      call("showToast", value.app || "", value.summary || "", value.body || "", value.urgency);
      call("fireCue", value.urgency === 2 ? "warning" : "uncertainty");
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
      case "TEXT_MESSAGE_CONTENT":
        if (typeof ev.viseme === "number") call("setViseme", ev.viseme);
        break;
      /* A cue and a toast are things the face does once, as they happen. The
         gateway hands a connecting body the activity feed it missed so the
         cockpit can draw its rows again; those events carry `replay`, and
         re-firing on them would toast every past notification at whoever just
         grew the avatar into the cockpit. The counters below still fold them
         in, so an open tool call is still an open tool call after the swap. */
      case "RUN_FINISHED":
        if (!ev.replay) call("fireCue", ev.result && ev.result.status === "error" ? "warning" : "success");
        resolve();
        break;
      case "RUN_ERROR":
        if (!ev.replay) call("fireCue", "warning");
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

// Page-level entry point: installs window.feedAvatarEvent so any event source
// — the cockpit socket, the native window, a headless check — reaches whichever
// body the page loaded, and plays a scripted sequence when the URL carries one
// (?events=<json array>&step=<ms>), which is how the checks drive the mapping
// end to end without a gateway.
export function attachAvatarBridge() {
  const bridge = createAvatarBridge();
  if (typeof window === "undefined") return bridge;
  window.feedAvatarEvent = (ev) => bridge.feed(ev);
  const q = new URLSearchParams(location.search);
  const raw = q.get("events");
  if (raw) playScript(bridge, JSON.parse(raw), Number(q.get("step")) || 150);
  return bridge;
}

// The body installs its globals only once its runtime has loaded (the Rive
// wasm, or body.js's first tick), so wait for it before feeding anything —
// otherwise the opening events land on a window with no setAvatarState yet.
function playScript(bridge, events, stepMs) {
  const ready = () => window.__avatar && (window.__avatar.ready || window.__avatar.fallback);
  const wait = () => {
    if (!ready()) return void setTimeout(wait, 25);
    // Through `window.feedAvatarEvent` as it stands when the event fires, not
    // through this bridge: `link.js` chains the dock's own handler onto it
    // after this runs, and a scripted check has to drive both.
    events.forEach((ev, i) => setTimeout(
      () => (window.feedAvatarEvent || bridge.feed)(ev), i * stepMs));
  };
  wait();
}

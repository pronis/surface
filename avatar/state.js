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
  // The server's own `/avatar/mode`, once it has sent one: it sees everything
  // this page cannot — a research run, a coding agent in a terminal, another
  // agent's turn still open — and it is what the cockpit's badge reads. So it
  // is the resting mode here too, and the counters below only stand in for it
  // where there is no server (a scripted check, a fixture).
  let served = null;

  function mode(name) { call("setAvatarState", name); }

  // Priority: speaking > listening > the server's mode > an open tool call >
  // idle. Thinking is a transient push on RUN_STARTED/STEP_STARTED, not
  // tracked as a resting state, so it is not re-derived here.
  //
  // Deriving "working" from the local counter ahead of the server is what left
  // the cockpit permanently at work: a client that connects mid-session is
  // handed a bounded replay of the activity feed, so a TOOL_CALL_START whose
  // result fell off the far end of that ring incremented a counter nothing
  // would ever decrement again.
  function resolve() {
    if (speaking) return mode("speaking");
    if (listening) return mode("listening");
    if (served !== null) return mode(served);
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
      // A question is the one thing that cannot wait to be noticed. No toast
      // announcing it: the window draws the question itself, in the same
      // stack, with its answer on it and no timer taking it away.
      call("fireCue", "uncertainty");
    } else if (name === "notification") {
      // Quiet (a group, mail, do not disturb): its Activity row is all it gets.
      if (ev.replay || value.quiet) return;
      call("showToast", value.app || "", value.summary || "", value.body || "", value.urgency,
           value.terminal || "", noticeOpen(ev));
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
        // The snapshot is the whole picture as the server has it, and it comes
        // before the replayed feed: the counters start again from it, or an
        // unbalanced replayed tool call outlives the run it belonged to.
        if (ev.snapshot && ev.snapshot.avatar && ev.snapshot.avatar.mode) {
          toolsOpen = 0;
          served = ev.snapshot.avatar.mode;
          resolve();
        }
        break;
      case "STATE_DELTA":
        for (const op of ev.delta || []) {
          if (op.path === "/avatar/mode" && op.value) {
            served = op.value;
            resolve();
          }
        }
        break;
      default:
        break;
    }
  }

  return { feed };
}

/** What a click on a notice hands back (link.js's clickNotice), for its toast and
    the line under the orb alike: which notice was seen, and the daemon's id when
    its app takes a click; a Messages notice's Cinny route, which the window opens
    the cockpit on; the sender's process chain, whose nearest window it focuses. */
export function noticeOpen(ev) {
  const value = ev.value || {};
  return { key: ev.timestamp, id: value.action ? value.id : undefined,
           cinny: value.cinny || undefined, pids: value.pids || undefined,
           url: value.url || undefined, talk: value.open?.talk || undefined };
}

/* Every reconnect, and every gateway restart since it keeps its feed
   (state.save_feed), hands a page the whole feed again: a row or a notice the
   page already drew would be drawn twice. seq rises per thread, so a replayed
   event at or under the highest one handled is one this page has. The
   snapshots are stamped at connect, after the feed they precede, so they
   never count. shortcut: a private reply stamped after a broadcast it overtook
   hides that broadcast's replay; track every (thread, seq) if one goes missing. */
export function createReplayGuard() {
  const drawn = {};
  return (ev) => {
    if (ev.seq == null || ev.type === "STATE_SNAPSHOT" || ev.type === "MESSAGES_SNAPSHOT") return false;
    const seen = drawn[ev.threadId] || 0;
    if (ev.replay && ev.seq <= seen) return true;
    drawn[ev.threadId] = Math.max(seen, ev.seq);
    return false;
  };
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

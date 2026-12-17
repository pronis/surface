// The mapping in state.js, checked without a browser: it touches the DOM
// through `window.setAvatarState` and nothing else, so a fake window is the
// whole harness. Run by check.sh before it starts a browser.
import assert from "node:assert/strict";

const seen = [];
globalThis.window = { setAvatarState: (m) => seen.push(m) };
const { createAvatarBridge, modelConsent } = await import("./state.js");

// The cockpit and orb must agree, even with a pre-inventory engine.
{
  const tool = "send_to_model";
  const args = { model: "shared/ola/model-a", warning: "hidden", review: {
    total: 4, tools: 1, messages: [
      { position: 2, role: "user", chars: 30, images: 1, matches: { email: 2, hidden: 1 } },
      { position: 3, role: "assistant", chars: 8, calls: 1, partial: true },
      { position: 4, role: "tool", source: "vault_read", chars: 13 },
    ],
  } };
  const taint = "user_private, pii, secret, hidden";
  const card = modelConsent({ payload: { tool, taint, arguments: JSON.stringify(args), preview: "hidden" } });
  assert.match(card.what, /private data/i);
  assert.equal(card.approve, "Send private data");
  assert.match(card.message, /^Scroll to review[^\n]*\nOutside your devices/);
  for (const phrase of ["outside your devices", args.model, "this model", "rest of this turn",
    "private material", "personal information", "possible secret", "other", "3 of 4",
    "#2 user", "30 chars", "1 image", "email ×2", "#3 assistant", "1 tool call", "partial",
    "#4 tool", "vault_read", "13 chars", "1 tool definition"]) {
    assert.ok(card.message.toLowerCase().includes(phrase), phrase);
  }
  assert.doesNotMatch(JSON.stringify(card), /hidden/);
  const legacy = { tool, taint: "pii", arguments: "{'model': 'shared/ola/model-a'}" };
  assert.match(modelConsent(legacy).message, /shared\/ola\/model-a/);
  assert.match(modelConsent(legacy).message, /unavailable/);
  assert.doesNotMatch(modelConsent(legacy).message, /Scroll to review/);
  assert.match(modelConsent({ tool, arguments: { model: "shared/ola/task-model" } }).message, /task-model/);
  assert.doesNotMatch(modelConsent({ tool, arguments: { model: "hf_hidden" } }).message, /hidden/);
  const destination = model => modelConsent({ ...legacy, arguments: `{'model': '${model}'}` }).message;
  const shared = "shared/example/Qwen4-35B-A3B-Uncensored";
  assert.ok(destination(shared).includes(shared));
  for (const id of ["bearer:syntheticsecret", "secret:syntheticsecret", "apiKey:syntheticsecret",
                    "shared/000-00-0000", "202.555.0100", "0000-0000-0000-0000", "0000000000000000"]) {
    assert.ok(!destination(id).includes(id));
  }
  const description = `Allow execution of tool '${tool}' with args ${legacy.arguments}? [taint: pii]`;
  assert.deepEqual(modelConsent({ description }), modelConsent(legacy));
  assert.equal(modelConsent({ tool: "shell_exec", taint, description }), null);
  assert.doesNotMatch(JSON.stringify(modelConsent({ tool, arguments: { model: "https://hidden" },
    taint: ["__proto__", "hidden"] })), /hidden|__proto__/);
}

const delta = (mode) => ({ type: "STATE_DELTA", delta: [{ path: "/avatar/mode", value: mode }] });
const last = () => seen[seen.length - 1];

// The server's mode is the resting mode, not the local tool counter: the orb
// showed "working" through a whole session in the cockpit because a replayed
// TOOL_CALL_START whose result had fallen off the feed's ring left the counter
// at one with nothing to decrement it.
{
  const b = createAvatarBridge();
  seen.length = 0;
  b.feed({ type: "STATE_SNAPSHOT", snapshot: { avatar: { mode: "idle" } } });
  b.feed({ type: "TOOL_CALL_START", replay: true });      // its result is gone
  b.feed({ type: "RUN_FINISHED", replay: true });
  assert.equal(last(), "idle", "a replayed half tool call must not pin the orb to work");
}

// And the other way: a mode the page cannot derive for itself — a coding agent
// in a terminal, a research run — survives a tool call opening and closing on
// top of it. The server counts those calls too and says so itself (it sends
// "working" while one is open), so the page never has to guess over it.
{
  const b = createAvatarBridge();
  seen.length = 0;
  b.feed(delta("research"));
  b.feed({ type: "TOOL_CALL_START" });
  b.feed({ type: "TOOL_CALL_RESULT" });
  b.feed({ type: "RUN_FINISHED" });
  assert.equal(last(), "research", "back to what the server says, never to idle");
}

// The voice lane still outranks it, and gives the mode back on its way out.
{
  const b = createAvatarBridge();
  seen.length = 0;
  b.feed(delta("working"));
  b.feed({ type: "CUSTOM", name: "voice.speaking", value: { on: true } });
  assert.equal(last(), "speaking");
  b.feed({ type: "CUSTOM", name: "voice.speaking", value: { on: false } });
  assert.equal(last(), "working");
}

// The wake word's service recording (sense.listening) shows over the server's mode,
// and gives it back when the recording ends.
{
  const b = createAvatarBridge();
  seen.length = 0;
  b.feed(delta("idle"));
  b.feed({ type: "CUSTOM", name: "sense.listening", value: { active: true } });
  assert.equal(last(), "listening");
  b.feed({ type: "CUSTOM", name: "sense.listening", value: { active: false } });
  assert.equal(last(), "idle");
}

// With no server on the other end — a scripted check, a fixture — the local
// counters are still the whole state machine.
{
  const b = createAvatarBridge();
  seen.length = 0;
  b.feed({ type: "TOOL_CALL_START" });
  assert.equal(last(), "working");
  b.feed({ type: "TOOL_CALL_RESULT" });
  assert.equal(last(), "idle");
}

console.log("state.js: ok");

// A quiet notice (a group chat, mail, do not disturb) is its Activity row alone:
// no toast and no cue. The same notice without `quiet` gets both.
{
  const calls = [];
  globalThis.window = { showToast: (...a) => calls.push(["toast", a[1]]),
                        fireCue: (c) => calls.push(["cue", c]) };
  const b = createAvatarBridge();
  const notice = (value) => ({ type: "CUSTOM", name: "notification",
    value: { app: "Messages", summary: "Team", body: "hi", urgency: 1, ...value } });
  b.feed(notice({}));
  assert.deepEqual(calls.map((c) => c[0]), ["toast", "cue"], "a loud notice toasts and cues");
  calls.length = 0;
  b.feed(notice({ quiet: true }));
  assert.deepEqual(calls, [], "a quiet notice must not toast or cue");
}

// What a click on a notice hands back is built once, for the toast and the orange
// line under the orb alike: the line built its own and left out the Cinny route,
// so a Messages notice clicked there in mini mode opened nothing of Messages.
{
  const { noticeOpen } = await import("./state.js");
  const ev = { type: "CUSTOM", name: "notification", timestamp: 7,
    value: { app: "Messages", cinny: "/direct/!r/$e", action: true, id: 4, pids: [9] } };
  assert.deepEqual(noticeOpen(ev), { key: 7, id: 4, cinny: "/direct/!r/$e", pids: [9],
                                     url: undefined, talk: undefined });
  // A calendar reminder's meeting or map (reminders.py) rides along for the click.
  assert.equal(noticeOpen({ timestamp: 1, value: { url: "https://meet.google.com/x" } }).url,
    "https://meet.google.com/x");
  // An answer's notice (gateway _announce_reply) leads to the talk it was written into.
  assert.equal(noticeOpen({ timestamp: 1, value: { open: { surface: "talk", talk: "aaaaaaaaaaaa" } } }).talk,
    "aaaaaaaaaaaa");
  assert.equal(noticeOpen({ timestamp: 1, value: { id: 4 } }).id, undefined,
    "no default action, no id: a click must not invoke one");
}

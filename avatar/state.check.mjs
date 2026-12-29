// The mapping in state.js, checked without a browser: it touches the DOM
// through `window.setAvatarState` and nothing else, so a fake window is the
// whole harness. Run by check.sh before it starts a browser.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const seen = [];
globalThis.window = { setAvatarState: (m) => seen.push(m) };
const { createAvatarBridge, modelConsent } = await import("./state.js");

// The cockpit and orb must agree, even with a pre-inventory engine.
{
  const tool = "send_to_model";
  const args = { model: "shared/ola/model-a", scope: "turn", has_images: false, warning: "hidden", review: {
    total: 4, tools: 1, messages: [
      { position: 2, role: "user", chars: 30, matches: { email: 2, hidden: 1 } },
      { position: 3, role: "assistant", chars: 8, calls: 1, partial: true },
      { position: 4, role: "tool", source: "vault_read", chars: 13 },
    ],
  } };
  const taint = "user_private, pii, secret, hidden";
  const card = modelConsent({ payload: { tool, taint, arguments: JSON.stringify(args), preview: "hidden" } });
  assert.match(card.what, /private data/i);
  assert.equal(card.approve, "Send private data");
  assert.deepEqual(card.message.split("\n").slice(0, 3), [
    `Outside your devices → ${args.model}`,
    "3 messages shown of 4",
    "Same model and privacy flags for the rest of this turn.",
  ]);
  for (const phrase of ["outside your devices", args.model, "same model", "rest of this turn",
    "private material", "personal information", "possible secret", "other", "3 of 4",
    "#2 user", "30 chars", "email ×2", "#3 assistant", "1 tool call", "partial",
    "#4 tool", "vault_read", "13 chars", "1 tool definition"]) {
    assert.ok(card.message.toLowerCase().includes(phrase), phrase);
  }
  assert.doesNotMatch(JSON.stringify(card), /hidden/);
  const pictured = modelConsent({ tool, arguments: {
    ...args, scope: "request", has_images: true,
  } }).message;
  assert.match(pictured, /^Outside your devices → recipient not pinned/);
  assert.match(pictured, /this request only.*images.*different model/i);
  assert.ok(!pictured.includes(args.model));
  assert.doesNotMatch(pictured, /rest of this turn/);
  const legacyPicture = modelConsent({ tool, arguments: {
    ...args, has_images: undefined, review: { total: 1, messages: [
      { position: 1, role: "user", chars: 30, images: 1 },
    ] },
  } }).message;
  assert.match(legacyPicture, /recipient not pinned/);
  assert.match(legacyPicture, /duration unavailable/i);
  assert.match(legacyPicture, /1 image/);
  assert.ok(!legacyPicture.includes(args.model));
  assert.doesNotMatch(legacyPicture, /rest of this turn|this request only/i);
  const legacyPartial = modelConsent({ tool, arguments: { ...args, has_images: undefined } }).message;
  assert.doesNotMatch(legacyPartial, /rest of this turn/);
  const scoped = modelConsent({ tool, arguments: { ...args, scope: "turn", review: {
    total: 3, tools: 1, messages: [
      { position: 1, role: "tool", source: "setup_log", chars: 90, matches: { secret: 2 } },
      { position: 2, role: "tool", source: "system_status", chars: 10, matches: { email: 1 } },
      { position: 3, role: "tool", source: "arbitrary_source", chars: 13 },
    ],
  } } });
  assert.equal(scoped.message.split("\n")[1], "3 messages · setup_log · possible secret ×2");
  for (const phrase of ["setup_log", "system_status", "possible secret ×2", "possible email ×1",
    "outside your devices", "rest of this turn", "privacy flags", "ask again",
    "private data may go undetected"]) {
    assert.ok(scoped.message.toLowerCase().includes(phrase), phrase);
  }
  assert.doesNotMatch(scoped.message, /arbitrary_source|hidden/);
  const summary = messages => modelConsent({ tool, taint, arguments: {
    ...args, review: { total: messages.length, messages },
  } }).message.split("\n")[1];
  assert.equal(summary([{ position: 1, role: "tool", source: "unreviewed", chars: 2,
    matches: { secret: "not a count", __arbitrary: 3 }, text: "not shown" }]), "1 message");
  const long = summary([{ position: 1, role: "tool", source: "calendar_get_events_today", chars: 2,
    matches: { pii: Number.MAX_SAFE_INTEGER } }]);
  assert.ok(long.startsWith("1 message · calendar_get_events_today") && long.length <= 64);
  assert.match(summary([{ position: 1, role: "tool", source: "setup_log", chars: 2 },
    { position: 2, role: "user", chars: 3, matches: { secret: 1 } }]), /^(?!.*setup_log.*secret)/);
  for (const model of ["any-shared", "shared", "any", "shared/any", null]) {
    const dynamic = modelConsent({ tool, arguments: { ...args, scope: "request", model } });
    assert.match(dynamic.message, /this request only/i);
    assert.match(dynamic.message, /not pinned|may change/i);
    assert.doesNotMatch(dynamic.message, /rest of this turn/);
  }
  assert.doesNotMatch(modelConsent({ tool, arguments: { ...args, scope: "turn", model: "any" } })
    .message, /rest of this turn/);
  for (const model of ["shared/box/model:latest", "shared/box/qwen2.5:7b-instruct-q4_K_M"]) {
    const tagged = modelConsent({ tool, arguments: { ...args, model } });
    assert.ok(tagged.message.includes(model));
    assert.match(tagged.message, /rest of this turn/);
    const image = modelConsent({ tool, arguments: { ...args, model, has_images: true, scope: "request" } });
    assert.match(image.message, /This request only/);
    assert.doesNotMatch(image.message, /rest of this turn/);
  }
  // The Engine's test_model_egress.py names the same ones: a card per answer, not per call.
  for (const model of ["deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4-pro",
    "deepseek/deepseek-v4-pro-0813", "qwen/qwen3.8-27b", "z-ai/glm-5.3-flash",
    "google/gemma-4-31b-it", "google/gemma-4-31b-it:free", "shared/ada/org/model-a",
    "shared/ada/box/tiiny/Qwen/Qwen3.6-35B-A3B", "shared/ada/Qwen3.5-0.8B-Q4_K_M.gguf",
    "shared/ada/model-a.Q4_K_M", "shared/ada/model-a.i1-Q4_K_M.GGUF", "shared/ada/model-a.IQ4_XS",
    "shared/ada/qwen2.5vl:7b", "shared/ada/bitnet-1.58bit", "shared/ada/model-a.F16",
    "shared/4070-box/model-a", "shared/a--b/a/b/c/d"]) {
    const named = modelConsent({ tool, arguments: { ...args, model } }).message;
    assert.ok(named.startsWith(`Outside your devices → ${model}\n`), model);
    assert.match(named, /rest of this turn/);
  }
  for (const suffix of ["model:", ":latest", "model:a:b", "any:latest", "model:private.host",
    "model:token-hidden", `model:AKIA${"0".repeat(16)}`, `model:ASIA${"0".repeat(16)}_test`,
    `model:${"a".repeat(59)}`, "model:1\n"]) {
    const model = `shared/box/${suffix}`;
    const hidden = modelConsent({ tool, arguments: { ...args, model } });
    assert.ok(!hidden.message.includes(model));
    assert.doesNotMatch(hidden.message, /rest of this turn/);
  }
  const legacy = { tool, taint: "pii", arguments: "{'model': 'shared/ola/model-a'}" };
  assert.match(modelConsent(legacy).message, /shared\/ola\/model-a/);
  assert.match(modelConsent(legacy).message, /unavailable/);
  assert.doesNotMatch(modelConsent(legacy).message, /rest of this turn/);
  assert.match(modelConsent(legacy).message.split("\n")[1], /Message details unavailable/);
  assert.doesNotMatch(modelConsent(legacy).message, /Scroll/);
  assert.match(modelConsent({ tool, arguments: { model: "shared/ola/task-model" } }).message, /task-model/);
  assert.doesNotMatch(modelConsent({ tool, arguments: { model: "hf_hidden" } }).message, /hidden/);
  const destination = model => modelConsent({ ...legacy, arguments: `{'model': '${model}'}` }).message;
  const shared = "shared/demo-tiiny/Qwen4-35B-A3B-Uncensored";
  assert.ok(destination(shared).includes(shared));
  for (const id of ["private-workstation.local", "shared/private-workstation.local/model-a",
    "vendor/private-host.local", "shared/demo-host/private-host.local",
    "shared/demo-host/org/private-host.local", "shared/demo-host//model-a",
    "/home/hidden/model-a.gguf", "vendor/nested/model-a", "Vendor/model-a",
    "openrouter/auto", "box/model-a", "shared/model-a", "vendor/any",
    "shared/demo-host/openrouter/auto", "shared/demo-host/auto",
    "shared/demo-host/a/b/c/d/e", "vendor/model-a.gguf", `${"v".repeat(33)}/model-a`,
    "shared/-box/model-a", "vendor/host.Quebec",
    "shared/demo-host/org/any", `vendor/sk-${"X".repeat(24)}`, `vendor/${"x".repeat(65)}`,
    `shared/demo-host/AKIA${"0".repeat(16)}`, `shared/demo-host/xoxb-${"0".repeat(16)}`]) {
    const unsafe = modelConsent({ tool, arguments: { ...args, model: id } });
    assert.ok(!unsafe.message.includes(id), "an unsupported destination must stay hidden");
    assert.doesNotMatch(unsafe.message, /rest of this turn/);
  }
  for (const id of ["bearer:syntheticsecret", "secret:syntheticsecret", "apiKey:syntheticsecret",
                    "C:/Users/hidden", "home/hidden/config", "shared/192.0.2.1/model",
                    "shared/000-00-0000", "202.555.0100", "0000-0000-0000-0000", "0000000000000000"]) {
    assert.ok(!destination(id).includes(id));
  }
  const description = `Allow execution of tool '${tool}' with args ${legacy.arguments}? [taint: pii]`;
  assert.deepEqual(modelConsent({ description }), modelConsent(legacy));
  assert.equal(modelConsent({ tool: "shell_exec", taint, description }), null);
  assert.doesNotMatch(JSON.stringify(modelConsent({ tool, arguments: { model: "https://hidden" },
    taint: ["__proto__", "hidden"] })), /hidden|__proto__/);
}

// Inspect the cockpit's button copy here; the offline avatar harness has no
// cockpit DOM or generated name.js. Scope belongs to the vetted card text.
const approvals = readFileSync(new URL("../cockpit/approvals.js", import.meta.url), "utf8");
assert.match(approvals, /b\.title[^\n]+"Approve private data sharing"\s*:\s*"Do not send"/,
  "the tooltip must not promise a longer approval than the card describes");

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

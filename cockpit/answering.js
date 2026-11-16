/* Which model answers: the header's model picker and the compose box's mode switch. */

import { feedModels, feedShared, mount as mountModelSelect } from "./model-select.js";
import { el, model } from "./model.js";
import { setThinking } from "./research.js";
import { link, sendQuiet } from "./wire.js";
import { setWake } from "./microphone.js";

// -- which model answers ----------------------------------------------------

/* Two groups, because they are two different acts: picking a local GGUF
   restarts the backend onto it (so the menu is disabled until the gateway
   answers with the model that is live), picking a cloud purpose escalates the
   next turn through hai-context instead. The gateway holds the choice — the
   page only shows it, so a second surface agrees with this one. */
function renderModels() {
  const menu = el.modelSelect;
  if (!menu) return;
  const value = model.models;
  // Every picker is the same module (model-select.js); the gateway sends each its list.
  feedModels(value ? value.choices : null);
  if (!value) return;
  menu.disabled = false;
  menu.title = value.error ? value.error : value.away
    ? `${value.away.split("/")[1]} is not answering; answering on the local model until it is back`
    : "Which model answers";
  renderChatMode(value.chat);
  renderThinking(value);
  renderVoice(value.voice);
  renderFresh(value.talk);
}

/* The compose box's switch: how the header's model runs the chat. The gateway holds the
   mode and the modes the pick allows; a model that can only complete has nothing to switch. */
const MODE_LABEL = { agent: "agent", completion: "one completion" };
function renderChatMode(chat) {
  const btn = el.composeMode;
  if (!btn || !chat) return;
  btn.textContent = MODE_LABEL[chat.mode] || chat.mode;
  btn.setAttribute("aria-pressed", String(chat.mode === "agent"));
  btn.dataset.mode = chat.mode;
  const only = chat.modes.length < 2;
  btn.disabled = only;
  btn.title = only
    ? "This model answers in one completion only for now"
    : "agent: tools and memory, approval cards apply. one completion: a single answer, no tools. Click to switch.";
}

if (el.composeMode) {
  el.composeMode.onclick = () => {
    if (!link.isOpen()) return;
    const other = el.composeMode.dataset.mode === "agent" ? "completion" : "agent";
    link.send({ type: "chat.mode", mode: other });
  };
}

/* The local model's thinking switch. The gateway holds it (thinking.json, which hai-context
   reads per request) and answers every press with the menu; only the loaded model is affected,
   so any other pick leaves the button greyed. */
const THINK_TITLE = "The local model thinks before it answers: slower, applies to the Talk panel and voice. Click to switch.";
function renderThinking(value) {
  const state = value.thinking || {};
  setThinking(state);
  const btn = el.composeThink;
  if (!btn) return;
  const picked = (value.choices && value.choices.header && value.choices.header.selected) || "";
  const local = picked === "" || picked === "local" || picked.startsWith("local:");
  btn.setAttribute("aria-pressed", String(state.chat === true));
  btn.disabled = !!state.error || !local;
  btn.title = state.error ? state.error
    : local ? THINK_TITLE : "Only the local model thinks; the picked model answers its own way.";
}

if (el.composeThink) {
  el.composeThink.onclick = () => {
    if (!link.isOpen()) return;
    const on = el.composeThink.getAttribute("aria-pressed") !== "true";
    link.send({ type: "thinking.set", lane: "chat", on });
  };
}

/* Whether replies are read aloud, typed or spoken turns alike. The gateway holds it beside
   the chat mode; a box set never to speak greys the button. */
function renderVoice(voice) {
  const btn = el.composeVoice;
  if (!btn || !voice) return;
  btn.setAttribute("aria-pressed", String(voice.on && voice.box));
  btn.disabled = !voice.box;
  btn.title = voice.box ? "Read replies aloud on this box, typed or spoken turns alike. Click to switch."
    : "This box is set never to speak (HAI_SURFACE_SPEAK=0)";
  if (el.composeWake) el.composeWake.value = String(voice.wake || 0);
  setWake(voice.wake || 0);
}

/* "new talk after": the gateway keeps the minutes and starts the new talk itself (chat.py
   fresh_once), so every page and the phone follow it. */
function renderFresh(talk) {
  if (el.composeFresh && talk) el.composeFresh.value = String(talk.fresh);
}

if (el.composeFresh) {
  el.composeFresh.onchange = () => {
    if (!link.isOpen()) return;
    link.send({ type: "fresh.set", minutes: Number(el.composeFresh.value) });
  };
}

/* "hey jarvis": the gateway keeps the seconds as the box's pick, the page does the listening. */
if (el.composeWake) {
  el.composeWake.onchange = () => {
    if (!link.isOpen()) return;
    link.send({ type: "wake.set", quiet_s: Number(el.composeWake.value) });
  };
}

if (el.composeVoice) {
  el.composeVoice.onclick = () => {
    if (!link.isOpen()) return;
    link.send({ type: "voice.set", on: el.composeVoice.getAttribute("aria-pressed") !== "true" });
  };
}

if (el.modelSelect) {
  mountModelSelect(el.modelSelect, "header", {
    shared: true,
    onopen: () => sendQuiet({ type: "models.shared" }),
    onpick: (id, menu) => {
      if (!link.isOpen()) return;
      // A switch like the compose box's: flips the transcriber, picks no model.
      if (id === "stt") {
        link.send({ type: "voice.stt", on: !(model.models && model.models.voice && model.models.voice.stt) });
        return;
      }
      // Loading a GGUF takes seconds; the menu says so rather than looking idle.
      menu.disabled = true;
      link.send({ type: "model.select", model: id });
    },
  });
}

export function modelsList(value) {
  // A refused pick answers on this same name with an error and no menu (private_async);
  // the menu that is drawn stays, and the gateway is asked what is actually live.
  if (value.error) {
    el.modelSelect.disabled = false;
    el.modelSelect.title = value.error;
    sendQuiet({ type: "models" });
  } else {
    model.models = value;
    renderModels();
    // A pick on a box or a friend's box is only in the list the menu fetches as it opens; asked
    // then, it rebuilt the open menu under the pointer and the pick slid to another row.
    const picked = (value.choices && value.choices.header && value.choices.header.selected) || "";
    if (!sharedAsked && /^(shared|box)\//.test(picked)) {
      sharedAsked = true;
      sendQuiet({ type: "models.shared" });
    }
  }
}
let sharedAsked = false;
// A reload while hai-context restarts got one failed answer and showed the pick as a lone
// fallback row until the menu was opened (2026-11-08); a box pick asks again until it lands.
const SHARED_RETRY_MS = 3000;
const SHARED_RETRIES = 10;
let sharedRetries = 0;

/** CUSTOM models.shared: the friends' models the menu can pick. Why one is missing is the
 *  Sharing panel's to say (sharing.js remoteStatus), never a greyed row here (D.90). */
export function sharedList(value) {
  feedShared(value.error ? [] : value.options);
  if (!value.error) {
    sharedRetries = 0;
  } else if (/^(shared|box)\//.test(el.modelSelect.value) && sharedRetries < SHARED_RETRIES) {
    sharedRetries += 1;
    setTimeout(() => sendQuiet({ type: "models.shared" }), SHARED_RETRY_MS);
  }
}

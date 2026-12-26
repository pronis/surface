/* Which model answers: the header's model picker and the compose box's mode switch. */

import { feedModels, feedShared, mount as mountModelSelect } from "./model-select.js";
import { el, model } from "./model.js";
import { setThinking } from "./research.js";
import { link, sendQuiet } from "./wire.js";
import { seam } from "./seam.js";

// -- which model answers ----------------------------------------------------

/* Two groups, because they are two different acts: picking a local GGUF
   restarts the backend onto it (so the menu is disabled until the gateway
   answers with the model that is live), picking a cloud purpose escalates the
   next turn through context instead. The gateway holds the choice — the
   page only shows it, so a second surface agrees with this one. */
function renderModels() {
  const menu = el.modelSelect;
  if (!menu) return;
  const value = model.models;
  // Every picker is the same module (model-select.js); the gateway sends each its list.
  feedModels(value ? value.choices : null, value ? value.ceiling : null);
  if (!value) return;
  menu.disabled = false;
  menu.title = value.error ? value.error : value.away
    ? `${value.away.split("/")[1]} is not answering; answering on the local model until it is back`
    : "Which model answers";
  renderChatMode(value.chat);
  renderThinking(value);
  renderVoice(value.voice);
  renderTools(value.tools, value.chat);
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

/* The local model's thinking switch. The gateway holds it (thinking.json, which context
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
    : "This box is set never to speak (PRONIS_SURFACE_SPEAK=0)";
  if (el.composeWake) {
    el.composeWake.value = String(voice.wake || 0);
    const phrase = voice.wake_phrase || "hey jarvis";
    for (const option of el.composeWake.options) {
      option.textContent = `${phrase}: ${option.value === "0" ? "off" : `${option.value} s`}`;
    }
    el.composeWake.title = `Say "${phrase}" to start the microphone; it sends after this many seconds of quiet`;
    el.composeWake.setAttribute("aria-label", `Say ${phrase} to start the microphone`);
    if (el.composeWakePhrase && el.composeWakePhrase.hidden) el.composeWakePhrase.value = phrase;
  }
}

/* Talk's tools menu: every tool the engine's agent offers, each a checkbox, filed in the groups
   the engine names ("Google/Calendar": Google, then Calendar inside it). A group's own box switches
   every tool under it, and reads half-ticked when only some are on. The gateway keeps the names
   switched off and sends them with every engine turn (x-pronis-tools-off), so the engine neither offers
   nor runs them; the list itself comes from the engine (/v1/info). */
let toolsKey = "";
function renderTools(tools, chat) {
  const btn = el.composeTools;
  const list = el.composeToolsList;
  if (!btn || !list || !tools) return;
  const off = new Set(tools.off || []);
  const all = tools.all;
  if (!all) {
    toolsKey = "";
    btn.textContent = "tools";
    btn.title = "The engine did not list its tools; it may be starting. "
      + (off.size ? `${off.size} switched off.` : "All on.");
    list.replaceChildren(Object.assign(document.createElement("p"), {
      className: "empty", textContent: "The engine did not answer with its tools." }));
    return;
  }
  const names = all.map((t) => t.name);
  const on = names.filter((n) => !off.has(n)).length;
  btn.textContent = on === names.length ? "tools" : `tools ${on}/${names.length}`;
  btn.setAttribute("aria-pressed", String(on > 0));
  btn.title = (chat && chat.mode !== "agent" ? "Tools are used in agent mode only. " : "")
    + `${on} of ${names.length} tools on. Click to choose which the agent may use.`;
  // Rebuilt only when the engine's list changed, so a box ticked under the pointer stays put.
  const key = all.map((t) => `${t.group}:${t.name}`).join();
  if (key !== toolsKey) {
    toolsKey = key;
    list.replaceChildren(...toolNodes(toolTree(all)));
  }
  for (const box of list.querySelectorAll("input[value]")) box.checked = !off.has(box.value);
  countGroups();
}

function toolTree(all) {
  const root = { kids: new Map(), tools: [] };
  for (const t of all) {
    let node = root;
    for (const part of String(t.group || "other").split("/").filter(Boolean)) {
      if (!node.kids.has(part)) node.kids.set(part, { kids: new Map(), tools: [] });
      node = node.kids.get(part);
    }
    node.tools.push(t);
  }
  return root;
}

function toolNodes(node) {
  const groups = [...node.kids].sort(([a], [b]) => a.localeCompare(b)).map(([name, kid]) => {
    const group = document.createElement("details");
    group.className = "tools-group";
    const summary = document.createElement("summary");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.className = "tools-group-box";
    const label = name.charAt(0).toUpperCase() + name.slice(1);
    box.setAttribute("aria-label", `every ${label} tool`);
    box.onchange = () => {
      for (const b of group.querySelectorAll("input[value]")) b.checked = box.checked;
      sendTools();
    };
    const count = document.createElement("span");
    count.className = "tools-group-count";
    summary.append(box, document.createTextNode(label), count);
    group.append(summary, ...toolNodes(kid));
    return group;
  });
  const rows = [...node.tools].sort((a, b) => a.name.localeCompare(b.name)).map((t) => {
    const row = document.createElement("label");
    row.className = "tools-menu-row";
    if (t.about) row.title = t.about;
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = t.name;
    box.onchange = sendTools;
    row.append(box, document.createTextNode(t.name));
    return row;
  });
  return [...groups, ...rows];
}

// Each group's box and count follow the tools under it: ticked when all are on, half when some.
function countGroups() {
  for (const group of el.composeToolsList.querySelectorAll(".tools-group")) {
    const boxes = [...group.querySelectorAll("input[value]")];
    const on = boxes.filter((b) => b.checked).length;
    const box = group.querySelector(":scope > summary > .tools-group-box");
    box.checked = on === boxes.length;
    box.indeterminate = on > 0 && on < boxes.length;
    group.querySelector(":scope > summary > .tools-group-count").textContent = `${on}/${boxes.length}`;
  }
}

function sendTools() {
  countGroups();
  if (!link.isOpen()) return;
  const off = [...el.composeToolsList.querySelectorAll("input[value]")].filter((b) => !b.checked).map((b) => b.value);
  link.send({ type: "tools.set", off });
}

if (el.composeToolsMenu) {
  for (const btn of el.composeToolsMenu.querySelectorAll("[data-all]")) {
    btn.onclick = () => {
      for (const box of el.composeToolsList.querySelectorAll("input[value]")) box.checked = btn.dataset.all === "on";
      sendTools();
    };
  }
}

// A top-layer popover sits where the UA puts it; this pins each menu under its button
// (the tools menu, Talk's new-talk menu).
for (const menu of document.querySelectorAll(".tools-menu[popover]")) {
  const button = document.querySelector(`[popovertarget="${menu.id}"]`);
  menu.addEventListener("toggle", (e) => {
    if (e.newState !== "open" || !button) return;
    const at = button.getBoundingClientRect();
    menu.style.top = `${Math.round(at.bottom + 4)}px`;
    menu.style.left = `${Math.round(Math.max(8, Math.min(at.left, innerWidth - menu.offsetWidth - 8)))}px`;
  });
}

/* "new talk after": the gateway keeps the minutes and starts the new talk itself (chat.py
   fresh_once), so every page and the phone follow it. */
function renderFresh(talk) {
  if (el.talkFresh && talk) el.talkFresh.value = String(talk.fresh);
}

if (el.talkFresh) {
  el.talkFresh.onchange = () => {
    if (!link.isOpen()) return;
    link.send({ type: "fresh.set", minutes: Number(el.talkFresh.value) });
  };
}

/* "hey jarvis": the gateway keeps the seconds as the box's pick; pronis-wake.service listens. */
if (el.composeWake) {
  el.composeWake.onchange = () => {
    if (!link.isOpen()) return;
    link.send({ type: "wake.set", quiet_s: Number(el.composeWake.value) });
  };
}

/* The pen: the select and pen give way to a field holding the phrase; Enter saves it as the box's
   pick (pronis-wake.service rebuilds its spotter on the change), Escape or leaving the field cancels. */
if (el.composeWakeEdit && el.composeWakePhrase) {
  const field = el.composeWakePhrase;
  const editing = (on) => {
    field.hidden = !on;
    el.composeWake.hidden = on;
    el.composeWakeEdit.hidden = on;
    if (on) { field.focus(); field.select(); } else el.composeWakeEdit.focus();
  };
  el.composeWakeEdit.onclick = () => { field.dataset.was = field.value; editing(true); };
  field.onkeydown = (event) => {
    if (event.key === "Escape") { event.stopPropagation(); field.value = field.dataset.was || ""; editing(false); }
    if (event.key !== "Enter") return;
    event.preventDefault();
    if (!field.checkValidity()) { field.reportValidity(); return; }
    if (link.isOpen()) link.send({ type: "wake.set", phrase: field.value });
    editing(false);
  };
  field.onblur = () => { if (!field.hidden) { field.value = field.dataset.was || ""; editing(false); } };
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
    limit: true,
    onopen: () => sendQuiet({ type: "models.shared" }),
    onlimit: (ceiling) => link.isOpen() && link.send({ type: "ceiling.set", ceiling }),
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
    if (Date.now() - sharedAsked > SHARED_REFRESH_MS && /^(shared|box)\//.test(picked)) {
      sharedAsked = Date.now();
      sendQuiet({ type: "models.shared" });
    }
  }
}
// What is loaded on the picked box changes under a pick (a job, a friend, the box's own app), so
// the answer is asked again, quietly, as often as this while the pick is on a box.
const SHARED_REFRESH_MS = 30000;
let sharedAsked = 0;
// A reload while context restarts got one failed answer and showed the pick as a lone
// fallback row until the menu was opened (2026-11-08); a box pick asks again until it lands.
const SHARED_RETRY_MS = 3000;
const SHARED_RETRIES = 10;
let sharedRetries = 0;

/** CUSTOM models.shared: the friends' models the menu can pick. Why one is missing is the
 *  Sharing panel's to say (sharing.js remoteStatus), never a greyed row here (D.90). */
export function sharedList(value) {
  feedShared(value.error ? [] : value.options, value.error ? {} : value.now);
  if (!value.error) {
    sharedRetries = 0;
  } else if (/^(shared|box)\//.test(el.modelSelect.value) && sharedRetries < SHARED_RETRIES) {
    sharedRetries += 1;
    setTimeout(() => sendQuiet({ type: "models.shared" }), SHARED_RETRY_MS);
  }
}

seam.socket.on("models.list", modelsList);

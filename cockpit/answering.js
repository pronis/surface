/* Which model answers: the header's model picker and the compose box's mode switch. */

import { feedModels, feedShared, mount as mountModelSelect } from "./model-select.js";
import { el, model } from "./model.js";
import { link, sendQuiet } from "./wire.js";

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
  menu.title = value.error ? value.error : "Which model answers";
  renderChatMode(value.chat);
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

if (el.modelSelect) {
  mountModelSelect(el.modelSelect, "header", {
    shared: true,
    onopen: () => sendQuiet({ type: "models.shared" }),
    onpick: (id, menu) => {
      if (!link.isOpen()) return;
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
  }
}

/** CUSTOM models.shared: the friends' models, or one disabled line saying why there are none. */
export function sharedList(value) {
  feedShared(value.error
    ? [{ id: "shared/none", label: "friends: unavailable", disabled: true, hint: value.error }]
    : value.options);
}

/* Sharing: lending the loaded model to friends on the tailnet. This module owns the DOM inside
   `[data-surface="sharing"]`; the file it edits is hai-context's switchboard
   (src/hai_surface/handlers/sharing.py), so the panel only asks and shows what the box answers.

     -> {"type":"sharing"}                                   re-asked every minute
     -> {"type":"sharing.set", on | policy | models | add_guest + daily_tokens | remove_guest}
     <- CUSTOM sharing.state {on, policy, models, guests:{login:{daily_tokens, today, last_30_days}},
                              usage_error, loaded, reach:{name, port}} or {error}

   Every write answers with the state read back from disk, so nothing paints ahead of the box.
   Every value is untrusted network input: textContent only, never innerHTML. */

import { $, model } from "./model.js";
import { renderSharingLine } from "./trust.js";
import { link, sendQuiet } from "./wire.js";

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

const POLICY_NOTE = {
  finish: "Finish: a friend's answer already under way is allowed to end before yours is served.",
  stop: "Stop: your own request cuts a friend's answer short, so you never wait.",
};

const tokens = (n) => Number(n || 0).toLocaleString();
const counts = (c) => `${tokens((c?.prompt_tokens || 0) + (c?.completion_tokens || 0))} tokens, `
  + `${tokens(c?.requests)} requests`;

function say(text) {
  $("sharing-note").textContent = text || "";
}

function set(message) {
  if (!link.isOpen()) return say("the gateway is not connected");
  say("saving…");
  link.send({ type: "sharing.set", ...message });
}

function renderGuests(state) {
  const box = $("sharing-guests");
  box.replaceChildren();
  const logins = Object.keys(state.guests || {});
  if (!logins.length) {
    box.append(node("p", "empty", "Nobody can use your model yet. Add a friend's Tailscale login below."));
    return;
  }
  for (const login of logins) {
    const guest = state.guests[login];
    const row = node("div", "sharing-guest");
    row.dataset.login = login;
    const who = node("div", "sharing-who");
    who.append(node("code", null, login), node("span", "trust-line", `cap ${tokens(guest.daily_tokens)} tokens a day`));
    const used = node("div", "trust-line sharing-used");
    used.append(
      node("span", null, `today ${counts(guest.today)}`),
      node("span", null, `30 days ${counts(guest.last_30_days)}`));
    const remove = node("button", "gate-remove", "remove");
    remove.onclick = () => set({ remove_guest: login });
    row.append(who, used, remove);
    box.append(row);
  }
}

/** CUSTOM sharing.state: the panel and the Trust line both repaint from it. */
export function sharingState(value) {
  if (!value || value.error) {
    say(value ? value.error : "no answer");
    return;
  }
  model.sharing = value;
  say(value.usage_error || "");
  $("sharing-on").checked = !!value.on;
  $("sharing-count").textContent = value.on ? "on" : "off";
  for (const s of $("sharing-policy").children) s.classList.toggle("lit", s.dataset.policy === value.policy);
  $("sharing-policy-note").textContent = POLICY_NOTE[value.policy] || "";
  const box = $("sharing-model");
  box.disabled = !value.loaded;
  box.checked = !!value.loaded && value.models.includes(value.loaded);
  $("sharing-loaded").textContent = value.loaded || "no model is loaded";
  $("sharing-other").textContent = value.models.filter((m) => m !== value.loaded).length
    ? `also on the list: ${value.models.filter((m) => m !== value.loaded).join(", ")}` : "";
  renderGuests(value);
  const reach = value.reach || {};
  $("sharing-reach").textContent = (reach.name
    ? `A friend reaches this box at https://${reach.name}:${reach.port}. `
    : `A friend reaches this box on port ${reach.port} of its tailnet name. `)
    + "You also have to share the machine with them in the Tailscale admin console; "
    + "this panel only decides who may use the model once they get there.";
  renderSharingLine();
}

export function initSharing() {
  $("sharing-on").onchange = (e) => set({ on: e.target.checked });
  for (const s of $("sharing-policy").children) s.onclick = () => set({ policy: s.dataset.policy });
  $("sharing-model").onchange = (e) => {
    const state = model.sharing;
    if (!state || !state.loaded) return;
    const rest = state.models.filter((m) => m !== state.loaded);
    set({ models: e.target.checked ? [...rest, state.loaded] : rest });
  };
  $("sharing-form").onsubmit = (e) => {
    e.preventDefault();
    const login = $("sharing-login").value.trim();
    const cap = Number($("sharing-cap").value);
    if (!login || !Number.isInteger(cap) || cap < 1) return say("a login and a daily cap of whole tokens");
    set({ add_guest: login, daily_tokens: cap });
    $("sharing-login").value = "";
  };
  setInterval(() => sendQuiet({ type: "sharing" }), 60000);
}

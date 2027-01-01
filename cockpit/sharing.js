/* Sharing: lending the loaded model to friends on the tailnet. This module owns the DOM inside
   `[data-surface="sharing"]`; the file it edits is context's switchboard
   (src/surface/handlers/sharing.py), so the panel only asks and shows what the box answers.

     -> {"type":"sharing"}                                   re-asked every minute
     -> {"type":"sharing.set", on | policy | models | boxes | add_guest + daily_tokens (null: no cap) | guest + pick_models | guest + videos | remove_guest
                               | priority | background_yield | background_wait | private_talks | owner_first | owner_swap | max_tokens, max_body_bytes, requests_per_login, guest_turn_after, queue_wait_s
                               | add_remote + url | remove_remote
                               | web: {on | domain, google_client_id, google_client_secret}}
     -> {"type":"sharing.device.revoke", id}                 Revoke on a linked app device (two presses)
     -> {"type":"models.shared"}                             the "check" button, as the menu does
     <- CUSTOM sharing.state {on, policy, priority, background_yield, background_wait, private_talks, owner_first, owner_swap, models, boxes, own_boxes, guests:{login:{daily_tokens, today, last_30_days,
                              tailnet: "admitted"|"blocked"|"unseen" (absent when unreadable)}},
                              max_tokens, max_body_bytes, requests_per_login,
                              guest_turn_after, queue_wait_s, queue:{card, boxes:{name: {owner_requests, running, waiting}}, guest_sandbox_problem}|null,
                              queue_error, usage_error, tailnet_error,
                              devices:[{id, login, device, created, last_used}] (unix s), devices_available (false: older context),
                              devices_error, device_error + device_id (a refused revoke), remotes:{name:url}, remotes_error, loaded,
                              reach:{name, port}, web:{status: off|incomplete|pending|on|stopped|error, on, domain,
                              google_client_id, countries, secret_saved, missing, refused: null | {total, country, blocklist, rate} | {unavailable}, error?}, web_error? (a refused save), web_saved? (an accepted one: true when it saved the fields)} or {error}
     <- CUSTOM models.shared {options, status:{name: "" | reason}, load:{name: {models, waiting?, busy_until?}}, boxes:[{name, url, keyed}]}
                              or {error}

   Every write answers with the state read back from disk, so nothing paints ahead of the box.
   Every value is untrusted network input: textContent only, never innerHTML. */

import { $, model } from "./model.js";
import { renderSharingLine } from "./trust.js";
import { link, sendQuiet } from "./wire.js";
import { Panel } from "./panel.js";
import { sharedList } from "./answering.js";
import { renderSetup } from "./setup.js";

// app.js sends sharing on every socket open, so this Panel has nothing of its own to ask.
const sharing = new Panel("sharing", { refresh: () => {} });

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

const MB = 1024 * 1024;
// Each limit's input and how the panel shows the file's value; the first two are whole numbers.
const LIMIT_INPUTS = {
  max_tokens: ["sharing-max-tokens", (n) => n],
  max_body_bytes: ["sharing-max-mb", (n) => Math.round((n / MB) * 100) / 100],
  requests_per_login: ["sharing-at-once", (n) => n],
  guest_turn_after: ["sharing-turn-after", (n) => n],
  queue_wait_s: ["sharing-queue-min", (n) => Math.round((n / 60) * 100) / 100],
};

const PRIORITY_NOTE = {
  strict: "Strict: friends wait while you use the model.",
  turns: (n) => `Turns: a friend goes after ${n} of your requests.`,
};

const YIELD_NOTE = {
  everyone: "Everyone: your scheduled jobs wait while you or a friend is using the model.",
  owner: "Only you: your scheduled jobs wait for your own requests; a friend waits behind them.",
  nobody: "Nobody: your scheduled jobs are served like any request of yours.",
};

const WAIT_NOTE = {
  turns: "Take turns: a background job goes in the gaps between your requests, so a task of yours made of many requests and a job alternate.",
  absolute: "Wait until you are done: a background job waits until you have sent nothing for two minutes, so your whole task finishes first.",
};

const PRIVATE_NOTE = {
  yours: "Your boxes: once a talk has read your notes, calendar, mail, chats, contacts or Drive, it runs on this computer or another box of yours; a friend's model picked for it is set aside.",
  friends: "Friends too: such a talk may also run on friends' models, with no approval card, so a friend's box receives what it read when you pick its model. A cloud model is still set aside.",
};

const OWNER_FIRST_NOTE = {
  on: "On: a background job running on a model box is stopped and tries again a minute later, and your request goes next.",
  off: "Off: a background job running on a model box finishes first, and your request goes after it.",
};
const OWNER_SWAP_NOTE = {
  on: "On: when a job holds a model box on another model, your request loads yours (a minute or two), and the job's model comes back once you have been quiet a while.",
  off: "Off: when a job holds a model box on another model, your request is refused until the job ends.",
};

const TAILNET_LINE = {
  admitted: "tailnet: admitted on {port}",
  blocked: "tailnet: not admitted on {port} — add a grant in the Tailscale admin console",
  unseen: "tailnet: no device of this login seen",
};

const WEB_STATUS = {
  off: "Off. Nothing is open on the web.",
  incomplete: "Switched on, but it needs {missing}. It stays off until you save them and press Run setup.",
  pending: "Saved, not applied yet. Press Run setup on the setup card to apply it.",
  applying: "Saved. Setup is applying it by itself; the first time takes a few minutes.",
  unapplied: "Saved, but the setup run it started did not finish. Press Run setup on the setup card.",
  on: "On. Friends open https://{domain} and sign in with Google.",
  stopped: "Applied, but the web site is not running. Press Run setup on the setup card, or see the System panel.",
};

const tokens = (n) => Number(n || 0).toLocaleString();
const counts = (c) => `${tokens((c?.prompt_tokens || 0) + (c?.completion_tokens || 0))} tokens, `
  + `${tokens(c?.requests)} requests, ${tokens(c?.searches)} searches`;

/** One model's queue as a sentence: logins only, never what anyone asked. */
export function queueLine(name, q) {
  const parts = [];
  if (q.owner_requests) parts.push(`you (${q.owner_requests} request${q.owner_requests === 1 ? "" : "s"})`);
  if (q.running) parts.push(`${q.running} answering`);
  if (q.waiting?.length) parts.push(`waiting: ${q.waiting.join(", ")}`);
  return `${name}: ${parts.join("; ") || "idle"}`;
}

function renderQueue(state) {
  const box = $("sharing-queue");
  box.replaceChildren();
  if (!state.queue) {
    box.append(node("span", "trust-line", state.queue_error || "queue unavailable"));
    return;
  }
  const lines = [["This computer", state.queue.card || {}],
    ...Object.entries(state.queue.boxes || {})];
  for (const [name, q] of lines) box.append(node("span", "trust-line sharing-queue-line", queueLine(name, q)));
}

/** Today's refusals as one line of counts; nothing while the site is off. */
export function refusedLine(refused) {
  if (!refused) return "";
  if (refused.unavailable) return "Turned away today: not available";
  return `Turned away today: ${tokens(refused.total)} (other country ${tokens(refused.country)}, `
    + `known-bad network ${tokens(refused.blocklist)}, too many requests ${tokens(refused.rate)})`;
}

/** A pending change says whether setup is applying it by itself (`web.setup`, handlers/sharing.py). */
export function webStatus(web) {
  if (web.status !== "pending") return web.status;
  return { running: "applying", failed: "unapplied" }[web.setup] || "pending";
}

/** The browser row: switch, the three fields as saved (the secret only as "saved"), and its status. */
function renderWeb(value) {
  const web = value.web || {};
  $("sharing-web-on").checked = !!web.on;
  $("sharing-web-status").textContent = web.status === "error" ? web.error
    : (WEB_STATUS[webStatus(web)] || "").replace("{missing}", (web.missing || []).join(", "))
      .replace("{domain}", web.domain || "");
  // web.refused is set only while the site is on: an open site with no country list says so.
  const open = web.refused && !(web.countries || []).length
    ? "Answers every country: add \"countries\": [\"BE\"] to web.json to limit it. " : "";
  const refused = open + refusedLine(web.refused);
  $("sharing-web-refused").textContent = refused;
  $("sharing-web-refused").hidden = !refused;
  // Most answers are the minute's re-ask: a field still holding what was last shown follows the
  // box, one typed in stays. Only the answer to an accepted save shows every field as saved.
  for (const [id, saved] of [["sharing-web-domain", web.domain], ["sharing-web-client", web.google_client_id]]) {
    const box = $(id);
    if (value.web_saved || box.value === (box.dataset.shown || "")) box.value = saved || "";
    box.dataset.shown = saved || "";
  }
  if (value.web_saved) $("sharing-web-secret").value = "";
  $("sharing-web-secret").placeholder = web.secret_saved ? "saved; type a new one to replace it" : "not saved yet";
  // A refusal stays readable until the next save or switch, which clears it as it is sent.
  if (value.web_error) $("sharing-web-note").textContent = value.web_error;
}

function say(text) {
  $("sharing-note").textContent = text || "";
}

function set(message) {
  if (!link.isOpen()) return say("the gateway is not connected");
  say("saving…");
  link.send({ type: "sharing.set", ...message });
}

const tailnetLine = (verdict, port) => (TAILNET_LINE[verdict] || "").replace("{port}", port);

// A guest's daily cap, edited in place: a number saves on change, "no cap" saves null.
function capLine(login, cap) {
  const line = node("div", "trust-line sharing-cap");
  const box = document.createElement("input");
  box.type = "number";
  box.min = "1";
  box.step = "1";
  box.inputMode = "numeric";
  box.placeholder = "tokens";
  box.setAttribute("aria-label", `daily token cap for ${login}`);
  const free = document.createElement("input");
  free.type = "checkbox";
  free.checked = cap == null;
  box.value = cap == null ? "" : String(cap);
  box.disabled = free.checked;
  const save = () => {
    const n = Number(box.value);
    if (!box.value || !Number.isInteger(n) || n < 1) return say("a daily cap is a whole number of tokens");
    set({ add_guest: login, daily_tokens: n });
  };
  box.onchange = save;
  free.onchange = () => {
    box.disabled = free.checked;
    if (free.checked) return set({ add_guest: login, daily_tokens: null });
    if (box.value) return save();
    box.focus();
    say(`type ${login}'s daily cap`);
  };
  const none = node("label", null);
  none.append(free, " no cap");
  line.append("cap ", box, " tokens a day ", none);
  return line;
}

// A friend may pick any chat model on a lent box; off is the default and removes the key.
function pickLine(login, on) {
  const line = node("div", "trust-line sharing-pick");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = on === true;
  box.setAttribute("aria-label", `${login} may pick any model on a box`);
  box.onchange = () => set({ guest: login, pick_models: box.checked });
  const label = node("label", null);
  label.append(box, " May pick any model on a box");
  line.append(label);
  return line;
}

// A friend may make videos; the door lets a friend who may pick any model make them too, so
// while that is ticked this one shows ticked and disabled, and the stored value returns when it is not.
function videosLine(login, on, picks) {
  const line = node("div", "trust-line sharing-videos");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = picks === true || on === true;
  box.disabled = picks === true;
  box.setAttribute("aria-label", `${login} may make videos`);
  box.onchange = () => set({ guest: login, videos: box.checked });
  const label = node("label", null);
  label.title = picks === true
    ? "Picking any model on a box already includes making videos"
    : "Lets this friend make videos on your Tiiny; it works only while the Tiiny is among the boxes you lend them. Ticking it saves at once; unticking removes it.";
  label.append(box, " May make videos");
  line.append(label);
  return line;
}

const DEVICE_ARM_MS = 3000;
// The one Revoke waiting for its second press, and the refusal a revoke answered with.
let armedDevice = null;
let armTimer = null;
let deviceError = null;

/** "just now", "5 min ago", "3 h ago", "2 days ago" for a unix time in seconds; "never" without one. */
export function relativeTime(seconds, now = Date.now()) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "never";
  const s = Math.max(0, Math.round(now / 1000 - seconds));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86400);
  return `${d} day${d === 1 ? "" : "s"} ago`;
}

const linkedOn = (seconds) => !Number.isFinite(seconds) || seconds <= 0 ? "" : new Date(seconds * 1000).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });

function revokeDevice(d, button, note) {
  if (!link.isOpen()) return say("the gateway is not connected");
  if (armedDevice === d.id) {
    armedDevice = null;
    clearTimeout(armTimer);
    note.textContent = "signing out…";
    link.send({ type: "sharing.device.revoke", id: d.id });
    return;
  }
  for (const other of document.querySelectorAll("#sharing-guests .sharing-device .armed")) {
    other.classList.remove("armed");
    other.textContent = "Revoke";
  }
  armedDevice = d.id;
  button.classList.add("armed");
  button.textContent = `Sign out ${d.device}?`;
  clearTimeout(armTimer);
  // The row may have been redrawn since the press: find its button again, never keep the old one.
  armTimer = setTimeout(() => {
    armedDevice = null;
    for (const b of document.querySelectorAll("#sharing-guests [data-device] button")) {
      if (b.closest("[data-device]").dataset.device !== d.id) continue;
      b.classList.remove("armed");
      b.textContent = "Revoke";
    }
  }, DEVICE_ARM_MS);
}

function deviceLine(d, removed) {
  const row = node("div", "sharing-device");
  row.dataset.device = d.id;
  const what = node("span", "trust-line", [d.device, linkedOn(d.created) && `linked ${linkedOn(d.created)}`, `last used ${relativeTime(d.last_used)}`].filter(Boolean).join(" · "));
  const revoke = node("button", "gate-remove", "Revoke");
  const note = node("span", "trust-line sharing-device-note",
    deviceError?.id === d.id ? deviceError.text : removed ? "already refused" : "");
  revoke.title = `Signs ${d.device} out of your assistant at once; ${d.login} has to sign in again to use it. Press twice.`;
  if (armedDevice === d.id) {
    revoke.classList.add("armed");
    revoke.textContent = `Sign out ${d.device}?`;
  }
  revoke.onclick = () => revokeDevice(d, revoke, note);
  row.append(what, revoke, note);
  return row;
}

function renderGuests(state) {
  const box = $("sharing-guests");
  box.replaceChildren();
  const logins = Object.keys(state.guests || {});
  const devices = state.devices || [];
  const listed = new Set(logins.map((l) => l.toLowerCase()));
  if (!logins.length) {
    box.append(node("p", "empty", "Nobody can use your model yet. Add a friend's Tailscale login, or the Google email they sign in with in a browser, below."));
  }
  for (const login of logins) {
    const guest = state.guests[login];
    const row = node("div", "sharing-guest");
    row.dataset.login = login;
    const who = node("div", "sharing-who");
    who.append(node("code", null, login), capLine(login, guest.daily_tokens),
      pickLine(login, guest.pick_models), videosLine(login, guest.videos, guest.pick_models));
    const reach = tailnetLine(guest.tailnet, state.reach?.port);
    if (reach) who.append(node("span", "trust-line sharing-tailnet", reach));
    const used = node("div", "trust-line sharing-used");
    used.append(
      node("span", null, `today ${counts(guest.today)}`),
      node("span", null, `30 days ${counts(guest.last_30_days)}`));
    const remove = node("button", "gate-remove", "remove");
    remove.onclick = () => set({ remove_guest: login });
    row.append(who, used, remove);
    const theirs = devices.filter((d) => String(d.login).toLowerCase() === login.toLowerCase());
    if (theirs.length) {
      const list = node("div", "sharing-devices");
      for (const d of theirs) list.append(deviceLine(d, false));
      row.append(list);
    }
    box.append(row);
  }
  // A friend taken off the list is already refused by the door; their linked devices stay
  // revocable until the owner clears them.
  const gone = devices.filter((d) => !listed.has(String(d.login).toLowerCase()));
  if (gone.length) {
    const group = node("div", "sharing-gone");
    group.append(node("div", "trust-line", "Devices of removed friends"));
    const list = node("div", "sharing-devices");
    for (const d of gone) {
      const line = deviceLine(d, true);
      line.prepend(node("code", null, d.login));
      list.append(line);
    }
    group.append(list);
    box.append(group);
  }
  if (state.devices_error) box.append(node("span", "trust-line", state.devices_error));
}

// Each friend's box as the last models.shared answer saw it: "" lends now, else the reason.
// Only asked when the menu opens or "check" is pressed: asking wakes the friend's model.
let status = null;
// What each friend's box says it is doing, from the same answer: {name: {models:[{id, loaded}],
// waiting, busy_until}}. A friend with no entry sent nothing (an older door): nothing is shown.
let load = {};

const clock = (d) => d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });

// "busy until 22:40 (about 3 h)", only for a time the friend's box declared and that is ahead.
function busyLine(iso) {
  const ms = Date.parse(iso) - Date.now();
  if (!(ms > 0)) return "";
  const mins = Math.round(ms / 60000);
  const span = mins < 60 ? `${mins} min` : `${Math.round(mins / 60)} h`;
  return `busy until ${clock(new Date(iso))} (about ${span})`;
}

// One quiet line under a friend's name: its models with the loaded one marked in words,
// how many wait (a count, never who) and, when declared, how long it is busy.
function loadLine(box) {
  if (!box || !Array.isArray(box.models)) return null;
  const line = node("span", "trust-line sharing-load");
  const parts = [box.models.map((m) => m.id + (m.loaded ? " (loaded now)" : "")).join(", ")];
  if (typeof box.waiting === "number") parts.push(box.waiting > 0 ? `${box.waiting} waiting` : "nobody waiting");
  if (box.busy_until) parts.push(busyLine(box.busy_until));
  line.textContent = parts.filter(Boolean).join(" · ");
  return line;
}

function renderRemotes(state) {
  const box = $("sharing-remotes");
  box.replaceChildren();
  const names = Object.keys(state.remotes || {});
  if (!names.length) {
    box.append(node("p", "empty", "You use no friend's model. Add the address their Sharing panel shows."));
    return;
  }
  for (const name of names) {
    const row = node("div", "sharing-guest");
    row.dataset.remote = name;
    const who = node("div", "sharing-who");
    who.append(node("code", null, name), node("span", "trust-line", state.remotes[name]));
    if (status && name in status && !status[name]) {
      const extra = loadLine(load[name]);
      if (extra) who.append(extra);
    }
    const seen = !status ? "not checked yet"
      : !(name in status) ? "not asked yet" : status[name] ? `unavailable: ${status[name]}` : "lending a model";
    const remove = node("button", "gate-remove", "remove");
    remove.onclick = () => set({ remove_remote: name });
    row.append(who, node("span", "trust-line sharing-used", seen), remove);
    box.append(row);
  }
}

// A box of the owner's own plugged in by USB is lent like the loaded model: one tick each,
// with the reason it offers nothing when the last models.shared answer gave one.
function renderBoxes(state) {
  const box = $("sharing-boxes");
  box.replaceChildren();
  for (const name of state.own_boxes || []) {
    const label = node("label", "trust-line");
    const tick = document.createElement("input");
    tick.type = "checkbox";
    tick.checked = state.boxes.includes(name);
    const rest = state.boxes.filter((b) => b !== name);
    tick.onchange = (e) => set({ boxes: e.target.checked ? [...rest, name] : rest });
    const why = status && status[name] ? ` (unavailable: ${status[name]})` : "";
    label.append(tick, " share the model running on your ", node("em", null, name), why);
    box.append(label);
  }
}

/** CUSTOM models.shared, as the Sharing panel reads it: which friends' boxes lend now. */
export function remoteStatus(value) {
  status = value && !value.error ? value.status || {} : null;
  load = value && !value.error && value.load ? value.load : {};
  if (value?.error) $("sharing-remote-note").textContent = `could not ask: ${value.error}`;
  else $("sharing-remote-note").textContent = "";
  if (model.sharing) {
    renderRemotes(model.sharing);
    renderBoxes(model.sharing);
  }
}

/** CUSTOM sharing.state: the panel and the Trust line both repaint from it. */
export function sharingState(value) {
  if (!value || value.error) {
    say(value ? value.error : "no answer");
    return;
  }
  model.sharing = value;
  deviceError = value.device_error ? { id: value.device_id, text: value.device_error } : null;
  say([value.usage_error, value.remotes_error, value.tailnet_error].filter(Boolean).join(" "));
  // context refuses every friend while their programs cannot be sandboxed: the box's own reason.
  // A queue that did not answer this time says nothing new, so the line stays as it was.
  if (value.queue) {
    const refused = value.queue.guest_sandbox_problem;
    $("sharing-refused").hidden = !refused;
    $("sharing-refused").textContent = refused
      ? `Friends are refused right now: this computer cannot run their assistants in a sandbox (${refused}).` : "";
  }
  renderRemotes(value);
  renderWeb(value);
  $("sharing-on").checked = !!value.on;
  $("sharing-count").textContent = value.on ? "on" : "off";
  for (const s of $("sharing-policy").children) s.classList.toggle("lit", s.dataset.policy === value.policy);
  $("sharing-policy-note").textContent = POLICY_NOTE[value.policy] || "";
  for (const s of $("sharing-priority").children) s.classList.toggle("lit", s.dataset.priority === value.priority);
  $("sharing-priority-note").textContent = value.priority === "turns"
    ? PRIORITY_NOTE.turns(value.guest_turn_after) : PRIORITY_NOTE.strict;
  $("sharing-turn-after").disabled = value.priority !== "turns";
  for (const s of $("sharing-yield").children) s.classList.toggle("lit", s.dataset.yield === value.background_yield);
  $("sharing-yield-note").textContent = YIELD_NOTE[value.background_yield] || "";
  for (const s of $("sharing-wait").children) s.classList.toggle("lit", s.dataset.wait === value.background_wait);
  $("sharing-wait-note").textContent = WAIT_NOTE[value.background_wait] || "";
  for (const s of $("sharing-private").children) s.classList.toggle("lit", s.dataset.private === value.private_talks);
  $("sharing-private-note").textContent = PRIVATE_NOTE[value.private_talks] || "";
  $("sharing-owner-first").checked = !!value.owner_first;
  $("sharing-owner-first-note").textContent = value.owner_first ? OWNER_FIRST_NOTE.on : OWNER_FIRST_NOTE.off;
  $("sharing-owner-swap").checked = !!value.owner_swap;
  $("sharing-owner-swap-note").textContent = value.owner_swap ? OWNER_SWAP_NOTE.on : OWNER_SWAP_NOTE.off;
  renderQueue(value);
  const box = $("sharing-model");
  box.disabled = !value.loaded;
  box.checked = !!value.loaded && value.models.includes(value.loaded);
  $("sharing-loaded").textContent = value.loaded || "no model is loaded";
  $("sharing-other").textContent = value.models.filter((m) => m !== value.loaded).length
    ? `also on the list: ${value.models.filter((m) => m !== value.loaded).join(", ")}` : "";
  renderBoxes(value);
  // The minute's re-ask must not wipe a cap the owner is typing.
  if (!document.activeElement?.matches?.("#sharing-guests input[type=number]")) renderGuests(value);
  for (const [key, [id, shown]] of Object.entries(LIMIT_INPUTS)) {
    // The minute's re-ask must not overwrite a number the owner is typing.
    if (document.activeElement !== $(id)) $(id).value = shown(value[key]);
  }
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
  for (const s of $("sharing-priority").children) s.onclick = () => set({ priority: s.dataset.priority });
  for (const s of $("sharing-yield").children) s.onclick = () => set({ background_yield: s.dataset.yield });
  for (const s of $("sharing-wait").children) s.onclick = () => set({ background_wait: s.dataset.wait });
  for (const s of $("sharing-private").children) s.onclick = () => set({ private_talks: s.dataset.private });
  $("sharing-owner-first").onchange = (e) => set({ owner_first: e.target.checked });
  $("sharing-owner-swap").onchange = (e) => set({ owner_swap: e.target.checked });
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
  $("sharing-limits").onsubmit = (e) => {
    e.preventDefault();
    const typed = {
      max_tokens: Number($("sharing-max-tokens").value),
      max_body_bytes: Math.round(Number($("sharing-max-mb").value) * MB),
      requests_per_login: Number($("sharing-at-once").value),
      guest_turn_after: Number($("sharing-turn-after").value),
      queue_wait_s: Math.round(Number($("sharing-queue-min").value) * 60),
    };
    if (!Object.values(typed).every((n) => Number.isInteger(n) && n > 0)) {
      return say("each limit is a number above zero; answers and requests are whole numbers");
    }
    // Only what changed leaves, so a value edited by hand that the MB box rounds stays as it is.
    const state = model.sharing || {};
    const changed = Object.fromEntries(Object.entries(typed).filter(([key, n]) =>
      LIMIT_INPUTS[key][1](n) !== LIMIT_INPUTS[key][1](state[key])));
    if (!Object.keys(changed).length) return say("no limit changed");
    set(changed);
  };
  $("sharing-remote-form").onsubmit = (e) => {
    e.preventDefault();
    const name = $("sharing-remote-name").value.trim();
    const url = $("sharing-remote-url").value.trim();
    if (!name || !url) return say("a short name and the address their Sharing panel shows");
    set({ add_remote: name, url });
    $("sharing-remote-name").value = "";
    $("sharing-remote-url").value = "";
  };
  $("sharing-web-on").onchange = (e) => {
    $("sharing-web-note").textContent = "";
    set({ web: { on: e.target.checked } });
  };
  $("sharing-web-form").onsubmit = (e) => {
    e.preventDefault();
    const web = { domain: $("sharing-web-domain").value.trim(), google_client_id: $("sharing-web-client").value.trim() };
    const secret = $("sharing-web-secret").value.trim();
    if (secret) web.google_client_secret = secret;
    $("sharing-web-note").textContent = "";
    set({ web });
  };
  $("sharing-remote-check").onclick = () => {
    $("sharing-remote-note").textContent = "asking…";
    sendQuiet({ type: "models.shared" });
  };
  setInterval(() => sendQuiet({ type: "sharing" }), 60000);
}

sharing.on("sharing.state", sharingState);
sharing.on("models.shared", (value) => {
  sharedList(value);
  remoteStatus(value);
  // A box plugged in since the page connected is found on menu open: the setup card asks
  // for its key now, not at the next reload.
  if (value.boxes && model.setup && !model.setup.error) {
    model.setup = { ...model.setup, boxes: value.boxes };
    renderSetup();
  }
});

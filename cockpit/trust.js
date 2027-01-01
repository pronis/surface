/* Trust: the dial, today's spend against its cap, the cloud ledger. */

import { el, model } from "./model.js";
import { link } from "./wire.js";
import { Panel } from "./panel.js";

// app.js sends the first requests on every socket open, so this Panel has nothing of its own to ask.
const trust = new Panel("trust", { refresh: () => {} });

// -- trust (state.budget: the dial, today's spend against its cap, the cloud ledger)

const usd = (v) => (v == null ? "—" : "$" + Number(v).toFixed(2));

/** Send only on a live socket — a queued write would land on a box whose
    dream.toml may have moved on under it. */
function sendGate(message) {
  link.send(message);
}

// One click, one write: the socket answers `dial.saved`, and the gateway
// republishes the budget right behind it — the click does not paint a guess
// ahead of what the box actually did.
const UNSAFE_TITLE = document.querySelector("#trust-dial [data-dial=experimental]")?.title || "";
const UNLOCK_NOTE = "unsafe is locked on this box. In a terminal on it, run: pronis trust unlock-unsafe";
const unsafeLocked = () => model.state.budget?.unsafe_unlocked === false;
for (const s of el.trustDial.children) {
  s.onclick = () => {
    // The gateway refuses it too; saying it here spares the round trip and shows the command at once.
    if (s.dataset.dial === "experimental" && unsafeLocked()) return dialSaved({ error: UNLOCK_NOTE });
    sendGate({ type: "dial", dial: s.dataset.dial });
  };
}

// The three boxes are the lit level's own money. An edit names the field and
// the level is read on the gateway's side — the page never says which level it
// meant, so a dial that moved between the click and the blur cannot be written
// with the previous level's number. An emptied box clears the override.
const CAP_INPUTS = [...el.trustCaps.querySelectorAll("input[data-cap]")];
for (const input of CAP_INPUTS) {
  input.onchange = () => {
    const raw = input.value.trim();
    sendGate({ type: "cap", field: input.dataset.cap, usd: raw === "" ? null : Number(raw) });
  };
}

// The subscription's own limit (subscription.py): a percent of a usage window, off when empty.
el.trustSubLimit.onchange = () => {
  const raw = el.trustSubLimit.value.trim();
  sendGate({ type: "subscription.limit", percent: raw === "" ? null : Number(raw) });
};

// Privacy mode: a press writes the file and restarts context (privacy.py), which takes a
// few seconds; until the answer the switch holds still and says so, then the budget behind
// the answer lights what the running proxy reports.
const PRIVACY_SAYS = {
  off: "the cloud lanes work as configured",
  cloud: "no cloud model; friends' boxes still answer",
  strict: "only your own machines answer",
};
let privacyPending = "";
let privacyError = "";
function pressPrivacy(s) {
  if (privacyPending || s.classList.contains("lit")) return;
  privacyPending = s.dataset.privacy;
  privacyError = "";
  sendGate({ type: "privacy.set", mode: privacyPending });
  renderPrivacy(model.state.budget);
}
for (const s of el.trustPrivacy.children) {
  s.onclick = () => pressPrivacy(s);
  s.onkeydown = (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pressPrivacy(s); }
  };
}

/** What the running proxy applies, from the ledger: "" when this context does not say. */
function privacyInForce(cloud) {
  if (cloud.local_only === undefined || cloud.local_only === null) return "";
  if (!cloud.local_only) return "off";
  // A proxy from before the cloud-only mode sends no `strict`: it was always strict.
  return cloud.strict === false ? "cloud" : "strict";
}

const privacyLabel = (mode) =>
  el.trustPrivacy.querySelector(`[data-privacy="${mode}"]`)?.textContent || mode;

function renderPrivacy(b) {
  const inForce = privacyInForce((b && b.cloud) || {});
  const chosen = (b && b.privacy) || "";
  for (const s of el.trustPrivacy.children) {
    const lit = s.dataset.privacy === inForce;
    s.classList.toggle("lit", lit);
    s.setAttribute("aria-checked", String(lit));
    s.setAttribute("aria-disabled", String(!!privacyPending));
  }
  el.trustPrivacy.classList.toggle("pending", !!privacyPending);
  el.trustPrivacyNote.textContent = privacyPending
    ? `restarting the model proxy…`
    : privacyError
      ? privacyError
      : !inForce
        ? "the model proxy has not said yet"
        : chosen && chosen !== inForce
          ? `${privacyLabel(chosen)} applies when the model proxy restarts`
          : "";
  el.trustPrivacy.title = inForce
    ? `Privacy mode: ${PRIVACY_SAYS[inForce]}. A switch restarts the model proxy, ending open guest chats.`
    : "";
}

export function privacySaved(value) {
  // The budget frame right behind this answer lights the position the proxy now reports.
  privacyPending = "";
  privacyError = value.error || "";
  renderPrivacy(model.state.budget);
}

function renderCaps(b) {
  const caps = b.caps || null;
  const own = new Set(b.caps_set_here || []);
  for (const input of CAP_INPUTS) {
    const cap = caps ? caps[input.dataset.cap] : null;
    input.disabled = !caps;
    // Never overwrite the box he is typing in: the poll lands every 30s.
    if (document.activeElement !== input) input.value = cap == null ? "" : cap;
    input.classList.toggle("set", own.has(input.dataset.cap));
    input.title = !caps ? "No caps for this dial"
      : own.has(input.dataset.cap) ? "Set by you; empty the box for the level's preset" : "The level's preset";
  }
}

export function renderTrust() {
  const b = model.state.budget;
  for (const s of el.trustDial.children) s.classList.toggle("lit", !!b && s.dataset.dial === b.dial);
  const unsafe = el.trustDial.querySelector("[data-dial=experimental]");
  unsafe.classList.toggle("locked", unsafeLocked());
  unsafe.title = unsafeLocked() ? UNLOCK_NOTE : UNSAFE_TITLE;
  renderPrivacy(b);
  if (!b) return;
  renderCaps(b);
  // The bar is the money cap — the dial's daily_usd, which every dial has.
  // The token line below it is the other stop, and Experimental has none.
  const spentUsd = Number(b.spent_usd) || 0;
  const capUsd = Number(b.daily_usd) || 0;
  const pct = capUsd ? Math.min(100, (spentUsd / capUsd) * 100) : 0;
  el.trustFill.style.width = pct.toFixed(1) + "%";
  el.trustFill.dataset.pct = pct.toFixed(1);
  // The soft line marks a fraction of the cap, so it means nothing on a dial
  // this build cannot identify: mark the bar only when there is a cap to mark.
  el.trustSoft.hidden = !capUsd;
  el.trustSoft.style.left = (Number(b.soft_ratio) * 100 || 0) + "%";
  const usdMode = b.usd_mode;
  el.trustBar.className = "bar" + (usdMode === "blocked" ? " bad" : usdMode === "terse" ? " warn" : "");
  // The month in the headline's terms: the cloud line's month plus the coder runs it misses.
  const monthUsd = (Number((b.cloud || {}).spent_this_month_usd) || 0)
    + (Number((b.runs || {}).unfenced_this_month_usd) || 0);
  const monthCap = Number((b.caps || {}).per_month_usd) || 0;
  const monthPct = monthCap ? Math.min(100, (monthUsd / monthCap) * 100) : 0;
  el.trustMonthFill.style.width = monthPct.toFixed(1) + "%";
  el.trustMonthFill.dataset.pct = monthPct.toFixed(1);
  el.trustMonthBar.className = "bar" + (monthPct >= 100 ? " bad" : "");
  el.trustMonthBar.title = monthCap
    ? `This month ${usd(monthUsd)} of the ${usd(monthCap)} per-month cap`
    : `This month ${usd(monthUsd)}, no per-month cap for this dial`;
  // The headline is the day's money: the fenced spend plus the part of the
  // lane's runs no ledger row holds (`sources.budget_frame`). The cloud line
  // below still shows the fenced half on its own, and the agents line stays
  // out of this figure — the owner's own sessions are not work this box
  // decided to do.
  // Terse on purpose: the line names its day and shares its row with the tokens.
  el.trustSpend.textContent = capUsd ? `${usd(spentUsd)}/${usd(capUsd)}` : `${usd(spentUsd)}, no cap`;
  el.trustSpend.title = "Today's total: the cloud line plus the coder-runs line below it.";
  // The mode word only once it changes something (terse, blocked): "normal" said nothing.
  const tight = [usdMode, b.mode].find((m) => m && m !== "normal") || "";
  el.trustMode.textContent = model.dialNote ? "dial: " + model.dialNote
    : model.capNote ? "cap: " + model.capNote : tight;
  el.trustMode.dataset.tone = usdMode === "blocked" ? "bad" : tight ? "warn" : "";
  const tokens = Number(b.tokens_spent) || 0;
  const capTokens = Number(b.daily_tokens) || 0;
  // Experimental has no allowance by design, and the dial already says so:
  // only a dial this build does not recognise earns a suffix.
  el.trustTokens.textContent = capTokens
    ? `${tokens.toLocaleString()}/${capTokens.toLocaleString()} tokens`
    : b.unlimited
      ? `${tokens.toLocaleString()} tokens`
      : `${tokens.toLocaleString()} tokens, no allowance`;
  el.trustTokens.title = "Tokens through context today, local and cloud together."
    + " A count, not money.";
  const c = b.cloud || {};
  el.trustCloud.textContent = c.configured === false
    ? "no cloud route"
    : `cloud ${usd(c.spent_today_usd)} billed today, ${usd(c.spent_this_month_usd)} month · `
      + (c.allow_auto ? "auto allowed" : "asks first");
  el.trustCloud.title = "What OpenRouter billed for calls through context's egress fence,"
    + " the coder lane's omp (Qwen) runs included. The only figure the caps refuse on."
    + (c.other_boxes || []).map((o) => o.spent_today_usd == null
      ? ` ${o.host}'s spend could not be read and is not counted.`
      : ` Includes ${usd(o.spent_today_usd)} today and ${usd(o.spent_this_month_usd)} this month on ${o.host}.`).join("");
  // Only the part of the lane's runs the cloud line does not already hold (claude
  // tiers are subscription and never money here, `run_totals`), so
  // the two lines add up to the headline. Printing the whole run figure here
  // counted the omp runs twice, once at OpenRouter's bill and once at omp's
  // own estimate, and no line matched any other. An empty block means a
  // gateway that does not send it yet — say nothing rather than print a zero
  // that reads as "nothing ran today".
  const r = b.runs || {};
  el.trustRuns.textContent = r.spent_today_usd === undefined
    ? ""
    : `+ coder runs ${usd(r.unfenced_today_usd)} today, ${usd(r.unfenced_this_month_usd)} month`
      + ` · ${r.runs_today || 0} runs`;
  el.trustRuns.title = r.spent_today_usd === undefined
    ? ""
    : "Coder-lane and bench runs that paid OpenRouter without going through"
      + " context (before D.43), so the cloud line does not hold them. Claude"
      + " tiers run on the subscription and add nothing here; the count includes them."
      + ` Today's omp runs by omp's own estimate: ${usd(r.spent_today_usd)}`
      + " (~/.local/state/pronis/coder/runs.jsonl).";
  const a = b.agents || {};
  const agentsUsd = Number(a.spent_today_usd) || 0;
  // An empty block means this build polled a gateway that does not send the
  // agents' spend yet — say nothing rather than print a zero that reads as
  // "the agents did nothing today".
  // Terser than the cloud line above it and for the same reason: the column is
  // ~47 characters wide and these numbers are the larger ones. "today" is the
  // date in the heading; the caveat the word "uncapped" compresses is on hover.
  el.trustAgents.textContent = a.spent_today_usd === undefined
    ? ""
    : `agents ${usd(agentsUsd)} · ${usd(a.spent_this_month_usd)} month · `
      + (a.unpriced && a.unpriced.length ? `${a.unpriced.length} unpriced` : "uncapped");
  el.trustAgents.title = a.spent_today_usd === undefined
    ? ""
    : "The owner's own Claude Code sessions, valued at list API prices from their"
      + " own transcripts. Subscription work this box did not decide to do: no cap"
      + " refuses it, no invoice bills it, and it is outside the day's budget."
      + (a.unpriced && a.unpriced.length ? ` Not priced: ${a.unpriced.join(", ")}.` : "");
  const sub = b.subscription || {};
  const win = sub.windows || {};
  const share = (w) => `${Math.round(w.used * 100)}%`;
  el.trustSubscription.textContent = r.chat_today === undefined ? "" :
    `subscription chat ${r.chat_today || 0} turns today`
    + (win.five_hour ? ` · 5h ${share(win.five_hour)}` : "") + (win.seven_day ? ` · 7d ${share(win.seven_day)}` : "")
    + (!win.five_hour && !win.seven_day ? " · usage unknown" : "");
  el.trustSubscription.title = r.chat_today === undefined ? "" :
    `Cockpit chat turns answered by a Claude tier (no tools, no memory): list-price equivalent ${usd(r.chat_list_price_today_usd)}`
    + ` today, ${usd(r.chat_list_price_month_usd)} month. A flat subscription, so no money is spent or capped.`
    + " The usage shares come from Claude's own report after a call and count your interactive Claude Code too;"
    + " they are unknown until a call, and a window that has reset is dropped.";
  if (document.activeElement !== el.trustSubLimit) el.trustSubLimit.value = sub.limit_percent || "";
  el.trustSubLimit.classList.toggle("set", !!sub.limit_percent);
}

export function dialSaved(value) {
  // Written straight into dream.toml. The whole panel — lit position, the
  // dial's caps, the mode they imply — moves on the budget
  // STATE_DELTA the gateway republishes right behind this, so nothing here
  // paints a half-frame of its own. A rejected click (bad name, unreadable
  // file, a bar the engine kept) is the one case with nothing else to show
  // it, so it borrows the mode line — held in the model, because the budget
  // repaint right behind this answer would otherwise wipe it at once.
  model.dialNote = value.error || "";
  if (model.dialNote) el.trustMode.textContent = "dial: " + model.dialNote;
}

export function subscriptionSaved(value) {
  // The budget frame behind it repaints the box; only a refusal needs saying.
  if (value.error) el.trustSubscription.textContent = "limit: " + value.error;
}

export function capSaved(value) {
  // Same shape as a dial click: the budget STATE_DELTA behind it repaints
  // the boxes off disk, so a refused number never sits in one looking saved.
  // The refusal borrows the mode line, held in the model like the dial's.
  model.capNote = value.error || "";
  if (model.capNote) el.trustMode.textContent = "cap: " + model.capNote;
}

/** The Trust panel's line on lending the model: what is shared, with how many, under which
    policy (model.sharing, set by sharing.js). Empty until the gateway has answered. */
export function renderSharingLine() {
  const s = model.sharing;
  if (!s) { el.trustSharing.textContent = ""; return; }
  const people = Object.keys(s.guests || {}).length;
  const shared = (s.models || []).join(", ") || "no model named";
  el.trustSharing.textContent = s.on
    ? `Sharing with ${people} ${people === 1 ? "person" : "people"}; ${s.policy} policy; ${shared}`
    : "Not sharing";
  // The side column has no row to spare: one line that ellipsizes (model last), the rest in the hover.
  el.trustSharing.title = (s.on
    ? `${el.trustSharing.textContent}. The Sharing panel lists who may use it and what each used.`
    : "Turn it on in the Sharing panel or the model menu.")
    + " Calls to a friend's box are in the egress record.";
}

trust.on("dial.saved", dialSaved);
trust.on("subscription.saved", subscriptionSaved);
trust.on("cap.saved", capSaved);
trust.on("privacy.saved", privacySaved);

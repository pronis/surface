/* The coding agent's gate: what the metered terminal (omp-door) is judged
   against before any tool call runs, and the two things that change it. This
   module owns the DOM inside `[data-surface="gate"]` only; app.js holds the
   socket and hands in `send`.

   Wire shapes (src/surface/gateway.py, the engine's /v1/policy routes):
     -> {"type":"policy"}
     -> {"type":"policy.bar","context":"autonomous","bar":"read"}
     -> {"type":"policy.rule","tool":"bash","class":"network"|"","decision":"allow"|"deny"|"clear"}
     <- CUSTOM policy.read {context, bars:{...}, choices:[...], classes:[...], rules:[...]} or {error}

   Until a first read lands, a failed one is asked again every 5s.

   Every write answers with the policy read back from the engine, so nothing
   paints ahead of what the engine actually holds. A bar change or a removal is
   armed on the first click and sent on the second — confirm() would freeze
   the cockpit window's renderer. Only the cockpit's own socket may write; any
   other principal gets the refusal back in the note line.
   Every value is untrusted network input — textContent only, never innerHTML. */

import { Panel } from "./panel.js";

// app.js sends policy on every socket open, so this Panel has nothing of its own to ask.
const gate = new Panel("gate", { refresh: () => {} });

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

const PREFIX = "agent_tool_call:";

let send = null;
let last = null;
let armed = null; // the one control waiting for its second click
let retry = null;

function note(text) {
  $("gate-note").textContent = text || "";
}

/** First click arms `key`, a second click on the same key runs `fire`. */
function twice(key, button, label, fire) {
  if (armed === key) {
    armed = null;
    note("saving…");
    fire();
    return;
  }
  armed = key;
  for (const b of document.querySelectorAll('[data-surface="gate"] .armed')) b.classList.remove("armed");
  button.classList.add("armed");
  note(label);
}

function renderBar(policy) {
  const bar = $("gate-bar");
  bar.replaceChildren();
  const context = policy.context || "autonomous";
  const current = (policy.bars || {})[context];
  $("gate-context").textContent = context;
  for (const choice of policy.choices || []) {
    const span = node("span", choice === current ? "lit" : "", choice);
    span.dataset.bar = choice;
    if (choice !== current) {
      span.onclick = () => twice(`bar:${choice}`, span,
        `click ${choice} again to set the ${context} bar (every autonomous lane, not only omp-door)`,
        () => send({ type: "policy.bar", context, bar: choice }));
    }
    bar.append(span);
  }
  const classes = policy.classes || [];
  const rank = classes.indexOf(current);
  const runs = classes.filter((c, i) => c !== "install" && i <= rank);
  const asks = classes.filter((c) => !runs.includes(c));
  $("gate-classes").textContent =
    `runs unasked: ${runs.join(", ") || "nothing"} · asks: ${asks.join(", ") || "nothing"}`;
}

function renderRules(policy) {
  const list = $("gate-rules");
  list.replaceChildren();
  const rules = policy.rules || [];
  $("gate-count").textContent = rules.length;
  if (!rules.length) {
    list.append(node("p", "empty", "No remembered rules — every call above the bar asks."));
    return;
  }
  for (const rule of rules) {
    const [tool, cls] = String(rule.permission_key).slice(PREFIX.length).split(":");
    const allow = rule.decision === "always_approve";
    const row = node("div", "gate-rule");
    row.dataset.key = rule.permission_key;
    row.append(node("span", "tag " + (allow ? "allow" : "deny"), allow ? "allow" : "deny"));
    row.append(node("code", null, tool));
    row.append(node("span", "gate-class", cls || "every class"));
    const remove = node("button", "gate-remove", "remove");
    remove.onclick = () => twice(`clear:${rule.permission_key}`, remove,
      `click remove again to forget ${allow ? "allow" : "deny"} ${tool} ${cls || "(every class)"}`,
      () => send({ type: "policy.rule", tool, class: cls || "", decision: "clear" }));
    row.append(remove);
    list.append(row);
  }
}

function renderClassOptions(policy) {
  const select = $("gate-class");
  const chosen = select.value;
  select.replaceChildren(node("option", null, "every class"));
  select.firstChild.value = "";
  for (const cls of policy.classes || []) {
    const option = node("option", null, cls);
    option.value = cls;
    select.append(option);
  }
  select.value = chosen;
}

/** CUSTOM policy.read: the engine's answer, or the refusal of a request. */
export function gateRead(value) {
  armed = null;
  if (!value || value.error) {
    note(value ? value.error : "no answer");
    // Nothing read yet is the boot race: the cockpit asks on open, often
    // before the engine is up, and the bar would stay empty until a reload.
    if (!last && !retry) retry = setTimeout(() => { retry = null; send({ type: "policy" }); }, 5000);
    return;
  }
  last = value;
  note("");
  renderBar(value);
  renderRules(value);
  renderClassOptions(value);
}

export function initGate(sendFn) {
  send = sendFn;
  const form = $("gate-form");
  form.onsubmit = (e) => {
    e.preventDefault();
    const decision = e.submitter?.value;
    const tool = $("gate-tool").value.trim();
    if (!tool || !decision || !last) return;
    note("saving…");
    send({ type: "policy.rule", tool, class: $("gate-class").value, decision });
    $("gate-tool").value = "";
  };
}

gate.on("policy.read", gateRead);

/* The cockpit: one AG-UI socket in, seven surfaces out — activity, ledger,
   impaired strip, approvals, senses feed, a2ui panels, session replay. No
   build step and no dependency: the page is
   served as-is from any static root, and every shape it reads is Spec 1's.

   Query parameters, all optional:
     gw=ws://host:port   the surface gateway            (default ws://127.0.0.1:18700)
     doctor=<url>        D5's machine/doctor/last.json  (default doctor/last.json)
     catalog=<url>       the a2ui component catalog     (default a2ui-catalog.json)
     token=<secret>      the shared local token; kept in localStorage, then
                         dropped from the URL so a reload does not carry it.

   A2UI panels (CUSTOM {name:"a2ui.panel"}, Spec 1) render through a catalog-driven
   tree builder (a2uiNode, below), not through google/A2UI's own renderers (Lit,
   React, Angular, Flutter — v0.9) or Vercel's json-render: both assume a bundler
   and a UI framework, and this page has neither by design (see above). A catalog
   entry maps one component type to a DOM tag/class/prop, which is the same shape
   A2UI itself describes (a type resolved through a client-side catalog) at a
   fraction of the dependency weight — the lighter renderer that still works. */

import { createAvatarBridge } from "./avatar/state.js";

const qs = new URLSearchParams(location.search);
const GATEWAY = qs.get("gw") || "ws://127.0.0.1:18700";
const DOCTOR = qs.get("doctor") || "doctor/last.json";
const CATALOG = qs.get("catalog") || "a2ui-catalog.json";
const PREVIEW = 140;
const MAX_ROWS = 300;
const MAX_SENSES = 50;
const MAX_PANELS = 20;
const OK_STATUS = ["ok", "pass", "up", "green", "healthy", "wired"];

const $ = (id) => document.getElementById(id);
const el = { strip: $("strip"), stream: $("stream"), streamCount: $("stream-count"),
  approvals: $("approvals"), approvalsCount: $("approvals-count"), ledger: $("ledger-body"),
  tokens: $("total-tokens"), cost: $("total-cost"), link: $("link"), linkText: $("link-text"),
  avatarMode: $("avatar-mode"), senses: $("senses-body"), sensesCount: $("senses-count"),
  panels: $("panels"), panelsCount: $("panels-count"),
  replaySession: $("replay-session"), replayLoad: $("replay-load"),
  replayScrubber: $("replay-scrubber"), replayPosition: $("replay-position"),
  replayEvent: $("replay-event"),
  transcript: $("transcript"), composeForm: $("compose-form"), composeInput: $("compose-input") };

// The face itself reacts to raw AG-UI events (thinking on RUN_STARTED, working
// while a tool call is open, ...); the mode badge below it mirrors the
// server-computed state.avatar.mode, so the two agree even if a client
// connects mid-run and only gets the mode via STATE_SNAPSHOT.
const avatar = createAvatarBridge();

const model = {
  state: { avatar: { mode: "idle" }, impaired: {}, activity: {} },
  runs: new Map(),       // runId -> ledger row
  approvals: new Map(),  // approvalId -> request payload
  senses: [],            // Spec 2's ingest contract, triaged, most recent first
  panels: [],            // a2ui.panel values, most recent first
  catalog: {},           // the a2ui component catalog, once loaded
  doctor: null,
  link: "connecting",
  replaySessions: [],    // R8: past sessions the gateway's log can replay
  replayEvents: [],      // the loaded session's full logged sequence
  chatMessages: [],      // {role, content} sent back on the next turn, for context
};

// -- helpers ----------------------------------------------------------------

function readToken() {
  const given = qs.get("token");
  if (given) {
    localStorage.setItem("hai.token", given);
    qs.delete("token");
    const rest = qs.toString();
    history.replaceState(null, "", location.pathname + (rest ? "?" + rest : ""));
  }
  return localStorage.getItem("hai.token") || "";
}

const text = (v) => (typeof v === "string" ? v : v === undefined ? "" : JSON.stringify(v));
const clip = (v) => { const s = text(v); return s.length > PREVIEW ? s.slice(0, PREVIEW) + "…" : s; };
const clock = (ts) => new Date((ts || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour12: false });

function node(tag, cls, txt) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (txt !== undefined) n.textContent = txt;
  return n;
}

/** JSON Patch (RFC 6902) add/replace/remove — the subset STATE_DELTA carries. */
function applyPatch(target, patch) {
  for (const op of patch || []) {
    const parts = String(op.path || "").split("/").slice(1)
      .map((p) => p.replace(/~1/g, "/").replace(/~0/g, "~"));
    if (!parts.length) continue;
    let cursor = target;
    for (const part of parts.slice(0, -1)) {
      if (typeof cursor[part] !== "object" || cursor[part] === null) cursor[part] = {};
      cursor = cursor[part];
    }
    const key = parts[parts.length - 1];
    if (op.op === "remove") delete cursor[key];
    else cursor[key] = op.value;
  }
}

function tokensOf(result) {
  const t = result.tokens ?? result.usage;
  if (typeof t === "number") return t;
  if (t && typeof t === "object") {
    const summed = (t.prompt_tokens || 0) + (t.completion_tokens || 0);
    return t.total_tokens ?? t.total ?? (summed || null);
  }
  return null;
}

// -- the impaired strip (R12) -----------------------------------------------

/** Doctor parts, read tolerantly: a bare false, or {wired,ok,status,detail}. */
function doctorChips(report) {
  const parts = report?.parts || report?.checks || report?.components || report || {};
  const chips = [];
  for (const [name, value] of Object.entries(parts)) {
    if (value === false) { chips.push({ part: name, detail: "wired:false", source: "doctor" }); continue; }
    if (!value || typeof value !== "object") continue;
    const wired = value.wired !== false;
    const status = value.status === undefined ? null : String(value.status).toLowerCase();
    const ok = value.ok !== false && (status === null || OK_STATUS.includes(status));
    if (wired && ok) continue;
    chips.push({
      part: name,
      detail: value.detail || value.error || status || (wired ? "impaired" : "wired:false"),
      source: "doctor",
    });
  }
  return chips;
}

function renderStrip() {
  const chips = Object.entries(model.state.impaired || {})
    .map(([part, detail]) => ({ part, detail: text(detail), source: "bus" }))
    .concat(doctorChips(model.doctor));
  if (model.link !== "live") {
    chips.unshift({ part: "surface gateway", detail: model.link, source: "link" });
  }
  el.strip.className = "strip " + (chips.length ? "bad" : "ok");
  el.strip.replaceChildren();
  if (!chips.length) {
    el.strip.append(node("span", "chip ok", "every part wired"));
    return;
  }
  el.strip.append(node("span", "chip-label", "impaired"));
  for (const c of chips) {
    const chip = node("span", "chip bad");
    chip.dataset.part = c.part;
    chip.dataset.source = c.source;
    chip.append(node("b", null, c.part), node("i", null, clip(c.detail)));
    el.strip.append(chip);
  }
}

async function loadDoctor() {
  // "When present": D5 writes machine/doctor/last.json, and nothing breaks without it.
  try {
    const res = await fetch(DOCTOR, { cache: "no-store" });
    if (!res.ok) return;
    model.doctor = await res.json();
  } catch { return; }
  renderStrip();
}

async function loadCatalog() {
  // "When present": an empty catalog just means every component renders as
  // the a2ui-unknown fallback below, never a thrown error.
  try {
    const res = await fetch(CATALOG, { cache: "no-store" });
    if (!res.ok) return;
    model.catalog = await res.json();
  } catch { return; }
  renderPanels();
}

// -- the activity stream ----------------------------------------------------

const rows = new Map(); // toolCallId / messageId -> <li>, for rows that grow in place

function pushRow(kind, label, preview, ts, key) {
  const li = node("li", "row kind-" + kind);
  li.append(node("time", null, clock(ts)), node("span", "tag", kind), node("span", "label", label));
  const code = node("code", "preview", preview === undefined ? "" : clip(preview));
  li.append(code);
  li._preview = code;
  el.stream.prepend(li);
  while (el.stream.children.length > MAX_ROWS) el.stream.lastElementChild.remove();
  if (key) rows.set(key, li);
  el.streamCount.textContent = el.stream.children.length;
  return li;
}

function amend(key, extra, cls) {
  const li = rows.get(key);
  if (!li) return null;
  if (extra !== undefined) li._preview.textContent = clip(extra);
  if (cls) li.classList.add(cls);
  return li;
}

// -- the run ledger ---------------------------------------------------------

function ledgerRow(runId) {
  let row = model.runs.get(runId);
  if (!row) { row = { runId, agent: "", status: "running" }; model.runs.set(runId, row); }
  return row;
}

function renderLedger() {
  el.ledger.replaceChildren();
  let tokens = 0;
  let cost = 0;
  let costed = false;
  for (const row of [...model.runs.values()].reverse()) {
    const tr = node("tr", "run-" + row.status);
    tr.dataset.run = row.runId;
    const cells = [
      row.runId.replace(/^(run|chatcmpl)-/, ""),
      row.agent || "—",
      row.status,
      row.duration === undefined ? "—" : Number(row.duration).toFixed(1) + "s",
      row.tokens == null ? "—" : Number(row.tokens).toLocaleString(),
      row.cost == null ? "—" : "$" + Number(row.cost).toFixed(4),
    ];
    for (const c of cells) tr.append(node("td", null, c));
    el.ledger.append(tr);
    if (row.tokens != null) tokens += Number(row.tokens);
    if (row.cost != null) { cost += Number(row.cost); costed = true; }
  }
  el.tokens.textContent = tokens.toLocaleString();
  el.cost.textContent = costed ? "$" + cost.toFixed(4) : "—";
}

// -- replay (R8: pick a past session, scrub through its logged sequence) ----

function renderReplaySessions() {
  el.replaySession.replaceChildren();
  if (!model.replaySessions.length) {
    el.replaySession.append(node("option", null, "no sessions yet"));
    el.replaySession.value = "";
    el.replayLoad.disabled = true;
    return;
  }
  for (const id of model.replaySessions) {
    const opt = node("option", null, id);
    opt.value = id;
    el.replaySession.append(opt);
  }
  el.replaySession.value = model.replaySessions[model.replaySessions.length - 1];
  el.replayLoad.disabled = false;
}

function renderReplayAt(index) {
  const ev = model.replayEvents[index];
  el.replayPosition.textContent = `${index + 1} / ${model.replayEvents.length}`;
  el.replayEvent.textContent = ev ? JSON.stringify(ev, null, 1) : "(empty session)";
}

function loadReplay(sessionId, events) {
  model.replayEvents = events;
  el.replayScrubber.max = Math.max(events.length - 1, 0);
  el.replayScrubber.value = events.length ? events.length - 1 : 0;
  el.replayScrubber.disabled = events.length === 0;
  renderReplayAt(events.length ? events.length - 1 : 0);
}

el.replayLoad.onclick = () => {
  const sessionId = el.replaySession.value;
  if (!sessionId || !socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({ type: "replay", sessionId }));
};
el.replayScrubber.oninput = () => renderReplayAt(Number(el.replayScrubber.value));

// -- senses feed (Spec 2's ingest contract, triaged) -------------------------

function renderSenses() {
  el.senses.replaceChildren();
  el.sensesCount.textContent = model.senses.length;
  for (const row of model.senses) {
    const tr = node("tr", "decision-" + (row.decision || "unknown"));
    tr.append(
      node("td", null, row.source ?? "—"),
      node("td", null, row.kind ?? "—"),
      node("td", null, typeof row.urgency === "number" ? row.urgency.toFixed(2) : "—"),
      node("td", "decision", row.decision ?? "—"),
      node("td", "reason", row.reason ?? ""),
    );
    el.senses.append(tr);
  }
}

// -- a2ui panels (Spec 1's generative-panel channel) -------------------------

/** One CUSTOM {name:"a2ui.panel"} value -> a DOM tree, keyed off `model.catalog`
    (cockpit/a2ui-catalog.json — the no-code seam: editing that file reshapes
    every panel below with no change here). A type the catalog does not name, or
    a payload that is not an object, renders as a visible a2ui-unknown marker
    rather than throwing: the value crossed the wire from the core, untrusted. */
function a2uiNode(value) {
  if (!value || typeof value !== "object") return node("span", "a2ui-unknown", text(value));
  const type = value.component;
  const rule = model.catalog[type];
  const n = node(rule ? rule.tag : "div", rule ? rule.class : "a2ui-unknown");
  if (!rule) n.dataset.unknownComponent = String(type);
  const props = value.props || {};
  if (rule?.text && props[rule.text] !== undefined) n.textContent = text(props[rule.text]);
  for (const key of rule?.attrs || []) {
    if (props[key] !== undefined) n.dataset[key] = String(props[key]);
  }
  for (const child of value.children || []) n.append(a2uiNode(child));
  return n;
}

function renderPanels() {
  el.panels.replaceChildren();
  el.panelsCount.textContent = model.panels.length;
  if (!model.panels.length) {
    el.panels.append(node("p", "empty", "No panels yet."));
    return;
  }
  for (const value of model.panels) el.panels.append(a2uiNode(value));
}

// -- approvals (R1) ---------------------------------------------------------

function approvalId(value) {
  return String(value.approval_id ?? value.id ?? value.action_id ?? "");
}

function renderApprovals() {
  el.approvals.replaceChildren();
  el.approvalsCount.textContent = model.approvals.size;
  el.approvalsCount.classList.toggle("hot", model.approvals.size > 0);
  if (!model.approvals.size) {
    el.approvals.append(node("p", "empty", "Nothing waiting."));
    return;
  }
  for (const [id, value] of model.approvals) {
    const card = node("div", "approval");
    card.dataset.approval = id;
    const what = value.tool || value.action || value.capability || value.summary || "action";
    card.append(node("h3", null, String(what)));
    const who = value.agent_name || value.agent || value.agent_id;
    const meta = node("p", "meta", [who, value.risk && "risk: " + value.risk].filter(Boolean).join(" · "));
    card.append(meta);
    const detail = value.arguments ?? value.detail ?? value.reason;
    if (detail !== undefined) card.append(node("code", "preview", clip(detail)));
    const buttons = node("div", "buttons");
    for (const decision of ["approve", "deny"]) {
      const b = node("button", decision, decision === "approve" ? "Approve" : "Deny");
      b.dataset.decision = decision;
      b.onclick = () => answer(id, decision, b);
      buttons.append(b);
    }
    card.append(buttons);
    el.approvals.append(card);
  }
}

/** The answer is not an AG-UI event: the gateway POSTs it to
    /v1/approvals/{id}/approve|deny — the same REST every approvals UI uses —
    so the page never holds the upstream key. */
function answer(id, decision, button) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  button.closest(".approval").classList.add("answered");
  for (const b of button.closest(".buttons").children) b.disabled = true;
  socket.send(JSON.stringify({ type: "approval", id, decision }));
}

// -- the compose box and the streamed reply (Spec 1's chat frame) -----------

const msgNodes = new Map(); // messageId -> the <div class="msg"> it fills in place

function transcriptReset(messages) {
  msgNodes.clear();
  el.transcript.replaceChildren();
  if (!messages.length) {
    el.transcript.append(node("p", "empty", "Say something."));
    return;
  }
  for (const m of messages) addBubble(m.id, m.role, m.content);
}

function addBubble(id, role, text) {
  const empty = el.transcript.querySelector(".empty");
  if (empty) empty.remove();
  const bubble = node("div", "msg msg-" + (role === "user" ? "user" : "assistant"), text);
  el.transcript.append(bubble);
  if (id) msgNodes.set(id, bubble);
  el.transcript.scrollTop = el.transcript.scrollHeight;
  return bubble;
}

function appendBubble(id, delta) {
  const bubble = msgNodes.get(id);
  if (!bubble) return;
  bubble.textContent += delta;
  el.transcript.scrollTop = el.transcript.scrollHeight;
}

/** The reply is not held here as the source of truth — MESSAGES_SNAPSHOT is,
    same as the run ledger reads off ACTIVITY_* rather than its own count. */
el.composeForm.onsubmit = (e) => {
  e.preventDefault();
  const text = el.composeInput.value.trim();
  if (!text || !socket || socket.readyState !== WebSocket.OPEN) return;
  addBubble(null, "user", text);
  model.chatMessages.push({ role: "user", content: text });
  socket.send(JSON.stringify({ type: "chat", messages: model.chatMessages }));
  el.composeInput.value = "";
};

// -- the socket -------------------------------------------------------------

let socket = null;
let backoff = 500;

function setLink(status, why) {
  model.link = status;
  el.link.className = "link " + status;
  el.linkText.textContent = why ? `${status} · ${why}` : status;
  renderStrip();
}

function connect() {
  setLink("connecting");
  socket = new WebSocket(GATEWAY);
  socket.onopen = () => {
    // The browser cannot set a header on a WebSocket, so the token goes as the
    // first frame — the form the gateway accepts for exactly this reason.
    socket.send(JSON.stringify({ token: readToken() }));
    setLink("live");
    backoff = 500;
    socket.send(JSON.stringify({ type: "sessions" }));
  };
  socket.onmessage = (m) => {
    let ev;
    try { ev = JSON.parse(m.data); } catch { return; }
    avatar.feed(ev);
    handle(ev);
  };
  socket.onclose = (e) => {
    setLink(e.code === 1008 ? "unauthorized" : "offline", e.code === 1008 ? "bad or missing token" : "");
    if (e.code === 1008) return;
    backoff = Math.min(backoff * 2, 10000);
    setTimeout(connect, backoff);
  };
  socket.onerror = () => socket.close();
}

function ingestActivity(id, row) {
  model.state.activity[id] = row;
  if (row.activityType === "run") {
    const led = ledgerRow(id);
    Object.assign(led, {
      agent: row.agent ?? led.agent,
      status: row.status ?? led.status,
      duration: row.duration ?? led.duration,
      tokens: tokensOf(row) ?? led.tokens,
      cost: row.cost ?? led.cost,
    });
    renderLedger();
  }
}

function handle(ev) {
  switch (ev.type) {
    case "STATE_SNAPSHOT": {
      model.state = ev.snapshot || model.state;
      model.state.impaired = model.state.impaired || {};
      model.state.activity = model.state.activity || {};
      model.runs.clear();
      for (const [id, row] of Object.entries(model.state.activity)) ingestActivity(id, row);
      el.avatarMode.textContent = model.state.avatar?.mode || "idle";
      renderLedger();
      renderStrip();
      break;
    }
    case "STATE_DELTA":
      applyPatch(model.state, ev.delta);
      el.avatarMode.textContent = model.state.avatar?.mode || "idle";
      renderStrip();
      break;
    case "MESSAGES_SNAPSHOT":
      // The truth on connect (and reconnect): resume the transcript from here,
      // never from whatever the client happened to send itself meanwhile.
      model.chatMessages = (ev.messages || []).map((m) => ({ role: m.role, content: m.content }));
      transcriptReset(ev.messages || []);
      break;
    case "ACTIVITY_SNAPSHOT":
      ingestActivity(ev.messageId, { activityType: ev.activityType, ...(ev.content || {}) });
      break;
    case "ACTIVITY_DELTA": {
      const row = model.state.activity[ev.messageId] || { activityType: ev.activityType };
      applyPatch(row, ev.patch);
      ingestActivity(ev.messageId, row);
      break;
    }
    case "RUN_STARTED":
      ledgerRow(ev.runId).status = "running";
      renderLedger();
      pushRow("run", ev.runId, "started on " + ev.threadId, ev.timestamp);
      break;
    case "RUN_FINISHED": {
      const result = ev.result || {};
      const row = ledgerRow(ev.runId);
      Object.assign(row, {
        status: result.status || "done",
        duration: result.duration ?? row.duration,
        tokens: tokensOf(result) ?? row.tokens,
        cost: result.cost ?? row.cost,
      });
      renderLedger();
      pushRow("run", ev.runId, ["finished", row.status, row.duration && row.duration + "s",
        row.tokens && row.tokens + " tok", row.cost != null && "$" + row.cost]
        .filter(Boolean).join(" · "), ev.timestamp);
      break;
    }
    case "RUN_ERROR":
      if (ev.runId) { ledgerRow(ev.runId).status = "error"; renderLedger(); }
      pushRow("error", ev.runId || "run", ev.message, ev.timestamp);
      break;
    case "STEP_STARTED":
      pushRow("step", ev.stepName, "started", ev.timestamp);
      break;
    case "STEP_FINISHED":
      pushRow("step", ev.stepName, "finished", ev.timestamp);
      break;
    case "TOOL_CALL_START":
      pushRow("tool", ev.toolCallName, "", ev.timestamp, ev.toolCallId);
      break;
    case "TOOL_CALL_ARGS":
      amend(ev.toolCallId, ev.delta);
      break;
    case "TOOL_CALL_RESULT":
      amend(ev.toolCallId, ev.content, "done");
      break;
    case "TEXT_MESSAGE_START":
      pushRow("say", ev.role || "assistant", "", ev.timestamp, ev.messageId);
      addBubble(ev.messageId, ev.role || "assistant", "");
      break;
    case "TEXT_MESSAGE_CONTENT": {
      const li = rows.get(ev.messageId);
      if (li) li._preview.textContent = clip((li._preview.dataset.full = (li._preview.dataset.full || "") + ev.delta));
      appendBubble(ev.messageId, ev.delta || "");
      break;
    }
    case "TEXT_MESSAGE_END": {
      // Folded into model.chatMessages so the next turn carries this reply as
      // context — the gateway's own MESSAGES_SNAPSHOT is still the resync truth.
      const bubble = msgNodes.get(ev.messageId);
      if (bubble) model.chatMessages.push({ role: "assistant", content: bubble.textContent });
      break;
    }
    case "CUSTOM":
      custom(ev);
      break;
    default:
      break;
  }
}

function custom(ev) {
  const value = ev.value || {};
  if (ev.name === "approval.requested") {
    const id = approvalId(value);
    model.approvals.set(id, value);
    renderApprovals();
    pushRow("approval", value.tool || value.action || id, value.arguments ?? value.detail, ev.timestamp);
  } else if (ev.name === "approval.resolved") {
    const id = approvalId(value);
    model.approvals.delete(id);
    renderApprovals();
    pushRow("approval", value.tool || value.action || id, value.decision || "resolved", ev.timestamp);
  } else if (ev.name === "security.event") {
    pushRow("security", value.event || "security", clip(value), ev.timestamp);
  } else if (ev.name === "sense.message") {
    pushRow("sense", value.source || value.channel || "channel", value.reason ?? value.text ?? value.body ?? value, ev.timestamp);
    model.senses.unshift({
      source: value.source, kind: value.kind, urgency: value.urgency,
      decision: value.decision, reason: value.reason,
    });
    model.senses.length = Math.min(model.senses.length, MAX_SENSES);
    renderSenses();
  } else if (ev.name === "a2ui.panel") {
    model.panels.unshift(value);
    model.panels.length = Math.min(model.panels.length, MAX_PANELS);
    renderPanels();
    pushRow("panel", (value && value.component) || "panel", "", ev.timestamp);
  } else if (ev.name === "session.list") {
    model.replaySessions = value.sessions || [];
    renderReplaySessions();
  } else if (ev.name === "session.replay") {
    loadReplay(value.sessionId, value.events || []);
  }
}

renderStrip();
renderApprovals();
renderLedger();
renderSenses();
renderPanels();
renderReplaySessions();
loadDoctor();
loadCatalog();
connect();

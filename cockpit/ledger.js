/* The run ledger: one row per run, folded into one redraw. */

import { el, MAX_RUNS, model, node, tokensOf } from "./model.js";
import { Panel } from "./panel.js";

new Panel("ledger", { refresh: () => {} });

// -- the run ledger ---------------------------------------------------------

export function ledgerRow(runId) {
  let row = model.runs.get(runId);
  if (!row) {
    row = { runId, agent: "", status: "running" };
    model.runs.set(runId, row);
    // Oldest first: a long-lived page would otherwise keep, and redraw, every run it ever saw.
    if (model.runs.size > MAX_RUNS) model.runs.delete(model.runs.keys().next().value);
  }
  return row;
}

// A click opens a folded cell onto its whole text and closes it again; one that
// ends a text selection is a copy, not a toggle.
el.ledger.addEventListener("click", (e) => {
  const td = e.target.closest("td.fold");
  if (td && !String(getSelection())) td.classList.toggle("open");
});

/* A reconnect replays one ACTIVITY_* per run, each asking for a redraw of the whole table: the
   asks are folded into one draw a moment later instead of one table build per row. */
let ledgerTimer = 0;
export function renderLedger() {
  if (!ledgerTimer) ledgerTimer = setTimeout(() => { ledgerTimer = 0; drawLedger(); }, 50);
}

function drawLedger() {
  // A cell the owner opened stays open across the rebuild.
  const opened = new Set([...el.ledger.querySelectorAll("td.fold.open")]
    .map((td) => td.parentNode.dataset.run + ":" + td.cellIndex));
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
    // run and agent carry free text (a research question): folded to one line, opened by a click.
    cells.forEach((c, i) => {
      const td = node("td", i < 2 ? "fold" : null, c);
      if (opened.has(row.runId + ":" + i)) td.classList.add("open");
      tr.append(td);
    });
    el.ledger.append(tr);
    if (row.tokens != null) tokens += Number(row.tokens);
    if (row.cost != null) { cost += Number(row.cost); costed = true; }
  }
  el.tokens.textContent = tokens.toLocaleString();
  el.cost.textContent = costed ? "$" + cost.toFixed(4) : "—";
}

export function ingestActivity(id, row) {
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

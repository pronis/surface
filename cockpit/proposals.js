/* The evening's list of changes the machine made or proposes (D.83), under the
   memory review on the Morning page. The gateway runs hai-os's machine/proposals.py
   (src/hai_surface/proposals.py); every reply is the fresh list:
     -> {"type":"proposals.list"}
     -> {"type":"proposals.act", id, action:"approve"|"cancel"|"reject"}
     <- CUSTOM proposals.listed {host, proposals:[{id, at, host, kind:"skill"|"page"|"repo"|"code",
                                  state:"applied"|"pending"|..., title, why, diff,
                                  review?:{text, junk}}]} | {error}
   `review` is the local model's reading of the change (the work-summary job,
   proposals.review): one sentence, and junk when it judged the change not worth keeping.
   An applied change is already live and offers Cancel; a pending one is not and offers
   Approve and Reject. Cancel and Reject arm on a first click and run on the second:
   confirm() freezes WebKitGTK. A change from another host that is files or a branch
   shows no buttons (that box alone can act on it). Title, why, review and diff are
   untrusted text: textContent only, never innerHTML. */

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

const COLLAPSED_LINES = 40;
// What a card says it can do, by state; the verb is what the gateway is sent.
const BUTTONS = {
  applied: [{ action: "cancel", label: "Cancel", arm: true }],
  pending: [{ action: "approve", label: "Approve" }, { action: "reject", label: "Reject", arm: true }],
};

let send = null;
let armed = null; // "<id>:<action>", the one button waiting for its second click
const errors = new Map(); // proposal id -> the last act's error, shown on its card
let acting = null; // the id an act was sent for, so its error lands on that card

/** A diff as GitHub draws it: one row per line, classed by its first characters. */
function diffNode(text) {
  const lines = text.split("\n");
  if (lines.at(-1) === "") lines.pop();
  const box = node("div", "prop-diff");
  const pre = node("pre");
  for (const [i, line] of lines.entries()) {
    const kind = line.startsWith("@@") ? "hunk"
      : /^(\+\+\+|---|diff )/.test(line) ? "file"
        : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "ctx";
    const row = node("span", `dl dl-${kind}`, line || " ");
    if (i >= COLLAPSED_LINES) row.classList.add("dl-extra");
    pre.append(row);
  }
  box.append(pre);
  if (lines.length > COLLAPSED_LINES) {
    box.classList.add("collapsed");
    const more = node("button", "prop-more", `Show all ${lines.length} lines`);
    more.type = "button";
    more.onclick = () => {
      const open = box.classList.toggle("collapsed");
      more.textContent = open ? `Show all ${lines.length} lines` : "Show fewer";
    };
    box.append(more);
  }
  return box;
}

function act(id, action) {
  armed = null;
  acting = id;
  errors.delete(id);
  if (!send({ type: "proposals.act", id, action })) {
    errors.set(id, "Not connected to hai-surface.");
    render(last);
  }
}

function button(p, spec) {
  const b = node("button", `prop-btn prop-${spec.action}`, spec.label);
  b.type = "button";
  b.dataset.action = spec.action;
  // Never takes focus on press, so a click that removes the card leaves focus where it was.
  b.onmousedown = (e) => e.preventDefault();
  b.onclick = () => {
    const key = `${p.id}:${spec.action}`;
    if (spec.arm && armed !== key) {
      armed = key;
      render(last);
      return;
    }
    act(p.id, spec.action);
  };
  if (armed === `${p.id}:${spec.action}`) {
    b.classList.add("armed");
    b.textContent = `${spec.label}? Click again`;
  }
  return b;
}

function card(p, here) {
  const li = node("li", "prop");
  li.dataset.id = p.id;
  const top = node("div", "prop-top");
  top.append(node("span", `tag prop-kind prop-kind-${p.kind}`, p.kind),
    node("span", "prop-title", p.title || p.id),
    node("span", "prop-state", p.state));
  const meta = node("div", "prop-meta", `${p.at || ""} · ${p.host || ""}`);
  li.append(top, meta);
  if (p.why) li.append(node("p", "prop-why", p.why));
  if (p.review) {
    const review = node("p", p.review.junk ? "prop-review junk" : "prop-review");
    review.append(node("span", "tag", p.review.junk ? "likely junk" : "local model"),
      node("span", null, p.review.text));
    li.append(review);
  }
  if (p.diff) li.append(diffNode(p.diff));
  const foot = node("div", "prop-foot");
  // proposals.py refuses files and branch changes made on another box.
  const foreign = p.host && here && p.host !== here && p.change && p.change.type !== "page";
  if (foreign) {
    foot.append(node("span", "prop-note", `Made on ${p.host}: only that box can act on it.`));
  } else {
    foot.append(...(BUTTONS[p.state] || []).map((spec) => button(p, spec)));
  }
  if (errors.has(p.id)) foot.append(node("span", "prop-error", errors.get(p.id)));
  li.append(foot);
  return li;
}

let last = { proposals: [] };

function render(value) {
  last = value;
  const open = (value.proposals || []).filter((p) => p.state in BUTTONS)
    .sort((a, b) => String(a.at).localeCompare(String(b.at)));
  const rows = open.map((p) => card(p, value.host));
  if (!rows.length) rows.push(node("li", "empty", "Nothing changed or waiting."));
  $("proposals-list").replaceChildren(...rows);
}

export function proposalsRead(value) {
  const id = acting;
  acting = null;
  armed = null;
  if (value.error && id) {
    errors.set(id, value.error);
    render(last);
  } else if (value.error) {
    $("proposals-status").textContent = value.error;
  } else {
    $("proposals-status").textContent = "";
    render(value);
  }
}

export function askProposals() {
  if (send) send({ type: "proposals.list" });
}

export function initProposals(sendFn) {
  send = sendFn;
}

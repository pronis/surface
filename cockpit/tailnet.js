/* The two dots under the face: who is on the tailnet, re-asked every minute. */

import { $ } from "./model.js";
import { sinceEpoch } from "./history.js";
import { sendQuiet } from "./wire.js";

// A dot's link, or none: an <a> without href is not a link at all.
function setHref(a, url) {
  if (url) a.href = url;
  else a.removeAttribute("href");
}

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

const state = (n) => n.online ? "online"
  : n.last_seen ? `last seen ${sinceEpoch(Date.parse(n.last_seen) / 1000)}` : "offline";

// The blue dot's list (#tailnet-people): hovering the dot shows it, a click on the
// dot keeps it open until a second click or a click anywhere else.
let pinned = false, hideTimer = 0, openRow = "";
const list = () => $("tailnet-people");
function show(on) {
  clearTimeout(hideTimer);
  list().hidden = !on;
  $("tailnet-others").setAttribute("aria-expanded", String(on));
}
function hideSoon() {
  clearTimeout(hideTimer);
  if (!pinned) hideTimer = setTimeout(() => show(false), 250);
}

function person(p) {
  const li = node("li", "tailnet-person");
  const row = node("button", "tailnet-row");
  row.type = "button";
  row.append(node("span", `tailnet-mark${p.online ? " on" : ""}`),
    node("span", "tailnet-who", p.who), node("span", "tailnet-where", `${p.host} · ${state(p)}`));
  const menu = node("div", "tailnet-menu");
  menu.hidden = openRow !== p.who;
  row.setAttribute("aria-expanded", String(!menu.hidden));
  const forge = node("a", "tailnet-act", "Forgejo activity");
  setHref(forge, p.forgejo);
  forge.target = "_blank";
  forge.rel = "noopener";
  const msg = node("button", "tailnet-act", "Message");
  msg.type = "button";
  const why = node("p", "tailnet-why");
  why.hidden = true;
  msg.addEventListener("click", async () => {
    msg.disabled = true;
    why.hidden = true;
    try {
      if (!window.openPerson) throw new Error("Messages is not on this page.");
      await window.openPerson(p.servers || [], p.matrix);
      pinned = false;
      show(false);
    } catch (err) {
      why.textContent = err.message || "Messages could not open their chat.";
      why.hidden = false;
    } finally {
      msg.disabled = false;
    }
  });
  menu.append(forge, msg, why);
  row.addEventListener("click", () => {
    openRow = menu.hidden ? p.who : "";
    for (const m of list().querySelectorAll(".tailnet-menu")) if (m !== menu) m.hidden = true;
    for (const r of list().querySelectorAll(".tailnet-row")) r.setAttribute("aria-expanded", "false");
    menu.hidden = !openRow;
    row.setAttribute("aria-expanded", String(!menu.hidden));
  });
  li.append(row, menu);
  return li;
}

// The two dots under the face (index.html #tailnet), re-asked every minute.
// The green dot opens the owner's Forgejo activity (tailnet.py); the blue one
// lists each other person once, by their most recent machine.
export function renderTailnet(v) {
  const box = $("tailnet");
  box.hidden = !v || !!v.error || !v.server || !v.others; // an answer with neither: nothing to draw
  if (box.hidden) { show(false); return; }
  const server = $("tailnet-server"), others = $("tailnet-others");
  server.classList.toggle("on", v.server.online);
  others.classList.toggle("on", v.others.some((n) => n.online));
  const sc = v.server.commit;
  server.title = `${v.server.name}: ${v.server.known ? state(v.server) : "not on the tailnet"}`
    + (sc ? `\nlast commit ${sinceEpoch(Date.parse(sc.at) / 1000)} in ${sc.repo}: ${sc.subject}` : "");
  setHref(server, v.server.forgejo);

  const ul = node("ul", "tailnet-list");
  if (v.others.length) ul.append(...v.others.map(person));
  else ul.append(node("li", "tailnet-none", "Nobody else is on the tailnet."));
  const parts = [node("h3", null, "On the tailnet"), ul];
  if ((v.commits || []).length) {
    const cl = node("ul", "tailnet-commits");
    for (const c of v.commits) {
      const a = node("a", null, `${c.who} committed ${sinceEpoch(Date.parse(c.at) / 1000)} in ${c.repo}: ${c.subject}`);
      setHref(a, c.forgejo);
      a.target = "_blank";
      a.rel = "noopener";
      const li = node("li");
      li.append(a);
      cl.append(li);
    }
    parts.push(node("h3", null, "Latest commits"), cl);
  }
  list().replaceChildren(...parts);
}

export function initTailnet() {
  const dot = $("tailnet-others"), pop = list();
  for (const el of [dot, pop]) {
    el.addEventListener("mouseenter", () => show(true));
    el.addEventListener("mouseleave", hideSoon);
  }
  dot.addEventListener("click", (e) => {
    e.preventDefault();
    pinned = !pinned || pop.hidden;
    show(pinned);
  });
  document.addEventListener("click", (e) => {
    if (!pinned || dot.contains(e.target) || pop.contains(e.target)) return;
    pinned = false;
    show(false);
  });
}
setInterval(() => sendQuiet({ type: "tailnet" }), 60000);

/* The two dots under the face: who is on the tailnet, re-asked every minute. */

import { $ } from "./model.js";
import { sinceEpoch } from "./history.js";
import { sendQuiet } from "./wire.js";

// A dot's link, or none: an <a> without href is not a link at all.
function setHref(a, url) {
  if (url) a.href = url;
  else a.removeAttribute("href");
}

// The two dots under the face (index.html #tailnet), re-asked every minute.
// A click opens the person's Forgejo activity (tailnet.py): the owner's for the
// server dot, the newest other committer's for the other one. A tailnet login
// names no Forgejo account, so being online does not pick whose.
export function renderTailnet(v) {
  const box = $("tailnet");
  box.hidden = !v || !!v.error || !v.server || !v.others; // an answer with neither: nothing to draw
  if (box.hidden) return;
  const server = $("tailnet-server"), others = $("tailnet-others");
  const state = (n) => n.online ? "online"
    : n.last_seen ? `last seen ${sinceEpoch(Date.parse(n.last_seen) / 1000)}` : "offline";
  server.classList.toggle("on", v.server.online);
  others.classList.toggle("on", v.others.some((n) => n.online));
  const sc = v.server.commit;
  server.title = `${v.server.name}: ${v.server.known ? state(v.server) : "not on the tailnet"}`
    + (sc ? `\nlast commit ${sinceEpoch(Date.parse(sc.at) / 1000)} in ${sc.repo}: ${sc.subject}` : "");
  const nodes = v.others.length
    ? v.others.map((n) => `${n.who} · ${n.host}: ${state(n)}`)
    : ["nobody else on the tailnet"];
  const commits = (v.commits || []).map((c) =>
    `${c.who} committed ${sinceEpoch(Date.parse(c.at) / 1000)} in ${c.repo}: ${c.subject}`);
  others.title = [...nodes, ...commits].join("\n");
  setHref(server, v.server.forgejo);
  setHref(others, (v.commits || [])[0]?.forgejo);
}
setInterval(() => sendQuiet({ type: "tailnet" }), 60000);

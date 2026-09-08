// The observability board: everything the box already knows about itself,
// read from one JSON file rather than the socket.
//
// The socket carries what happens after the page connects. Nothing carried
// what the system had already accumulated — the doctor's last board, the
// KnowledgeStore, the audit trail, the agent transcripts, the day's windows,
// the vault, the progress trail — so with the composition down the page was
// blank, and with it up it was blank until something happened. hai-os's
// `background/observe.py` writes that state to `data/snapshot.json` every
// scheduler tick; this renders it.
//
// A file, not an endpoint, on purpose: a static read still works when every
// daemon is down, which is exactly when a status page has to.
(() => {
  const SRC = new URLSearchParams(location.search).get("snapshot") || "data/snapshot.json";
  const EVERY_MS = 60_000;
  const $ = (id) => document.getElementById(id);

  const node = (tag, cls, text) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  };

  // A section that could not be read says so where its rows would be: a tile
  // that renders nothing is indistinguishable from a tile with nothing in it.
  function fill(id, section, render) {
    const host = $(id);
    if (!host) return;
    host.replaceChildren();
    if (!section) { host.append(node("p", "empty", "This section is not in the snapshot.")); return; }
    if (section.error) { host.append(node("p", "empty err", section.error)); return; }
    render(host, section);
  }

  const rows = (host, items, cells) => {
    const table = node("table", "board");
    for (const item of items) {
      const tr = node("tr");
      for (const [cls, value, href] of cells(item)) {
        const td = node("td", cls);
        if (href) {
          const a = node("a", null, value);
          a.href = href;
          td.append(a);
        } else td.textContent = value;
        tr.append(td);
      }
      table.append(tr);
    }
    host.append(table);
  };

  const ago = (iso) => {
    if (!iso) return "—";
    const mins = Math.round((Date.now() - Date.parse(iso)) / 60000);
    if (!Number.isFinite(mins)) return "—";
    if (mins < 60) return `${mins}m`;
    if (mins < 1440) return `${Math.round(mins / 60)}h`;
    return `${Math.round(mins / 1440)}d`;
  };

  function render(snap) {
    $("board-stamp").textContent = `${snap.host} · ${ago(snap.generated)} ago`;

    // -- system: the doctor's board, then the map's ports -------------------
    fill("board-system", snap.doctor, (host, d) => {
      host.append(node("p", "lede", `${d.up} of ${d.total} up, checked ${ago(d.generated)} ago`));
      rows(host, d.parts, (p) => [
        ["k", p.name],
        [`v st-${p.status}`, p.wired ? p.status : `${p.status} (unwired)`],
        ["d", p.output || ""],
      ]);
    });

    fill("board-components", snap.components, (host, c) => {
      rows(host, c.components, (x) => [["k", x.repo], ["v", x.port || "—"], ["d", x.contract]]);
    });

    // -- memory: what it has read, and who is doing the reading ------------
    fill("board-memory", snap.knowledge, (host, k) => {
      host.append(node("p", "lede", `${k.chunks} chunks read`));
      rows(host, k.by_source, (s) => [["k", s.source], ["v", s.chunks], ["d", ""]]);
      host.append(node("h3", null, "Newest"));
      rows(host, k.recent, (r) => [["k", r.source], ["d", r.title], ["v", r.at || ""]]);
    });

    fill("board-agents", snap.agents, (host, a) => {
      rows(host, a.agents, (x) => [["k", x.name], ["v", ""], ["d", x.id]]);
      rows(host, Object.entries(a.counts), ([t, n]) => [["k", t], ["v", n ?? "—"], ["d", ""]]);
    });

    fill("board-sessions", snap.sessions, (host, s) => {
      rows(host, s.stores, (x) => [
        ["k", x.agent],
        ["v", `${x.sessions} sessions`],
        ["d", `${x.projects} projects · ${x.megabytes} MB · last ${ago(x.last)} ago`],
      ]);
    });

    // -- the day: where the hours went, and what moved in the vault --------
    fill("board-activity", snap.activity, (host, a) => {
      host.append(node("p", "lede", `${a.tracked_hours} of the last ${a.window_hours} hours tracked`));
      rows(host, a.top, (x) => [["k", x.app], ["v", `${x.minutes}m`], ["d", ""]]);
    });

    // Notes open in Obsidian rather than here: a tile cannot hold a note, and
    // the app that owns it is one click away (obsidian:// URI from observe.py).
    fill("board-vault", snap.vault, (host, v) => {
      host.append(node("p", "lede", `${v.notes} notes in ${v.vault} — click one to open it in Obsidian`));
      if (v.pinned?.length) {
        rows(host, v.pinned, (x) => [["k", "open"], ["d", x.note, x.href], ["v", ""]]);
      }
      host.append(node("h3", null, "Recently changed"));
      rows(host, v.recent, (x) => [["k", ago(x.at)], ["d", x.note, x.href], ["v", ""]]);
    });

    // -- the surface's own log: what the page did before anyone opened it ---
    // "beyond poll" is the number that matters: the gateway writes a budget
    // delta every 30s whether or not anything happened, so a run with hundreds
    // of events and none beyond the poll was up and unused.
    fill("board-surface", snap.surface, (host, s) => {
      rows(host, s.runs, (r) => [
        ["k", ago(r.at)],
        ["v", `${r.beyond_poll} of ${r.events}`],
        ["d", r.minutes === null ? "" : `beyond the poll, over ${r.minutes}m`],
      ]);
      if (s.messages?.length) {
        host.append(node("h3", null, "Last said"));
        rows(host, s.messages, (m) => [["k", m.role], ["d", m.text], ["v", ""]]);
      }
    });

    // -- trail: what was built, and what the engine caught ------------------
    fill("board-work", snap.work, (host, w) => {
      rows(host, w.entries, (e) => [["k", e.date], ["v", e.lane], ["d", e.title]]);
    });

    fill("board-security", snap.security, (host, s) => {
      host.append(node("p", "lede", `${s.events} events on the engine\u2019s audit trail`));
      rows(host, s.by_type, (x) => [["k", x.event], ["v", x.count], ["d", ""]]);
      if (s.recent?.[0]) {
        host.append(node("p", "lede", `latest ${ago(s.recent[0].at)} ago · ${s.recent[0].action}`));
      }
    });
  }

  async function poll() {
    try {
      const res = await fetch(SRC, { cache: "no-store" });
      if (!res.ok) throw new Error(`${res.status} ${SRC}`);
      render(await res.json());
    } catch (err) {
      const stamp = $("board-stamp");
      if (stamp) stamp.textContent = `no snapshot (${err.message})`;
      // Every tile says why, rather than sitting empty and looking like "nothing here".
      for (const id of ["system", "components", "memory", "agents", "sessions",
                        "activity", "vault", "work", "security"]) {
        fill(`board-${id}`, { error: "No snapshot yet. Run background/observe.py in hai-os." }, () => {});
      }
    }
  }

  poll();
  setInterval(poll, EVERY_MS);
})();

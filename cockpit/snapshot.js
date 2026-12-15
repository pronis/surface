// The observability board: everything the box already knows about itself,
// read from one JSON file rather than the socket.
//
// The socket carries what happens after the page connects. Nothing carried
// what the system had already accumulated — the doctor's last board, the
// KnowledgeStore, the audit trail, the agent transcripts, the day's windows,
// the vault, the progress trail — so with the composition down the page was
// blank, and with it up it was blank until something happened. The composition's
// `background/observe.py` writes that state to `data/snapshot.json` every
// scheduler tick; this renders it.
//
// A file, not an endpoint, on purpose: a static read still works when every
// daemon is down, which is exactly when a status page has to.
(() => {
  const SRC = new URLSearchParams(location.search).get("snapshot") || "data/snapshot.json";
  const EVERY_MS = 60_000;
  // cockpit_server.py wants the token for data/; the window hands it as window.pronisToken (app.js).
  const token = () => window.pronisToken || window.pronisStore.get("pronis.token") || "";
  const $ = (id) => document.getElementById(id);
  // Snapshot text is data: a link it names is drawn only for a scheme the page would let leave
  // (the siblings' guard, prospects.js and morning.js).
  const safeHref = (href) => /^(https?|obsidian):\/\//i.test(String(href));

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

  // A line this file adds to a panel the socket draws (trust, history, senses):
  // that panel is whole without the snapshot, so with no section the line is
  // left out rather than saying why.
  function aside(id, section, text) {
    const el = $(id);
    if (!el) return;
    el.textContent = section && !section.error ? text(section) : "";
    el.hidden = !el.textContent;
  }

  const rows = (host, items, cells) => {
    const table = node("table", "board");
    for (const item of items) {
      const tr = node("tr");
      for (const [cls, value, href, hover] of cells(item)) {
        const td = node("td", cls);
        if (hover) td.title = hover;
        if (href && safeHref(href)) {
          const a = node("a", null, value);
          a.href = href;
          td.append(a);
        } else if (value instanceof Node) td.append(value);
        else td.textContent = value;
        tr.append(td);
      }
      table.append(tr);
    }
    host.append(table);
  };

  // A tile with nothing in it is the common case on a box that has just been
  // installed, and "nothing here" leaves the reader stuck. Every empty state
  // says what would fill it and names the one command that does, run from
  // the composition checkout (~/.local/share/pronis/root links to it).
  const hint = (host, why, cmd) => {
    const p = node("p", "empty");
    p.append(document.createTextNode(why));
    if (cmd) p.append(" ", node("code", null, cmd));
    host.append(p);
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
    // Each part's verbatim probe output is a hover, not a column: fifteen
    // lines of raw HTTP made this the widest thing on the page and buried the
    // one number that matters, which is how many of them are up.
    fill("board-system", snap.doctor, (host, d) => {
      host.append(node("p", "lede", `${d.up} of ${d.total} up, checked ${ago(d.generated)} ago`));
      rows(host, d.parts, (p) => [
        ["k", p.name, null, p.output || ""],
        [`v st-${p.status}`, p.wired ? p.status : `${p.status} (unwired)`, null, p.output || ""],
        ["d", ""],
      ]);
    });

    fill("board-components", snap.components, (host, c) => {
      rows(host, c.components, (x) => [["k", x.repo], ["v", x.port || "—"], ["d", x.contract]]);
    });

    // -- memory: the kinds of it, then what has been read into them --------
    // Every tier is listed whether or not it holds anything. Two of them are
    // designed and not yet connected, and that is the fact worth showing: an
    // unwired tier is a decision waiting, not an empty database.
    fill("board-memory", snap.memory, (host, m) => {
      const live = m.tiers.filter((t) => t.wired).length;
      host.append(node("p", "lede", `${live} of ${m.tiers.length} kinds of memory wired`));
      // A tier with a store on disk opens on the desktop: the memoryfield in
      // Obsidian, the others' folders in the file manager (memory_open.py). By
      // event, like a vault note, since this file has no socket of its own.
      const tierCell = (t) => {
        if (!t.store?.startsWith("/")) return t.tier;
        const a = node("a", "note-link", t.tier);
        a.href = "#";
        a.title = `Open ${t.store}`;
        a.onclick = (e) => {
          e.preventDefault();
          document.dispatchEvent(new CustomEvent("pronis:memory-open", { detail: { tier: t.tier } }));
        };
        return a;
      };
      rows(host, m.tiers, (t) => [
        ["k", tierCell(t), null, t.holds],
        ["v", t.wired ? (t.count === null ? "—" : `${t.count} ${t.unit}`) : "not wired"],
        ["d", t.holds],
      ]);
      for (const t of m.tiers.filter((x) => !x.wired && x.enable)) {
        hint(host, `${t.tier} — ${t.without}`, t.enable);
      }
      if (m.staged) {
        host.append(node("p", "lede",
          `${m.staged} write${m.staged === 1 ? "" : "s"} staged for you to approve`));
      }
      // The gate itself, from memory/memory_policy.py: what a write must be
      // able to say about its own origin before it can become an instruction.
      host.append(node("p", "empty",
        `Only ${m.policy.provenance[0]} writes may become ${m.policy.instruction_grade.join(", ")}; `
        + `everything else is staged.`));
    });

    fill("board-knowledge", snap.knowledge, (host, k) => {
      if (k.chunks === 0) {
        hint(host, "Nothing has been read into the knowledge store yet. Indexing the system's own docs is the first thing it learns.",
             "machine/system/system_map.py index");
        return;
      }
      host.append(node("p", "lede",
        `${k.chunks} chunks read, ${k.facts} facts distilled from them`));
      rows(host, k.by_source, (s) => [["k", s.source], ["v", s.chunks], ["d", ""]]);
      host.append(node("h3", null, "Newest"));
      rows(host, k.recent, (r) => [["k", r.source], ["d", r.title], ["v", r.at || ""]]);
    });

    fill("board-agents", snap.agents, (host, a) => {
      if (!a.agents.length) {
        hint(host, "No managed agent is registered. These are the agents the engine runs on your behalf, and the box works without one.",
             "engine/.venv/bin/jarvis agents list");
      }
      rows(host, a.agents, (x) => [["k", x.name], ["v", ""], ["d", x.id]]);
      rows(host, Object.entries(a.counts), ([t, n]) => [["k", t], ["v", n ?? "—"], ["d", ""]]);
    });

    // History lists the sessions; this says how much each agent has kept.
    aside("board-sessions", snap.sessions, (s) => s.stores.map((x) =>
      `${x.agent} ${x.sessions} session${x.sessions === 1 ? "" : "s"} · `
      + `${x.projects} project${x.projects === 1 ? "" : "s"} · ${x.megabytes} MB`
      + (x.last ? ` · last ${ago(x.last)} ago` : "")).join("\n"));

    // Both machines, where a figure answers a question about the owner rather
    // than about a box: his day and his spend are the sum of every box
    // he worked on, and a machine that has not reported today is named as
    // stale rather than added in (observe.py's `boxes`).
    const acrossBoxes = (host, pick) => {
      const both = snap.boxes;
      if (!both || both.hosts.length < 2) return;
      const split = both.hosts
        .map((h) => `${h.host} ${pick(h) ?? "—"}${h.stale ? ` (stale, ${h.day || "never"})` : ""}`)
        .join(" · ");
      host.append(node("p", "lede", `both machines: ${pick(both.totals)} — ${split}`));
    };

    // -- the day: where the hours went, and what moved in the vault --------
    fill("board-activity", snap.activity, (host, a) => {
      acrossBoxes(host, (x) => `${x.tracked_hours}h`);
      if (!a.top?.length) {
        // The tile reads ActivityWatch's own server, not the senses adapter (an optional addon), so no unit of ours starts it.
        hint(host, "No window activity recorded. ActivityWatch is what the box reads the day from; nothing here means it is not running or has no events yet.");
        return;
      }
      host.append(node("p", "lede", `${a.tracked_hours} of the last ${a.window_hours} hours tracked`));
      rows(host, a.top, (x) => [["k", x.app], ["v", `${x.minutes}m`], ["d", ""]]);
    });

    // A note opens in the page, in the reader — clicking a line on a dashboard
    // should not throw a second application over the dashboard. The
    // `obsidian://` URI stays as the second click, for editing, and it is also
    // the fallback: this file is rendered with no socket of its own, so it
    // asks by event and app.js does the reading (see reader.js).
    fill("board-vault", snap.vault, (host, v) => {
      host.append(node("p", "lede", `${v.notes} notes in ${v.vault} — click one to read it here`));
      const open = (note, href) => (e) => {
        e.preventDefault();
        document.dispatchEvent(new CustomEvent("pronis:note", { detail: { path: note, title: note } }));
      };
      const noteCell = (x) => {
        const a = node("a", "note-link", x.note);
        if (safeHref(x.href)) a.href = x.href;
        a.onclick = open(x.note, x.href);
        return a;
      };
      if (v.pinned?.length) {
        rows(host, v.pinned, (x) => [["k", "read"], ["d", noteCell(x)], ["v", ""]]);
      }
      host.append(node("h3", null, "Recently changed"));
      rows(host, v.recent, (x) => [["k", ago(x.at)], ["d", noteCell(x)], ["v", ""]]);
    });

    // -- the surface's own log: what the page did before anyone opened it ---
    // "beyond poll" is the number that matters: the gateway writes a budget
    // delta every 30s whether or not anything happened, so a run with hundreds
    // of events and none beyond the poll was up and unused.
    fill("board-surface", snap.surface, (host, s) => {
      if (!s.runs.length) {
        hint(host, "The gateway has never run. It is the socket this page talks to; the board still reads without it.",
             "systemctl --user start pronis-gateway.service");
        return;
      }
      rows(host, s.runs, (r) => [
        ["k", ago(r.at)],
        ["v", `${r.beyond_poll} of ${r.events}`],
        ["d", r.minutes === null ? "" : `beyond the poll, over ${r.minutes}m`],
      ]);
    });

    // -- trail: what was built, and what the engine caught ------------------
    fill("board-work", snap.work, (host, w) => {
      rows(host, w.entries, (e) => [["k", e.date], ["v", e.lane], ["d", e.title]]);
    });

    // -- coming in: the ingest queue, counted and never opened --------------
    // Source, kind and taint only. A payload is a path into the private vault,
    // so the payload is the content; observe.py never reads that column. The
    // senses table under this line is each decision; the line is the whole queue.
    const tally = (xs) => xs.map((x) => `${x.name} ${x.events}`).join(", ");
    aside("board-senses", snap.senses, (s) => s.events === 0 ? "" : [
      s.pending === 0 ? `${s.events} events in, all handled` : `${s.events} events in, ${s.pending} waiting`,
      `source ${tally(s.by_source)}`, `kind ${tally(s.by_kind)}`, `trust ${tally(s.by_taint)}`,
    ].join(" · "));

    // -- thinking: what would answer, before anything asks it ---------------
    // First tile of the band on purpose: every number below it is a cost of
    // running this file, and on a fresh box this is the one thing missing.
    fill("board-model", snap.model, (host, m) => {
      if (!m.present) {
        hint(host, `No model on disk. The unit is set to serve ${m.model}, which is not there yet.`,
             "machine/install/model-backend.sh --dry-run");
        if (m.beside.length) {
          host.append(node("h3", null, "Already in that directory"));
          const files = node("div", "beside-files");
          for (const f of m.beside) { const c = node("span", "beside-file", f); c.title = f; files.append(c); }
          host.append(files);
        }
        return;
      }
      // One line: the models beside it are listed, one row each, under "What each model may do".
      const lede = node("p", "lede", `This computer: ${m.model} — ${m.gigabytes} GB, ${m.context_tokens} token window`);
      lede.title = "the token window is raised in pronis-llama-server.service";
      host.append(lede);
      if (!m.server_present) {
        hint(host, "The model is there but llama-server is not.",
             "machine/install/model-backend.sh");
      }
    });

    // -- thinking: every model call the engine traced, and what it cost ------
    fill("board-traces", snap.traces, (host, t) => {
      if (t.traces === 0) {
        hint(host, "Nothing has asked the model anything yet. The smoke test runs one call end to end, through the proxy, and shows up here.",
             "machine/doctor/smoke");
        return;
      }
      host.append(node("p", "lede",
        `${t.traces} calls · ${t.tokens} tokens · ${t.median_seconds}s median`));
      rows(host, t.recent, (r) => [
        ["k", ago(r.at)],
        ["v", r.seconds === null ? "—" : `${r.seconds}s`],
        ["d", r.query, null, `${r.agent} · ${r.model} · ${r.engine} · ${r.tokens} tokens`],
      ]);
    });

    // The trust panel counts the day's tokens from the gateway; only the
    // snapshot knows where they ran.
    aside("trust-split", snap.context, (c) => {
      const both = snap.boxes?.hosts.length > 1
        ? ` · both machines ${snap.boxes.totals.tokens_spent.toLocaleString("en-US")} tokens` : "";
      return `local ${c.local_tokens.toLocaleString("en-US")} tokens in ${c.local_calls} calls · `
        + `cloud ${c.cloud_tokens.toLocaleString("en-US")} tokens in ${c.cloud_calls} calls today${both}`;
    });

    // Only channels a person types on are quoted. An ingest channel's
    // "message" is the vault payload itself, so it is counted and left closed.
    fill("board-conversation", snap.conversation, (host, c) => {
      host.append(node("p", "lede",
        `${c.messages} turns across ${c.sessions} sessions`));
      rows(host, c.by_channel, (x) => [
        ["k", x.channel],
        ["v", x.messages],
        ["d", x.quotable ? "" : "machine traffic, not shown"],
      ]);
      host.append(node("h3", null, "Last said"));
      if (c.recent.length) {
        rows(host, c.recent, (m) => [["k", m.role], ["d", m.text], ["v", ago(m.at)]]);
      } else {
        hint(host, "Nothing yet on a channel a person types on — every turn so far came from ingest.",
             'env LLAMACPP_API_KEY="$(cat ~/.config/pronis/token)" engine/.venv/bin/jarvis ask "hello"');
      }
    });

    fill("board-security", snap.security, (host, s) => {
      if (s.events === 0) {
        hint(host, "Nothing has tripped the audit trail. That is the intended state, not a missing feed — the engine writes here only when a rule fires.");
        return;
      }
      host.append(node("p", "lede", `${s.events} events on the engine\u2019s audit trail`));
      rows(host, s.by_type, (x) => [["k", x.event], ["v", x.count], ["d", ""]]);
      if (s.recent?.[0]) {
        host.append(node("p", "lede", `latest ${ago(s.recent[0].at)} ago · ${s.recent[0].action}`));
      }
    });
  }

  async function poll() {
    try {
      const res = await fetch(SRC, { cache: "no-store", headers: { "x-pronis-token": token() } });
      if (!res.ok) throw new Error(`${res.status} ${SRC}`);
      render(await res.json());
    } catch (err) {
      const stamp = $("board-stamp");
      if (stamp) stamp.textContent = `no snapshot (${err.message})`;
      // Every tile says why, rather than sitting empty and looking like "nothing here".
      for (const id of ["system", "components", "memory", "knowledge", "agents",
                        "activity", "vault", "work", "security",
                        "traces", "conversation", "model"]) {
        fill(`board-${id}`, { error: "No snapshot yet. Run background/observe.py in the composition." }, () => {});
      }
    }
  }

  poll();
  setInterval(poll, EVERY_MS);
})();

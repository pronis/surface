/* What the classic scripts draw or listen for. snapshot.js (the board), terminal.js, layout.js and
   edit.js are plain scripts that run before any module, so they can neither import `Panel` nor
   `seam`; this module claims their sections and takes their frames, and hands each frame over as
   an event on `document`, the way `pronis:note` already crosses the other way. */

import { Panel } from "./panel.js";
import { seam } from "./seam.js";

// snapshot.js fills the board's sections by id, and terminal.js drives its tabs: neither asks the
// gateway through a Panel, so each only claims its section.
for (const id of ["system", "day", "composition", "gateway", "model", "calls", "thread", "memory",
  "knowledge", "vault", "managed", "trail", "audit", "terminal"]) new Panel(id, { refresh: () => {} });

// layout.js holds the document and every placement decision; the socket is app.js's. The answer
// crosses between them as an event rather than as a second connection of its own.
const layoutAnswer = (name) => (value) => document.dispatchEvent(
  new CustomEvent("pronis:layout-answer", { detail: { name, value } }));
seam.socket.on("layout.read", layoutAnswer("layout.read"));
seam.socket.on("layout.saved", layoutAnswer("layout.saved"));

// The terminal heading's self-compact switch (terminal.js): its answer comes back as `pronis:compact`.
seam.socket.on("compact.state", (value) => document.dispatchEvent(new CustomEvent("pronis:compact", { detail: value })));

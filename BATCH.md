# Batch reports — hai-surface

One section per conductor batch: what landed, what is still unproven, what the
next lane may build on, and what waits on the owner. Commit hashes are the
evidence; `PROGRESS.md` carries the per-task detail.

## Batch 1 — the surface lane (2026-09-03)

### What landed

| Commit | What |
| --- | --- |
| `b9ab968` | The AG-UI gateway sidecar on `:18700`: OpenJarvis bus + chat translated to AG-UI, token-gated WebSocket, snapshot-first (never a replay) on every connect. |
| `e7621d8` | Approvals reach the gateway through a `poll`/`bus` source flag (`poll` default, because the engine's bridge does not forward approval events yet); answers leave as a plain REST POST, never as an AG-UI event. |
| `2ee210d` | The cockpit page — activity stream, run ledger, impaired strip, approval cards — one static page, no build step, no dependency. |
| `0b5a892` | The code-built layered avatar body: one canvas, procedural face, visemes, cues, state effects. |
| `071fd31` | One shared event module (`avatar/state.js`) driving both bodies, with the Rive body's mouth composited over it and the blob face as its fallback. |
| `511b143` | Spec 2's ingest contract rendered as a cockpit senses feed, integrated over the wire shape only — nothing imports `hai-senses`. |
| `c1f0c0b` | The always-on avatar window: GTK3 + WebKit2 on X11, undecorated, keep-above, anchored to a monitor's work area. |
| `a39a868` | A2UI generative panels (`CUSTOM a2ui.panel`) rendered through a client-side component catalog. |
| `fa924e4` | R8 accountability: a SQLite session log of every model-visible event, and a replay view that scrubs a past session in the cockpit. |
| this commit | `integration/` — the whole batch graded end to end in one browser, and this report. |

The batch gate is `./.conductor-check`: every executable `check.sh` in the tree
through `chrome-headless-shell` first, then `uv sync --locked`, `ruff` and
`pytest`. It is green, and each earlier task's own observable was re-run after
every later commit (63 tests, five browser checks).

`integration/check.sh` is the batch's end-to-end grade and the one check that
runs the shipped sidecar rather than a piece of it: the real
`hai_surface.__main__.run` — its own bus client, approvals poll and REST answer
— against a fake OpenJarvis, with the cockpit, the face and an A2UI panel driven
over CDP on the far side, an Approve click round-tripping through the gateway to
the fake approvals endpoint, and a 100 KB screenshot proving the page painted.

### What stays unverified, and why

- **The native window is not graded in a task sandbox.** `window/check.sh` needs
  an X server, and no X server can start there — X wants `/tmp` for its lock and
  socket, and `/tmp` is read-only. The check `SKIP`s rather than failing every
  later task, so the window's evidence is the one manual `xvfb-run` run recorded
  under `c1f0c0b`, not a standing check. Its anchoring math has 6 unit tests that
  do run. Wayland (`gtk-layer-shell`) is documented, not built.
- **Everything upstream of the gateway is a fake.** No task in this batch ever
  spoke to a running OpenJarvis: the bus frames, the approvals REST, the senses
  payload and the A2UI panel are all fixtures built to the frozen specs. The
  contracts are what is tested; the wiring to the real engine is not.
- **The senses feed and the A2UI panel stand in for lanes that have not landed.**
  `hai-senses` has no implementation, and R3 (the research operator) does not
  exist, so their payload shapes come from Spec 2 and Spec 5 rather than from
  their code.
- **The Rive body is a stand-in.** The authored `.riv` is the owner's to export;
  what ships is an MIT placeholder plus the vendored lip-sync mouth, with the
  contract in `avatar/rive/README.md`.
- **No load, no soak, no multi-client run.** The gateway's overflow path
  (resnapshot rather than replay) has unit tests, never a real slow client.

### What later batches may rely on

- **The AG-UI stream on `:18700`** is the only surface contract: token in the
  first frame (or a bearer header), `STATE_SNAPSHOT` + `MESSAGES_SNAPSHOT` on
  every connect, per-thread `seq` numbering, and `CUSTOM` events named
  `sense.message`, `a2ui.panel`, `approval.requested` / `approval.resolved`,
  `session.list` / `session.replay`.
- **Approval answers are REST**, `POST /v1/approvals/{id}/approve|deny`, made by
  the gateway on the client's behalf. Nothing else should invent an approval
  event type.
- **The avatar contract** — `setAvatarState` / `fireCue` / `setViseme` /
  `setGaze` plus `window.__avatar` diagnostics — is shared by both bodies and by
  the native window, so the voice lane can drive visemes without knowing which
  body is loaded.
- **The session log** (`hai_surface/sessionlog.py`) is the accountability record
  R8 asks for: append-only, size-capped, replayable in the exact order a live
  client saw.
- **`integration/selftest.py` is the seam to extend**: point it at a real engine
  by dropping the fake `Engine` handler, and the rest of the harness stands.

### Decisions only the owner can take

- **The authored Rive body.** Nothing else in the lane can produce the `.riv`;
  until it exists the cockpit and the window show the procedural blob face.
- **Whether the window ships on X11 only.** The Wayland path needs
  `gtk-layer-shell` and a different anchoring story; nobody has said which
  session he actually runs the surface in.
- **The first run against a live OpenJarvis.** It needs the shared token file and
  a running engine, neither of which a task may touch.
- **Whether `bus` becomes the approvals default.** That waits on the engine's
  bridge forwarding approval events; the flag is already there.

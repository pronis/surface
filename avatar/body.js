// avatar/body.js — the code-built default avatar body: a dark orb inside a
// state-coloured glowing ring, reproducing the nexus prototype's look
// (nexus/core/frontend/src/components/HAIAvatar.tsx — ring colour/animation
// per state, dark canvas orb, state label) entirely on one canvas raster.
// A single raster (rather than nexus's CSS ring + label siblings) scales
// identically across every host this body is embedded in — the cockpit's
// 34px header badge and the standalone 320px window both just resize the
// same canvas — with no per-host DOM to keep in sync.
// Same contract as rive/index.html: setAvatarState/fireCue/setViseme/
// setGaze, and window.__avatar diagnostics.
(function () {
  "use strict";
  // The raster is the host page's own: the standalone dock crops it to the
  // ring plus its glow (320x256), the cockpit keeps a square badge. Read, not
  // fixed, because the orb is centred in whatever it is given — the state label
  // is a DOM element beside the microphone now (avatar/index.html's #status),
  // not a line painted under the orb, and the strip that line used to sit in
  // was empty pixels between the face and whatever the dock says next.
  let W = 320, H = 320, CX = W / 2, CY = H / 2;
  const ORB_R = 86, RING_R = ORB_R + 16, RING_W = 7;
  const STATES = ["idle", "listening", "thinking", "speaking", "working"];
  const CUES = ["success", "uncertainty", "warning"];
  const CUE_MS = 1200;

  // Colour + motion per state, lifted from nexus's ringColor/ringAnimation
  // tables: idle/listening teal, thinking violet, speaking amber, both
  // pulsing; working reuses nexus's "acting" entry (amber, fast spin) since
  // this contract's "working" is that state under a different name.
  const RING = {
    idle:      { color: "0,229,204",  alpha: [0.20, 0.45], period: 4.0, spin: false },
    listening: { color: "0,229,204",  alpha: [0.55, 1.00], period: 0.8, spin: false },
    thinking:  { color: "139,92,246", alpha: [0.75, 0.85], period: 2.0, spin: true },
    speaking:  { color: "245,158,11", alpha: [0.55, 1.00], period: 0.6, spin: false },
    working:   { color: "245,158,11", alpha: [0.75, 0.85], period: 0.5, spin: true },
  };
  // A cue is a 1.2s ring override, same three names as the Rive body's
  // triggers; warning is nexus's own red, success/uncertainty extend its
  // table the same way (pulse, distinct colour) since nexus has no cues.
  const CUE_RING = {
    success:     { color: "74,222,128", alpha: [0.55, 1.00], period: 0.6, spin: false },
    uncertainty: { color: "96,165,250", alpha: [0.55, 1.00], period: 0.6, spin: false },
    warning:     { color: "239,68,68",  alpha: [0.70, 1.00], period: 0.5, spin: false },
  };

  // Index = Rive lip-sync numViseme (mouth.json's 15-entry list). No mouth is
  // drawn (the orb has no face), but the "openness" of the current viseme
  // still drives a speaking-only brightness pulse, so speech reads as live
  // even before the authored body brings a real mouth.
  const VISEME_OPEN = [0.10, 0.06, 0.55, 0.35, 0.20, 0.45, 0.30, 0.30, 0.15, 0.20, 0.25, 0.10, 0.08, 0.30, 0.18];
  const BABBLE = [0, 2, 5, 6, 9, 0, 3, 11, 0];
  const BABBLE_STEP_MS = 180;
  // No live viseme call for this long while speaking -> assume no stream, babble.
  const BABBLE_GRACE_MS = 400;

  const diag = (window.__avatar = {
    ready: false, error: null, frames: 0, state: "idle", viseme: 0, cue: null, fallback: true,
  });

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // An embedding page names its own elements: the Rive page loads this body
  // into its fallback slot and keeps #out for its own diagnostics.
  const SELF = document.currentScript;
  const CANVAS_ID = (SELF && SELF.dataset.canvas) || "avatar-canvas";
  const OUT_ID = SELF && SELF.dataset.out !== undefined ? SELF.dataset.out : "out";

  let canvas, ctx, outEl;
  let state = "idle";
  let viseme = 0;
  let cueName = null, cueEndsAt = 0;
  let gaze = { x: 0, y: 0 };
  let lastVisemeAt = 0;
  let babbleIdx = 0, babbleAt = 0;
  let lastTs = null, visibleT = 0;

  window.setAvatarState = function setAvatarState(name) {
    if (STATES.indexOf(name) === -1) { diag.error = "unknown state " + name; return; }
    state = name;
    // The label is the host page's own element where it has one (the standalone
    // dock does; the cockpit keeps its own badge and names it differently), so
    // it sits on a line with the dock's controls instead of inside the raster.
    const label = document.getElementById("state-label");
    if (label) label.textContent = name.toUpperCase();
  };

  window.fireCue = function fireCue(name) {
    if (CUES.indexOf(name) === -1) { diag.error = "unknown cue " + name; return; }
    cueName = name;
    cueEndsAt = (lastTs || performance.now()) + CUE_MS;
  };

  window.setViseme = function setViseme(n) {
    viseme = clamp(Math.round(n), 0, 14);
    lastVisemeAt = lastTs || performance.now();
  };

  window.setGaze = function setGaze(x, y) {
    gaze.x = clamp(Number(x) || 0, -1, 1);
    gaze.y = clamp(Number(y) || 0, -1, 1);
  };

  function report() {
    diag.state = state;
    diag.viseme = viseme;
    diag.cue = cueName;
    if (outEl) outEl.textContent = JSON.stringify(diag);
  }

  function currentViseme() {
    if (state !== "speaking") return 0;
    const now = lastTs || 0;
    if (now - lastVisemeAt <= BABBLE_GRACE_MS) return viseme;
    if (now - babbleAt > BABBLE_STEP_MS) {
      babbleAt = now;
      babbleIdx = (babbleIdx + 1) % BABBLE.length;
    }
    return BABBLE[babbleIdx];
  }

  // -- layers: orb, ring -------------------------------------------------

  function drawOrb(vT) {
    const breathe = 1 + 0.015 * Math.sin(vT * 2 * Math.PI * 0.25);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(breathe, breathe);
    ctx.translate(-CX, -CY);

    const body = ctx.createRadialGradient(CX - 20, CY - 30, 6, CX, CY, ORB_R);
    body.addColorStop(0, "#141c24");
    body.addColorStop(1, "#05070a");
    ctx.beginPath();
    ctx.arc(CX, CY, ORB_R, 0, Math.PI * 2);
    ctx.fillStyle = body;
    ctx.fill();

    // Specular highlight: follows gaze, brightens with speech openness —
    // the closest thing to a "mouth" this face has. `viseme` is written back
    // here (not just read) so a scripted babble reports its progress the
    // same way a live setViseme() stream would, with nothing else to poll.
    const v = state === "speaking" ? currentViseme() : 0;
    viseme = v;
    const speakBoost = state === "speaking" ? 0.15 + 0.5 * (VISEME_OPEN[v] || 0.1) : 0;
    const hx = CX - 26 + gaze.x * 16, hy = CY - 34 + gaze.y * 12;
    const hr = ORB_R * 0.55 + speakBoost * 30;
    ctx.beginPath();
    ctx.arc(CX, CY, ORB_R, 0, Math.PI * 2);
    ctx.clip();
    const hi = ctx.createRadialGradient(hx, hy, 0, hx, hy, hr);
    hi.addColorStop(0, `rgba(120,170,200,${(0.20 + speakBoost).toFixed(2)})`);
    hi.addColorStop(1, "rgba(120,170,200,0)");
    ctx.fillStyle = hi;
    ctx.fillRect(0, 0, W, H);
    ctx.restore();
  }

  function ringSpec() {
    return (cueName && CUE_RING[cueName]) || RING[state];
  }

  function drawRing(t) {
    const spec = ringSpec();
    const phase = (t % spec.period) / spec.period;
    const wave = 0.5 - 0.5 * Math.cos(phase * 2 * Math.PI);
    const alpha = spec.alpha[0] + (spec.alpha[1] - spec.alpha[0]) * wave;

    if (!spec.spin) {
      ctx.save();
      ctx.shadowColor = `rgba(${spec.color},${alpha})`;
      ctx.shadowBlur = 22;
      ctx.strokeStyle = `rgba(${spec.color},${alpha})`;
      ctx.lineWidth = RING_W;
      ctx.beginPath();
      ctx.arc(CX, CY, RING_R, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
      return;
    }

    // Spin states (thinking/working): a faint full ring plus a brighter arc
    // sweeping around it once every `period` seconds.
    ctx.save();
    ctx.strokeStyle = `rgba(${spec.color},0.18)`;
    ctx.lineWidth = RING_W;
    ctx.beginPath();
    ctx.arc(CX, CY, RING_R, 0, Math.PI * 2);
    ctx.stroke();
    const start = (t / spec.period) * Math.PI * 2;
    ctx.shadowColor = `rgba(${spec.color},${spec.alpha[0]})`;
    ctx.shadowBlur = 22;
    ctx.strokeStyle = `rgba(${spec.color},${spec.alpha[0]})`;
    ctx.beginPath();
    ctx.arc(CX, CY, RING_R, start, start + Math.PI * 0.6);
    ctx.stroke();
    ctx.restore();
  }

  function draw(ts, vT) {
    ctx.clearRect(0, 0, W, H);
    drawRing(ts / 1000);
    drawOrb(vT);
  }

  // A timer, not requestAnimationFrame: chrome-headless-shell's --dump-dom
  // (used offline by check.sh, under --virtual-time-budget) never pumps rAF
  // with no compositor consumer, so a rAF-driven loop reports frames:0 and
  // never advances there. setInterval runs under virtual time the same as
  // in a real foregrounded tab, just not vsync-aligned.
  const TICK_MS = 16;

  function loop() {
    const ts = performance.now();
    if (lastTs === null) lastTs = ts;
    const dt = (ts - lastTs) / 1000;
    lastTs = ts;
    if (!document.hidden) visibleT += dt;

    if (cueName && ts >= cueEndsAt) cueName = null;

    draw(ts, visibleT);
    diag.frames++;
    report();
  }

  function init() {
    canvas = document.getElementById(CANVAS_ID);
    if (!canvas) { diag.error = "no #" + CANVAS_ID + " element"; return; }
    outEl = OUT_ID ? document.getElementById(OUT_ID) : null;
    ctx = canvas.getContext("2d");
    W = canvas.width; H = canvas.height; CX = W / 2; CY = H / 2;

    diag.ready = true;
    setInterval(loop, TICK_MS);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();

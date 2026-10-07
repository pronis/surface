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
  // Read on every frame, not cached: the cockpit's #head-theme (app.js)
  // flips the <html> attribute live, with no reload, so the orb it draws in
  // its own header badge has to notice on the very next repaint. The ring's
  // own hues (RING/CUE_RING below) stay fixed regardless — they are the
  // state vocabulary, not decoration.
  function isLight() { return document.documentElement.dataset.theme === "light-blue"; }
  const STATES = ["idle", "listening", "thinking", "research", "speaking", "working"];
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
    // Working is the state the orb sits in longest with nobody watching the
    // cockpit, so it is the calmest of the spin states: a slow sweep, a short
    // arc, and a base ring bright enough that the arc barely stands out of it.
    working:   { color: "245,158,11", alpha: [0.75, 0.85], period: 3.2, spin: true, arc: 0.3, base: 0.5 },
    // Research is minutes of reading, not a turn: its own blue, and the
    // slowest spin on the table, so a glance tells it from thinking.
    research:  { color: "56,189,248", alpha: [0.45, 0.80], period: 3.0, spin: true },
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
  let labelRing = null;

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
    // The clock now, not lastTs: the last frame can be hundreds of ms old (a
    // script load, a hidden window ticking every 250 ms), and anchoring there
    // cut the cue short by that much.
    cueEndsAt = performance.now() + CUE_MS;
  };

  window.setViseme = function setViseme(n) {
    viseme = clamp(Math.round(n), 0, 14);
    lastVisemeAt = performance.now();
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

  // Shared by the orb and the face drawn on it: both ride the same breath,
  // so the eyes never drift off the sphere they are painted on.
  const breathe = (vT) => 1 + 0.015 * Math.sin(vT * 2 * Math.PI * 0.25);

  function drawOrb(vT) {
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(breathe(vT), breathe(vT));
    ctx.translate(-CX, -CY);

    const light = isLight();
    const body = ctx.createRadialGradient(CX - 20, CY - 30, 6, CX, CY, ORB_R);
    if (light) {
      body.addColorStop(0, "#eef6fd");
      body.addColorStop(1, "#a9c9e6");
    } else {
      body.addColorStop(0, "#141c24");
      body.addColorStop(1, "#05070a");
    }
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
    // Dark orb needs the highlight to brighten it; the light orb already
    // reads pale, so the same rgba there would just wash it out flatter —
    // it darkens gently towards the rim instead, off the same centre.
    const hi = ctx.createRadialGradient(hx, hy, 0, hx, hy, hr);
    if (light) {
      hi.addColorStop(0, `rgba(255,255,255,${(0.35 + speakBoost).toFixed(2)})`);
      hi.addColorStop(1, "rgba(255,255,255,0)");
    } else {
      hi.addColorStop(0, `rgba(120,170,200,${(0.20 + speakBoost).toFixed(2)})`);
      hi.addColorStop(1, "rgba(120,170,200,0)");
    }
    ctx.fillStyle = hi;
    ctx.fillRect(0, 0, W, H);
    ctx.restore();
  }

  // -- layer: face -------------------------------------------------------
  // The v0.3 prototype's drawn face — a pair of glowing eyes that blink and
  // a mouth that is a different shape in every state — is a stand-in until
  // the Rive body is authored, and the fallback once it is. Geometry lifted
  // from that page's avatar SVG (nexus/docs/"HAI OS.html", `.avatar-svg`, a
  // 72-unit viewBox whose orb is r=31) and scaled onto this raster by one
  // factor, so the whole face tracks ORB_R.
  const S = ORB_R / 31;
  const EYE_DX = 11.5 * S, EYE_DY = -1 * S, EYE_RX = 6 * S, EYE_RY = 4 * S;
  const HALO_RX = 7.5 * S, HALO_RY = 5.5 * S;
  const MOUTH_Y = 14.5 * S;   // SVG y≈50.5 measured off the orb centre (36)
  // Solid eyes, no pupil to move, so `setGaze` slides the pair instead.
  const GAZE_PX = 4 * S;
  const BLINK_PERIOD = 5.5;   // the SVG's own `ry` keyTimes, pinched at .82

  function blinkScale(t) {
    const p = (t % BLINK_PERIOD) / BLINK_PERIOD;
    if (p < 0.72 || p > 0.92) return 1;
    const k = 1 - Math.abs(p - 0.82) / 0.10;   // 0 at the edges, 1 at the pinch
    return 1 - 0.94 * k;
  }

  function ellipse(x, y, rx, ry, fill) {
    ctx.beginPath();
    ctx.ellipse(x, y, rx, Math.max(ry, 0.4), 0, 0, Math.PI * 2);
    ctx.fillStyle = fill;
    ctx.fill();
  }

  // Mouths, one per state, all in the ring's current colour: a flat line when
  // idle, an arc while listening, three bouncing dots while thinking, working
  // or researching, and bars driven by the live viseme while speaking — the same
  // openness the highlight uses, so a viseme stream and the scripted babble
  // both read as speech.
  function drawMouth(rgb, t, open) {
    const y = CY + MOUTH_Y;
    ctx.save();
    ctx.lineCap = "round";
    if (state === "idle") {
      ctx.strokeStyle = `rgba(${rgb},0.32)`;
      ctx.lineWidth = 1.5 * S;
      ctx.beginPath();
      ctx.moveTo(CX - 6 * S, y);
      ctx.lineTo(CX + 6 * S, y);
      ctx.stroke();
    } else if (state === "listening") {
      ctx.strokeStyle = `rgba(${rgb},0.6)`;
      ctx.lineWidth = 1.8 * S;
      ctx.beginPath();
      ctx.moveTo(CX - 9 * S, y - 0.5 * S);
      ctx.quadraticCurveTo(CX, y + 6.5 * S, CX + 9 * S, y - 0.5 * S);
      ctx.stroke();
    } else if (state === "thinking" || state === "working" || state === "research") {
      // Anything but `speaking` has to be named here: the last branch is the
      // viseme bars, and an unnamed state would draw a mouth talking.
      const period = state === "working" ? 2.4 : state === "research" ? 1.8 : 1.2;
      for (let i = 0; i < 3; i++) {
        const ph = ((t + i * period / 6) % period) / period;
        // Up and down over the first half of the period, resting the second.
        const hop = ph < 0.5 ? -4 * S * Math.sin(ph * 2 * Math.PI) : 0;
        ellipse(CX + (i - 1) * 7 * S, y + hop, 2 * S, 2 * S, `rgba(${rgb},0.8)`);
      }
    } else {
      // speaking: five bars, tallest in the middle, scaled by how open the
      // current viseme is and wobbling so no two bars move together.
      // A floor as well as a scale: the quietest viseme still has to read as
      // bars and not as the thinking dots one row down.
      const amp = 7 * S + 11 * S * open;
      for (let i = 0; i < 5; i++) {
        const shape = [0.55, 0.85, 1, 0.8, 0.5][i];
        const wob = 0.65 + 0.35 * Math.sin(t * 7 + i * 1.7);
        const h = Math.max(2.5 * S, amp * shape * wob);
        const x = CX + (i - 2) * 5.5 * S - 1.5 * S;
        ctx.fillStyle = `rgba(${rgb},0.8)`;
        ctx.beginPath();
        ctx.roundRect(x, y + 1 * S - h / 2, 3 * S, h, 1.5 * S);
        ctx.fill();
      }
    }
    ctx.restore();
  }

  function drawFace(t, vT) {
    const rgb = ringSpec().color;
    const b = breathe(vT);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(b, b);
    ctx.translate(-CX, -CY);

    // The prototype's two faint inner circles: they read as the orb's own
    // depth behind the face rather than as anything anatomical.
    ctx.strokeStyle = `rgba(${rgb},0.14)`;
    ctx.lineWidth = 0.8 * S;
    for (const r of [23 * S, 15 * S]) {
      ctx.beginPath();
      ctx.arc(CX, CY, r, 0, Math.PI * 2);
      ctx.stroke();
    }

    const ey = CY + EYE_DY + gaze.y * GAZE_PX;
    const ry = EYE_RY * blinkScale(t);
    const lid = 0.55 + 0.45 * (0.5 - 0.5 * Math.cos((t % 3.2) / 3.2 * 2 * Math.PI));
    for (const side of [-1, 1]) {
      const ex = CX + side * EYE_DX + gaze.x * GAZE_PX;
      ellipse(ex, ey, HALO_RX, HALO_RY * blinkScale(t), `rgba(${rgb},0.10)`);
      ellipse(ex, ey, EYE_RX, ry, `rgba(${rgb},${lid.toFixed(2)})`);
    }

    drawMouth(rgb, t, VISEME_OPEN[viseme] || 0.1);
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

    // Spin states (thinking/working/research): a faint full ring plus a brighter arc
    // sweeping around it once every `period` seconds.
    ctx.save();
    ctx.strokeStyle = `rgba(${spec.color},${spec.base ?? 0.18})`;
    ctx.lineWidth = RING_W;
    ctx.beginPath();
    ctx.arc(CX, CY, RING_R, 0, Math.PI * 2);
    ctx.stroke();
    const start = (t / spec.period) * Math.PI * 2;
    ctx.shadowColor = `rgba(${spec.color},${spec.alpha[0]})`;
    ctx.shadowBlur = 22;
    ctx.strokeStyle = `rgba(${spec.color},${spec.alpha[0]})`;
    ctx.beginPath();
    ctx.arc(CX, CY, RING_R, start, start + Math.PI * (spec.arc ?? 0.6));
    ctx.stroke();
    ctx.restore();
  }

  function draw(ts, vT) {
    ctx.clearRect(0, 0, W, H);
    drawRing(ts / 1000);
    drawOrb(vT);
    // Last: the face sits on the orb it is painted on, over the highlight.
    drawFace(ts / 1000, vT);
  }

  // A timer, not requestAnimationFrame: chrome-headless-shell's --dump-dom
  // (used offline by check.sh, under --virtual-time-budget) never pumps rAF
  // with no compositor consumer, so a rAF-driven loop reports frames:0 and
  // never advances there. setTimeout runs under virtual time the same as
  // in a real foregrounded tab, just not vsync-aligned.
  // Idle is a slow pulse and a blink: 20 fps reads the same as 60 and costs a
  // third (the canvas is software-drawn with a 22px shadow blur, and the window
  // is always on screen). Hidden draws nothing at all.
  const TICK_MS = 16, IDLE_TICK_MS = 50, HIDDEN_TICK_MS = 250;

  function loop() {
    const ts = performance.now();
    if (lastTs === null) lastTs = ts;
    const dt = (ts - lastTs) / 1000;
    lastTs = ts;
    if (document.hidden) return;
    visibleT += dt;

    if (cueName && ts >= cueEndsAt) cueName = null;

    // The state label wears the ring's colour, a cue's included, so the state
    // reads at a glance; written only on a change, never once a frame.
    const ring = ringSpec().color;
    if (ring !== labelRing) {
      labelRing = ring;
      document.documentElement.style.setProperty("--ring", ring);
    }

    draw(ts, visibleT);
    diag.frames++;
    report();
  }

  function tick() {
    loop();
    setTimeout(tick, document.hidden ? HIDDEN_TICK_MS : state === "idle" && !cueName ? IDLE_TICK_MS : TICK_MS);
  }

  function init() {
    canvas = document.getElementById(CANVAS_ID);
    if (!canvas) { diag.error = "no #" + CANVAS_ID + " element"; return; }
    outEl = OUT_ID ? document.getElementById(OUT_ID) : null;
    ctx = canvas.getContext("2d");
    W = canvas.width; H = canvas.height; CX = W / 2; CY = H / 2;

    diag.ready = true;
    tick();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();

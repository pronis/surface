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
  const ORB_R = 86, RING_R = ORB_R + 16;
  // Which face this box draws (`face` in the window's window.json, handed to the page
  // as `window.haiFace`; `?face=` for a check). Unknown or unset is the classic one,
  // so a box that never chose keeps the look it had. The window menu's picker changes
  // it live through `window.haiSetFace`; every frame reads these three afresh.
  const FACES = ["classic", "axela", "lantern", "owl", "ape"];
  const QUERY_FACE = new URLSearchParams(location.search).get("face");
  let FACE, RING_W, GLOW;
  function setFace(name) {
    FACE = FACES.indexOf(name) !== -1 ? name : "classic";
    RING_W = FACE === "classic" ? 7 : 3.5;
    GLOW = FACE === "classic" ? 22 : 16;
    diag.face = FACE;
  }
  // Read on every frame, not cached: the cockpit's light/dark switch (header.js)
  // flips the <html> attribute live, with no reload, so the orb it draws in
  // its own header badge has to notice on the very next repaint. The ring's
  // own hues (RING/CUE_RING below) stay fixed regardless — they are the
  // state vocabulary, not decoration.
  function isLight() { return document.documentElement.dataset.mode === "light"; }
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
    ready: false, error: null, frames: 0, state: "idle", viseme: 0, cue: null, fallback: true, face: null,
  });
  setFace([window.haiFace, QUERY_FACE].find((f) => FACES.indexOf(f) !== -1));
  window.haiSetFace = setFace;

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // An embedding page names its own elements: the Rive page loads this body
  // into its fallback slot and keeps #out for its own diagnostics.
  const SELF = document.currentScript;
  const CANVAS_ID = (SELF && SELF.dataset.canvas) || "avatar-canvas";
  const OUT_ID = SELF && SELF.dataset.out !== undefined ? SELF.dataset.out : "out";
  // The cockpit's badge clips the raster to a circle, so the margin the standalone
  // window keeps for the glow is empty pixels there: it zooms in on the orb instead.
  const ZOOM = (SELF && Number(SELF.dataset.zoom)) || 1;

  let canvas, ctx, outEl;
  let state = "idle";
  let viseme = 0;
  let cueName = null, cueEndsAt = 0;
  let gaze = { x: 0, y: 0 };
  let lastVisemeAt = 0;
  let babbleIdx = 0, babbleAt = 0;
  let lastTs = null, visibleT = 0;
  let labelRing = null;
  let stateSince = 0;

  window.setAvatarState = function setAvatarState(name) {
    if (STATES.indexOf(name) === -1) { diag.error = "unknown state " + name; return; }
    if (name !== state) stateSince = performance.now();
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
    if (FACE === "lantern") { drawLanternOrb(vT); return; }
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(breathe(vT), breathe(vT));
    ctx.translate(-CX, -CY);

    const light = isLight();
    const body = ctx.createRadialGradient(CX - 20, CY - 30, 6, CX, CY, ORB_R);
    if (FACE === "ape") {
      // Black fur in both modes: the logo it comes from is black on white.
      body.addColorStop(0, light ? "#33313a" : "#24222b");
      body.addColorStop(1, "#060608");
    } else if (FACE === "owl") {
      // Lapis by night, marble by day: the product theme's own grounds.
      body.addColorStop(0, light ? "#fbf8f0" : "#1b2a58");
      body.addColorStop(1, light ? "#d8ccb2" : "#070b1a");
    } else if (light) {
      body.addColorStop(0, "#eef6fd");
      body.addColorStop(1, "#a9c9e6");
    } else {
      body.addColorStop(0, FACE === "classic" ? "#141c24" : "#1d1826");
      body.addColorStop(1, FACE === "classic" ? "#05070a" : "#08060c");
    }
    const outline = () => { if (FACE === "ape") furPath(vT); else { ctx.beginPath(); ctx.arc(CX, CY, ORB_R, 0, Math.PI * 2); } };
    outline();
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
    outline();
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
  // Five faces share the orb, the ring and the contract: `classic`, the v0.3
  // prototype's lamp eyes; `axela`, almond eyes with a cat-eye wing that close
  // into smiling crescents at rest (2026-11-25); `lantern`, the look the local
  // model asked for when shown the classic one; `owl`, Athena's owl for the
  // The product theme (2026-11-28); `ape`, the AIPS logo's ape (2026-12-09). Stand-ins until the Rive body is
  // authored, and the fallback once it is. Drawn in units of S = ORB_R / 31 (the
  // prototype SVG's orb radius), so every face tracks ORB_R.
  const S = ORB_R / 31;
  const EYE_DX = 11 * S, EYE_DY = -1.5 * S, EYE_W = 6 * S, EYE_H = 3.6 * S, EYE_LIFT = 1.6 * S;
  const MOUTH_Y = 14.5 * S;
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

  // The classic face's geometry, off the prototype SVG's 72-unit viewBox.
  const C_EYE_DX = 11.5 * S, C_EYE_DY = -1 * S, C_EYE_RX = 6 * S, C_EYE_RY = 4 * S;
  const C_HALO_RX = 7.5 * S, C_HALO_RY = 5.5 * S;

  // Mouths, one per state, all in the ring's current colour: a flat line when
  // idle, an arc while listening, three bouncing dots while thinking, working
  // or researching, and bars driven by the live viseme while speaking — the same
  // openness the highlight uses, so a viseme stream and the scripted babble
  // both read as speech.
  function classicMouth(rgb, t, open) {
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

  function classicFace(t, vT) {
    const rgb = ringSpec().color;
    const b = breathe(vT);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(b, b);
    ctx.translate(-CX, -CY);

    const ey = CY + C_EYE_DY + gaze.y * GAZE_PX;
    const ry = C_EYE_RY * blinkScale(t);
    const lid = 0.55 + 0.45 * (0.5 - 0.5 * Math.cos((t % 3.2) / 3.2 * 2 * Math.PI));
    for (const side of [-1, 1]) {
      const ex = CX + side * C_EYE_DX + gaze.x * GAZE_PX;
      ellipse(ex, ey, C_HALO_RX, C_HALO_RY * blinkScale(t), `rgba(${rgb},0.10)`);
      ellipse(ex, ey, C_EYE_RX, ry, `rgba(${rgb},${lid.toFixed(2)})`);
    }

    classicMouth(rgb, t, VISEME_OPEN[viseme] || 0.1);
    ctx.restore();
  }

  // Inner corner low, outer corner lifted by EYE_LIFT, fuller lid on top;
  // `open` squeezes it vertically for the blink.
  function almond(ex, ey, side, open, fill) {
    const w = EYE_W, h = EYE_H * open;
    const ix = ex - side * w, ox = ex + side * w, oy = ey - EYE_LIFT;
    ctx.beginPath();
    ctx.moveTo(ix, ey + EYE_LIFT * 0.3);
    ctx.bezierCurveTo(ix + side * w * 0.5, ey - h * 1.25, ox - side * w * 0.35, oy - h * 1.05, ox, oy);
    ctx.bezierCurveTo(ox - side * w * 0.4, ey + h * 0.85, ix + side * w * 0.45, ey + h * 0.8, ix, ey + EYE_LIFT * 0.3);
    ctx.closePath();
    ctx.fillStyle = fill;
    ctx.fill();
  }

  // One tapered flick off the outer corner (ox, oy): eyeliner, not lashes.
  function wing(ox, oy, side, rgb, a) {
    ctx.fillStyle = `rgba(${rgb},${a})`;
    ctx.beginPath();
    ctx.moveTo(ox - side * 2.5 * S, oy - 1.4 * S);
    ctx.quadraticCurveTo(ox + side * 2.5 * S, oy - 1.6 * S, ox + side * 4.8 * S, oy - 3.6 * S);
    ctx.quadraticCurveTo(ox + side * 2.2 * S, oy + 0.2 * S, ox - side * 0.5 * S, oy + 0.6 * S);
    ctx.closePath();
    ctx.fill();
  }

  // Mouths, all in the ring's current colour: a small smile at rest (wider
  // while listening), three bouncing dots while thinking, working or
  // researching, and an oval opening with the live viseme while speaking —
  // the same openness the highlight uses, so a viseme stream and the scripted
  // babble both read as speech.
  function axelaMouth(rgb, t, open) {
    const y = CY + MOUTH_Y;
    ctx.save();
    ctx.lineCap = "round";
    if (state === "idle" || state === "listening") {
      ctx.strokeStyle = `rgba(${rgb},${state === "idle" ? 0.55 : 0.75})`;
      ctx.lineWidth = 1.4 * S;
      ctx.beginPath();
      ctx.moveTo(CX - 5.5 * S, y - 1 * S);
      ctx.quadraticCurveTo(CX, y + (state === "idle" ? 3 : 4.5) * S, CX + 5.5 * S, y - 1 * S);
      ctx.stroke();
    } else if (state === "thinking" || state === "working" || state === "research") {
      // Anything but `speaking` has to be named here: the last branch is the
      // talking mouth, and an unnamed state would draw one.
      const period = state === "working" ? 2.4 : state === "research" ? 1.8 : 1.2;
      for (let i = 0; i < 3; i++) {
        const ph = ((t + i * period / 6) % period) / period;
        // Up and down over the first half of the period, resting the second.
        const hop = ph < 0.5 ? -3 * S * Math.sin(ph * 2 * Math.PI) : 0;
        ellipse(CX + (i - 1) * 5.5 * S, y + hop, 1.4 * S, 1.4 * S, `rgba(${rgb},0.8)`);
      }
    } else {
      // A floor as well as a scale: the quietest viseme still reads as an
      // open mouth and not as the resting smile.
      const h = 2.5 * S + 9 * S * open * (0.75 + 0.25 * Math.sin(t * 9));
      ellipse(CX, y + 0.5 * S, 4.8 * S, h / 2, `rgba(${rgb},0.75)`);
    }
    ctx.restore();
  }

  function axelaFace(t, vT) {
    const rgb = ringSpec().color;
    const b = breathe(vT);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(b, b);
    ctx.translate(-CX, -CY);

    const ey = CY + EYE_DY + gaze.y * GAZE_PX;
    const blink = blinkScale(t);
    const atRest = state === "idle" || state === "listening";
    for (const side of [-1, 1]) {
      const ex = CX + side * EYE_DX + gaze.x * GAZE_PX;
      ctx.shadowColor = `rgba(${rgb},0.65)`;
      if (atRest) {
        // A smiling crescent; the blink flattens the arc instead of the eye.
        ctx.strokeStyle = `rgba(${rgb},0.9)`;
        ctx.lineWidth = 2 * S;
        ctx.lineCap = "round";
        ctx.shadowBlur = 8;
        ctx.beginPath();
        ctx.moveTo(ex - 5 * S, ey + 1 * S);
        ctx.quadraticCurveTo(ex, ey - 4.5 * S * Math.max(blink, 0.3), ex + 5 * S, ey + 1 * S);
        ctx.stroke();
        ctx.shadowBlur = 0;
        wing(ex + side * 5 * S, ey + 1 * S, side, rgb, 0.7);
      } else {
        ctx.shadowBlur = 10;
        almond(ex, ey, side, blink, `rgba(${rgb},0.92)`);
        ctx.shadowBlur = 0;
        // A catch-light makes the eye read glossy, not a lamp.
        ellipse(ex - side * 1.4 * S + gaze.x * S, ey - 1.1 * S * blink, 1.3 * S, 1.1 * S * blink, "rgba(255,255,255,0.85)");
        wing(ex + side * EYE_W, ey - EYE_LIFT, side, rgb, 0.85);
      }
    }
    axelaMouth(rgb, t, VISEME_OPEN[viseme] || 0.1);
    ctx.restore();
  }

  // -- the lantern face --------------------------------------------------
  // What the local model asked for when shown the classic face (2026-11-25):
  // a glass orb rippling like liquid mercury, indigo to burnt sienna like a
  // sunset trapped inside; slow-blinking eyes under playful arched brows; a
  // waveform mouth; starlight dots in place of the solid ring; neon ivy along
  // the left edge while listening; a faint keyhole low on the left. The eyes,
  // brows, mouth and stars stay in the ring's colour, so the state still reads.

  // The orb's edge, rippled: two slow waves round the rim, deeper while talking.
  function lanternEdge(vT, depth) {
    ctx.beginPath();
    for (let i = 0; i <= 72; i++) {
      const a = (i / 72) * Math.PI * 2;
      const r = ORB_R * (1 + depth * (0.6 * Math.sin(3 * a + 1.3 * vT) + 0.4 * Math.sin(5 * a - 0.9 * vT)));
      const x = CX + r * Math.cos(a), y = CY + r * Math.sin(a);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.closePath();
  }

  function keyhole(x, y, fill) {
    ctx.fillStyle = fill;
    ctx.beginPath();
    ctx.arc(x, y, 1.4 * S, 0, Math.PI * 2);
    ctx.moveTo(x - 0.5 * S, y + 0.8 * S);
    ctx.lineTo(x + 0.5 * S, y + 0.8 * S);
    ctx.lineTo(x + 1 * S, y + 4 * S);
    ctx.lineTo(x - 1 * S, y + 4 * S);
    ctx.closePath();
    ctx.fill();
  }

  function drawLanternOrb(vT) {
    const b = breathe(vT);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(b, b);
    ctx.translate(-CX, -CY);

    const v = state === "speaking" ? currentViseme() : 0;
    viseme = v;   // reported like the other orbs' highlight does
    const depth = state === "speaking" ? 0.012 + 0.02 * (VISEME_OPEN[v] || 0.1) : 0.012;
    lanternEdge(vT, depth);
    const glass = ctx.createRadialGradient(CX - 24, CY - 30, 6, CX, CY, ORB_R);
    glass.addColorStop(0, "#2b1f5e");
    glass.addColorStop(0.55, "#140c2a");
    glass.addColorStop(1, "#06040b");
    ctx.fillStyle = glass;
    ctx.fill();
    ctx.clip();

    // The sunset: a warm burnt-sienna glow pooled low on the right.
    const sun = ctx.createRadialGradient(CX + 30, CY + 52, 4, CX + 30, CY + 52, ORB_R * 0.9);
    sun.addColorStop(0, "rgba(196,98,45,0.55)");
    sun.addColorStop(1, "rgba(196,98,45,0)");
    ctx.fillStyle = sun;
    ctx.fillRect(0, 0, W, H);

    // Iridescence: a violet-teal-rose sheen drifting slowly across the glass.
    const drift = (vT * 0.08) % 1;
    const sheen = ctx.createLinearGradient(CX - ORB_R, CY - ORB_R, CX + ORB_R, CY + ORB_R);
    for (const [k, c] of [[0, "139,92,246"], [0.33, "45,212,191"], [0.66, "244,114,182"], [1, "139,92,246"]]) {
      sheen.addColorStop((k + drift) % 1, `rgba(${c},0.10)`);
    }
    ctx.fillStyle = sheen;
    ctx.fillRect(0, 0, W, H);

    // Specular highlight, sliding with the gaze.
    const hx = CX - 28 + gaze.x * 14, hy = CY - 36 + gaze.y * 10;
    const hi = ctx.createRadialGradient(hx, hy, 0, hx, hy, ORB_R * 0.45);
    hi.addColorStop(0, "rgba(220,210,255,0.22)");
    hi.addColorStop(1, "rgba(220,210,255,0)");
    ctx.fillStyle = hi;
    ctx.fillRect(0, 0, W, H);

    keyhole(CX - ORB_R * 0.48, CY + ORB_R * 0.46, "rgba(255,170,110,0.32)");
    ctx.restore();
  }

  // Starlight in place of the ring: a fixed scatter of dots round it, each
  // twinkling on its own phase. A pulse state breathes them together; a spin
  // state sends a bright sweep round them, so the motion vocabulary holds.
  const STARS = Array.from({ length: 44 }, (_, i) => {
    const h = Math.sin(i * 12.9898) * 43758.5453;
    const f = h - Math.floor(h);
    return { a: (i / 44) * Math.PI * 2 + f * 0.12, dr: (f - 0.5) * 9, size: 0.9 + 1.6 * ((f * 7) % 1), phase: f * 6.28, rate: 1.5 + f * 2.5 };
  });

  function drawStars(t, spec, alpha) {
    const sweep = spec.spin ? ((t / spec.period) * Math.PI * 2) % (Math.PI * 2) : null;
    const arc = Math.PI * (spec.arc ?? 0.6);
    for (const s of STARS) {
      let a = spec.spin ? (spec.base ?? 0.25) : alpha;
      if (spec.spin) {
        const behind = (s.a - sweep + Math.PI * 4) % (Math.PI * 2);
        if (behind < arc) a = spec.alpha[1] * (1 - behind / arc) + a * (behind / arc);
      }
      // Dots carry less light than a stroked ring, so they shine brighter.
      a = Math.min(1, a * 1.5 * (0.7 + 0.3 * Math.sin(t * s.rate + s.phase)));
      const x = CX + (RING_R + s.dr) * Math.cos(s.a), y = CY + (RING_R + s.dr) * Math.sin(s.a);
      ellipse(x, y, s.size * 2.6, s.size * 2.6, `rgba(${spec.color},${(a * 0.18).toFixed(3)})`);
      ellipse(x, y, s.size, s.size, `rgba(${spec.color},${a.toFixed(3)})`);
    }
  }

  // Neon ivy hugging the orb's left edge, grown over the first second of
  // listening.
  function drawIvy(t) {
    const grow = clamp((performance.now() - stateSince) / 1000, 0, 1);
    const from = Math.PI * 0.62, span = Math.PI * 0.72 * grow;
    const r = ORB_R - 5;
    ctx.save();
    ctx.strokeStyle = "rgba(74,222,128,0.85)";
    ctx.shadowColor = "rgba(74,222,128,0.8)";
    ctx.shadowBlur = 6;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    for (let i = 0; i <= 40; i++) {
      const a = from + span * (i / 40);
      const rr = r + 3 * Math.sin(i * 0.9 + t * 0.8);
      const x = CX + rr * Math.cos(a), y = CY + rr * Math.sin(a);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.stroke();
    for (let i = 1; i < 7 * grow; i++) {
      const a = from + (Math.PI * 0.72) * (i / 7);
      const x = CX + r * Math.cos(a), y = CY + r * Math.sin(a);
      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(a + (i % 2 ? 0.9 : -0.9));
      ctx.fillStyle = "rgba(74,222,128,0.7)";
      ctx.beginPath();
      ctx.ellipse(0, -4, 2, 4.2, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
    ctx.restore();
  }

  // Slower than the others' blink: the eye stays shut a little longer.
  function slowBlink(t) {
    const p = (t % 7) / 7;
    if (p < 0.70 || p > 0.94) return 1;
    return 1 - 0.94 * (1 - Math.abs(p - 0.82) / 0.12);
  }

  // A soft waveform: a sine across the mouth, tapered at both ends, its
  // corners lifted into a smile at rest.
  function waveMouth(rgb, t, amp, smile, cycles) {
    const y = CY + MOUTH_Y, w = 7.5 * S;
    ctx.save();
    ctx.strokeStyle = `rgba(${rgb},0.8)`;
    ctx.lineWidth = 1.4 * S;
    ctx.lineCap = "round";
    ctx.beginPath();
    for (let i = 0; i <= 30; i++) {
      const u = i / 30 * 2 - 1;
      const x = CX + u * w;
      const yy = y + amp * Math.cos(u * Math.PI / 2) * Math.sin(u * cycles * Math.PI + t * 6) - smile * (u * u);
      if (i === 0) ctx.moveTo(x, yy); else ctx.lineTo(x, yy);
    }
    ctx.stroke();
    ctx.restore();
  }

  function lanternFace(t, vT) {
    const rgb = ringSpec().color;
    const b = breathe(vT);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(b, b);
    ctx.translate(-CX, -CY);
    if (state === "listening") drawIvy(t);

    const ey = CY - 1.5 * S + gaze.y * GAZE_PX;
    const blink = slowBlink(t);
    const lift = state === "listening" || state === "speaking" ? 1.2 * S : 0;
    for (const side of [-1, 1]) {
      const ex = CX + side * 11 * S + gaze.x * GAZE_PX;
      // Shimmer: white at the heart, the state's colour at the rim.
      const g = ctx.createRadialGradient(ex - 1.2 * S, ey - 1 * S, 0, ex, ey, 5.2 * S);
      g.addColorStop(0, "rgba(255,255,255,0.95)");
      g.addColorStop(0.45, `rgba(${rgb},0.95)`);
      g.addColorStop(1, `rgba(${rgb},0.35)`);
      ctx.shadowColor = `rgba(${rgb},0.7)`;
      ctx.shadowBlur = 10;
      ellipse(ex, ey, 4.6 * S, 4 * S * blink, g);
      ctx.shadowBlur = 0;
      // Brows: arched, the right one a touch higher, for the playful tilt.
      const by = ey - 7 * S - lift - (side > 0 ? 1 * S : 0);
      ctx.strokeStyle = `rgba(${rgb},0.75)`;
      ctx.lineWidth = 1.3 * S;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(ex - 5 * S, by + 1.5 * S);
      ctx.quadraticCurveTo(ex - side * 0.5 * S, by - 2.5 * S, ex + 5 * S, by + 1.5 * S);
      ctx.stroke();
    }

    if (state === "speaking") {
      waveMouth(rgb, t, 1 * S + 4.5 * S * (VISEME_OPEN[viseme] || 0.1), 0, 2);
    } else if (state === "idle" || state === "listening") {
      waveMouth(rgb, t * 0.25, state === "idle" ? 0.3 * S : 0.7 * S, 2.5 * S, state === "idle" ? 1 : 1.5);
    } else {
      const period = state === "working" ? 2.4 : state === "research" ? 1.8 : 1.2;
      for (let i = 0; i < 3; i++) {
        const ph = ((t + i * period / 6) % period) / period;
        const hop = ph < 0.5 ? -3 * S * Math.sin(ph * 2 * Math.PI) : 0;
        ellipse(CX + (i - 1) * 5.5 * S, CY + MOUTH_Y + hop, 1.4 * S, 1.4 * S, `rgba(${rgb},0.8)`);
      }
    }
    ctx.restore();
  }

  // -- the owl face -------------------------------------------------------
  // Athena's owl, for the product's name (pronoia; Athena Pronoia at Delphi): round eyes
  // in a gold rim, the facial ridge above them, a gold beak that opens with
  // speech, and a Greek key (meander) in place of the ring. The irises, the
  // mouth dots and the key wear the state's colour; gold is the face's own.
  const OWL_GOLD = () => isLight() ? "168,132,47" : "212,175,95";

  // One meander period on a 4 x 3 grid, one unbroken line: up, across, down
  // into a hook, then along the base to the next period.
  const KEY = [[0, 0], [0, 3], [3, 3], [3, 1], [2, 1], [2, 2], [1, 2], [1, 0], [4, 0]];
  const KEY_CELLS = 36, KEY_IN = RING_R - 6, KEY_OUT = RING_R + 6;

  function meanderPath() {
    const cell = (Math.PI * 2) / KEY_CELLS;
    const at = (c, [x, y]) => [c * cell + (x / 4) * cell, KEY_IN + (y / 3) * (KEY_OUT - KEY_IN)];
    ctx.beginPath();
    for (let c = 0; c < KEY_CELLS; c++) {
      for (let i = 0; i < KEY.length; i++) {
        const [a, r] = at(c, KEY[i]);
        if (c === 0 && i === 0) { ctx.moveTo(CX + r * Math.cos(a), CY + r * Math.sin(a)); continue; }
        const [pa, pr] = at(c, KEY[i - 1] || KEY[KEY.length - 1]);
        // A step along the band follows the circle; a step across it is a straight spoke.
        if (i > 0 && pr === r) ctx.arc(CX, CY, r, pa, a, a < pa);
        else ctx.lineTo(CX + r * Math.cos(a), CY + r * Math.sin(a));
      }
    }
  }

  function strokeMeander(rgb, a) {
    ctx.save();
    ctx.lineJoin = "miter";
    ctx.lineWidth = 2;
    ctx.shadowColor = `rgba(${rgb},${a})`;
    ctx.shadowBlur = GLOW * 0.6;
    ctx.strokeStyle = `rgba(${rgb},${a})`;
    meanderPath();
    ctx.stroke();
    ctx.restore();
  }

  // A pulse state breathes the whole key; a spin state lights a wedge of it
  // that sweeps round, over a dim key, the same vocabulary as the ring.
  function drawMeander(t, spec, alpha) {
    if (!spec.spin) { strokeMeander(spec.color, alpha); return; }
    strokeMeander(spec.color, spec.base ?? 0.25);
    const start = (t / spec.period) * Math.PI * 2;
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(CX, CY);
    ctx.arc(CX, CY, KEY_OUT + 20, start, start + Math.PI * (spec.arc ?? 0.6));
    ctx.closePath();
    ctx.clip();
    strokeMeander(spec.color, spec.alpha[1]);
    ctx.restore();
  }

  function owlFace(t, vT) {
    const rgb = ringSpec().color;
    const gold = OWL_GOLD();
    const b = breathe(vT);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(b, b);
    ctx.translate(-CX, -CY);

    const ey = CY - 2 * S + gaze.y * GAZE_PX;
    const blink = blinkScale(t);
    // Owls widen their pupils to take in more: wide while listening, a slit
    // of focus while thinking.
    const pupil = state === "listening" ? 3.4 * S : state === "idle" || state === "speaking" ? 2.6 * S : 1.9 * S;
    ctx.lineCap = "round";
    for (const side of [-1, 1]) {
      const ex = CX + side * 11 * S + gaze.x * GAZE_PX;
      ellipse(ex, ey, 9.5 * S, 9.5 * S * blink, `rgba(${rgb},0.10)`);   // the facial disc
      ctx.shadowColor = `rgba(${rgb},0.6)`;
      ctx.shadowBlur = 10;
      ellipse(ex, ey, 6 * S, 6 * S * blink, `rgba(${rgb},0.92)`);
      ctx.shadowBlur = 0;
      ctx.strokeStyle = `rgba(${gold},0.95)`;
      ctx.lineWidth = 1.3 * S;
      ctx.beginPath();
      ctx.ellipse(ex, ey, 6.8 * S, Math.max(6.8 * S * blink, 0.4), 0, 0, Math.PI * 2);
      ctx.stroke();
      const px = ex + gaze.x * 1.2 * S;
      ellipse(px, ey, pupil, pupil * blink, "rgba(8,10,20,0.92)");
      ellipse(px - side * 1.6 * S, ey - 1.8 * S * blink, 1.1 * S, 1.1 * S * blink, "rgba(255,255,255,0.85)");
      // The facial ridge: from beside each eye, over it, down to the beak,
      // so the two meet in the owl's heart-shaped face rather than a brow.
      ctx.strokeStyle = `rgba(${gold},0.7)`;
      ctx.lineWidth = 1.2 * S;
      ctx.beginPath();
      ctx.moveTo(CX + side * 19.5 * S, ey + 2 * S);
      ctx.bezierCurveTo(CX + side * 19 * S, ey - 11 * S, CX + side * 4 * S, ey - 11 * S, CX + side * 1.2 * S, ey + 6.5 * S);
      ctx.stroke();
    }

    // The beak is the mouth: the lower half drops with the live viseme.
    const by = ey + 7 * S;
    const drop = state === "speaking" ? 0.6 * S + 3.6 * S * (VISEME_OPEN[viseme] || 0.1) : 0;
    ctx.fillStyle = `rgba(${gold},0.95)`;
    ctx.beginPath();
    ctx.moveTo(CX - 2.4 * S, by);
    ctx.lineTo(CX + 2.4 * S, by);
    ctx.lineTo(CX, by + 4.6 * S);
    ctx.closePath();
    ctx.fill();
    if (drop > 0) {
      ctx.beginPath();
      ctx.moveTo(CX - 1.6 * S, by + 2.2 * S + drop);
      ctx.lineTo(CX + 1.6 * S, by + 2.2 * S + drop);
      ctx.lineTo(CX, by + 5 * S + drop);
      ctx.closePath();
      ctx.fill();
    }
    if (state === "thinking" || state === "working" || state === "research") {
      const period = state === "working" ? 2.4 : state === "research" ? 1.8 : 1.2;
      for (let i = 0; i < 3; i++) {
        const ph = ((t + i * period / 6) % period) / period;
        const hop = ph < 0.5 ? -2.5 * S * Math.sin(ph * 2 * Math.PI) : 0;
        ellipse(CX + (i - 1) * 5 * S, CY + MOUTH_Y + 2 * S + hop, 1.3 * S, 1.3 * S, `rgba(${rgb},0.8)`);
      }
    }
    ctx.restore();
  }

  // -- the ape face -------------------------------------------------------
  // The ape of the AIPS logo (2026-12-09): a shaggy black head round a pale
  // mask, big ringed eyes under one dark brow band, a broad nose and a wide
  // grin. The fur is the orb's own edge; the irises and the thinking dots wear
  // the state's colour, the rest is the logo's black and white.
  const FUR_TUFTS = 70, FUR_LEN = 9;
  // A fixed pseudo-random number per tuft, so the shag is the same every frame.
  const furHash = (i) => { const v = Math.sin(i * 12.9898) * 43758.5453; return v - Math.floor(v); };

  // A ragged edge of uneven, leaning tufts: a regular one reads as a saw
  // blade, not fur. Each tip sways a little with the breath.
  function furPath(vT) {
    const step = (Math.PI * 2) / FUR_TUFTS;
    ctx.beginPath();
    for (let i = 0; i < FUR_TUFTS; i++) {
      const a = i * step;
      const len = FUR_LEN * (0.3 + 0.7 * furHash(i));
      const lean = (furHash(i + 99) - 0.5) * step * 1.4 + 0.015 * Math.sin(vT * 1.3 + i);
      const vr = ORB_R - 2 * furHash(i + 7);
      const tr = ORB_R + len, ta = a + step / 2 + lean;
      if (i === 0) ctx.moveTo(CX + vr * Math.cos(a), CY + vr * Math.sin(a));
      else ctx.lineTo(CX + vr * Math.cos(a), CY + vr * Math.sin(a));
      ctx.lineTo(CX + tr * Math.cos(ta), CY + tr * Math.sin(ta));
    }
    ctx.closePath();
  }

  // The mask in S units: a widow's peak, a lobe over each eye, cheeks drawn
  // in, then the muzzle swelling out and round under the grin.
  function apeMask() {
    const P = (x, y) => [CX + x * S, CY + y * S];
    ctx.beginPath();
    ctx.moveTo(...P(0, -11));
    ctx.bezierCurveTo(...P(4, -17), ...P(15, -18), ...P(18, -9));
    ctx.bezierCurveTo(...P(20, -3), ...P(15, 2), ...P(15, 5));
    ctx.bezierCurveTo(...P(19, 9), ...P(18, 20), ...P(0, 22));
    ctx.bezierCurveTo(...P(-18, 20), ...P(-19, 9), ...P(-15, 5));
    ctx.bezierCurveTo(...P(-15, 2), ...P(-20, -3), ...P(-18, -9));
    ctx.bezierCurveTo(...P(-15, -18), ...P(-4, -17), ...P(0, -11));
    ctx.closePath();
  }

  function apeFace(t, vT) {
    const rgb = ringSpec().color;
    const skin = isLight() ? "#f6f1e7" : "#d8d0c0";
    const ink = "rgba(10,10,14,0.95)";
    const b = breathe(vT);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(b, b);
    ctx.translate(-CX, -CY);

    apeMask();
    ctx.fillStyle = skin;
    ctx.fill();
    ctx.lineCap = "round";

    const ey = CY - 4 * S + gaze.y * GAZE_PX * 0.6;
    const ex0 = gaze.x * GAZE_PX * 0.6;
    const blink = blinkScale(t);
    // Dark sockets that touch over the bridge, the logo's mask of shadow.
    ctx.fillStyle = ink;
    ctx.beginPath();
    ctx.ellipse(CX - 7.4 * S + ex0, ey + 0.4 * S, 6.4 * S, 6.2 * S, 0.15, 0, Math.PI * 2);
    ctx.ellipse(CX + 7.4 * S + ex0, ey + 0.4 * S, 6.4 * S, 6.2 * S, -0.15, 0, Math.PI * 2);
    ctx.fill();
    // Wide eyes while it listens, a squint of focus while it thinks.
    const iris = state === "listening" ? 3.7 * S : state === "idle" || state === "speaking" ? 3.3 * S : 2.8 * S;
    for (const side of [-1, 1]) {
      const ex = CX + side * 7.4 * S + ex0;
      ellipse(ex, ey, 4.8 * S, 4.8 * S * blink, skin);
      ctx.shadowColor = `rgba(${rgb},0.55)`;
      ctx.shadowBlur = 8;
      ellipse(ex + gaze.x * S, ey + gaze.y * S, iris, iris * blink, `rgba(${rgb},0.95)`);
      ctx.shadowBlur = 0;
      ellipse(ex + gaze.x * 1.3 * S, ey + gaze.y * 1.3 * S, iris * 0.5, iris * 0.5 * blink, ink);
      ellipse(ex - side * 1.2 * S, ey - 1.4 * S * blink, 0.9 * S, 0.9 * S * blink, "rgba(255,255,255,0.9)");
    }

    // The nose: a broad bridge and two nostrils.
    const ny = CY + 6 * S;
    ctx.strokeStyle = ink;
    ctx.lineWidth = 1.2 * S;
    ctx.beginPath();
    ctx.moveTo(CX - 4.6 * S, ny + 0.6 * S);
    ctx.bezierCurveTo(CX - 3 * S, ny - 2.6 * S, CX + 3 * S, ny - 2.6 * S, CX + 4.6 * S, ny + 0.6 * S);
    ctx.stroke();
    ellipse(CX - 1.9 * S, ny + 0.4 * S, 1.2 * S, 0.8 * S, ink);
    ellipse(CX + 1.9 * S, ny + 0.4 * S, 1.2 * S, 0.8 * S, ink);

    // The grin is the mouth: a closed smile at rest, open while listening,
    // its depth the live viseme while speaking.
    const my = CY + 12.5 * S;
    if (state === "thinking" || state === "working" || state === "research") {
      ctx.lineWidth = 1.3 * S;
      ctx.beginPath();
      ctx.moveTo(CX - 4 * S, my + 1 * S);
      ctx.quadraticCurveTo(CX, my + 2 * S, CX + 4 * S, my + 0.4 * S);
      ctx.stroke();
      const period = state === "working" ? 2.4 : state === "research" ? 1.8 : 1.2;
      for (let i = 0; i < 3; i++) {
        const ph = ((t + i * period / 6) % period) / period;
        const hop = ph < 0.5 ? -2.2 * S * Math.sin(ph * 2 * Math.PI) : 0;
        ellipse(CX + (i - 1) * 4.6 * S, my + 6 * S + hop, 1.2 * S, 1.2 * S, `rgba(${rgb},0.9)`);
      }
    } else {
      const open = state === "speaking" ? 1.2 * S + 6 * S * (VISEME_OPEN[viseme] || 0.1)
        : state === "listening" ? 2.6 * S : 0;
      ctx.beginPath();
      ctx.moveTo(CX - 9 * S, my - 1 * S);
      ctx.quadraticCurveTo(CX, my + 1.5 * S, CX + 9 * S, my - 1 * S);
      ctx.quadraticCurveTo(CX, my + 5 * S + open * 1.4, CX - 9 * S, my - 1 * S);
      ctx.closePath();
      if (open > 0) {
        ctx.fillStyle = ink;
        ctx.fill();
        // The logo's pale lower lip shows inside the open grin.
        ellipse(CX, my + 2.6 * S + open * 0.9, 4.2 * S, Math.min(1.6 * S, open * 0.45), skin);
      } else {
        ctx.lineWidth = 1.4 * S;
        ctx.stroke();
      }
    }
    ctx.restore();
  }

  function drawFace(t, vT) {
    (FACE === "axela" ? axelaFace : FACE === "lantern" ? lanternFace : FACE === "owl" ? owlFace : FACE === "ape" ? apeFace : classicFace)(t, vT);
  }

  function ringSpec() {
    return (cueName && CUE_RING[cueName]) || RING[state];
  }

  function drawRing(t) {
    const spec = ringSpec();
    const phase = (t % spec.period) / spec.period;
    const wave = 0.5 - 0.5 * Math.cos(phase * 2 * Math.PI);
    const alpha = spec.alpha[0] + (spec.alpha[1] - spec.alpha[0]) * wave;
    if (FACE === "lantern") { drawStars(t, spec, alpha); return; }
    if (FACE === "owl") { drawMeander(t, spec, alpha); return; }

    if (!spec.spin) {
      ctx.save();
      ctx.shadowColor = `rgba(${spec.color},${alpha})`;
      ctx.shadowBlur = GLOW;
      ctx.strokeStyle = `rgba(${spec.color},${alpha})`;
      ctx.lineWidth = RING_W;
      ctx.beginPath();
      ctx.arc(CX, CY, RING_R, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
      return;
    }

    // Spin states (thinking/working/research): a faint full ring plus a brighter arc
    // sweeping around it once every `period` seconds. The axela face keeps the
    // ring whole and turns a gradient round it instead, which reads calmer.
    if (FACE === "axela" && ctx.createConicGradient) {
      const turn = ctx.createConicGradient((t / spec.period) * Math.PI * 2, CX, CY);
      turn.addColorStop(0, `rgba(${spec.color},${spec.alpha[1]})`);
      turn.addColorStop(0.5, `rgba(${spec.color},${spec.base ?? 0.25})`);
      turn.addColorStop(1, `rgba(${spec.color},${spec.alpha[1]})`);
      ctx.save();
      ctx.shadowColor = `rgba(${spec.color},${spec.alpha[0]})`;
      ctx.shadowBlur = GLOW;
      ctx.strokeStyle = turn;
      ctx.lineWidth = RING_W;
      ctx.beginPath();
      ctx.arc(CX, CY, RING_R, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
      return;
    }
    ctx.save();
    ctx.strokeStyle = `rgba(${spec.color},${spec.base ?? 0.18})`;
    ctx.lineWidth = RING_W;
    ctx.beginPath();
    ctx.arc(CX, CY, RING_R, 0, Math.PI * 2);
    ctx.stroke();
    const start = (t / spec.period) * Math.PI * 2;
    ctx.shadowColor = `rgba(${spec.color},${spec.alpha[0]})`;
    ctx.shadowBlur = GLOW;
    ctx.strokeStyle = `rgba(${spec.color},${spec.alpha[0]})`;
    ctx.beginPath();
    ctx.arc(CX, CY, RING_R, start, start + Math.PI * (spec.arc ?? 0.6));
    ctx.stroke();
    ctx.restore();
  }

  function draw(ts, vT) {
    ctx.clearRect(0, 0, W, H);
    ctx.save();
    ctx.translate(CX, CY);
    ctx.scale(ZOOM, ZOOM);
    ctx.translate(-CX, -CY);
    drawRing(ts / 1000);
    drawOrb(vT);
    // Last: the face sits on the orb it is painted on, over the highlight.
    drawFace(ts / 1000, vT);
    ctx.restore();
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
  // A screen switched off stops frames but does not hide the page, and WebKit keeps
  // every canvas draw until a frame is shown: the orb grew 6 MB a minute, then on
  // wake jumped to 1.8 GB with its face gone (2026-11-30). So drawing stops
  // after this many frames with none shown (at most a second), and the next shown
  // frame resumes it.
  const UNSHOWN_MAX = 20;
  let unshown = 0, framePending = false;
  function shown() { framePending = false; unshown = 0; }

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
    if (!framePending) { framePending = true; requestAnimationFrame(shown); }
    if (unshown < UNSHOWN_MAX) { unshown++; loop(); }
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

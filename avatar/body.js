// avatar/body.js — the code-built layered body: canvas, six layers, no
// external assets. Same contract as rive/index.html: setAvatarState/fireCue/
// setViseme/setGaze, and window.__avatar diagnostics. Draws bottom to top —
// base, eyes, brows, mouth, state fx, life (breathing/tilt wraps the frame).
(function () {
  "use strict";
  const W = 320, H = 320;
  const STATES = ["idle", "listening", "thinking", "speaking", "working"];
  const CUES = { success: "✓", uncertainty: "?", warning: "!" };
  const CUE_MS = 1200;
  const BLINK_MS = 150;

  // Index = Rive lip-sync numViseme (mouth.json's 15-entry list), so a TTS
  // viseme stream drives this body with the same numbers as the Rive one.
  const VISEME_SHAPES = [
    { open: 0.10, wide: 1.00, curl: 0.15 },  // 0  Newtral
    { open: 0.06, wide: 0.95, curl: 0.12 },  // 1  Newtral_short
    { open: 0.55, wide: 1.15, curl: 0.05 },  // 2  A E I
    { open: 0.35, wide: 1.05, curl: 0.05 },  // 3  E e
    { open: 0.20, wide: 0.90, curl: 0.05 },  // 4  Ee_neutra
    { open: 0.45, wide: 0.55, curl: -0.05 }, // 5  O
    { open: 0.30, wide: 0.40, curl: -0.05 }, // 6  U
    { open: 0.30, wide: 0.70, curl: 0.10 },  // 7  L
    { open: 0.15, wide: 0.75, curl: 0.10 },  // 8  S
    { open: 0.20, wide: 0.70, curl: 0.08 },  // 9  T H
    { open: 0.25, wide: 0.80, curl: 0.05 },  // 10 G K
    { open: 0.10, wide: 0.85, curl: 0.00 },  // 11 F V
    { open: 0.08, wide: 0.85, curl: 0.00 },  // 12 F V_top
    { open: 0.30, wide: 0.65, curl: 0.05 },  // 13 CH J SH
    { open: 0.18, wide: 0.75, curl: 0.08 },  // 14 C D N S T X Y Z
  ];
  // Scripted babble when speaking without a live viseme stream.
  const BABBLE = [0, 2, 5, 6, 9, 0, 3, 11, 0];
  const BABBLE_STEP_MS = 180;
  // No live viseme call for this long while speaking -> assume no stream, babble.
  const BABBLE_GRACE_MS = 400;

  const anchors = { eyeL: [122, 150], eyeR: [198, 150], mouth: [160, 222], scale: 1 };

  const diag = (window.__avatar = {
    ready: false, error: null, frames: 0, state: "idle", viseme: 0, cue: null, fallback: true,
  });

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // art/ is resolved against this script's own URL, not the host page's —
  // a page that embeds body.js from another directory (the cockpit) must
  // still find avatar/art/base.png next to it, not next to itself.
  const SELF = document.currentScript;
  const BASE = SELF && SELF.src ? SELF.src.replace(/[^/]*$/, "") : "";
  // An embedding page names its own elements: the Rive page loads this body
  // into its fallback slot and keeps #out for its own diagnostics.
  const CANVAS_ID = (SELF && SELF.dataset.canvas) || "avatar-canvas";
  const OUT_ID = SELF && SELF.dataset.out !== undefined ? SELF.dataset.out : "out";

  let canvas, ctx, outEl;
  let baseImg = null;
  let state = "idle";
  let viseme = 0;
  let cueName = null, cueEndsAt = 0;
  let gaze = { x: 0, y: 0 };
  let lastVisemeAt = 0;
  let babbleIdx = 0, babbleAt = 0;
  let blinkStart = null, blinkNextAt = 3000 + Math.random() * 3000;
  let lastTs = null, visibleT = 0;
  let calibrate = false;

  window.setAvatarState = function setAvatarState(name) {
    if (STATES.indexOf(name) === -1) { diag.error = "unknown state " + name; return; }
    state = name;
  };

  window.fireCue = function fireCue(name) {
    if (!(name in CUES)) { diag.error = "unknown cue " + name; return; }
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

  // -- layers -----------------------------------------------------------

  function drawBase() {
    if (baseImg) {
      ctx.drawImage(baseImg, 0, 0, W, H);
      return;
    }
    // Procedural head: rounded shape, two-tone gradient — the body renders
    // even with no generated art.
    const g = ctx.createLinearGradient(0, 40, 0, H - 20);
    g.addColorStop(0, "#3a4652");
    g.addColorStop(1, "#232b32");
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.ellipse(W / 2, H / 2 + 6, 108, 128, 0, 0, Math.PI * 2);
    ctx.fill();
  }

  function lidAmount() {
    let base = 0;
    if (state === "thinking") base = 0.5;
    if (cueName === "warning") base = -0.25;
    let extra = 0;
    if (blinkStart !== null) {
      const bt = (lastTs || 0) - blinkStart;
      extra = bt < BLINK_MS ? 1 - Math.abs(bt - BLINK_MS / 2) / (BLINK_MS / 2) : 0;
    }
    return clamp(base + extra, -0.3, 1);
  }

  function drawEyes() {
    const lid = lidAmount();
    for (const [ex, ey] of [anchors.eyeL, anchors.eyeR]) {
      ctx.save();
      ctx.beginPath();
      ctx.ellipse(ex, ey, 20, 14 + Math.max(0, -lid) * 6, 0, 0, Math.PI * 2);
      ctx.fillStyle = "#eef2f5";
      ctx.fill();
      // pupil, offset by gaze within the socket
      const px = ex + gaze.x * 9;
      const py = ey + gaze.y * 6;
      ctx.beginPath();
      ctx.arc(px, py, 6.5, 0, Math.PI * 2);
      ctx.fillStyle = "#1b232b";
      ctx.fill();
      // lid, drawn from the top down as the eye closes
      if (lid > 0) {
        ctx.fillStyle = state === "thinking" ? "#2e3841" : "#232b32";
        ctx.fillRect(ex - 22, ey - 16, 44, 16 + 16 * clamp(lid, 0, 1));
      }
      ctx.restore();
    }
  }

  function browAngles() {
    if (cueName === "warning") return [0.28, -0.28];
    if (cueName === "uncertainty") return [-0.22, 0.22];
    if (state === "thinking") return [-0.3, 0.08];
    return [0.05, -0.05];
  }

  function drawBrows() {
    const [aL, aR] = browAngles();
    ctx.strokeStyle = "#0f1418";
    ctx.lineWidth = 4;
    ctx.lineCap = "round";
    for (const [[ex, ey], a] of [[anchors.eyeL, aL], [anchors.eyeR, aR]]) {
      ctx.save();
      ctx.translate(ex, ey - 24);
      ctx.rotate(a);
      ctx.beginPath();
      ctx.moveTo(-14, 0);
      ctx.lineTo(14, 0);
      ctx.stroke();
      ctx.restore();
    }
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

  function drawMouth() {
    const v = currentViseme();
    viseme = state === "speaking" ? v : 0;
    const shape = VISEME_SHAPES[v] || VISEME_SHAPES[0];
    const [mx, my] = anchors.mouth;
    const width = 26 * shape.wide;
    const height = 6 + 20 * shape.open;
    ctx.save();
    ctx.translate(mx, my + shape.curl * -18);
    ctx.beginPath();
    ctx.moveTo(-width, 0);
    ctx.quadraticCurveTo(0, shape.curl * 26 + height, width, 0);
    ctx.quadraticCurveTo(0, shape.curl * 26 - height * 0.4, -width, 0);
    ctx.closePath();
    ctx.fillStyle = "#1b232b";
    ctx.fill();
    ctx.restore();
  }

  function drawStateFx(t) {
    const [cx, cy] = [W / 2, H / 2 + 6];
    if (state === "listening") {
      const r = 148 + 8 * Math.sin(t * 2 * Math.PI * 0.6);
      ctx.save();
      ctx.globalAlpha = 0.35 + 0.25 * Math.sin(t * 2 * Math.PI * 0.6);
      ctx.strokeStyle = "#5aa9d6";
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    } else if (state === "thinking") {
      ctx.save();
      ctx.fillStyle = "#d9a441";
      for (let i = 0; i < 3; i++) {
        const a = t * 2 + (i * 2 * Math.PI) / 3;
        ctx.beginPath();
        ctx.arc(cx + Math.cos(a) * 44, cy - 118 + Math.sin(a) * 10, 4, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    } else if (state === "working") {
      ctx.save();
      ctx.strokeStyle = "#7c8894";
      ctx.lineWidth = 3;
      ctx.beginPath();
      const start = (t * 220) % 360;
      ctx.arc(cx, cy, 140, (start * Math.PI) / 180, ((start + 70) * Math.PI) / 180);
      ctx.stroke();
      ctx.restore();
    }
    if (cueName) {
      const remain = clamp((cueEndsAt - (lastTs || 0)) / CUE_MS, 0, 1);
      ctx.save();
      ctx.globalAlpha = remain;
      ctx.fillStyle = cueName === "warning" ? "#d9604a" : cueName === "success" ? "#4ea87a" : "#d9a441";
      ctx.font = "700 40px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(CUES[cueName], cx, cy - 150);
      ctx.restore();
    }
  }

  function drawCalibrateOverlay() {
    ctx.save();
    ctx.strokeStyle = "rgba(90,169,214,.8)";
    ctx.fillStyle = "rgba(90,169,214,.9)";
    ctx.font = "11px system-ui, sans-serif";
    for (const [name, [x, y]] of Object.entries({ eyeL: anchors.eyeL, eyeR: anchors.eyeR, mouth: anchors.mouth })) {
      ctx.beginPath();
      ctx.moveTo(x - 8, y); ctx.lineTo(x + 8, y);
      ctx.moveTo(x, y - 8); ctx.lineTo(x, y + 8);
      ctx.stroke();
      ctx.fillText(name, x + 10, y - 10);
    }
    ctx.restore();
  }

  function draw(ts, vT) {
    ctx.clearRect(0, 0, W, H);
    ctx.save();
    const breathe = 1 + 0.02 * Math.sin(vT * 2 * Math.PI * 0.25);
    const tilt = 0.02 * Math.sin((vT * 2 * Math.PI) / 9);
    ctx.translate(W / 2, H / 2);
    ctx.rotate(tilt);
    ctx.scale(breathe, breathe);
    ctx.translate(-W / 2, -H / 2);
    drawBase();
    drawEyes();
    drawBrows();
    drawMouth();
    drawStateFx(ts / 1000);
    ctx.restore();
    if (calibrate) drawCalibrateOverlay();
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

    if (blinkStart === null && ts >= blinkNextAt) blinkStart = ts;
    else if (blinkStart !== null && ts - blinkStart >= BLINK_MS) {
      blinkStart = null;
      blinkNextAt = ts + 3000 + Math.random() * 3000;
    }
    if (cueName && ts >= cueEndsAt) cueName = null;

    draw(ts, visibleT);
    diag.frames++;
    report();
  }

  function init() {
    canvas = document.getElementById(CANVAS_ID);
    if (!canvas) { diag.error = "no #" + CANVAS_ID + " element"; return; }
    outEl = OUT_ID ? document.getElementById(OUT_ID) : null;
    calibrate = new URLSearchParams(location.search).get("calibrate") === "1";
    ctx = canvas.getContext("2d");

    fetch(BASE + "art/anchors.json")
      .then((r) => (r.ok ? r.json() : null))
      .then((a) => { if (a) Object.assign(anchors, a); })
      .catch(() => {});

    const img = new Image();
    img.onload = () => { baseImg = img; diag.fallback = false; };
    img.onerror = () => { baseImg = null; diag.fallback = true; };
    img.src = BASE + "art/base.png";

    diag.ready = true;
    setInterval(loop, TICK_MS);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();

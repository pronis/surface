// The orange line under the orb, clicked, in a real browser: what the page hands
// the window. Every other notice check here reads the DOM; this one presses. The
// line built its own click and left out the Cinny route, so in mini mode, where
// it is the notice's only handle, a Messages notice clicked there opened nothing
// of Messages (2026-10-22).
// Run by check.sh as: node click.check.mjs <chrome-headless-shell> <page origin>
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const [browser, origin] = process.argv.slice(2);
const profile = mkdtempSync(join(process.env.TMPDIR || tmpdir(), "click-check-"));
const chrome = spawn("setpriv", ["--pdeathsig", "KILL", "--", browser, "--headless=old", "--no-sandbox", "--disable-crash-reporter",
  "--ozone-platform=headless", "--mute-audio", "--remote-debugging-port=0",
  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", `--user-data-dir=${profile}`,
  "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
const until = (ms) => new Promise((r) => setTimeout(r, ms));

try {
  // The browser picks its own free port and says which on stderr.
  const ws = await new Promise((resolve, reject) => {
    let err = "";
    chrome.stderr.on("data", (d) => {
      err += d;
      const m = err.match(/DevTools listening on (ws:\/\/\S+)/);
      if (m) resolve(m[1]);
    });
    chrome.on("exit", (c) => reject(new Error(`browser exited ${c}: ${err}`)));
    setTimeout(() => reject(new Error("no DevTools endpoint in 20s")), 20000);
  });
  const port = new URL(ws).port;
  const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const page = new WebSocket(targets.find((t) => t.type === "page").webSocketDebuggerUrl);
  await new Promise((r) => page.addEventListener("open", r));
  let id = 0;
  const call = (method, params = {}) => new Promise((resolve) => {
    const me = ++id;
    const on = (m) => {
      const msg = JSON.parse(m.data);
      if (msg.id === me) { page.removeEventListener("message", on); resolve(msg.result); }
    };
    page.addEventListener("message", on);
    page.send(JSON.stringify({ id: me, method, params }));
  });
  const value = async (expr) =>
    { const r = await call("Runtime.evaluate", { expression: expr, returnByValue: true });
      if (r.exceptionDetails) throw new Error(`${expr}: ${r.exceptionDetails.exception?.description}`);
      return r.result.value; };

  await call("Page.enable");
  // The window's side, as the page sees it: what it posts is kept for reading.
  await call("Page.addScriptToEvaluateOnNewDocument", { source:
    "window.__posts = []; window.webkit = { messageHandlers: { pronis: { postMessage: (m) => __posts.push(m) } } };" });
  const now = Math.floor(Date.now() / 1000);
  const events = [
    { type: "CUSTOM", name: "notification", timestamp: now - 20,
      value: { app: "Messages", summary: "Ana", body: "call me", urgency: 1, importance: 3,
               cinny: "/direct/!room:srv/$event" } },
    { type: "CUSTOM", name: "notification", timestamp: now - 10,
      value: { app: "Claude", summary: "Waiting", body: "", urgency: 1, importance: 1,
               terminal: "hai-2" } },
    { type: "CUSTOM", name: "notification", timestamp: now - 5,
      value: { app: "HAI OS", summary: "any mail?", body: "none", urgency: 1, importance: 1,
               open: { surface: "talk", talk: "aaaaaaaaaaaa" } } },
  ];
  await call("Page.navigate",
    { url: `${origin}/avatar/index.html?events=${encodeURIComponent(JSON.stringify(events))}&step=50` });
  // Each notice is handed to the window as a toast; drawn over the page (Hyprland's
  // way, showToastHere) and clicked, it opens where it came from.
  const toasts = async () => {
    for (let i = 0; i < 100; i++) {
      if ((await value("__posts.filter((m) => m.toast).length")) === events.length) {
        return value("window.__toasts = __posts.filter((m) => m.toast).map((m) => m.toast); true");
      }
      await until(100);
    }
    assert.fail("the notices never reached the window as toasts");
  };
  const clicked = async (n) => {
    await value(`__posts.length = 0; showToastHere(__toasts[${n}]); document.getElementById('toast').click()`);
    return value("__posts.filter((m) => m.messages || m.terminal || m.talk)");
  };
  await toasts();
  assert.deepEqual(await clicked(0), [{ messages: "/direct/!room:srv/$event" }],
    "a Messages notice's toast clicked opens Messages on its message");
  console.log("ok toast     a Messages notice opens Messages on it");
  assert.deepEqual(await clicked(1), [{ terminal: "hai-2" }],
    "a terminal's notice's toast clicked opens that terminal");
  console.log("ok toast     a terminal's notice opens its terminal");
  // The window's own card (Hyprland, cards.open_notice) reads the talk off the toast it was handed.
  assert.equal(await value("__toasts[2].open.talk"), "aaaaaaaaaaaa", "an answer's toast names no talk");
  assert.deepEqual(await clicked(2), [{ talk: "aaaaaaaaaaaa" }],
    "an answer's toast clicked opens the talk it was written into");
  console.log("ok toast     an answer's notice opens its talk");

  // Nothing is written under the orb (2026-11-19): not the notices above, not a turn
  // running, not a reply streaming. Only the label's line and the compose row are in the dock.
  await value(`["RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT"].forEach((type) =>
    __link.feed({ type, runId: "chatcmpl-x", messageId: "m-x", role: "assistant", delta: "a reply" }))`);
  assert.deepEqual(await value("[...document.getElementById('dock').children].map((e) => e.id)"),
    ["status", "compose"], "something is drawn under the compose row");
  assert.ok(!(await value("document.getElementById('dock').innerText")).includes("a reply"), "the reply is in the dock");
  console.log("ok dock      nothing under the compose row");

  // The dot's order: down outranks stale, stale outranks live. An unfinished install is the
  // tooltip's to say, never the colour's.
  const dot = (expr) => value(`${expr}; document.getElementById('link').className`);
  assert.equal(await dot("__link.setLink('live')"), "live");
  assert.equal(await dot("pronisStale(true)"), "stale", "a page older than HEAD shows dark green");
  assert.equal(await dot("pronisStale(false)"), "live");
  assert.equal(await dot(`pronisStale(true); __link.feed({ type: "CUSTOM", name: "setup.read",
    value: { steps: [{ ok: false, label: "tokens" }] } })`), "stale", "an unfinished install does not colour the dot");
  assert.match(await value("document.getElementById('link').title"), /setup short: tokens/, "the tooltip still names it");
  assert.equal(await dot("__link.setLink('offline')"), "offline", "down outranks stale");
  console.log("ok dot       stale is dark green under offline; unfinished stays in the tooltip");

  // Do not disturb, then focus mode where the box has it, then off: the cockpit's own button (quiet.js).
  const quiet = (frame) => value(`__link.feed(${JSON.stringify(frame)}); (() => { const b = document.getElementById("dnd");
    return [b.className, getComputedStyle(b).backgroundColor, b.title.split(":")[0], getComputedStyle(b).opacity !== "0" || "hidden"]; })()`);
  await value("document.getElementById('dnd').style.transition = 'none'");
  const bare = await quiet({ type: "focus", on: false, activity: "vlc" });
  const dnd = await quiet({ type: "dnd", on: true });
  const focused = await quiet({ type: "focus", on: true, activity: "vlc" });
  assert.deepEqual([bare[0], dnd[0], focused[0]], ["", "on", "focus"]);
  assert.notEqual(dnd[1], focused[1], "focus mode fills the button");
  assert.deepEqual([dnd[3], focused[3]], [true, true], "a quiet box shows it");
  assert.equal(focused[2], 'Focus mode is on in the activity "vlc"');
  await quiet({ type: "focus", on: false, activity: "vlc" });
  assert.equal((await quiet({ type: "dnd", on: false }))[0], "");
  console.log("ok quiet     off, do not disturb and focus mode look apart on the orb");

  // Hide and close at the top right: one press hides; close asks on its first press, says how the
  // orb comes back, and takes the question back by itself. A double click is one press.
  const press = (id, detail = 1) => value(`__posts.length = 0;
    document.getElementById("${id}").dispatchEvent(new MouseEvent("click", { detail: ${detail}, bubbles: true }));
    [JSON.stringify(__posts.filter((m) => m.window)), document.getElementById("win-say").hidden, document.getElementById("win-say").textContent]`);
  const shown = () => value("!document.getElementById('win').hidden");
  assert.equal(await shown(), false, "an older window, which cannot close, gets no buttons");
  const HIDE = '[{"window":{"minimise":true}}]', CLOSE = '[{"window":{"close":true}}]';
  await value("pronisWindowOptions({ summon: 'SUPER + F10' })");
  assert.equal(await shown(), true);
  await call("Input.dispatchMouseEvent", { type: "mouseMoved", x: -5, y: -5 });
  assert.equal(await value("getComputedStyle(document.getElementById('win')).pointerEvents"), "none", "unseen, they take no press");
  assert.deepEqual((await press("win-hide")).slice(0, 2), [HIDE, true]);
  const asked = await press("win-close");
  assert.equal(await value(`(({ left, top, width, height }) => document.elementFromPoint(left + width / 2, top + height / 2).id)(
    document.getElementById("win-say").getBoundingClientRect())`), "win-say", "a press on the question reaches nothing under it");
  assert.deepEqual(asked.slice(0, 2), ["[]", false], "the first press only asks");
  assert.match(asked[2], /again.*any app.*SUPER \+ F10.*pronis up/s);
  assert.equal(await value(`document.getElementById("win-close").dispatchEvent(
    new KeyboardEvent("keydown", { key: "Enter", repeat: true, cancelable: true }))`), false, "a held Enter is one press");
  assert.equal((await press("win-close", 2))[0], "[]", "a double click does not confirm");
  assert.equal((await press("win-close"))[0], CLOSE);
  assert.equal((await press("win-close"))[0], "[]", "asked afresh after a close");
  await value("pronisShown()");
  assert.equal(await value("document.getElementById('win-say').hidden"), true, "back from the cockpit, nothing is armed");
  await value(`pronisWindowOptions({ summon: "" }); window.__real = setTimeout;
    window.setTimeout = (f, ms, ...a) => { // the page's other timers keep running
      if (ms !== 6000) return __real(f, ms, ...a);
      window.__late = () => f(...a); return 0; }`);
  assert.match((await press("win-close"))[2], /pronis up/, "no key bound: the terminal is named");
  await value("window.setTimeout = __real; __late()");
  assert.equal((await press("win-close"))[0], "[]", "the question ran out, so the next press asks again");
  await value("pronisShown()");
  // A waiting question keeps the window on screen: the button says so instead of doing nothing.
  await value("__link.asks.set('q', {}); 0");
  const held = await press("win-hide");
  assert.deepEqual(held.slice(0, 2), ["[]", false]);
  assert.match(held[2], /question/);
  assert.match((await press("win-close"))[2], /question is waiting/, "closing over a question says so");
  await value("__link.asks.delete('q'); pronisShown()");
  // Clear of each other and of the ring's dot, inside the page, on the narrowest orb.
  await call("Emulation.setDeviceMetricsOverride", { width: 120, height: 188, deviceScaleFactor: 1, mobile: false });
  const [hideBox, closeBox, dotBox] = await value(`["win-hide", "win-close", "link"].map((i) => {
    const r = document.getElementById(i).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })`);
  assert.ok(hideBox[2] - hideBox[0] >= 16 && hideBox[2] <= closeBox[0] && closeBox[2] <= 120, `${hideBox} ${closeBox}`);
  assert.ok(Math.max(hideBox[3], closeBox[3]) <= dotBox[1], `the dot is covered: ${closeBox} ${dotBox}`);
  await call("Emulation.clearDeviceMetricsOverride");
  console.log("ok window    hide is one press, close is two and says the way back");

  // The wake word's service records with no page of its own (the composition's D.145): the
  // mic lights while it does, as if this page were recording (2026-11-19).
  const lit = (active) => value(`__link.feed({ type: "CUSTOM", name: "sense.listening",
    value: { active: ${active} } }); document.getElementById('mic').classList.contains('recording')`);
  assert.equal(await lit(true), true, "the mic lights while the service records");
  assert.equal(await lit(false), false, "and goes dark when it stops");
  console.log("ok mic       lit while the wake word's service records");

  // Its words grow in the box as the page's own would, after whatever was typed there,
  // which is all the box holds again once the question has gone out (2026-11-19).
  const box = (expr) => value(`${expr}; document.getElementById('compose-input').value`);
  const feed = (name, v) => `__link.feed({ type: "CUSTOM", name: "${name}", value: ${JSON.stringify(v)} })`;
  await box("document.getElementById('compose-input').value = 'draft'");
  assert.equal(await box(feed("voice.partial", { text: "stray" })), "draft",
    "a partial with nothing recording leaves the box alone");
  await box(feed("sense.listening", { active: true }));
  assert.equal(await box(feed("voice.partial", { text: "what time" })), "draft what time",
    "the service's words grow in the box");
  assert.equal(await box(feed("sense.listening", { active: false })), "draft",
    "and the box is back to the draft when it stops");
  console.log("ok mic       the service's words grow in the box, the draft stays");

  // The dock tells the window its height as the chat grows, and again when it
  // shrinks: it was said only at load, so a long draft scrolled in a two-line
  // box under a window that never grew (2026-11-13).
  const lastDock = async (expr) => {
    await value(`__posts.length = 0; ${expr}`);
    for (let i = 0; i < 50; i++) {
      const docks = await value("__posts.filter((m) => 'dock' in m).map((m) => m.dock)");
      if (docks.length) return docks.at(-1);
      await until(50);
    }
    assert.fail(`no dock height posted after ${expr}`);
  };
  const type = (text) => `(() => { const i = document.getElementById('compose-input');
    i.value = ${JSON.stringify(text)}; i.dispatchEvent(new Event('input')); })()`;
  const empty = await lastDock("pronisShown()");
  const draft = await lastDock(type("a long sentence that wraps ".repeat(12)));
  assert.ok(draft > empty + 40, `a long draft asks for more window: ${empty} -> ${draft}`);
  assert.ok(await lastDock(type("")) < draft, "a sent draft gives the height back");
  console.log(`ok dock      the window is asked to grow with the draft: ${empty} -> ${draft}`);
  // The window menu's face picker redraws a loaded page (window/pages.py set_face): the
  // face takes at once and frames keep coming; an unknown name is the classic face.
  const before = await value("__avatar.frames");
  await value("pronisSetFace('lantern')");
  let drawn = [];
  for (let i = 0; i < 40 && !(drawn[1] > before); i++) {
    await until(50);
    drawn = await value("[__avatar.face, __avatar.frames, __avatar.error]");
  }
  assert.ok(drawn[0] === "lantern" && drawn[1] > before && drawn[2] === null,
    `pronisSetFace('lantern') did not redraw the loaded orb: ${drawn}`);
  await value("pronisSetFace('nonsense')");
  assert.equal(await value("__avatar.face"), "classic", "an unknown face did not fall back to the classic one");
  console.log("ok face      the picker's pronisSetFace redraws the loaded orb");
  // The eyes' light is never a canvas shadow: WebKitGTK showed a dashed box the size of one,
  // jumping from eye to eye (2027-01-02). Only the ring, a stroke, may still be blurred.
  await value(`window.__blurred = { fill: 0, stroke: 0 };
    for (const k of ["fill", "stroke"]) {
      const draw = CanvasRenderingContext2D.prototype[k];
      CanvasRenderingContext2D.prototype[k] = function (...a) {
        if (this.shadowBlur > 0) __blurred[k]++;
        return draw.apply(this, a);
      };
    } true`);
  for (const face of ["axela", "lantern", "owl"]) {
    for (const state of ["idle", "working"]) {
      await value(`pronisSetFace("${face}"); setAvatarState("${state}");
        __blurred.fill = __blurred.stroke = 0; window.__from = __avatar.frames; true`);
      let seen = [0];
      for (let i = 0; i < 60 && seen[0] < 3; i++) {
        await until(50);
        seen = await value("[__avatar.frames - __from, __blurred.fill, __blurred.stroke]");
      }
      assert.ok(seen[0] >= 3, `${face} ${state} drew no frames`);
      assert.equal(seen[1], 0, `${face} ${state} fills an eye with a canvas shadow`);
      if (face === "axela") assert.equal(seen[2], seen[0], `${face} ${state} blurs more than its ring`);
    }
  }
  await value("pronisSetFace('classic')");
  console.log("ok eyes      no face lights its eyes with a canvas shadow");
  // Working shared idle's teal and read as idle at a glance (2026-12-15).
  for (const [name, want] of [["idle", "0,229,204"], ["working", "74,222,128"]]) {
    await value(`setAvatarState("${name}"); true`);
    let ring;
    // Polled: a cue fired by an earlier step holds the ring for up to 1.2 s.
    for (let i = 0; i < 50 && ring !== want; i++) {
      await until(100);
      ring = await value("document.documentElement.style.getPropertyValue('--ring')");
    }
    assert.equal(ring, want, `the ${name} ring's colour`);
  }
  console.log("ok ring      working is green, idle teal");
  // A screen switched off shows no frame but leaves the page visible: frames are held
  // as WebKit holds them, and the orb must stop drawing (each draw was kept until a
  // frame was shown: 6 MB a minute, 2026-11-30), then draw again once one is.
  await value(`window.__raf = requestAnimationFrame; window.__held = [];
    window.requestAnimationFrame = (cb) => { __held.push(cb); return __held.length; }; true`);
  await until(2500); // it stops after 20 draws nobody saw: 1.7 s at 12 fps
  const off = await value("__avatar.frames");
  await until(1000);
  const offLater = await value("__avatar.frames");
  assert.equal(offLater, off, `the orb kept drawing with no frame shown: ${off} -> ${offLater}`);
  await value(`window.requestAnimationFrame = __raf;
    __held.splice(0).forEach((cb) => cb(performance.now())); true`);
  await until(500);
  const on = await value("__avatar.frames");
  assert.ok(on > offLater, `the orb did not draw again once a frame was shown: ${offLater} -> ${on}`);
  console.log(`ok unshown   drawing stops with no frame shown (${off}) and resumes after (${on})`);
  page.close();
} finally {
  // The profile is still being written until the browser has gone.
  if (chrome.exitCode === null) {
    chrome.kill();
    await new Promise((r) => chrome.once("exit", r));
  }
  rmSync(profile, { recursive: true, force: true });
}

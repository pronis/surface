/* The do not disturb button, the same on the cockpit's header and on the orb. Each press goes one
   step further and then back to nothing: off, do not disturb (no popups), focus mode (no popups, and
   what a coding agent opens on the screen waits), off.

   The gateway keeps both (dnd.py, focus.py) and says each change, so every page and the orb agree.
   It sends do not disturb on connect only while it is on, and focus mode only where the box has it:
   without it the button has two steps. */

export function quietButton(button, send) {
  let dnd = false, focus = null; // focus: {on, activity}, null on a box without it
  const draw = () => {
    const level = focus?.on ? "focus" : dnd ? "on" : "";
    button.classList.toggle("on", level === "on");
    button.classList.toggle("focus", level === "focus");
    button.setAttribute("aria-pressed", String(level !== ""));
    button.setAttribute("aria-label", level === "focus" ? "Focus mode" : "Do not disturb");
    const where = focus?.activity ? ` in the activity "${focus.activity}"` : "";
    button.title = level === "focus" ? `Focus mode is on${where}: no popups, and what Claude opens waits. Click to turn it off`
      : level === "on" ? `Do not disturb is on: no popups. Click ${focus ? "again for focus mode: what Claude opens waits too" : "to allow them again"}`
      : "Do not disturb: no popups, no orange line";
  };
  button.onclick = () => send(
    focus?.on ? { type: "focus.set", on: false } // the gateway ends do not disturb with it
      : dnd && focus ? { type: "focus.set", on: true }
      : { type: "dnd.set", on: !dnd });
  return {
    dnd(on) { dnd = !!on; draw(); },
    focus(state) { focus = state; draw(); },
    failed(error) { button.title = `Focus mode could not be changed: ${error}`; },
    connected() { dnd = false; focus = null; draw(); },
  };
}

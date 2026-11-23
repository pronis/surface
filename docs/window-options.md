# Window options: a less available orb

The always-on window draws an orb in the corner of the screen. Two controls make it less present, and a third fills the screen with the cockpit. They live in the cockpit's header, in the window controls menu, and only appear when the cockpit is open inside that window; in a plain browser tab they are hidden, because there is no window to change.

## The header icons

The fullscreen, small orb, hide and shut down HAI OS icons sit together behind one button with three lines, just right of the theme button, at every window width. Hovering that button opens them in a small menu under it, and moving the pointer away closes it; a click keeps the menu open until a second click (or a click on the "…" button) closes it, for a touch screen or the keyboard. Only one of the two menus is open at a time. In the window the menu holds:

| Icon | What it does |
| --- | --- |
| **Fullscreen** (four corners) | A toggle, the same as pressing F11 in the cockpit: it fills the screen with the cockpit, scaled up rather than laid out wider, and a second press puts the window back at its size. While it is on the icon lights up. Remembered like F11 (see below). |
| **Small orb** (ring with a dot) | A toggle. While it is on the icon loses its ring and is the dot alone, the small orb itself, rather than lighting up the way the power button does when armed. The closed window is drawn as small as the face in the cockpit's header (51 CSS pixels wide), with no dock under it. Off by default. A right click on the closed orb switches it too, in both directions. |
| **Hide the window** (window with a bar) | Asks first, in a dialog naming the ways back: the tray icon, the summon key the window reports (not hard-coded) and the timer's minutes. Confirm hides the whole window until you bring it back (see below); Cancel does nothing. Never remembered: restarting the window always shows it. |

The **Shut down HAI OS** icon (a square) is in the same menu everywhere, a browser tab included, where it is the menu's only icon. Its dialog says it stops the window, the cockpit, the gateway and the background jobs, closes the terminals (each is remembered and reopens resumed when a cockpit next connects) and that it is started again with `haictl up` in a terminal or at the next login. Confirm sends `stack.down`; the gateway checks the principal is the cockpit's and runs `haictl down` in a transient user unit a couple of seconds later.

The menu is the same in a narrow cockpit as in a wide one: when the "…" menu folds the theme, do not disturb and power buttons away, the three-line button stays where it is. The shut down icon in it is not the power button, which powers the computer off.

The **Restart what changed** icon (a circular arrow), left of the theme button and always in the header row, brings the running interface up to the code on disk. It does not wait for work in flight the way a timed sync does: a research run, a coding step, a model benchmark's call or an answer still being written is cut off. The gateway asks git_sync which services' committed code changed since they started, and git_sync restarts those alone a couple of seconds later, as it would on its next run anyway. The page then reloads: at once when nothing needed a restart (a change to the cockpit's own pages needs only that), or after six seconds when something is restarting, so the services are back first. Hovering shows what is restarting, or why it could not. The icon turns amber when pressing it now would cut something off; amber is a warning, not a request to press it. Hovering it then names each piece of work and the service it runs in (for example "hai-context: a model call is in flight"), and a click while it is amber only shows that list under the icon: a second click within six seconds restarts anyway, and otherwise nothing happens. The cockpit asks every ten seconds, while the page is on screen, using the same check a timed sync uses to decide what to wait for, so a piece of work that check cannot see does not turn it amber. Edits that are not committed yet are not seen. The icon turns dark green when a commit has landed since this page loaded, so the page is running older code than the checkout; the window checks once a minute. The dot on the orb's edge does the same: bright green is a healthy box, dark green a healthy box whose orb page is older than the checkout. Opening the cockpit and closing it again loads the new one. Closing the cockpit to the orb and opening it again does not reload it: the page is loaded once and only hidden and shown after.

Small orb is saved per box in `~/.local/state/hai/window.json` under `options`, beside the cockpit's saved size, so each machine keeps its own. It applies immediately and needs no restart. F11's fullscreen is saved there too, under `options` as `full`: once you press F11 or the fullscreen icon in the cockpit, every later open of the cockpit, after a restart included, fills the screen, until F11 or the icon takes it out again. Escape back to the orb does not clear it. (A saved `still`, from the retired "Orb stays put" option, is ignored: a drag already snaps back on Hyprland and nothing else moved the orb, so it did almost nothing.)

## Moving the window

Drag the orb, or the cockpit's header, to move the window. Dropped against a screen edge or corner on KDE, it stays the size it was: it never snaps into half or a quarter of the screen, and never fills the screen when dropped at the top. Only the cockpit's resize grip, in edit mode, changes its size. The size it is left at is the one the cockpit reopens at; anything else that resizes the window (Hyprland across a lid close or the lock screen, say) lasts only until the cockpit next opens.

## Getting a hidden window back

A hidden window has no pixels left to click, so it comes back in several ways; none of them needs anything on screen:

- **The tray icon:** while the window is hidden, a teal ring-and-dot icon (the orb's colour, drawn by `window/tray.py`) shows in the system tray, and a left click brings the orb back. It exists only while hidden and goes the moment the window returns, by whichever way. It is a StatusNotifierItem, which Omarchy's bar (quickshell's Tray widget) and KDE Plasma's tray both show; the window speaks the protocol itself over D-Bus, so nothing needs installing. On a desktop with no tray the window logs one line to stderr and the other ways still work. If the bar's tray is set to hide the icon (Omarchy keeps a drawer of hidden items), open that drawer.
- **Hyprland:** the key `SUPER + F10` (`--summon-key` or `HAI_SUMMON_KEY`; empty binds nothing). The window binds it itself and binds it again after a compositor config reload.
- **KDE Plasma 6:** the same key, `SUPER + F10`. The window binds it at start through kglobalaccel (`window/kde.py`) as a command shortcut named "HAI window toggle", running `window/hai-window-toggle`.
- **Cinnamon (Linux Mint):** the same key, `SUPER + F10`. At start the window writes a custom shortcut named "Hide or show HAI OS" into Cinnamon's keyboard settings (`window/cinnamon.py`), which runs `window/hai-window-toggle`; it shows in System Settings → Keyboard → Shortcuts → Custom Shortcuts, and the window writes it again on each start, so change the key with `HAI_SUMMON_KEY` rather than there.
- **Any desktop, from a terminal or a shortcut:** run `window/hai-window-toggle`. It sends `SIGUSR1` to the `hai-window` unit, which hides a shown window and shows a hidden one.
- **By itself:** after 30 minutes (`--minimise-minutes` or `HAI_WINDOW_MINIMISE_MINUTES`; 0 never). This is the safety net on a desktop the window cannot bind a key on.
- **A question:** when an agent is blocked waiting for your answer the window returns, because a hidden question would stall it.
- `systemctl --user restart hai-window` always works.

While hidden, popups are dropped (they stay in the cockpit's Activity), and the window returns as the orb, not the cockpit.

## Checks

`window/optionscheck.sh` runs the real window on a virtual display and grades each option: default size and drag, F11 fullscreen kept across a close and a restart, the fullscreen icon's option, the small orb at start, live and by right click, minimise with the signal and with the timer, and the tray icon: on a private session bus a stub watcher records the registration, reads the item's properties and calls `Activate`, and the window comes back and the item goes. The cockpit's selftest grades the header icons: the window ones only show inside a window, all clear their neighbours, the toggle's icon drops its ring while on, both dialogs ask first, Cancel sends nothing, the hide dialog names the summon key, and confirming posts what the window and the gateway expect.

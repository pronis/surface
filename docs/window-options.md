# Window options: a less available orb

The always-on window draws an orb in the corner of the screen. Two controls make it less present, and a third fills the screen with the cockpit. They live in the cockpit's header, in the window menu, and only appear when the cockpit is open inside that window; in a plain browser tab they are hidden, because there is no window to change.

## The header icons

The icons right of the model picker run from this page out to the whole box, the way most applications order a toolbar: first the look of the page (the theme), then the computer (power with its daily times, the "…" menu when the window is narrow), then the microphone, then notices (do not disturb), and last the window menu beside the face. A small gap separates each group. The music's play button is not in this row: it starts the line under it, left of the playlist menu, the track's name and its volume, as a music player keeps them together.

The power button and the small arrow beside it are one split button: the left part arms shutting down after the last activity, the arrow opens the daily times.

**Do not disturb** is the sign phones use for it, a circle with a bar across: an outline while it is off, the circle filled amber with the bar cut out while it is on, the same on the orb (`docs/notifications.md` in hai-os says what it holds back).

The theme button (a sun) steps through the themes in turn: Dark, Light blue, Synthwave (violet-black and magenta) and Cyberpunk (phosphor green on a blue-black ground), then Dark again. Hovering it also opens a list of every theme by name under it, the one in use ticked, so any theme is one click away; its hover help names the theme on screen and the next one; it is lit while any theme but Dark is on. The choice is kept in this browser, and the orb follows it, drawn light only for Light blue. Each theme also sets the frame around every panel: a thin line of its own colour a few pixels outside the panel's edge, a band behind the panel's name, and a soft shadow under it, so the background, a panel, its heading and its rows read as four different shades.

The tools used now and then sit together behind one button drawn as a small window, just right of the power button, at every window width. Hovering that button opens them in a small menu under it, and moving the pointer away closes it; a click keeps the menu open until a second click (or a click on the "…" button) closes it, for a touch screen or the keyboard. Only one menu is open at a time. Its first line is this page's tools: restart what changed (below), edit the layout (a pencil) and the Marketplace (a plus). Its second line is the window's. While the layout is being edited the menu's button is lit, since the pencil that ends editing is inside it; edit mode's own two buttons (fit the page, restore the shipped layout) appear in the row left of it. In the window the second line holds:

| Icon | What it does |
| --- | --- |
| **Fullscreen** (four corners) | A toggle, the same as pressing F11 in the cockpit: it fills the screen with the cockpit, scaled up rather than laid out wider, and a second press puts the window back at its size. While it is on the icon lights up. Remembered like F11 (see below). |
| **Small orb** (ring with a dot) | A toggle. While it is on the icon loses its ring and is the dot alone, the small orb itself, rather than lighting up the way the power button does when armed. The closed window is drawn as small as the face in the cockpit's header (51 CSS pixels wide), with no dock under it. Off by default. A right click on the closed orb switches it too, in both directions. |
| **Hide the window** (window with a bar) | Asks first, in a dialog naming the ways back: the tray icon, the summon key the window reports (not hard-coded) and the timer's minutes. Confirm hides the whole window until you bring it back (see below); Cancel does nothing. Never remembered: restarting the window always shows it. |

The **Shut down HAI OS** icon (a square) is in the same menu everywhere, a browser tab included, where it is the second line's only icon. Its dialog says it stops the window, the cockpit, the gateway and the background jobs, closes the terminals (each is remembered and reopens resumed when a cockpit next connects) and that it is started again with `haictl up` in a terminal or at the next login. Confirm sends `stack.down`; the gateway checks the principal is the cockpit's and runs `haictl down` in a transient user unit a couple of seconds later.

The menu is the same in a narrow cockpit as in a wide one: when the "…" menu folds the theme, do not disturb and power buttons away, the window menu's button stays where it is. On a page narrower than the window allows (a phone, under 480 pixels), both menus hang from the right end of the row rather than from their button, so they stay on screen. The shut down icon in it is not the power button, which powers the computer off.

The **Restart what changed** icon (a circular arrow), first in the window menu, brings the running interface up to the code on disk. It does not wait for work in flight the way a timed sync does: a research run, a coding step, a model benchmark's call or an answer still being written is cut off. The gateway asks git_sync which services' committed code changed since they started, and git_sync restarts those alone a couple of seconds later, as it would on its next run anyway. The page then reloads: at once when nothing needed a restart (a change to the cockpit's own pages needs only that), or after six seconds when something is restarting, so the services are back first. Hovering shows what is restarting, or why it could not. The icon turns amber when pressing it now would cut something off, and so does the window menu's button, so the warning shows while the menu is closed; amber is a warning, not a request to press it. Hovering it then names each piece of work and the service it runs in (for example "hai-context: a model call is in flight"), and a click while it is amber only shows that list under the icon: a second click within six seconds restarts anyway, and otherwise nothing happens. The cockpit asks every ten seconds, while the page is on screen, using the same check a timed sync uses to decide what to wait for, so a piece of work that check cannot see does not turn it amber. Edits that are not committed yet are not seen. The icon, and the window menu's button with it, turns dark green when a commit has landed since this page loaded, so the page is running older code than the checkout; the window checks once a minute. The dot on the orb's edge does the same: bright green is a healthy box, dark green a healthy box whose orb page is older than the checkout. Opening the cockpit and closing it again loads the new one. Closing the cockpit to the orb and opening it again does not reload it: the page is loaded once and only hidden and shown after.

Small orb is saved per box in `~/.local/state/hai/window.json` under `options`, beside the cockpit's saved size, so each machine keeps its own. It applies immediately and needs no restart. F11's fullscreen is saved there too, under `options` as `full`: once you press F11 or the fullscreen icon in the cockpit, every later open of the cockpit, after a restart included, fills the screen, until F11 or the icon takes it out again. Escape back to the orb does not clear it. (A saved `still`, from the retired "Orb stays put" option, is ignored: a drag already snaps back on Hyprland and nothing else moved the orb, so it did almost nothing.)

## The orb's face

The orb can wear one of three faces. Whichever is chosen, the ring keeps its colour for each state, so you can still tell at a glance what it is doing:

- **classic**, the default: two glowing lamp eyes and a mouth that changes shape with each state.
- **axela**: almond eyes with a cat-eye flick. At rest they close into smiling crescents, and while it thinks the ring stays whole and a band of light circles round it.
- **lantern**: the look the local model asked for when it was shown the classic face. It is a glass orb shading from indigo to a sunset glow, rippling at the edge. The eyes shimmer under arched brows, the mouth moves as a soft wave, and starlight dots replace the ring. While it listens, neon ivy grows up its left edge, and a small keyhole glows low on the left.

The face is saved for each computer separately, as `"face"` in `~/.local/state/hai/window.json` (for example `"face": "axela"`). Nothing in the interface sets it yet, so to change it you edit that file by hand and then restart the window with `systemctl --user restart hai-window`. A name the window does not recognise falls back to the classic face. A cockpit opened in a plain browser tab, outside the window, always shows the classic face.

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

/* What the tours say: fixed text, written here and never by a model (ENGINEERING.md, a
   model may oversee a run, never be needed for it). tour.js plays them; each step's text
   is read aloud when the box speaks and written into the live talk as the box's own
   message (tour.say), so the model can answer questions about it afterwards.

   A step: `title`, `text` (said and shown, so it reads as speech: first person, no
   formatting), `target` (a selector or a function returning the element to ring; none
   centres the card), and at most one action run before it shows: `page` (a page id),
   `library` (a library tab id), `doc` ({id, title, blurb}, a library entry), `market` (a
   Marketplace tab), `menu` (the window menu opened), `edit` (edit mode on). `dim: false`
   rings the target without darkening the page, for a step that is about the page behind it.
   `press: true` marks a step that rings a control the next step uses: the card says "Click
   it, or press Next", and a click on it moves on instead of doing its own thing.
   Next never just drops the person somewhere: a step that changes the page or opens or closes
   the library, the Marketplace, the menu or edit mode comes after a `press` step ringing the
   control that does it (cockpit/selftest.py fails one that does not), so a step usually says
   what is in front of you while it rings the way onward.
   `when` (a function) keeps a step only where it holds when the tour starts, such as inside
   the desktop window. `end: true` marks the last step: its card offers "Ask here" (Talk's
   box) and "Keep discovering" instead of Back and Next.

   `welcome` is the first-run tour the gold cue around the face starts; every other key is
   a panel's `data-surface`, and that panel's heading gets a tour button beside its "?",
   except `edit`, which belongs to no panel and is started from the palette.
   Every fact here comes from the panel's `?` page; a step that names a button or a file is
   checked against the code before it ships (docs/plans/first-run-tour.md). */

import { NAME } from "./name.js";

const launcher = (key) => () =>
  [...document.querySelectorAll("#terminal-launchers > button")].find((b) => b.firstChild?.textContent === key)
  || document.getElementById("terminal-launchers");
const mode = (id) => `#modes button[data-mode="${id}"]`;
const marketTab = (id) => `#market-tabs .reader-tab[data-tab="${id}"]`;
// The first panel showing on this page, as edit mode decorates it (edit.js).
const panel = (part) => () => {
  const item = [...document.querySelectorAll("#grid [data-surface]")]
    .find((n) => n.getBoundingClientRect().width > 0 && n.querySelector(":scope > .edit-desc"));
  return part ? item?.querySelector(`:scope > ${part}`) : item;
};

// The heading of the first panel on this page showing both its tour button and its "?" whole:
// a narrow panel's heading can push them out of sight.
const helped = () => [...document.querySelectorAll("#grid section[data-surface] > h2 > .tour-btn + .doc-btn")]
  .find((q) => {
    const h = q.parentElement.getBoundingClientRect(), b = q.getBoundingClientRect(), t = q.previousElementSibling.getBoundingClientRect();
    return b.width > 0 && t.width > 0 && t.left >= h.left && b.right <= h.right && b.bottom <= innerHeight;
  })?.parentElement;

const PENCIL = { title: "Edit the layout", menu: true, target: "#head-edit", press: true,
  text: "The pencil in the window menu starts edit mode, where the interface becomes yours to change." };

const HANDBOOK = { id: "handbook", title: `${NAME} — Documentation`,
  blurb: `What ${NAME} is and why, for someone meeting it for the first time` };
const COLLABORATING = { id: "collaborating", title: "COLLABORATING.md",
  blurb: "The current state for anyone building on it or running their own box" };

// Edit mode, shown in the welcome tour and replayable on its own (`edit`).
const EDITING = [
  { title: "Move and resize", edit: true, target: panel(),
    text: "You're in edit mode now. Drag a panel to move it, and pull the grip in its corner to resize it. "
      + "Every change is saved as you make it. The line across a panel says what it is for: click it to rewrite it." },
  { title: "Remove a panel", edit: true, target: panel(".edit-del"),
    text: "The cross takes a panel off this page. Nothing is lost: it waits in the list of panels to add, "
      + "under Not on any page." },
  { title: "Add a panel", edit: true, target: "#grid", dim: false,
    text: "Point at any empty cell and a plus appears there. It lists every panel not on this page, grouped by kind, "
      + "and pointing at a name shows that panel in place before you pick it. A blank text box is there too, for your own words." },
  { title: "Pages", edit: true, target: "#modes",
    text: "Each page now has a pencil to rename it and a cross to delete it, which asks for a second click. "
      + "The plus at the end of the strip adds a new page." },
  { title: "Fit and restore", edit: true, target: "#edit-fit",
    text: "Beside the window menu, this button fits this page to the window, "
      + `and the one next to it puts back the layout ${NAME} shipped with, after a second click.` },
];

// Edit mode is left the way it was entered, so the tour never just switches it off under you.
const LEAVE_EDIT = [
  { title: "Leaving edit mode", edit: true, target: "#head-win", press: true,
    text: "Edit mode stays on until you leave it. Open the window menu again." },
  { title: "The pencil again", edit: true, menu: true, target: "#head-edit", press: true,
    text: "The pencil leaves edit mode, and Escape does the same." },
];

export const TOURS = {
  welcome: {
    title: "Welcome",
    steps: [
      { title: "Welcome", target: "#avatar-canvas", press: true,
        text: "Hello, I'm the box you just installed. This tour shows you around the cockpit in about eight minutes. "
          + "Everything I say is also written into Talk, our conversation on the Cockpit page, "
          + "and the tour ends there so you can ask me about any of it. "
          + "When I ring something, click it yourself or press Next. Let's start with my face. "
          + "Jump around with the dots, or end the tour with Escape." },
      { title: "The library", library: "how-to", target: "#reader",
        text: "My face opens the library: every guide and document on this box in one place. "
          + "How-to holds the guides. Documentation explains each part, starting with The box. "
          + "Instructions holds the files every agent here is handed, and you can edit them. "
          + "Control K jumps to any page or panel by name." },
      { title: "The guides", library: "how-to", target: () => document.querySelector("#reader .reader-pane:not([hidden])"),
        text: "Each guide here does one job from start to finish: your first box, connecting your Google account "
          + "and your messaging apps, finding out what is broken, backing up, sharing the box over Tailscale, "
          + "and working on it with a coding agent. They are in the order a newcomer needs them." },
      { title: "The main document", doc: HANDBOOK, target: "#reader",
        text: `The first guide is the main document: what ${NAME} is, why it exists and how its parts fit. `
          + "The name at the top left of the cockpit opens it too. Its list of sections jumps to any part, "
          + "and Share saves the whole page as one file you can send to someone." },
      { title: "Working on it together", doc: COLLABORATING, target: "#reader",
        text: "COLLABORATING is the page to read before changing anything. Many people run this on their own machines, "
          + "so a disagreement usually becomes a setting with a safe default, anything risky ships switched off, "
          + "and a new feature most likely starts as an addon. A bug fix goes straight in once the repository's check passes; "
          + "a change to how something works goes through a pull request, with its reasons in DECISIONS." },
      { title: "Closing the library", doc: COLLABORATING, target: "#reader-close", press: true,
        text: "Close puts the library away and brings you back to the cockpit. "
          + "Whatever you were reading is still in the library next time." },
      { title: "Four pages", target: mode("morning"), press: true,
        text: "The cockpit has four pages, switched with these tabs or the keys 1 to 4. "
          + "Home is your day: the clock, the night's mail and today's agenda. "
          + "From five in the evening it turns to your journal and the day's review." },
      { title: "Setup", page: "morning", target: mode("setup"), press: true, dim: false,
        text: "Setup is how the box runs: the background jobs and when they run next, the local model, "
          + "lending it to friends, the agent gate that says what agents may do on their own, "
          + "and the knowledge the box has read in." },
      { title: "The model that answers", page: "setup", target: "#model-select",
        text: "This menu picks what answers you. This computer's model comes first. Under it come a model box plugged into it, "
          + "your other computers and the models friends lend you; cloud models, paid per token, "
          + "and a Claude subscription come last. Above them, no model stops the local one, "
          + "load when needed lets it sleep until it is asked, and share with friends lends it out. "
          + "A greyed row says why when you point at it, and cloud spending stays under the trust dial's caps. "
          + "The Local model panel here says which work each model is cleared for." },
      { title: "Lending and borrowing", page: "setup", target: 'section[data-surface="sharing"]',
        text: "Sharing lends your loaded model to friends on your Tailscale network, through a door that only answers chat. "
          + "You pick who may use it, each friend's daily limit, and who goes first when you both want it. "
          + "It works the other way too: a friend's box added here puts their model in your menu." },
      { title: "Coding", page: "setup", target: mode("coding"), press: true, dim: false,
        text: "Coding is where agents work. The terminal starts Claude Code, omp and the coding lane in tabs "
          + "that survive a reload. Beside it are what just happened, your past sessions and the trust dial. "
          + "That page has the longest tour of its own." },
      { title: "Cockpit", page: "coding", target: mode("cockpit"), press: true, dim: false,
        text: "Cockpit is where you talk to me: past talks on the left, the live one on the right, "
          + "with your vault's latest notes and what I remember beside them." },
      { title: "The window menu", page: "cockpit", target: "#head-win", press: true,
        text: "This button opens the window menu: restart what changed, edit the layout, the Marketplace, "
          + `fullscreen, the small orb, hide, and shutting ${NAME} down.` },
      PENCIL,
      ...EDITING,
      ...LEAVE_EDIT,
      { title: "The Marketplace", menu: true, target: "#head-market", press: true,
        text: "The plus beside the pencil opens the Marketplace, where the box grows." },
      { title: "Addons", market: "addons", target: marketTab("addons"),
        text: "Addons switch whole features on. "
          + "Research, desktop hands and the morning brief are on already; money, desktop senses, events and news, "
          + "voice and messages wait for you. Switching one on installs it in the background, "
          + "and switching it off never deletes anything." },
      { title: "Companions", market: "addons", target: marketTab("companions"), press: true,
        text: `Companions are the programs that live beside ${NAME}: Obsidian for your notes, Syncthing, ActivityWatch, `
          + "Zed, Claude Code, omp, Tailscale, Sunshine and a few more. Install any of them from here, "
          + "and the box keeps them up to date." },
      { title: "Blueprint", market: "companions", target: marketTab("blueprint"), press: true,
        text: "The blueprint draws every part of the system as a slot: what fills it now, "
          + "and the alternatives that were weighed for it. To change a part, ask an AI from right there." },
      { title: "Closing the Marketplace", market: "blueprint", target: 'dialog[data-panel="marketplace"] > .lift-close', press: true,
        text: "That is the blueprint. Close puts the Marketplace away and brings you back to the page." },
      { title: "Under the hood",
        text: "Under all of this runs OpenJarvis, an open agent engine, in our own fork, EvolveJarvis. "
          + "It owns the tools I use, and the terminal's openjarvis button opens its own page." },
      { title: "Closing to the orb", when: () => Boolean(window.webkit?.messageHandlers?.hai),
        text: "A right click anywhere in the cockpit closes it back to the orb, and a click on the orb opens it again. "
          + "A right click on a notification card puts it away without opening it." },
      { title: "Tours any time", target: "#tour-main",
        text: "This play button under my face plays this tour again." },
      { title: "Help on every panel", page: "cockpit", target: helped,
        text: "Every panel has a question mark in its heading that opens its own page in the library. "
          + "Some, like this one, also have a play button beside it, for a shorter tour of that panel." },
      { title: "Talk", page: "cockpit", target: 'section[data-surface="talk"]', end: true,
        text: "This is Talk, where we end. You write to me here, and every step of this tour is already in this conversation. "
          + "Ask me something, or keep looking around." },
    ],
  },

  edit: {
    title: "Edit layout",
    steps: [PENCIL, ...EDITING, ...LEAVE_EDIT],
  },

  terminal: {
    title: "Terminal",
    steps: [
      { title: "Launchers", target: "#terminal-launchers",
        text: "This row starts coding agents. The cockpit never sends a command: it sends a launcher's name, "
          + "and the box starts the one program written under it. Once a program runs, you type into it freely." },
      { title: "claude", target: launcher("claude"),
        text: "claude starts Claude Code with your own account and settings. When it asks permission, "
          + "the same question shows up in the cockpit's approvals, so you can answer it from anywhere. "
          + `Its variant claude-hai starts it with the shared ${NAME} setup instead of yours: `
          + `the rules, hooks and plugins we advise for working on ${NAME}.` },
      { title: "omp and omp-hai", target: launcher("omp"),
        text: "omp starts the oh-my-pi coding agent as you configured it. Click it once and a card lists its variants. "
          + "omp-hai sends every model call through hai-context, counted and logged, to your model box or this computer, "
          + "and checks every tool call at the permission gate first. omp-cloud runs on a ChatGPT plan." },
      { title: "coder", target: launcher("coder"),
        text: "coder hands a goal to the coding lane instead of opening a tab. A strong model plans it, "
          + "a cheaper one, ideally your local model, does each task in a fresh context, a judge grades every task, "
          + "and the work lands on its own hai-coder branch. A notification tells you when it ends." },
      { title: "openjarvis", target: launcher("openjarvis"),
        text: "openjarvis starts the engine if it is down and opens its own page in your browser. "
          + "It is the same engine that answers in Talk, with its agents and settings in full." },
      { title: "Checks", target: launcher("doctor"),
        text: "doctor, status and smoke run a check once: what every part says about itself, what is up, "
          + "and one test end to end. install runs the installer again. Their output stays on screen." },
      { title: "Tabs", target: ".term-tabrow",
        text: "Every session is a tab that outlives a reload of this page. stop is the only way to end one, "
          + "and save keeps it under Past sessions." },
      { title: "Folders and your own", target: "#terminal-dirs",
        text: "This row picks the folder the next launcher starts in. "
          + "The plus at the end of the launchers adds your own: a fixed command, frozen once." },
      { title: "How far they go", target: 'section[data-surface="trust"]',
        text: "How far these agents may go without asking you is set by the trust dial. It has a tour of its own." },
    ],
  },

  trust: {
    title: "Trust",
    steps: [
      { title: "One dial", target: "#trust-dial",
        text: "One dial answers one question: how much you trust the box to act without you. "
          + "watch, assist, partner and unsafe each set the cloud spending caps, the local tokens for background work, "
          + "and what agents may run without asking. A fresh box starts on assist." },
      { title: "The caps", target: "#trust-caps",
        text: "These are the money caps for the position you picked: per task, per day and per month. "
          + "Type over one to hold your own number, empty it to go back to the preset. "
          + "The bar is today's spending against the daily cap." },
      { title: "unsafe", target: "#trust-dial",
        text: "unsafe is partner plus one thing: Claude Code in the terminal runs without its permission prompts. "
          + "It never opens the cloud any further." },
    ],
  },

  talk: {
    title: "Talk",
    steps: [
      { title: "Your talks", target: "#talk-list",
        text: "Past talks are on the left, the latest answered first, and the live one is on the right. "
          + "New talk starts a fresh one, and after ten quiet minutes it does so by itself." },
      { title: "Writing", target: "#compose-input",
        text: "Type here; Enter sends. Talk, beside Send, is the microphone." },
      { title: "agent", target: "#compose-mode",
        text: "In agent mode I have my tools and my memory, and anything that needs your yes comes as an approval card. "
          + "One completion is a single answer with no tools." },
      { title: "tools", target: "#compose-tools",
        text: "tools lists every tool the engine lets me use, each with a tick box, so you choose what I may reach." },
      { title: "speak", target: "#compose-voice",
        text: "speak reads my answers aloud on this box, typed or spoken questions alike, when the box has a voice." },
      { title: "Ask me about the box", target: 'section[data-surface="talk"]',
        text: "Before each answer I read the parts of these documentation pages that match your question, "
          + "so ask me how anything here works." },
    ],
  },

  model: {
    title: "Local model",
    steps: [
      { title: "This computer's model", target: "#board-model",
        text: "This tile says which model file this computer serves, its size and its token window, "
          + "and what each model box of yours is running now." },
      { title: "Who answers", target: "#model-select",
        text: "The menu in the header picks what answers chat: a local model, a cloud model paid per token, "
          + "or a Claude subscription. One the box cannot run is greyed, with the reason on hover, "
          + "and cloud spending stays under the trust dial's caps." },
      { title: "Cleared for the work", target: "#board-clearance",
        text: "Each model is cleared for kinds of work, such as code, research, chat or memory, from tests rather than guesses, "
          + "and work goes only to a model cleared for it." },
    ],
  },

  sharing: {
    title: "Sharing",
    steps: [
      { title: "Lending your model", target: 'section[data-surface="sharing"]',
        text: "Sharing lends your loaded model to friends on your Tailscale network, through a narrow door "
          + "that only answers chat. No file, memory or terminal of yours can be reached through it." },
      { title: "Who may use it", target: "#sharing-guests",
        text: "Tailscale decides who can reach your box; this list decides who may use the model, "
          + "each friend with a daily token limit. There is no key to leak: removing a friend takes effect on their next request." },
      { title: "Who goes first", target: "#sharing-priority",
        text: "When you both want the model, you pick who goes first: strict makes friends wait while you use it, "
          + "turns lets a friend in after a number of your requests." },
      { title: "Friends' models", target: "#sharing-remotes",
        text: "It works the other way too: add a friend's box under friends' models you use, "
          + "and their model joins your model menu. Your agent and its tools stay on your machine." },
    ],
  },

  jobs: {
    title: "Background",
    steps: [
      { title: "On a schedule", target: "#jobs-list",
        text: "Everything the box runs on a schedule is listed here: the dream, the mail rating, the jobs you add. "
          + "Each row says when it last ran, how that ended and when it runs next, with a Run now button." },
      { title: "The runner", target: "#jobs-head",
        text: "A timer passes over this list every five minutes and starts each job whose turn has come. "
          + "If it reads runner stopped, none of these jobs run." },
      { title: "Every run", target: "#jobs-runs",
        text: "runs opens the run ledger: every run a job, a talk or an agent made, with its time and cost." },
    ],
  },

  memory: {
    title: "Memory",
    steps: [
      { title: "Split by who wrote it", target: "#board-memory",
        text: "My memory is split by who wrote it. What you decided can become an instruction, "
          + "what an agent learned becomes a page it can look up, and what someone else wrote is only ever quoted. "
          + "This panel lists each kind, counts it, and says how many writes wait for your approval." },
      { title: "Where it lives", target: "#board-memory",
        text: "Click a kind's name to open where it lives: the memoryfield opens in Obsidian, the others in the file manager." },
    ],
  },
};

/* What the tours say: fixed text, written here and never by a model (ENGINEERING.md, a
   model may oversee a run, never be needed for it). tour.js plays them; each step's text
   is read aloud when the box speaks and written into the live talk as the box's own
   message (tour.say), so the model can answer questions about it afterwards.

   A step: `title`, `text` (said and shown, so it reads as speech: first person, no
   formatting), `target` (a selector or a function returning the element to ring; none
   centres the card), and at most one action run before it shows: `page` (a page id),
   `library` (a library tab id), `doc` ({id, title, blurb}, a library entry), `market` (a
   Marketplace tab), `menu` (the window menu opened). `dim: false` rings the target without
   darkening the page, for a step that is about the page behind it.

   `welcome` is the first-run tour the gold cue around the face starts; every other key is
   a panel's `data-surface`, and that panel's heading gets a tour button beside its "?".
   Every fact here comes from the panel's `?` page; a step that names a button or a file is
   checked against the code before it ships (docs/plans/first-run-tour.md). */

const launcher = (key) => () =>
  [...document.querySelectorAll("#terminal-launchers > button")].find((b) => b.firstChild?.textContent === key)
  || document.getElementById("terminal-launchers");
const mode = (id) => `#modes button[data-mode="${id}"]`;
const marketTab = (id) => `#market-tabs .reader-tab[data-tab="${id}"]`;

export const TOURS = {
  welcome: {
    title: "Welcome",
    steps: [
      { title: "Welcome", target: "#avatar-canvas",
        text: "Hello, I'm the box you just installed. This tour shows you around the cockpit in about three minutes. "
          + "Everything I say is also written into Talk, so you can ask me about it afterwards. "
          + "Skip any step with the arrow keys or the dots, or end the tour with Escape." },
      { title: "Home", page: "morning", target: mode("morning"), dim: false,
        text: "The cockpit has four pages, switched here or with the keys 1 to 4. "
          + "Home is your day: the clock, the night's mail and today's agenda. "
          + "From five in the evening it turns to your journal and the day's review." },
      { title: "Setup", page: "setup", target: mode("setup"), dim: false,
        text: "Setup is how the box runs: the background jobs and when they run next, the local model, "
          + "lending it to friends, the agent gate that says what agents may do on their own, "
          + "and the knowledge the box has read in." },
      { title: "Coding", page: "coding", target: mode("coding"), dim: false,
        text: "Coding is where agents work. The terminal starts Claude Code, omp and the coding lane in tabs "
          + "that survive a reload. Beside it are what just happened, your past sessions and the trust dial. "
          + "This page has the longest tour of its own." },
      { title: "Cockpit", page: "cockpit", target: mode("cockpit"), dim: false,
        text: "Cockpit is where you talk to me: past talks on the left, the live one on the right, "
          + "with your vault's latest notes and what I remember beside them." },
      { title: "Finding your way", target: "#link",
        text: "The name up here opens the main document: what HAI OS is, why it exists and how its parts fit. "
          + "Every panel's question mark opens that panel's own page, "
          + "and Control K jumps to any page or panel by name." },
      { title: "The library", library: "how-to", target: "#reader",
        text: "Clicking my face opens the library. How-to holds the guides, starting with your first box. "
          + "Documentation explains each part, starting with The box. "
          + "Instructions holds the files every agent here is handed, and you can edit them." },
      { title: "Working on it together", doc: { id: "collaborating", title: "COLLABORATING.md",
        blurb: "The current state for anyone building on it or running their own box" }, target: "#reader",
        text: "COLLABORATING is the page to read before changing anything. Many people run this on their own machines, "
          + "so a disagreement usually becomes a setting with a safe default, anything risky ships switched off, "
          + "and a new feature most likely starts as an addon. A bug fix goes straight in once the repository's check passes; "
          + "a change to how something works goes through a pull request, with its reasons in DECISIONS." },
      { title: "Make it yours", menu: true, target: "#head-edit",
        text: "The interface is yours to change. In the window menu, the pencil starts edit mode: "
          + "drag and resize panels, remove one with its cross, add one from the plus on an empty cell, "
          + "add a whole page, or click a panel's description to rewrite it. Escape leaves edit mode." },
      { title: "Addons", market: "addons", target: marketTab("addons"),
        text: "The plus beside the pencil opens the Marketplace, where the box grows. Addons switch whole features on. "
          + "Research, desktop hands and the morning brief are on already; money, desktop senses, events and news, "
          + "voice and messages wait for you. Switching one on installs it in the background, "
          + "and switching it off never deletes anything." },
      { title: "Companions", market: "companions", target: marketTab("companions"),
        text: "Companions are the programs that live beside HAI OS: Obsidian for your notes, Syncthing, ActivityWatch, "
          + "Zed, Claude Code, omp, Tailscale, Sunshine and a few more. Install any of them from here, "
          + "and the box keeps them up to date." },
      { title: "Blueprint", market: "blueprint", target: marketTab("blueprint"),
        text: "The blueprint draws every part of the system as a slot: what fills it now, "
          + "and the alternatives that were weighed for it. To change a part, ask an AI from right here." },
      { title: "Under the hood", target: "#model-select",
        text: "Under all of this runs OpenJarvis, an open agent engine, in our own fork, EvolveJarvis. "
          + "It owns the tools I use, and the terminal's openjarvis button opens its own page. "
          + "This menu picks the model that answers: the small one on this computer, a model box, a friend's, "
          + "or a cloud model whose spending the trust dial caps. You can lend your own model to friends from the Sharing panel." },
      { title: "Your turn", page: "cockpit", target: "#compose-input",
        text: "That's the tour. Each panel has a tour of its own: the play button beside its question mark, "
          + "or Control K and type tour. Now ask me anything, right here." },
    ],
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
          + "Its variant claude-hai starts it with the shared HAI OS setup instead of yours: "
          + "the rules, hooks and plugins we advise for working on HAI OS." },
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

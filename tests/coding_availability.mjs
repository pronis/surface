import assert from "node:assert/strict";
import { availabilityText } from "../cockpit/coder.js";

assert.equal(
  availabilityText({
    terminal: { readiness: "not_verified", agents: [
      { agent: "claude", availability: "available" },
      { agent: "omp", availability: "unavailable" },
    ] },
    coder: { availability: "not_checked", readiness: "not_verified" },
    live_probe: { state: "not_available", call_made: false },
  }),
  "Availability only: provider setup and a runnable agent are not verified. Terminal — claude: on terminal PATH; omp: not on terminal PATH. Coding lane: not checked. Live provider test: off."
);

assert.equal(
  availabilityText({ terminal: { agents: [{ agent: "claude", availability: "available" }] } }),
  "Availability only: provider setup and a runnable agent are not verified. Terminal — claude: on terminal PATH; omp: not checked. Coding lane: not checked. Live provider test: off."
);

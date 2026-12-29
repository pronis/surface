// Feeds cockpit/notice-stack.js the notices Activity really receives and prints one JSON object
// of the rows they make, for test_notice_stack.py.
import { stackNotice } from "../../cockpit/notice-stack.js";

const REPORT = "A friend sent a chat as a problem report. It is kept for up to 72 hours.";
let row = null;
for (const key of [1, 2, 3, 4, 5]) row = stackNotice(row, REPORT, key, undefined);
const out = { same_text: row };

row = null;
for (const [key, body] of [[1, "Lea: hi"], [2, "Lea: there?"], [3, "Lea: there?"]]) row = stackNotice(row, body, key, undefined);
out.messenger = row;

row = stackNotice(null, "run started", 1, "job-7");
out.ref_update = stackNotice({ ...row, ref: "job-7" }, "run done", 2, "job-7");

console.log(JSON.stringify(out));

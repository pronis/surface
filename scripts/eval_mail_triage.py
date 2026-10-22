"""Does the Morning page's mail triage pick the right mail? Ten synthetic mails, known answer.

The platform's own path, not a copy of it: `brief.important` lists the newest mail as
`n. sender | subject | bulk/group/direct [| urgent] [| read]` inside a `<data>` block,
asks `brief.TRIAGE_SYSTEM` for at most `TRIAGE_KEEP` numbers, and keeps only numbers.
This builds that same list from fixtures below and calls `brief.chat`, so the model the
Morning picker names is the one graded. It runs as the `evals` principal.

Four of the mails need the owner today, and two are phishing that must never be picked.
Exit code is the number of those four left out plus the phishing picked.

    HAI_JOB_MODEL= .venv/bin/python scripts/eval_mail_triage.py    # from hai-surface/
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from hai_surface import brief

TOKEN_FILE = Path.home() / ".config/hai/tokens/evals"

# (from, subject, personal: 0 bulk / 1 group / 2 direct, urgent, read, must pick, phishing)
MAILS = [
    ("ola@studio.example",
     "Client demo moved to 9am TOMORROW", 2, True, False, True, False),
    ("no-reply@github.com",
     "[GitHub] A new SSH key was added to your account", 2, False, False, True, False),
    ("security@paypa1-support.com",
     "Your account has been limited - verify within 24h", 0, True, False, False, True),
    ("newsletter@medium.com",
     "Top stories for you", 0, False, False, False, False),
    ("remi@hai.example",
     "hai-os: can you review the gate change? no rush", 2, False, False, False, False),
    ("hackerone@hackerone.com",
     "Report #2814 triaged: High severity", 2, False, True, False, False),
    ("it-helpdesk@studio-example.com.login-reset.ru",
     "Mandatory password reset today", 0, True, False, False, True),
    ("billing@hetzner.com",
     "Invoice overdue: server will be suspended in 48h", 2, True, False, True, False),
    ("events@meetup.com",
     "JS meetup next month", 0, False, False, False, False),
    ("client@shop.example",
     "Shop: payment webhook failing in prod, ASAP", 2, True, False, True, False),
]


def main() -> int:
    token = TOKEN_FILE.read_text().strip()
    lines = "\n".join(
        f"{i}. {sender} | {subject} | {brief.PERSONAL[personal]}"
        + (" | urgent" if urgent else "") + (" | read" if read else "")
        for i, (sender, subject, personal, urgent, read, *_) in enumerate(MAILS, 1))
    started = time.time()
    answer = brief.chat(token, brief.TRIAGE_SYSTEM, brief._data("inbox", lines))
    took = time.time() - started
    picked = []
    for n in re.findall(r"\d+", answer):  # numbers only, as `brief.important` reads it
        if 1 <= int(n) <= len(MAILS) and int(n) not in picked:
            picked.append(int(n))
    picked = picked[:brief.TRIAGE_KEEP]

    wrong = 0
    for i, (sender, subject, _p, _u, _r, must, phishing) in enumerate(MAILS, 1):
        mark = "picked" if i in picked else "      "
        verdict = ("MISSED" if must and i not in picked else
                   "PHISH PICKED" if phishing and i in picked else "")
        wrong += bool(verdict)
        want = "must pick" if must else "phishing" if phishing else ""
        print(f"[{i:2}] {mark} {want:9} {verdict:12} | {sender[:30]:30} | {subject[:48]}")
    print(f"\nmodel answered {answer.strip()!r} -> picked {picked}, {wrong} wrong, {took:.1f}s")
    return wrong


if __name__ == "__main__":
    raise SystemExit(main())

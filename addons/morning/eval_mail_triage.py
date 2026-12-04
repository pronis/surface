"""Does the Morning page's mail triage pick the right mail? Ten synthetic mails, known answer.

The platform's own path, not a copy of it: `mail_rank.score`, which the morning job calls
on each batch of unread mail with the default criteria note, scores each message 0-10 and
`mail_rank.BAR` or above is Important. Read mail never reaches the model, so the fixtures'
read message is left out here as it is there. The model graded is the one `HAI_JOB_MODEL`
or the Morning picker names. It runs as the `evals` principal.

Four of the mails need the owner today, and two are phishing that must never be picked.
Exit code is the number of those four left out plus the phishing picked.

    HAI_JOB_MODEL= .venv/bin/python addons/morning/eval_mail_triage.py    # from hai-surface/
"""

from __future__ import annotations

import time
from pathlib import Path

from pronis_morning import mail_rank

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
    unread = [m for m in MAILS if not m[4]]
    batch = [{"from": sender, "subject": subject, "personal": personal, "urgent": urgent}
             for sender, subject, personal, urgent, *_ in unread]
    started = time.time()
    scores = mail_rank.score(token, batch, mail_rank.DEFAULT_CRITERIA)
    took = time.time() - started

    wrong = 0
    for i, (sender, subject, _p, _u, _r, must, phishing) in enumerate(unread):
        points = scores.get(i)
        picked = points is not None and points >= mail_rank.BAR
        verdict = ("MISSED" if must and not picked else
                   "PHISH PICKED" if phishing and picked else "")
        wrong += bool(verdict)
        want = "must pick" if must else "phishing" if phishing else ""
        print(f"[{i + 1:2}] {'-' if points is None else points:>2} {want:9} {verdict:12} "
              f"| {sender[:30]:30} | {subject[:48]}")
    print(f"\n{len(scores)} of {len(batch)} scored, {wrong} wrong, {took:.1f}s")
    return wrong

if __name__ == "__main__":
    raise SystemExit(main())

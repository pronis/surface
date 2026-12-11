# Morning brief, mail

This addon sorts your unread mail by how much it matters to you and writes your morning text early, so the Morning page is ready when you open it and never has to wait for a model.

## What switching it on adds

It adds one background job, `morning-brief`, which is on from the start. It runs from 06:00 and then at most every half hour, held back only when the battery is low, and most runs find nothing new and ask the model nothing. It rates your unread mail, then writes the day's morning text once a day. It also adds an Important group at the top of the Mail panel on the Morning page, and a note in your vault called What mail matters.

## How to use it

Open the Morning page. Under the mail, Important lists unread mail rated 7 or more out of 10, at most ten, the best and newest first. A mail loses half a point for each day it waits, and one you have opened is never shown there. Mail that keeps arriving in the same shape, such as a monthly receipt, is marked down, and so are confirmations of something you did and automatic mail, so these reach Important only with a very high rating. Ratings change the order only. No message is hidden by them.

What counts as important is written in plain words in your vault, in the note `Profile/mail.md` inside the prospecting folder (Prospects by default). The job creates it with a starting text the first time. Edit it to say who and what you care about. Changing it, or the model, makes the next run rate all unread mail again. To rate a larger backlog once, raise the mail count in the Background panel, then use Run now. The count is the newest unread messages of each inbox, 30 when unset.

## What it stores and where it stays

Mail is read from the accounts you connected to the engine and from Thunderbird's offline copy for any address the engine does not hold, and it is only read, never changed or marked read. The model that rates it is the one you pick for the job in the Background panel, by default the local model on your own computers. The model is asked only for a score from 0 to 10 per message, and only that number is taken from its answer. The scores, the picks and a short extract of each picked mail's text are kept in a state folder in your home (under `~/.local/state/pronis/brief`) for up to 60 days, or until you read the mail. If you pick a cloud model for the job, the mail text it rates goes to that service, so keep it on a local model if the mail is private.

## Turning it off

Switch the addon off in the Marketplace. The Important group disappears with no error. The morning text is then written when you open the page instead of at six, and it no longer names your mail. Your note and the stored scores stay where they are. You can also keep the addon and turn only the job off in the Background panel.

## When it does not work

If Important is empty, the job may not have run yet, nothing may score 7, or the mail may not be readable. Open the Background panel and read the job's last line, which names how many mails were graded and any mail account that could not be read. An error such as "the mail rating" means no batch could be rated, usually because no local model is reachable. Check the model is running, then use Run now. If an account is missing, connect it in the Mail panel or keep its messages offline in Thunderbird. Developer notes: `docs/mail.md` and `docs/morning.md` in Pronis.

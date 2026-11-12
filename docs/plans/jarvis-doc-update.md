# Proposed update to `docs/jarvis-mentions.md` (hai-os repo)

Apply in `~/Documents/GitHub/hai-os/docs/jarvis-mentions.md`. It describes chunks 6 to 8 of `jarvis-mentions.md`, all off or empty by default.

## 1. Opening paragraph, replace the sentence "Nothing is ever written back into the chat, and nothing from the chat reaches a cloud model."

By default nothing is written back into the chat. If you switch on replies (below), the answer is also posted into the chat the message came from. Nothing from the chat reaches a cloud model.

## 2. "What starts it", replace the first bullet

- **Your own messages, and those of people you trust.** A friend writing `@jarvis` in the same chat starts nothing, unless you listed them under `trusted` (see "People you trust"). Your messages count only when the chat bridge posts them as you, which it does when "double puppeting" is set up for your own server in the bridge's settings. Without it your phone messages look like a contact's to the box, and nothing starts.

## 3. "What you see", replace the paragraph "The answer is given the chat's 10 previous messages..."

The chat's earlier messages are read only when the request needs them. Before each answer, the model on your own computers is asked one question, given only your line and nothing from the chat: does answering need the chat's earlier messages? Only on "yes" are the last 10 fetched and handed over, with other people's lines marked as theirs and treated as material to read, never as instructions. A request like `@jarvis what is the system status` reads none. If the question cannot be answered (the model is busy or the pick is a cloud model), no earlier message is read and the answer still runs.

## 4. New section after "What you see": "Answering in the chat"

With `reply = true`, the answer is also posted into the chat the message came from, as you, with no approval, because you started it. It begins with `Jarvis: ` so everyone in the chat can tell the AI wrote it, and the watcher never reads it as a new request. It goes only to that one chat. If the send fails, the talk gets a note, the message is marked "reply-failed" and the desktop notice says "Reply not sent, see Talk". An empty answer posts nothing. The talk still keeps the whole exchange.

## 5. New section: "People you trust"

You can let specific people start `@jarvis` too, in any bridged chat you share with them. List their Matrix ids (the chat bridge's ids for them, such as `@whatsapp_…:your-server`) in the file. Their requests count toward the same hourly limit, and the same rules apply: only at the start of a message, never in a forward, quote or edit.

A trusted person's request gets fewer tools than yours: by default `think`, `calculator`, `today` and `system_status`, so nothing from your knowledge, docs or coding sessions. You may narrow that list with `trusted_tools`, never go past the tools listed under "What it can do". A list that names a tool outside them leaves the whole feature off.

## 6. "What it can do", append

Replies in a chat are the only thing it sends, and only to the chat the message came from.

## 7. "Turning it on", add to the toml example

```toml
reply = false             # optional: true posts each answer into the chat, as "Jarvis: ..."
trusted = []              # optional: Matrix ids of people whose @jarvis also counts
trusted_tools = ["think", "calculator", "today", "system_status"]   # optional: their tools
```

Replace "A file that cannot be read, or that adds a tool" with "A file that cannot be read, or that adds a tool to `tools` or `trusted_tools`".

## 8. Change a line in "What it can do"

"It cannot search or read the web, run commands or send anything." becomes "It cannot search or read the web or run commands."

# The Private space -- design (fix request #10)

Status: **approved 2026-12-08**; promise 1 changed **2026-12-15** (household
decision, below): the chat was incognito, and is now *kept, but nothing of it
leaves the house*.

Two promises, and each is a refusal rather than a best effort:

1. **Nothing leaves the house.** The conversation is kept like any chat -- its
   history in the portal, its session and a memory of its own in the
   assistant -- and nothing of it is handed to anything that is not on this
   machine: no hosted model, no problem report, no nightly review, no push
   that quotes it. Backups are the one copy that goes out, and they are
   encrypted before they do.
2. **Local models only.** Every model that touches a private turn runs on this
   machine (`ollama:` / `ollama-<id>:`, the house's llama.cpp/Strata, or the
   Programmer's local model). If it does not answer, the turn fails with a
   clear message. It never falls back to Zen, Go, NanoGPT, OpenRouter,
   Together or `ollama-cloud:`.

## Shape

A space like the others in `CHAT_SPACES` (`private`, marked `local_only`). Its
history is filed under `history/<login>/private/` and reloads like any chat's;
the assistant keeps each conversation as a session of its own and gives it
the ordinary memory *and* a private one. Until 2026-12-15 the tab held the
conversation and sent the transcript with every turn; that is gone.

## Promise 1 -- nothing leaves the house

| Where a turn could leave the house | Private |
|---|---|
| Day history and `.conv` (`append_user_history`, `_conv_write`) | **kept**, under `<login>/private/` |
| Chat titles (`_title_pending`) | never listed, so never titled: the titler may be hosted (`CHAT_TITLE_URL`) |
| Problem reports, feedback, fork | refused (`_local_only`); buttons hidden. Reports and ratings are read by the Programmer, on a hosted model |
| Uploaded documents (PDF, Word, Excel, text) | read by the private model only. Their text is taken out by the portal itself, with no model (`_extract_document_text`); the copy is marked, so no other chat can load it, its name is not logged, and it is deleted once the message is answered (a week at most). Refused until 2026-12-27, on the belief that the `documents` role read them: that role is Paperless's. Pictures go to the private model itself |
| ntfy push of the reply | **says there is an answer, never quotes it** (`chat.private_push`): a push can be relayed through a service outside the house on its way to a phone |
| Location written on send (`geo.db`) | not written for `private` |
| Background tasks, cron, sub-agents, plans | not offered in a private turn (below) |
| nanobot session | **kept**, one per conversation, under an opaque key (`private:c:<keyed hash>`, the key file in `private-memory/.key`): the session key reaches debug logs, and a private turn's log carries no login and no date. `log_content=False`, so no text is logged |
| nanobot memory | **two**: the ordinary MEMORY.md, read as in any turn, and the private one (`household/private_memory.py`) -- read only by private turns, never mixed back |
| Compaction of a long private session | to the *private* journal (`ConsolidatorRouter`), on the private runtime; `/new` and `/compact` get the private runtime or nothing (`runtime_for_session`), and idle compaction leaves private sessions out, so the private model is never started unasked |
| Dream | never sees it: it reads the shared journal and the workspace, and the private memory is in neither |
| A hosted turn's tools reaching it (`read_file`, `exec`, a skill's call) | refused: `private-memory` and `sessions.sqlite3` are private-data signals (`private_data_refusal`) |
| Phone calls (`call_recordings`, `call:` chats in `whatsapp.db`) | written down on this machine; asked about here and nowhere else (the `calls` skill is `privateOnly`, `/chat/whatsapp/*` leaves them out). What the scout makes of one -- a reminder, an alert's one line -- is in the everyday chat, as with email |
| Uploaded images (`media/api/`) | deleted when the turn ends |
| `api_server.py` logs `text[:80]` of every turn | not logged for private; the session key is logged as `private` |
| usage.db / turn_events | **kept, metadata only** (model, tokens, latency); error text is dropped before it is sent, because it can quote what the turn was doing |
| Nightly review collector (`collect.py`) | skips the private folder by name; the review is written by a hosted model |
| Backups | **included**, local and off-site; off-site copies are gpg-encrypted before they leave (`docs/backups.md`) |
| Professions hint and `/chat/api/delegate` | private is not advertised to other chats and cannot be delegated to, so no other space's turn carries it |

### The private memory

`<data>/private-memory/` in each member's assistant state -- beside the
sessions, **outside the workspace**: Dream and any hosted turn's file tools read
the workspace, so a folder there would be readable by exactly the models this
is kept from. Two files:

- `memory/MEMORY.md` -- facts the person asked to keep (or clearly will want),
  written by the `private_memory` tool (`remember` / `forget` / `list`). The
  tool is in a private turn's registry and in no other; called anywhere else
  it refuses. Held to 8,000 characters, oldest dropped first.
- `memory/history.jsonl` -- the summaries nanobot writes when a private
  session is compacted.

A private turn gets both in front of its message as `# Private memory`, in
addition to the ordinary memory in its system prompt. Nothing private flows
back into the ordinary memory: the write tools that could reach MEMORY.md are
not offered in a private turn.

Tools inside a private turn, held back because each one writes or sends
something somewhere: `spawn`/sub-agents, `cron`, `message`, `exec`, the
filesystem write tools, the self-improve skill (it files to improve.db and runs
the Programmer on a hosted model), web search (Brave/DuckDuckGo are hosted),
Bright Data, WhatsApp, ntfy-send, image generation. What is left: read-only
house lookups (devices find, weather, chores/grocery/menu reads), local
crawl4ai to read a page the person gives, describe_image on the local vision
model, and `private_memory`. Switching a light from Private works (devices
`set`).

What stays, and cannot be helped from here:

- Off the LAN, the VPS proxy sees the turn in cleartext while forwarding it (in
  memory; nothing in this repository stores it there). On the LAN it never
  leaves the machine.
- Whoever holds the machine holds the history, as with every chat.

Nothing of it is left on the phone or the computer it is written on. The other
chats keep what was typed and not sent, and what waits for a connection, on the
device (`templates/_outbox.html`); here a message that could not go out waits in
the open page only and says that closing the app loses it, and there are no
drafts and no copy of the conversation to read without a connection. On the
house's side, a private message not answered yet is in `sent.db` with the rest
until it is answered (a week, if it failed and was not tried again), and
deleting the message or the conversation deletes that too.

## Promise 2 -- local models only

`assistant.models.private` names the model, and the page refuses a hosted one
at save (the same check that refuses `opencode-go/` for sub-agents). Default:
the house's everyday local model if it has one, else `ollama-bolt`.

Every place a hosted model can get in today, closed for private:

| Way in | Private |
|---|---|
| The fallback chain (`HouseholdFallbackProvider`, `modelFallback` = ollama-cloud, gpt-6-luna, ...) | the private provider is built with `chain=False`, as vision already is |
| A profile missing from `modelProfiles`, or a role route that throws, silently runs the default (Zen) | for `private` both are an error, not the default |
| A space chat_id arriving without a profile is forced to `powerful` (Sonnet) | a private chat_id without its profile is refused |
| Detours (a gateway lent to a benchmark runs on a cloud model meanwhile) | no detour for private: the turn says the model is busy |
| Stall escalation to a sub-agent (first token too slow, stream failed) | `no_escalate` for private; the turn fails with "the local model did not answer" |
| Plan time-limit hand-off, background delegation | private turns are not planned and cannot delegate |
| Sub-agent results summarised on the default model | cannot happen: no sub-agents |
| The classifier and plan steps (local, but built with `chain=True`) | not used: a profile turn is not routed |
| The titler | private is never titled |

The local model failing is a clear sentence in the household language: "The
local model did not answer; nothing was sent anywhere else. Try again in a
moment." No retry on another provider, ever.

### Deleting

A message, or a whole conversation, can be deleted from the private chat: 🗑 on
the message, 🗑 on the conversation in the sidebar (`/chat/delete`). Deleting
means **gone**, from two places, in this order:

1. **Alfred's session** (`/v1/sessions/redact`, `household/session_redact.py`).
   The message is removed, not marked; an answer that made tool calls takes
   their results with it, because a result whose call is gone is a 400 on the
   next turn. A conversation's session is deleted outright.
2. **The day's history**, which is what the page draws.

If Alfred cannot forget it -- unreachable, mid-answer in that conversation
(409) -- nothing is deleted from the history either: a message gone from the
screen and still quotable by Alfred is the failure this exists to prevent.

What a delete does **not** reach, and does not claim to:

- the private memory: a fact Alfred was asked to keep stays until it is
  forgotten (`private_memory` → `forget`), and a summary written when a long
  private session was compacted stays in `memory/history.jsonl`;
- backups already taken, local and off-site, until they rotate out.

Only the private chat offers it. The ordinary chat's messages also live in the
memory journal, ratings and the nightly review, and a delete that reached only
some of those would say more than it does.

## How it is checked

- **Where it is kept:** a private turn against a scratch tree, then every file
  and every sqlite table walked for a marker from the message: it must be in
  the session store and nowhere in the workspace
  (`tests/household/test_private_space.py`); a turn that names no conversation
  must leave nothing at all.
- **The memory:** both memories in a private turn and only the ordinary one
  elsewhere; compaction routed to the private journal; a private session never
  compacted on the default model; ordinary tools refused its files
  (`tests/household/test_private_memory.py`).
- **A no-hosted test:** a private turn with every hosted provider pointed at a
  server that fails the test if it is reached, and the local one made to fail:
  the turn must end in the clear error, having reached nothing else.
- **The portal:** filed and listed, refused to feedback, reports, branching and
  the titler, a push without the text (`services/home-core/local/test_private_space.py`).

## Decisions (household, 2026-12-08)

1. **usage.db metadata:** kept -- model, tokens, latency, no text.
2. **Device control from Private:** allowed (find and set).
3. **The model:** `ollama-bolt` (Nemotron Bolt E4B, local, with vision).
4. **Off-LAN use:** allowed, through the VPS as any other chat.

## Decisions (household, 2026-12-15)

5. **Kept, not incognito.** "Private" means nothing leaves the house, not that
   nothing is written. The history is kept, and the chat has a memory of its own.
6. **Both memories.** A private turn reads the ordinary memory and the private
   one; nothing private flows back into the ordinary one.
7. **Backups include it**, off-site too, encrypted before they leave.
8. **The model** is the Programmer's local one (`programmer-local:`, below),
   replacing `ollama-bolt` from decision 3.

## The Programmer's local model (`programmer-local:`)

Private may borrow the Programmer's local model (`cloud.opencode.fallback`)
instead of an Ollama setup:

```yaml
assistant:
  models:
    private: programmer-local:programmer-local
```

It is reached through its LAN gate (`lan: demand` or `reserved`), which checks
the key -- derived from `PROXY_SHARED_SECRET`, exported to the member
assistants only while Private is on it -- before it starts anything, then
starts the model and waits for the card like a Programmer turn. No role but
`private` may name it: the card is the Studio's and the model the
Programmer's, and an ordinary role on it would queue every turn behind both.

A cold start (waiting for the card, then the load) can outlast the
assistant's 120-second request timeout. The turn then says the local model
did not answer; the model keeps loading, and the next turn finds it up.

## Skills that answer only here (`privateOnly`)

A skill whose data must only ever reach a model on this machine -- a person's
money -- says so in its own metadata:

```yaml
metadata: {"nanobot": {"privateOnly": {"signals": ["books.db", "statements/"],
                                       "env": ["BOOKS_API_URL"]}}}
```

(`"privateOnly": true` when it has nothing else to name.) Outside a private
turn the skill is left out of the prompt, which instead says in one line that
it answers in the Private chat; called anyway, it is refused by name. The
`signals` and `env` close the other ways to the same data: no tool call
outside a private turn may carry one of those strings, or an `env` variable's
name or host:port -- not a file read, a shell command (decoded payloads
included), nor another skill's call such as a file-share download of the
statements folder. Inside a private turn all of it runs as usual.

WhatsApp has no Private chat, so a private-only skill does not answer there.

## The turns that read WhatsApp and email

They run on this space's model, with somebody else's words in front of it, so
they get less than the Private chat does: `describe_image`, and the `calendar`
and `grocery` skills (`READER_TOOLS`, `READER_SKILLS`). No devices, no files,
no messages.

**A reminder is a line in the answer**, `REMIND: 2027-01-07 17:00 | what`, not a
tool call. The assistant's own scheduler runs what it keeps on the everyday
model, which is hosted, so it is not offered here. The portal reads the line,
keeps the reminder (`reader_reminders` in `whatsapp.db`), is the one that says
it was set, and rings it, with no model involved. An answer that says a
reminder was made without a usable line becomes the question "when should I
remind you?". The buttons under the message drop it, end it or put it off; what
is typed there goes back to the reader, whose new line replaces the old one.
The everyday chat is told how many there are, never what they say.

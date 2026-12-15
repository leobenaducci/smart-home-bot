# The Private space -- design (proposal, fix request #10)

Status: **approved 2026-12-08**, with the four decisions below answered.

Two promises, and each is a refusal rather than a best effort:

1. **No record.** When the conversation ends or the page reloads, nothing of it
   is left: not in the portal, not in the assistant, not in logs, not in
   backups. Reloading the page loses it -- that is the point.
2. **Local models only.** Every model that touches a private turn runs on this
   machine (`ollama:` / `ollama-<id>:`, or the house's llama.cpp/Strata). If it
   does not answer, the turn fails with a clear message. It never falls back to
   Zen, Go, NanoGPT, OpenRouter, Together or `ollama-cloud:`.

## Shape

A space like the others in `CHAT_SPACES` (`private`, shown as "Privado"),
with one difference that drives everything: **its conversation lives in the
browser tab and nowhere else.** The page holds the messages in memory and sends
the whole transcript with every turn; the server keeps nothing between turns.

That is simpler and safer than "store it and delete it later": there is no
deletion to forget, no crash window, and no backup that ran in between.

## Promise 1 -- no record

| Where a turn leaves a trace today | Private |
|---|---|
| The page's `POST /chat/history` (chat.html) | not sent for `private` |
| Day history and `.conv` (`append_user_history`, `_conv_write`) | refused for `private` at the write functions, so no caller can get round it |
| Chat titles (`_title_pending`) | private never listed, so never titled |
| Problem reports, feedback, fork | refused for `private`; buttons hidden |
| Durable relay `/chat/agent-event` (`homeweb_record`) | not recorded for a private chat_id |
| ntfy push of the reply's first 200 chars | none for `private` (the ntfy cache is backed up) |
| Background tasks (`bgtasks.db`) | none: private turns cannot start background work (below) |
| Location written on send (`geo.db`) | not written for `private` |
| Uploaded document text (`history/docs`, 7 days) | kept in the turn only, never written |
| nanobot session sqlite, memory journal, MEMORY.md / USER.md, Dream | the turn runs on nanobot's existing transient session policy (`SessionPolicy(persist=False, log_content=False)`, the one its "Temporary Chat" uses): no session row, no journal, no consolidation, nothing for Dream |
| Uploaded images (`media/api/`) | deleted when the turn ends |
| `api_server.py` logs `text[:80]` of every turn | not logged for private; the session key is logged as `private` without the date |
| Message preview in the loop's log | already gated by `log_content=False` |
| usage.db / turn_events | **kept, metadata only** (model, tokens, latency, no text) so spend and speed stay visible. Say no and it is dropped too |
| fast_act shadow log | off for private |
| Nightly review collector (`collect.py`) | skips the private folder by name (there should never be one; this is the second lock) |
| Backups | `skip_dirs: [private]` on the history entry as a second lock; nothing else of a private turn is ever written to a backed-up path |
| Professions hint and `/chat/api/delegate` | private is not advertised to other chats and cannot be delegated to, so no other space's turn carries it |

Tools inside a private turn, held back because each one writes or sends
something somewhere: `spawn`/sub-agents, `cron`, `message`, `exec`, the
filesystem write tools, the self-improve skill (it files to improve.db and runs
the Programmer on Go), web search (Brave/DuckDuckGo are hosted), Bright Data,
WhatsApp, ntfy-send, image generation. What is left: read-only house lookups
(devices find, weather, chores/grocery/menu reads), local crawl4ai to read a
page the person gives, and describe_image on the local vision model. Switching
a light from Private works (devices `set`), because the device log is about the
light, not the conversation -- say if even that should be off.

What stays, and cannot be helped from here:

- The browser tab holds it until closed or reloaded.
- Off the LAN, the VPS proxy sees the turn in cleartext while forwarding it (in
  memory; nothing in this repository stores it there). On the LAN it never
  leaves the machine.
- sqlite free pages: none, because nothing is written in the first place.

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

## How it is checked

- **A no-trace test:** run a private turn against a scratch state tree, then
  walk the whole tree and every sqlite file for a marker string from the
  message. Any hit fails, so a new writer added later fails here and not in the
  house.
- **A no-hosted test:** a private turn with every hosted provider pointed at a
  server that fails the test if it is reached, and the local one made to fail:
  the turn must end in the clear error, having reached nothing else.
- `improve test`, `improve bench`, commit. No publish, no deploy (the request's
  terms).

## Decisions (household, 2026-12-08)

1. **usage.db metadata:** kept -- model, tokens, latency, no text.
2. **Device control from Private:** allowed (find and set).
3. **The model:** `ollama-bolt` (Nemotron Bolt E4B, local, with vision).
4. **Off-LAN use:** allowed, through the VPS as any other chat.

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

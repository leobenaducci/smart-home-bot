# Everyday Alfred on the household's own card

`cloud.everyday_local` runs a model on Strata (Qwen4-35B-A3B, measured
2026-12-05 and 2026-12-07) on the Studio's card **whenever nobody else wants the card**, and
the assistants send the roles it lists to it while it answers -- `everyday`,
`planner`, `subagent` -- and use their cloud model the rest of the time. Nobody waits for it: it is
the card's lowest tenant.

```yaml
cloud:
  everyday_local:
    model: /var/lib/home-stack/models/hf/qwen4-gguf/UD-Q4_K_XL   # Unsloth's split GGUF (a folder), or a .strata pack
    build: UD-Q4_K_XL              # the size Strata names it by
    family: qwen4-35b-a3b
    served: qwen4-35b-a3b-ud-q4_k_xl   # the id its /v1/models answers with
    gpu: 1                         # the Studio's card
    context: 262144                # per slot; a planner turn at thinking high outgrew 64k
    parallel: 1
    roles: [planner]               # 2026-12-07: Qwen4 plans; sub-agents stay on Haiku
    effort: high                   # the local turn's thinking; the cloud fallback keeps its own
    sampling: {temperature: 1.0, top_p: 0.95, top_k: 20, min_p: 0.0, presence_penalty: 0.0}
    # strata_set: prompt-cache-every=4096 prompt-cache-tail=1 prompt-cache=16   (the default)
```

Deploy `nanobot` (and `nanobot-house`) after changing it.

Measured before turning it on (house benchmark, 64k x 2 on a 3060, 2026-12-05):
Qwen4-35B-A3B Compact passed 16 of 28 -- everyday 6/6, tools 4/7, long tasks
6/10, planner **0/5** -- and Strata Coder (Qwen3.8-Flash-Next) 1 of 4 planner
cases; both called `plan` over and over until the five-minute limit. A cloud
planner on Claude Haiku costs about $0.35 a month at that household's volume
(180 calls, 79% of the prompt cached), so the section is left unset there until
a model plans as well as it answers.

**Measured again 2026-12-07, with the setup fixed:** Unsloth's UD-Q4_K_XL GGUF
passed **26 of 28** at thinking `high` (Haiku: 27), where the 2.13-bit Compact
pack sent arrays as strings. Four settings made the difference, and the deployer
writes all four: the model's own `sampling` (the assistant's temperature 0.1 is
near-greedy, and Qwen4 looped on it), `effort`, a window big enough for a
planner turn's kept reasoning (64k overflowed), and `strata_set` -- on the
engine's default checkpoint spacing of 16,384 tokens a new conversation re-read
~16k of Alfred's ~35k-token prompt (12 s); at 4,096 it re-reads ~300. A model
can also be a folder of GGUF files, mounted whole. Leave Strata's drafting on
auto: it builds the MTP layer from the GGUF at setup, where `DRAFTING=mtp`
turned it off for a Qwen4 GGUF.

## Who has the card

The card is the Studio's, and everything else that wants it reserves it there
(`services/home-studio/studio/gpu.py`). `everyday-local.service` never does.
`deploy/host/everyday-local.py` asks the Studio every few seconds
(`GET /api/gpu`) and:

- **stops the model at once** when a Studio job runs or is queued, the Studio's
  worker is up, or anybody holds or waits for a reservation (the Programmer's
  local model, the coding benchmark, a program on the LAN). The Studio starts
  nothing and grants nothing while something else holds more than 1.5 GB of
  the card, so this stop is what lets them through: they wait a few seconds,
  not minutes;
- **starts it** once the card has been free for two minutes and nothing else
  is using its memory. Loading takes a few minutes; turns in that time go to
  the cloud model;
- leaves things as they are when the Studio does not answer.

`everyday-local.py status` says what it is doing and why.

## How a turn chooses

nanobot's `localFirst` (written by the deployer): before an everyday turn, or a
`long` turn's planner, the assistant asks the local server for its model list
(half a second at most, the answer kept for ten seconds). Up, the turn runs
there with thinking off; down, on the role's cloud model. A server that goes
away mid-turn hands the turn to that cloud model, not to the fallback chain.
Vision, plan steps, professions, the powerful model, escalations and
sub-agents never go local.

## Sub-agents

A background task starts on the local model while it answers, **on pi** (the
harness), straight to the server. A pi run there that does not finish -- the
card was taken, the window ran out, it gave up -- runs again from the start on
the sub-agent's cloud model, on pi too when pi can reach it (Zen's Haiku is
reached with the bare provider: the loop's own is wrapped in the outage chain,
which pi cannot speak to), else in the assistant's loop; past that, the rescue
model takes it as for any task. A rescue never goes local.

## Two models side by side

`assistant.rotation` gives a role two or more models for a trial; every
conversation gets one of them (the same one for all its turns), and the usage
records say which, so a month later the two can be compared on the
household's real traffic:

```yaml
assistant:
  rotation:
    everyday: [claude-haiku-5-5, gpt-6-luna]
    designer: [gpt-6-sol, claude-sonnet-5-5]
    powerful: [claude-sonnet-5-5, gpt-6-sol]   # a rescue takes its conversation's arm
```

`assistant.models` still names each role's single model -- the one a turn
outside any conversation gets.

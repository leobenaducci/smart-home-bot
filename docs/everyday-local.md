# Everyday Alfred on the household's own card

`cloud.everyday_local` runs a Strata pack (Qwen4-35B-A3B Compact, measured
2026-12-05) on the Studio's card **whenever nobody else wants the card**, and
the assistants send their everyday and planner turns to it while it answers.
The rest of the time they use their cloud model. Nobody waits for it: it is
the card's lowest tenant.

```yaml
cloud:
  everyday_local:
    model: /var/lib/home-stack/models/hf/strata-engine/Qwen4-35B-A3B-Strata/Qwen4-35B-A3B-Compact.strata
    build: Compact                 # the size Strata names it by
    served: qwen4-35b-a3b-compact  # the id its /v1/models answers with
    family: qwen4-35b-a3b
    gpu: 1                         # the Studio's card
    context: 32768                 # per slot
    parallel: 2                    # two people at once
    roles: [everyday, planner]
```

Deploy `nanobot` (and `nanobot-house`) after changing it.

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
```

`assistant.models` still names each role's single model -- the one a turn
outside any conversation gets.

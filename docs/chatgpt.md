# Claude or ChatGPT, role by role

With both makers' keys, the admin page's **Models** page opens with *Claude or
ChatGPT*: the everyday chat, harder turns and each profession, with a picker
beside each. A choice is for the whole house and is used **from the next
message; nothing restarts**. The conversation carries on with everything said
so far.

| Claude | | ChatGPT | |
|---|---|---|---|
| Haiku 5.5 | $0.10 / $0.50 | GPT-6 Luna | $0.10 / $0.50 |
| Sonnet 5.6 | $2 / $10 | GPT-6.1 Terra | $1 / $5 |
| Opus 5.6 | $4 / $20 | GPT-6.2 Sol | $2 / $10 |
| | | GPT-6.3 Astra | $8 / $40 |

Per million tokens in / out, 2026-12-28. OpenAI doubles a prompt over 272K
tokens. The first message after a switch reads the whole conversation at the
full price, because the other maker has none of it cached.

## Turning it on

1. Create an API key at platform.openai.com. It is billed per token; a ChatGPT
   or Codex subscription is not an API key and cannot be used here.
2. Admin page, Credentials, `OPENAI_API_KEY`, then deploy what it asks for,
   once. A maker with no key is not in the pickers.

## How it works

- A switch saves the config (`assistant.models`, and `cloud.opencode` for the
  Programmer) and writes `live-models.json` into the assistants' shared state
  (`{state}/nanobot-shared`). The assistants read it when a role's model is
  chosen (`nanobot/household/live_models.py`), the portal when a Programmer
  turn starts (`_programmer_cloud_model`).
- `live_models()` in `deploy/deploy.py` says what goes in the file. Each deploy
  writes it too, so a config edited by hand is not undone by an older switch.
- The full list on the same page writes it as well: any Anthropic or OpenAI
  model of those roles is live. Another provider, a role that rotates between
  two models, and every other role (planner, sub-agents, titles...) still wait
  for a deploy, and the page asks for it. A role left blank to follow another
  one follows it at the next deploy.
- A switched role keeps its own thinking effort (`assistant.reasoning_effort`).
- If a model cannot be built (no key), the role keeps the one from the last
  deploy. The outage fallbacks are the usual ones.
- The Programmer's cloud model runs on omp, in the same session. omp takes only
  the models it was started with: the ones in this switch.

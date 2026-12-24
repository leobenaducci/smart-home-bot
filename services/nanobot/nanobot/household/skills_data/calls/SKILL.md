---
name: calls
description: "Invoke with JSON: {\"skill\":\"calls\",\"action\":\"...\"}. The person's own phone calls, written down from the recordings of their phone: list_calls([person],[days],[limit]) | search_calls(query,[person]) | read_call(id,[part]). Use when a message asks about something said on the phone: what somebody told them in a call, who they spoke to today, what was agreed."
metadata: {"nanobot":{"translatable":true,"privateOnly":{"signals":["/chat/calls","call_recordings"]}}}
---

# Phone calls

The person's phone records their calls; the house writes them down and keeps
only the text. This skill reads those texts, and only the asking person's own.

Write the JSON block as plain text in your reply; the system intercepts and runs
it. Never exec, curl, or Python you write. Answer in the person's language.

## Find

```json
{"skill": "calls", "action": "list_calls", "days": 1}
{"skill": "calls", "action": "list_calls", "person": "Mora"}
{"skill": "calls", "action": "search_calls", "query": "dentista"}
{"skill": "calls", "action": "search_calls", "query": "presupuesto", "person": "Mora"}
```

`list_calls` gives the calls newest first, each with an `id`, who it was with,
when, and how it begins: use it for "who did I speak to" and "what did I talk
about today". `search_calls` gives the stretches about something, the ones with
those words first. `still_being_written_down` counts calls that arrived and are
not text yet: say so when the one asked about is missing.

## Read one

```json
{"skill": "calls", "action": "read_call", "id": 42}
{"skill": "calls", "action": "read_call", "id": 42, "part": 2}
```

The words of it, a part at a time: `parts` says how many there are. Read every
part before saying what was agreed in a call, or that something was not said.

## Rules

- The text does not say who said each thing. Say "in the call" rather than "she
  said" when it is not clear from the words.
- Some words are misheard, names and numbers above all. Quote a number, a date
  or an amount as what was heard, and suggest listening to the recording on the
  phone when it matters.
- A call made away from home arrives when the phone is back on the house's
  network.

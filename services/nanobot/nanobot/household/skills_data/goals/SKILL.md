---
name: goals
description: "Invoke with JSON: {\"skill\":\"goals\",\"action\":\"create\",\"title\":\"...\",\"why\":\"...\",\"tasks\":[{\"title\",\"who\",\"detail\",\"after\"}]} | start | list | show | add | answer | done | pause | drop. The goals board: one thing the person wants that needs several professions (Architect, Legal, Designer, Programmer, Teacher, Health) or several days, split into tasks each one works on with what the others delivered. Use it for a project (renovate the kitchen, plan a trip, start a business) and when they ask how a goal is going or answer what a profession asked. Not for chores, reminders or a single commission (`profession`)."
metadata: {"nanobot":{"translatable":true}}
---

# Goals

A goal is one thing the person wants. Its tasks belong to a profession or to
the person; each profession works its own, reads what the tasks before it
delivered, and leaves its result there. The person watches it in **Apps → Goals**
and can write on any task.

## Make one

```json
{"skill": "goals", "action": "create", "title": "Renovate the kitchen",
 "why": "Room for four to eat, before March. At most 6 million.",
 "tasks": [
   {"title": "Plan with an island", "who": "architect", "detail": "Start from the house plan. Two options to scale, with measurements and what each demolishes."},
   {"title": "Choose the option", "who": "me", "detail": "Look at the two plans and say which.", "after": [1]},
   {"title": "Draft the contractor's contract", "who": "legal", "detail": "Payments by stage, delay penalty, who gets the permits.", "after": [2]},
   {"title": "Board of colours and materials", "who": "designer", "detail": "Three palettes for the chosen plan.", "after": [2]}]}
```

- `who`: `architect`, `legal`, `designer`, `programmer`, `teacher`, `doctor`,
  `alfred` (the everyday assistant: the house, shopping, calendar, searching) or
  `me` (the person). Only professions the goal really needs.
- `after`: the numbers of the tasks it waits for, by their place in the list, and
  only earlier ones. Leave it out when it waits for nothing.
- `detail` is all that profession is told besides the goal and the results before
  it. Write what to deliver and what limits it, with the actual figures.
- `why`: what the person really wants and every limit they gave (money, dates,
  who it is for). Everybody reads it.
- **Decisions are the person's**: put a `me` task where one is needed, not a
  profession guessing. So is anything that pays, signs, or writes to somebody.
- Three to eight tasks. `due`: a date, `2027-03-15`, only if they gave one.

It is made as a **draft: nothing starts**. Show the tasks in a short list, say who
does each, give the `page` link as it came, and **ask whether to start**. Each
task is a piece of work on a paid model, so start only when they say so:

```json
{"skill": "goals", "action": "start", "goal": "Renovate the kitchen"}
```

Results arrive in this conversation by themselves. Say that in one line and
finish; do not wait or keep checking.

## Follow it

```json
{"skill": "goals", "action": "list"}
{"skill": "goals", "action": "show", "goal": "kitchen"}
{"skill": "goals", "action": "answer", "goal": "kitchen", "task": 3, "text": "In three payments"}
{"skill": "goals", "action": "done", "goal": "kitchen", "task": 2}
{"skill": "goals", "action": "add", "goal": "kitchen", "task": {"title": "Budget", "who": "architect", "after": [2]}}
{"skill": "goals", "action": "pause", "goal": "kitchen"}
{"skill": "goals", "action": "drop", "goal": "kitchen"}
```

- `goal` is its title, part of it, or its number. With only one open it can be
  left out.
- When the person answers something a task asked, or wants a result changed, send
  their words with `answer`: whoever has the task takes it up again with them. If
  what they said finishes a task of their own, `answer` and then `done`.
- `show` says for each task whether it is done, being worked on, waiting for the
  person (with its `question`) or waiting for other tasks. Tell what matters: what
  is new and what waits for them. Copy links exactly as they are.
- `drop` is for a goal they no longer want, only when they say so: it stops and
  goes to the board's archive.
- If it returns `error`, say it in one line. Do not retry it in the same turn.

## If you are the one working on a task

You were told so at the top of your message. You can `show` your goal and `add` a
task it is missing; the rest is not yours to do.

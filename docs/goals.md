# Goals: several professions, one thing

A person asks for something no single chat finishes ("I want to renovate the
kitchen before March"). Alfred splits it into tasks, gives each to a profession
or to the person, and says which waits for which. Once the person says go, each
profession works its own task, reads what the ones before it delivered, and
leaves its result on the board, where the next one finds it.

The board is [Vikunja](https://vikunja.io) (open source, AGPL), at
`/tracker/` in the portal and under **Apps -> Goals** in the chat and the phone
app. `services.tracker.enabled: true` turns it on, on the admin page; deploy
`tracker`, `home-core`, `local-proxy` and the assistants.

## Who is who on the board

- **Each person has an account and a space of their own** ("Tomi's goals"),
  made the first time they need it. Nobody sees another person's.
- **Each profession has an account in that space** (`bot-tomi-architect`), owned
  by the person, able to read and write tasks there and nothing else. What the
  Architect finished is signed by the Architect.
- Nobody has a password to remember. The portal keeps the people's, made from a
  key in `goals.db`, and signs every request with the account of whoever is
  signed in to the portal.

## How a goal runs

`services/home-core/local/goals.py` is all of it; the portal runs it.

- A goal is a **draft** until the person says go: each task is a turn of a paid
  model.
- A look every 45 seconds, and at once when something changes, hands over the
  first task that waits for nothing. **One at a time per person**, and none while
  that person's spending limit holds.
- The task is an ordinary commission (the `delegations` table), with the goal,
  the board and the earlier results as its brief. Its answer ends in
  `RESULT: done` or `RESULT: needs you - ...`. An answer without that line counts
  as needing the person, never as finished.
- What finished is said in the conversation the goal came from. What needs the
  person also reaches their phone, once.
- Writing on a task sets its profession to work on it again with what was said.
  Opening a finished one again without a word asks what has to change.
- A goal nobody wants any more is archived on the board, not deleted.
- A turn that breaks is tried once more; then it is the person's call.
- **From the private chat it is refused.** What is said there stays with this
  machine's model, and the professions do not run on it.

## What to know about the container

- It listens on `127.0.0.1` only. Registration has to be on, because the portal
  makes the accounts, so its port must never be published to the network.
- `/tracker/` needs its own build: Vikunja's pages are compiled for the path they
  are served under. `deploy/units/tracker/Dockerfile` builds a pinned commit;
  moving the pin means running
  `python3 services/home-core/local/test_goals.py http://127.0.0.1:<port>`
  against an empty instance of the new one, never the live one.
- The page's live connection is not carried, so it asks every so often instead.
- State: `{state}/tracker` and `goals.db` in the portal's state. They belong
  together (`backups.md`).

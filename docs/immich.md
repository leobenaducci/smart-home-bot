# Immich: each person's photos, for the assistant

An optional feature, off by default. It connects the assistants to an
[Immich](https://immich.app) the household **already runs** -- on a NAS, say.
This stack never installs, upgrades or backs up Immich.

## Switching it on

1. Admin page → Services → **Connected services**: tick Immich and give the
   address the assistants reach it at, with its port
   (`http://photos.example:2283`). In the config that is:

   ```yaml
   services:
     immich:
       enabled: true
       url: http://photos.example:2283
   ```

2. Each person who wants it: sign in to Immich as them, Account Settings → API
   Keys → New, and paste the key on their admin page under **Personal keys**.
   To look at photos the key needs `asset.read`, `asset.view`,
   `asset.download`, `album.read` and `person.read`; to file photos into
   albums, also `album.create` and `albumAsset.create`.

3. Deploy `nanobot` (the page offers it).

## What the assistant does with it

The `immich` skill: smart search ("the dog in the snow"), search by date,
place and person, people and albums, photos shown in the chat, and -- only
when asked -- creating albums and adding photos to them.

## Who sees what

One key per person is the whole privacy model. The key is stored as
`IMMICH_API_KEY_USER_<n>` and reaches that person's assistant alone, as
`IMMICH_API_KEY`; Immich answers with that account's library and nothing
else. The room assistant (`nanobot-house`) gets neither a key nor the skill,
and its deploy asserts it. A question from another member (`ev-ask`) or from
WhatsApp cannot run the skill at all: none of its actions is on those
sessions' read lists.

Off, the skill is in `disabledSkills` -- not merely without an address -- so it
does not sit in every prompt marked unavailable. A config with no
`services.immich` block is off.

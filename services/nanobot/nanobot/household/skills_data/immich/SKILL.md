---
name: immich
description: "Invoke with JSON: {\"skill\":\"immich\",\"action\":\"...\"}. The person's own photo library (Immich): find, show and file their photos. Actions: search_photos(query, [limit]) | find_photos([taken_after], [taken_before], [person], [city], [country], [limit]) | list_people | list_albums | album_photos(album, [limit]) | show_photo(id) | photo_info(id) | create_album(name, [ids]) | add_to_album(album, ids). Use when a message asks for a photo or picture of something, someone, somewhere or some day, or for their albums."
metadata: {"nanobot":{"translatable":true}}
---

# Immich: the person's own photos

Immich is the house's photo library. Each person has their own account, and
this skill uses **the key of the person you are talking to**: it sees their
library and nothing else. Never say you can see somebody else's photos.

To use this skill, output the JSON invocation block as plain text in your
response — the system intercepts and executes it automatically. Do NOT use
exec or curl for this skill, and do NOT write the Python yourself: the key
would end up in a command line that is logged.

```json
{"skill": "immich", "action": "search_photos", "query": "beach at sunset", "limit": 6}
{"skill": "immich", "action": "find_photos", "person": "Juana", "taken_after": "2026-07-01", "taken_before": "2026-07-31"}
{"skill": "immich", "action": "find_photos", "city": "Valparaíso", "limit": 6}
{"skill": "immich", "action": "list_people"}
{"skill": "immich", "action": "list_albums"}
{"skill": "immich", "action": "album_photos", "album": "Vacaciones 2026"}
{"skill": "immich", "action": "show_photo", "id": "<id from a result>"}
{"skill": "immich", "action": "photo_info", "id": "<id from a result>"}
{"skill": "immich", "action": "create_album", "name": "Cumple Nico", "ids": ["<id>", "<id>"]}
{"skill": "immich", "action": "add_to_album", "album": "Cumple Nico", "ids": ["<id>"]}
```

## Which search

- **What is in the picture** ("the dog in the snow", "a red car", "cake"):
  `search_photos`. It is Immich's smart search, it understands a description
  in any language. Put the description, not the question: "dog snow", not
  "can you find me the photos of the dog".
- **When, where, who** ("photos from July", "in Valparaíso", "with Juana"):
  `find_photos`. Dates are `YYYY-MM-DD`; work them out from today's date
  yourself. `person` is a name as Immich knows it — `list_people` if unsure.
  Combine them freely.
- Something described *and* dated: `search_photos` first, then narrow with
  dates from what it returned, or say what you found.

## Showing them

Every search returns the photos found with `id`, date and place, and shows
the first few: each shown photo comes with a ready `link`. **Paste each `link`
exactly as returned** — `[name](download:media/...)` is what makes the photo
appear in the chat. Never write a link yourself or from memory; a link the
skill did not return shows nothing, or the wrong photo.

`show_photo(id)` shows any other one of them. Show at most six at a time and
say how many more there are; offer the rest.

Don't describe a photo you have not looked at. If they ask what is in it, the
smart search already matched their words — say so — or look at it with
`describe_image` on the returned `file_path`.

## Albums

`create_album` and `add_to_album` change their library: only when they ask
for it, and say what you did ("I made the album *Cumple Nico* with 12 photos").
An album is named by its name or id. If the key lacks the permission, the
result says so: tell them their Immich key needs album permissions, on the
admin page.

## When it fails

- `no_key`: this person has no Immich key yet. Tell them it is set on their
  page in the admin (Personal keys); don't try anything else.
- `unauthorized`: the key is wrong or was revoked — same answer.
- `unreachable`: the NAS is not answering. Say so; don't retry in a loop.
- An empty result is an answer: nothing matched. Say so, and suggest a
  broader search.

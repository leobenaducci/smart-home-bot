# home-devices — Devices / Dispositivos

One list of every device in the house: what each one is called, which room it
is in, where it sits on the floor plan, and which backend reaches it. The
assistant reaches devices through this list rather than through each
integration's own copy, so one bulb is one name in one place.

The portal carries the page at `/home-devices/` (a `mounts:` entry in the
manifest), signed in as the member.

## Discovery

Every backend is scanned continuously and merged into the registry
(`home_devices/registry.py`):

- **New** candidates land in the page's *New devices* inbox with status `new`.
  By default nothing becomes `active` without someone accepting it, so a scan
  that finds forty sensors does not hand the assistant forty things to switch.
  `services.home-devices.accept: all` makes everything found usable at once and
  empties the inbox on every scan; a device somebody *ignored* stays ignored.
- Re-scans refresh what each backend reports and never overwrite the names,
  rooms and aliases the household typed.
- A device two backends reach shows one name and one room, merged field by
  field with Home Assistant's word first: a WiZ bulb answers a broadcast as
  "WiZ bulb e4f5" with no room, and used to write that over HA's name and area
  on every scan. A rename or a room move made in Home Assistant is followed.
- A device missing from a complete scan is marked `missing`, not deleted.

Home Assistant (`home_devices/ha.py`) is read over its WebSocket API: the
registries on connect, again within seconds of any registry change (a device
paired in ZHA, a Tuya device linked through the Smart Life app), and in full
every five minutes. Entities group by HA device; configuration, diagnostic,
hidden and disabled entities are left out, as are integrations' service
devices (the weather, the sun).

## State

`{paths.state}/home-devices/devices.json`, written atomically and backed up as
essential (`docs/backups.md`). A damaged file is refused at start rather than
replaced by an empty registry. Floor plans sit beside it in `plans/`: each as
the JSON the page draws and the DXF it was read from, so a better reader can
re-read them later without anyone uploading again.

## Floor plans

Draw the house in any CAD program and save it as ASCII DXF; one plan per
floor. `home_devices/floorplan.py` keeps lines, text and block inserts (doors,
furniture), and leaves out hatches, dimensions and layers that are off or
frozen. Coordinates stay in drawing units, and so do device positions, so a
plan redrawn in place keeps every device where it was.

Rooms are *found*, not drawn: walls are loose lines in a real drawing, and the
only closed outline is usually the whole flat. Every line is rasterised (about
600 cells along the long side) and every label floods outward at once, never
crossing a line; a cell belongs to the label that reaches it first. A door's
leaf and swing close its opening, an archway splits about halfway, a spot
inside furniture takes the nearest room, and a note outside the walls is not a
room. Not every label names a room: within each walled-off space only labels
at least 80% of the largest text height there are rooms, so write room names
bigger than "Ventana" or "Cama". The smaller ones are landmarks.

## What a scan could not settle

`find` with `unresolved: true` lists the active devices with no room, or with
only a backend's label for a name ("WiZ bulb e4f5", a bare "3"), each with why.
`label` records the household's answer -- name, room, aliases, or ignore -- and
it wins over every backend for good. The assistant asks rather than guesses:
`set ... identify` blinks a lamp so a person can say which one it is. The
household's assistant (`nanobot-house`) runs that check from its heartbeat.

## Names as people say them

`set`, `label` and `find`'s `room` take a device or room the way someone says
it, not only as the registry spells it (`control.resolve`, `match_room`). An
exact name or alias wins; then a name containing what was asked; then the
words: every word asked must be in the device's name, aliases, room or kind,
compared after a small two-language table ("office" is "oficina", "lamp" is
"lampara", "light" is any light) and forgiving one typo in a long word. So
"office light" is the one light in Oficina. A device its name alone covers
beats one that needed its room; anything still tied is refused with the
candidates, never picked. The table matches what people type, so it carries
both languages and gains entries rather than losing them.

`set` also takes `do`, a list of actions ("fan off and the office light on")
done in one call. Each item stands alone: one that fails is reported beside the
ones that worked.

## Where things are, for the assistant

`find` and `set` take a `floor` (a plan's name: "everything upstairs"), and
`find` takes `near`: a landmark or a placed device, answered nearest first with
`distance_m`, in metres whatever unit the drawing uses (`places.py`). Every
placed device reports its floor and, within 1.5 m of a landmark, `near` ("the
lamp by the window"). A device with a room but no spot is on the floor whose
plan has that room.

## Roadmap

1. HA backend, registry, inbox, page
2. Control through HA; an MCP server (`find`, `set`) for the assistant
3. WiZ bulbs locally over UDP, preferred over a cloud copy; identify (blink) and merge two records of one device
4. Floor plans: import a DXF from any CAD app, drag devices onto it, rooms found from the walls
5. Location-aware answers: floors, landmarks and distances ("the lamp by the window", "everything upstairs"), and `rooms`: the house itself (rooms, their size, which a door joins, what is in each)
6. The assistant switches over; overlapping HA entities leave Assist
7. MQTT devices

## Tests

`pytest -q` in this directory; the deployer runs the same suite against the
built image before replacing the container.

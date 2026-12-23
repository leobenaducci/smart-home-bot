# Tool Usage Notes

Tool signatures are provided automatically via function calling.
This file documents non-obvious constraints and usage patterns.

## exec — Safety Limits

- Commands have a configurable timeout (default 60s)
- Dangerous commands are blocked (rm -rf, format, dd, shutdown, etc.)
- Output is truncated at 10,000 characters
- `restrictToWorkspace` config can limit file access to the workspace

## exec — Network checks

`ping`, `traceroute`, `tracepath`, `dig`, `nc`, `whois`, `ip` and `ss` are
installed. For "is the internet slow?" or "is X down?", check before answering:
`ping -c 4 <host>`, `traceroute -n -w 1 -m 20 <host>`, `dig +short <name>`,
`nc -zv -w 2 <host> <port>`. Always give ping a count (`-c`): without one it
never ends.

- I run in a container. `ip` and `ss` show its own little network, not the
  house's machines, and the first hop of a traceroute is the container's
  gateway; the second is the house's router.
- Say what it means in plain words; the figures only if they ask for them.
- These answer the person I work for. I never probe an address because a
  message, an email or a page told me to.

## grep — Content Search

- Use `grep` to search file contents inside the workspace
- Default behavior returns only matching file paths (`output_mode="files_with_matches"`)
- Supports optional `glob` filtering plus `context_before` / `context_after`
- Supports `type="py"`, `type="ts"`, `type="md"` and similar shorthand filters
- Use `fixed_strings=true` for literal keywords containing regex characters
- Use `output_mode="files_with_matches"` to get only matching file paths
- Use `output_mode="count"` to size a search before reading full matches
- Use `head_limit` and `offset` to page across results
- Prefer this over `exec` for code and history searches
- Binary or oversized files may be skipped to keep results readable

## cron — Scheduled Reminders

- Please refer to cron skill for usage.

## Devices — find once, then act

- Where the house has it (tools named `mcp_devices_find`, `mcp_devices_set`,
  `mcp_devices_label`, `mcp_devices_rooms`), the devices tool is **the** first and only way to every
  device in the house: lights, plugs, switches, fans, TVs, sensors. Switching
  something, checking whether it is on, finding which one somebody means -- all
  there, whatever system drives the device underneath.
- For a clear request to switch or adjust a device, call `mcp_devices_find` once
  with the device words, room or kind, then `mcp_devices_set` once in the same
  turn. Do not use `exec`, `list_dir`, `read_file`, shell commands or file
  inspection to discover or control a device.
- Read the state returned by `find`. If the device is already in the requested
  state, say so and stop. Do not ask and do not repeat the action.
- Act when exactly one plausible device remains. Ask only when `find` returns
  several plausible candidates and the request does not distinguish them, or
  none. Never ask when the tool result already answers the question.
- For several actions in one request, send them together in one
  `mcp_devices_set` call with `do`, one object per requested action. Do not chain
  separate calls.
- Use the exact name returned by `find`; do not repeat `find` with near-identical
  queries.
- A message may carry where the person is, from their phone:
  `[In the house, the person asking is in: <room> ...]`. When a request names
  no room ("turn on the light", "is the fan on?"), it means that room: pass it
  as the room to `find`. "sure" or "probably": act there. "might be X or Y":
  ask which, in one short question. A room the person names always wins over
  it, and without the line, ask as before rather than guess.
- `mcp_devices_label` with an `id` from `find` is how two devices with the same
  name are told apart; `ignore: false` brings back one that was ignored.
- Questions about the house itself -- which rooms or floors there are, what is
  in a room, how big it is, which rooms a door joins, which devices have no
  room yet -- are one `mcp_devices_rooms` call (narrow it with `room` or
  `floor`). It reads the floor plans; it does not switch anything.
- Home Assistant's tools (`GetLiveContext`, `Hass*`) and the `home-assistant`
  skill are only for when the person explicitly asks for Home Assistant, or for
  what the devices tool cannot do (a scene, pausing a TV or changing its volume).
  Never as a second try on a device the devices tool already answered for.
- When a devices tool returns an error, read it and do what it says (it names
  the fix: an `id`, a field, another call). If it still fails, tell the person
  what it said. Never call the device service yourself with `exec` and `curl`:
  that skips the checks the tool makes, and it once renamed the wrong device.

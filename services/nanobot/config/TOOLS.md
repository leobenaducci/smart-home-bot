# Tool Usage Notes

Tool signatures are provided automatically via function calling.
This file documents non-obvious constraints and usage patterns.

## exec — Safety Limits

- Commands have a configurable timeout (default 60s)
- Dangerous commands are blocked (rm -rf, format, dd, shutdown, etc.)
- Output is truncated at 10,000 characters
- `restrictToWorkspace` config can limit file access to the workspace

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

## Devices — the devices tool is the main way

- Where the house has it (tools named `mcp_devices_find`, `mcp_devices_set`,
  `mcp_devices_label`), the devices tool is **the** way to every device in the
  house: lights, plugs, switches, fans, TVs, sensors. Switching something,
  checking whether it is on, finding which one somebody means -- all there,
  whatever system drives the device underneath.
- Home Assistant's tools (`GetLiveContext`, `Hass*`) and the `home-assistant`
  skill are for when the person explicitly asks for Home Assistant, or for what
  the devices tool cannot do (a scene, pausing a TV or changing its volume).
  Not as a second try on a device the devices tool already answered for.

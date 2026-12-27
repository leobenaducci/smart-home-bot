---
name: floor-plan
description: "Floor plans to scale, kept as data: start from this house's own plan or from rooms with measurements, then move walls, add doors, windows or furniture, and get a printable sheet (PDF) with its measurements, a 3D model and the JSON behind them. exec python3 /app/nanobot/household/skills_data/floor-plan/plan.py '<json>'. Never draw a plan by hand: use this for any plan, layout, renovation or 3D view of a house."
---

# Floor plans

The plan is a JSON file. You say what changes; the program applies it, works out
every measurement and draws. The same JSON always gives the same drawing, so
what nobody asked to change stays exactly where it was. **Never write
coordinates you can avoid, never state a measurement the program did not print,
and never redraw a plan as SVG.**

```bash
python3 /app/nanobot/household/skills_data/floor-plan/plan.py '<json>'
```

## Start

```json
{"from": "house", "name": "Casa", "lang": "es"}
{"from": "house", "name": "Cocina abierta", "rooms": ["Cocina", "Comedor"], "lang": "es"}
{"name": "Cabaña", "lang": "es", "data": {"rooms": [{"name": "Living", "poly": [[0,0],[5,0],[5,4],[0,4]]}, {"name": "Baño", "poly": [[5,0],[7,0],[7,4],[5,4]]}]}}
```

`from: house` reads this house's own plan. `data` is the house's own format:
metres, x to the right, y **upwards**, rooms that touch share the same corners.
Leave doors and windows out of `data` and add them as changes: they need no
coordinates there.

## Change

`open` takes the newest version of a plan; the changes make the next one.
Nothing is saved if one of them is refused.

```json
{"open": "Casa", "what": "Cocina abierta al comedor", "lang": "es", "changes": [
  {"move_wall": {"between": ["Cocina", "Comedor"], "by": 0.4, "towards": "Comedor"}},
  {"add": "doors", "item": {"between": ["Cocina", "Logia"], "width": 0.8, "at": 0.3}},
  {"add": "windows", "item": {"between": ["Living", "outside"], "width": 1.8, "sill": 0.9, "head": 2.1}},
  {"add": "demolish", "item": {"between": ["Living", "Comedor"], "width": 2.4}},
  {"add": "furniture", "item": {"name": "Isla", "x": 12.1, "y": 5.0, "w": 1.4, "d": 0.7, "h": 0.9}},
  {"edit": "doors", "id": "d3", "with": {"swing": "left", "hinge": "end"}},
  {"remove": "furniture", "id": "f1"},
  {"add": "assumed", "items": ["Muros interiores de 10 cm, sin medir"]},
  {"set": {"height": 2.4, "wall_outer": 0.15, "wall_inner": 0.1, "north": 30}}
]}
```

- `between` names the two rooms a wall separates, or a room and `"outside"`.
  Longest wall first; `"wall": 2` takes the second. `at` is how far from the
  wall's left (or lower) end it starts; without it, it is centred.
- Kinds: `rooms`, `doors` (`type`: swing, sliding, double), `windows`,
  `openings` (a gap with no door), `walls` (new ones, `x1 y1 x2 y2 t`),
  `demolish`, `furniture` (`x`, `y` is its centre; `angle` in degrees).
- What you add is drawn as new work, in a second colour.
- `north` is degrees clockwise from the top of the sheet. Only if you know it.

## Look, print, 3D

| Key | |
|---|---|
| `show` | only these rooms on the sheet, larger |
| `sheet` | `A4` (default), `A3`, `A2`, `A1`, `Letter` |
| `scale` | 50, 75, 100…; without it, the largest that fits |
| `model` | `true` also gives the 3D model: `.obj` (turns on the drawing board) and `.step` (for CAD programs and Claude's 3D Builds) |
| `version` | an older version |
| `folder` | where it is kept: the project's folder when the conversation is a project, in every call; without it, `alfred/plans` |
| `list` | `{"list": true}`: the plans there are |

`{"open": "Casa", "sheet": "A3", "model": true}` draws the same version again.

It prints the links, then the measurements and `check`: what does not fit. Fix
what `check` says or tell the person; never send it silently. Give the links
**exactly as printed**: the sheet, its PDF, the model if there is one, and the
data file last. Measurements are between wall centre lines: a room is a wall's
thickness smaller inside, so anything that must fit exactly is measured with a
tape.

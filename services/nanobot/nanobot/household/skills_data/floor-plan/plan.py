#!/usr/bin/env python3
"""A floor plan kept as data and drawn by code. See SKILL.md beside this file.

The model never draws. It says what changes ("this wall 40 cm towards the
kitchen"), this file applies it to the plan's JSON and everything a person sees
is computed from that JSON: areas, dimension chains, the sheet at its scale, the
3D model. The same JSON gives the same bytes, so a wall nobody touched is in the
same place on version 2 as on version 1, and a measurement on the sheet cannot
disagree with the drawing under it.

The JSON is the house's own sketch format (services/home-devices, floorplan.py:
`rooms` with `poly`, `doors` as segments, metres, y up) with a few more keys.

Usage: python3 plan.py '<json>'
"""
import datetime
import json
import math
import os
import re
import sys
import urllib.request
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "document"))

T = 0.02                    # metres: two points closer than this are the same point
ON_WALL = 0.25              # a door this near a wall is on it
SHARE_SUBDIR = "alfred/plans"
DEFAULTS = {"height": 2.4, "wall_outer": 0.15, "wall_inner": 0.10}
KINDS = {"rooms": "r", "doors": "d", "windows": "w", "openings": "o", "furniture": "f",
         "walls": "n", "demolish": "x"}
SEGMENTS = ("doors", "windows", "openings", "walls", "demolish")
OUTDOOR = re.compile(r"\b(patio|jard[ií]n|antejard[ií]n|terraza|quincho|balc[oó]n|yard|garden|terrace|balcony|driveway|deck)\b", re.I)
SCALES = (10, 20, 25, 50, 75, 100, 125, 150, 200, 250, 500)
SHEETS = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "LETTER": (279.4, 215.9)}


class PlanError(ValueError):
    """Something the caller can fix; the message says what."""


# --- geometry -----------------------------------------------------------------

def area(poly):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))) / 2


def ccw(poly):
    s = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))
    return poly if s > 0 else poly[::-1]


def inside(poly, x, y):
    hit = False
    for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            hit = not hit
    return hit


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def along(a, b, p):
    """(distance along a->b, distance off its line) of a point."""
    d = dist(a, b)
    ux, uy = (b[0] - a[0]) / d, (b[1] - a[1]) / d
    return (p[0] - a[0]) * ux + (p[1] - a[1]) * uy, abs((p[0] - a[0]) * uy - (p[1] - a[1]) * ux)


def edges(poly):
    return [(a, b) for a, b in zip(poly, poly[1:] + poly[:1]) if dist(a, b) > T / 2]


def seg(item):
    return (item["x1"], item["y1"]), (item["x2"], item["y2"])


def label_spot(poly, avoid=()):
    """The point inside a room farthest from its walls and from what stands in
    it, on a fixed grid. -> (point, how far that is)"""
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    best, room = ((x0 + x1) / 2, (y0 + y1) / 2), -1.0
    for i in range(1, 40):
        for j in range(1, 40):
            x, y = x0 + (x1 - x0) * i / 40, y0 + (y1 - y0) * j / 40
            if not inside(poly, x, y):
                continue
            if any(inside(q, x, y) for q in avoid):
                continue
            d = min(_off(a, b, (x, y)) for q in (poly, *avoid) for a, b in edges(q))
            centre = -1e-3 * dist((x, y), ((x0 + x1) / 2, (y0 + y1) / 2))
            if d + centre > room:
                best, room = (x, y), d + centre
    return (best, max(room, 0.0)) if room >= 0 or not avoid else label_spot(poly)


def _off(a, b, p):
    s, off = along(a, b, p)
    d = dist(a, b)
    return off if 0 <= s <= d else min(dist(a, p), dist(b, p))


# --- the plan -----------------------------------------------------------------

def _num(v, what, lo=-1000.0, hi=1000.0):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise PlanError(f"{what} must be a number in metres between {lo:g} and {hi:g}, not {v!r}")
    return round(float(v), 3)


def _text(v, limit=80):
    return " ".join(str(v or "").split())[:limit]


def _slug(name):
    import unicodedata
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40] or "plan"


def _fold(s):
    return _slug(s)


def check_plan(raw):
    """A plan checked by shape, rounded to the millimetre, every item with an id."""
    if not isinstance(raw, dict) or not isinstance(raw.get("rooms"), list) or not raw["rooms"]:
        raise PlanError("a plan needs `rooms`: [{name, poly: [[x, y], ...]}], in metres, y upwards")
    out = {"format": "house-plan/1", "units": "m", "name": _text(raw.get("name")) or "Plan",
           "version": int(raw.get("version") or 1), "date": _text(raw.get("date"), 10),
           "what": _text(raw.get("what"), 160)}
    for k, v in DEFAULTS.items():
        out[k] = _num(raw.get(k, v), k, 0.05, 20)
    if raw.get("north") is not None:
        out["north"] = _num(raw["north"], "north (degrees clockwise from the top of the sheet)", -360, 360)
    for kind, letter in KINDS.items():
        items, used, number = [], {str(i.get("id")) for i in raw.get(kind) or [] if isinstance(i, dict) and i.get("id")}, 0
        for item in raw.get(kind) or []:
            if not isinstance(item, dict):
                raise PlanError(f"each of `{kind}` is an object")
            clean = {"id": _text(item.get("id"), 40)}
            if not clean["id"]:
                number += 1
                while f"{letter}{number}" in used:
                    number += 1
                clean["id"] = f"{letter}{number}"
                used.add(clean["id"])
            if any(clean["id"] == o["id"] for o in items):
                raise PlanError(f"two {kind} share the id {clean['id']}")
            where = f"{kind} {clean['id']}"
            if kind == "rooms":
                clean["name"] = _text(item.get("name"), 40)
                poly = item.get("poly")
                if not clean["name"] or not isinstance(poly, list) or not 3 <= len(poly) <= 64:
                    raise PlanError(f"{where} needs a name and a `poly` of 3 to 64 corners")
                clean["poly"] = tidy([[_num(p[0], where), _num(p[1], where)] for p in poly])
                if len(clean["poly"]) < 3 or area(clean["poly"]) < 0.05:
                    raise PlanError(f"{where} ({clean['name']}) has no area")
                if crosses_itself(clean["poly"]):
                    raise PlanError(f"{where} ({clean['name']}): its outline crosses itself")
                if item.get("outdoor") is not None:
                    clean["outdoor"] = bool(item["outdoor"])
                if item.get("height") is not None:
                    clean["height"] = _num(item["height"], f"{where} height", 1, 20)
            elif kind == "furniture":
                clean["name"] = _text(item.get("name"), 30)
                for k in ("x", "y"):
                    clean[k] = _num(item.get(k), f"{where} {k} (its centre)")
                for k in ("w", "d"):
                    clean[k] = _num(item.get(k), f"{where} {k}", 0.05, 30)
                clean["h"] = _num(item.get("h", 0.75), f"{where} h", 0.02, 10)
                clean["angle"] = _num(item.get("angle", 0), f"{where} angle", -360, 360)
            else:
                for k in ("x1", "y1", "x2", "y2"):
                    clean[k] = _num(item.get(k), f"{where} {k}")
                if dist(*seg(clean)) < 0.1:
                    raise PlanError(f"{where} is shorter than 10 cm")
                if kind == "doors":
                    for k, ok in (("hinge", ("start", "end")), ("swing", ("left", "right")), ("type", ("swing", "sliding", "double"))):
                        if item.get(k) is not None:
                            if item[k] not in ok:
                                raise PlanError(f"{where}: {k} is one of {', '.join(ok)}")
                            clean[k] = item[k]
                    clean["head"] = _num(item.get("head", 2.0), f"{where} head", 1, 10)
                if kind == "windows":
                    clean["sill"] = _num(item.get("sill", 0.9), f"{where} sill", 0, 10)
                    clean["head"] = _num(item.get("head", 2.1), f"{where} head", 0.2, 10)
                    if clean["head"] <= clean["sill"]:
                        raise PlanError(f"{where}: its head must be above its sill")
                if kind == "walls":
                    clean["t"] = _num(item.get("t", out["wall_inner"]), f"{where} t", 0.02, 2)
            if item.get("new"):
                clean["new"] = True
            if item.get("assumed"):
                clean["assumed"] = True
            items.append(clean)
        out[kind] = items
    for k in ("assumed", "notes"):
        out[k] = [_text(n, 160) for n in raw.get(k) or [] if _text(n)][:20]
    return out


def tidy(poly):
    """Corners without repeats and without points in the middle of a straight side."""
    pts = [p for i, p in enumerate(poly) if dist(p, poly[i - 1]) > T / 2]
    again = True
    while again and len(pts) > 3:
        again = False
        for i, p in enumerate(pts):
            a, b = pts[i - 1], pts[(i + 1) % len(pts)]
            if dist(a, b) > T and along(a, b, p)[1] < 0.002 and -T < along(a, b, p)[0] < dist(a, b) + T:
                pts.pop(i)
                again = True
                break
    return pts


def crosses_itself(poly):
    es = edges(poly)
    return any(_cross(es[i], es[j]) for i in range(len(es)) for j in range(i + 2, len(es))
               if not (i == 0 and j == len(es) - 1))


def _cross(e, f):
    """Whether two segments cross in the middle of both (touching does not count)."""
    (a, b), (c, d) = e, f

    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    s1, s2, s3, s4 = side(a, b, c), side(a, b, d), side(c, d, a), side(c, d, b)
    m1, m2 = T * dist(a, b), T * dist(c, d)
    return s1 * s2 < 0 and s3 * s4 < 0 and min(abs(s1), abs(s2)) > m1 and min(abs(s3), abs(s4)) > m2


def is_outdoor(room):
    return room["outdoor"] if "outdoor" in room else bool(OUTDOOR.search(room["name"]))


def find(plan, kind, ref):
    items = plan[kind]
    for item in items:
        if item["id"] == str(ref):
            return item
    same = [i for i in items if i.get("name") and _fold(i["name"]) == _fold(ref)]
    if len(same) == 1:
        return same[0]
    names = ", ".join(f"{i['id']}" + (f" ({i['name']})" if i.get("name") else "") for i in items) or "none"
    raise PlanError(f"no {kind} called {ref!r}" + (" -- more than one has that name, use its id" if same else "") + f". There are: {names}")


def wall_pieces(plan):
    """Every wall as [a, b, {room ids}], cut where any room's corner touches it."""
    corners = [p for r in plan["rooms"] for p in r["poly"]]
    found = {}
    for r in plan["rooms"]:
        for a, b in edges(r["poly"]):
            d = dist(a, b)
            cuts = {0.0: a, d: b}
            for p in corners:
                s, off = along(a, b, p)
                if off < T and T < s < d - T and all(abs(s - c) > T for c in cuts):
                    cuts[s] = p
            pts = [cuts[s] for s in sorted(cuts)]
            for p, q in zip(pts, pts[1:]):
                key = tuple(sorted(((round(p[0] / T), round(p[1] / T)), (round(q[0] / T), round(q[1] / T)))))
                a2, b2 = sorted((tuple(p), tuple(q)))
                hit = next((found[k] for k in _near(key) if k in found), None)
                if hit:
                    hit[2].add(r["id"])
                else:
                    found[key] = [a2, b2, {r["id"]}]
    return sorted(found.values(), key=lambda w: (w[0], w[1]))


def _near(key):
    (a, b), (c, d) = key
    yield key
    for da in (-1, 0, 1):
        for db in (-1, 0, 1):
            for dc in (-1, 0, 1):
                for dd in (-1, 0, 1):
                    yield tuple(sorted(((a + da, b + db), (c + dc, d + dd))))


def shared_walls(plan, first, second):
    """The straight walls between two rooms ('outside' for no room, or a yard),
    longest first, each from its lower-left end."""
    a = find(plan, "rooms", first)["id"]
    outside = _fold(second) in ("outside", "exterior", "afuera", "fuera", "calle", "street")
    b = None if outside else find(plan, "rooms", second)["id"]
    yards = {r["id"] for r in plan["rooms"] if is_outdoor(r)}
    if a == b:
        raise PlanError("a wall is between two different rooms")
    mine = [[p, q] for p, q, rooms in wall_pieces(plan)
            if a in rooms and ((len(rooms) == 1 or (rooms - {a}) <= yards) if outside else b in rooms)]
    merged = True
    while merged:
        merged = False
        for i in range(len(mine)):
            for j in range(i + 1, len(mine)):
                (p, q), (r, s) = mine[i], mine[j]
                ends = sorted({p, q, r, s})
                lo, hi = ends[0], ends[-1]
                if min(dist(p, r), dist(p, s), dist(q, r), dist(q, s)) < 2 * T and all(along(lo, hi, e)[1] < T for e in ends):
                    mine[i] = [lo, hi]
                    mine.pop(j)
                    merged = True
                    break
            if merged:
                break
    if not mine:
        raise PlanError(f"{first} and {second} share no wall on this plan")
    return sorted(mine, key=lambda w: (-round(dist(*w), 2), w))


def pick_wall(plan, spec):
    pair = spec.get("between")
    if not isinstance(pair, list) or len(pair) != 2:
        raise PlanError('say which wall: "between": ["Room A", "Room B"] (or "outside")')
    walls = shared_walls(plan, *pair)
    n = int(spec.get("wall") or 1)
    if not 1 <= n <= len(walls):
        raise PlanError(f"{pair[0]} and {pair[1]} share {len(walls)} wall(s), longest first; there is no number {n}")
    return walls[n - 1]


def place(plan, kind, item):
    """Turn `between` + `width` + `at` into a segment, so nobody has to work out
    coordinates. `at` runs from the wall's left end, or its lower end."""
    if "between" not in item:
        return item
    a, b = pick_wall(plan, item)
    long = dist(a, b)
    width = long if kind in ("demolish",) and item.get("width") is None else _num(
        item.get("width", 0.8 if kind == "doors" else 1.2), "width", 0.1, 50)
    if width > long + T:
        raise PlanError(f"that wall is {long:.2f} m long: {width:.2f} m does not fit")
    start = _num(item["at"], "at", 0, 1000) if item.get("at") is not None else (long - width) / 2
    if start + width > long + T:
        raise PlanError(f"at {start:.2f} m, {width:.2f} m runs past the end of a {long:.2f} m wall")
    ux, uy = (b[0] - a[0]) / long, (b[1] - a[1]) / long
    out = {k: v for k, v in item.items() if k not in ("between", "width", "at", "wall")}
    out.update(x1=round(a[0] + ux * start, 3), y1=round(a[1] + uy * start, 3),
               x2=round(a[0] + ux * (start + width), 3), y2=round(a[1] + uy * (start + width), 3))
    return out


def move_wall(plan, spec):
    a, b = pick_wall(plan, spec)
    by = _num(spec.get("by"), "by", 0.01, 50)
    if spec.get("towards") is None:
        raise PlanError('say which way: "towards": one of the two rooms (that one gets smaller)')
    target = find(plan, "rooms", spec["towards"])
    if target["name"] != find(plan, "rooms", spec["between"][0])["name"] and _fold(spec["between"][1]) not in (
            _fold(target["name"]), _fold(target["id"])):
        raise PlanError("`towards` is one of the two rooms the wall is between")
    d = dist(a, b)
    nx, ny = -(b[1] - a[1]) / d, (b[0] - a[0]) / d
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    if not inside(target["poly"], mid[0] + nx * 0.05, mid[1] + ny * 0.05):
        nx, ny = -nx, -ny
    dx, dy = nx * by, ny * by

    def on(p):
        s, off = along(a, b, p)
        return off < T and -T < s < d + T
    for room in plan["rooms"]:
        pts = []
        for p, q in edges(room["poly"]):       # split its sides at the wall's ends
            pts.append(p)
            inner = [(along(p, q, e)[0], e) for e in (a, b) if along(p, q, e)[1] < T and T < along(p, q, e)[0] < dist(p, q) - T]
            pts += [list(e) for _, e in sorted(inner)]
        n = len(pts)
        moves = [on(pts[i]) and on(pts[(i + 1) % n]) for i in range(n)]       # side i -> i+1
        if not any(moves):
            continue
        out = []
        for i, p in enumerate(pts):
            before, after = moves[i - 1], moves[i]
            moved = [round(p[0] + dx, 3), round(p[1] + dy, 3)]
            if before and after:
                out.append(moved)
            elif not before and not after:
                out.append(p)
            else:
                other = pts[i - 1] if after else pts[(i + 1) % n]
                if along(p, (p[0] + dx, p[1] + dy), other)[1] < T:
                    if (other[0] - p[0]) * (other[0] - moved[0]) + (other[1] - p[1]) * (other[1] - moved[1]) < 1e-6:
                        raise PlanError(f"{by:.2f} m takes that wall past the other side of {room['name']}")
                    out.append(moved)          # the next side runs the way the wall moves: it stretches
                else:
                    out += [p, moved] if after else [moved, p]
        room["poly"] = out
        if len(tidy(out)) < 3 or area(tidy(out)) < 0.05 or crosses_itself(tidy(out)):
            raise PlanError(f"moving that wall {by:.2f} m leaves {room['name']} with an impossible shape")
    for kind in SEGMENTS:
        for item in plan[kind]:
            p, q = seg(item)
            if all(along(a, b, e)[1] < ON_WALL and -T < along(a, b, e)[0] < d + T for e in (p, q)):
                for k, v in (("x1", dx), ("x2", dx), ("y1", dy), ("y2", dy)):
                    item[k] = round(item[k] + v, 3)


def apply_changes(plan, changes):
    plan = json.loads(json.dumps(plan))
    if not isinstance(changes, list):
        raise PlanError("`changes` is a list")
    for n, change in enumerate(changes, 1):
        try:
            if not isinstance(change, dict):
                raise PlanError("a change is an object")
            if "move_wall" in change:
                move_wall(plan, change["move_wall"])
            elif "add" in change:
                kind = change["add"]
                items = change.get("items") or [change.get("item")]
                if kind in ("assumed", "notes"):
                    plan[kind] = plan[kind] + [str(i) for i in items if i]
                elif kind in KINDS:
                    for item in items:
                        if not isinstance(item, dict):
                            raise PlanError("`item` is an object")
                        plan[kind].append({"new": True, **place(plan, kind, item)} if kind != "demolish" else place(plan, kind, item))
                else:
                    raise PlanError(f"`add` is one of {', '.join([*KINDS, 'assumed', 'notes'])}")
            elif "edit" in change:
                if change["edit"] not in KINDS or not isinstance(change.get("with"), dict):
                    raise PlanError('{"edit": kind, "id": ..., "with": {what changes}}')
                item = find(plan, change["edit"], change.get("id"))
                item.update({k: v for k, v in place(plan, change["edit"], dict(change["with"])).items() if k != "id"})
            elif "remove" in change:
                if change["remove"] in ("assumed", "notes"):
                    plan[change["remove"]] = [x for x in plan[change["remove"]] if x != change.get("text")]
                elif change["remove"] in KINDS:
                    plan[change["remove"]].remove(find(plan, change["remove"], change.get("id")))
                else:
                    raise PlanError(f"`remove` is one of {', '.join(KINDS)}")
            elif "set" in change:
                extra = set(change["set"]) - {"name", "what", "north", *DEFAULTS}
                if extra:
                    raise PlanError(f"`set` takes name, what, north, {', '.join(DEFAULTS)}; not {', '.join(sorted(extra))}")
                plan.update(change["set"])
            else:
                raise PlanError("a change is one of move_wall, add, edit, remove, set")
            plan = check_plan(plan)
        except PlanError as e:
            raise PlanError(f"change {n}: {e}. Nothing was saved.") from None
    return plan


# --- what is built ------------------------------------------------------------

def build(plan, keep=None):
    """The walls as they are drawn: solid pieces, and what cuts them.

    -> {"walls": [{a, b, t, outer, new, height, end_a, end_b}], "gone": [...],
        "yard": [(a, b)], "cuts": {id: wall}, "loose": [ids on no wall]}

    *keep* leaves only the walls of those rooms. They are judged on the whole
    plan first, so a partition does not turn into an outside wall because the
    room behind it is not on the sheet."""
    rooms = {r["id"]: r for r in plan["rooms"]}
    yards = {i for i, r in rooms.items() if is_outdoor(r)}
    out = {"walls": [], "gone": [], "yard": [], "cuts": {}, "loose": []}
    lines = []
    for a, b, ids in wall_pieces(plan):
        if keep is not None and not ids & keep:
            continue
        indoor = ids - yards
        if not indoor:
            out["yard"].append((a, b))
            continue
        outer = len(indoor) == 1
        lines.append({"a": a, "b": b, "t": plan["wall_outer" if outer else "wall_inner"], "outer": outer, "new": False,
                      "height": max(rooms[i].get("height", plan["height"]) for i in indoor)})
    for w in (plan if keep is None else only(plan, keep))["walls"]:
        a, b = sorted(seg(w))
        lines.append({"a": a, "b": b, "t": w["t"], "outer": False, "new": True, "height": plan["height"]})
    cutters = [(k, i) for k in ("doors", "windows", "openings", "demolish") for i in plan[k]]
    used = set()
    for ln in lines:
        a, b, d = ln["a"], ln["b"], dist(ln["a"], ln["b"])
        cuts = []
        for kind, item in cutters:
            p, q = seg(item)
            (s1, o1), (s2, o2) = along(a, b, p), along(a, b, q)
            lo, hi = max(0.0, min(s1, s2)), min(d, max(s1, s2))
            if max(o1, o2) < ON_WALL and hi - lo > 0.05:
                cuts.append((lo, hi, kind, item))
                used.add(item["id"])
                seen = out["cuts"].get(item["id"])
                if seen is None or max(o1, o2) < seen[1]:
                    out["cuts"][item["id"]] = (ln, max(o1, o2))
        ux, uy = (b[0] - a[0]) / d, (b[1] - a[1]) / d

        def at(s, a=a, ux=ux, uy=uy):
            return (a[0] + ux * s, a[1] + uy * s)
        marks = sorted({0.0, d, *(c for lo, hi, _, _ in cuts for c in (lo, hi))})
        run = None
        for lo, hi in zip(marks, marks[1:]):
            if hi - lo < 0.005:
                continue
            here = [(k, i) for l, h, k, i in cuts if l < (lo + hi) / 2 < h]
            if not here:
                if run and abs(run["to"] - lo) < 0.006:
                    run["to"], run["b"], run["end_b"] = hi, at(hi), hi > d - 0.006
                else:
                    run = {**ln, "a": at(lo), "b": at(hi), "to": hi, "end_a": lo < 0.006, "end_b": hi > d - 0.006}
                    out["walls"].append(run)
                continue
            run = None
            piece = {**ln, "a": at(lo), "b": at(hi)}
            if any(k == "demolish" for k, _ in here):
                out["gone"].append(piece)
            else:                               # what is left above a door and around a window
                for k, i in here:
                    if k != "openings":
                        out.setdefault("holes", []).append({**piece, "sill": i.get("sill", 0.0), "head": i["head"], "glass": k == "windows"})
    out["loose"] = [i["id"] for _, i in cutters if i["id"] not in used]
    for w in out["walls"]:
        w.pop("to", None)
    return out


def quad(a, b, t, ea=0.0, eb=0.0):
    d = dist(a, b) or 1
    ux, uy = (b[0] - a[0]) / d, (b[1] - a[1]) / d
    a, b = (a[0] - ux * ea, a[1] - uy * ea), (b[0] + ux * eb, b[1] + uy * eb)
    nx, ny = -uy * t / 2, ux * t / 2
    return [(a[0] - nx, a[1] - ny), (b[0] - nx, b[1] - ny), (b[0] + nx, b[1] + ny), (a[0] + nx, a[1] + ny)]


def furniture_poly(f):
    c, s = math.cos(math.radians(f["angle"])), math.sin(math.radians(f["angle"]))
    return [(f["x"] + x * c - y * s, f["y"] + x * s + y * c)
            for x, y in ((-f["w"] / 2, -f["d"] / 2), (f["w"] / 2, -f["d"] / 2), (f["w"] / 2, f["d"] / 2), (-f["w"] / 2, f["d"] / 2))]


def measures(plan):
    rows = []
    for r in plan["rooms"]:
        xs, ys = [p[0] for p in r["poly"]], [p[1] for p in r["poly"]]
        rows.append({"id": r["id"], "name": r["name"], "width": round(max(xs) - min(xs), 2), "depth": round(max(ys) - min(ys), 2),
                     "area": round(area(r["poly"]), 2), "outdoor": is_outdoor(r)})
    return rows


def checks(plan, built):
    out = []
    if built["loose"]:
        out.append(f"on no wall, so not drawn as an opening: {', '.join(built['loose'])}")
    rooms = plan["rooms"]
    for i, r in enumerate(rooms):
        for s in rooms[i + 1:]:
            if any(_cross(e, f) for e in edges(r["poly"]) for f in edges(s["poly"])):
                out.append(f"{r['name']} and {s['name']} overlap")
    walls = [quad(w["a"], w["b"], w["t"]) for w in built["walls"]]
    for f in plan["furniture"]:
        poly = furniture_poly(f)
        if any(_cross(e, g) for e in edges(poly) for w in walls for g in edges(w)):
            out.append(f"{f['name'] or f['id']} runs into a wall")
        elif not any(inside(r["poly"], f["x"], f["y"]) for r in rooms):
            out.append(f"{f['name'] or f['id']} is in no room")
    for d in plan["doors"]:                   # the house's own were measured walking through them
        if d.get("new") and dist(*seg(d)) < 0.7:
            out.append(f"door {d['id']} is only {dist(*seg(d)) * 100:.0f} cm wide")
    holes = [(i, *seg(i)) for k in ("doors", "windows") for i in plan[k]]
    for n, (i, a, b) in enumerate(holes):
        for j, c, d in holes[n + 1:]:
            lo, hi = sorted((along(a, b, c)[0], along(a, b, d)[0]))
            if max(along(a, b, c)[1], along(a, b, d)[1]) < ON_WALL and min(hi, dist(a, b)) - max(lo, 0) > 0.05 and (i.get("new") or j.get("new")):
                out.append(f"{i['id']} and {j['id']} are on the same stretch of wall")
    return out


# --- the sheet ----------------------------------------------------------------

WORDS = {
    "en": {"scale": "Scale", "version": "Version", "sheet": "Sheet", "date": "Date", "prelim": "Preliminary, not for construction",
           "print": "Print at 100%, not “fit to page”: this bar must measure {n} mm", "new": "new", "gone": "to demolish", "stays": "stays",
           "assumed": "Assumed", "notes": "Notes", "room": "Room", "width": "Width", "depth": "Depth", "area": "Area", "doors": "Doors", "windows": "Windows",
           "id": "No.", "sill": "Sill", "head": "Head", "indoor": "Total indoors", "outdoor": "Total outdoors", "table": "Measurements",
           "axes": "Measured between wall centre lines", "north": "N", "key": "Rooms"},
    "es": {"scale": "Escala", "version": "Versión", "sheet": "Hoja", "date": "Fecha", "prelim": "Preliminar, no apto para construcción",
           "print": "Imprime al 100 %, sin «ajustar a la página»: esta barra debe medir {n} mm", "new": "nuevo", "gone": "por demoler", "stays": "se mantiene",
           "assumed": "Supuesto", "notes": "Notas", "room": "Recinto", "width": "Ancho", "depth": "Fondo", "area": "Superficie", "doors": "Puertas", "windows": "Ventanas",
           "id": "N.º", "sill": "Antepecho", "head": "Dintel", "indoor": "Total interior", "outdoor": "Total exterior", "table": "Medidas",
           "axes": "Medido entre ejes de muros", "north": "N", "key": "Recintos"},
}
INK, NEW, GONE, SOFT = "#123A6B", "#C2410C", "#7B8794", "#5B7393"


def f1(v):
    """A number for the SVG: always the same text for the same value."""
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def chain(plan, side):
    """Where the outline changes, seen from one side of the building."""
    flip = side in ("left", "right")
    sign = 1 if side in ("top", "right") else -1
    es = [((a[1], a[0]), (b[1], b[0])) if flip else (a, b) for r in plan["rooms"] for a, b in edges(r["poly"])]
    marks = []
    for x, y in sorted({p for e in es for p in map(tuple, e)}):
        for near in (x - 0.03, x + 0.03):
            hidden = any(min(a[0], b[0]) < near < max(a[0], b[0])
                         and sign * (a[1] + (b[1] - a[1]) * (near - a[0]) / (b[0] - a[0]) - y) > T for a, b in es)
            if not hidden:
                marks.append(x)
                break
    out = []
    for m in sorted(marks):
        if not out or m - out[-1] > 0.05:
            out.append(m)
    return out


def sheet_svg(plan, built, sheet, scale, lang):
    w = WORDS[lang]

    def n(v, digits=2):
        s = f"{v:.{digits}f}"
        return s.replace(".", ",") if lang == "es" else s
    W, H = sheet
    k = 1000 / scale                          # mm on paper per metre
    xs = [p[0] for r in plan["rooms"] for p in r["poly"]]
    ys = [p[1] for r in plan["rooms"] for p in r["poly"]]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    ox = (W - (x1 - x0) * k) / 2
    oy = FRAME + CHAIN + ((H - 2 * FRAME - BLOCK - 2 * CHAIN) - (y1 - y0) * k) / 2 + (y1 - y0) * k

    def X(x):
        return ox + (x - x0) * k

    def Y(y):
        return oy - (y - y0) * k

    def path(pts, close=True):
        return "M" + "L".join(f"{f1(X(x))} {f1(Y(y))}" for x, y in pts) + ("Z" if close else "")

    def text(x, y, s, size, anchor="middle", extra=""):
        return f'<text x="{f1(x)}" y="{f1(y)}" font-size="{f1(size)}" text-anchor="{anchor}"{extra}>{escape(str(s))}</text>'
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{f1(W)}mm" height="{f1(H)}mm" viewBox="0 0 {f1(W)} {f1(H)}" data-plan="{ox:.3f} {oy:.3f} {k:.4f} {x0:.3f} {y0:.3f}" fill="none" stroke="{INK}" stroke-width=".18" font-family="\'IBM Plex Sans\',Arial,sans-serif">']
    o.append(f'<rect x="{FRAME}" y="{FRAME}" width="{f1(W - 2 * FRAME)}" height="{f1(H - 2 * FRAME)}" stroke-width=".5"/>')
    # rooms outdoors, walls, what goes, what is new
    for r in plan["rooms"]:
        if is_outdoor(r):
            o.append(f'<path d="{path(r["poly"])}" fill="#F1F5EE" stroke="none"/>')
    for a, b in built["yard"]:
        o.append(f'<path d="{path([a, b], False)}" stroke-width=".25" stroke="{SOFT}"/>')
    for p in plan["furniture"]:
        c = NEW if p.get("new") else SOFT
        o.append(f'<path d="{path(furniture_poly(p))}" stroke="{c}" fill="#fff"/>')
        size = min(2.2, p["w"] * k / max(1, len(p["name"])) / 0.55)
        if p["name"] and size >= 1.2:
            o.append(text(X(p["x"]), Y(p["y"]) + size * .35, p["name"], size, extra=f' fill="{c}" stroke="none"'))
    for hue, on in ((INK, False), (NEW, True)):
        d = "".join(path(quad(v["a"], v["b"], v["t"], v["t"] / 2 if v.get("end_a") else 0, v["t"] / 2 if v.get("end_b") else 0))
                    for v in built["walls"] if v["new"] == on)
        if d:
            o.append(f'<path d="{d}" fill="{hue}" stroke="{hue}" stroke-width=".05"/>')
    for v in built["gone"]:
        o.append(f'<path d="{path(quad(v["a"], v["b"], v["t"]))}" stroke="{GONE}" stroke-dasharray="1.2 .8"/>')
    by_id = {r["id"]: r for r in plan["rooms"]}
    for d in plan["doors"]:
        if d["id"] not in built["cuts"]:
            continue
        o.append(_door(d, built["cuts"][d["id"]][0], by_id, X, Y, k))
    for v in plan["windows"]:
        if v["id"] not in built["cuts"]:
            continue
        ln = built["cuts"][v["id"]][0]
        a, b = _snap(seg(v), ln)
        c = NEW if v.get("new") else INK
        o.append(f'<path d="{path(quad(a, b, ln["t"]))}{path([a, b], False)}" fill="#fff" stroke="{c}"/>')
    # names, sizes and areas
    key = []
    busy = [furniture_poly(p) for p in plan["furniture"]] + [
        _swept(d, built["cuts"][d["id"]][0], by_id) for d in plan["doors"] if d["id"] in built["cuts"]]
    for r in plan["rooms"]:
        (lx, ly), clear = label_spot(r["poly"], [q for q in busy if any(inside(r["poly"], *p) for p in [_mid(q)])])
        rx, ry = [p[0] for p in r["poly"]], [p[1] for p in r["poly"]]
        free = 2 * clear * k
        across = min([_span(r["poly"], lx, ly) * k - 2] + [2 * _gap(q, lx, ly) * k for q in busy if _gap(q, lx, ly) > 0])
        lines = [(r["name"], 1.0, 700), (f"{n(max(rx) - min(rx))} × {n(max(ry) - min(ry))}", .8, 400), (f"{n(area(r['poly']), 1)} m²", .8, 400)]
        best = None
        for size in (3.2, 2.8, 2.4, 2.1, 1.8, 1.6):
            for show in (lines, [lines[0], lines[2]]):
                if all(len(s) * size * m * .56 <= across for s, m, _ in show) and sum(m * size * 1.25 for _, m, _ in show) <= max(free, 0) * 1.05:
                    best = (size, show)
                    break
            if best:
                break
        if not best:
            key.append((r["name"], area(r["poly"])))
            o.append(f'<circle cx="{f1(X(lx))}" cy="{f1(Y(ly))}" r="1.9" fill="#fff"/>' + text(X(lx), Y(ly) + .75, len(key), 2.1, extra=f' fill="{INK}" stroke="none" font-weight="700"'))
            continue
        size, show = best
        yy = Y(ly) - sum(m for _, m, _ in show) * size * 1.25 / 2
        for s, m, weight in show:
            yy += m * size * 1.25
            o.append(text(X(lx), yy - m * size * .3, s, m * size, extra=f' fill="{INK}" stroke="none" font-weight="{weight}"'))
    # dimension chains: each side as it is seen from there, and the whole
    def dims(marks, side, off):
        flip = side in ("left", "right")
        base = {"top": Y(y1) - off, "bottom": Y(y0) + off, "left": X(x0) - off, "right": X(x1) + off}[side]
        place_ = Y if flip else X
        for a, b in zip(marks, marks[1:]):
            p, q = place_(a), place_(b)
            s, room = n(b - a), abs(q - p)
            line = f'M{f1(base)} {f1(p)}V{f1(q)}' if flip else f'M{f1(p)} {f1(base)}H{f1(q)}'
            ticks = "".join(f'M{f1(base - .8)} {f1(v + .8)}L{f1(base + .8)} {f1(v - .8)}' if flip else f'M{f1(v - .8)} {f1(base + .8)}L{f1(v + .8)} {f1(base - .8)}' for v in (p, q))
            o.append(f'<path d="{line}{ticks}" stroke="{SOFT}" stroke-width=".13"/>')
            size = 2.1 if room > len(s) * 1.25 else 1.5
            lift = .7 if room > len(s) * size * .5 else 2.9      # a short one is written above its neighbours
            mid = (p + q) / 2
            o.append(text(base - lift, mid, s, size, extra=f' transform="rotate(-90 {f1(base - lift)} {f1(mid)})" fill="{INK}" stroke="none"') if flip
                     else text(mid, base - lift, s, size, extra=f' fill="{INK}" stroke="none"'))
    for side in ("top", "bottom", "left", "right"):
        marks = chain(plan, side)
        whole = [y0, y1] if side in ("left", "right") else [x0, x1]
        if len(marks) > 2:
            dims(marks, side, 5)
        if side in ("top", "left"):
            dims(whole, side, 10.5 if len(marks) > 2 else 5)
    # the title block
    ty = H - FRAME - BLOCK
    o.append(f'<path d="M{FRAME} {f1(ty)}H{f1(W - FRAME)}" stroke-width=".5"/>')
    fill = f' fill="{INK}" stroke="none"'
    left, right = FRAME + 4, W - FRAME - 4
    o.append(text(left, ty + 7, plan["name"], 5, "start", fill + ' font-weight="700"'))
    if plan["what"]:
        o.append(text(left, ty + 11.5, plan["what"][:90], 2.5, "start", fill))
    bar = 50
    metres = bar / k
    o.append(f'<path d="M{f1(left)} {f1(ty + 17)}h{bar}v1.6h-{bar}z" fill="#fff"/><path d="M{f1(left)} {f1(ty + 17)}h{bar // 2}v1.6h-{bar // 2}z" fill="{INK}"/>')
    o.append(text(left + bar + 1.5, ty + 18.6, f"{n(metres, 1 if metres * 10 % 1 < .001 else 2)} m", 2.1, "start", fill))
    o.append(text(left, ty + 22, w["print"].format(n=bar), 1.9, "start", fill))
    facts = [(w["scale"], f"1:{scale}"), (w["version"], plan["version"]), (w["date"], plan["date"] or "—")]
    for i, (label, value) in enumerate(facts):
        x = right - (len(facts) - i) * 24
        o.append(f'<path d="M{f1(x - 3)} {f1(ty)}v12" stroke-width=".25"/>' + text(x, ty + 4, label, 2, "start", fill) + text(x, ty + 9, value, 3.4, "start", fill + ' font-weight="700"'))
    o.append(f'<path d="M{f1(right - 75)} {f1(ty + 12)}H{f1(W - FRAME)}" stroke-width=".25"/>')
    o.append(text(right, ty + 16, w["prelim"], 2.3, "end", f' fill="{NEW}" stroke="none" font-weight="700"'))
    o.append(text(right, ty + 19.4, w["axes"], 1.9, "end", fill))
    if any(v["new"] for v in built["walls"]) or built["gone"] or any(i.get("new") for q in KINDS for i in plan[q]):
        lx = right - 58
        for colour, dash, label in ((INK, "", w["stays"]), (NEW, "", w["new"]), (GONE, ' stroke-dasharray="1.2 .8"', w["gone"])):
            o.append(f'<path d="M{f1(lx)} {f1(ty + 22)}h5" stroke="{colour}" stroke-width="1.1"{dash}/>' + text(lx + 6, ty + 22.7, label, 2, "start", fill))
            lx += 19
    said = [f"{w['assumed']}: {s}" for s in plan["assumed"]] + [f"{w['notes']}: {s}" for s in plan["notes"]]
    if key:
        said.insert(0, f"{w['key']}: " + "  ".join(f"{i} {name} ({n(a, 1)} m²)" for i, (name, a) in enumerate(key, 1)))
    room = int((right - 80 - (left + 78)) / 1.02)
    if room > 30:
        rows = [r for s in said for r in _wrap(s, room)]
        for i, row in enumerate(rows[:8]):
            o.append(text(left + 78, ty + 4 + i * 2.6, row if i < 7 or len(rows) <= 8 else "…", 1.9, "start", fill))
    if plan.get("north") is not None:
        cx, cy = W - FRAME - 9, FRAME + 10
        o.append(f'<g transform="translate({f1(cx)} {f1(cy)}) rotate({f1(plan["north"])})"><path d="M0 -6L2.2 4L0 2.4L-2.2 4Z" fill="{INK}"/>' + text(0, -7, w["north"], 2.6, extra=fill) + "</g>")
    o.append("</svg>")
    return "".join(o)


FRAME, BLOCK, CHAIN = 7, 25, 14


def _wrap(s, width):
    rows, row = [], ""
    for word in s.split():
        if row and len(row) + 1 + len(word) > width:
            rows.append(row)
            row = word
        else:
            row = f"{row} {word}".strip()
    return rows + [row] if row else rows


def _span(poly, x, y):
    """How wide a room is at one height, around a point in it."""
    hits = sorted(a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) for a, b in edges(poly) if (a[1] > y) != (b[1] > y))
    left = max((h for h in hits if h <= x), default=x)
    right = min((h for h in hits if h > x), default=x)
    return 2 * min(x - left, right - x)


def _mid(poly):
    return sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly)


def _gap(poly, x, y):
    """How far to the side of a point something stands, 0 if it is not level with it."""
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return 0 if y < min(ys) or y > max(ys) else max(min(xs) - x, x - max(xs), 0)


def _snap(pair, ln):
    """A door or window moved onto the centre line of the wall it is in."""
    a, b = ln["a"], ln["b"]
    d = dist(a, b)
    ux, uy = (b[0] - a[0]) / d, (b[1] - a[1]) / d
    s, e = sorted(along(a, b, p)[0] for p in pair)
    return (a[0] + ux * s, a[1] + uy * s), (a[0] + ux * e, a[1] + uy * e)


def _way(d, ln, rooms):
    """(a, b, width, normal, side, kind): how a door stands in its wall."""
    a, b = _snap(seg(d), ln)
    width = dist(a, b)
    nx, ny = -(b[1] - a[1]) / width, (b[0] - a[0]) / width      # to the left, walking a -> b
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    kind = d.get("type") or ("double" if width > 1.4 else "swing")
    if d.get("swing"):
        side = 1 if d["swing"] == "left" else -1
    else:                                     # not said: into the smaller of the two rooms
        size = [min((area(r["poly"]) for r in rooms.values() if inside(r["poly"], mid[0] + s * nx * .3, mid[1] + s * ny * .3)), default=1e9) for s in (1, -1)]
        side = 1 if size[0] <= size[1] else -1
    return a, b, width, nx, ny, side, kind


def _swept(d, ln, rooms):
    a, b, width, nx, ny, side, kind = _way(d, ln, rooms)
    r = {"sliding": .1, "double": width / 2}.get(kind, width) * side
    return [a, b, (b[0] + nx * r, b[1] + ny * r), (a[0] + nx * r, a[1] + ny * r)]


def _door(d, ln, rooms, X, Y, k):
    a, b, width, nx, ny, side, kind = _way(d, ln, rooms)
    c = NEW if d.get("new") else INK
    jambs = "".join(f"M{f1(X(p[0] - nx * ln['t'] / 2))} {f1(Y(p[1] - ny * ln['t'] / 2))}L{f1(X(p[0] + nx * ln['t'] / 2))} {f1(Y(p[1] + ny * ln['t'] / 2))}" for p in (a, b))
    if kind == "sliding":
        q = quad((a[0] + nx * side * ln["t"] * .7, a[1] + ny * side * ln["t"] * .7), (b[0] + nx * side * ln["t"] * .7, b[1] + ny * side * ln["t"] * .7), .04)
        return f'<path d="{jambs}M' + "L".join(f"{f1(X(x))} {f1(Y(y))}" for x, y in q) + f'Z" stroke="{c}"/>'
    leaves = [(a, b, width / 2), (b, a, width / 2)] if kind == "double" else [(b, a, width) if d.get("hinge") == "end" else (a, b, width)]
    out = jambs
    for hinge, other, r in leaves:
        vx, vy = (other[0] - hinge[0]) / width, (other[1] - hinge[1]) / width
        tip = (hinge[0] + nx * side * r, hinge[1] + ny * side * r)
        shut = (hinge[0] + vx * r, hinge[1] + vy * r)
        turn = 0 if (vx * ny - vy * nx) * side > 0 else 1
        out += f"M{f1(X(hinge[0]))} {f1(Y(hinge[1]))}L{f1(X(tip[0]))} {f1(Y(tip[1]))}A{f1(r * k)} {f1(r * k)} 0 0 {1 - turn} {f1(X(shut[0]))} {f1(Y(shut[1]))}"
    return f'<path d="{out}" stroke="{c}"/>'


def table_html(plan, lang):
    w = WORDS[lang]

    def n(v):
        return f"{v:.2f}".replace(".", ",") if lang == "es" else f"{v:.2f}"
    rows = measures(plan)

    def table(head, body):
        return "<table><thead><tr>" + "".join(f"<th>{escape(h)}</th>" for h in head) + "</tr></thead><tbody>" + "".join(
            "<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in r) + "</tr>" for r in body) + "</tbody></table>"
    out = [f"<h1>{escape(plan['name'])}: {w['table'].lower()}</h1><p>{w['version']} {plan['version']} — {escape(plan['date'])}. {w['axes']}.</p><div class=cols>"]
    body = [(r["name"], n(r["width"]), n(r["depth"]), n(r["area"])) for r in rows]
    for label, outdoor in ((w["indoor"], False), (w["outdoor"], True)):
        if any(r["outdoor"] == outdoor for r in rows):
            body.append((label, "", "", n(sum(r["area"] for r in rows if r["outdoor"] == outdoor))))
    out.append(table((w["room"], f"{w['width']} (m)", f"{w['depth']} (m)", f"{w['area']} (m²)"), body))
    if plan["doors"]:
        out.append(table((w["doors"], f"{w['width']} (m)", f"{w['head']} (m)"), [(d["id"] + (f" ({w['new']})" if d.get("new") else ""), n(dist(*seg(d))), n(d["head"])) for d in plan["doors"]]))
    if plan["windows"]:
        out.append(table((w["windows"], f"{w['width']} (m)", f"{w['sill']} (m)", f"{w['head']} (m)"),
                         [(d["id"] + (f" ({w['new']})" if d.get("new") else ""), n(dist(*seg(d))), n(d["sill"]), n(d["head"])) for d in plan["windows"]]))
    out.append("</div>")
    for k in ("assumed", "notes"):
        if plan[k]:
            out.append(f"<h2>{w[k]}</h2><ul>" + "".join(f"<li>{escape(s)}</li>" for s in plan[k]) + "</ul>")
    return "".join(out)


def pick_sheet(plan, sheet, scale):
    """(paper, (w, h) in mm, scale): the largest usual scale that fits."""
    xs = [p[0] for r in plan["rooms"] for p in r["poly"]]
    ys = [p[1] for r in plan["rooms"] for p in r["poly"]]
    w, h = (max(xs) - min(xs)) * 1000, (max(ys) - min(ys)) * 1000
    name = str(sheet or "A4").upper()
    if name not in SHEETS:
        raise PlanError(f"`sheet` is one of {', '.join(SHEETS)}")
    long, short = SHEETS[name]
    best = None
    for W, H in ((long, short), (short, long)):
        rw, rh = W - 2 * FRAME - 2 * CHAIN, H - 2 * FRAME - 2 * CHAIN - BLOCK
        fits = [s for s in SCALES if w / s <= rw and h / s <= rh]
        if scale:
            fits = [s for s in fits if s == int(scale)]
        if fits and (best is None or fits[0] < best[2]):
            best = (name, (W, H), fits[0])
    if not best:
        raise PlanError(f"{w / 1000:.1f} × {h / 1000:.1f} m does not fit on {name}" + (f" at 1:{scale}" if scale else "") +
                        ". Use a larger sheet, a smaller scale, or `show` only some rooms")
    return best


def page_html(plan, sheet=None, scale=None, lang="en", keep=None):
    built = build(plan, keep)
    plan = only(plan, keep)
    name, (W, H), scale = pick_sheet(plan, sheet, scale)
    svg = sheet_svg(plan, built, (W, H), scale, lang)
    return (f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><title>{escape(plan["name"])} v{plan["version"]}</title><style>'
            f"@page{{size:{f1(W)}mm {f1(H)}mm;margin:0}}*{{box-sizing:border-box}}body{{margin:0;background:#fff;color:{INK};font-family:'IBM Plex Sans',Arial,sans-serif;-webkit-print-color-adjust:exact;print-color-adjust:exact}}"
            f"svg{{display:block}}.table{{width:{f1(W)}mm;min-height:{f1(H - 1)}mm;padding:14mm;break-before:page;font-size:9.5pt}}h1{{font-size:15pt;margin:0 0 2mm}}h2{{font-size:11pt;margin:6mm 0 1mm}}p{{margin:0 0 5mm}}"
            f".cols{{columns:{'2' if W > H else '1'};column-gap:12mm}}table{{border-collapse:collapse;width:100%;margin:0 0 6mm}}tr{{break-inside:avoid}}th,td{{text-align:right;padding:1mm 1.5mm;border-bottom:.2mm solid #B9C7D8}}th:first-child,td:first-child{{text-align:left}}"
            f"</style></head><body>{svg}<section class=table>{table_html(plan, lang)}</section></body></html>"), name, scale


# --- three dimensions -----------------------------------------------------------

COLOURS = {"floor": (.80, .66, .48), "yard": (.62, .72, .50), "wall": (.94, .93, .89), "new": (.90, .52, .32),
           "glass": (.55, .76, .88), "furniture": (.55, .60, .70)}


def solids(plan, keep=None):
    """[(name, colour, base polygon, z from, z to)] -- upright prisms, metres."""
    built, out = build(plan, keep), []
    plan = only(plan, keep)
    for r in plan["rooms"]:
        y = is_outdoor(r)
        out.append((r["name"], "yard" if y else "floor", ccw(r["poly"]), -0.10, -0.03 if y else 0.0))
    for i, v in enumerate(built["walls"], 1):
        out.append((f"Wall {i}", "new" if v["new"] else "wall",
                    quad(v["a"], v["b"], v["t"], v["t"] / 2 if v.get("end_a") else 0, v["t"] / 2 if v.get("end_b") else 0), 0.0, v["height"]))
    for i, v in enumerate(built.get("holes", []), 1):
        for part, lo, hi in (("below", 0.0, v["sill"]), ("above", v["head"], v["height"])):
            if hi - lo > 0.01:
                out.append((f"Wall {part} opening {i}", "new" if v["new"] else "wall", quad(v["a"], v["b"], v["t"]), lo, hi))
        if v["glass"]:
            out.append((f"Window {i}", "glass", quad(v["a"], v["b"], 0.02), v["sill"], min(v["head"], v["height"])))
    for f in plan["furniture"]:
        out.append((f["name"] or f["id"], "furniture", furniture_poly(f), 0.0, f["h"]))
    return out


def triangles(poly):
    """Ear clipping, for the floor of an L-shaped room."""
    pts, out = [tuple(p) for p in ccw(poly)], []
    while len(pts) > 3:
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            if (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) <= 1e-9:
                continue
            if any(p not in (a, b, c) and inside([a, b, c], *p) for p in pts):
                continue
            out.append((a, b, c))
            pts.pop(i)
            break
        else:
            break
    return out + [tuple(pts[:3])] if len(pts) >= 3 else out


def obj_file(plan, keep=None):
    """Wavefront OBJ in millimetres, Z up, a colour on every corner."""
    o, n = [f"# {plan['name']} v{plan['version']} -- millimetres, Z up"], 0
    for name, colour, poly, lo, hi in solids(plan, keep):
        o += [f"o {name}", f"usemtl {colour}"]
        r, g, b = COLOURS[colour]

        def corner(p, z, r=r, g=g, b=b):
            return f"v {f1(p[0] * 1000)} {f1(p[1] * 1000)} {f1(z * 1000)} {r:.2f} {g:.2f} {b:.2f}"
        faces = [[(c, hi) for c in t] for t in triangles(poly)] + [[(c, lo) for c in t[::-1]] for t in triangles(poly)]
        for a, b2 in zip(poly, list(poly[1:]) + [poly[0]]):
            faces += [[(a, lo), (b2, lo), (b2, hi)], [(a, lo), (b2, hi), (a, hi)]]
        for face in faces:
            o += [corner(p, z) for p, z in face]
            o.append(f"f {n + 1} {n + 2} {n + 3}")
            n += 3
    return "\n".join(o) + "\n"


def step_file(plan, keep=None):
    """STEP (AP214), one named solid per wall, floor and piece: what a CAD
    program or Claude's 3D Builds opens as parts it can change. Millimetres."""
    ent = []

    def e(s):
        ent.append(s)
        return f"#{len(ent)}"

    def pt(p):
        return e("CARTESIAN_POINT('',({}))".format(",".join(f"{v:.3f}" for v in p)))

    def dr(p):
        return e("DIRECTION('',({}))".format(",".join(f"{v:.9f}" for v in p)))

    def ax(o, z, x):
        return e(f"AXIS2_PLACEMENT_3D('',{pt(o)},{dr(z)},{dr(x)})")

    def txt(s):
        return "".join(c if 32 <= ord(c) < 127 and c not in "'\\" else ("''" if c == "'" else f"\\X2\\{ord(c):04X}\\X0\\") for c in s)
    app = e("APPLICATION_CONTEXT('automotive design')")
    e(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,{app})")
    prod = e(f"PRODUCT('{txt(plan['name'])}','{txt(plan['name'])}','',({e(f'PRODUCT_CONTEXT({chr(39)*2},{app},{chr(39)}mechanical{chr(39)})')}))")
    e(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part','',({prod}))")
    form = e(f"PRODUCT_DEFINITION_FORMATION('','',{prod})")
    defn = e(f"PRODUCT_DEFINITION('design','',{form},{e(f'PRODUCT_DEFINITION_CONTEXT({chr(39)}part definition{chr(39)},{app},{chr(39)}design{chr(39)})')})")
    shape = e(f"PRODUCT_DEFINITION_SHAPE('','',{defn})")
    mm = e("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))")
    rad = e("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
    sr = e("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
    unc = e(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-3),{mm},'distance_accuracy_value','')")
    ctx = e(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({unc}))GLOBAL_UNIT_ASSIGNED_CONTEXT(({mm},{rad},{sr}))REPRESENTATION_CONTEXT('',''))")
    items = [ax((0, 0, 0), (0, 0, 1), (1, 0, 0))]
    for name, _, poly, lo, hi in solids(plan, keep):
        poly = ccw([(p[0] * 1000, p[1] * 1000) for p in poly])
        lo, hi, n = lo * 1000, hi * 1000, len(poly)
        P = [[(x, y, z) for x, y in poly] for z in (lo, hi)]
        V = [[e(f"VERTEX_POINT('',{pt(p)})") for p in ring] for ring in P]

        def edge(p, q, v, u):
            d = math.dist(p, q)
            line = e(f"LINE('',{pt(p)},{e(f'VECTOR({chr(39)*2},{dr([(b - a) / d for a, b in zip(p, q)])},1.)')})")
            return e(f"EDGE_CURVE('',{v},{u},{line},.T.)")
        ring = [[edge(P[z][i], P[z][(i + 1) % n], V[z][i], V[z][(i + 1) % n]) for i in range(n)] for z in (0, 1)]
        up = [edge(P[0][i], P[1][i], V[0][i], V[1][i]) for i in range(n)]

        def face(loop, origin, z, x):
            es = ",".join(e(f"ORIENTED_EDGE('',*,*,{c},{'.T.' if fwd else '.F.'})") for c, fwd in loop)
            bound = e(f"FACE_OUTER_BOUND('',{e(f'EDGE_LOOP({chr(39)*2},({es}))')},.T.)")
            return e(f"ADVANCED_FACE('',({bound}),{e(f'PLANE({chr(39)*2},{ax(origin, z, x)})')},.T.)")
        faces = [face([(c, False) for c in ring[0][::-1]], P[0][0], (0, 0, -1), (1, 0, 0)),
                 face([(c, True) for c in ring[1]], P[1][0], (0, 0, 1), (1, 0, 0))]
        for i in range(n):
            j = (i + 1) % n
            d = math.dist(P[0][i], P[0][j])
            u = ((P[0][j][0] - P[0][i][0]) / d, (P[0][j][1] - P[0][i][1]) / d)
            faces.append(face([(ring[0][i], True), (up[j], True), (ring[1][i], False), (up[i], False)], P[0][i], (u[1], -u[0], 0), (u[0], u[1], 0)))
        items.append(e(f"MANIFOLD_SOLID_BREP('{txt(name)}',{e(f'CLOSED_SHELL({chr(39)*2},({chr(44).join(faces)}))')})"))
    rep = e(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',({','.join(items)}),{ctx})")
    e(f"SHAPE_DEFINITION_REPRESENTATION({shape},{rep})")
    head = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('house plan'),'2;1');\n"
            f"FILE_NAME('{txt(_slug(plan['name']))}.step','{plan['date'] or '2000-01-01'}T00:00:00',(''),(''),'','','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n")
    return head + "\n".join(f"#{i}={s};" for i, s in enumerate(ent, 1)) + "\nENDSEC;\nEND-ISO-10303-21;\n"


# --- where plans are kept -------------------------------------------------------

def house_plan(floor=None):
    """The house as home-devices has it, asked for by this program: 23 outlines
    retyped by a model would come back as 22 and a half."""
    url, token = os.environ.get("HOME_DEVICES_URL", ""), os.environ.get("HOME_DEVICES_TOKEN", "")
    if not url or not token:
        raise PlanError("this house's plan is not available here (the home-devices service is off); pass the rooms as `data`")
    args = {"outline": True, **({"floor": floor} if floor else {})}
    req = urllib.request.Request(url.rstrip("/") + "/mcp", method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                                 data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                  "params": {"name": "rooms", "arguments": args}}).encode())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out = json.loads(json.load(r)["result"]["content"][0]["text"])
    except Exception as e:
        raise PlanError(f"the house's plan did not come: {e}") from None
    floors = [f for f in out.get("floors") or [] if (f.get("outline") or {}).get("sketch")]
    if not floors:
        raise PlanError(out.get("error") or "no floor of this house was drawn as rooms; pass the rooms as `data`")
    if len(floors) > 1:
        raise PlanError(f"say which `floor`: {', '.join(f['name'] for f in floors)}")
    return {"name": floors[0]["name"].capitalize(), **floors[0]["outline"]["sketch"]}


def clean_folder(folder):
    """Where the plan is kept, inside the person's own folder: `alfred/plans`,
    or the project's (what the conversation calls its folder)."""
    parts = [p for p in str(folder or SHARE_SUBDIR).replace("\\", "/").split("/") if p]
    if "alfred" in parts[:2]:                       # with the person's folder in front, or without
        parts = parts[parts.index("alfred"):]
    if parts[0] != "alfred" or len(parts) < 2 or any(p.startswith(".") for p in parts):
        raise PlanError(f"`folder` is a folder inside alfred/, like {SHARE_SUBDIR}")
    return "/".join(parts)


class Store:
    """The person's own folder on the household share, through the document
    skill's connection; the workspace when there is no share."""

    def __init__(self, folder=None):
        import create_doc
        self.doc = create_doc
        self.subdir = clean_folder(folder)
        self.doc.SHARE_SUBDIR = self.subdir
        self.local = create_doc.WORKSPACE / "media" / "plans"
        if self.subdir != SHARE_SUBDIR:
            self.local = self.local / self.subdir.rsplit("/", 1)[-1]
        self.local.mkdir(parents=True, exist_ok=True)

    def _unc(self):
        import smbclient
        smbclient.ClientConfig(username=os.environ.get("FILE_SHARE_USERNAME", "share"), password=os.environ.get("FILE_SHARE_PASSWORD", ""))
        return smbclient, "\\".join(["", "", self.doc.SHARE_HOST, self.doc.SHARE_NAME, self.doc.SHARE_FOLDER, *self.subdir.split("/")])

    def names(self):
        found = {p.name for p in self.local.glob("*.plan.json")}
        if self.doc.SHARE_FOLDER:
            try:
                smb, root = self._unc()
                found |= {n for n in smb.listdir(root) if n.endswith(".plan.json")}
            except Exception:
                pass
        return sorted(found)

    def versions(self, slug):
        return sorted(int(m[1]) for n in self.names() if (m := re.fullmatch(re.escape(slug) + r"-v(\d+)\.plan\.json", n)))

    def read(self, name):
        if self.doc.SHARE_FOLDER:
            try:
                smb, root = self._unc()
                with smb.open_file(root + "\\" + name, mode="r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        try:
            return json.loads((self.local / name).read_text(encoding="utf-8"))
        except OSError:
            raise PlanError(f"{name} could not be read") from None

    def save(self, name, data):
        path = self.local / name
        path.write_text(data, encoding="utf-8")
        return self.file(path)

    def file(self, path):
        rel, _ = self.doc._save_to_share(path, path.name)
        return f"download:{rel or path.relative_to(self.doc.WORKSPACE)}"


def run(req, store=None, today=None):
    store = store or Store(req.get("folder"))
    lang = "es" if str(req.get("lang") or "").lower().startswith("es") else "en"
    changes, before = req.get("changes") or [], None
    if req.get("list"):
        return {"plans": store.names()}
    if req.get("open"):
        slug = _slug(re.sub(r"-v\d+(\.plan\.json)?$", "", str(req["open"]).split("/")[-1]))
        have, source = store.versions(slug), store
        if not have and req.get("folder"):          # drawn before this was a project
            source = Store()
            have = source.versions(slug)
            store.doc.SHARE_SUBDIR = store.subdir
        if not have:
            raise PlanError(f"no plan called {req['open']!r}. There are: {', '.join(store.names()) or 'none'}")
        want = int(req.get("version") or have[-1])
        if want not in have:
            raise PlanError(f"{slug} has versions {', '.join(map(str, have))}")
        before = check_plan(source.read(f"{slug}-v{want}.plan.json"))
        plan, version = before, have[-1] + 1 if changes else want
    else:
        if req.get("from") == "house":
            plan = house_plan(req.get("floor"))
        elif isinstance(req.get("data"), dict):
            plan = req["data"]
        else:
            raise PlanError('start with "from": "house", or "data": {rooms, doors, ...}, or "open" a plan by its name')
        plan = check_plan({**plan, "name": req.get("name") or plan.get("name"), "version": 1})
        if any("outdoor" not in r and is_outdoor(r) for r in plan["rooms"]):
            for r in plan["rooms"]:
                if "outdoor" not in r and is_outdoor(r):
                    r["outdoor"] = True
        slug = _slug(plan["name"])
        have = store.versions(slug)
        version = have[-1] + 1 if have else 1
        before = plan if changes else None
    if req.get("rooms") and not req.get("open"):
        keep = {find(plan, "rooms", r)["id"] for r in req["rooms"]}
        plan = only(plan, keep)
        before = plan if changes else None
    if changes:
        plan = apply_changes(plan, changes)
    if changes or not req.get("open"):
        plan = check_plan({**plan, "version": version, "what": req.get("what") or (plan["what"] if not changes else ""),
                           "date": (today or datetime.date.today()).isoformat()})
    keep = {find(plan, "rooms", r)["id"] for r in req["show"]} if req.get("show") else None
    page, sheet, scale = page_html(plan, req.get("sheet"), req.get("scale"), lang, keep)
    stem = f"{slug}-v{version}"
    look = stem + ("-" + _slug("-".join(req["show"])) if req.get("show") else "") + ("" if sheet == "A4" else f"-{sheet.lower()}") + (f"-{int(req['scale'])}" if req.get("scale") else "")
    out = {"plan": slug, "version": version, "sheet": sheet, "scale": f"1:{scale}", "links": []}

    def link(label, target):
        out["links"].append(f"[{label}](<{target}>)" if re.search(r"[()\[\]<> ]", target) else f"[{label}]({target})")
    data = store.save(f"{stem}.plan.json", json.dumps(plan, ensure_ascii=False, indent=1) + "\n")
    drawing = store.save(f"{look}.html", page)
    link(f"{look}.html", drawing)
    html_path, pdf_path = store.local / f"{look}.html", store.local / f"{look}.pdf"
    ok, why = store.doc._html_to_pdf(html_path, pdf_path)
    if ok:
        link(f"{look}.pdf", store.file(pdf_path))
    else:
        out["pdf_error"] = why
    if req.get("model"):
        link(f"{look}.obj", store.save(f"{look}.obj", obj_file(plan, keep)))
        link(f"{look}.step", store.save(f"{look}.step", step_file(plan, keep)))
    link(f"{stem}.plan.json", data)
    now, was = measures(plan), {r["id"]: r for r in measures(before)} if before else {}
    out["rooms"] = {f"{r['name']} ({r['id']})" if r["id"] != r["name"] else r["name"]: f"{r['width']:.2f} x {r['depth']:.2f} m, {r['area']:.2f} m2" + (
        f" (was {was[r['id']]['area']:.2f})" if r["id"] in was and abs(was[r["id"]]["area"] - r["area"]) > 0.004 else "") for r in now}
    out["indoors_m2"] = round(sum(r["area"] for r in now if not r["outdoor"]), 2)
    out["items"] = {k: [i["id"] for i in plan[k]] for k in KINDS if k != "rooms" and plan[k]}
    if problems := checks(plan, build(plan)):
        out["check"] = problems
    return out


def only(plan, ids):
    """The same plan with some rooms: what is in or on them comes along."""
    if ids is None:
        return plan
    out = {**plan, "rooms": [r for r in plan["rooms"] if r["id"] in ids]}
    es = [e for r in out["rooms"] for e in edges(r["poly"])]
    for kind in SEGMENTS:
        out[kind] = [i for i in plan[kind] if any(
            all(_off(a, b, p) < ON_WALL for p in seg(i)) for a, b in es) or any(
            inside(r["poly"], (i["x1"] + i["x2"]) / 2, (i["y1"] + i["y2"]) / 2) for r in out["rooms"])]
    out["furniture"] = [f for f in plan["furniture"] if any(inside(r["poly"], f["x"], f["y"]) for r in out["rooms"])]
    return out


if __name__ == "__main__":
    try:
        request = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
        if not isinstance(request, dict) or not request:
            raise PlanError("usage: plan.py '<json>' -- see SKILL.md")
        result = run(request)
    except (PlanError, json.JSONDecodeError) as err:
        print(json.dumps({"error": str(err)}, ensure_ascii=False))
        sys.exit(1)
    print("\n".join(result.pop("links", [])))
    print(json.dumps(result, ensure_ascii=False, indent=1))

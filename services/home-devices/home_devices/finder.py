"""Finding a phone in the house: where it is on the plan, and a meter to walk to it.

Someone asks Alfred where a phone is. The portal decides whether they may (the
phone's owner, or an admin), signs a five-minute *search* and pushes it to
that phone, which then does two things until it ends:

* listens every ten seconds (Bluetooth and Wi-Fi, as the room listen does) and
  posts it here -- the target's own placement: a room, and a point in it;
* broadcasts an iBeacon whose minor is this search's, so the finder's phone,
  which listens too as its person walks, hears it and shows how strong it is.

Positions, without devices that can be heard: the WiZ bulbs on the plan stop
advertising once set up and the Zigbee ones are not Bluetooth at all, so the
placed devices are mostly silent to a phone. What a phone does hear -- a hundred
or so TVs, speakers, neighbours' access points -- is given a position *learned
from the calibration walks*: each transmitter sits where it was heard loudest,
the rooms' label points weighted by its strength in each. A listen is then the
strength-weighted middle of the anchors it heard, kept inside the room it was
placed in.

Triangulation, the finder's half: each finder listen is a known point (the
finder's own position) and a strength of the target's beacon there. Strength
falls with distance (log-distance path loss); a grid over the plan finds the
point whose distances to the finder's points best explain the strengths. It
needs a few listens taken a little apart -- a person walking gives them -- and
the target's own room keeps it from wandering through walls. Indoors this is
a couple of metres at best; the meter is what finds the phone under a cushion.

The search is a signed token (`token()`), so this service keeps nothing about
who may look at whom: the portal decided, and the token says so.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import math
import time

from .floorplan import contains

SEARCH_S = 300
BEACON_UUID = "6f2c1b9e-4d3a-4e8f-9b17-2a5c0d8e7f31"   # this stack's, the same in every house
BEACON_MAJOR = 4701
TX_1M = -59            # the beacon's strength at one metre, as the app advertises it
PATH_N = 2.3           # indoors, through furniture
GRID_M = 0.25
MIN_SAMPLES = 3
MIN_SPREAD_M = 1.5
MAX_SAMPLES = 60


# --- the search token --------------------------------------------------------

def _sig(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), f"find:{payload}".encode(), hashlib.sha256).hexdigest()[:32]


def token(secret: str, target: str, finder: str, until: int, minor: int) -> str:
    payload = f"{target}|{finder}|{int(until)}|{int(minor)}"
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=") + "." + _sig(secret, payload)


def read_token(secret: str, tok: str, now: float | None = None) -> dict:
    """The search a token describes, or ValueError: forged, malformed or over."""
    try:
        body, sig = tok.split(".", 1)
        payload = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
        target, finder, until, minor = payload.split("|")
        until, minor = int(until), int(minor)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("not a search") from exc
    if not secret or not hmac.compare_digest(sig, _sig(secret, payload)):
        raise ValueError("not a search")
    if (time.time() if now is None else now) > until:
        raise ValueError("this search is over")
    return {"target": target, "finder": finder, "until": until, "minor": minor}


# --- where the house's transmitters are ---------------------------------------

def _room_points(plans: list[dict]) -> dict[str, tuple[str, float, float]]:
    """Room name -> (plan id, label x, label y), for a room on exactly one plan."""
    seen: dict[str, list] = {}
    for p in plans:
        for r in p.get("rooms", []):
            seen.setdefault(r["name"], []).append((p["id"], r["x"], r["y"]))
    return {k: v[0] for k, v in seen.items() if len(v) == 1}


def anchors(fingerprints: list[dict], plans: list[dict]) -> dict[str, tuple[str, float, float]]:
    """Transmitter key -> (plan id, x, y): where it is loudest, learned from
    the calibration walks. A transmitter heard in rooms of two plans keeps the
    plan where it is loudest."""
    rooms = _room_points(plans)
    acc: dict[str, dict[str, list[float]]] = {}
    for fp in fingerprints:
        at = rooms.get(fp.get("room"))
        if not at:
            continue
        for key, rssi in (fp.get("sig") or {}).items():
            w = 10 ** ((rssi + 100) / 10)            # power, so the loudest rooms dominate
            a = acc.setdefault(key, {}).setdefault(at[0], [0.0, 0.0, 0.0])
            a[0] += w * at[1]
            a[1] += w * at[2]
            a[2] += w
    out = {}
    for key, per_plan in acc.items():
        plan_id, (sx, sy, sw) = max(per_plan.items(), key=lambda kv: kv[1][2])
        if sw > 0:
            out[key] = (plan_id, sx / sw, sy / sw)
    return out


def _room_poly(plan: dict, room: str):
    for r in (plan.get("sketch") or {}).get("rooms", []):
        if r.get("name") == room:
            return r["poly"]
    return None


def place(sig: dict[str, float], room: str | None, plans: list[dict], known: dict) -> dict | None:
    """A listen as a point on the plan: inside `room` (where the room listen
    put it), pulled toward the anchors it heard loudest."""
    if not room:
        return None
    rooms = _room_points(plans)
    at = rooms.get(room)
    if not at:
        return None
    plan_id, cx, cy = at
    plan = next(p for p in plans if p["id"] == plan_id)
    sx = sy = sw = 0.0
    for key, rssi in sig.items():
        a = known.get(key)
        if a and a[0] == plan_id:
            w = 10 ** ((rssi + 100) / 20)
            sx, sy, sw = sx + w * a[1], sy + w * a[2], sw + w
    x, y = cx, cy
    if sw:
        ax, ay = sx / sw, sy / sw
        poly = _room_poly(plan, room)
        # Halfway from the room's middle toward the anchors, and never out of
        # the room: the room is what the calibration is sure of.
        for t in (0.6, 0.4, 0.2):
            px, py = cx + t * (ax - cx), cy + t * (ay - cy)
            if poly is None or contains(poly, px, py):
                x, y = px, py
                break
    return {"plan": plan_id, "x": round(x, 2), "y": round(y, 2)}


# --- triangulation: the finder's listens -------------------------------------------

def metres_for(rssi: float) -> float:
    return 10 ** ((TX_1M - rssi) / (10 * PATH_N))


def triangulate(samples: list[dict], plan: dict, room: str | None = None,
                prior: dict | None = None) -> dict | None:
    """Where the beacon is, from (x, y, rssi) samples taken on one plan.
    None until there are enough samples, far enough apart to say anything."""
    pts = [s for s in samples if s.get("plan") == plan["id"]]
    if len(pts) < MIN_SAMPLES:
        return None
    spread = max(math.hypot(a["x"] - b["x"], a["y"] - b["y"]) for a in pts for b in pts)
    if spread < MIN_SPREAD_M:
        return None
    x0, y0, x1, y1 = plan.get("bounds") or (0, 0, 10, 10)
    poly = _room_poly(plan, room) if room else None
    want = [(s["x"], s["y"], metres_for(s["rssi"])) for s in pts]
    best = None
    nx, ny = int((x1 - x0) / GRID_M) + 1, int((y1 - y0) / GRID_M) + 1
    for i in range(nx):
        x = x0 + i * GRID_M
        for j in range(ny):
            y = y0 + j * GRID_M
            # Relative error: a metre off at one metre is worse than at eight.
            cost = sum(((math.hypot(x - sx, y - sy) - d) / (d + 1)) ** 2 for sx, sy, d in want)
            if poly is not None and not contains(poly, x, y):
                cost += 0.5                       # the target's own room, as a strong hint
            if prior:
                cost += 0.02 * math.hypot(x - prior["x"], y - prior["y"])
            if best is None or cost < best[0]:
                best = (cost, x, y)
    _cost, x, y = best
    return {"plan": plan["id"], "x": round(x, 2), "y": round(y, 2), "samples": len(pts)}


# --- the searches running now -----------------------------------------------------

class Searches:
    """In memory: a search lasts five minutes, and a restart that forgets one
    costs a new question to Alfred."""

    def __init__(self):
        self.runs: dict[str, dict] = {}
        # The phone follows only the newest search for it (PhoneFinder stops
        # the one before), so what it says -- where it is, which beacon it
        # sends -- belongs to every search for that phone still open. Two
        # searches at once left a map listening for a beacon nobody sent.
        self.phones: dict[str, dict] = {}     # target login -> {fix, minor, until}

    def get(self, tok: str, search: dict) -> dict:
        now = time.time()
        for k in [k for k, v in self.runs.items() if v["until"] < now]:
            del self.runs[k]
        phone = self.phones.get(search["target"])
        if not phone or phone["until"] < search["until"]:
            self.phones[search["target"]] = {"fix": (phone or {}).get("fix"), "minor": search["minor"],
                                             "until": search["until"]}
        return self.runs.setdefault(tok, {**search, "target_fix": None, "finder_fix": None,
                                          "samples": [], "beacon": None})

    def phone_fix(self, target: str, fix: dict):
        self.phones.setdefault(target, {"minor": None, "until": 0})["fix"] = fix
        for run in self.runs.values():
            if run["target"] == target:
                run["target_fix"] = fix

    def minor_of(self, run: dict) -> int:
        """The beacon the phone is sending now: the newest search's."""
        return (self.phones.get(run["target"]) or {}).get("minor") or run["minor"]

    def phone_sig(self, target: str, sig: dict):
        self.phones.setdefault(target, {"minor": None, "until": 0})["sig"] = (sig, time.time())

    def sig_of(self, target: str, max_age: float = 30) -> dict | None:
        """The lost phone's latest listen, while it still says where it is."""
        got = (self.phones.get(target) or {}).get("sig")
        return got[0] if got and time.time() - got[1] <= max_age else None

    @staticmethod
    def add_trail(run: dict, heading: float, rssi: float | None, like: float | None):
        trail = run.setdefault("trail", [])
        trail.append({"at": time.time(), "heading": float(heading), "rssi": rssi, "like": like})
        del trail[:-TRAIL_MAX]

    @staticmethod
    def add_sample(run: dict, fix: dict, rssi: float):
        run["samples"].append({**{k: fix[k] for k in ("plan", "x", "y")}, "rssi": float(rssi), "at": time.time()})
        del run["samples"][:-MAX_SAMPLES]


# --- direction: which way to walk ---------------------------------------------
#
# The plan says where; outside the house there is no plan, and inside it a
# couple of metres is the best it does. Direction needs neither. Two readings
# say "warmer" as the finder walks:
#
# * the lost phone's beacon, louder as you near it -- when it is in range;
# * *likeness*: how alike what the finder hears is to what the lost phone
#   heard. Two phones side by side hear the same earbuds, cars, TVs and access
#   points at about the same strength; far apart they hear different ones. In
#   a crowded place there is more to compare, not less, and it works before
#   the beacon is in range at all (household idea, 2026-12-06).
#
# Neither says which way on its own. The finder's compass does: each reading
# carries the heading the person walked, a dead-reckoned path is built from
# those (a step of one unit per reading -- only the shape matters), and a
# plane fitted to "reading against where on the path" points uphill. Walking a
# straight line only says forward or back; a turn or two pins the side.

LIKE_DB = 12.0          # a strength difference this big halves the agreement
TRAIL_S = 45            # readings older than this say nothing about here
TRAIL_MAX = 40
DIR_MIN = 5             # readings needed for an arrow


def likeness(mine: dict[str, float], theirs: dict[str, float], ignore: str = "") -> dict | None:
    """How alike two listens are: 0 (nothing in common) to 1 (side by side).

    Every transmitter either heard counts; one heard by only one of the two
    pulls the score down by how loud it was there -- a loud thing the other
    phone cannot hear at all is strong evidence they are apart."""
    keys = [k for k in set(mine) | set(theirs) if not (ignore and k.startswith(ignore))]
    if not keys:
        return None
    agree = weight = 0.0
    shared = 0
    for k in keys:
        a, b = mine.get(k), theirs.get(k)
        loud = max(a if a is not None else -100, b if b is not None else -100)
        w = max(0.05, (loud + 100) / 40)            # a loud transmitter tells more
        if a is not None and b is not None:
            shared += 1
            agree += w * 0.5 ** (abs(a - b) / LIKE_DB)
        weight += w
    return {"score": round(agree / weight, 3), "shared": shared, "keys": len(keys)}


def _solve3(m, v):
    """3x3 linear system by Cramer's rule; None when it is singular."""
    def det(a):
        return (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
                - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
    d = det(m)
    if abs(d) < 1e-9:
        return None
    out = []
    for i in range(3):
        mi = [row[:] for row in m]
        for r in range(3):
            mi[r][i] = v[r]
        out.append(det(mi) / d)
    return out


def _collinear(rows) -> bool:
    """All points on (nearly) one line through the path: headings within ~20 degrees."""
    if len(rows) < 2:
        return True
    x0, y0 = rows[0][0], rows[0][1]
    x1, y1 = rows[-1][0], rows[-1][1]
    L = math.hypot(x1 - x0, y1 - y0)
    if L < 1e-6:
        return True
    off = max(abs((r[0] - x0) * (y1 - y0) - (r[1] - y0) * (x1 - x0)) / L for r in rows)
    return off < 0.35 * max(1.0, L / 3)


def _line_slope(rows):
    """Slope of the reading along the path's overall direction, its unit vector and fit."""
    x0, y0, x1, y1 = rows[0][0], rows[0][1], rows[-1][0], rows[-1][1]
    L = math.hypot(x1 - x0, y1 - y0)
    if L < 1e-6:
        return None
    ux, uy = (x1 - x0) / L, (y1 - y0) / L
    s = [(r[0] - x0) * ux + (r[1] - y0) * uy for r in rows]
    z = [r[2] for r in rows]
    n = len(rows); ms, mz = sum(s) / n, sum(z) / n
    vs = sum((a - ms) ** 2 for a in s)
    if vs < 1e-9:
        return None
    slope = sum((a - ms) * (b - mz) for a, b in zip(s, z)) / vs
    tot = sum((b - mz) ** 2 for b in z)
    res = sum((b - (mz + slope * (a - ms))) ** 2 for a, b in zip(s, z))
    return slope, (ux, uy), (0.0 if tot <= 1e-9 else max(0.0, 1 - res / tot))


def walk_direction(trail: list[dict], now: float | None = None) -> dict | None:
    """Compass bearing (degrees, 0 = north) toward the lost phone, from the
    finder's recent readings [{at, heading, rssi?, like?}], or None.

    The beacon is used when enough readings heard it -- it is the direct
    measure -- and likeness otherwise. `confidence` is how much of the change
    along the path the fitted slope explains, 0 to 1."""
    now = time.time() if now is None else now
    pts = [t for t in trail if now - t["at"] <= TRAIL_S and t.get("heading") is not None]
    for field, scale, source in (("rssi", 1.0, "beacon"), ("like", 40.0, "likeness")):
        use = [t for t in pts if t.get(field) is not None]
        if len(use) < DIR_MIN:
            continue
        # The path: one unit along each reading's heading.
        x = y = 0.0
        rows = []
        for t in use:
            h = math.radians(t["heading"])
            x, y = x + math.sin(h), y + math.cos(h)      # east, north
            rows.append((x, y, t[field] * scale))
        n = len(rows)
        sx = sum(r[0] for r in rows); sy = sum(r[1] for r in rows); sz = sum(r[2] for r in rows)
        sxx = sum(r[0] ** 2 for r in rows); syy = sum(r[1] ** 2 for r in rows)
        sxy = sum(r[0] * r[1] for r in rows)
        sxz = sum(r[0] * r[2] for r in rows); syz = sum(r[1] * r[2] for r in rows)
        sol = _solve3([[sxx, sxy, sx], [sxy, syy, sy], [sx, sy, n]], [sxz, syz, sz])
        if sol is None or _collinear(rows):
            # One straight line: the slope along it is all there is -- ahead
            # or behind, never which side.
            ln = _line_slope(rows)
            if ln is None:
                continue
            slope, (ux, uy), fit = ln
            if abs(slope) < 0.3:
                continue
            bearing = (math.degrees(math.atan2(ux, uy)) + (0 if slope > 0 else 180) + 360) % 360
            return {"bearing": round(bearing), "confidence": round(fit * 0.5, 2), "source": source,
                    "readings": n, "slope": round(abs(slope), 2), "line": True}
        gx, gy, c = sol
        mean = sz / n
        total = sum((r[2] - mean) ** 2 for r in rows)
        resid = sum((r[2] - (gx * r[0] + gy * r[1] + c)) ** 2 for r in rows)
        fit = 0.0 if total <= 1e-9 else max(0.0, 1 - resid / total)
        if math.hypot(gx, gy) < 0.3:                      # flat: no way is warmer
            continue
        bearing = (math.degrees(math.atan2(gx, gy)) + 360) % 360
        return {"bearing": round(bearing), "confidence": round(fit, 2), "source": source,
                "readings": n, "slope": round(math.hypot(gx, gy), 2)}
    return None

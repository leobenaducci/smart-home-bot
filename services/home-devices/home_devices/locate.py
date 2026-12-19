"""Which room a phone is in, from what its radio hears, and where a tag was last heard.

No satellites yet, so the phone does the listening: when someone sends Alfred a
request, the app scans Bluetooth (and the Wi-Fi networks it can see) for a
couple of seconds and the page passes the result here. A room is recognised by
*fingerprint*, not by distances to devices: someone stands in a room, says
which one, and what the phone hears there is kept. A later scan is matched to
the nearest fingerprints. That works with whatever happens to transmit -- a TV,
a bulb, the neighbours' Wi-Fi -- without knowing where any of it is, and it is
far more forgiving of walls than turning signal strength into metres.

Tags are the household's fixed-identity Bluetooth tags (a cat's collar): each
time any phone's scan hears one, it is recorded with the room that phone was
placed in, so "where is the cat" has an answer as good as the last scan near it.

Everything is read-only towards the devices: nothing here switches anything.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from pathlib import Path

MISSING = -100.0          # a transmitter one side heard and the other did not
FLOOR = -95               # weaker than this is noise, not evidence
MAX_SAMPLES_PER_ROOM = 80  # a walk is about ten; this keeps the last several walks
K = 3                     # nearest fingerprints that vote
TAG_KINDS = ("pet", "person", "thing")
# A phone placed longer ago than this is not shown: its owner may have left
# (the app only listens at home), and an old dot says something false.
PEOPLE_MAX_AGE_S = 2 * 3600

_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _mac(v) -> str:
    v = str(v or "").strip().lower()
    return v if _MAC.match(v) else ""


def ibeacon_key(ib: dict) -> str:
    u = str((ib or {}).get("uuid") or "").strip().lower()
    if not _UUID.match(u):
        return ""
    try:
        return f"ibeacon:{u}:{int(ib.get('major', 0))}:{int(ib.get('minor', 0))}"
    except (TypeError, ValueError):
        return ""


def signature(scan: dict) -> dict[str, float]:
    """A scan as the app sends it -> {transmitter key: strongest RSSI}.

    ``{"ble": [{"addr", "rssi", "name"?, "ibeacon": {"uuid","major","minor"}?}],
       "wifi": [{"bssid", "rssi", "ssid"?}]}``. An iBeacon is keyed by its
    identity rather than its address (some rotate the address); everything else
    by address.
    """
    sig: dict[str, float] = {}

    def put(key, rssi):
        try:
            r = float(rssi)
        except (TypeError, ValueError):
            return
        if not key or r < FLOOR or r > 0:
            return
        sig[key] = max(sig.get(key, -999.0), r)

    for b in (scan or {}).get("ble") or []:
        if not isinstance(b, dict):
            continue
        key = ibeacon_key(b.get("ibeacon") or {}) if b.get("ibeacon") else ""
        if not key and _mac(b.get("addr")):
            key = f"ble:{_mac(b.get('addr'))}"
        put(key, b.get("rssi"))
    # Android lets an app scan Wi-Fi about four times in two minutes and
    # otherwise hands back the last results, from wherever the phone was then:
    # a room learned half a minute after the last one was recorded with the
    # last one's Wi-Fi. The app says how old each result is (`age_ms`); one
    # older than this listen is somewhere else's and is left out. A scan from
    # an app that does not say is taken as it is.
    try:
        fresh_ms = float((scan or {}).get("ms") or 4000) + 2000
    except (TypeError, ValueError):
        fresh_ms = 6000.0
    for w in (scan or {}).get("wifi") or []:
        if not isinstance(w, dict) or not _mac(w.get("bssid")):
            continue
        try:
            if w.get("age_ms") is not None and float(w["age_ms"]) > fresh_ms:
                continue
        except (TypeError, ValueError):
            continue
        put(f"wifi:{_mac(w.get('bssid'))}", w.get("rssi"))
    return sig


GPS_MAX_AGE_MS = 15_000    # an older fix is from wherever the phone was before
GPS_SHARP_M = 12.0         # a fix this good almost only happens under open sky
GPS_USABLE_M = 25.0        # worse than this, the position itself says nothing
GPS_MIN_SPREAD_M = 3.0


def gps_of(scan: dict) -> list | None:
    """The scan's location fix as [lat, lon, accuracy m], or None when it has
    none, it is stale, or it is not a fix at all."""
    g = (scan or {}).get("gps")
    if not isinstance(g, dict):
        return None
    try:
        lat, lon, acc = float(g["lat"]), float(g["lon"]), float(g["acc"])
        if g.get("age_ms") is not None and float(g["age_ms"]) > GPS_MAX_AGE_MS:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 0 < acc < 10_000):
        return None
    return [lat, lon, acc]


def _metres(a: list, b: list) -> float:
    """Distance between two fixes; flat-earth is exact enough across a house."""
    dy = (a[0] - b[0]) * 111_320.0
    dx = (a[1] - b[1]) * 111_320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


def distance(a: dict[str, float], b: dict[str, float], known: set[str]) -> float:
    """RMS difference over the transmitters either side heard that the fingerprints
    know at all. A key no fingerprint has ever heard (a passing phone, a
    rotating address) says nothing about the room and is left out."""
    keys = (set(a) | set(b)) & known
    # A side that heard no Wi-Fi at all (a stale scan dropped, Wi-Fi off) or no
    # Bluetooth (Bluetooth off) says nothing about that radio: compared on what
    # both sides listened with, not penalised for every network the other heard.
    for radio in ("wifi:", "ble:"):
        if not any(k.startswith(radio) for k in a) or not any(k.startswith(radio) for k in b):
            keys = {k for k in keys if not k.startswith(radio)}
    if not keys:
        return math.inf
    return math.sqrt(sum((a.get(k, MISSING) - b.get(k, MISSING)) ** 2 for k in keys) / len(keys))


def _radios(sig: dict) -> set[str]:
    return {k.split(":", 1)[0] + ":" for k in sig}


def knn_rank(sig: dict, fps: list[dict]) -> tuple[list[tuple[str, float]], str]:
    """Nearest fingerprints vote: (rooms with their share, confidence)."""
    known = {k for f in fps for k in f["sig"]}
    near = sorted(((distance(sig, f["sig"], known), f["room"]) for f in fps), key=lambda x: x[0])
    near = [(d, r) for d, r in near if math.isfinite(d)][:K]
    votes: dict[str, float] = {}
    for d, r in near:
        votes[r] = votes.get(r, 0.0) + 1.0 / (1.0 + d)
    ranked = sorted(votes.items(), key=lambda x: -x[1])
    if not ranked:
        return [], "none"
    total = sum(v for _, v in ranked)
    share, best_d = ranked[0][1] / total, near[0][0]
    # Sure: the nearest fingerprints agree and are close. A scan far from
    # every fingerprint is a room nobody calibrated, whatever the vote says.
    if best_d > 22:
        conf = "low"
    elif share >= 0.8 and best_d <= 12:
        conf = "high"
    elif share >= 0.6:
        conf = "medium"
    else:
        conf = "low"
    return [(r, v / total) for r, v in ranked], conf


# The table: per room, per transmitter, how often it is heard there and how
# loud, with how much that varies. Built from every sample of every walk, so a
# room is described by its spread rather than by one spot in it -- one listen
# in a room differed from another in the same room by more than from the room
# next door, which is what a single snapshot per room cannot survive.
TABLE_MIN_SPREAD = 4.0     # dB: a transmitter heard steadily still wobbles this much
TABLE_UNSEEN_MEAN = -95.0  # a transmitter a room never heard: if heard, it is faint
TABLE_UNSEEN_SPREAD = 8.0
TABLE_WORST = -10.0        # one transmitter cannot outvote all the others


def build_table(fps: list[dict]) -> dict:
    keys_seen: dict[str, int] = {}
    for f in fps:
        for k in f["sig"]:
            keys_seen[k] = keys_seen.get(k, 0) + 1
    # Heard in one sample only: a passing phone or a rotating address.
    useful = {k for k, n in keys_seen.items() if n >= 2}
    rooms: dict[str, dict] = {}
    for f in fps:
        r = rooms.setdefault(f["room"], {"n": 0, "radio_n": {}, "vals": {}, "fixes": []})
        r["n"] += 1
        if f.get("gps"):
            r["fixes"].append(f["gps"])
        for radio in _radios(f["sig"]):
            r["radio_n"][radio] = r["radio_n"].get(radio, 0) + 1
        for k, v in f["sig"].items():
            if k in useful:
                r["vals"].setdefault(k, []).append(v)
    for r in rooms.values():
        stats = {}
        for k, vals in r["vals"].items():
            mu = sum(vals) / len(vals)
            var = sum((v - mu) ** 2 for v in vals) / len(vals)
            stats[k] = (len(vals), mu, math.sqrt(var + TABLE_MIN_SPREAD ** 2))
        r["stats"] = stats
        del r["vals"]
        # Where the room is, from its good fixes, and how often a fix there is
        # sharp -- which is mostly whether it is under open sky.
        fixes = r.pop("fixes")
        good = [g for g in fixes if g[2] <= GPS_USABLE_M]
        r["gps_n"] = len(fixes)
        r["gps_sharp"] = sum(1 for g in fixes if g[2] <= GPS_SHARP_M)
        if good:
            w = [1.0 / (g[2] ** 2) for g in good]
            centre = [sum(g[0] * x for g, x in zip(good, w)) / sum(w),
                      sum(g[1] * x for g, x in zip(good, w)) / sum(w)]
            spread = math.sqrt(sum(_metres(g, centre) ** 2 for g in good) / len(good))
            r["gps_centre"], r["gps_spread"] = centre, max(spread, GPS_MIN_SPREAD_M)
        else:
            r["gps_centre"], r["gps_spread"] = None, None
    return {"useful": useful, "rooms": rooms}


def _logpdf(x: float, mu: float, sd: float) -> float:
    return -0.5 * ((x - mu) / sd) ** 2 - math.log(sd * math.sqrt(2 * math.pi))


GPS_WEIGHT_SKY = 2          # the fix-quality term counts as this many transmitters
GPS_WEIGHT_POSITION = 3     # and the position, when both sides have a usable one


def table_rank(sig: dict, table: dict, gps: list | None = None) -> tuple[list[tuple[str, float]], str]:
    """Each room's table scores the scan: (rooms with their share, confidence)."""
    used = _radios(sig)
    scores: dict[str, float] = {}
    for room, r in table["rooms"].items():
        total, n_keys = 0.0, 0
        for k in table["useful"]:
            radio = k.split(":", 1)[0] + ":"
            n_radio = r["radio_n"].get(radio, 0)
            if radio not in used or not n_radio:
                continue    # a radio one side did not listen with says nothing
            count, mu, sd = r["stats"].get(k, (0, TABLE_UNSEEN_MEAN, TABLE_UNSEEN_SPREAD))
            p = (count + 0.5) / (n_radio + 1.0)
            if k in sig:
                ll = math.log(p) + max(TABLE_WORST, _logpdf(sig[k], mu, sd) - _logpdf(mu, mu, sd))
            else:
                ll = math.log(1.0 - p) if p < 1 else math.log(0.5 / (n_radio + 1.0))
            total += ll
            n_keys += 1
        if gps and r.get("gps_n"):
            # Sharp or not: under open sky or under a roof.
            p = (r["gps_sharp"] + 0.5) / (r["gps_n"] + 1.0)
            total += GPS_WEIGHT_SKY * math.log(p if gps[2] <= GPS_SHARP_M else 1.0 - p)
            n_keys += GPS_WEIGHT_SKY
            # Where: the room's spread and the fix's own error together.
            if gps[2] <= GPS_USABLE_M and r.get("gps_centre"):
                sd = math.sqrt(r["gps_spread"] ** 2 + gps[2] ** 2)
                d = _metres(gps, r["gps_centre"])
                total += GPS_WEIGHT_POSITION * max(TABLE_WORST, -0.5 * (d / sd) ** 2)
                n_keys += GPS_WEIGHT_POSITION
        if n_keys:
            scores[room] = total / n_keys      # per transmitter, so rooms compare fairly
    if not scores:
        return [], "none"
    best = max(scores.values())
    weights = {r: math.exp(4.0 * (v - best)) for r, v in scores.items()}
    total = sum(weights.values())
    ranked = sorted(((r, w / total) for r, w in weights.items()), key=lambda x: -x[1])
    share = ranked[0][1]
    if best < -3.0:
        conf = "low"            # nothing here looks much like any room learned
    elif share >= 0.75:
        conf = "high"
    elif share >= 0.5:
        conf = "medium"
    else:
        conf = "low"
    return ranked, conf


# A scan that hears none of the transmitters the house has ever heard: the
# phone is most likely not in the house. A weak match is still "low" and still
# an answer -- the person asked for one (2026-12-19); this is only "nowhere". It reaches a person as "low" with `match:
# "none"`, and it is never recorded as where somebody is nor offered as the room
# of a lost phone -- "probably in the Living" for a phone at school sends the
# family searching the house.
FAR = "far"
# A low placement does not replace a high or medium one younger than this: a
# locked phone's thin listen a minute after a good one is noise, not a move.
KEEP_BETTER_S = 10 * 60
MIN_KNOWN_KEYS = 1


class Locator:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._quality = None     # (fingerprint count, last change) -> the evaluation
        self.doc = {"fingerprints": [], "tags": [], "sightings": {}, "people": {}}
        if self.path.exists():
            try:
                self.doc.update(json.loads(self.path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        self.doc.setdefault("people", {})

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    # --- calibration --------------------------------------------------------
    def add_fingerprint(self, room: str, scan: dict, by: str = "", walk: str = "") -> dict:
        room = str(room or "").strip()[:80]
        if not room:
            raise ValueError("name the room")
        sig = signature(scan)
        gps = gps_of(scan)
        if len(sig) < 2 and not (gps and gps[2] <= GPS_USABLE_M):
            raise ValueError("the phone heard almost nothing here; try again, or with Bluetooth on")
        with self._lock:
            fps = self.doc["fingerprints"]
            fp = {"room": room, "sig": sig, "at": time.time(), "by": by}
            if gps:
                fp["gps"] = [round(gps[0], 7), round(gps[1], 7), round(gps[2], 1)]
            walk = re.sub(r"[^A-Za-z0-9_-]", "", str(walk or ""))[:40]
            if walk:
                fp["walk"] = walk     # one walk around the room; evaluated together
            fps.append(fp)
            mine = [f for f in fps if f["room"] == room]
            if len(mine) > MAX_SAMPLES_PER_ROOM:       # the oldest of that room goes
                fps.remove(mine[0])
            self._save()
        return {"room": room, "heard": len(sig), "samples": self.rooms().get(room, 0)}

    def _known_keys(self) -> set:
        return {k for f in self.doc["fingerprints"] for k in f["sig"]}

    def rooms(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.doc["fingerprints"]:
            out[f["room"]] = out.get(f["room"], 0) + 1
        return out

    def forget_room(self, room: str) -> int:
        with self._lock:
            before = len(self.doc["fingerprints"])
            self.doc["fingerprints"] = [f for f in self.doc["fingerprints"] if f["room"] != room]
            self._save()
            return before - len(self.doc["fingerprints"])

    # --- locating -----------------------------------------------------------
    def locate(self, scan: dict, by: str = "", record: bool = True) -> dict:
        sig = signature(scan)
        fps = self.doc["fingerprints"]
        out: dict = {"room": None, "confidence": "none", "candidates": [], "heard": len(sig), "tags": []}
        if fps and (sig or gps_of(scan)):
            method = self.quality()["method"]
            ranked, conf = (table_rank(sig, build_table(fps), gps_of(scan)) if method == "table"
                            else knn_rank(sig, fps))
            # Not one transmitter the house has ever heard: somewhere else.
            if len(sig.keys() & self._known_keys()) < MIN_KNOWN_KEYS and not gps_of(scan):
                conf = FAR
            if ranked:
                out.update(room=ranked[0][0], confidence="low" if conf == FAR else conf, method=method,
                           match="none" if conf == FAR else "room",
                           candidates=[{"room": r, "share": round(v, 2)} for r, v in ranked])
        # Where this person's phone was last placed: what the plan shows an
        # admin, and what "where is her phone" falls back to. Any placement,
        # low confidence included -- it carries its confidence, and keeping only
        # high/medium left a days-old room standing in for this morning's
        # answers (2026-12-19). Only a real scan, not a calibration's check.
        placed = record and by and out["room"] and out.get("match") == "room"
        if placed and out["confidence"] == "low":
            prev = self.doc["people"].get(by) or {}
            if prev.get("confidence") in ("high", "medium") and time.time() - prev.get("at", 0) < KEEP_BETTER_S:
                placed = False
        if placed:
            self.doc["people"][by] = {"room": out["room"], "confidence": out["confidence"],
                                      "at": time.time()}
        # Tags heard in this scan, with the room this phone is in (when known).
        heard = []
        for t in self.doc["tags"]:
            if t["key"] in sig:
                seen = {"room": out["room"] if out["confidence"] in ("high", "medium") else None,
                        "rssi": sig[t["key"]], "at": time.time(), "by": by}
                heard.append({"id": t["id"], "name": t["name"], **seen})
                if record:
                    self.doc["sightings"][t["id"]] = seen
        if (heard or placed) and record:
            with self._lock:
                self._save()
        out["tags"] = heard
        return out

    def people(self, max_age_s: float = PEOPLE_MAX_AGE_S) -> dict[str, dict]:
        """Login -> the room their phone was last placed in, when recent."""
        now = time.time()
        return {k: v for k, v in self.doc["people"].items() if now - v.get("at", 0) <= max_age_s}

    # --- how well the rooms are told apart -----------------------------------
    def quality(self) -> dict:
        """Leave one walk out at a time, place its samples with what is left,
        and count how often each method gets the room right.

        A walk is evaluated as a whole because its samples are taken seconds
        apart and resemble each other: leaving out one sample of a walk would
        grade the model on what it had just been shown. A sample from before
        walks existed is its own walk. A room with a single walk cannot be
        graded -- leaving it out leaves nothing of that room -- and says so.

        Cached until the fingerprints change; `method` is what locate() uses.
        """
        fps = self.doc["fingerprints"]
        stamp = (len(fps), max((f["at"] for f in fps), default=0))
        if self._quality and self._quality[0] == stamp:
            return self._quality[1]
        groups: dict[str, list[dict]] = {}
        for i, f in enumerate(fps):
            groups.setdefault(f.get("walk") or f"single-{i}", []).append(f)
        walks_of: dict[str, set] = {}
        for g, members in groups.items():
            walks_of.setdefault(members[0]["room"], set()).add(g)
        per_room: dict[str, dict] = {r: {"walks": len(w), "samples": 0, "right": {"knn": 0, "table": 0},
                                         "tested": 0, "confused_with": {}} for r, w in walks_of.items()}
        for f in fps:
            per_room[f["room"]]["samples"] += 1
        right = {"knn": 0, "table": 0}
        tested = 0
        for g, members in groups.items():
            room = members[0]["room"]
            if len(walks_of[room]) < 2:
                continue
            rest = [f for f in fps if f not in members]
            table = build_table(rest)
            for f in members:
                tested += 1
                per_room[room]["tested"] += 1
                for method, ranked in (("knn", knn_rank(f["sig"], rest)[0]),
                                       ("table", table_rank(f["sig"], table, f.get("gps"))[0])):
                    guess = ranked[0][0] if ranked else None
                    if guess == room:
                        right[method] += 1
                        per_room[room]["right"][method] += 1
                    elif method == "table" and guess:
                        c = per_room[room]["confused_with"]
                        c[guess] = c.get(guess, 0) + 1
        method = "table" if tested and right["table"] >= right["knn"] else "knn"
        rooms_out = {}
        for r, q in per_room.items():
            rooms_out[r] = {"walks": q["walks"], "samples": q["samples"],
                            "accuracy": round(q["right"][method] / q["tested"], 2) if q["tested"] else None,
                            "confused_with": sorted(q["confused_with"], key=lambda x: -q["confused_with"][x])[:2]}
        result = {"method": method, "tested": tested,
                  "accuracy": {m: round(v / tested, 2) for m, v in right.items()} if tested else None,
                  "rooms": rooms_out}
        self._quality = (stamp, result)
        return result

    # --- tags ---------------------------------------------------------------
    def add_tag(self, name: str, key: str, kind: str = "pet") -> dict:
        name = str(name or "").strip()[:60]
        key = str(key or "").strip().lower()
        if not name:
            raise ValueError("name the tag")
        if not (key.startswith("ble:") and _mac(key[4:])) and not (key.startswith("ibeacon:") and ibeacon_key(
                dict(zip(("uuid", "major", "minor"), key[8:].split(":"))) if key.count(":") >= 3 else {})):
            raise ValueError("a tag is a Bluetooth address (ble:aa:bb:..) or an iBeacon identity")
        if kind not in TAG_KINDS:
            raise ValueError(f"kind is one of {', '.join(TAG_KINDS)}")
        with self._lock:
            if any(t["key"] == key for t in self.doc["tags"]):
                raise ValueError("that tag is already registered")
            tag = {"id": uuid.uuid4().hex[:10], "name": name, "key": key, "kind": kind, "added": time.time()}
            self.doc["tags"].append(tag)
            self._save()
        return tag

    def remove_tag(self, tag_id: str) -> bool:
        with self._lock:
            before = len(self.doc["tags"])
            self.doc["tags"] = [t for t in self.doc["tags"] if t["id"] != tag_id]
            self.doc["sightings"].pop(tag_id, None)
            self._save()
            return len(self.doc["tags"]) < before

    def tags(self) -> list[dict]:
        return [{**t, "last": self.doc["sightings"].get(t["id"])} for t in self.doc["tags"]]

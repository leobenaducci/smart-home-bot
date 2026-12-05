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
MAX_SAMPLES_PER_ROOM = 40
K = 3                     # nearest fingerprints that vote
TAG_KINDS = ("pet", "person", "thing")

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


class Locator:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.doc = {"fingerprints": [], "tags": [], "sightings": {}}
        if self.path.exists():
            try:
                self.doc.update(json.loads(self.path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    # --- calibration --------------------------------------------------------
    def add_fingerprint(self, room: str, scan: dict, by: str = "") -> dict:
        room = str(room or "").strip()[:80]
        if not room:
            raise ValueError("name the room")
        sig = signature(scan)
        if len(sig) < 2:
            raise ValueError("the phone heard almost nothing here; try again, or with Bluetooth on")
        with self._lock:
            fps = self.doc["fingerprints"]
            fps.append({"room": room, "sig": sig, "at": time.time(), "by": by})
            mine = [f for f in fps if f["room"] == room]
            if len(mine) > MAX_SAMPLES_PER_ROOM:       # the oldest of that room goes
                fps.remove(mine[0])
            self._save()
        return {"room": room, "heard": len(sig), "samples": self.rooms().get(room, 0)}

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
        if fps and sig:
            known = {k for f in fps for k in f["sig"]}
            near = sorted(((distance(sig, f["sig"], known), f["room"]) for f in fps), key=lambda x: x[0])
            near = [(d, r) for d, r in near if math.isfinite(d)][:K]
            votes: dict[str, float] = {}
            for d, r in near:
                votes[r] = votes.get(r, 0.0) + 1.0 / (1.0 + d)
            ranked = sorted(votes.items(), key=lambda x: -x[1])
            if ranked:
                total = sum(v for _, v in ranked)
                share = ranked[0][1] / total
                best_d = near[0][0]
                # Sure: the nearest fingerprints agree and are close. A scan far
                # from every fingerprint is a room nobody calibrated, whatever
                # the vote says.
                if best_d > 22:
                    conf = "low"
                elif share >= 0.8 and best_d <= 12:
                    conf = "high"
                elif share >= 0.6:
                    conf = "medium"
                else:
                    conf = "low"
                out.update(room=ranked[0][0], confidence=conf,
                           candidates=[{"room": r, "share": round(v / total, 2)} for r, v in ranked])
        # Tags heard in this scan, with the room this phone is in (when known).
        heard = []
        for t in self.doc["tags"]:
            if t["key"] in sig:
                seen = {"room": out["room"] if out["confidence"] in ("high", "medium") else None,
                        "rssi": sig[t["key"]], "at": time.time(), "by": by}
                heard.append({"id": t["id"], "name": t["name"], **seen})
                if record:
                    self.doc["sightings"][t["id"]] = seen
        if heard and record:
            with self._lock:
                self._save()
        out["tags"] = heard
        return out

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

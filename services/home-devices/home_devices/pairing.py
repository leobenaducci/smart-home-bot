"""Which LAN bulb is which named light: matched by watching both switch.

A WiZ bulb that Home Assistant reaches through a cloud (SmartThings, here) is
two records: the named light HA knows ("Luz Tomi", in its room) and a bare
"WiZ bulb C1D2" the LAN scan finds. Nothing joins them -- the cloud gives HA
no MAC, and WiZ keeps names in its app, not on the bulb.

What does join them is behaviour. When anyone switches or dims a light, both
records change at the same moment. So this samples both sides every few
seconds and keeps, per (LAN bulb, named light) pair:

* ``together`` -- both changed to the same state within ``WINDOW_S``;
* ``apart`` -- both had settled (no change for ``SETTLE_S``) and disagree on
  on/off. One is noise (a cloud that lagged); two and they are not one bulb.

It never switches anything: the household's rule is that nothing turns on a
light that is off, and ordinary use is evidence enough within a day or two.

A pair is *proposed* when the LAN bulb has ``MIN_TOGETHER`` co-changes with
exactly one named light that it never disagreed with, and that light has no
better LAN bulb. When several remain (three ceiling lights always switched as
one), the room they share is proposed instead. Proposals are what a person
confirms -- the merge is ``label(same_as=...)`` or the Devices page.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

WINDOW_S = 30          # a cloud's report can lag the bulb's own by this much
SETTLE_S = 90          # both unchanged this long before a disagreement counts
MIN_TOGETHER = 3
MAX_APART = 1
SAVE_EVERY_S = 300


def _sig(state: dict | None):
    """What is compared: on/off and, when on, brightness in steps of 5%."""
    if not state or state.get("state") not in ("on", "off"):
        return None
    if state["state"] == "off":
        return ("off",)
    b = (state.get("attributes") or {}).get("brightness")
    return ("on", None if b is None else round(b * 100 / 255 / 5))


class Pairing:
    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self.pairs: dict[str, dict] = {}       # "lan|named" -> {together, apart}
        self.last: dict[str, tuple] = {}       # device id -> (sig, changed_at)
        self._apart_seen: dict[str, float] = {}
        self._saved = 0.0
        self._dirty = False
        if self.path and self.path.exists():
            try:
                self.pairs = json.loads(self.path.read_text()).get("pairs", {})
            except (OSError, ValueError):
                self.pairs = {}

    # --- watching ---------------------------------------------------------

    def observe(self, lan: dict[str, dict | None], named: dict[str, dict | None], now: float | None = None):
        """One sample: device id -> its state now, for each side."""
        now = time.time() if now is None else now
        changed: dict[str, tuple] = {}
        for dev_id, state in {**lan, **named}.items():
            sig = _sig(state)
            if sig is None:
                continue
            prev = self.last.get(dev_id)
            if prev is None:
                self.last[dev_id] = (sig, None)          # first sight: not a change
            elif prev[0] != sig:
                self.last[dev_id] = (sig, now)
                changed[dev_id] = sig
        for l_id in lan:
            for n_id in named:
                lt, nt = self.last.get(l_id), self.last.get(n_id)
                if not lt or not nt:
                    continue
                key = f"{l_id}|{n_id}"
                if (l_id in changed or n_id in changed) and lt[1] and nt[1] \
                        and abs(lt[1] - nt[1]) <= WINDOW_S and lt[0][0] == nt[0][0]:
                    # Count a co-change once: on the later of the two.
                    if max(lt[1], nt[1]) == now:
                        self._bump(key, "together")
                settled = all(t[1] is None or now - t[1] >= SETTLE_S for t in (lt, nt))
                if settled and lt[0][0] != nt[0][0]:
                    epoch = max(lt[1] or 0, nt[1] or 0)
                    if self._apart_seen.get(key) != epoch:
                        self._apart_seen[key] = epoch
                        self._bump(key, "apart")
        if self._dirty and now - self._saved >= SAVE_EVERY_S:
            self.save(now)

    def _bump(self, key: str, field: str):
        rec = self.pairs.setdefault(key, {"together": 0, "apart": 0})
        rec[field] += 1
        self._dirty = True

    def save(self, now: float | None = None):
        self._saved = time.time() if now is None else now
        self._dirty = False
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".pairing-")
        with os.fdopen(fd, "w") as fh:
            json.dump({"pairs": self.pairs}, fh)
        os.replace(tmp, self.path)

    def forget(self, dev_id: str):
        """A device merged or gone: its pairs mean nothing any more."""
        self.pairs = {k: v for k, v in self.pairs.items() if dev_id not in k.split("|")}
        self.last.pop(dev_id, None)
        self._dirty = True

    # --- what it concluded ------------------------------------------------

    def _viable(self, lan_ids, named_ids) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for key, rec in self.pairs.items():
            l_id, _, n_id = key.partition("|")
            if l_id in lan_ids and n_id in named_ids and rec["apart"] <= MAX_APART \
                    and rec["together"] >= MIN_TOGETHER:
                out.setdefault(l_id, {})[n_id] = rec["together"]
        return out

    def proposals(self, lan_ids, named_ids, room_of) -> dict[str, dict]:
        """LAN bulb id -> {"same_as": named id, ...} or {"room": ...}."""
        viable = self._viable(set(lan_ids), set(named_ids))
        best_for_named: dict[str, tuple[int, str]] = {}
        for l_id, cands in viable.items():
            for n_id, n in cands.items():
                if n > best_for_named.get(n_id, (0, ""))[0]:
                    best_for_named[n_id] = (n, l_id)
        out = {}
        for l_id, cands in viable.items():
            rec = {n: self.pairs[f"{l_id}|{n}"] for n in cands}
            if len(cands) == 1:
                (n_id, n), = cands.items()
                if best_for_named[n_id][1] == l_id:
                    out[l_id] = {"same_as": n_id, "together": n, "apart": rec[n_id]["apart"]}
                    continue
            rooms = {room_of(n) for n in cands}
            if len(rooms) == 1 and None not in rooms and "" not in rooms:
                out[l_id] = {"room": rooms.pop(), "one_of": sorted(cands)}
            else:
                out[l_id] = {"one_of": sorted(cands)}
        return out

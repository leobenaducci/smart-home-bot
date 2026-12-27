"""The assistant's way to the devices: a Model Context Protocol server.

Streamable HTTP, answered statelessly with plain JSON -- every request carries
its own credentials, so a restart of this container costs the assistants
nothing, and there is no session to lose. Only what nanobot's MCP client uses:
``initialize``, notifications, ``ping``, ``tools/list`` and ``tools/call``.

Four tools, and no more, because every tool listed is in every prompt the
assistant sends: ``find`` (what there is, where, in what state, able to do
what -- and, with ``unresolved``, what a scan could not name or place), ``set``
(do something to one device or to a room), ``label`` (the household's
answer: a device's name, room and aliases, or ignore it) and ``rooms`` (the
house itself, from the floor plans: floors, rooms, their size, which open into
which, what is drawn in them and which devices are in each). Names the assistant
passes back are the ones ``find`` returned.

Who may call: a bearer token derived from the shared secret for this service
(``derive_service_token(secret, "home-devices")`` in the deployer), the same
in every assistant container -- the devices are the household's, not one
member's.
"""
from __future__ import annotations

import hmac
import json
import logging
import re

from aiohttp import web

from . import control
from .places import Places
from .registry import Registry

log = logging.getLogger("home-devices.mcp")

PROTOCOL = "2025-03-26"

# Backends that know a device only by an address: a WiZ bulb answers a
# broadcast as "WiZ bulb e4f5". A name from one of these is a label, not a name.
LABEL_ONLY_BACKENDS = {"wiz"}

# The fields of one action, at the top of `set` and in each item of `do`.
ONE_ACTION = {
    "device": {"type": "string", "description": "A name from `find`"},
    "room": {"type": "string"},
    "floor": {"type": "string"},
    "kind": {"type": "string"},
    "action": {"type": "string", "enum": list(control.ACTIONS)},
    "value": {"type": "number"},
    "rgb": {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3},
}

TOOLS = [
    {
        "name": "find",
        "description": (
            "The house's devices: lights, plugs, switches, fans, covers, climate, sensors, TVs. "
            "Returns each device's name, room, kind, current state and the actions it accepts. "
            "Filter by room, kind, floor or text; with no filter, everything. Call this before `set` "
            "and use the exact names it returns. Where the house has floor plans, each device also "
            "says its `floor` and, when it is beside something labelled on the plan, `near` (e.g. "
            "'Ventana'), and the answer lists the `floors` and their rooms. For 'the lamp by the "
            "window' or 'the light closest to the TV', pass `near` (a label on the plan or a device "
            "name): devices come back nearest first, with `distance_m`. Also reports devices a scan "
            "found that nobody has accepted yet (`new_devices`): those cannot be controlled until "
            "someone accepts them on the Devices page. `unresolved: true` lists instead the devices a "
            "scan could not name or place -- no room, or only a backend's label for a name ('WiZ bulb "
            "e4f5', '3') -- each with why; settle them with `label`."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A device as people say it, read the same way `set` reads a name: 'lamp', 'office light', 'el ventilador de la pieza'"},
                "room": {"type": "string"},
                "floor": {"type": "string", "description": "A floor's name, as `floors` lists them"},
                "near": {"type": "string", "description": "A label on the plan or a device name; sorts by distance"},
                "unresolved": {"type": "boolean", "description": "Only devices with no room or no real name"},
                "kind": {"type": "string", "enum": list(("light", "switch", "plug", "fan", "cover",
                                                         "climate", "lock", "media", "vacuum", "sensor",
                                                         "binary_sensor", "button", "camera", "repeater", "other"))},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "set",
        "description": (
            "Do something to one device (`device`), or to every light in a room (`room`) or on a "
            "floor (`floor`, e.g. 'everything upstairs'; both together narrow it); add `kind` for "
            "something other than lights. Actions: on, off, toggle; brightness (value 0-100); "
            "color (rgb [r,g,b]); temperature (value in kelvin, 2000 warm - 6500 cold); position "
            "(covers, value 0-100); target_temperature (climate, value in degrees); identify (blinks "
            "it and leaves it as it was, to tell which lamp is which). Names and rooms may be "
            "given as people say them ('office light', 'la cocina'); a name that could be several "
            "devices is refused with the candidates. For several things at once ('fan off and the "
            "office light on') pass them all in `do`, in one call. Answers with the state "
            "each device ended in. When a request could mean more than one device ('turn off "
            "Tomi's light'), look at their state in `find` first: if exactly one of them is on, "
            "switch that one and name it; if several are, ask which; if none is, say they are "
            "already off. The same, the other way round, for turning on."),
        "inputSchema": {
            "type": "object",
            "properties": {
                **ONE_ACTION,
                # Each item spelled out: a bare {"type": "object"} reached some
                # providers as an object with no fields, and the model sent
                # nineteen {} in a row, seven times (2026-12-01).
                "do": {"type": "array", "description": "Several actions at once, each with the "
                       "fields above, instead of them",
                       "items": {"type": "object", "properties": ONE_ACTION,
                                 "required": ["action"], "additionalProperties": False}},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "label",
        "description": (
            "Record what the household calls a device: its `name`, its `room`, extra `aliases` "
            "(added to the ones it has), or `ignore` it so it leaves every list (`ignore: false` brings an ignored one back). Only with what a "
            "person told you -- never a guess from a backend's label. What is set here wins over "
            "every backend's name and room for good. To tell which lamp is which before asking, "
            "`set` it with action `identify`. A bare LAN bulb that `find` with `unresolved` says is "
            "`likely` the same as a named light: ask the person, then pass `same_as`. When it is "
            "`likely` one of several (`one_of`), `match: true` finds which: it dims each one a "
            "moment through Home Assistant and watches the bulb follow, then makes the two records "
            "one. Only while the bulb is on -- it never switches a light on or off; ask the person "
            "first, since the lights dip for a few seconds."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "A name or id from `find` (the id when "
                           "two devices share a name)"},
                "name": {"type": "string"},
                "room": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "ignore": {"type": "boolean"},
                "same_as": {"type": "string", "description": "Another device that is the same "
                            "physical one (a `likely.same_as` from `find`, once the person agreed): "
                            "the two records become one"},
                "match": {"type": "boolean", "description": "Find which named light this bare LAN "
                          "bulb is, by dimming the candidates one at a time; a match merges them"},
            },
            "required": ["device"],
            "additionalProperties": False,
        },
    },
    {
        "name": "rooms",
        "description": (
            "The house from its floor plans: each floor and its rooms, every room with its area "
            "(`area_m2`), the rooms a door leads to (`doors_to`), what is drawn in it (`labels`: "
            "'Cama', 'Sofá') and the devices in it with their state. Also rooms devices name that "
            "are on no plan, and the devices with no room at all. For 'what rooms are there', "
            "'what is in the office', 'how big is the living room', 'how do I get to the "
            "kitchen'. Narrow with `room` or `floor`. To switch something, use `find` and `set`. "
            "`outline: true` adds each floor's geometry in metres (room corners, doors); to draw a "
            "plan use the floor-plan skill, which reads it itself."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "description": "One room, as people say it"},
                "floor": {"type": "string", "description": "A floor's name"},
                "outline": {"type": "boolean", "description": "Add the geometry, in metres"},
            },
            "additionalProperties": False,
        },
    },
]


MAX_DO = 20


class McpServer:
    def __init__(self, app, token: str):
        self.app = app          # web.App: registry, ha, device_view
        self.token = token

    def authorized(self, request: web.Request) -> bool:
        given = request.headers.get("Authorization", "")
        return bool(self.token) and hmac.compare_digest(given, f"Bearer {self.token}")

    async def handle(self, request: web.Request) -> web.Response:
        if request.method != "POST":
            return web.Response(status=405, headers={"Allow": "POST"})
        if not self.authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            msg = await request.json()
        except ValueError:
            return web.json_response(_error(None, -32700, "parse error"), status=400)
        if not isinstance(msg, dict):
            return web.json_response(_error(None, -32600, "one request per POST"), status=400)
        method, msg_id = msg.get("method"), msg.get("id")
        if msg_id is None:                      # a notification: nothing to answer
            return web.Response(status=202)
        if method == "initialize":
            asked = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
            return web.json_response(_result(msg_id, {
                "protocolVersion": asked,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "home-devices", "version": "2"}}))
        if method == "ping":
            return web.json_response(_result(msg_id, {}))
        if method == "tools/list":
            return web.json_response(_result(msg_id, {"tools": TOOLS}))
        if method == "tools/call":
            params = msg.get("params") or {}
            try:
                out = await self.call(params.get("name"), params.get("arguments") or {})
                return web.json_response(_result(msg_id, _text(out)))
            except control.ActionError as exc:
                return web.json_response(_result(msg_id, {**_text({"error": str(exc)}), "isError": True}))
            except ConnectionError as exc:
                return web.json_response(_result(msg_id, {**_text({"error": str(exc)}), "isError": True}))
        return web.json_response(_error(msg_id, -32601, f"method not found: {method}"))

    # --- the tools --------------------------------------------------------

    def _views(self) -> list[dict]:
        return [self.app.device_view(d) for d in self.app.registry.devices.values()]

    def _places(self) -> Places:
        return Places(self.app.plans.docs())

    @staticmethod
    def _brief(d: dict, places: Places | None = None) -> dict:
        out = {"id": d["id"], "name": d["name"], "room": d["room"], "kind": d["kind"]}
        if places and places.plans:
            floor = places.floor_of(d)
            if floor:
                out["floor"] = floor
            mark = places.landmark_near(d)
            if mark:
                out["near"] = mark
        st = d.get("primary_state")
        if st:
            out["state"] = st["state"]
            attrs = st.get("attributes") or {}
            if "brightness" in attrs and attrs["brightness"] is not None:
                out["brightness"] = round(attrs["brightness"] * 100 / 255)
            for k in ("rgb_color", "color_temp_kelvin", "current_position", "temperature",
                      "current_temperature", "unit_of_measurement"):
                if attrs.get(k) is not None:
                    out[k] = attrs[k]
        if d.get("missing"):
            out["missing"] = True
        caps = control.capabilities(d)
        if caps:
            out["actions"] = caps
        if d.get("aliases"):
            out["aliases"] = d["aliases"]
        return out

    async def call(self, name: str, args: dict) -> dict:
        if name == "find":
            return self.find(**{k: args.get(k) for k in ("query", "room", "kind", "floor", "near",
                                                            "unresolved")})
        if name == "label":
            if args.get("match"):
                return await self.match(args.get("device"))
            return self.label(**{k: args.get(k) for k in ("device", "name", "room", "aliases", "ignore",
                                                          "same_as")})
        if name == "rooms":
            return self.rooms(**{k: args.get(k) for k in ("room", "floor", "outline")})
        if name == "set":
            return await self.set(**{k: args.get(k) for k in ("device", "room", "floor", "kind", "action",
                                                                "value", "rgb", "do")})
        raise control.ActionError(f"no tool called {name}")

    def unresolved(self, view: dict) -> list[str]:
        """Why a scan could not settle this device: "no name" when nobody
        typed one and the only name is a label-only backend's or no word at
        all ("3"); "no room" when neither the household nor a backend gave it
        one. Empty when it is settled."""
        raw = self.app.registry.devices.get(view["id"]) or {}
        why = []
        if not raw.get("name"):
            routes = raw.get("routes", [])
            named = [r for r in routes if r.get("backend") not in LABEL_ONLY_BACKENDS
                     and (r.get("discovered") or {}).get("name")]
            legacy = not any(r.get("discovered") for r in routes) and any(
                r.get("backend") not in LABEL_ONLY_BACKENDS for r in routes)
            if (not named and not legacy) or not re.search(r"[^\W\d_]", view["name"]) \
                    or view["name"] == view["id"]:
                why.append("no name")
        if not view.get("room"):
            why.append("no room")
        return why

    def _likely(self, dev_id: str, proposals: dict) -> dict | None:
        """What watching it switch says this LAN bulb is (pairing.py)."""
        p = proposals.get(dev_id)
        if not p:
            return None
        devs = self.app.registry.devices
        name = lambda i: Registry.display(devs[i])["name"] if i in devs else i  # noqa: E731
        if "same_as" in p:
            return {"same_as": name(p["same_as"]),
                    "why": f"switched together with it {p['together']} times"
                           + (", out of step once" if p["apart"] else ", never out of step"),
                    "confirm": "ask the person, then `label` with `same_as`"}
        out = {"one_of": [name(i) for i in p["one_of"]]}
        if p.get("room"):
            out["room"] = p["room"]
        out["confirm"] = "while it is on, `label` with `match: true` finds which (ask the person first)"
        return out

    def label(self, device=None, name=None, room=None, aliases=None, ignore=None, same_as=None) -> dict:
        # Ignored devices too: un-ignoring one has to be able to find it.
        views = [d for d in self._views() if d.get("status") in ("active", "ignored")]
        view = control.resolve_in(views, device or "")
        if same_as:
            return self._merge(view, control.resolve_in(views, same_as))
        changes: dict = {}
        if name is not None and str(name).strip():
            changes["name"] = str(name).strip()
        if room is not None and str(room).strip():
            changes["room"] = str(room).strip()
        if aliases:
            have = self.app.registry.devices[view["id"]].get("aliases", [])
            changes["aliases"] = list(dict.fromkeys(have + [str(a).strip() for a in aliases if str(a).strip()]))
        if ignore is True:
            changes["status"] = "ignored"
        elif ignore is False and view.get("status") == "ignored":
            # Taking it back (a camera ignored by mistake, 2026-12-04): this
            # used to fail as "nothing to change", and the model went looking
            # for another way in through the shell.
            changes["status"] = "active"
        if not changes:
            raise control.ActionError("nothing to change: give a name, a room, aliases or ignore")
        try:
            self.app.registry.update(view["id"], changes)
        except ValueError as exc:
            raise control.ActionError(str(exc)) from exc
        after = self.app.device_view(self.app.registry.devices[view["id"]])
        return {"device": {**self._brief(after, self._places()), "status": after["status"]}}

    async def match(self, device=None) -> dict:
        """`label` with `match`: which named light a bare LAN bulb is, found by
        watching it follow; a match merges the two records."""
        views = [d for d in self._views() if d.get("status") == "active"]
        view = control.resolve_in(views, device or "")
        found = await self.app.match_bulb(view["id"])
        if not found["match"]:
            out = {"match": None, "tried": found["tried"],
                   "note": "the bulb followed none of them: it is another light, or one that was off"}
            if found.get("skipped"):
                out["skipped"] = found["skipped"]
            return out
        named = next(v for v in self._views() if v["id"] == found["match"])
        return self._merge(view, named)

    def _merge(self, a: dict, b: dict) -> dict:
        """Two records of one bulb become one: the LAN-only record goes into
        the named one, whichever way round they were given."""
        devs = self.app.registry.devices
        lan_only = lambda v: {r["backend"] for r in devs[v["id"]].get("routes", [])} == {"wiz"}  # noqa: E731
        src, dst = (b, a) if lan_only(b) and not lan_only(a) else (a, b)
        try:
            merged = self.app.registry.merge(src["id"], dst["id"])
        except (KeyError, ValueError) as exc:
            raise control.ActionError(str(exc)) from exc
        self.app.pairing.forget(src["id"])
        after = self.app.device_view(merged)
        return {"merged": src["name"], "into": {**self._brief(after, self._places()), "status": after["status"]}}

    def find(self, query=None, room=None, kind=None, floor=None, near=None, unresolved=None) -> dict:
        views = self._views()
        if unresolved:
            proposals = self.app.pairing_proposals()
            out = []
            for d in views:
                if d["status"] != "active" or d.get("missing"):
                    continue
                why = self.unresolved(d)
                if why:
                    item = {**self._brief(d), "unresolved": why}
                    guess = self._likely(d["id"], proposals)
                    if guess:
                        item["likely"] = guess
                    out.append(item)
            return {"devices": out}
        places = self._places()
        active = [d for d in views if d["status"] == "active"]
        if floor:
            plan = places.find_floor(floor)
            active = [d for d in active if (places.plan_of(d) or {}).get("id") == plan["id"]]
        empty_room = None
        if room:
            # The plans' rooms too: a bathroom drawn but with nothing in
            # it yet, was "no room called" and the model asked again room by
            # room, five calls for one question (2026-12-06).
            try:
                room = control.match_room(self._known_rooms(views, places), room)
            except control.ActionError as exc:
                return {"devices": [], "note": f"{exc}. `rooms` shows every room and its devices in one call"}
            active = [d for d in active if control.fold(d["room"]) == control.fold(room)]
            if not any(control.fold(d["room"]) == control.fold(room) for d in views if d["status"] == "active"):
                empty_room = room
        if kind:
            active = [d for d in active if d["kind"] == kind]
        if query:
            # The same reading `set` gives a name: "ventilador de la pieza"
            # used to find nothing here while `set` switched it, and the model
            # searched again and drifted to Home Assistant (2026-12-01).
            active = control.candidates(active, query)
        if near:
            matched, points = places.references(views, near)
            ranked = [(dist, d) for d in active if (dist := places.nearest(d, points)) is not None
                      and fold_name(d) != control.fold(matched)]
            ranked.sort(key=lambda p: p[0])
            out = {"near": matched,
                   "devices": [{**self._brief(d, places), "distance_m": round(dist, 1)} for dist, d in ranked]}
            unplaced = len(active) - len(ranked)
            if unplaced:
                out["not_on_a_plan"] = unplaced
        else:
            out = {"devices": [self._brief(d, places) for d in active]}
        if places.plans:
            out["floors"] = places.floors()
        new = [d["name"] for d in views if d["status"] == "new"]
        if new:
            out["new_devices"] = {"count": len(new), "names": new[:20],
                                  "note": "found by a scan; accept them on the Devices page to use them"}
        if not active and not (query or room or kind or floor or near):
            out["note"] = "No accepted devices yet: someone has to accept them on the Devices page."
        if empty_room:
            out["note"] = (f"{empty_room} is on the plan, but no device has been put in it yet. "
                           "`find` with `unresolved` lists the devices with no room; `label` gives one a room.")
        return out

    def _known_rooms(self, views: list[dict], places: Places) -> list[dict]:
        """Every room a person may name: the plans' first, then the devices'."""
        known = [{"room": r["name"]} for p in places.plans.values() for r in p.get("rooms", [])]
        return known + [{"room": d["room"]} for d in views if d.get("room")]

    def rooms(self, room=None, floor=None, outline=None) -> dict:
        views = self._views()
        places = self._places()
        active = [d for d in views if d["status"] == "active"]

        def short(d):
            out = {"name": d["name"], "kind": d["kind"]}
            st = d.get("primary_state")
            if st:
                out["state"] = st["state"]
            if d.get("missing"):
                out["missing"] = True
            return out

        by_room: dict[str, list[dict]] = {}
        for d in active:
            if d.get("room"):
                by_room.setdefault(control.fold(d["room"]), []).append(short(d))

        plans = sorted(places.plans.values(), key=lambda p: (p.get("order") or 0, p["name"]))
        if floor:
            plans = [places.find_floor(floor)]
        want = None
        if room:
            known = [{"room": r["name"]} for p in plans for r in p.get("rooms", [])]
            known += [{"room": d["room"]} for d in active if d.get("room")]
            want = control.fold(control.match_room(known, room))

        floors, on_plans = [], set()
        for p in plans:
            doors, labels = places.doors(p), places.labels_in(p)
            rooms = []
            for r in p.get("rooms", []):
                key = control.fold(r["name"])
                on_plans.add(key)
                if want and key != want:
                    continue
                entry = {"name": r["name"]}
                area = places.area_m2(p, r["name"])
                if area:
                    entry["area_m2"] = area
                if doors.get(r["name"]):
                    entry["doors_to"] = doors[r["name"]]
                if labels.get(r["name"]):
                    entry["labels"] = labels[r["name"]]
                entry["devices"] = by_room.get(key, [])
                rooms.append(entry)
            if rooms:
                floors.append({"name": p["name"], "rooms": rooms})
                if outline and (shape := places.outline(p)):
                    floors[-1]["outline"] = shape
        out: dict = {}
        if floors:
            out["floors"] = floors
        if not floor:
            # Rooms the devices name that no plan draws (or there are no plans).
            spelled = {control.fold(d["room"]): d["room"] for d in active if d.get("room")}
            other = [{"name": spelled[k], "devices": by_room[k]} for k in sorted(spelled)
                     if k not in on_plans and (not want or k == want)]
            if other:
                out["rooms_on_no_plan" if places.plans else "rooms"] = other
        if not room:
            loose = [d for d in active if not d.get("room") and not d.get("missing")]
            if floor:
                loose = [d for d in loose if (places.plan_of(d) or {}).get("id") == plans[0]["id"]]
            if loose:
                out["no_room"] = {"count": len(loose), "names": [d["name"] for d in loose[:30]],
                                  "note": "give them a room with `label` when someone says where they are"}
        if not places.plans and not room:
            out["note"] = "No floor plan yet: rooms come only from the devices. Plans are drawn on the Devices page."
        return out

    async def set(self, device=None, room=None, floor=None, kind=None, action=None, value=None, rgb=None,
                  do=None) -> dict:
        """One action, or with `do` several ("fan off and the office light on")
        in one call. Each item stands alone: one that fails is reported beside
        the ones that worked rather than undoing them."""
        if do:
            if device or room or floor or action:
                raise control.ActionError("give either `do` or one action, not both")
            if not isinstance(do, list) or not all(isinstance(i, dict) for i in do):
                raise control.ActionError("`do` is a list of {device|room|floor, action, value, rgb}")
            done = []
            for item in do[:MAX_DO]:
                asked = item.get("device") or item.get("room") or item.get("floor") or "?"
                try:
                    out = await self._set_one(**{k: item.get(k) for k in
                                                 ("device", "room", "floor", "kind", "action", "value", "rgb")})
                    done.extend(out)
                # A bulb that does not answer is one item's failure, not the
                # batch's: it raised ConnectionError past this loop and the
                # other 27 identifies were never tried (2026-12-04), so the
                # model sent the same 28 again.
                except (control.ActionError, ConnectionError, TimeoutError) as exc:
                    done.append({"name": asked, "error": str(exc) or type(exc).__name__})
            if all("error" in r for r in done):
                raise control.ActionError("; ".join(r["error"] for r in done))
            out = {"done": done}
            if len(do) > MAX_DO:
                # Said, not dropped: the rest were silently ignored before.
                out["not_done"] = [i.get("device") or i.get("room") or i.get("floor") or "?"
                                   for i in do[MAX_DO:]]
                out["note"] = f"only {MAX_DO} actions per call: send the ones in not_done in another call"
            return out
        return {"done": await self._set_one(device, room, floor, kind, action, value, rgb)}

    async def _set_one(self, device=None, room=None, floor=None, kind=None, action=None, value=None,
                       rgb=None) -> list[dict]:
        if not action:
            raise control.ActionError("say what to do: an action")
        views = self._views()
        if device:
            targets = [control.resolve(views, device)]
        elif room or floor:
            if room:
                known = self._known_rooms(views, self._places())
                targets = control.in_room(views, room, kind, rooms=known)
                room = control.match_room(known, room)          # named as the house spells it
            else:
                targets = [d for d in views if d.get("status") == "active" and not d.get("missing")
                           and d.get("kind") in ((kind,) if kind else control.ROOM_DEFAULT_KINDS)]
            if floor:
                places = self._places()
                plan = places.find_floor(floor)
                targets = [d for d in targets if (places.plan_of(d) or {}).get("id") == plan["id"]]
            if not targets:
                where = " ".join(filter(None, [f"in {room}" if room else "", f"on {floor}" if floor else ""]))
                raise control.ActionError(f"no {kind or 'light'}s {where}")
        else:
            raise control.ActionError("name a device, a room or a floor")
        results = []
        for d in targets:
            try:
                results.append(await self.app.act(d, action, value, rgb))
            except control.ActionError as exc:
                results.append({"name": d["name"], "error": str(exc)})
        if all("error" in r for r in results):
            raise control.ActionError("; ".join(r["error"] for r in results))
        return results


def fold_name(d: dict) -> str:
    return control.fold(d["name"])


def _result(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _text(obj) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}]}

"""The page and its API, behind the portal's mount.

The portal carries ``/home-devices/`` to this server signed in as the member,
adding the trusted-proxy pair: ``X-Proxy-User`` (the login id) and
``X-Proxy-Secret`` (sha256 of ``PROXY_SHARED_SECRET:<login>``). Everything but
``/healthz`` requires that pair, so the port answering on the LAN gives nothing
to a caller that is not the portal.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from . import control
from . import finder
from .locate import Locator, signature
from .cameras import Cameras
from .floorplan import PlanError, PlanStore, room_at
from .ha import HomeAssistant
from .mcp import McpServer
from .pairing import Pairing
from .wiz import Wiz
from .registry import KINDS, STATUSES, Registry

log = logging.getLogger("home-devices")
STATIC = Path(__file__).parent / "static"


def proxy_user(request: web.Request, secret: str) -> str | None:
    user = request.headers.get("X-Proxy-User", "")
    given = request.headers.get("X-Proxy-Secret", "")
    if not (secret and user and given):
        return None
    want = hashlib.sha256(f"{secret}:{user}".encode()).hexdigest()
    return user if hmac.compare_digest(want, given) else None


def member_people(raw: str) -> dict[str, dict]:
    """`login:a|m:name,...` (the deployer's member_people) -> login -> who."""
    out = {}
    for item in raw.split(","):
        login, _, rest = item.partition(":")
        role, _, name = rest.partition(":")
        if login.strip() and role in ("a", "m"):
            out[login.strip()] = {"name": name.strip() or login.strip(), "admin": role == "a"}
    return out


def member_locales(raw: str) -> dict[str, str]:
    out = {}
    for pair in raw.split(","):
        login, sep, loc = pair.partition(":")
        if sep and login.strip() and loc.strip():
            out[login.strip()] = loc.strip()
    return out


# What a device measures, for the plan: the room's temperature and humidity.
# A sensor says what it measures in `device_class`; a climate entity (an A/C, a
# thermostat) carries the room's reading as `current_temperature` and
# `current_humidity`. A dedicated sensor wins over the climate attribute -- an
# A/C's own sensor entity is the same probe, with its unit spelled out.
READINGS = ("temperature", "humidity")


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None             # "unavailable", "unknown", missing
    return n if n == n else None


def readings_of(states: dict) -> dict:
    """{temperature: {value, unit}, humidity: {value, unit}}, only what is known."""
    from_climate: dict = {}
    from_sensor: dict = {}
    for entity_id, st in states.items():
        if not isinstance(st, dict):
            continue
        attrs = st.get("attributes") or {}
        domain = str(entity_id).split(".", 1)[0]
        if domain in ("climate", "humidifier"):
            for kind, key, unit in (("temperature", "current_temperature", "°C"),
                                    ("humidity", "current_humidity", "%")):
                n = _number(attrs.get(key))
                if n is not None:
                    from_climate.setdefault(kind, {"value": n, "unit": unit})
        elif domain == "sensor" and attrs.get("device_class") in READINGS:
            n = _number(st.get("state"))
            if n is not None:
                kind = attrs["device_class"]
                from_sensor.setdefault(kind, {"value": n, "unit": attrs.get("unit_of_measurement")
                                               or ("°C" if kind == "temperature" else "%")})
    return {**from_climate, **from_sensor}


class App:
    def __init__(self, registry: Registry, ha: HomeAssistant | None, secret: str,
                 default_locale: str = "en", locales: dict | None = None, mcp_token: str = "",
                 wiz: Wiz | None = None, plans: PlanStore | None = None, people: dict | None = None):
        self.registry = registry
        self.plans = plans or PlanStore(registry.path.parent / "plans")
        # Rooms from what a phone hears, and the household's tags (locate.py).
        self.locator = Locator(registry.path.parent / "locate.json")
        self.ha = ha
        self.wiz = wiz
        self.secret = secret
        self.default_locale = default_locale
        self.locales = locales or {}
        self.people_info = people or {}          # login -> {name, admin}
        self.searches = finder.Searches()        # a phone being looked for (finder.py)
        self._anchors = (None, {})
        self.started = time.time()
        self.mcp = McpServer(self, mcp_token)
        # Which LAN bulb is which named light, from watching both (pairing.py).
        self.pairing = Pairing(registry.path.parent / "pairing.json")

    # --- helpers ----------------------------------------------------------

    def device_view(self, dev: dict) -> dict:
        view = Registry.display(dev)
        states = {}
        if self.ha:
            for route in dev.get("routes", []):
                if route["backend"] == "ha":
                    for e in route.get("entities", []):
                        st = self.ha.state_of(e["entity_id"])
                        if st:
                            states[e["entity_id"]] = st
        if self.wiz:
            for route in dev.get("routes", []):
                if route["backend"] == "wiz":
                    st = self.wiz.state_of(control.wiz_mac(route))
                    if st:
                        states[route["key"]] = st
        view["states"] = states
        preferred = control.preferred_route(view)
        if preferred and preferred["backend"] == "wiz":
            view["primary_state"] = states.get(preferred["key"])
        else:
            primary = control.control_entity(view)
            view["primary_state"] = states.get(primary[0]) if primary else next(iter(states.values()), None)
        view["via"] = preferred["backend"] if preferred else None
        view["actions"] = control.capabilities(view)
        view["readings"] = readings_of(states)
        return view

    # --- pairing: a LAN bulb and the named light it is -------------------

    def pairing_sides(self) -> tuple[dict, dict]:
        """(LAN-only bulbs, named lights with no LAN route): id -> view."""
        lan, named = {}, {}
        for dev in self.registry.devices.values():
            if dev.get("status") != "active" or dev.get("kind") != "light":
                continue
            backends = {r["backend"] for r in dev.get("routes", [])}
            if backends == {"wiz"}:
                lan[dev["id"]] = dev
            elif "ha" in backends and "wiz" not in backends:
                named[dev["id"]] = dev
        return lan, named

    def pairing_sample(self, now: float | None = None):
        lan, named = self.pairing_sides()
        state = lambda d: self.device_view(d).get("primary_state")  # noqa: E731
        self.pairing.observe({i: state(d) for i, d in lan.items()},
                             {i: state(d) for i, d in named.items()}, now)

    def pairing_proposals(self) -> dict[str, dict]:
        lan, named = self.pairing_sides()
        # The room as shown: one Home Assistant gave counts as much as one typed.
        return self.pairing.proposals(lan, named, lambda i: Registry.display(named[i])["room"] if i in named else None)

    async def pairing_loop(self):
        while True:
            try:
                self.pairing_sample()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a bad sample must not stop the watching
                log.warning("pairing: %s", exc)
            await asyncio.sleep(5)

    # Telling one lit bulb from its look-alikes: dim a named light a little
    # through Home Assistant and see whether this bulb follows. Nothing is
    # switched on or off -- the household's rule is that nothing turns on a
    # light that is off -- and each light goes back to its brightness.
    MATCH_WAIT_S = 8.0
    MATCH_STEP_S = 0.5
    MATCH_TOLERANCE = 6          # % of brightness; WiZ rounds, the cloud rounds again

    async def match_bulb(self, lan_id: str) -> dict:
        """Which named light the LAN bulb `lan_id` is. Tries the pairing's
        candidates (or every named light that is on), one at a time; the
        first the bulb follows is the answer: {"match": id, "tried": [...]}
        or {"match": None, "tried": [...], "skipped": {...}}."""
        lan, named = self.pairing_sides()
        if lan_id not in lan:
            raise control.ActionError("`match` is for a bare LAN bulb (one `find` lists with `unresolved`)")
        if not self.wiz or not self.ha:
            raise ConnectionError("matching needs both the WiZ scan and Home Assistant")
        route = next(r for r in lan[lan_id]["routes"] if r["backend"] == "wiz")
        mac = control.wiz_mac(route)
        bulb = self.wiz.bulbs.get(mac) or {}
        if not bulb.get("ip"):
            raise ConnectionError("that WiZ bulb has not been seen on the network")
        pilot = (await self.wiz.request(bulb["ip"], "getPilot", tries=2)).get("result") or {}
        name = Registry.display(lan[lan_id])["name"]
        if not pilot.get("state"):
            raise control.ActionError(
                f"{name} is off, and matching never switches a light on: ask the person to switch it "
                "(or its room) on, then try again")
        proposal = self.pairing_proposals().get(lan_id) or {}
        cands = proposal.get("one_of") or ([proposal["same_as"]] if proposal.get("same_as") else [])
        cands = [c for c in cands if c in named] or sorted(named)
        tried, skipped = [], {}
        for n_id in cands[:12]:
            view = self.device_view(named[n_id])
            st = view.get("primary_state") or {}
            if st.get("state") != "on":
                skipped[view["name"]] = "off"
                continue
            entity, domain = control.control_entity(view) or (None, None)
            raw = (st.get("attributes") or {}).get("brightness")
            if not entity or raw is None:
                skipped[view["name"]] = "cannot be dimmed"
                continue
            was = max(1, round(raw * 100 / 255))
            have = pilot.get("dimming") or 100
            # A level the bulb is not at already, and never so low it reads as off.
            target = was - 30 if was >= 45 else was + 30
            if abs(target - have) < 15:
                target = min(100, max(10, have + (30 if have < 60 else -30)))
            tried.append(view["name"])
            followed = False
            try:
                await self.ha.call_service(domain, "turn_on", entity, {"brightness_pct": target})
                waited = 0.0
                while waited < self.MATCH_WAIT_S:
                    await asyncio.sleep(self.MATCH_STEP_S)
                    waited += self.MATCH_STEP_S
                    try:
                        now = (await self.wiz.request(bulb["ip"], "getPilot", tries=1, timeout=1.0)).get("result") or {}
                    except (ConnectionError, ValueError):
                        continue
                    if now.get("state") and abs((now.get("dimming") or 100) - target) <= self.MATCH_TOLERANCE:
                        followed = True
                        break
            finally:
                await self.ha.call_service(domain, "turn_on", entity, {"brightness_pct": was})
            log.info("match %s against %s: %s", lan_id, n_id, "followed" if followed else "did not follow")
            if followed:
                return {"match": n_id, "tried": tried}
        return {"match": None, "tried": tried, "skipped": skipped}

    async def act(self, view: dict, action: str, value=None, rgb=None) -> dict:
        """Do one action on one device and answer with the state it ended in."""
        route = control.preferred_route(view)
        if route and route["backend"] == "wiz":
            return await self._act_wiz(view, route, action, value, rgb)
        if action == "identify":
            raise control.ActionError(f"{view['name']} cannot be identified by blinking")
        domain, service, entity, data = control.plan(view, action, value, rgb)
        if not self.ha:
            raise ConnectionError("Home Assistant is off")
        before = (self.ha.states.get(entity) or {}).get("last_updated")
        await self.ha.call_service(domain, service, entity, data)
        await self.ha.wait_for_change(entity, before)
        log.info("%s %s -> %s.%s %s", view["id"], action, domain, service, data or "")
        after = self.device_view(self.registry.devices[view["id"]])
        return {"name": after["name"], "room": after["room"],
                "state": (after.get("primary_state") or {}).get("state")}

    # --- handlers ---------------------------------------------------------

    @web.middleware
    async def auth(self, request: web.Request, handler):
        if request.path in ("/healthz", "/mcp"):  # /mcp checks its own token
            return await handler(request)
        user = proxy_user(request, self.secret)
        if not user:
            return web.json_response({"error": "sign in through the portal"}, status=401)
        request["user"] = user
        return await handler(request)

    async def healthz(self, request):
        def report(b):
            return {"status": b.status, "last_scan": b.last_scan, "error": b.error} if b else {"status": "off"}
        return web.json_response({"status": "ok", "service": "home-devices",
                                  "devices": len(self.registry.devices),
                                  "backends": {"ha": report(self.ha), "wiz": report(self.wiz)}})

    async def index(self, request):
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    async def config(self, request):
        return web.json_response({
            "locale": self.locales.get(request["user"], self.default_locale),
            "statuses": STATUSES, "kinds": KINDS,
            "backends": {"ha": self.ha.status if self.ha else "off",
                         "wiz": self.wiz.status if self.wiz else "off"}})

    async def list_devices(self, request):
        devs = [self.device_view(d) for d in self.registry.devices.values()]
        devs.sort(key=lambda d: (d["room"].lower() or "~", d["name"].lower()))
        return web.json_response({"devices": devs})

    # What the plan's "find a light" helper watches: on/off and brightness of
    # everything that can light up, read from what the backends already report
    # (Home Assistant's events, the WiZ poll). Read-only by design -- a person
    # switches the light by hand and the page shows which one changed; nothing
    # here ever switches a light to find it.
    LIVE_KINDS = ("light", "switch", "plug", "fan")

    async def live_states(self, request):
        out = {}
        for d in self.registry.devices.values():
            if d.get("status") != "active" or d.get("kind") not in self.LIVE_KINDS:
                continue
            st = self.device_view(d).get("primary_state")
            if st and st.get("state") in ("on", "off"):
                out[d["id"]] = {"state": st["state"],
                                "brightness": (st.get("attributes") or {}).get("brightness")}
        return web.json_response({"states": out, "at": time.time()})

    # --- where a phone is, and where a tag was last heard (locate.py) --------
    async def _body(self, request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text=json.dumps({"error": "JSON object expected"}),
                                     content_type="application/json")
        return body

    def _room_names(self) -> list[str]:
        """The rooms a phone can be placed in: the plans' rooms, then any room a
        device is in that no plan draws."""
        names: list[str] = []
        for p in self.plans.list():
            for r in p.get("rooms") or []:
                if r and r not in names:
                    names.append(r)
        for d in self.registry.devices.values():
            if d.get("status") == "active" and d.get("room") and d["room"] not in names:
                names.append(d["room"])
        return names

    async def people(self, request):
        """Whose phone is in which room. An admin sees everyone; anyone else
        only themselves (the portal's rule for locating a person)."""
        me = request["user"]
        admin = (self.people_info.get(me) or {}).get("admin", False)
        out = []
        for login, seen in self.locator.people().items():
            if login != me and not admin:
                continue
            who = self.people_info.get(login) or {}
            if login != me and not who:
                continue                     # not (or no longer) a member
            out.append({"name": who.get("name") or login, "me": login == me, "room": seen["room"],
                        "confidence": seen["confidence"], "age_s": round(time.time() - seen["at"])})
        out.sort(key=lambda p: (not p["me"], p["name"].lower()))
        return web.json_response({"people": out})

    # --- finding a phone (finder.py) ---------------------------------------

    def anchors(self) -> dict:
        fps = self.locator.doc["fingerprints"]
        stamp = (len(fps), fps[-1].get("at") if fps else None, tuple(p.get("updated") for p in self.plans.docs()))
        if self._anchors[0] != stamp:
            self._anchors = (stamp, finder.anchors(fps, self.plans.docs()))
        return self._anchors[1]

    def _search(self, request, who: str):
        """The search in the URL, if this caller has the part `who` in it."""
        try:
            search = finder.read_token(self.secret, request.match_info["tok"])
        except ValueError as exc:
            raise web.HTTPGone(text=json.dumps({"error": str(exc)}), content_type="application/json")
        me = request["user"]
        if (who == "target" and me != search["target"]) or (who == "finder" and me != search["finder"]) \
                or (who == "either" and me not in (search["target"], search["finder"])):
            raise web.HTTPForbidden(text=json.dumps({"error": "not your search"}), content_type="application/json")
        return self.searches.get(request.match_info["tok"], search)

    def _fix(self, scan: dict, by: str) -> dict | None:
        loc = self.locator.locate(scan, by=by)
        if not loc.get("room") or loc.get("match") == "none":
            return None             # resembles no room: not in the house, most likely
        at = finder.place(signature(scan), loc["room"], self.plans.docs(), self.anchors()) or {}
        return {**at, "room": loc["room"], "confidence": loc["confidence"], "at": time.time()}

    async def find_target(self, request):
        run = self._search(request, "target")
        body = await request.json()
        scan = body.get("scan") or {}
        fix = self._fix(scan, request["user"])
        # What a lost phone heard, for the next "why was it not found": a
        # locked phone hears no Bluetooth and only stale Wi-Fi (2026-12-06).
        log.info("find: target listen heard %d ble, %d wifi (%d usable), bt %s -> %s",
                 len(scan.get("ble") or []), len(scan.get("wifi") or []), len(signature(scan)),
                 scan.get("bt", "?"), f"{fix['room']} ({fix['confidence']})" if fix else "no room")
        if fix:
            self.searches.phone_fix(run["target"], fix)
        # What it heard, placed or not: the finder's phone compares its own
        # listens with this one (finder.likeness) -- outside the house too.
        sig = signature(scan)
        if sig:
            self.searches.phone_sig(run["target"], sig)
        return web.json_response({"ok": True, "placed": bool(fix)})

    async def find_finder(self, request):
        run = self._search(request, "finder")
        body = await request.json()
        scan = body.get("scan") or {}
        fix = self._fix(scan, request["user"])
        if fix:
            run["finder_fix"] = fix
        rssi = body.get("beacon_rssi")
        heard = isinstance(rssi, (int, float)) and -110 < rssi < 0
        if heard:
            run["beacon"] = {"rssi": rssi, "at": time.time()}
            if fix and "x" in fix:
                self.searches.add_sample(run, fix, rssi)
        like = None
        theirs = self.searches.sig_of(run["target"])
        if theirs:
            like = finder.likeness(signature(scan), theirs, ignore=f"ibeacon:{finder.BEACON_UUID}")
        heading = body.get("heading")
        if isinstance(heading, (int, float)) and 0 <= heading <= 360:
            self.searches.add_trail(run, heading, rssi if heard else None,
                                    like["score"] if like and like["keys"] >= 3 else None)
        run["like"] = like
        return web.json_response(self._search_view(run, request["user"]))

    async def _portal(self, user: str, path: str, body: dict) -> dict:
        """The portal, as `user` (their own proxy token): it applies its own
        rules to them -- ringing a phone is the owner's or an admin's."""
        base = os.environ.get("HOME_DEVICES_PORTAL_URL", "").rstrip("/")
        if not base:
            raise web.HTTPServiceUnavailable(text='{"error": "no portal configured"}', content_type="application/json")
        token = hashlib.sha256(f"{self.secret}:{user}".encode()).hexdigest()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
            # The portal serves HTTPS with the house's own certificate, on
            # loopback: nothing to verify there, and plain HTTP to that port
            # is dropped without an answer (the first "make it ring", 2026-12-06).
            async with http.post(base + path, json=body, ssl=False,
                                 headers={"X-Proxy-User": user, "X-Proxy-Secret": token}) as r:
                out = await r.json(content_type=None)
                if r.status >= 400:
                    raise web.HTTPBadRequest(text=json.dumps({"error": (out or {}).get("error") or r.status}),
                                             content_type="application/json")
                return out or {}

    async def find_ring(self, request):
        run = self._search(request, "finder")
        return web.json_response(await self._portal(request["user"], "/geo/api/ring", {"user": run["target"]}))

    async def find_stop(self, request):
        self._search(request, "either")
        out = await self._portal(request["user"], "/geo/api/find-phone/stop", {"token": request.match_info["tok"]})
        self.searches.runs.pop(request.match_info["tok"], None)
        return web.json_response(out)

    async def find_status(self, request):
        return web.json_response(self._search_view(self._search(request, "either"), request["user"]))

    def _search_view(self, run: dict, me: str) -> dict:
        now = time.time()

        def fix(f):
            return {**{k: v for k, v in f.items() if k != "at"}, "age_s": round(now - f["at"])} if f else None
        target = run["target_fix"]
        estimate = None
        if target and target.get("plan"):
            plan = next((p for p in self.plans.docs() if p["id"] == target["plan"]), None)
            if plan:
                estimate = finder.triangulate(run["samples"], plan, target.get("room"), target)
        who = self.people_info.get(run["target"]) or {}
        # Where the phone was last placed, by any listen, for when this search
        # has not placed it: "not answering" alone told the person looking nothing (2026-12-06).
        last = self.locator.doc["people"].get(run["target"])
        last_seen = ({"room": last["room"], "confidence": last["confidence"], "age_s": round(now - last["at"])}
                     if last and not target else None)
        return {"target": {"name": who.get("name") or run["target"], "me": run["target"] == me, **(fix(target) or {}),
                           **({"last_seen": last_seen} if last_seen else {})},
                "finder": fix(run["finder_fix"]), "estimate": estimate,
                "beacon": {"uuid": finder.BEACON_UUID, "major": finder.BEACON_MAJOR,
                           "minor": self.searches.minor_of(run),
                           "tx_1m": finder.TX_1M, "last": run["beacon"]},
                "samples": len(run["samples"]), "until": run["until"], "left_s": max(0, round(run["until"] - now)),
                "likeness": run.get("like"), "direction": finder.walk_direction(run.get("trail") or [], now)}

    async def locate_status(self, request):
        return web.json_response({"rooms": self._room_names(), "calibrated": self.locator.rooms(),
                                  "tags": self.locator.tags()})

    async def locate(self, request):
        body = await self._body(request)
        return web.json_response(self.locator.locate(body.get("scan") or {}, by=request["user"]))

    async def locate_learn(self, request):
        body = await self._body(request)
        room = str(body.get("room") or "").strip()
        if room not in self._room_names():
            return web.json_response({"error": f"no room called '{room}'"}, status=400)
        try:
            out = self.locator.add_fingerprint(room, body.get("scan") or {}, by=request["user"],
                                               walk=body.get("walk") or "")
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        # What this spot is now taken for, so the page can say whether it agrees.
        out["now"] = self.locator.locate(body.get("scan") or {}, record=False)
        return web.json_response(out)

    async def locate_quality(self, request):
        """How well each room is told apart, by leaving one walk out at a time."""
        return web.json_response(self.locator.quality())

    async def locate_forget(self, request):
        room = request.query.get("room", "")
        return web.json_response({"forgotten": self.locator.forget_room(room)})

    async def tag_add(self, request):
        body = await self._body(request)
        try:
            tag = self.locator.add_tag(body.get("name"), body.get("key"), body.get("kind") or "pet")
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"tag": tag})

    async def tag_remove(self, request):
        if not self.locator.remove_tag(request.match_info["tag_id"]):
            return web.json_response({"error": "no such tag"}, status=404)
        return web.json_response({"removed": True})

    async def update_device(self, request):
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": "JSON body expected"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "JSON object expected"}, status=400)
        pos = body.get("position")
        if isinstance(pos, dict):
            # Dropped on a plan: the plan must exist, and a drop inside a
            # labelled room is the household saying which room it is in.
            try:
                plan = self.plans.get(str(pos.get("plan") or ""))
            except KeyError:
                return web.json_response({"error": "no such plan"}, status=400)
            if "room" not in body and isinstance(pos.get("x"), (int, float)) and isinstance(pos.get("y"), (int, float)):
                room = room_at(plan, pos["x"], pos["y"])
                if room:
                    body["room"] = room
        try:
            dev = self.registry.update(request.match_info["dev_id"], body)
        except KeyError:
            return web.json_response({"error": "no such device"}, status=404)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"device": self.device_view(dev)})

    async def _act_wiz(self, view, route, action, value, rgb) -> dict:
        if not self.wiz:
            raise ConnectionError("the WiZ backend is off")
        mac = control.wiz_mac(route)
        before = self.wiz.state_of(mac) or {}
        is_on = before.get("state") == "on"
        if action == "identify":
            # Blink, then put it back exactly as it was: a bulb somebody is
            # reading under must not end up off, or at another colour.
            pilot = dict((self.wiz.bulbs.get(mac) or {}).get("pilot") or {})
            if action not in control.capabilities(view):
                raise control.ActionError(f"{view['name']} cannot be identified")
            for state in (not is_on, is_on, not is_on, is_on):
                await self.wiz.set_pilot(mac, {"state": state} if not state else
                                         {"state": True, "dimming": 100})
                await asyncio.sleep(0.6)
            restore = control.wiz_restore(pilot)
            await self.wiz.set_pilot(mac, restore)
        else:
            await self.wiz.set_pilot(mac, control.plan_wiz(view, action, value, rgb, is_on))
        log.info("%s %s -> wiz %s", view["id"], action, mac)
        after = self.device_view(self.registry.devices[view["id"]])
        return {"name": after["name"], "room": after["room"],
                "state": (after.get("primary_state") or {}).get("state")}

    async def merge_device(self, request):
        try:
            body = await request.json()
            dev = self.registry.merge(request.match_info["dev_id"], str(body.get("into") or ""))
            self.pairing.forget(request.match_info["dev_id"])
        except KeyError:
            return web.json_response({"error": "no such device"}, status=404)
        except (ValueError, AttributeError) as exc:
            return web.json_response({"error": str(exc) or "JSON body expected"}, status=400)
        return web.json_response({"device": self.device_view(dev)})

    async def device_action(self, request):
        dev = self.registry.devices.get(request.match_info["dev_id"])
        if dev is None:
            return web.json_response({"error": "no such device"}, status=404)
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": "JSON body expected"}, status=400)
        view = self.device_view(dev)
        if view["status"] != "active":
            return web.json_response({"error": "accept the device first"}, status=409)
        try:
            await self.act(view, body.get("action"), body.get("value"), body.get("rgb"))
        except control.ActionError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except ConnectionError as exc:
            return web.json_response({"error": str(exc)}, status=503)
        return web.json_response({"device": self.device_view(self.registry.devices[dev["id"]])})

    # --- plans ------------------------------------------------------------

    async def add_device(self, request):
        """A device added by hand: {name, kind, room?}."""
        try:
            body = await request.json()
            dev = self.registry.add_manual(body.get("name"), body.get("kind") or "other", body.get("room") or "")
        except (ValueError, AttributeError) as exc:
            return web.json_response({"error": str(exc) or "JSON body expected"}, status=400)
        log.info("device %s added by hand (%s)", dev["id"], dev["kind"])
        return web.json_response({"device": self.device_view(dev)}, status=201)

    async def remove_device(self, request):
        try:
            self.registry.remove_manual(request.match_info["dev_id"])
        except KeyError:
            return web.json_response({"error": "no such device"}, status=404)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"removed": request.match_info["dev_id"]})

    async def list_plans(self, request):
        return web.json_response({"plans": self.plans.list()})

    async def get_plan(self, request):
        try:
            return web.json_response(self.plans.get(request.match_info["plan_id"]))
        except KeyError:
            return web.json_response({"error": "no such plan"}, status=404)

    async def upload_plan(self, request):
        """The DXF is the body as it is; the name and file name ride in the
        query, so the page sends a file without building a form."""
        raw = await request.read()
        if not raw:
            return web.json_response({"error": "send the DXF file as the body"}, status=400)
        plan_id = request.match_info.get("plan_id")
        try:
            doc = await asyncio.to_thread(self.plans.save, request.query.get("name", ""), raw,
                                          request.query.get("source", ""), plan_id)
        except KeyError:
            return web.json_response({"error": "no such plan"}, status=404)
        except PlanError as exc:
            return web.json_response({"error": str(exc), "code": "plan_unreadable"}, status=400)
        log.info("plan %s %s from %s", doc["id"], "replaced" if plan_id else "added", doc["source"] or "upload")
        return web.json_response(doc, status=200 if plan_id else 201)

    async def save_sketch(self, request):
        """A plan's rooms as edited on the page (or a new plan from a sketch,
        when there is no plan id). A room renamed keeps its devices: a device
        on this plan whose room was the old name takes the new one."""
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": "JSON body expected"}, status=400)
        plan_id = request.match_info.get("plan_id")
        renamed = {}
        try:
            if plan_id:
                old = {r["id"]: r["name"] for r in (self.plans.get(plan_id).get("sketch") or {}).get("rooms", [])}
                new = {r.get("id"): r.get("name") for r in body.get("rooms", []) if isinstance(r, dict)}
                renamed = {old[i]: str(n).strip() for i, n in new.items() if i in old and n and str(n).strip() != old[i]}
            doc = await asyncio.to_thread(self.plans.save_sketch, body, request.query.get("name", ""), plan_id)
        except KeyError:
            return web.json_response({"error": "no such plan"}, status=404)
        except (PlanError, AttributeError) as exc:
            return web.json_response({"error": str(exc), "code": "plan_unreadable"}, status=400)
        moved = 0
        for dev in list(self.registry.devices.values()):
            pos = dev.get("position") or {}
            if pos.get("plan") == doc["id"] and dev.get("room") in renamed:
                self.registry.update(dev["id"], {"room": renamed[dev["room"]]})
                moved += 1
        log.info("plan %s sketch saved: %d rooms, %d renamed, %d devices followed",
                 doc["id"], len(doc["sketch"]["rooms"]), len(renamed), moved)
        return web.json_response(doc, status=200 if plan_id else 201)

    async def rename_plan(self, request):
        try:
            body = await request.json()
            doc = self.plans.rename(request.match_info["plan_id"], body.get("name"))
        except KeyError:
            return web.json_response({"error": "no such plan"}, status=404)
        except (ValueError, AttributeError) as exc:
            return web.json_response({"error": str(exc) or "JSON body expected"}, status=400)
        return web.json_response({"id": doc["id"], "name": doc["name"]})

    async def delete_plan(self, request):
        plan_id = request.match_info["plan_id"]
        try:
            self.plans.delete(plan_id)
        except KeyError:
            return web.json_response({"error": "no such plan"}, status=404)
        return web.json_response({"deleted": plan_id, "unplaced": self.registry.unplace(plan_id)})

    def build(self) -> web.Application:
        # A house plan with its hatches can run to a few megabytes; the
        # portal's own cap is 16.
        app = web.Application(middlewares=[self.auth], client_max_size=16 * 1024 * 1024)
        app.add_routes([
            web.get("/healthz", self.healthz),
            web.get("/", self.index),
            web.get("/api/config", self.config),
            web.get("/api/devices", self.list_devices),
            web.get("/api/states", self.live_states),
            web.get("/api/locate", self.locate_status),
            web.get("/api/people", self.people),
            web.get("/api/find/{tok}", self.find_status),
            web.post("/api/find/{tok}/target", self.find_target),
            web.post("/api/find/{tok}/finder", self.find_finder),
            web.post("/api/find/{tok}/ring", self.find_ring),
            web.post("/api/find/{tok}/stop", self.find_stop),
            web.post("/api/locate", self.locate),
            web.post("/api/locate/fingerprints", self.locate_learn),
            web.get("/api/locate/quality", self.locate_quality),
            web.delete("/api/locate/fingerprints", self.locate_forget),
            web.post("/api/locate/tags", self.tag_add),
            web.delete("/api/locate/tags/{tag_id}", self.tag_remove),
            web.post("/api/devices", self.add_device),
            web.patch("/api/devices/{dev_id}", self.update_device),
            web.delete("/api/devices/{dev_id}", self.remove_device),
            web.post("/api/devices/{dev_id}/action", self.device_action),
            web.post("/api/devices/{dev_id}/merge", self.merge_device),
            web.get("/api/plans", self.list_plans),
            web.post("/api/plans", self.upload_plan),
            web.post("/api/plans-sketch", self.save_sketch),
            web.put("/api/plans/{plan_id}/sketch", self.save_sketch),
            web.get("/api/plans/{plan_id}", self.get_plan),
            web.put("/api/plans/{plan_id}", self.upload_plan),
            web.patch("/api/plans/{plan_id}", self.rename_plan),
            web.delete("/api/plans/{plan_id}", self.delete_plan),
            web.route("*", "/mcp", self.mcp.handle),
            web.static("/static", STATIC),
        ])
        return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    registry = Registry(Path(os.environ.get("HOME_DEVICES_DATA", "/data")) / "devices.json",
                        accept=(os.environ.get("HOME_DEVICES_ACCEPT") or "new").strip().lower())
    ha = HomeAssistant(os.environ.get("HOMEASSISTANT_URL", ""), os.environ.get("HOMEASSISTANT_TOKEN", ""),
                       on_scan=lambda cands: _announce(registry.observe("ha", cands)))
    wiz = Wiz(os.environ.get("HOME_DEVICES_WIZ_SUBNETS", ""),
              on_scan=lambda cands: _announce(registry.observe("wiz", cands)))
    cameras = Cameras(os.environ.get("HOME_DEVICES_CAMERAS_URL", ""),
                      on_scan=lambda cands: _announce(registry.observe("cam", cands)))
    app = App(registry, ha, os.environ.get("PROXY_SHARED_SECRET", ""),
              os.environ.get("HOME_STACK_DEFAULT_LOCALE", "en"),
              member_locales(os.environ.get("MEMBER_LOCALES", "")),
              os.environ.get("HOME_DEVICES_MCP_TOKEN", ""), wiz,
              people=member_people(os.environ.get("MEMBER_PEOPLE", "")))

    async def start_backends(_app):
        _app["ha_task"] = asyncio.create_task(ha.run())
        _app["wiz_task"] = asyncio.create_task(wiz.run())
        _app["cam_task"] = asyncio.create_task(cameras.run())
        _app["pair_task"] = asyncio.create_task(app.pairing_loop())

    async def stop_backends(_app):
        _app["ha_task"].cancel()
        _app["wiz_task"].cancel()
        _app["cam_task"].cancel()
        _app["pair_task"].cancel()
        app.pairing.save()

    webapp = app.build()
    webapp.on_startup.append(start_backends)
    webapp.on_cleanup.append(stop_backends)
    web.run_app(webapp, host="0.0.0.0", port=int(os.environ.get("HOME_DEVICES_PORT", "8080")),
                access_log=None)


def _announce(created: list[str]):
    if created:
        log.info("new devices: %s", ", ".join(created))

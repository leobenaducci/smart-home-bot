"""What an action on a device means, per backend. Pure, so it is tested whole.

A device is the household's; an action is what someone asked for (on, off,
brightness 40...). This module turns the pair into one backend call, or into a
refusal that says why -- never into a guess. Asking a sensor to turn on is an
error the assistant can read back, not a silent no-op.
"""
from __future__ import annotations

import difflib
import re
import unicodedata

ACTIONS = ("on", "off", "toggle", "brightness", "color", "temperature", "position",
           "target_temperature", "identify")

# The entity in a device that an action drives, most specific first. Sensors,
# buttons and cameras are not here: they report, they are not switched.
CONTROL_DOMAINS = ("light", "climate", "cover", "fan", "media_player", "vacuum",
                   "humidifier", "water_heater", "valve", "switch", "siren", "lock")

# What a room-wide action touches when nobody named a kind. Lights only: "turn
# off the kitchen" switching off a plug is how a fridge gets turned off.
ROOM_DEFAULT_KINDS = ("light",)

# Never driven from here. Unlocking a door because a model misheard is not a
# mistake to make possible; reading whether it is locked is fine.
REFUSED_DOMAINS = ("lock",)


class ActionError(ValueError):
    pass


def fold(text: str) -> str:
    return unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower().strip()


def control_entity(device: dict) -> tuple[str, str] | None:
    """(entity_id, domain) of the entity an action drives, or None."""
    ents = [e for r in device.get("routes", []) if r.get("backend") == "ha" and not r.get("missing")
            for e in r.get("entities", [])]
    for domain in CONTROL_DOMAINS:
        for e in ents:
            if e.get("domain") == domain:
                return e["entity_id"], domain
    return None


def preferred_route(device: dict) -> dict | None:
    """The route an action goes down. A WiZ device on the LAN beats any cloud
    copy of it: it answers in milliseconds and its state is the truth."""
    routes = [r for r in device.get("routes", []) if not r.get("missing")]
    for backend in ("wiz", "ha"):
        for r in routes:
            if r.get("backend") == backend and (backend != "ha" or control_entity(device)):
                return r
    return None


def wiz_mac(route: dict) -> str:
    return route["key"].split(":", 1)[1]


def capabilities(device: dict) -> list[str]:
    route = preferred_route(device)
    if route and route["backend"] == "wiz":
        domain = (route.get("entities") or [{}])[0].get("domain")
        if domain == "switch":
            return ["on", "off", "toggle"]
        if domain == "plug":
            return ["on", "off", "toggle", "identify"]
        return ["on", "off", "toggle", "brightness", "color", "temperature", "identify"]
    return ha_capabilities(device)


def ha_capabilities(device: dict) -> list[str]:
    found = control_entity(device)
    if not found:
        return []
    domain = found[1]
    if domain in REFUSED_DOMAINS:
        return []
    caps = ["on", "off", "toggle"]
    if domain == "light":
        caps += ["brightness", "color", "temperature"]
    elif domain == "cover":
        caps += ["position"]
    elif domain == "fan":
        caps += ["brightness"]
    elif domain in ("climate", "water_heater", "humidifier"):
        caps += ["target_temperature"]
    return caps


def _pct(value) -> int:
    try:
        v = round(float(value))
    except (TypeError, ValueError):
        raise ActionError("value must be a number from 0 to 100") from None
    if not 0 <= v <= 100:
        raise ActionError("value must be from 0 to 100")
    return v


def plan(device: dict, action: str, value=None, rgb=None) -> tuple[str, str, str, dict]:
    """(domain, service, entity_id, data) for Home Assistant's call_service."""
    if action not in ACTIONS:
        raise ActionError(f"action is one of {', '.join(ACTIONS)}")
    found = control_entity(device)
    name = device.get("name") or device.get("id")
    if not found:
        raise ActionError(f"{name} cannot be controlled (it only reports)")
    entity, domain = found
    if domain in REFUSED_DOMAINS:
        raise ActionError(f"{name} is a lock; locks are not operated from here")
    if action not in ha_capabilities(device):
        raise ActionError(f"{name} cannot do '{action}'; it can: {', '.join(ha_capabilities(device))}")

    if domain == "cover":
        service = {"on": "open_cover", "off": "close_cover", "toggle": "toggle",
                   "position": "set_cover_position"}[action]
        return domain, service, entity, ({"position": _pct(value)} if action == "position" else {})
    if domain == "vacuum":
        service = {"on": "start", "off": "return_to_base", "toggle": "start_pause"}[action]
        return domain, service, entity, {}
    if domain == "valve":
        service = {"on": "open_valve", "off": "close_valve", "toggle": "toggle"}[action]
        return domain, service, entity, {}
    if action in ("on", "off", "toggle"):
        return domain, {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}[action], entity, {}
    if action == "brightness":
        pct = _pct(value)
        if domain == "fan":
            return domain, "set_percentage", entity, {"percentage": pct}
        if pct == 0:
            return domain, "turn_off", entity, {}
        return domain, "turn_on", entity, {"brightness_pct": pct}
    if action == "color":
        if not (isinstance(rgb, (list, tuple)) and len(rgb) == 3 and
                all(isinstance(c, (int, float)) and 0 <= c <= 255 for c in rgb)):
            raise ActionError("color needs rgb: three numbers from 0 to 255")
        return domain, "turn_on", entity, {"rgb_color": [int(c) for c in rgb]}
    if action == "temperature":
        try:
            kelvin = int(float(value))
        except (TypeError, ValueError):
            raise ActionError("temperature is a colour temperature in kelvin, 2000-6500") from None
        if not 1500 <= kelvin <= 9000:
            raise ActionError("temperature is a colour temperature in kelvin, 2000-6500")
        return domain, "turn_on", entity, {"color_temp_kelvin": kelvin}
    # target_temperature
    try:
        degrees = float(value)
    except (TypeError, ValueError):
        raise ActionError("target_temperature needs a number of degrees") from None
    if not 5 <= degrees <= 35:
        raise ActionError("target_temperature must be from 5 to 35 degrees")
    return domain, "set_temperature", entity, {"temperature": degrees}


# --- what a person types ------------------------------------------------
#
# A request names a device the way people talk -- "the office light", "la
# lámpara de Paula", "luz cocina" -- not the way a registry spells it. These
# tables match what a person typed, so they carry both languages and gain
# entries rather than lose them. Each word maps to the form a household is
# likely to have stored; a word not here is compared as it is.
WORDS = {
    "office": "oficina", "study": "oficina", "kitchen": "cocina", "bedroom": "dormitorio",
    "pieza": "dormitorio", "habitacion": "dormitorio", "cuarto": "dormitorio",
    "bathroom": "bano", "toilet": "bano", "lounge": "living", "sala": "living", "estar": "living",
    "dining": "comedor", "garden": "jardin", "yard": "patio", "garage": "garaje",
    "cochera": "garaje", "hallway": "pasillo", "hall": "pasillo", "corridor": "pasillo",
    "entrance": "entrada", "laundry": "lavadero", "terrace": "terraza", "balcony": "balcon",
    "upstairs": "arriba", "downstairs": "abajo",
    "light": "luz", "lights": "luz", "luces": "luz", "lamp": "lampara", "lamps": "lampara",
    "lamparas": "lampara", "bulb": "ampolleta", "fan": "ventilador", "plug": "enchufe",
    "socket": "enchufe", "tv": "tele", "television": "tele", "televisor": "tele",
}
# Words that say nothing about which device: articles, "room", possessives.
FILLER = {"de", "del", "la", "el", "los", "las", "lo", "the", "of", "in", "en", "a", "al",
          "my", "mi", "mis", "y", "and", "room", "s"}
# The words a kind answers to, so "the office light" finds the one light in the
# office whatever it is called.
KIND_WORDS = {"light": {"luz", "lampara", "ampolleta", "foco"}, "switch": {"enchufe"},
              "plug": {"enchufe"}, "fan": {"ventilador"}, "media": {"tele"}}


def words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", fold(text).replace("'s", "")):
        w = WORDS.get(w, w)
        if w not in FILLER:
            out.append(w)
    return out


def _same_word(a: str, b: str) -> bool:
    """Equal, a plural or a prefix of four letters or more ("lamp" for
    "lampara" already went through WORDS), or one slip of the finger in a word
    long enough to have one."""
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 4 and long_.startswith(short):
        return True
    if len(short) >= 5 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.84:
        return True
    return False


def _covers(asked: list[str], have: set[str]) -> bool:
    return bool(asked) and all(any(_same_word(w, h) for h in have) for w in asked)


def candidates(devices: list[dict], name: str) -> list[dict]:
    """Every device *name* could mean, as people say it -- accents and case
    ignored. Exact id, name or alias first; then a name containing what was
    asked; then the words: every word asked has to be in the device's name,
    aliases, room or kind ("office light" -> "Luz de Oficina" in Oficina),
    translated and forgiving of a typo, and a device that the name alone
    covers beats one that needed its room. `set` wants one of these and `find`
    lists them all, so the two can never disagree about what a name means."""
    want = fold(name)
    if not want:
        return []
    exact = [d for d in devices if want in {fold(d["id"]), fold(d["name"]), *map(fold, d.get("aliases", []))}]
    if exact:
        return exact
    pool = [d for d in devices if want in fold(d["name"]) or
            any(want in fold(a) for a in d.get("aliases", []))]
    if pool:
        return pool
    asked = words(name)
    by_name, by_place = [], []
    for d in devices:
        own = set(words(d["name"])).union(*(words(a) for a in d.get("aliases", [])))
        if _covers(asked, own):
            by_name.append(d)
        elif _covers(asked, own | set(words(d.get("room") or "")) | KIND_WORDS.get(d.get("kind"), set())):
            by_place.append(d)
    return by_name or by_place


def resolve(devices: list[dict], name: str) -> dict:
    """One device for *name* (see `candidates`), or an error listing the
    candidates. Only devices someone accepted. Never a guess between equals."""
    return resolve_in([d for d in devices if d.get("status") == "active"], name)


def resolve_in(pool: list[dict], name: str) -> dict:
    """`resolve` over a given pool. A device's id is exact and always wins: two
    devices may share a name (a light and a camera both called "Living",
    2026-12-04) and the id is the only way to say which one."""
    if not fold(name):
        raise ActionError("name a device")
    by_id = [d for d in pool if d.get("id") == str(name).strip()]
    if len(by_id) == 1:
        return by_id[0]
    hits = candidates(pool, name)
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ActionError(f"no device called '{name}'. Call find to see the names.")
    names = ", ".join(f"{d['name']} ({d.get('kind', '')}, {d['room'] or 'no room'}, id {d['id']})"
                      for d in hits[:10])
    raise ActionError(f"'{name}' matches several devices: {names}. Give the id as `device`.")


def match_room(devices: list[dict], room: str) -> str:
    """The room as the registry spells it, for what someone typed ("Office",
    "the kitchen", "living room"), or an error naming the rooms there are."""
    rooms = {fold(d["room"]): d["room"] for d in devices if d.get("room")}
    want = fold(room)
    if want in rooms:
        return rooms[want]
    asked = words(room)
    hits = [r for f, r in rooms.items() if asked and _covers(asked, set(words(r)))]
    if len(hits) > 1:
        # "la oficina" is Oficina, not also Baño Oficina: a room that is
        # exactly the words asked beats one that only contains them.
        exact = [r for r in hits if set(words(r)) == set(asked)]
        if len(exact) == 1:
            return exact[0]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise ActionError(f"'{room}' could be several rooms: {', '.join(sorted(hits))}")
    raise ActionError(f"no room called '{room}'. Rooms: {', '.join(sorted(rooms.values()))}")


def in_room(devices: list[dict], room: str, kind: str | None = None,
            rooms: list[dict] | None = None) -> list[dict]:
    """The devices of `kind` in `room`. `rooms` are every room a person may
    name (the plans' too), when there is more to choose from than the rooms
    the devices are in."""
    want = fold(match_room(rooms if rooms is not None else devices, room))
    kinds = (kind,) if kind else ROOM_DEFAULT_KINDS
    return [d for d in devices if d.get("status") == "active" and fold(d["room"]) == want
            and d.get("kind") in kinds and not d.get("missing")]


def plan_wiz(device: dict, action: str, value=None, rgb=None, is_on: bool | None = None) -> dict:
    """The setPilot params for one action on a WiZ device."""
    name = device.get("name") or device.get("id")
    if action not in ACTIONS:
        raise ActionError(f"action is one of {', '.join(ACTIONS)}")
    if action not in capabilities(device):
        raise ActionError(f"{name} cannot do '{action}'; it can: {', '.join(capabilities(device))}")
    if action == "on":
        return {"state": True}
    if action == "off":
        return {"state": False}
    if action == "toggle":
        return {"state": not is_on}
    if action == "brightness":
        pct = _pct(value)
        # WiZ refuses dimming under 10; 0 means off, as it does for HA lights.
        return {"state": False} if pct == 0 else {"state": True, "dimming": max(10, pct)}
    if action == "color":
        if not (isinstance(rgb, (list, tuple)) and len(rgb) == 3 and
                all(isinstance(c, (int, float)) and 0 <= c <= 255 for c in rgb)):
            raise ActionError("color needs rgb: three numbers from 0 to 255")
        return {"state": True, "r": int(rgb[0]), "g": int(rgb[1]), "b": int(rgb[2])}
    if action == "temperature":
        try:
            kelvin = int(float(value))
        except (TypeError, ValueError):
            raise ActionError("temperature is a colour temperature in kelvin, 2200-6500") from None
        if not 1500 <= kelvin <= 9000:
            raise ActionError("temperature is a colour temperature in kelvin, 2200-6500")
        return {"state": True, "temp": min(6500, max(2200, kelvin))}
    raise ActionError(f"'{action}' is not a single WiZ command")


def wiz_restore(pilot: dict) -> dict:
    """setPilot params that put a bulb back as its getPilot said it was: off,
    or on at the same brightness and the same scene, white or colour."""
    if not pilot.get("state"):
        return {"state": False}
    out = {"state": True}
    if pilot.get("dimming"):
        out["dimming"] = int(pilot["dimming"])
    if pilot.get("sceneId"):
        out["sceneId"] = int(pilot["sceneId"])
        if pilot.get("speed"):
            out["speed"] = int(pilot["speed"])
    elif pilot.get("temp"):
        out["temp"] = int(pilot["temp"])
    elif all(pilot.get(c) is not None for c in ("r", "g", "b")):
        out.update(r=int(pilot["r"]), g=int(pilot["g"]), b=int(pilot["b"]))
    return out

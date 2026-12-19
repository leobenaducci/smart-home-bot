"""Rooms from what a phone hears, and tags (locate.py)."""
import asyncio

from aiohttp.test_utils import TestClient, TestServer

from home_devices.locate import Locator, signature
from home_devices.registry import Candidate, Registry
from home_devices.web import App
from test_web import SECRET, headers

TV = "a0:b1:00:00:00:01"      # in the living room
BULB = "a0:b1:00:00:00:02"    # in the office
AP = "b0:c1:00:00:00:09"      # the neighbours' Wi-Fi, heard everywhere
CAT = "b0:c1:00:00:00:77"


def scan(tv, bulb, ap=-70, extra=()):
    ble = [{"addr": TV, "rssi": tv}, {"addr": BULB, "rssi": bulb}] + list(extra)
    return {"ble": ble, "wifi": [{"bssid": AP, "rssi": ap}]}


def test_a_signature_keys_by_address_and_by_ibeacon_identity_and_drops_noise():
    s = signature({"ble": [{"addr": TV.upper(), "rssi": -60}, {"addr": "x", "rssi": -50},
                           {"addr": "c0:00:00:00:00:01", "rssi": -60,
                            "ibeacon": {"uuid": "E2C56DB5-DFFB-48D2-B060-D0F5A71096E0", "major": 1, "minor": 2}},
                           {"addr": BULB, "rssi": -99}],
                   "wifi": [{"bssid": AP, "rssi": -70}]})
    assert s == {f"ble:{TV}": -60.0, "ibeacon:e2c56db5-dffb-48d2-b060-d0f5a71096e0:1:2": -60.0, f"wifi:{AP}": -70.0}


def test_calibrated_rooms_are_told_apart_and_a_stray_phone_changes_nothing(tmp_path):
    loc = Locator(tmp_path / "locate.json")
    for tv, bulb in ((-45, -85), (-50, -82), (-48, -88)):
        loc.add_fingerprint("Living", scan(tv, bulb))
    for tv, bulb in ((-84, -48), (-80, -52), (-86, -45)):
        loc.add_fingerprint("Oficina", scan(tv, bulb))
    stray = [{"addr": "d0:00:00:00:00:99", "rssi": -40}]          # somebody's phone walking past
    here = loc.locate(scan(-47, -86, extra=stray))
    assert here["room"] == "Living" and here["confidence"] == "high", here
    assert loc.locate(scan(-82, -50))["room"] == "Oficina"
    middle = loc.locate(scan(-66, -66))
    assert middle["confidence"] in ("low", "medium"), middle
    # survives a restart
    assert Locator(tmp_path / "locate.json").rooms() == {"Living": 3, "Oficina": 3}


def test_nothing_calibrated_says_so_and_a_near_empty_scan_is_refused(tmp_path):
    loc = Locator(tmp_path / "locate.json")
    assert loc.locate(scan(-50, -80))["room"] is None
    try:
        loc.add_fingerprint("Living", {"ble": [{"addr": TV, "rssi": -50}]})
        assert False, "one transmitter is not a fingerprint"
    except ValueError:
        pass


def test_a_tag_is_recorded_with_the_room_the_phone_is_in(tmp_path):
    loc = Locator(tmp_path / "locate.json")
    for _ in range(3):
        loc.add_fingerprint("Living", scan(-45, -85))
        loc.add_fingerprint("Oficina", scan(-85, -45))
    tag = loc.add_tag("Michi", f"ble:{CAT}")
    out = loc.locate(scan(-46, -84, extra=[{"addr": CAT, "rssi": -70}]), by="999000111")
    assert out["tags"][0]["name"] == "Michi" and out["tags"][0]["room"] == "Living"
    assert loc.tags()[0]["last"]["room"] == "Living"
    for bad in ("", "michi", "ble:zz"):
        try:
            loc.add_tag("x", bad); assert False, bad
        except ValueError:
            pass
    assert loc.remove_tag(tag["id"]) and loc.tags() == []


def test_the_api_learns_rooms_the_plan_knows_and_locates(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [Candidate(key="ha:device:a1", backend="ha", name="Oficina Tomi", kind="light")])
    reg.update("oficina-tomi", {"status": "active", "room": "Oficina"})
    app = App(reg, None, SECRET, "es", {})

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            assert (await c.get("/api/locate")).status == 401
            st = await (await c.get("/api/locate", headers=headers())).json()
            assert "Oficina" in st["rooms"]
            bad = await c.post("/api/locate/fingerprints", json={"room": "Marte", "scan": scan(-50, -60)}, headers=headers())
            assert bad.status == 400
            for _ in range(3):
                r = await c.post("/api/locate/fingerprints", json={"room": "Oficina", "scan": scan(-85, -45)}, headers=headers())
                assert r.status == 200
            got = await (await c.post("/api/locate", json={"scan": scan(-84, -47)}, headers=headers())).json()
            assert got["room"] == "Oficina", got
            t = await c.post("/api/locate/tags", json={"name": "Michi", "key": f"ble:{CAT}"}, headers=headers())
            assert (await t.json())["tag"]["name"] == "Michi"
    asyncio.run(go())


def test_wifi_results_older_than_the_listen_are_somewhere_else():
    # Android's throttled scan returns the previous room's results; the app
    # says how old each one is.
    scan = {"ms": 3500, "ble": [{"addr": TV, "rssi": -60}],
            "wifi": [{"bssid": AP, "rssi": -70, "age_ms": 1200},
                     {"bssid": "b0:c1:00:00:00:0a", "rssi": -60, "age_ms": 31000}]}
    s = signature(scan)
    assert f"wifi:{AP}" in s and "wifi:b0:c1:00:00:00:0a" not in s
    # an older app that does not say is taken as it is
    assert "wifi:b0:c1:00:00:00:0a" in signature({"wifi": [{"bssid": "b0:c1:00:00:00:0a", "rssi": -60}]})


def test_a_listen_without_wifi_is_compared_on_bluetooth_alone():
    from home_devices.locate import distance
    room = {f"ble:{TV}": -50.0, f"wifi:{AP}": -60.0}
    no_wifi = {f"ble:{TV}": -50.0}
    assert distance(no_wifi, room, set(room)) == 0.0


def _house(seed=7):
    """Three neighbouring rooms, six fixed transmitters, readings that wobble
    as you walk -- by more than the difference between two of the rooms."""
    import random
    rnd = random.Random(seed)
    tx = [f"a0:b1:00:00:01:0{i}" for i in range(6)]
    level = {"Oficina": [-50, -65, -80, -88, -70, -92],
             "Bodega":  [-60, -58, -78, -86, -72, -90],
             "Living":  [-85, -82, -55, -60, -75, -70]}

    def walk(room, n=10):
        out = []
        for _ in range(n):
            ble = [{"addr": a, "rssi": round(v + rnd.gauss(0, 7))}
                   for a, v in zip(tx, level[room]) if v + rnd.gauss(0, 7) > -93]
            out.append({"ble": ble})
        return out
    return walk


def test_walks_are_graded_by_leaving_a_whole_walk_out(tmp_path):
    walk = _house()
    loc = Locator(tmp_path / "locate.json")
    for room in ("Oficina", "Bodega", "Living"):
        for w in range(3):
            for scan in walk(room):
                loc.add_fingerprint(room, scan, walk=f"{room}-{w}")
    loc.add_fingerprint("Cocina", walk("Living", 1)[0], walk="only-one")
    q = loc.quality()
    assert q["rooms"]["Oficina"]["walks"] == 3 and q["rooms"]["Oficina"]["samples"] == 30
    assert q["rooms"]["Cocina"]["accuracy"] is None          # one walk cannot be graded
    assert q["tested"] == 90
    # The table copes with the spread at least as well as the nearest match,
    # and is what locate() then uses.
    assert q["accuracy"]["table"] >= q["accuracy"]["knn"] and q["method"] == "table"
    assert q["accuracy"]["table"] >= 0.8
    out = loc.locate(walk("Living", 1)[0], record=False)
    assert out["room"] == "Living" and out["method"] == "table"


def test_the_table_ignores_a_transmitter_heard_once():
    from home_devices.locate import build_table
    fps = [{"room": "A", "sig": {"ble:a0:b1:00:00:00:01": -50.0, "ble:a0:b1:00:00:00:99": -40.0}},
           {"room": "A", "sig": {"ble:a0:b1:00:00:00:01": -52.0}}]
    assert build_table(fps)["useful"] == {"ble:a0:b1:00:00:00:01"}


def test_the_quality_is_recomputed_only_when_the_fingerprints_change(tmp_path):
    walk = _house()
    loc = Locator(tmp_path / "locate.json")
    for room in ("Oficina", "Living"):
        for w in range(2):
            for scan in walk(room, 3):
                loc.add_fingerprint(room, scan, walk=f"{room}-{w}")
    first = loc.quality()
    assert loc.quality() is first
    loc.add_fingerprint("Oficina", walk("Oficina", 1)[0], walk="Oficina-9")
    assert loc.quality() is not first


def test_a_stale_or_broken_fix_is_no_fix():
    from home_devices.locate import gps_of
    assert gps_of({"gps": {"lat": -33.4, "lon": -70.6, "acc": 6.0, "age_ms": 900}}) == [-33.4, -70.6, 6.0]
    assert gps_of({"gps": {"lat": -33.4, "lon": -70.6, "acc": 6.0, "age_ms": 60_000}}) is None
    assert gps_of({"gps": {"lat": "x", "lon": -70.6, "acc": 6.0}}) is None
    assert gps_of({}) is None


def _yard(seed=3):
    """A patio and the living room beside it: nearly the same Bluetooth, but
    the patio has open sky. Invented coordinates."""
    import random
    rnd = random.Random(seed)
    tx = [f"a0:b1:00:00:02:0{i}" for i in range(4)]
    level = {"Patio": [-62, -70, -75, -80], "Living": [-60, -68, -77, -82]}
    where = {"Patio": (-33.40000, -70.60000), "Living": (-33.40008, -70.60002)}

    def walk(room, n=10, gps=True):
        out = []
        for _ in range(n):
            scan = {"ble": [{"addr": a, "rssi": round(v + rnd.gauss(0, 6))} for a, v in zip(tx, level[room])]}
            if gps:
                lat, lon = where[room]
                acc = rnd.uniform(4, 9) if room == "Patio" else rnd.uniform(18, 45)
                err = (acc if room == "Patio" else 6) / 111_320.0
                scan["gps"] = {"lat": lat + rnd.gauss(0, err), "lon": lon + rnd.gauss(0, err),
                               "acc": acc, "age_ms": 500}
            out.append(scan)
        return out
    return walk


def test_open_sky_tells_the_patio_from_the_room_beside_it(tmp_path):
    def accuracy(gps):
        walk = _yard()
        loc = Locator(tmp_path / f"l{gps}.json")
        for room in ("Patio", "Living"):
            for w in range(3):
                for scan in walk(room, gps=gps):
                    loc.add_fingerprint(room, scan, walk=f"{room}-{w}")
        return loc.quality()["accuracy"]["table"]
    without, with_gps = accuracy(False), accuracy(True)
    assert with_gps >= 0.9 and with_gps > without


def test_a_patio_listen_with_little_bluetooth_still_counts_when_the_fix_is_good(tmp_path):
    loc = Locator(tmp_path / "locate.json")
    loc.add_fingerprint("Patio", {"ble": [], "gps": {"lat": -33.4, "lon": -70.6, "acc": 5.0, "age_ms": 100}})
    assert loc.rooms() == {"Patio": 1}


# --- the household's phones on the plan --------------------------------------------

def test_a_placed_phone_is_kept_per_person_and_only_an_admin_sees_everyone(tmp_path):
    from home_devices.web import member_people
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [Candidate(key="ha:device:a1", backend="ha", name="Oficina Tomi", kind="light")])
    reg.update("oficina-tomi", {"status": "active", "room": "Oficina"})
    people = member_people("999000111:a:Tomi,999000222:m:Mora,999000333:m:Pili")
    assert people["999000111"] == {"name": "Tomi", "admin": True}
    app = App(reg, None, SECRET, "es", {}, people=people)
    for _ in range(3):
        app.locator.add_fingerprint("Oficina", scan(-85, -45))
        app.locator.add_fingerprint("Living", scan(-45, -85))
    app.locator.locate(scan(-84, -47), by="999000222")                    # Mora, in the office
    app.locator.locate(scan(-46, -84), by="999000111")                    # Tomi, in the living
    app.locator.locate(scan(-46, -84), by="999000333", record=False)      # a calibration check: not kept

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            admin = await (await c.get("/api/people", headers=headers("999000111"))).json()
            assert [(p["name"], p["room"], p["me"]) for p in admin["people"]] == \
                [("Tomi", "Living", True), ("Mora", "Oficina", False)]
            member = await (await c.get("/api/people", headers=headers("999000222"))).json()
            assert [(p["name"], p["room"]) for p in member["people"]] == [("Mora", "Oficina")]
            nobody = await (await c.get("/api/people", headers=headers("999000333"))).json()
            assert nobody["people"] == []
    asyncio.run(go())


def test_an_old_placement_is_not_shown(tmp_path):
    loc = Locator(tmp_path / "locate.json")
    loc.doc["people"] = {"999000111": {"room": "Living", "confidence": "high", "at": 0}}
    assert loc.people() == {}



def _two_rooms(tmp_path):
    loc = Locator(tmp_path / "locate.json")
    for tv, bulb in ((-45, -85), (-50, -82), (-48, -88)):
        loc.add_fingerprint("Living", scan(tv, bulb))
    for tv, bulb in ((-84, -48), (-80, -52), (-86, -45)):
        loc.add_fingerprint("Oficina", scan(tv, bulb))
    return loc


def _ranked_low(monkeypatch):
    # A real house's low: the rooms disagree, but the scan is of this house.
    import home_devices.locate as L
    low = ([("Oficina", 0.45), ("Living", 0.4)], "low")
    monkeypatch.setattr(L, "table_rank", lambda *a, **k: low)
    monkeypatch.setattr(L, "knn_rank", lambda *a, **k: low)


def test_a_low_confidence_placement_is_kept_as_the_last_seen_room(tmp_path, monkeypatch):
    # Keeping only high/medium left a days-old room standing in for a morning
    # of low-confidence answers (2026-12-19). A placement carries its confidence.
    loc = _two_rooms(tmp_path)
    _ranked_low(monkeypatch)
    loc.doc["people"]["999000111"] = {"room": "Quincho", "confidence": "medium", "at": 0}
    out = loc.locate(scan(-66, -66), by="999000111")
    assert out["confidence"] == "low" and out["match"] == "room", out
    kept = loc.doc["people"]["999000111"]
    assert kept["room"] == out["room"] and kept["confidence"] == "low" and kept["at"] > 0, kept
    # A calibration's check is still not a sighting.
    loc.locate(scan(-82, -50), by="999000222", record=False)
    assert "999000222" not in loc.doc["people"]


def test_a_low_listen_does_not_replace_a_recent_good_placement(tmp_path, monkeypatch):
    loc = _two_rooms(tmp_path)
    assert loc.locate(scan(-47, -86), by="999000111")["confidence"] == "high"
    _ranked_low(monkeypatch)
    loc.locate(scan(-66, -66), by="999000111")                     # a locked phone's thin listen
    assert loc.doc["people"]["999000111"]["room"] == "Living"
    assert loc.doc["people"]["999000111"]["confidence"] == "high"
    # Once it is old, a low one is the newest evidence and replaces it.
    loc.doc["people"]["999000111"]["at"] -= 3600
    loc.locate(scan(-66, -66), by="999000111")
    assert loc.doc["people"]["999000111"]["confidence"] == "low"


def test_a_scan_like_no_room_is_shown_low_but_never_kept(tmp_path):
    # Somewhere else entirely: none of the house's transmitters, only strangers.
    loc = _two_rooms(tmp_path)
    away = {"ble": [{"addr": "d0:00:00:00:00:%02x" % i, "rssi": -50} for i in range(6)],
            "wifi": [{"bssid": "d0:00:00:00:01:%02x" % i, "rssi": -60} for i in range(6)]}
    out = loc.locate(away, by="999000111")
    assert out["match"] == "none" and out["confidence"] == "low", out
    assert "999000111" not in loc.doc["people"]


def test_one_known_transmitter_is_still_a_low_answer(tmp_path):
    # A locked phone with Bluetooth off may hear only the house's router: that
    # is a weak answer, not "nowhere", and the person asked for one.
    loc = _two_rooms(tmp_path)
    out = loc.locate({"wifi": [{"bssid": AP, "rssi": -70}]}, by="999000111")
    assert out["room"] and out["match"] == "room", out

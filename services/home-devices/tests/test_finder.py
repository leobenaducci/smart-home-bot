"""Finding a phone: the signed search, placing a listen, triangulating the beacon."""
import asyncio
import math
import random
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from home_devices import finder
from home_devices.floorplan import PlanStore
from home_devices.registry import Registry
from home_devices.web import App, member_people
from test_floorplan import SKETCH
from test_web import SECRET, headers

TV, BULB, AP = "a0:b1:00:00:00:01", "a0:b1:00:00:00:02", "b0:c1:00:00:00:09"


def house(tmp_path):
    """Cocina (0-4 m) and Living (4-10 m), a TV loud in the living and a lamp loud in the kitchen."""
    store = PlanStore(tmp_path / "plans")
    store.save_sketch(SKETCH, "Casa")
    app = App(Registry(tmp_path / "devices.json"), None, SECRET, "es", {}, plans=store,
              people=member_people("999000111:a:Tomi,999000222:m:Mora,999000333:m:Pili"))
    for _ in range(3):
        app.locator.add_fingerprint("Cocina", {"ble": [{"addr": TV, "rssi": -85}, {"addr": BULB, "rssi": -45}],
                                               "wifi": [{"bssid": AP, "rssi": -70}]})
        app.locator.add_fingerprint("Living", {"ble": [{"addr": TV, "rssi": -45}, {"addr": BULB, "rssi": -85}],
                                               "wifi": [{"bssid": AP, "rssi": -70}]})
    return app


def test_a_search_is_signed_and_ends():
    tok = finder.token(SECRET, "999000222", "999000111", time.time() + 60, 77)
    assert finder.read_token(SECRET, tok)["minor"] == 77
    with pytest.raises(ValueError):
        finder.read_token("another-secret", tok)
    with pytest.raises(ValueError):
        finder.read_token(SECRET, tok.replace(".", "x.", 1))
    with pytest.raises(ValueError):
        finder.read_token(SECRET, finder.token(SECRET, "a", "b", time.time() - 1, 1))


def test_transmitters_are_where_they_are_loudest_and_a_listen_stays_in_its_room(tmp_path):
    app = house(tmp_path)
    a = app.anchors()
    plan = app.plans.docs()[0]
    rooms = {r["name"]: r for r in plan["rooms"]}
    assert abs(a[f"ble:{TV}"][1] - rooms["Living"]["x"]) < 0.5
    assert abs(a[f"ble:{BULB}"][1] - rooms["Cocina"]["x"]) < 0.5
    spot = finder.place({f"ble:{TV}": -50, f"ble:{BULB}": -80}, "Cocina", app.plans.docs(), a)
    assert 0 < spot["x"] < 4                       # pulled toward the TV, never through the wall
    assert spot["x"] > rooms["Cocina"]["x"]


def test_triangulation_finds_the_beacon_from_a_walk():
    plan = {"id": "p", "bounds": [0, 0, 12, 8], "rooms": [], "sketch": {"rooms": []}}
    random.seed(1)
    tx, ty = 7.5, 3.0
    walk = [(1, 1), (4, 6), (10, 7), (11, 1), (6, 4.5), (2, 4)]
    samples = [{"plan": "p", "x": x, "y": y,
                "rssi": finder.TX_1M - 10 * finder.PATH_N * math.log10(math.hypot(x - tx, y - ty)) + random.gauss(0, 2)}
               for x, y in walk]
    got = finder.triangulate(samples, plan)
    assert math.hypot(got["x"] - tx, got["y"] - ty) < 1.5 and got["samples"] == 6
    assert finder.triangulate(samples[:2], plan) is None                  # too few
    still = [{**s, "x": 1, "y": 1} for s in samples]
    assert finder.triangulate(still, plan) is None                        # standing still says nothing


def test_only_the_two_phones_take_part_and_the_finder_sees_both(tmp_path):
    app = house(tmp_path)
    tok = finder.token(SECRET, "999000222", "999000111", time.time() + 60, 31)
    living = {"ble": [{"addr": TV, "rssi": -46}, {"addr": BULB, "rssi": -84}], "wifi": [{"bssid": AP, "rssi": -70}]}
    kitchen = {"ble": [{"addr": TV, "rssi": -84}, {"addr": BULB, "rssi": -46}], "wifi": [{"bssid": AP, "rssi": -70}]}

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            r = await c.post(f"/api/find/{tok}/target", json={"scan": living}, headers=headers("999000111"))
            assert r.status == 403                                        # the finder is not the phone
            r = await c.post(f"/api/find/{tok}/target", json={"scan": living}, headers=headers("999000222"))
            assert (await r.json())["placed"]
            assert (await c.get(f"/api/find/{tok}", headers=headers("999000333"))).status == 403
            r = await c.post(f"/api/find/{tok}/finder", json={"scan": kitchen, "beacon_rssi": -72},
                             headers=headers("999000111"))
            view = await r.json()
            assert view["target"]["name"] == "Mora" and view["target"]["room"] == "Living"
            assert view["finder"]["room"] == "Cocina" and view["beacon"]["minor"] == 31
            assert view["samples"] == 1 and view["estimate"] is None
            gone = finder.token(SECRET, "999000222", "999000111", time.time() - 5, 31)
            assert (await c.get(f"/api/find/{gone}", headers=headers("999000111"))).status == 410
    asyncio.run(go())


def test_a_map_on_an_older_search_follows_the_phone_and_its_current_beacon(tmp_path):
    """2026-12-06: Alfred started three searches for one phone; the phone
    followed the newest, the map the first -- one listen, and a meter waiting
    for a beacon id the phone no longer sent."""
    app = house(tmp_path)
    old = finder.token(SECRET, "999000222", "999000111", time.time() + 290, 256)
    new = finder.token(SECRET, "999000222", "999000111", time.time() + 295, 45620)
    living = {"ble": [{"addr": TV, "rssi": -46}, {"addr": BULB, "rssi": -84}], "wifi": [{"bssid": AP, "rssi": -70}]}

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            await c.get(f"/api/find/{old}", headers=headers("999000111"))          # the map opens on the first
            r = await c.post(f"/api/find/{new}/target", json={"scan": living}, headers=headers("999000222"))
            assert (await r.json())["placed"]
            view = await (await c.get(f"/api/find/{old}", headers=headers("999000111"))).json()
            assert view["target"]["room"] == "Living"
            assert view["beacon"]["minor"] == 45620
    asyncio.run(go())


def test_a_phone_that_cannot_place_itself_still_says_where_it_was_last(tmp_path):
    """2026-12-06: A locked phone answered every listen with almost
    nothing; Alfred told the person looking only that it "does not answer", though the house
    had placed it in the office an hour earlier."""
    app = house(tmp_path)
    app.locator.doc["people"]["999000222"] = {"room": "Living", "confidence": "high", "at": time.time() - 3600}
    tok = finder.token(SECRET, "999000222", "999000111", time.time() + 60, 9)

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            r = await c.post(f"/api/find/{tok}/target", json={"scan": {"ble": [], "wifi": [], "bt": "on"}},
                             headers=headers("999000222"))
            assert not (await r.json())["placed"]
            view = await (await c.get(f"/api/find/{tok}", headers=headers("999000111"))).json()
            assert "room" not in view["target"]
            assert view["target"]["last_seen"]["room"] == "Living" and view["target"]["last_seen"]["age_s"] >= 3600
    asyncio.run(go())


# --- direction ----------------------------------------------------------------

def _walk(target_xy, legs, value, t0=1000.0):
    """A finder walking legs of (heading, steps) from the origin, one reading a
    step; `value(x, y)` is what it reads there."""
    import math
    x = y = 0.0
    out, t = [], t0
    for heading, steps in legs:
        for _ in range(steps):
            h = math.radians(heading)
            x, y = x + math.sin(h), y + math.cos(h)
            t += 3
            out.append({"at": t, "heading": heading, **value(x, y)})
    return out, t


def _bearing_error(a, b):
    d = abs(a - b) % 360
    return min(d, 360 - d)


def test_likeness_is_high_side_by_side_and_low_apart():
    here = {"ble:a": -50, "ble:b": -70, "wifi:c": -60, "ble:d": -85}
    beside = {"ble:a": -53, "ble:b": -68, "wifi:c": -62}
    across = {"ble:x": -50, "ble:y": -60, "wifi:c": -88}
    near = finder.likeness(here, beside)["score"]
    far = finder.likeness(here, across)["score"]
    assert near > 0.6 > 0.2 > far
    # The lost phone's own beacon is not evidence of where the finder is.
    assert finder.likeness({"ibeacon:u:1:2": -40}, {}, ignore="ibeacon:u") is None


def test_an_l_shaped_walk_points_at_the_beacon():
    import math
    tx, ty = 6.0, 8.0                                   # north-north-east of the start
    def beacon(x, y):
        d = max(0.5, math.hypot(tx - x, ty - y))
        return {"rssi": -59 - 23 * math.log10(d)}
    trail, now = _walk((tx, ty), [(90, 4), (0, 4)], beacon)        # east, then north
    got = finder.walk_direction(trail, now)
    assert got and got["source"] == "beacon"
    here_x, here_y = 4.0, 4.0
    want = math.degrees(math.atan2(tx - here_x, ty - here_y)) % 360
    assert _bearing_error(got["bearing"], want) < 35, (got, want)


def test_likeness_alone_points_the_way_when_the_beacon_is_out_of_range():
    import math
    tx, ty = -10.0, 5.0                                  # west-north-west
    def like(x, y):
        return {"like": max(0.0, 1 - math.hypot(tx - x, ty - y) / 25)}
    trail, now = _walk((tx, ty), [(0, 3), (270, 3)], like)
    got = finder.walk_direction(trail, now)
    assert got and got["source"] == "likeness"
    want = math.degrees(math.atan2(tx - (-3.0), ty - 3.0)) % 360
    assert _bearing_error(got["bearing"], want) < 35, (got, want)


def test_a_straight_walk_away_says_turn_around():
    import math
    trail, now = _walk(None, [(0, 6)], lambda x, y: {"rssi": -60 - 23 * math.log10(1 + math.hypot(x, y + 3))})
    got = finder.walk_direction(trail, now)
    assert got and got.get("line") and _bearing_error(got["bearing"], 180) < 5


def test_no_arrow_from_standing_still_or_too_few_readings():
    flat, now = _walk(None, [(90, 3), (0, 3)], lambda x, y: {"rssi": -70})
    assert finder.walk_direction(flat, now) is None
    few, now = _walk(None, [(0, 3)], lambda x, y: {"rssi": -60 - y})
    assert finder.walk_direction(few, now) is None


def test_away_from_home_the_finder_still_gets_likeness_and_an_arrow(tmp_path):
    """Nothing here is on the plan (a crowded street): no room, no pin -- but
    the two phones' listens compare, and walking with a heading points the way."""
    app = house(tmp_path)
    tok = finder.token(SECRET, "999000222", "999000111", time.time() + 120, 7)
    street = [f"aa:bb:cc:00:00:{i:02x}" for i in range(8)]
    lost = {"ble": [{"addr": a, "rssi": -55 - 3 * i} for i, a in enumerate(street)]}

    def finder_scan(east):
        # The lost phone is east: the further east, the more alike the two listens.
        return {"ble": [{"addr": a, "rssi": -55 - 3 * i - max(0, 6 - east) * 4} for i, a in enumerate(street)]}

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            r = await c.post(f"/api/find/{tok}/target", json={"scan": lost}, headers=headers("999000222"))
            assert r.status == 200
            view = None
            east = 0
            for heading in [90, 90, 90, 0, 0, 90]:
                east += heading == 90
                r = await c.post(f"/api/find/{tok}/finder", headers=headers("999000111"),
                                 json={"scan": finder_scan(east), "heading": heading})
                view = await r.json()
            assert view["likeness"]["shared"] == 8 and view["likeness"]["score"] > 0.6
            d = view["direction"]
            assert d and d["source"] == "likeness"
            assert min(abs(d["bearing"] - 90), 360 - abs(d["bearing"] - 90)) < 50, d
    asyncio.run(go())

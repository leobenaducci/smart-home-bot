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

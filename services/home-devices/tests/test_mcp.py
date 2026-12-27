"""The MCP endpoint, end to end against a fake Home Assistant."""
import asyncio
import json

from aiohttp.test_utils import TestClient, TestServer

from home_devices.registry import Candidate, Registry
from home_devices.web import App

TOKEN = "mcp-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeHA:
    status = "connected"

    def __init__(self):
        self.states = {"light.oficina_tomi": {"state": "off", "attributes": {}, "last_updated": "t0"},
                       "binary_sensor.puerta": {"state": "off", "attributes": {}, "last_updated": "t0"}}
        self.calls = []

    async def call_service(self, domain, service, entity_id, data):
        self.calls.append((domain, service, entity_id, data))
        self.states[entity_id] = {"state": "on" if service == "turn_on" else "off",
                                  "attributes": {"brightness": 255 * data.get("brightness_pct", 100) // 100},
                                  "last_updated": f"t{len(self.calls)}"}

    async def wait_for_change(self, entity_id, before, timeout=2.0):
        return

    def state_of(self, entity_id):
        s = self.states.get(entity_id)
        return {"state": s["state"], "attributes": s["attributes"]} if s else None


def setup(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [
        Candidate(key="ha:device:a", backend="ha", name="Oficina Tomi", kind="light", area="Oficina",
                  entities=[{"entity_id": "light.oficina_tomi", "domain": "light", "name": "x"}]),
        Candidate(key="ha:entity:binary_sensor.puerta", backend="ha", name="Puerta", kind="binary_sensor",
                  entities=[{"entity_id": "binary_sensor.puerta", "domain": "binary_sensor", "name": "Puerta"}]),
        Candidate(key="ha:device:c", backend="ha", name="Luz Paula", kind="light", area="Living",
                  entities=[{"entity_id": "light.luz_paula", "domain": "light", "name": "x"}]),
    ])
    reg.update("oficina-tomi", {"status": "active"})
    reg.update("puerta", {"status": "active"})
    ha = FakeHA()
    return reg, ha, App(reg, ha, "secret", mcp_token=TOKEN).build()


def rpc(method, params=None, msg_id=1):
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}


def run(tmp_path, scenario):
    reg, ha, app = setup(tmp_path)

    async def go():
        async with TestClient(TestServer(app)) as client:
            await scenario(client)
    asyncio.run(go())
    return ha


async def call(c, name, args):
    r = await c.post("/mcp", json=rpc("tools/call", {"name": name, "arguments": args}), headers=AUTH)
    res = (await r.json())["result"]
    return json.loads(res["content"][0]["text"]), res.get("isError", False)


def test_without_the_token_nothing_answers(tmp_path):
    async def scenario(c):
        assert (await c.post("/mcp", json=rpc("tools/list"))).status == 401
        assert (await c.post("/mcp", json=rpc("tools/list"), headers={"Authorization": "Bearer no"})).status == 401
    run(tmp_path, scenario)


def test_handshake_and_four_tools(tmp_path):
    async def scenario(c):
        init = await (await c.post("/mcp", json=rpc("initialize", {"protocolVersion": "2025-03-26"}),
                                   headers=AUTH)).json()
        assert init["result"]["serverInfo"]["name"] == "home-devices"
        note = await c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=AUTH)
        assert note.status == 202
        tools = (await (await c.post("/mcp", json=rpc("tools/list"), headers=AUTH)).json())["result"]["tools"]
        assert [t["name"] for t in tools] == ["find", "set", "label", "rooms"]
    run(tmp_path, scenario)


def test_find_lists_accepted_devices_and_mentions_new_ones(tmp_path):
    async def scenario(c):
        out, err = await call(c, "find", {})
        assert not err
        assert {d["name"] for d in out["devices"]} == {"Oficina Tomi", "Puerta"}
        lamp = next(d for d in out["devices"] if d["name"] == "Oficina Tomi")
        assert lamp["state"] == "off" and "brightness" in lamp["actions"]
        assert out["new_devices"]["names"] == ["Luz Paula"]
        out, _ = await call(c, "find", {"room": "oficina"})
        assert [d["name"] for d in out["devices"]] == ["Oficina Tomi"]
    run(tmp_path, scenario)


def test_set_switches_a_device_and_reports_where_it_ended(tmp_path):
    async def scenario(c):
        out, err = await call(c, "set", {"device": "oficina tomi", "action": "brightness", "value": 40})
        assert not err and out["done"] == [{"name": "Oficina Tomi", "room": "Oficina", "state": "on"}]
    ha = run(tmp_path, scenario)
    assert ha.calls == [("light", "turn_on", "light.oficina_tomi", {"brightness_pct": 40})]


def test_set_refusals_are_tool_errors_not_crashes(tmp_path):
    async def scenario(c):
        out, err = await call(c, "set", {"device": "puerta", "action": "on"})
        assert err and "only reports" in out["error"]
        out, err = await call(c, "set", {"device": "Luz Paula", "action": "on"})
        assert err and "no device" in out["error"]
    ha = run(tmp_path, scenario)
    assert ha.calls == []


def test_a_room_action_drives_its_lights(tmp_path):
    async def scenario(c):
        out, err = await call(c, "set", {"room": "Oficina", "action": "off"})
        assert not err and [r["name"] for r in out["done"]] == ["Oficina Tomi"]
    ha = run(tmp_path, scenario)
    assert ha.calls == [("light", "turn_off", "light.oficina_tomi", {})]


def test_set_does_several_things_in_one_call(tmp_path):
    """The list form: each item on its own, one failing beside the rest."""
    async def scenario(c):
        out, err = await call(c, "set", {"do": [{"device": "office light", "action": "on"},
                                                {"device": "Puerta", "action": "on"}]})
        assert not err
        assert out["done"][0] == {"name": "Oficina Tomi", "room": "Oficina", "state": "on"}
        assert "only reports" in out["done"][1]["error"]
        out, err = await call(c, "set", {"do": [{"device": "x", "action": "on"}], "action": "on"})
        assert err and "not both" in out["error"]
        out, err = await call(c, "set", {"device": "Oficina Tomi"})
        assert err and "an action" in out["error"]
    ha = run(tmp_path, scenario)
    assert ha.calls == [("light", "turn_on", "light.oficina_tomi", {})]


def test_a_device_that_does_not_answer_fails_only_its_own_item(tmp_path):
    """2026-12-04: one WiZ bulb off the network raised ConnectionError out of
    the `do` loop and none of the 28 identifies ran; past 20 the rest were
    dropped without a word."""
    reg, ha, app = setup(tmp_path)
    reg.update("luz-paula", {"status": "active"})
    real = ha.call_service

    async def flaky(domain, service, entity_id, data):
        if entity_id == "light.luz_paula":
            raise ConnectionError("device at 192.0.2.7 did not answer")
        await real(domain, service, entity_id, data)
    ha.call_service = flaky

    async def go():
        async with TestClient(TestServer(app)) as c:
            out, err = await call(c, "set", {"do": [{"device": "Luz Paula", "action": "on"},
                                                    {"device": "Oficina Tomi", "action": "on"}]})
            assert not err
            assert "did not answer" in out["done"][0]["error"]
            assert out["done"][1]["state"] == "on"
            many = [{"device": "Oficina Tomi", "action": "on"}] * 22
            out, err = await call(c, "set", {"do": many})
            assert not err and len(out["done"]) == 20 and len(out["not_done"]) == 2
            assert "another call" in out["note"]
    asyncio.run(go())


def test_find_and_set_take_a_room_as_people_say_it(tmp_path):
    async def scenario(c):
        out, _ = await call(c, "find", {"room": "Office"})
        assert [d["name"] for d in out["devices"]] == ["Oficina Tomi"]
        out, _ = await call(c, "find", {"room": "kitchen"})
        assert out["devices"] == [] and "no room called" in out["note"] and "Oficina" in out["note"]
        out, err = await call(c, "set", {"room": "the office", "action": "off"})
        assert not err and [r["name"] for r in out["done"]] == ["Oficina Tomi"]
    run(tmp_path, scenario)


def run_with_plans(tmp_path, scenario):
    """Two floors: the flat downstairs (Living, Dormitorio, a window labelled
    on the plan) and a study upstairs. Oficina Tomi sits by the window, Luz
    Paula in the bedroom, Lámpara alta upstairs; Puerta is on no plan."""
    from home_devices.floorplan import PlanStore
    from test_floorplan import DRAWN, dxf, label, rect

    reg, ha, app = setup(tmp_path)
    store = PlanStore(tmp_path / "plans")
    store.save("Planta baja", dxf(DRAWN + "\n" + label(0.5, 3, "Ventana", kind="TEXT", h=0.15)))
    store.save("Planta alta", dxf(rect(0, 0, 4, 4) + "\n" + label(2, 2, "Estudio")))
    reg.observe("ha", [Candidate(key="ha:device:d", backend="ha", name="Lámpara alta", kind="light",
                                 entities=[{"entity_id": "light.lampara_alta", "domain": "light", "name": "x"}])],
                complete=False)
    reg.update("oficina-tomi", {"position": {"plan": "planta-baja", "x": 1, "y": 3}})
    reg.update("luz-paula", {"status": "active", "position": {"plan": "planta-baja", "x": 9, "y": 5}})
    reg.update("lampara-alta", {"status": "active", "room": "Estudio"})      # no position: floor from its room

    async def go():
        async with TestClient(TestServer(app)) as client:
            await scenario(client)
    asyncio.run(go())
    return ha


def test_find_says_which_floor_and_what_a_device_is_beside(tmp_path):
    async def scenario(c):
        out, err = await call(c, "find", {})
        assert not err
        assert out["floors"] == [{"name": "Planta baja", "rooms": ["Living", "Dormitorio"]},
                                 {"name": "Planta alta", "rooms": ["Estudio"]}]
        by = {d["name"]: d for d in out["devices"]}
        assert by["Oficina Tomi"]["floor"] == "Planta baja" and by["Oficina Tomi"]["near"] == "Ventana"
        assert by["Lámpara alta"]["floor"] == "Planta alta"
        assert "floor" not in by["Puerta"]
        out, _ = await call(c, "find", {"floor": "planta alta"})
        assert [d["name"] for d in out["devices"]] == ["Lámpara alta"]
        out, err = await call(c, "find", {"floor": "sótano"})
        assert err and "Planta baja" in out["error"]
    run_with_plans(tmp_path, scenario)


def test_near_ranks_by_distance_from_a_label_or_a_device(tmp_path):
    async def scenario(c):
        out, err = await call(c, "find", {"near": "ventana", "kind": "light"})
        assert not err and out["near"] == "Ventana"
        assert [(d["name"], d["distance_m"]) for d in out["devices"]] == [("Oficina Tomi", 0.5), ("Luz Paula", 8.7)]
        assert out["not_on_a_plan"] == 1                    # Lámpara alta has a room, not a spot
        out, _ = await call(c, "find", {"near": "Oficina Tomi"})
        assert [d["name"] for d in out["devices"]] == ["Luz Paula"]
        out, err = await call(c, "find", {"near": "piano"})
        assert err and "nothing on the plans" in out["error"]
    run_with_plans(tmp_path, scenario)


def test_set_on_a_floor_drives_that_floors_lights_only(tmp_path):
    async def scenario(c):
        out, err = await call(c, "set", {"floor": "Planta baja", "action": "off"})
        assert not err and sorted(r["name"] for r in out["done"]) == ["Luz Paula", "Oficina Tomi"]
    ha = run_with_plans(tmp_path, scenario)
    assert sorted(e for _d, _s, e, _x in ha.calls) == ["light.luz_paula", "light.oficina_tomi"]


# --- what a scan could not decide, and the household's answer -----------------

def test_unresolved_lists_what_has_no_room_or_only_a_backends_label(tmp_path):
    async def scenario(c):
        out, err = await call(c, "find", {"unresolved": True})
        assert not err
        # Puerta: named, but in no room. Oficina Tomi: named and placed.
        assert [(d["name"], d["unresolved"]) for d in out["devices"]] == [("Puerta", ["no room"])]
    run(tmp_path, scenario)


def test_a_wiz_label_or_a_bare_number_is_not_a_name(tmp_path):
    reg, ha, app = setup(tmp_path)
    reg.observe("wiz", [Candidate(key="wiz:a0b1c2d3e4f5", backend="wiz", name="WiZ bulb e4f5",
                                  kind="light", entities=[{"domain": "light", "mac": "a0b1c2d3e4f5"}])],
                complete=False)
    reg.observe("ha", [Candidate(key="ha:device:n3", backend="ha", name="3", kind="light", area="Patio",
                                 entities=[{"entity_id": "light.n3", "domain": "light", "name": "3"}])],
                complete=False)
    for dev_id in list(reg.devices):
        if reg.devices[dev_id]["status"] == "new":
            reg.update(dev_id, {"status": "active"})

    async def go():
        async with TestClient(TestServer(app)) as c:
            out, _ = await call(c, "find", {"unresolved": True})
            got = {d["name"]: d["unresolved"] for d in out["devices"]}
            assert got["WiZ bulb e4f5"] == ["no name", "no room"]
            assert got["3"] == ["no name"]
            assert "Oficina Tomi" not in got
    asyncio.run(go())


def test_label_names_and_places_a_device_and_it_is_resolved(tmp_path):
    reg, ha, app = setup(tmp_path)

    async def go():
        async with TestClient(TestServer(app)) as c:
            out, err = await call(c, "label", {"device": "Puerta", "name": "Puerta de calle",
                                               "room": "Entrada", "aliases": ["la puerta"]})
            assert not err and out["device"]["name"] == "Puerta de calle"
            assert out["device"]["room"] == "Entrada"
            out, _ = await call(c, "find", {"unresolved": True})
            assert out["devices"] == []
            out, _ = await call(c, "find", {"query": "la puerta"})
            assert [d["name"] for d in out["devices"]] == ["Puerta de calle"]
    asyncio.run(go())
    assert reg.devices["puerta"]["name"] == "Puerta de calle"


def test_label_can_ignore_a_device_and_refuses_an_empty_change(tmp_path):
    reg, ha, app = setup(tmp_path)

    async def go():
        async with TestClient(TestServer(app)) as c:
            out, err = await call(c, "label", {"device": "Puerta"})
            assert err and "nothing to change" in out["error"]
            out, err = await call(c, "label", {"device": "Puerta", "ignore": True})
            assert not err
            out, _ = await call(c, "find", {})
            assert [d["name"] for d in out["devices"]] == ["Oficina Tomi"]
    asyncio.run(go())
    assert reg.devices["puerta"]["status"] == "ignored"


def test_label_brings_an_ignored_device_back(tmp_path):
    """A camera ignored by mistake: `ignore: false` used to fail as "nothing
    to change", and ignored devices could not even be found (2026-12-04)."""
    reg, ha, app = setup(tmp_path)

    async def go():
        async with TestClient(TestServer(app)) as c:
            await call(c, "label", {"device": "Puerta", "ignore": True})
            out, err = await call(c, "label", {"device": "Puerta", "ignore": False})
            assert not err and out["device"]["status"] == "active", out
    asyncio.run(go())
    assert reg.devices["puerta"]["status"] == "active"


def test_label_takes_an_id_when_two_devices_share_a_name(tmp_path):
    """A light and a camera both called "Living": the name alone renamed the
    wrong one, and the error gave no way to say which (2026-12-04)."""
    reg, ha, app = setup(tmp_path)
    reg.update("puerta", {"name": "Oficina Tomi"})

    async def go():
        async with TestClient(TestServer(app)) as c:
            out, err = await call(c, "label", {"device": "Oficina Tomi", "room": "Oficina"})
            assert err and "id puerta" in out["error"], out
            out, err = await call(c, "label", {"device": "puerta", "name": "Puerta de calle"})
            assert not err and out["device"]["id"] == "puerta", out
            out, _ = await call(c, "find", {"query": "Oficina Tomi"})
            assert all("id" in d for d in out["devices"])
    asyncio.run(go())
    assert reg.devices["puerta"]["name"] == "Puerta de calle"


def test_each_item_of_do_names_its_fields():
    """A bare object schema reached a provider as "no fields", and the model
    filled the list with {}."""
    from home_devices.mcp import TOOLS
    item = next(t for t in TOOLS if t["name"] == "set")["inputSchema"]["properties"]["do"]["items"]
    assert {"device", "room", "action", "value"} <= set(item["properties"])
    assert item["required"] == ["action"]


def test_find_reads_a_name_as_people_say_it_like_set_does(tmp_path):
    """`find` with a query that only `set` could read sent the model searching
    again and then to Home Assistant (2026-12-01)."""
    async def scenario(c):
        out, _ = await call(c, "find", {"query": "office light"})
        assert [d["name"] for d in out["devices"]] == ["Oficina Tomi"]
        out, _ = await call(c, "find", {"query": "luz de la oficina"})
        assert [d["name"] for d in out["devices"]] == ["Oficina Tomi"]
        out, _ = await call(c, "find", {"query": "Oficina"})
        assert [d["name"] for d in out["devices"]] == ["Oficina Tomi"]
        out, _ = await call(c, "find", {"query": "kitchen fan"})
        assert out["devices"] == []
    run(tmp_path, scenario)


# --- the house itself: rooms ---------------------------------------------------

def test_rooms_lists_each_floors_rooms_with_their_devices_and_labels(tmp_path):
    async def scenario(c):
        out, err = await call(c, "rooms", {})
        assert not err
        assert [f["name"] for f in out["floors"]] == ["Planta baja", "Planta alta"]
        baja = {r["name"]: r for r in out["floors"][0]["rooms"]}
        # A device is in the room the household gave it, wherever its pin is.
        assert [d["name"] for d in baja["Living"]["devices"]] == ["Luz Paula"]
        assert baja["Living"]["labels"] == ["Ventana"]
        assert baja["Dormitorio"]["devices"] == []
        assert 0 < baja["Living"]["area_m2"] < 36                 # walls and furniture not counted
        alta = out["floors"][1]["rooms"]
        assert alta[0]["name"] == "Estudio" and [d["name"] for d in alta[0]["devices"]] == ["Lámpara alta"]
        assert out["no_room"]["names"] == ["Puerta"]
        assert [(r["name"], [d["name"] for d in r["devices"]]) for r in out["rooms_on_no_plan"]] == \
            [("Oficina", ["Oficina Tomi"])]
    run_with_plans(tmp_path, scenario)


def test_rooms_narrows_to_a_room_or_a_floor_as_people_say_them(tmp_path):
    async def scenario(c):
        out, _ = await call(c, "rooms", {"room": "el dormitorio"})
        assert [r["name"] for f in out["floors"] for r in f["rooms"]] == ["Dormitorio"]
        assert "no_room" not in out
        out, _ = await call(c, "rooms", {"floor": "planta alta"})
        assert [f["name"] for f in out["floors"]] == ["Planta alta"]
        out, err = await call(c, "rooms", {"room": "garage"})
        assert err and "Estudio" in out["error"]
    run_with_plans(tmp_path, scenario)


def test_rooms_without_a_plan_come_from_the_devices(tmp_path):
    async def scenario(c):
        out, err = await call(c, "rooms", {})
        assert not err and "floors" not in out and "No floor plan" in out["note"]
        assert [r["name"] for r in out["rooms"]] == ["Oficina"]
        assert out["no_room"]["names"] == ["Puerta"]
    run(tmp_path, scenario)


def test_rooms_gives_the_geometry_only_when_asked(tmp_path):
    async def scenario(c):
        out, _ = await call(c, "rooms", {})
        assert all("outline" not in f for f in out["floors"])
        out, err = await call(c, "rooms", {"outline": True})
        assert not err
        shape = out["floors"][0]["outline"]
        assert shape["width_m"] > 0 and shape["depth_m"] > 0
        xs = [x for ln in shape["lines"] for x, _ in ln]
        assert min(xs) >= -0.01 and max(xs) <= shape["width_m"] + 0.01      # metres, from the corner
    run_with_plans(tmp_path, scenario)


def test_a_sketched_plan_says_which_rooms_a_door_joins(tmp_path):
    from home_devices.floorplan import PlanStore
    from test_floorplan import SKETCH

    reg, ha, app = setup(tmp_path)
    store = PlanStore(tmp_path / "plans")
    store.save_sketch({**SKETCH, "rooms": SKETCH["rooms"] + [
        {"id": "c", "name": "Bodega", "x": 10, "y": 0, "w": 2, "h": 3}]}, "Casa")
    reg.update("oficina-tomi", {"room": "Living"})

    async def scenario(c):
        out, _ = await call(c, "rooms", {})
        rooms = {r["name"]: r for r in out["floors"][0]["rooms"]}
        assert rooms["Cocina"]["doors_to"] == ["Living"] and rooms["Living"]["doors_to"] == ["Cocina"]
        assert "doors_to" not in rooms["Bodega"]                  # a wall, no door
        assert (rooms["Cocina"]["area_m2"], rooms["Living"]["area_m2"]) == (12.0, 18.0)
        shape = (await call(c, "rooms", {"outline": True}))[0]["floors"][0]["outline"]
        assert {r["name"] for r in shape["sketch"]["rooms"]} == {"Cocina", "Living", "Bodega"}
        assert all(r["id"] and len(r["poly"]) >= 3 for r in shape["sketch"]["rooms"]) and shape["sketch"]["doors"]

    async def go():
        async with TestClient(TestServer(app)) as client:
            await scenario(client)
    asyncio.run(go())


def test_a_room_said_exactly_beats_one_that_only_contains_it():
    from home_devices import control
    devs = [{"room": "Oficina"}, {"room": "Baño Oficina"}]
    assert control.match_room(devs, "la oficina") == "Oficina"
    assert control.match_room(devs, "baño de la oficina") == "Baño Oficina"


def test_a_room_on_the_plan_with_nothing_in_it_is_a_room_not_an_unknown(tmp_path):
    async def scenario(c):
        out, err = await call(c, "find", {"room": "dormitorio"})
        assert not err and out["devices"] == []
        assert "Dormitorio is on the plan" in out["note"] and "no room called" not in out["note"]
        out, err = await call(c, "set", {"room": "dormitorio", "action": "off"})
        assert err and "no lights in Dormitorio" in out["error"]
        out, _ = await call(c, "find", {"room": "garage"})
        assert "no room called" in out["note"] and "Dormitorio" in out["note"] and "`rooms`" in out["note"]
    run_with_plans(tmp_path, scenario)

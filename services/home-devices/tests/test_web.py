"""The API behind the portal: the proxy pair is required, edits round-trip."""
import asyncio
import hashlib

from aiohttp.test_utils import TestClient, TestServer

from home_devices.registry import Candidate, Registry
from home_devices.web import App

SECRET = "test-secret"


def headers(user="999000111", secret=SECRET):
    return {"X-Proxy-User": user, "X-Proxy-Secret": hashlib.sha256(f"{secret}:{user}".encode()).hexdigest()}


def run(tmp_path, scenario):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [Candidate(key="ha:device:a1", backend="ha", name="Oficina Tomi", kind="light")])
    app = App(reg, None, SECRET, "en", {"999000111": "es"}).build()

    async def go():
        async with TestClient(TestServer(app)) as client:
            await scenario(client)
    asyncio.run(go())
    return reg


def test_healthz_is_open_and_names_the_service(tmp_path):
    async def scenario(c):
        r = await c.get("/healthz")
        assert (await r.json())["service"] == "home-devices"
    run(tmp_path, scenario)


def test_everything_else_needs_the_portals_pair(tmp_path):
    async def scenario(c):
        assert (await c.get("/api/devices")).status == 401
        assert (await c.get("/api/devices", headers=headers(secret="wrong"))).status == 401
        r = await c.get("/api/devices", headers=headers())
        assert [d["name"] for d in (await r.json())["devices"]] == ["Oficina Tomi"]
    run(tmp_path, scenario)


def test_the_members_locale_is_served(tmp_path):
    async def scenario(c):
        assert (await (await c.get("/api/config", headers=headers())).json())["locale"] == "es"
        other = await c.get("/api/config", headers=headers("999000222"))
        assert (await other.json())["locale"] == "en"
    run(tmp_path, scenario)


def test_an_edit_round_trips_and_a_bad_one_is_refused(tmp_path):
    async def scenario(c):
        r = await c.patch("/api/devices/oficina-tomi", json={"status": "active", "room": "Oficina"},
                          headers=headers())
        assert (await r.json())["device"]["room"] == "Oficina"
        assert (await c.patch("/api/devices/oficina-tomi", json={"status": "gone"}, headers=headers())).status == 400
        assert (await c.patch("/api/devices/nope", json={}, headers=headers())).status == 404
    reg = run(tmp_path, scenario)
    assert reg.devices["oficina-tomi"]["status"] == "active"


def test_a_plan_upload_a_drop_into_a_room_and_its_removal(tmp_path):
    from test_floorplan import FLAT, dxf

    async def scenario(c):
        h = {**headers(), "Content-Type": "application/octet-stream"}
        bad = await c.post("/api/plans?name=Casa", data=b"not a drawing", headers=h)
        assert bad.status == 400 and (await bad.json())["code"] == "plan_unreadable"
        r = await c.post("/api/plans?name=Planta%20baja&source=casa.dxf", data=dxf(FLAT), headers=h)
        assert r.status == 201
        plan = await r.json()
        assert plan["id"] == "planta-baja" and sorted(r["name"] for r in plan["rooms"]) == ["Cocina", "Living"]
        listed = (await (await c.get("/api/plans", headers=headers())).json())["plans"]
        assert listed[0]["rooms"] and "lines" not in listed[0]
        # Dropped inside the kitchen: the device is in the kitchen now.
        r = await c.patch("/api/devices/oficina-tomi", json={"position": {"plan": "planta-baja", "x": 1, "y": 1}},
                          headers=headers())
        dev = (await r.json())["device"]
        assert dev["room"] == "Cocina" and dev["position"] == {"plan": "planta-baja", "x": 1.0, "y": 1.0}
        # A plan that does not exist is refused, not stored.
        r = await c.patch("/api/devices/oficina-tomi", json={"position": {"plan": "nope", "x": 1, "y": 1}},
                          headers=headers())
        assert r.status == 400
        assert (await c.patch("/api/plans/planta-baja", json={"name": "PB"}, headers=headers())).status == 200
        r = await c.delete("/api/plans/planta-baja", headers=headers())
        assert (await r.json())["unplaced"] == 1
    reg = run(tmp_path, scenario)
    dev = reg.devices["oficina-tomi"]
    assert dev["position"] is None and dev["room"] == "Cocina"


def test_a_sketched_plan_saved_and_a_room_renamed_with_its_devices(tmp_path):
    from test_floorplan import SKETCH

    async def scenario(c):
        r = await c.post("/api/plans-sketch?name=Casa", json=SKETCH, headers=headers())
        assert r.status == 201
        plan = await r.json()
        assert plan["sketch"]["rooms"][0]["name"] == "Cocina" and len(plan["sketch"]["points"]) == 3
        r = await c.patch("/api/devices/oficina-tomi", json={"position": {"plan": plan["id"], "x": 1, "y": 1}},
                          headers=headers())
        assert (await r.json())["device"]["room"] == "Cocina"
        # The kitchen renamed and made bigger: the lamp in it follows the name.
        rooms = [{**SKETCH["rooms"][0], "name": "Comedor", "w": 4.5}, SKETCH["rooms"][1]]
        r = await c.put(f"/api/plans/{plan['id']}/sketch", json={**SKETCH, "rooms": rooms}, headers=headers())
        assert r.status == 200 and (await r.json())["sketch"]["rooms"][0]["poly"][1] == [4.5, 0.0]
        dev = (await (await c.get("/api/devices", headers=headers())).json())["devices"]
        assert [d["room"] for d in dev if d["id"] == "oficina-tomi"] == ["Comedor"]
        bad = await c.put(f"/api/plans/{plan['id']}/sketch", json={"rooms": []}, headers=headers())
        assert bad.status == 400
        assert (await c.put("/api/plans/nope/sketch", json=SKETCH, headers=headers())).status == 404
        assert (await c.post("/api/plans-sketch", json=SKETCH)).status in (401, 403)
    run(tmp_path, scenario)


def test_a_device_added_by_hand_is_placed_and_only_it_can_be_removed(tmp_path):
    async def scenario(c):
        r = await c.post("/api/devices", json={"name": "Lámpara de pie", "kind": "light"}, headers=headers())
        assert r.status == 201
        dev = (await r.json())["device"]
        assert dev["id"] == "lampara-de-pie" and dev["status"] == "active" and dev["actions"] == []
        assert (await c.post("/api/devices", json={"name": "", "kind": "light"}, headers=headers())).status == 400
        assert (await c.post("/api/devices", json={"name": "X", "kind": "toaster"}, headers=headers())).status == 400
        listed = (await (await c.get("/api/devices", headers=headers())).json())["devices"]
        assert any(d["id"] == "lampara-de-pie" and d.get("manual") for d in listed)
        # One a backend found cannot be removed, only ignored.
        assert (await c.delete("/api/devices/oficina-tomi", headers=headers())).status == 400
        assert (await c.delete("/api/devices/lampara-de-pie", headers=headers())).status == 200
        assert (await c.delete("/api/devices/lampara-de-pie", headers=headers())).status == 404
    reg = run(tmp_path, scenario)
    assert "oficina-tomi" in reg.devices and "lampara-de-pie" not in reg.devices


def test_the_cameras_service_list_becomes_camera_devices(tmp_path):
    from home_devices.cameras import candidates
    cands = candidates({"cam1": {"camera_id": "cam1", "name": "Patio"}, "x": {"name": ""}, "bad": "nope"})
    assert [(c.key, c.name, c.kind, c.backend) for c in cands] == [
        ("cam:cam1", "Patio", "camera", "cam"), ("cam:x", "x", "camera", "cam")]
    reg = Registry(tmp_path / "devices.json", accept="all")
    reg.observe("cam", cands)
    assert reg.devices["patio"]["kind"] == "camera" and reg.devices["patio"]["status"] == "active"
    assert Registry(tmp_path / "devices.json").devices["patio"]["routes"][0]["backend"] == "cam"


def test_live_states_report_what_can_light_up_and_never_switch_anything(tmp_path):
    """The plan's find-a-light helper: on/off and brightness of active lights,
    read from what the backends report. Only a GET -- nothing to switch with."""
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [Candidate(key="ha:device:a1", backend="ha", name="Oficina Tomi", kind="light"),
                       Candidate(key="ha:device:b1", backend="ha", name="Puerta", kind="binary_sensor"),
                       Candidate(key="ha:device:c1", backend="ha", name="Luz Paula", kind="light")])
    for dev_id in ("oficina-tomi", "puerta"):
        reg.update(dev_id, {"status": "active"})     # Luz Paula stays new: not listed
    app = App(reg, None, SECRET, "en", {})
    states = {"oficina-tomi": {"state": "on", "attributes": {"brightness": 128}},
              "puerta": {"state": "on", "attributes": {}}}
    app.device_view = lambda d: {"id": d["id"], "primary_state": states.get(d["id"])}

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            assert (await c.get("/api/states")).status == 401
            body = await (await c.get("/api/states", headers=headers())).json()
            assert body["states"] == {"oficina-tomi": {"state": "on", "brightness": 128}}
            assert (await c.post("/api/states", headers=headers())).status == 405
    asyncio.run(go())


def test_a_device_reports_the_rooms_temperature_and_humidity():
    from home_devices.web import readings_of
    # An A/C as SmartThings reports it: the climate entity's own attributes,
    # and a sensor of each kind beside it.
    ac = {
        "climate.pieza_tomi_ac": {"state": "off", "attributes": {
            "current_temperature": 23.4, "current_humidity": 51, "temperature": 24}},
        "sensor.pieza_tomi_ac_temperature": {"state": "23.5", "attributes": {
            "device_class": "temperature", "unit_of_measurement": "°C"}},
        "sensor.pieza_tomi_ac_humidity": {"state": "52", "attributes": {
            "device_class": "humidity", "unit_of_measurement": "%"}},
        "sensor.pieza_tomi_ac_power": {"state": "120", "attributes": {"device_class": "power"}},
    }
    assert readings_of(ac) == {"temperature": {"value": 23.5, "unit": "°C"},
                               "humidity": {"value": 52.0, "unit": "%"}}
    # The climate entity alone is enough; the target setpoint is not the room.
    only = {"climate.x": ac["climate.pieza_tomi_ac"]}
    assert readings_of(only) == {"temperature": {"value": 23.4, "unit": "°C"},
                                 "humidity": {"value": 51.0, "unit": "%"}}
    # A sensor that is down falls back to the climate reading, not to nothing.
    down = {**ac, "sensor.pieza_tomi_ac_humidity": {"state": "unavailable",
            "attributes": {"device_class": "humidity"}}}
    assert readings_of(down)["humidity"] == {"value": 51.0, "unit": "%"}
    # A light measures nothing.
    assert readings_of({"light.oficina_tomi": {"state": "on", "attributes": {"brightness": 200}}}) == {}

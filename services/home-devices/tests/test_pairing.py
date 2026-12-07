"""Matching a bare LAN bulb to the named light it is, by watching both."""
import asyncio
import json

from aiohttp.test_utils import TestClient, TestServer

from home_devices.pairing import MIN_TOGETHER, SETTLE_S, Pairing
from home_devices.registry import Candidate, Registry
from home_devices.web import App

ON = {"state": "on", "attributes": {"brightness": 255}}
OFF = {"state": "off", "attributes": {}}


def flip(p, t, lan, named):
    p.observe(lan, named, now=t)


def test_switching_together_pairs_and_being_out_of_step_rules_out(tmp_path):
    p = Pairing(tmp_path / "pairing.json")
    t = 0
    flip(p, t, {"w1": OFF, "w2": OFF}, {"tomi": OFF, "mora": OFF})
    for i in range(MIN_TOGETHER):
        t += 200
        flip(p, t, {"w1": ON, "w2": OFF}, {"tomi": OFF, "mora": OFF})          # the bulb first ...
        flip(p, t + 8, {"w1": ON, "w2": OFF}, {"tomi": ON, "mora": OFF})       # ... the cloud 8 s later
        flip(p, t + 8 + SETTLE_S, {"w1": ON, "w2": OFF}, {"tomi": ON, "mora": OFF})
        t += 400
        flip(p, t, {"w1": OFF, "w2": OFF}, {"tomi": OFF, "mora": OFF})
    assert p.pairs["w1|tomi"]["together"] >= MIN_TOGETHER and p.pairs["w1|tomi"]["apart"] == 0
    assert p.pairs["w1|mora"]["apart"] >= 2                                   # w1 on, mora off, settled
    props = p.proposals(["w1", "w2"], ["tomi", "mora"], lambda i: "Pieza")
    assert props == {"w1": {"same_as": "tomi", "together": p.pairs["w1|tomi"]["together"], "apart": 0}}


def test_lights_always_switched_as_one_give_their_room_not_a_guess(tmp_path):
    p = Pairing(None)
    lan, named = ["a", "b"], ["c1", "c2"]
    flip(p, 0, dict.fromkeys(lan, OFF), dict.fromkeys(named, OFF))
    t = 0
    for _ in range(MIN_TOGETHER):
        t += 300
        flip(p, t, dict.fromkeys(lan, ON), dict.fromkeys(named, ON))
        t += 300
        flip(p, t, dict.fromkeys(lan, OFF), dict.fromkeys(named, OFF))
    props = p.proposals(lan, named, lambda i: "Comedor")
    assert props["a"] == {"room": "Comedor", "one_of": ["c1", "c2"]}


def test_changes_far_apart_are_not_evidence_and_first_sight_is_not_a_change(tmp_path):
    p = Pairing(None)
    flip(p, 0, {"w": ON}, {"n": ON})                       # both on when first seen: nothing
    flip(p, 100, {"w": OFF}, {"n": ON})
    flip(p, 200, {"w": OFF}, {"n": OFF})                   # 100 s later: not together
    assert p.pairs.get("w|n", {}).get("together", 0) == 0


def test_counts_survive_a_restart(tmp_path):
    p = Pairing(tmp_path / "pairing.json")
    p.pairs = {"w|n": {"together": 4, "apart": 0}}
    p.save()
    assert Pairing(tmp_path / "pairing.json").pairs == {"w|n": {"together": 4, "apart": 0}}


# --- through the assistant's tools ------------------------------------------------

class FakeHA:
    status = "connected"

    def __init__(self):
        self.states = {"light.tomi": {"state": "off", "attributes": {}}}

    def state_of(self, eid):
        return self.states.get(eid)


def test_find_unresolved_says_likely_and_label_same_as_merges(tmp_path):
    reg = Registry(tmp_path / "devices.json", accept="all")
    reg.observe("ha", [Candidate(key="ha:device:tomi", backend="ha", name="Luz Tomi", kind="light", area="Pieza",
                                 entities=[{"entity_id": "light.tomi", "domain": "light", "name": "x"}])])
    reg.observe("wiz", [Candidate(key="wiz:b0c1d2e3c1d2", backend="wiz", name="WiZ bulb C1D2", kind="light",
                                  entities=[{"mac": "b0c1d2e3c1d2", "ip": "", "domain": "light"}])])
    app = App(reg, FakeHA(), "s", mcp_token="t")
    lan, named = app.pairing_sides()
    (w_id,), (n_id,) = list(lan), list(named)
    app.pairing.pairs = {f"{w_id}|{n_id}": {"together": 5, "apart": 0}}

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            async def call(name, args):
                r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                               "params": {"name": name, "arguments": args}},
                                 headers={"Authorization": "Bearer t"})
                res = (await r.json())["result"]
                return json.loads(res["content"][0]["text"]), res.get("isError", False)
            out, _ = await call("find", {"unresolved": True})
            bulb = next(d for d in out["devices"] if d["id"] == w_id)
            assert bulb["likely"]["same_as"] == "Luz Tomi" and "5 times" in bulb["likely"]["why"]
            out, err = await call("label", {"device": "Luz Tomi", "same_as": w_id})
            assert not err and out["merged"] == "WiZ bulb C1D2" and out["into"]["name"] == "Luz Tomi"
    asyncio.run(go())
    assert w_id not in reg.devices
    assert {r["backend"] for r in reg.devices[n_id]["routes"]} == {"ha", "wiz"}
    assert app.pairing.pairs == {}


# --- telling look-alikes apart: `label` with `match` ---------------------------------

class DimmingHA:
    """Two lamps in one room; `follows` is the one whose bulb is the LAN bulb."""
    status = "connected"

    def __init__(self, wiz, follows, states):
        self.wiz, self.follows, self.states, self.calls = wiz, follows, states, []

    def state_of(self, eid):
        return self.states.get(eid)

    async def call_service(self, domain, service, entity_id, data):
        self.calls.append((service, entity_id, data))
        assert service == "turn_on" and set(data) == {"brightness_pct"}   # never on or off
        self.states[entity_id]["attributes"]["brightness"] = round(data["brightness_pct"] * 255 / 100)
        if entity_id == self.follows:
            self.wiz.pilot["dimming"] = data["brightness_pct"]


class FakeWiz:
    status = "running"

    def __init__(self, mac, on=True):
        self.pilot = {"mac": mac, "state": on, "dimming": 60}
        self.bulbs = {mac: {"ip": "192.0.2.9", "pilot": self.pilot}}

    async def request(self, ip, method, params=None, tries=3, timeout=0.7):
        return {"result": dict(self.pilot)}

    def state_of(self, mac):
        from home_devices.wiz import pilot_state
        return pilot_state(self.pilot)


def match_setup(tmp_path, follows, bulb_on=True, lamps_on=True):
    reg = Registry(tmp_path / "devices.json", accept="all")
    reg.observe("ha", [Candidate(key=f"ha:device:{n}", backend="ha", name=f"Luz {n.title()}", kind="light",
                                 area="Pieza", entities=[{"entity_id": f"light.{n}", "domain": "light", "name": "x"}])
                       for n in ("tomi", "mora")])
    reg.observe("wiz", [Candidate(key="wiz:b0c1d2e3c1d2", backend="wiz", name="WiZ bulb C1D2", kind="light",
                                  entities=[{"mac": "b0c1d2e3c1d2", "ip": "", "domain": "light"}])])
    wiz = FakeWiz("b0c1d2e3c1d2", on=bulb_on)
    lit = {"state": "on" if lamps_on else "off", "attributes": {"brightness": 153} if lamps_on else {}}
    ha = DimmingHA(wiz, follows, {f"light.{n}": json.loads(json.dumps(lit)) for n in ("tomi", "mora")})
    app = App(reg, ha, "s", mcp_token="t", wiz=wiz)
    app.MATCH_STEP_S = 0.01
    app.MATCH_WAIT_S = 0.05
    lan, named = app.pairing_sides()
    (w_id,) = list(lan)
    app.pairing.pairs = {f"{w_id}|{n}": {"together": 6, "apart": 0} for n in named}
    return reg, ha, app, w_id


def call_tool(app, name, args):
    async def go():
        async with TestClient(TestServer(app.build())) as c:
            r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": name, "arguments": args}},
                             headers={"Authorization": "Bearer t"})
            res = (await r.json())["result"]
            return json.loads(res["content"][0]["text"]), res.get("isError", False)
    return asyncio.run(go())


def test_match_dims_each_lookalike_and_merges_the_one_the_bulb_follows(tmp_path):
    reg, ha, app, w_id = match_setup(tmp_path, follows="light.tomi")
    out, _ = call_tool(app, "find", {"unresolved": True})
    bulb = next(d for d in out["devices"] if d["id"] == w_id)
    assert bulb["likely"]["room"] == "Pieza" and "match" in bulb["likely"]["confirm"]
    out, err = call_tool(app, "label", {"device": w_id, "match": True})
    assert not err and out["merged"] == "WiZ bulb C1D2" and out["into"]["name"] == "Luz Tomi"
    assert w_id not in reg.devices
    # Every lamp it dimmed is back where it was, and nothing was switched.
    assert all(s["attributes"]["brightness"] == 153 for s in ha.states.values())
    assert ha.calls[-1] == ("turn_on", ha.calls[-2][1], {"brightness_pct": 60})


def test_match_that_nothing_follows_merges_nothing(tmp_path):
    reg, ha, app, w_id = match_setup(tmp_path, follows="light.nobody")
    out, err = call_tool(app, "label", {"device": w_id, "match": True})
    assert not err and out["match"] is None and sorted(out["tried"]) == ["Luz Mora", "Luz Tomi"]
    assert w_id in reg.devices
    assert all(s["attributes"]["brightness"] == 153 for s in ha.states.values())


def test_match_never_touches_a_light_that_is_off(tmp_path):
    reg, ha, app, w_id = match_setup(tmp_path, follows="light.tomi", bulb_on=False)
    out, err = call_tool(app, "label", {"device": w_id, "match": True})
    assert err and "never switches a light on" in out["error"]
    reg, ha2, app, w_id = match_setup(tmp_path / "b", follows="light.tomi", lamps_on=False)
    out, err = call_tool(app, "label", {"device": w_id, "match": True})
    assert not err and out["match"] is None and out["skipped"] == {"Luz Tomi": "off", "Luz Mora": "off"}
    assert ha.calls == [] and ha2.calls == []

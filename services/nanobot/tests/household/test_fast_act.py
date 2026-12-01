"""Light-speed step 3: the device decision engine, in shadow."""
import asyncio
import json
from types import SimpleNamespace

from nanobot.config.household import RoutingConfig
from nanobot.household import fast_act

DEVICES = [
    {"name": "Oficina Tomi", "room": "Oficina", "kind": "light", "state": "off",
     "actions": ["on", "off", "toggle", "brightness", "identify"]},
    {"name": "Luz Paula", "room": "Living", "kind": "light", "state": "on",
     "actions": ["on", "off", "toggle", "brightness", "color", "temperature"]},
    {"name": "Ventilador", "room": "Living", "kind": "fan", "state": "off", "actions": ["on", "off", "toggle"]},
    {"name": "Puerta", "room": "Entrada", "kind": "lock", "state": "locked", "actions": ["on", "off"]},
    {"name": "Sensor patio", "room": "Patio", "kind": "binary_sensor", "state": "off"},
]


class FakeProvider:
    def __init__(self, answer, delay=0.0):
        self.answer, self.delay, self.prompts = answer, delay, []

    async def chat(self, messages, model, **kw):
        self.prompts.append(messages[0]["content"])
        await asyncio.sleep(self.delay)
        if isinstance(self.answer, Exception):
            raise self.answer
        return SimpleNamespace(content=self.answer)


def test_off_by_default_and_read_from_camel_case():
    assert RoutingConfig().fast_act == "off"
    assert RoutingConfig.model_validate({"fastAct": "shadow"}).fast_act == "shadow"


def test_the_list_it_sees_leaves_out_what_it_may_never_touch():
    rows = fast_act.roster_lines(DEVICES).splitlines()
    assert rows[0] == "Oficina Tomi | Oficina | light | off | on,off,toggle,brightness"
    assert not any(r.startswith(("Puerta", "Sensor")) for r in rows)


def test_answers_are_read_out_of_a_fence_or_a_sentence():
    assert fast_act.parse_decision('```json\n{"do": [{"device": "x", "action": "on"}], "sure": true}\n```')["sure"]
    assert fast_act.parse_decision("nope") is None
    assert fast_act.parse_decision('{"label": "action"}') is None


def test_code_checks_every_device_and_action():
    ok, problems = fast_act.check({"do": [{"device": "oficina tomi", "action": "on"},
                                          {"device": "Luz Paula", "action": "brightness", "value": 30}]}, DEVICES)
    assert ok == [{"device": "Oficina Tomi", "action": "on"},
                  {"device": "Luz Paula", "action": "brightness", "value": 30}] and problems == []
    for bad, why in [({"device": "Puerta", "action": "off"}, "is a lock"),
                     ({"device": "Cocina", "action": "on"}, "no device"),
                     ({"device": "Ventilador", "action": "brightness", "value": 3}, "cannot"),
                     ({"device": "Oficina Tomi", "action": "identify"}, "cannot"),
                     ({"device": "Luz Paula", "action": "brightness"}, "without a value")]:
        _, problems = fast_act.check({"do": [bad]}, DEVICES)
        assert why in problems[0], (bad, problems)


def _turn(*calls):
    """Assistant tool calls and their answers, as the loop keeps them."""
    msgs = []
    for n, (args, done) in enumerate(calls):
        msgs.append({"role": "assistant", "tool_calls": [
            {"id": f"c{n}", "function": {"name": "mcp_devices_set", "arguments": json.dumps(args)}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{n}", "content": json.dumps({"done": done})})
    return msgs


def test_what_alfred_did_counts_a_room_as_the_lights_it_hit():
    msgs = [{"role": "assistant", "tool_calls": [
        {"id": "f", "function": {"name": "mcp_devices_find", "arguments": "{}"}}]}]
    msgs += _turn(({"room": "living", "action": "off"}, [{"name": "Luz Paula"}, {"name": "Lámpara alta"}]),
                  ({"do": [{"device": "Ventilador", "action": "on"}, {"device": "x", "action": "on"}]},
                   [{"name": "Ventilador"}, {"name": "x", "error": "no device"}]))
    assert fast_act.alfred_did(msgs) == [{"device": "Luz Paula", "action": "off"},
                                         {"device": "Lámpara alta", "action": "off"},
                                         {"device": "Ventilador", "action": "on"}]


def test_verdicts():
    one = [{"device": "Oficina Tomi", "action": "on"}]
    assert fast_act.verdict(one, True, [], [{"device": "oficina tomi", "action": "on"}]) == "agree"
    assert fast_act.verdict(one, True, [], [{"device": "Luz Paula", "action": "on"}]) == "differ"
    assert fast_act.verdict(one, True, [], []) == "engine_only"
    assert fast_act.verdict(one, False, [], one) == "held_back"
    assert fast_act.verdict(one, True, ["no device 'x'"], one) == "held_back"
    assert fast_act.verdict([], False, [], []) == "both_passed"


def test_decide_never_raises_and_says_why():
    good = FakeProvider('{"do": [{"device": "Oficina Tomi", "action": "on"}], "sure": true}')
    out = asyncio.run(fast_act.decide(good, "m", "prendé la luz de la oficina", DEVICES))
    assert out["do"] == [{"device": "Oficina Tomi", "action": "on"}] and out["sure"] and not out["problems"]
    assert "prendé la luz de la oficina" in good.prompts[0] and "Puerta" not in good.prompts[0]
    out = asyncio.run(fast_act.decide(FakeProvider(RuntimeError("down")), "m", "x", DEVICES))
    assert out["do"] == [] and "down" in out["problems"][0]
    out = asyncio.run(fast_act.decide(FakeProvider("ok", delay=1), "m", "x", DEVICES, timeout_s=0.05))
    assert "TimeoutError" in out["problems"][0]
    out = asyncio.run(fast_act.decide(FakeProvider("hm"), "m", "x", DEVICES))
    assert out["problems"] == ["no answer"] and out["raw"] == "hm"


def test_a_shadow_run_records_the_engine_beside_the_turn(tmp_path):
    class Tools:
        def has(self, name):
            return name == "mcp_devices_find"

        async def execute(self, name, params):
            return json.dumps({"devices": DEVICES})

    fast_act._ROSTER.update(at=0.0, devices=[])
    classifier = SimpleNamespace(provider=FakeProvider(
        '{"do": [{"device": "Oficina Tomi", "action": "on"}], "sure": true}'), model="m", reasoning_effort="none")
    path = tmp_path / "fast_act" / "shadow.jsonl"

    async def go():
        task = fast_act.shadow_start(SimpleNamespace(tools=Tools()), classifier, "prendé la luz de la oficina")
        await fast_act.shadow_finish(task, path=path, text="prendé la luz de la oficina", label="action",
                                     messages=_turn(({"device": "office light", "action": "on"},
                                                     [{"name": "Oficina Tomi"}])),
                                     seconds=9.4, stop_reason="completed")
        # A turn under another label that still switched something is counted.
        await fast_act.shadow_finish(None, path=path, text="y la del living", label="chat",
                                     messages=_turn(({"device": "Luz Paula", "action": "on"},
                                                     [{"name": "Luz Paula"}])),
                                     seconds=7.0, stop_reason="completed")
        # Nothing asked and nothing switched: nothing written.
        await fast_act.shadow_finish(None, path=path, text="gracias", label="chat", messages=[],
                                     seconds=1.0, stop_reason="completed")

    asyncio.run(go())
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["verdict"] for r in rows] == ["agree", "not_asked"]
    assert rows[0]["alfred"] == {"do": [{"device": "Oficina Tomi", "action": "on"}], "seconds": 9.4,
                                 "stop": "completed"}
    assert rows[0]["engine"]["ms"] >= 0 and rows[1]["label"] == "chat"


async def test_the_loop_runs_it_beside_an_action_turn_and_never_waits(tmp_path, monkeypatch):
    """Through the real loop: the engine starts after routing, the person gets
    Alfred's answer, and the record lands afterwards."""
    from household.test_loop_routing import _config, _loop

    from nanobot.household.runtime import RUNTIME
    from nanobot.providers.base import LLMResponse

    answers = iter(['{"label": "action", "reason": "switch"}',
                    '{"do": [{"device": "Oficina Tomi", "action": "on"}], "sure": true}'])
    loop, calls = _loop(tmp_path, {"tiny": lambda: LLMResponse(content=next(answers)),
                                   "cheap": LLMResponse(content="Listo.")})

    async def roster(tools):
        return DEVICES

    monkeypatch.setattr(fast_act, "roster", roster)
    cfg = _config(mode="shadow")
    cfg.agents.defaults.routing.fast_act = "shadow"
    RUNTIME.config = cfg
    out = await loop.process_direct("prendé la luz de la oficina", session_key="whatsapp-own:56999999999",
                                    channel="whatsapp", chat_id="56999999999")
    assert out.content == "Listo."
    path = tmp_path / "fast_act" / "shadow.jsonl"
    for _ in range(100):
        if path.exists():
            break
        await asyncio.sleep(0.02)
    row = json.loads(path.read_text().splitlines()[0])
    assert row["label"] == "action" and row["verdict"] == "engine_only"
    assert row["engine"]["do"] == [{"device": "Oficina Tomi", "action": "on"}]
    assert calls.count("tiny") == 2


async def test_off_runs_nothing(tmp_path):
    from household.test_loop_routing import _config, _loop

    from nanobot.household.runtime import RUNTIME
    from nanobot.providers.base import LLMResponse

    loop, calls = _loop(tmp_path, {"tiny": LLMResponse(content='{"label": "action"}'),
                                   "cheap": LLMResponse(content="Listo.")})
    RUNTIME.config = _config(mode="shadow")
    await loop.process_direct("prendé la luz", session_key="whatsapp-own:56999999999",
                              channel="whatsapp", chat_id="56999999999")
    await asyncio.sleep(0.05)
    assert calls.count("tiny") == 1 and not (tmp_path / "fast_act").exists()


def test_a_home_assistant_intent_counts_as_done_unless_it_failed():
    def call(n, name, args, answer):
        return [{"role": "assistant", "tool_calls": [{"id": f"h{n}", "function": {
                    "name": f"mcp_homeassistant_intent__{name}", "arguments": json.dumps(args)}}]},
                {"role": "tool", "tool_call_id": f"h{n}", "content": answer}]
    msgs = (call(1, "HassTurnOn", {"name": "Luz Paula"}, '{"success": true}')
            + call(2, "HassLightSet", {"name": "Oficina Tomi", "brightness": 30}, '{"success": true}')
            + call(3, "HassTurnOff", {"area": "Office"}, "Area 'Office' does not exist"))
    did = fast_act.alfred_did(msgs)
    assert did == [{"device": "Luz Paula", "action": "on", "via": "ha"},
                   {"device": "Oficina Tomi", "action": "brightness", "via": "ha", "value": 30}]
    assert fast_act.verdict([{"device": "Luz Paula", "action": "on"}], True, [], did[:1]) == "agree"

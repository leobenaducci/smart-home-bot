"""household: a fast path for device commands, measured before it is trusted.

"Prendé la luz de la oficina" costs a full turn today: the everyday model reads
the whole prompt, calls `find`, then `set`, then writes a sentence -- 8 to 30
seconds for something a switch does in one. This module is the decision half
of the shortcut: the local model the router already asks (``classifierModel``)
reads the message beside a short list of the house's devices and answers which
devices and what to do, and whether it is sure. Code then checks that answer --
every device is in the list, the action is on that device's list, nothing that
locks or opens -- because a small model deciding is fine and a small model
acting on its own say-so is not.

``routing.fastAct`` says what happens with it:

- ``off`` (default): nothing runs.
- ``shadow``: the engine runs *beside* the turn, in the background, on turns
  the classifier labelled ``action``. The turn never waits for it and nothing
  it decides is done. When the turn ends, what Alfred actually did through
  the devices tool is written next to it, one JSON line per turn, in
  ``<workspace>/fast_act/shadow.jsonl``. Agreement there is what would justify
  an ``active`` mode, which does not exist yet.

The device list comes from the devices MCP server's own ``find`` -- the names
Alfred would see -- and is kept for a minute.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

from loguru import logger

FIND_TOOL = "mcp_devices_find"
SET_TOOL = "mcp_devices_set"
# Home Assistant's own intents, which Alfred still reaches for: the same
# switch by another road, so the shadow log counts it as done.
HA_INTENTS = {"mcp_homeassistant_intent__HassTurnOn": "on", "mcp_homeassistant_intent__HassTurnOff": "off",
              "mcp_homeassistant_intent__HassLightSet": "brightness"}
ROSTER_TTL_S = 60.0
LOG_MAX_BYTES = 5 * 1024 * 1024
# Asked of nobody but a person: the engine never names these, whatever it says.
NEVER_KINDS = {"lock", "cover", "climate", "vacuum", "camera", "sensor", "binary_sensor", "button"}
# What a one-line command can mean. identify and target_temperature stay with Alfred.
FAST_ACTIONS = ("on", "off", "toggle", "brightness", "color", "temperature")

_PROMPT = """You turn a household's request into actions on its devices, or say it is not one. Answer with ONE JSON line and nothing else:
{{"do": [{{"device": "<a name copied exactly from the list>", "action": "on" | "off" | "toggle" | "brightness" | "color" | "temperature", "value": <number, only for brightness 0-100 or temperature in kelvin>, "rgb": [r, g, b] (only for color)}}], "sure": true | false}}

Rules:
- Only devices in the list, names copied exactly. "the kitchen lights" / "apagá el living" means every light in that room: list each one.
- Not a direct command to switch or adjust devices now -- a question ("¿está prendida...?"), a condition ("si no hay nadie..."), a time ("en 10 minutos", "a las 8"), a complaint, anything else -> {{"do": [], "sure": false}}.
- "sure": true only when every device you list is clearly the one meant. If a name could be several devices and the request does not say which, false.

Devices (name | room | kind | state | actions):
{roster}

Message: {message}
"""

_ROSTER: dict[str, Any] = {"at": 0.0, "devices": []}


# --- pure parts ------------------------------------------------------------

def fold(text: Any) -> str:
    return unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower().strip()


def roster_from_find(text: Any) -> list[dict]:
    """The devices in a ``find`` answer (the MCP tool's text), or []."""
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except (TypeError, ValueError):
        return []
    devices = (data or {}).get("devices") if isinstance(data, dict) else None
    return [d for d in devices or [] if isinstance(d, dict) and d.get("name")]


def roster_lines(devices: list[dict]) -> str:
    rows = []
    for d in devices:
        if d.get("kind") in NEVER_KINDS or d.get("missing"):
            continue
        acts = [a for a in d.get("actions") or [] if a in FAST_ACTIONS]
        if not acts:
            continue
        rows.append(" | ".join([d["name"], d.get("room") or "-", d.get("kind") or "-",
                                str(d.get("state") or "-"), ",".join(acts)]))
    return "\n".join(rows)


def parse_decision(text: str | None) -> dict | None:
    """The first JSON object in the answer that has a ``do`` list, or None."""
    if not text:
        return None
    for start in [m.start() for m in re.finditer(r"\{", text)]:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                    except ValueError:
                        break
                    if isinstance(obj, dict) and isinstance(obj.get("do"), list):
                        return obj
                    break
    return None


def check(decision: dict | None, devices: list[dict]) -> tuple[list[dict], list[str]]:
    """(the actions that survive, what was wrong). Anything wrong makes the
    decision unusable as a whole; the survivors are kept only to measure."""
    if decision is None:
        return [], ["no answer"]
    by_name = {fold(d["name"]): d for d in devices}
    ok, problems = [], []
    for item in decision.get("do") or []:
        if not isinstance(item, dict):
            problems.append("not an object")
            continue
        dev = by_name.get(fold(item.get("device")))
        action = str(item.get("action") or "")
        if dev is None:
            problems.append(f"no device {item.get('device')!r}")
        elif dev.get("kind") in NEVER_KINDS:
            problems.append(f"{dev['name']} is a {dev.get('kind')}")
        elif action not in FAST_ACTIONS or action not in (dev.get("actions") or []):
            problems.append(f"{dev['name']} cannot {action!r}")
        elif action == "brightness" and not isinstance(item.get("value"), (int, float)):
            problems.append("brightness without a value")
        else:
            step = {"device": dev["name"], "action": action}
            if item.get("value") is not None:
                step["value"] = item["value"]
            if item.get("rgb") is not None:
                step["rgb"] = item["rgb"]
            ok.append(step)
    return ok, problems


def _args(call: dict) -> dict:
    raw = (call.get("function") or {}).get("arguments")
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except ValueError:
        return {}


def alfred_did(messages: list[dict]) -> list[dict]:
    """What the turn actually did to devices: one ``{device, action[, value]}``
    per device a ``set`` reported done, read from the tool's own answers so a
    room or a floor counts as the lights it hit -- and each Home Assistant
    turn-on/off/brightness intent that did not answer an error, marked
    ``via: ha`` (HA names a device as home-devices does when it came from HA)."""
    results = {m.get("tool_call_id"): m.get("content") for m in messages if m.get("role") == "tool"}
    out = []
    for m in messages:
        if m.get("role") != "assistant":
            continue
        for call in m.get("tool_calls") or []:
            name = (call.get("function") or {}).get("name")
            if name in HA_INTENTS:
                args, answer = _args(call), str(results.get(call.get("id")) or "")
                if not args.get("name") or re.search(r"error|failed|not found|does not exist", answer, re.I):
                    continue
                step = {"device": args["name"], "action": HA_INTENTS[name], "via": "ha"}
                if name.endswith("LightSet"):
                    if args.get("brightness") is None:
                        continue
                    step["value"] = args["brightness"]
                out.append(step)
                continue
            if name != SET_TOOL:
                continue
            args = _args(call)
            items = args.get("do") if isinstance(args.get("do"), list) else [args]
            try:
                done = json.loads(results.get(call.get("id")) or "{}").get("done") or []
            except (ValueError, AttributeError):
                done = []
            done = [r for r in done if isinstance(r, dict) and "error" not in r]
            actions = {str(i.get("action")) for i in items if isinstance(i, dict)}
            for n, r in enumerate(done):
                item = items[n] if len(items) == len(done) else (items[0] if len(actions) == 1 else {})
                step = {"device": r.get("name"), "action": item.get("action")}
                if item.get("value") is not None:
                    step["value"] = item.get("value")
                out.append(step)
    return out


def _key(step: dict) -> tuple:
    value = step.get("value")
    return (fold(step.get("device")), str(step.get("action") or ""),
            round(float(value)) if isinstance(value, (int, float)) else None)


def verdict(engine: list[dict], sure: bool, problems: list[str], alfred: list[dict]) -> str:
    """One word for the shadow log. ``agree`` is the only one that would have
    been safe to act on; ``held_back`` means the engine knew not to."""
    usable = sure and engine and not problems
    if not usable:
        return "held_back" if alfred else "both_passed"
    if not alfred:
        return "engine_only"
    return "agree" if sorted(map(_key, engine)) == sorted(map(_key, alfred)) else "differ"


# --- the shadow run --------------------------------------------------------

async def roster(tools: Any) -> list[dict]:
    """The device list, from the devices tool, at most a minute old."""
    now = time.monotonic()
    if _ROSTER["devices"] and now - _ROSTER["at"] < ROSTER_TTL_S:
        return _ROSTER["devices"]
    if tools is None or not tools.has(FIND_TOOL):
        return []
    devices = roster_from_find(await tools.execute(FIND_TOOL, {}))
    if devices:
        _ROSTER.update(at=now, devices=devices)
    return devices


async def decide(provider: Any, model: str, text: str, devices: list[dict], *,
                 timeout_s: float = 10.0, reasoning_effort: str | None = "none") -> dict:
    """The engine's answer, checked. Never raises: a failure is a record."""
    started = time.monotonic()
    rows = roster_lines(devices)
    out: dict[str, Any] = {"do": [], "sure": False, "problems": [], "ms": 0.0}
    if not rows:
        out["problems"] = ["no devices"]
        return out
    prompt = _PROMPT.format(roster=rows, message=json.dumps(text[:600], ensure_ascii=False))
    try:
        response = await asyncio.wait_for(
            provider.chat(messages=[{"role": "user", "content": prompt}], model=model,
                          max_tokens=300, temperature=0.0, reasoning_effort=reasoning_effort),
            timeout=timeout_s)
        raw = getattr(response, "content", None) or ""
    except Exception as e:  # measured, never in the way
        out["problems"] = [f"{type(e).__name__}: {e}"[:160]]
        out["ms"] = round((time.monotonic() - started) * 1000, 1)
        return out
    decision = parse_decision(raw)
    ok, problems = check(decision, devices)
    out.update(do=ok, sure=bool((decision or {}).get("sure")), problems=problems,
               ms=round((time.monotonic() - started) * 1000, 1))
    if decision is None:
        out["raw"] = raw[:200]
    return out


def shadow_start(loop: Any, classifier: Any, text: str) -> asyncio.Task | None:
    """Start the engine beside the turn. The task is the turn's to collect."""
    if classifier is None or not (text or "").strip():
        return None

    async def run() -> dict:
        try:
            devices = await roster(getattr(loop, "tools", None))
        except Exception as e:
            return {"do": [], "sure": False, "problems": [f"roster: {e}"[:160]], "ms": 0.0}
        return await decide(classifier.provider, classifier.model, text, devices,
                            reasoning_effort=classifier.reasoning_effort)

    return asyncio.create_task(run())


def record(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
        path.replace(path.with_suffix(".jsonl.1"))
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


async def shadow_finish(task: asyncio.Task | None, *, path: Path, text: str, label: str,
                        messages: list[dict], seconds: float, stop_reason: str) -> None:
    """Write the engine's answer next to what the turn did. Waits for the
    engine if it is still thinking; the person already has their answer."""
    alfred = alfred_did(messages)
    if task is None and not alfred:
        return
    engine = {"do": [], "sure": False, "problems": ["not asked"], "ms": 0.0}
    if task is not None:
        try:
            engine = await asyncio.wait_for(task, timeout=30)
        except Exception as e:
            engine = {"do": [], "sure": False, "problems": [f"{type(e).__name__}"], "ms": 0.0}
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "text": text[:300],
        "label": label,
        "engine": engine,
        "alfred": {"do": alfred, "seconds": round(seconds, 1), "stop": stop_reason},
        "verdict": verdict(engine["do"], engine["sure"], engine["problems"], alfred)
                   if task is not None else "not_asked",
    }
    try:
        record(path, entry)
    except OSError as e:
        logger.warning("fast_act: could not record the shadow run: {}", e)

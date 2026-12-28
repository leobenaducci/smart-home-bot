#!/usr/bin/env python3
"""The Models page's switch between Claude and ChatGPT (docs/chatgpt.md).

Run: python admin/test_switch.py

A switch takes effect while everything runs, so two things can go wrong
quietly: the file the assistants read not saying what the config says, and a
deploy asked for that nobody needs -- or not asked for when somebody does.
"""
import json
import os
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
tmp = pathlib.Path(tempfile.mkdtemp(prefix="switch-admin-"))
os.environ.update(HOME_STACK_CONFIG=str(tmp / "home-stack.yml"), HOME_STACK_STATE_DIR=str(tmp),
                  HOME_STACK_CACHE=str(tmp), HOME_STACK_SECRETS=str(tmp / "s.env"),
                  HOME_STACK_SHARED_STATE=str(tmp / "shared"))
(tmp / "shared").mkdir()
(tmp / "s.env").write_text("ANTHROPIC_API_KEY=a\nOPENAI_API_KEY=o\n")
CONFIG = """\
locale: {default: en}
assistant:
  models:
    everyday: openai:gpt-6-luna   # kept
    powerful: anthropic:claude-sonnet-5-6
    planner: anthropic:claude-haiku-5-5
    designer: openai:gpt-6.2-sol
    doctor: nanogpt:some/model
    programmer: anthropic:claude-opus-5-6
cloud:
  opencode:
    enabled: true
    model: anthropic/claude-opus-5-6
    primary: local
    secondary: anthropic/claude-opus-5-6
    fallback: {model: /var/lib/home-stack/models/hf/x.gguf, engine: strata, harness: omp}
"""
(tmp / "home-stack.yml").write_text(CONFIG)

import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


A.app.config["TESTING"] = True
A.app.before_request_funcs[None] = [f for f in A.app.before_request_funcs.get(None, [])
                                    if f.__name__ == "guard_state_changing_requests"]
c = A.app.test_client()
with c.session_transaction() as s:
    s["_csrf"] = "tok"


def post(path, **form):
    return c.post(path, data={"_csrf": "tok", **form})


def live():
    try:
        return json.loads((tmp / "shared/live-models.json").read_text())
    except OSError:
        return {}


def flashes():
    with c.session_transaction() as s:
        return [m for _, m in s.pop("_flashes", [])]


card = A._switch_card(A.load_config())
check("the roles it covers, on what they run", {r["id"]: r["current"] for r in card["rows"]} == {
    "everyday": "openai:gpt-6-luna", "powerful": "anthropic:claude-sonnet-5-6", "designer": "openai:gpt-6.2-sol",
    "doctor": "nanogpt:some/model", "programmer": "anthropic:claude-opus-5-6"}, card["rows"])
check("the models by name", [o["name"] for o in card["options"]] == [
    "Claude Haiku 5.5", "Claude Sonnet 5.6", "Claude Opus 5.6", "GPT-6 Luna", "GPT-6.1 Terra", "GPT-6.2 Sol",
    "GPT-6.3 Astra"], card["options"])

r = post("/models/switch", role="designer", model="anthropic:claude-opus-5-6")
check("a switch is written for the assistants to read", r.status_code == 302
      and live().get("designer") == {"model": "claude-opus-5-6", "provider": "anthropic"}, live())
check("  and in the config, whose comments stay", "designer: anthropic:claude-opus-5-6" in
      (tmp / "home-stack.yml").read_text() and "# kept" in (tmp / "home-stack.yml").read_text())
check("  no deploy is asked for", A.load_pending() == [], A.load_pending())
check("  and it says so", flashes() == ["Designer is on Claude Opus 5.6 from the next message."])

post("/models/switch", role="programmer", model="openai:gpt-6.2-sol")
oc = A.load_config()["cloud"]["opencode"]
check("the Programmer moves on omp too, and the order stays",
      (oc["model"], oc["primary"], oc["secondary"]) == ("openai/gpt-6.2-sol", "local", "openai/gpt-6.2-sol")
      and live()["programmer_omp"]["model"] == "openai/gpt-6.2-sol"
      and live()["programmer"]["model"] == "gpt-6.2-sol" and A.load_pending() == [], (dict(oc), A.load_pending()))

flashes()
for role, model in (("designer", "openai:gpt-9"), ("planner", "openai:gpt-6-luna"), ("private", "openai:gpt-6-luna")):
    was = live()
    post("/models/switch", role=role, model=model)
    check(f"refused: {role} on {model}", live() == was and "Not switched" in (flashes() or [""])[0])
check("a request without the page's token is refused",
      c.post("/models/switch", data={"role": "designer", "model": "openai:gpt-6.2-sol"}).status_code == 403)

post("/models", action="save", **{"model:teacher": "anthropic:claude-sonnet-5-6"})
check("the full list writes it as well", live().get("teacher", {}).get("model") == "claude-sonnet-5-6"
      and A.load_pending() == [], (live(), A.load_pending()))
post("/models", action="save", **{"model:planner": "openai:gpt-6-luna"})
check("  a role read at deploy still asks for one", "nanobot" in A.load_pending(), A.load_pending())
A.save_pending([])
post("/models", action="save", **{"model:designer": "nanogpt:some/model"})
check("  and so does another provider, the old model answering until then",
      "nanobot" in A.load_pending() and "designer" not in live(), (A.load_pending(), live()))

A.save_pending([])
(tmp / "shared/live-models.json").unlink()
(tmp / "shared").rmdir()
flashes()
post("/models/switch", role="everyday", model="anthropic:claude-haiku-5-5")
check("where the file cannot be written, it is a deploy like any other",
      "nanobot" in A.load_pending() and "deploy" in (flashes() or [""])[0], A.load_pending())
(tmp / "s.env").write_text("ANTHROPIC_API_KEY=a\n")
check("a maker with no key is not on offer", not any(
    o["id"].startswith("openai:") for o in A._switch_card(A.load_config())["options"]))

print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("all checks passed")

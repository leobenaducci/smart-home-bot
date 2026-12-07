#!/usr/bin/env python3
"""everyday-local.py: the card's lowest tenant steps aside for everybody.

Plain script, like the other deploy suites: ./.venv/bin/python deploy/test_everyday_local.py
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("everyday_local", HERE / "host" / "everyday-local.py")
E = importlib.util.module_from_spec(spec)
spec.loader.exec_module(E)

failures = 0


def check(name, ok, detail=""):
    global failures
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"   {detail}"))
    failures += 0 if ok else 1


IDLE = {"studio": {"running": False, "worker": False, "queued": 0}, "reservations": []}


def card(**studio):
    return {"studio": {**IDLE["studio"], **studio}, "reservations": []}


check("an idle card is nobody's", E.wanted_by_others(IDLE) == "")
check("a running Studio job wants it", E.wanted_by_others(card(running=True)) != "")
check("so do queued jobs", E.wanted_by_others(card(queued=2)) != "")
check("and the Studio's worker", E.wanted_by_others(card(worker=True)) != "")
waiting = {**IDLE, "reservations": [{"holder": "Programmer", "state": "waiting"}]}
check("a reservation waiting for the card wants it", "Programmer" in E.wanted_by_others(waiting))
granted = {**IDLE, "reservations": [{"holder": "the benchmark", "state": "granted"}]}
check("and one holding it", "benchmark" in E.wanted_by_others(granted))
lease = {**IDLE, "reservations": [{"holder": "a picture queue", "state": "lease", "card": False}]}
check("a lease only queues pictures: it never takes the card", E.wanted_by_others(lease) == "")


# step(): the decisions, with the card, docker and nvidia-smi faked.
class Fake:
    def __init__(self, card, up=False, used=300):
        self.card, self.up, self.used, self.calls = card, up, used, []

    def install(self):
        E.studio_card = lambda: self.card
        E.running = lambda: self.up
        E.card_used_mb = lambda: self.used
        E.start = lambda: (self.calls.append("start"), setattr(self, "up", True))
        E.stop = lambda why: (self.calls.append("stop"), setattr(self, "up", False))
        E.write_state = lambda **kw: None


E.SETTLE_S = 120
f = Fake(IDLE); f.install()
since = E.step(None, 1000.0)
check("a card that just became free is not taken at once", f.calls == [] and since == 1000.0, f.calls)
E.step(since, 1060.0)
check("nor a minute later", f.calls == [], f.calls)
E.step(since, 1121.0)
check("it is taken once it has been free for SETTLE_S", f.calls == ["start"], f.calls)

f = Fake(waiting, up=True); f.install()
check("somebody waiting: the model goes at once, and the clock restarts",
      E.step(500.0, 2000.0) is None and f.calls == ["stop"], f.calls)

f = Fake(card(queued=1), up=False); f.install()
E.step(None, 3000.0)
check("nothing to stop when it is not up", f.calls == [], f.calls)

f = Fake(IDLE, up=False, used=9000); f.install()
E.step(0.0, 5000.0)
check("memory somebody else holds without a reservation: not started on top of it",
      f.calls == [], f.calls)

f = Fake(None, up=True); f.install()
E.step(0.0, 6000.0)
check("the Studio not answering: left as it is, neither started nor stopped", f.calls == [], f.calls)

# The Programmer's model kept loaded: a unit, its own reservation ignored.
E.IGNORE_HOLDERS = {"Programmer"}
mine = {**IDLE, "reservations": [{"holder": "Programmer", "state": "granted"}]}
check("its own reservation is not somebody else wanting the card", E.wanted_by_others(mine) == "")
check("  anybody else's still is", E.wanted_by_others(granted) != "")
E.IGNORE_HOLDERS = set()

E.UNIT, E.MODEL_UNIT, E.RETRY_S, E._last_start = "programmer-local-keep.service", "programmer-local.service", 600, 0.0
f = Fake(IDLE, up=False, used=9000); f.install()
E.unit_up = lambda unit: unit == "programmer-local.service"
E.step(1.0, 10000.0)
check("the model already up for a turn is its own memory, not foreign: the keep unit starts",
      f.calls == ["start"], f.calls)
f.up = False; f.calls.clear()
E.step(1.0, 10030.0)
check("  a unit that did not come up is not started again every round", f.calls == [], f.calls)
E.step(1.0, 10700.0)
check("  but is after RETRY_S", f.calls == ["start"], f.calls)
E.unit_up = lambda unit: False
f = Fake(IDLE, up=False, used=9000); f.install(); E._last_start = 0.0
E.step(1.0, 20000.0)
check("  memory with the model's unit down is still somebody else's", f.calls == [], f.calls)
E.UNIT, E.MODEL_UNIT = "", ""

_real_run = E.subprocess.run
E.subprocess.run = lambda argv, **k: E.subprocess.CompletedProcess(argv, 0,
    "2080 programmer-local-keep.service start waiting\n2081 programmer-local.service start running\n", "")
check("a keep unit waiting for its model to load counts as on its way, not down",
      E.start_queued("programmer-local-keep.service") and not E.start_queued("other.service"))
E.subprocess.run = _real_run

# start(): what the container is given.
import subprocess as _sp
import tempfile as _tf
import os as _os
import shutil as _shutil
_runs = []
_real = _sp.run
_env_before = dict(_os.environ)
# A fresh copy: the checks above replaced start() with a fake.
E = importlib.util.module_from_spec(spec)
spec.loader.exec_module(E)
_sp.run = lambda argv, **k: _runs.append(argv) or _sp.CompletedProcess(argv, 0, "", "")
try:
    _folder = _tf.mkdtemp(prefix="UD-Q4_K_XL-")
    E.ENV.update({"MODEL": _folder, "API_KEY": "k", "IMAGE": "img", "BUILD": "UD-Q4_K_XL",
                  "STRATA_SET": "prompt-cache-every=4096 prompt-cache-tail=1"})
    E.start()
    _argv = next(a for a in _runs if a[:3] == ["docker", "run", "-d"])
    check("a folder of GGUF files is mounted whole, as the model path",
          f"{_folder}:/models:ro" in _argv and "MODEL_PATH=/models" in _argv, _argv)
    check("  with the engine settings and the build it is named by",
          "STRATA_SET=prompt-cache-every=4096 prompt-cache-tail=1" in _argv and "MODEL=UD-Q4_K_XL" in _argv, _argv)
    _runs.clear()
    _pack = _folder + "/Qwen4-35B-A3B-Compact.strata"
    open(_pack, "w").close()
    E.ENV.update({"MODEL": _pack}); E.ENV.pop("STRATA_SET")
    E.start()
    _argv = next(a for a in _runs if a[:3] == ["docker", "run", "-d"])
    check("a .strata pack is still mounted as one file", f"MODEL_PATH=/models/Qwen4-35B-A3B-Compact.strata" in _argv
          and not any(str(x).startswith("STRATA_SET=") for x in _argv), _argv)
    _runs.clear()
    E.ENV.update({"MODEL": _folder + "/nope"})
    E.start()
    check("a model that is not there is not started (docker would make an empty folder there)",
          not any(a[:3] == ["docker", "run", "-d"] for a in _runs), _runs)
finally:
    _sp.run = _real
    _os.environ.clear(); _os.environ.update(_env_before)
    _shutil.rmtree(_folder, ignore_errors=True)

print("\nall checks passed" if not failures else f"\n{failures} check(s) failed")
sys.exit(1 if failures else 0)

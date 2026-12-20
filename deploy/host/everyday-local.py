#!/usr/bin/env python3
"""Everyday Alfred's local model: on the Studio's card whenever nobody else wants it.

The card is the Studio's, and anything else that wants it reserves it there
(home-studio's gpu.py). This model never does: it is the card's lowest tenant.
It runs while the Studio has no job, no worker and nobody holds or waits for a
reservation, and it is stopped the moment any of those appears -- the Studio
does not start a job or grant a reservation while something else holds more
than FOREIGN_MB of the card, so stopping here is what lets them through. An
assistant that finds the model gone runs the turn on its cloud model instead
(nanobot's `localFirst`); it never waits for this one.

Settings come from the environment (everyday-local.env, written by the
deployer from `cloud.everyday_local`). Stdlib only: it runs on the host, like
programmer-local-lan-gate.py.

The same loop keeps the Programmer's local model loaded while the card is free
(`cloud.opencode.fallback.keep_loaded`, programmer-local-warm.service). There
it starts and stops a systemd user unit (UNIT) instead of a container of its
own -- programmer-local-keep.service, which holds the model up through the
Programmer's usual reservation -- and does not count that reservation
(IGNORE_HOLDERS) as somebody else wanting the card, nor the model's memory
when the model's own unit (MODEL_UNIT) is what holds it. A Programmer turn in
progress keeps the model past a stop, as it always has; the card goes back
when the turn is done.

  everyday-local.py run      the loop (the unit's main process)
  everyday-local.py status   one line: what the card is doing and why
"""
from __future__ import annotations

import json
import os
import signal
import ssl
import subprocess
import sys
import time
import urllib.request

ENV = os.environ
CONTAINER = ENV.get("CONTAINER", "everyday-local")
POLL_S = float(ENV.get("POLL_S", "3"))
# How long the card has to have been free before the model starts: a Studio
# worker that has just gone often comes back for the next job, and a start
# costs minutes of loading.
SETTLE_S = float(ENV.get("SETTLE_S", "120"))
# What the Studio counts as "nothing else on the card" (manager.FOREIGN_MB).
FOREIGN_MB = int(ENV.get("FOREIGN_MB", "1500"))
STOP_GRACE_S = int(ENV.get("STOP_GRACE_S", "15"))
STATE_FILE = ENV.get("STATE_FILE", "")
# A systemd user unit to start and stop instead of the container (see above).
UNIT = ENV.get("UNIT", "")
# Reservations that are this tenant's own: not "somebody else" wanting the card.
IGNORE_HOLDERS = {h.strip() for h in ENV.get("IGNORE_HOLDERS", "").split(",") if h.strip()}
# The unit that runs the model UNIT keeps up: its memory on the card is not foreign.
MODEL_UNIT = ENV.get("MODEL_UNIT", "")
# A unit that did not come up is tried again after this long, not every round:
# each try reserves the card and starts loading.
RETRY_S = float(ENV.get("RETRY_S", "600"))
_last_start = 0.0

_running = True


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def studio_card() -> dict | None:
    """The Studio's own account of the card (GET /api/gpu), or None when it
    cannot be asked. Same headers as programmer-local.sh."""
    url, secret = ENV.get("STUDIO_URL", "").rstrip("/"), ENV.get("STUDIO_SECRET", "")
    if not url or not secret:
        return None
    req = urllib.request.Request(url + "/api/gpu", headers={
        "X-Studio-Secret": secret, "X-Studio-User": ENV.get("TENANT_USER", "everyday-local"),
        "X-Studio-Name": ENV.get("TENANT_NAME", "Everyday Alfred"), "X-Studio-Admin": "1"})
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE   # the house's own certificate
    try:
        with urllib.request.urlopen(req, timeout=5, context=ctx) as r:
            return json.load(r)
    except Exception as exc:  # noqa: BLE001 -- any failure is "cannot ask"
        log(f"cannot ask the Studio: {exc}")
        return None


def wanted_by_others(card: dict) -> str:
    """Why somebody else needs the card now, or "" when nobody does."""
    studio = card.get("studio") or {}
    if studio.get("running"):
        return "a Studio job is running"
    if studio.get("queued"):
        return "Studio jobs are queued"
    if studio.get("worker"):
        return "the Studio's worker is up"
    for r in card.get("reservations") or []:
        if r.get("card", True) is False:          # a lease queues pictures, it never takes the card
            continue
        if r.get("holder") in IGNORE_HOLDERS:     # this tenant's own reservation
            continue
        if r.get("state") in ("granted", "waiting"):
            return f"{r.get('holder') or 'somebody'} {r.get('state')} for the card"
    return ""


def card_used_mb() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "-i", ENV.get("GPU", "1"), "--query-gpu=memory.used",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             timeout=10).stdout.strip()
        return int(out.splitlines()[0])
    except Exception:  # noqa: BLE001
        return None


def unit_up(unit: str) -> bool:
    """Started or still starting: a model loading behind its reservation is
    not "down", or every round would start it again."""
    out = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True)
    return out.stdout.strip() in ("active", "activating")


def start_queued(unit: str) -> bool:
    """A start job waiting for the model it needs: the unit reads "inactive"
    until the model is up, but it is on its way."""
    out = subprocess.run(["systemctl", "--user", "list-jobs", "--no-legend"],
                         capture_output=True, text=True)
    return any(f.split()[1:3] == [unit, "start"] for f in out.stdout.splitlines() if len(f.split()) > 2)


def running() -> bool:
    if UNIT:
        return unit_up(UNIT) or start_queued(UNIT)
    out = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER],
                         capture_output=True, text=True)
    return out.returncode == 0 and out.stdout.strip() == "true"


def start() -> None:
    if UNIT:
        r = subprocess.run(["systemctl", "--user", "start", "--no-block", UNIT], capture_output=True, text=True)
        log(f"started {UNIT}" if r.returncode == 0 else f"could not start {UNIT}: {r.stderr.strip()[:300]}")
        return
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    model = ENV["MODEL"]
    if not os.path.exists(model):
        # Not started: docker would make an empty root-owned folder at the path
        # and mount that from then on, and Strata would refuse it every time.
        log(f"not started: {model} is not there")
        return
    if os.path.isdir(model):
        # A folder of GGUF files (Unsloth's split shards): mounted whole.
        mounts, model_path = ["-v", f"{model}:/models:ro"], "/models"
    else:
        folder = os.path.dirname(model)
        mounts, model_path = ["-v", f"{model}:/models/{os.path.basename(model)}:ro"], \
            f"/models/{os.path.basename(model)}"
        # The files a .strata pack reads beside it: the PLE table and the tokenizer.
        for extra in filter(None, ENV.get("EXTRA_FILES", "").split(":")):
            path = os.path.join(folder, extra)
            if os.path.exists(path):
                mounts += ["-v", f"{path}:/models/{extra}:ro"]
    networks = ENV.get("NETWORKS", "nanobot-net").split()
    argv = ["docker", "run", "-d", "--rm", "--name", CONTAINER, "--gpus", f"device={ENV.get('GPU', '1')}",
            "--network", networks[0], "--ulimit", "memlock=-1:-1", "--shm-size", "2g",
            "--stop-timeout", str(STOP_GRACE_S), "-v", f"{CONTAINER}-strata:/data", *mounts,
            "-e", f"MODEL_PATH={model_path}", "-e", f"API_KEY={ENV['API_KEY']}",
            "-e", f"CONTEXT={ENV.get('CONTEXT', '32768')}", "-e", f"PARALLEL={ENV.get('PARALLEL', '2')}",
            "-e", f"KV={ENV.get('KV', 'int8')}", "-e", "TUNE=skip", "-e", "VISION=off"]
    for key in ("FAMILY", "BUILD", "DRAFTING", "STRATA_SET"):
        if ENV.get(key):
            argv += ["-e", f"{'MODEL' if key == 'BUILD' else key}={ENV[key]}"]
    argv.append(ENV["IMAGE"])
    r = subprocess.run(argv, capture_output=True, text=True)
    if r.returncode != 0:
        log(f"could not start: {r.stderr.strip()[:300]}")
        return
    for net in networks[1:]:
        subprocess.run(["docker", "network", "connect", net, CONTAINER], capture_output=True)
    log(f"started {os.path.basename(model)} on card {ENV.get('GPU', '1')}")


def stop(why: str) -> None:
    log(f"giving the card back: {why}")
    if UNIT:
        subprocess.run(["systemctl", "--user", "stop", "--no-block", UNIT], capture_output=True)
        return
    subprocess.run(["docker", "stop", "-t", str(STOP_GRACE_S), CONTAINER], capture_output=True)
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


def write_state(**state) -> None:
    if not STATE_FILE:
        return
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"at": int(time.time()), **state}, f)
    os.replace(tmp, STATE_FILE)


def step(free_since: float | None, now: float) -> float | None:
    """One round: stop for anybody who wants the card, start once it has been
    free for SETTLE_S. Returns when the card became free (None: it is not)."""
    card = studio_card()
    up = running()
    if card is None:
        # Nobody to ask: the Studio is what lends the card, so nothing can
        # come for it either. Leave things as they are.
        write_state(running=up, why="the Studio does not answer")
        return free_since
    why = wanted_by_others(card)
    if why:
        if up:
            stop(why)
        write_state(running=False, why=why)
        return None
    free_since = free_since or now
    if not up and now - free_since >= SETTLE_S:
        global _last_start
        if UNIT and now - _last_start < RETRY_S:
            write_state(running=False, why=f"{UNIT} did not come up; trying again shortly")
            return free_since
        used = card_used_mb()
        if used is not None and used > FOREIGN_MB and not (MODEL_UNIT and unit_up(MODEL_UNIT)):
            write_state(running=False, why=f"{used} MB on the card belong to something else")
            return free_since
        _last_start = now
        start()
    write_state(running=running(), why="" if up else "waiting for the card to settle")
    return free_since


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        card = studio_card()
        print(("up" if running() else "down") + "; " +
              ("Studio unreachable" if card is None else (wanted_by_others(card) or "card free")))
        return 0

    def _quit(*_):
        global _running
        _running = False
    signal.signal(signal.SIGTERM, _quit)
    signal.signal(signal.SIGINT, _quit)
    free_since = None
    while _running:
        try:
            free_since = step(free_since, time.time())
        except Exception as exc:  # noqa: BLE001 -- the loop must not die
            log(f"round failed: {exc}")
        for _ in range(int(POLL_S * 10)):
            if not _running:
                break
            time.sleep(0.1)
    if running():
        stop("the service is stopping")
    return 0


if __name__ == "__main__":
    sys.exit(main())

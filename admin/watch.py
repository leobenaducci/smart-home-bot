"""Is everything all right? The watcher behind the Health page (docs/admin.md).

Every few minutes it looks at the house the way a person would find out, keeps
one entry per *problem* in a small file, and tells the admins once when a
problem has lasted and once when it is over. In one week of December 2026 an
account ran out of credit, a disk filled, two cameras died, the local model was
off and the voice stopped, and the family found every one of them first.

Two rules hold everywhere here:

- **A check asserts a payload**, never "something answered". The services use
  the manifest's own `verify:` checks, run by the deployer's own `verify()`.
- **A check that could not look says so** (`Unknown`). It never reports "fine":
  what it knew before stays as it was, and the page names what it cannot see.

No Flask in here: app.py passes in what the page already has (`host`), and
`step()` -- what is told, and when -- is a function of its arguments.
"""
from __future__ import annotations

import base64
import calendar
import concurrent.futures
import datetime
import functools
import hashlib
import importlib.util
import io
import json
import os
import re
import ssl
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

MIN, HOUR, DAY = 60, 3600, 86400

# `services.admin.health` in the site config; every one has a default.
DEFAULTS = {"every_minutes": 5, "disk_warn_gb": 30, "disk_urgent_gb": 8,
            "camera_hours": 3, "backup_days": 0, "memory_errors_day": 10}
# How long each kind lasts before anybody's phone rings. Long enough not to be
# a restart, a router reboot or a deploy; a full disk does not wait.
WAIT = {"service_down": 10 * MIN, "service_loop": 5 * MIN,
        "disk_low": 30 * MIN, "disk_low_data": 30 * MIN, "disk_full": 0, "disk_full_data": 0,
        "model_down": 15 * MIN, "voice_silent": 10 * MIN, "voice_deaf": 10 * MIN,
        "voice_backup": HOUR, "camera": 3 * HOUR,
        "backup_none": 2 * DAY, "backup_old": HOUR, "backup_unverified": HOUR,
        "provider_credit": 0, "provider_down": 0, "memory_worn": 0, "memory_broken": 0}
RANK = {"": 0, "warn": 1, "urgent": 2}
CLEAR_S = 15 * MIN          # gone this long before it is over: a flap is one problem
SPEECH_EVERY_S = 30 * MIN   # it speaks and listens for real, so less often while it works
FRESH_S = 10 * MIN          # a container this new is a deploy still settling
RETRY_S = 3                 # before a check that failed is asked its second time
MANY = 3                    # more than this at once is one push: something bigger broke
LOOP_RESTARTS, LOOP_WINDOW_S = 3, 30 * MIN
# The manifest's checks that cost nothing to repeat. `chat_completion` is a paid
# model turn, the scripts are minutes of work, `container_env_absent` is about
# what a deploy shipped.
CHEAP = ("http", "https_resolve", "mqtt_roundtrip", "container_healthy")
# A service that cannot be well while another is not: one cause, one problem.
FOLLOWS = {"alfred-mcp": "nanobot"}
VOICE = ("home-voice", "faster-whisper", "audio-cpp")
# Services whose absence the catalogue can put in the family's words
# (`admin.health.family.<name>`); any other is "whatever uses it".
FAMILY = ("alfred-mcp", "audio-cpp", "cloud-proxy", "crawl4ai", "faster-whisper", "git-server",
          "home-cameras", "home-core", "home-devices", "home-paperless", "home-search", "home-studio", "home-voice", "homeassistant",
          "local-proxy", "mqtt", "n8n", "nanobot", "nanobot-house", "nodered", "ntfy", "tracker")


# Where Linux counts the mistakes of error-correcting memory, and what says the
# machine restarted, which sets those counts back to zero.
EDAC, BOOT_ID = Path("/sys/devices/system/edac/mc"), Path("/proc/sys/kernel/random/boot_id")
MEMORY_KEEP_S = 30 * DAY    # an error that could not be corrected is remembered this long


class Unknown(Exception):
    """The check could not look, which is not the same as finding nothing."""


class _Quiet:
    """The deployer talks to a terminal; there is none here."""

    def __getattr__(self, _name):
        return lambda *a, **k: None


def problem(pid: str, kind: str, level: str = "warn", **more) -> dict:
    """One thing that is wrong. `params` fill the words, `detail` is for the
    page only, `services` are the ones whose deploy explains it."""
    return {"id": pid, "kind": kind, "level": level, "params": {}, "detail": "",
            "services": [], "since": 0, "push": True, "wait": WAIT[kind], **more}


def fetch(url: str, *, data: bytes | None = None, headers: dict | None = None, timeout: float = 10):
    """(body, headers). The portal's certificate is the house's own CA, and
    this dials the machine by address; the manifest's `/ping` check says -k too."""
    tls = ssl._create_unverified_context() if url.startswith("https:") else None
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout, context=tls) as r:
        return r.read(), r.headers


def fetch_json(url: str, **kw):
    return json.loads(fetch(url, **kw)[0])


def settings(cfg: dict) -> dict:
    """`services.admin.health` over the defaults; nonsense is the default."""
    given = ((cfg.get("services") or {}).get("admin") or {}).get("health") or {}
    out = {}
    for key, default in DEFAULTS.items():
        try:
            out[key] = max(0.0, float(given.get(key, default)))
        except (TypeError, ValueError, AttributeError):
            out[key] = float(default)
    out["every_minutes"] = max(1.0, out["every_minutes"])
    return out


def _conf(cfg: dict, name: str) -> dict:
    return (cfg.get("services") or {}).get(name) or {}


def address(cfg: dict, role: str) -> str:
    return ((cfg.get("hosts") or {}).get(role) or {}).get("address") or "127.0.0.1"


# --------------------------------------------------------------------------
# The checks. Each returns the problems it found, or raises Unknown.
# --------------------------------------------------------------------------

def check_services(look) -> list[dict]:
    """Every service that is switched on: its containers, and its own
    `verify:` checks asked once."""
    if not look.containers:
        raise Unknown("docker did not answer")
    dep = look.need_deployer()
    known = set(look.memo.get("known") or [])
    looping = _loops(look)

    def one(name: str, spec: dict) -> dict | None:
        units = [u for u in spec.get("units") or [] if u.get("name")]
        target = look.targets.get(spec.get("role") or _conf(look.dcfg, name).get("host"))
        if not units or target is None:
            return None
        if look.lent and name in VOICE:
            raise Unknown("a benchmark has the cards")
        mine = [c for c in look.containers if c["project"] in look.host.projects(name, spec)
                and not c.get("oneoff")]
        bad = []
        if target.is_local:
            if not mine:
                # Never deployed is not broken; the Status page says it is idle.
                return problem(f"service:{name}", "service_down", params={"name": name}, services=[name],
                               detail="0 containers") if name in known else None
            known.add(name)
            loops = [c["name"] for c in mine if c["name"] in looping]
            if loops:
                return problem(f"service:{name}", "service_loop", params={"name": name}, services=[name],
                               detail=" ".join(loops))
            bad = [c["name"] for c in look.host.broken(mine)]
        else:
            reach = _reach(target, dep)
            if reach is None:
                raise Unknown(f"no key for {name}'s machine")
            if reach:
                known.add(name)
            else:
                bad = [str(target)]
        if target.is_local or not bad:
            bad += [w for w in _verify(look, name, spec, target) if w not in bad]
        return problem(f"service:{name}", "service_down", params={"name": name}, services=[name],
                       detail=" ".join(bad)) if bad else None

    found, blind = [], []
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        jobs = {pool.submit(one, n, s): n for n, s in look.services.items()}
        for job in concurrent.futures.as_completed(jobs):
            try:
                found.append(job.result())
            except Exception as exc:  # noqa: BLE001 - one service must not hide the rest
                blind.append(f"service:{jobs[job]}")
                look.notes.append(f"{jobs[job]}: {str(exc)[:120]}")
    look.blind += blind
    look.unseen += blind
    look.memo["known"] = sorted(known)
    found = [p for p in found if p]
    down = {p["params"]["name"] for p in found}
    return look.explained(sorted(found, key=lambda p: p["id"]),
                          lambda p: FOLLOWS.get(p["params"]["name"]) in down)


def _reach(target, dep) -> bool | None:
    """Whether another machine opens a session: True, False (it does not
    answer), or None when it answers and this page has no key for it."""
    try:
        r = target.run("true", check=False, capture=True, timeout=20)
    except dep.DeployError:
        return False
    if r.returncode == 0:
        return True
    return None if re.search(r"Permission denied|Host key verification", r.stderr or "") else False


def _verify(look, name: str, spec: dict, target) -> list[str]:
    """What the manifest's cheap checks say now: the names of those that fail."""
    failed = []
    for unit in spec.get("units") or []:
        for raw in unit.get("verify") or []:
            how = next((k for k in CHEAP if k in raw), None)
            # A check on another service's port (the voice gateway's "is
            # speech-to-text there") is that service's problem, not this one's.
            others = set(re.findall(r"\{services\.([\w-]+)\.", json.dumps(raw))) - {name}
            if not how or others:
                continue
            check = look.dep.interpolate(raw, look.dcfg)      # raises: cannot look
            what = check[how] if isinstance(check[how], str) else unit["name"]
            failed += _ask(look, check, how, what, target, f"{look.root}/{name}/{unit['name']}")
    if name == "nanobot" and str(_conf(look.dcfg, name).get("runtime") or "compose") == "compose":
        # The manifest asks the first member's assistant only.
        first = int(_conf(look.dcfg, name).get("api_port_base", 8901))
        for i, member in enumerate(look.dep.member_ids(look.dcfg)[1:], 1):
            failed += _ask(look, {"http": f"http://127.0.0.1:{first + i}/health", "expect_json": {"status": "ok"}},
                           "http", f"nanobot-{member}", target, "/")
    return failed


def _ask(look, check: dict, how: str, what: str, target, directory: str) -> list[str]:
    # `timeout` is how long the deployer polls a service that is starting. Here
    # it is asked once, and once more: a busy machine is slow now and then.
    check = {**check, "timeout": 0}
    if isinstance(check[how], dict):
        check[how] = {**check[how], "timeout": 0}
    for pause in (RETRY_S, 0):
        try:
            look.dep.verify(target, [check], look.dcfg, {}, directory)
            return []
        except look.dep.DeployError:
            time.sleep(pause)
    return [what]


def _loops(look) -> set[str]:
    """Containers docker restarted LOOP_RESTARTS times within the window. `docker
    ps` says "Up 3 seconds" about one of these as often as it says restarting."""
    seen, out = look.memo.get("restarts") or {}, set()
    now, kept = look.now, {}
    for name, (count, _created) in look.facts.items():
        past = [(at, n) for at, n in seen.get(name, []) if now - at <= LOOP_WINDOW_S and n <= count]
        if past and count - past[0][1] >= LOOP_RESTARTS:
            out.add(name)
        kept[name] = [*past, (now, count)]
    look.memo["restarts"] = kept
    return out


def check_disks(look) -> list[dict]:
    """Free space where the house writes. Inside the page's container "/" is
    docker's own storage, and the config directory is on the system disk."""
    disks: list[dict] = []
    for label, path in look.host.disks():
        try:
            s = os.statvfs(path)
        except OSError:
            continue
        total, free = s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize
        # Two names for one disk are one problem.
        if total and not any(d["total"] == total and abs(d["free"] - free) < 2**28 for d in disks):
            disks.append({"label": label, "path": str(path), "total": total, "free": free})
    if not disks:
        raise Unknown("no disk could be read")
    found = []
    for d in disks:
        # A fixed amount, or its share of a small disk.
        warn = min(look.conf["disk_warn_gb"] * 1e9, d["total"] * 0.15)
        urgent = min(look.conf["disk_urgent_gb"] * 1e9, d["total"] * 0.04)
        if d["free"] >= warn:
            continue
        full = d["free"] < urgent
        kind = ("disk_full" if full else "disk_low") + ("" if d["label"] in ("system", "docker") else "_data")
        found.append(problem(f"disk:{d['label']}", kind, "urgent" if full else "warn",
                             params={"free": f"{d['free'] / 1e9:.1f}"},
                             detail=f"{d['path']} ({d['total'] / 1e9:.0f} GB)"))
    return found


def check_memory(look) -> list[dict]:
    """The machine's own memory, when it is the kind that corrects errors.

    A few corrected ones a day can go on for years; many in a day is a module
    wearing out, and one that could not be corrected is a module to replace. The
    counters start at zero with the machine, so what they add is kept in `memo`.
    A machine without such memory counts nothing and has nothing to report.
    """
    if not any(EDAC.glob("mc[0-9]*")):
        return []
    try:
        fixed, lost = (sum(int(f.read_text()) for f in EDAC.glob(f"mc[0-9]*/{n}_count")) for n in ("ce", "ue"))
        where = [f.with_name("dimm_label").read_text().strip() for f in sorted(EDAC.glob("mc[0-9]*/dimm*/dimm_[cu]e_count"))
                 if int(f.read_text())]
        boot = BOOT_ID.read_text().strip()
    except (OSError, ValueError) as exc:
        raise Unknown(f"the memory's error counters could not be read: {exc}") from None
    was = look.memo.get("memory") or {}
    # Not seen before: nobody knows over how long these add up, so only an
    # error that was not corrected says something yet.
    last = was if was.get("boot") == boot else {"fixed": 0 if was else fixed, "lost": 0}
    days = [[at, n] for at, n in was.get("days") or [] if look.now - at < DAY]
    if fixed > last["fixed"]:
        days.append([look.now, fixed - last["fixed"]])
    today, limit = sum(n for _at, n in days), look.conf["memory_errors_day"]
    now = {"boot": boot, "fixed": fixed, "lost": lost, "days": days,
           # Once it is a problem it stays one until it halves: a count that
           # hovers around the limit is not news every day.
           "high": bool(limit) and today >= (limit / 2 if was.get("high") else limit),
           "lost_at": look.now if lost > last["lost"] else was.get("lost_at", 0),
           "where": sorted({*where, *(was.get("where") or [])})}
    look.memo["memory"] = now
    detail = ", ".join(now["where"])
    if now["lost_at"] and look.now - now["lost_at"] < MEMORY_KEEP_S:
        return [problem("memory", "memory_broken", "urgent", since=now["lost_at"], detail=detail)]
    if now["high"]:
        return [problem("memory", "memory_worn", params={"n": today}, detail=detail)]
    return []


def check_models(look) -> list[dict]:
    """The house's own model servers that a role points at. One that is off in
    the config, loads on demand, or gave its card to a benchmark is fine."""
    if look.lent:
        raise Unknown("a benchmark has the cards")
    found = []
    ends = look.host.endpoints(look.cfg)
    by_id = {e["instance"]: e for e in ends.values() if e.get("instance")}
    for iid, users in look.host.local_users(look.cfg).items():
        if iid not in by_id:
            continue                                   # switched off
        url = by_id[iid]["url"]
        missing = _missing_models(url, by_id[iid].get("engine"), {m for _role, m in users})
        if missing:
            found.append(problem(f"model:{iid}", "model_down", params={"name": iid},
                                 detail=f"{url} {missing} ({', '.join(sorted({r for r, _m in users}))})"))
    p = _programmer_local(look)
    return found + ([p] if p else [])


def _missing_models(url: str, engine: str, wanted: set[str]) -> str:
    """What *url* does not serve of *wanted*, or "" when it serves all of it.
    Ollama lists its models; a llama.cpp server says whether its one is loaded."""
    try:
        if engine != "ollama":
            return "" if fetch_json(f"{url}/health").get("status") == "ok" else "is not ready"
        have = {str(m.get("name")) for m in fetch_json(f"{url}/api/tags")["models"]}
        gone = [m for m in wanted if m not in have and f"{m}:latest" not in have]
        return f"has no {', '.join(sorted(gone))}" if gone else ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "does not answer"


def _programmer_local(look) -> dict | None:
    """The Programmer's local model, when roles run on it and it is meant to
    stay loaded. On demand it is off most of the day, and asking its socket
    would start it. On a borrowed card, only while the Studio is not using it."""
    dep = look.need_deployer()
    try:
        conf = dep.opencode_fallback(look.cfg)
    except SystemExit:
        return None                                    # refused by every deploy already
    roles = dep.programmer_local_roles(look.cfg)
    if not conf or not roles or not conf.get("keep_loaded"):
        return None
    if not conf.get("own_card") and look.on("home-studio"):
        try:
            studio = fetch_json(look.url("home-studio", "port", 21040) + "/health")
        except (OSError, ValueError):
            raise Unknown("the Studio did not say who has the card") from None
        if any(studio.get(k) for k in ("lent", "lent_waiting", "worker", "queued", "card_busy_mb")):
            return None
    url = f"http://127.0.0.1:{conf['backend']}"
    try:
        said = fetch_json(f"{url}/health")
        if said.get("status") == "ok" and said.get("loaded", True):
            return None
        why = "is not loaded"
    except (OSError, ValueError, AttributeError):
        why = "does not answer"
    return problem("model:programmer-local", "model_down", params={"name": "programmer-local"},
                   detail=f"{url} {why} ({', '.join(roles)})")


def check_speech(look) -> list[dict]:
    """A recorded sentence in, words out; then a sentence spoken by the house
    and heard back. Speech is the one thing here with no "answers but wrong"
    sign: a deaf transcriber and a mute engine both pass their /health."""
    if not (look.on("home-voice") and look.on("faster-whisper") and {"home-voice", "faster-whisper"} <= set(
            look.memo.get("known") or [])):
        return []
    if look.lent:
        raise Unknown("a benchmark has the cards")
    last = look.memo.get("speech") or {}
    if last.get("ok") and look.now - last.get("at", 0) < SPEECH_EVERY_S:
        return []
    look.memo["speech"] = {"ok": False, "at": look.now}
    stt, tts = look.url("faster-whisper", "port", 21010), look.url("home-voice", "port", 21011)
    found = []
    # services/faster-whisper-server/test/check.py: half the words is the bar,
    # because a small whisper on a CPU drops one here and there.
    clip = look.host.root / "services/faster-whisper-server/test/speech.m4a"
    if not clip.is_file():
        raise Unknown("the recorded sentence is not here")
    heard = _transcribe(stt, clip.read_bytes(), "speech.m4a", "es")
    if heard is None or sum(w in heard for w in ("basura", "martes", "grados", "cena")) < 2:
        found.append(problem("voice:hears", "voice_deaf", services=["faster-whisper"],
                             detail=stt + (" does not answer" if heard is None else f" heard: {heard[:80]!r}")))
    lang = str((look.cfg.get("locale") or {}).get("default") or "en")
    said = _speaks(tts, look.host.secret("VOICE_GATEWAY_TOKEN"), "" if found else stt, lang, look.host.root)
    if said:
        found.append(problem("voice:speaks", said[0], services=list(VOICE), detail=said[1]))
    look.memo["speech"] = {"ok": not found, "at": look.now}
    return found


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")


def _transcribe(url: str, audio: bytes, name: str, lang: str) -> str | None:
    mark = uuid.uuid4().hex
    body = (f'--{mark}\r\nContent-Disposition: form-data; name="language"\r\n\r\n{lang}\r\n'
            f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n").encode() + audio + f"\r\n--{mark}--\r\n".encode()
    try:
        return _plain(str(fetch_json(f"{url}/transcribe", data=body, timeout=60, headers={
            "Content-Type": f"multipart/form-data; boundary={mark}"})["text"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _speaks(tts: str, token: str, stt: str, lang: str, root: Path) -> tuple[str, str] | None:
    """What is wrong with the house's voice, or None. *stt* blank: nobody to
    hear it back, so only that there is sound."""
    try:
        spec = importlib.util.spec_from_file_location("voice_smoke", root / "services/home-voice/test/smoke.py")
        smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(smoke)
        text, word = smoke.PROBES.get(lang, ("1, 2, 3, 4, 5.", ""))
    except (OSError, AttributeError, SyntaxError) as exc:
        raise Unknown("the probe sentence is not here") from exc
    heard = ""
    # The voices sample: a healthy one is misheard now and then (smoke.py).
    for _ in range(3):
        try:
            wav, headers = fetch(f"{tts}/v1/tts", data=json.dumps({"text": text}).encode(), timeout=60, headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {token}"})
            with wave.open(io.BytesIO(wav)) as w:
                seconds = w.getnframes() / (w.getframerate() or 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise Unknown("the voice gateway refused this page's token") from None
            return "voice_silent", f"{tts} answered {exc.code}"
        except (OSError, ValueError, EOFError, wave.Error):
            return "voice_silent", f"{tts} does not answer"
        if seconds < 0.5:
            return "voice_silent", f"{tts} sent {seconds:.1f} s of sound"
        if headers.get("X-Fallback") == "1":
            return "voice_backup", f"{headers.get('X-Engine-Requested')} -> {headers.get('X-Engine')}"
        if not stt or not word:
            return None
        heard = _transcribe(stt, wav, "spoken.wav", lang) or ""
        if _plain(word) in heard:
            return None
    return "voice_silent", f"heard back: {heard[:80]!r}"


def check_cameras(look) -> list[dict]:
    """The camera wall's own word on each camera, plus the boards that announce
    themselves: the wall drops one of those the moment it goes quiet, so only
    the registry still knows it."""
    if not look.on("home-cameras"):
        return []
    wait = look.conf["camera_hours"] * HOUR
    try:
        wall = fetch_json(look.url("home-cameras", "web_port", 21020) + "/api/cameras")
        boards = fetch_json(look.url("home-cameras", "registry_port", 21021) + "/api/list")["cameras"]
        found = [problem(f"camera:{cid}", "camera", params={"name": c.get("name") or cid[:8]}, wait=wait,
                         services=["home-cameras"], detail=str(c.get("state")))
                 for cid, c in wall.items() if c.get("state") != "connected"]
        return found + [problem(f"camera:{b['ip_address']}", "camera", params={"name": b.get("name") or b["ip_address"]},
                                wait=wait, services=["home-cameras"], since=_utc(b.get("last_heartbeat")),
                                detail=str(b.get("status")))
                        for b in boards if b.get("status") == "offline"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Unknown("the camera wall did not answer") from None


def _utc(text) -> float:
    try:
        when = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        return (when if when.tzinfo else when.replace(tzinfo=datetime.timezone.utc)).timestamp()
    except ValueError:
        return 0


def check_backups(look) -> list[dict]:
    """The newest archive's age and whether it was proved to restore, read from
    its name and the marker beside it: nothing is opened."""
    mod = look.host.backup()
    if mod is None:
        raise Unknown("the backup tool could not be loaded")
    try:
        rows = mod.catalogue(look.dcfg)
    except Exception as exc:  # noqa: BLE001 - "cannot read" must not become "none"
        raise Unknown(f"the backups could not be listed: {exc}") from None
    if not rows:
        return [problem("backup", "backup_none")]
    newest = max(rows, key=lambda r: r["id"])
    made = calendar.timegm(time.strptime(newest["id"], mod.STAMP))
    every = float((look.cfg.get("backups") or {}).get("full_every_days") or 1)
    limit = look.conf["backup_days"] or every + 2
    if look.now - made > limit * DAY:
        return [problem("backup", "backup_old", params={"days": int((look.now - made) // DAY)}, since=made,
                        detail=newest["name"])]
    # Verifying a large archive takes a while after it is written.
    if not newest["verified"] and look.now - made > 6 * HOUR:
        return [problem("backup", "backup_unverified", since=made, detail=newest["name"])]
    return []


def check_providers(look) -> list[dict]:
    """The hosted model accounts, as the portal knows them. It has told the
    admins already (home-core's /chat/provider-status), so these never push."""
    try:
        rows = _portal(look.host, look.cfg)["providers"]
        return [problem(f"provider:{r['provider']}", f"provider_{r['state']}", params={"name": r["name"]},
                        since=float(r["since"]), push=False) for r in rows if r["state"] in ("credit", "down")]
    except (OSError, ValueError, KeyError, TypeError):
        raise Unknown("the portal did not answer") from None


CHECKS = {"service": check_services, "disk": check_disks, "memory": check_memory, "model": check_models, "voice": check_speech,
          "camera": check_cameras, "backup": check_backups, "provider": check_providers}


# --------------------------------------------------------------------------
# What is told, and when
# --------------------------------------------------------------------------

def muted(state: dict, p: dict, now: float) -> bool:
    """Somebody said "I know" about this one -- as bad as it was then: a disk
    that was low when they said it and is full now is news."""
    m = (state.get("muted") or {}).get(p["id"])
    return bool(m and m["until"] > now and RANK[p["level"]] <= RANK[m["level"]])


def step(state: dict, found: list[dict], blind: list[str], held: set[str], now: float,
         every: float = 5 * MIN) -> tuple[list[dict], list[dict]]:
    """Write one round into the book; returns (to tell, to tell it is over).

    `blind` are the checks (or problem ids) that could not look: what they said
    last stays. `held` are services being deployed: nothing about them is told.
    An entry's `told` is set by whoever delivers the push, so one that did not
    go out is tried again next round.
    """
    book = state.setdefault("problems", {})
    before = state.get("at", 0)
    if now - before > 3 * every:
        # Nobody was looking (the page was down, the machine asleep): what
        # follows a start is not yet something that lasted.
        state["steady"] = now
    state["at"] = now
    tell, over = [], []
    for p in found:
        old = book.get(p["id"]) or {}
        if not old.get("told") and old.get("seen", 0) < before:
            old = {}                        # it was well in between: a page that is slow now and then
        since = min(x for x in (p["since"], old.get("since"), now) if x)
        book[p["id"]] = p = {**p, "since": since, "first": old.get("first") or now, "seen": now,
                             "told": old.get("told", "")}
        lasted = now - max(p["first"], state.get("steady", 0))
        if (p["push"] and lasted >= p["wait"] and RANK[p["level"]] > RANK[p["told"]]
                and not muted(state, p, now) and not held & {*p["services"], *(["all"] if p["services"] else [])}):
            tell.append(p)
    here = {p["id"] for p in found}
    for pid, p in list(book.items()):
        if pid in here:
            continue
        if pid in blind or pid.split(":")[0] in blind:
            p["seen"] = now
        elif now - p["seen"] >= CLEAR_S:
            if p["told"] and not muted(state, p, now) and now - p["seen"] < DAY:
                over.append(p)
            else:
                forget(state, pid)
    state["muted"] = {k: m for k, m in (state.get("muted") or {}).items() if m["until"] > now}
    return tell, over


def forget(state: dict, pid: str) -> None:
    """Over. "I know" was about this time, not about the next one."""
    state["problems"].pop(pid, None)
    (state.get("muted") or {}).pop(pid, None)


def words(p: dict) -> dict:
    """The catalogue keys that say *p*: what is wrong, what the family
    notices, what to do."""
    base = f"admin.health.{p['kind']}"
    family = f"{base}.family"
    if p["kind"].startswith("service_"):
        name = p["params"].get("name")
        family = f"admin.health.family.{name if name in FAMILY else 'other'}"
    return {"what": f"{base}.what", "family": family, "do": f"{base}.do", "params": p["params"]}


# --------------------------------------------------------------------------
# The two ways out: the portal, and ntfy when it is the portal that is down
# --------------------------------------------------------------------------

def _portal(host, cfg: dict, body: dict | None = None) -> dict:
    """The portal's /chat/house-health: GET what it knows of the providers, or
    POST a message for the admins, which it says in each one's language."""
    shared = host.secret("PROXY_SHARED_SECRET")
    if not shared:
        raise ValueError("no PROXY_SHARED_SECRET")
    url = f"https://{address(cfg, 'hub')}:{_conf(cfg, 'home-core').get('port', 21001)}"
    said = fetch_json(f"{url}/chat/house-health", timeout=30, headers={
        "Content-Type": "application/json",
        "X-Service-Token": hashlib.sha256(f"{shared}:svc:admin".encode()).hexdigest()},
        data=json.dumps(body).encode() if body is not None else None)
    if not isinstance(said, dict):
        raise ValueError("not the portal")
    return said


def tell(host, cfg: dict, items: list[dict], over: bool, dep=None) -> bool:
    """One push to every admin about *items* (one problem, or many at once).
    True when it went out."""
    body = {"over": over, "problems": [words(p) for p in items[:12]]}
    try:
        return _portal(host, cfg, body).get("ok") is True
    except (OSError, ValueError):
        pass
    # The portal is what is down, or older than this page. Its admins' phones
    # listen to ntfy themselves, so say it there, in the house's language.
    base = dep.notification_urls(cfg)[0] if dep else ""
    if not base:
        return False
    title, text = compose(host.say, body)
    user_pass = host.secret("NTFY_CREDENTIALS")
    headers = {"Authorization": "Basic " + base64.b64encode(user_pass.encode()).decode()} if user_pass else {}
    sent = False
    for topic in host.admin_topics(cfg):
        try:
            fetch(base, headers={**headers, "Content-Type": "application/json"}, data=json.dumps(
                {"topic": topic, "title": title, "message": text, "click": host.chat_url(cfg),
                 "tags": ["white_check_mark" if over else "warning"]}).encode())
            sent = True
        except (OSError, ValueError):
            continue
    return sent


def compose(say, body: dict) -> tuple[str, str]:
    """(title, text) of a push. The portal does the same (`house_health` in
    home-core's app.py), in each admin's language."""
    items = body["problems"]
    whats = [say(p["what"], **p["params"]) for p in items]
    if len(items) > 1:
        kind = "over_many" if body["over"] else "many"
        return say(f"admin.health.push.{kind}", n=len(items)), " · ".join(whats)
    if body["over"]:
        return say("admin.health.push.over"), whats[0]
    return whats[0], " ".join((say(items[0]["family"], **items[0]["params"]), say("admin.health.push.where")))


# --------------------------------------------------------------------------
# One round, and the thread
# --------------------------------------------------------------------------

class Look:
    """What one round knows: the config as the page and as the deployer read
    it, the containers, and what earlier rounds remembered (`memo`)."""

    def __init__(self, host, memo: dict, dep, now: float):
        self.host, self.memo, self.dep, self.now = host, memo, dep, now
        self.cfg = host.load_config()
        self.conf = settings(self.cfg)
        self.lent = host.lent()
        self.blind: list[str] = []            # ids whose last word stands
        self.unseen: list[str] = []           # of those, services it could not look at
        self.notes: list[str] = []
        self.dcfg, self.services, self.targets, self.root = self.cfg, {}, {}, ""
        if dep is not None:
            self._as_deployed(dep)
        self.containers = host.docker_ps()
        self.facts = _facts([c["name"] for c in self.containers])

    def _as_deployed(self, dep) -> None:
        cfg = dep.load_yaml(self.host.config_path)
        dep.apply_service_renames(cfg)
        dep.apply_config_defaults(cfg)
        dep.fill_blank_dns_names(cfg)
        dep.alias_alfred_mcp_port(cfg)
        # Not `derive()`: it resolves models and credentials no check reads,
        # and imports deploy/models.py under the name this page's own has. A
        # check that names any other `{derived.*}` says it could not look.
        self.root = os.environ.get("HOME_STACK_DEPLOY_ROOT") or os.path.expanduser("~/.local/share/home-stack")
        cfg["derived"] = {"deploy_root": self.root, "hub_address": dep.browsable_address(cfg, "hub")}
        self.dcfg = cfg
        manifest = dep.load_yaml(dep.MANIFEST)
        manifest["_plugins"] = dep.load_plugins(cfg)
        self.services = {n: s for n, s in dep.all_services(manifest, cfg).items()
                         if n != "admin" and _conf(cfg, n).get("enabled", True)}
        self.targets = dep.build_targets(cfg)
        for target in self.targets.values():
            # A round must end: some of the checks give curl and ssh no limit.
            target.run = functools.partial(target.run, timeout=30)

    def need_deployer(self):
        if self.dep is None:
            raise Unknown("the deployer could not be loaded")
        return self.dep

    def on(self, name: str) -> bool:
        self.need_deployer()
        return name in self.services

    def url(self, name: str, key: str, default: int) -> str:
        conf = _conf(self.dcfg, name)
        role = str(self.services[name].get("role") or conf.get("host") or "hub")
        return f"http://{address(self.dcfg, role)}:{conf.get(key, default)}"

    def explained(self, found: list[dict], by) -> list[dict]:
        """*found* without what another problem explains. Those stay as they
        were in the book: not told, and not over either."""
        self.blind += [p["id"] for p in found if by(p)]
        return [p for p in found if not by(p)]

    def held(self) -> set[str]:
        """Services in the middle of a deploy: one started from this page, or
        containers so new that one just happened from a shell."""
        out = set(self.host.deploying())
        fresh = {n for n, (_c, created) in self.facts.items() if self.now - created < FRESH_S}
        for name, spec in self.services.items():
            projects = self.host.projects(name, spec)
            if any(c["name"] in fresh and c["project"] in projects and not c.get("oneoff") for c in self.containers):
                out.add(name)
        return out


def _facts(names: list[str]) -> dict[str, tuple[int, float]]:
    """name -> (times docker restarted it, when it was created)."""
    if not names:
        return {}
    try:
        text = subprocess.run(["docker", "inspect", "-f", "{{.Name}}\t{{.RestartCount}}\t{{.Created}}", *names],
                              capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for line in text.splitlines():
        name, _, rest = line.strip().lstrip("/").partition("\t")
        count, _, created = rest.partition("\t")
        if count.isdigit():
            # docker writes nanoseconds, which fromisoformat refuses.
            out[name] = (int(count), _utc(re.sub(r"\.\d+", "", created)))
    return out


class Watcher:
    def __init__(self, host, path: Path):
        self.host, self.path = host, Path(path)
        self._round, self._file = threading.Lock(), threading.Lock()
        self._dep = None

    def read(self) -> dict:
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, state: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def deployer(self):
        if self._dep is None:
            self._dep = self.host.deployer()
            if self._dep is not None:
                self._dep.out = _Quiet()
        return self._dep

    def look(self, now: float) -> tuple[Look, list[dict], dict[str, str]]:
        """Every check once: what is wrong, and which could not look and why."""
        look = Look(self.host, self.read().get("memo") or {}, self.deployer(), now)
        found, unknown = [], {}
        for name, check in CHECKS.items():
            try:
                found += check(look)
            except Unknown as exc:
                unknown[name] = str(exc)
            except Exception as exc:  # noqa: BLE001 - a broken check is one more thing it cannot see
                unknown[name] = f"{type(exc).__name__}: {str(exc)[:160]}"
        # The voice of a house whose voice service is down is the same problem.
        down = {s for p in found if p["id"].startswith("service:") for s in p["services"]}
        return look, look.explained(found, lambda p: not p["id"].startswith("service:")
                                    and bool(down & set(p["services"]))), unknown

    def round(self, now: float | None = None) -> dict:
        """Look, write it down, tell whoever has to know."""
        with self._round:
            look, found, unknown = self.look(now or time.time())
            held = look.held()
            with self._file:
                state = self.read()
                news = step(state, found, [*unknown, *look.blind], held, look.now, look.conf["every_minutes"] * MIN)
                state.update(memo=look.memo, unknown=unknown, notes=look.notes, unseen=look.unseen, held=sorted(held))
                self._write(state)
            for items, over in zip(news, (False, True)):
                for group in ([items] if len(items) > MANY else [[p] for p in items]):
                    if group and tell(self.host, look.cfg, group, over, look.dep):
                        self._told(group, over)
            return self.read()

    def _told(self, group: list[dict], over: bool) -> None:
        with self._file:
            state = self.read()
            for p in group:
                if over:
                    forget(state, p["id"])
                elif p["id"] in state.get("problems", {}):
                    state["problems"][p["id"]]["told"] = p["level"]
            self._write(state)

    def mute(self, pid: str, days: float, now: float) -> bool:
        """"I know", until then; 0 days takes it back."""
        with self._file:
            state = self.read()
            p = (state.get("problems") or {}).get(pid)
            if not p:
                return False
            notes = state.setdefault("muted", {})
            notes.pop(pid, None)
            if days:
                notes[pid] = {"until": now + days * DAY, "level": p["level"]}
            self._write(state)
            return True

    def view(self, now: float) -> dict:
        """What the page shows. `verdict`: ok, trouble, unsure (something could
        not be checked) or stale (nobody has looked lately)."""
        state, conf = self.read(), settings(self.host.load_config())
        rows = [dict(p, words=words(p), until=(state.get("muted") or {}).get(p["id"], {}).get("until", 0)
                     if muted(state, p, now) else 0, new=p["push"] and now - p["first"] < p["wait"])
                for p in (state.get("problems") or {}).values() if p["seen"] >= state.get("at", 0)]
        rows.sort(key=lambda p: (-RANK[p["level"]], p["since"]))
        known = [p for p in rows if p["until"]]
        now_bad = [p for p in rows if not p["until"] and not p["new"]]
        new = [p for p in rows if not p["until"] and p["new"]]
        unknown = state.get("unknown") or {}
        blind = [b.split(":", 1)[1] for b in state.get("unseen") or []]
        at = state.get("at", 0)
        verdict = ("stale" if now - at > 3 * conf["every_minutes"] * MIN else "trouble" if now_bad
                   else "unsure" if unknown or blind else "ok")
        return {"verdict": verdict, "problems": now_bad, "new": new, "known": known, "unknown": unknown,
                "blind": blind, "at": at, "held": state.get("held") or []}

    def run_forever(self) -> None:
        time.sleep(MIN)                    # what started with this page is still starting
        while True:
            every = DEFAULTS["every_minutes"]
            try:
                self.round()
                every = settings(self.host.load_config())["every_minutes"]
            except Exception as exc:  # noqa: BLE001 - the next round is a new chance; the page says it is stale
                print(f"[watch] round failed: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            time.sleep(every * MIN)

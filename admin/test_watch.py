#!/usr/bin/env python3
"""The Health page's watcher: every check can fail, and a problem is one push.

Run: ./.venv/bin/python admin/test_watch.py

A house of stubs: one HTTP server answers as every service, and each case
breaks one thing in it and asks whether the watcher noticed. Nothing here
reaches the machine it runs on -- the config, state and media directories are
scratch ones, docker is a list, and what would be pushed lands in `pushed`.
"""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(tempfile.mkdtemp(prefix="admin-watch-"))
for d in ("config", "state", "media", "backups", "cache"):
    (tmp / d).mkdir()
CONFIG, SECRETS = tmp / "config" / "home-stack.yml", tmp / "config" / "smart-home-bot.env"
os.environ.update({
    "HOME_STACK_CONFIG": str(CONFIG), "HOME_STACK_SECRETS": str(SECRETS), "HOME_STACK_CONFIG_DIR": str(tmp / "config"),
    "HOME_STACK_STATE_DIR": str(tmp / "state"), "HOME_STACK_MEDIA_DIR": str(tmp / "media"),
    "HOME_STACK_BACKUPS_DIR": str(tmp / "backups"), "HOME_STACK_CACHE": str(tmp / "cache"),
    "HOME_STACK_MODELS_CACHE": str(tmp / "cache" / "models.json"), "HOME_STACK_DEPLOY_ROOT": str(tmp / "deploy"),
    "HOME_STACK_HOST_NETWORK": "1", "ADMIN_SECRET_KEY": "test" * 8})

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


# --- the house of stubs ------------------------------------------------------

def sound(seconds: float) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(b"\0\0" * int(8000 * seconds))
    return out.getvalue()


WELL = {
    "/ping": {"ok": True}, "/health": {"status": "ok", "loaded": True}, "/api/ping": {"status": "healthy"},
    "/api/tags": {"models": [{"name": "small:4b"}, {"name": "embed:latest"}]},
    "/api/cameras": {"c1": {"name": "Patio", "state": "connected"}, "c2": {"name": "Garaje", "state": "connected"}},
    "/api/list": {"cameras": []}, "/transcribe": {"text": "La basura sale el martes, veinte grados, kitchen, cena"},
    "/v1/tts": (200, sound(2), {"X-Engine": "audiocpp", "X-Engine-Requested": "audiocpp", "X-Fallback": "0"}),
}
house = dict(WELL)
asked = []


class Stub(BaseHTTPRequestHandler):
    def do_GET(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        asked.append(self.path)
        said = house.get(self.path, (404, b"", {}))
        code, body, headers = said if isinstance(said, tuple) else (200, json.dumps(said).encode(), {})
        self.send_response(code)
        for k, v in {**headers, "Content-Length": str(len(body))}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *a):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
threading.Thread(target=server.serve_forever, daemon=True).start()
PORT = server.server_address[1]
CONFIG.write_text(f"""
site: {{name: Test House, timezone: America/Santiago}}
locale: {{default: en}}
paths: {{config: {tmp}/config, state: {tmp}/state, media: {tmp}/media, backups: {tmp}/backups}}
hosts: {{hub: {{address: 127.0.0.1}}, compute: {{address: 127.0.0.1}}}}
backups: {{full_every_days: 7}}
members:
  - {{id: user1, display_name: Tomi, admin: true}}
  - {{id: user2, display_name: Mora}}
services:
  admin: {{enabled: true}}
  home-core: {{enabled: true, port: {PORT}}}
  home-voice: {{enabled: true, port: {PORT}}}
  faster-whisper: {{enabled: true, port: {PORT}}}
  home-cameras: {{enabled: true, web_port: {PORT}, registry_port: {PORT}}}
  n8n: {{enabled: true, port: {PORT}}}
  nodered: {{enabled: false, port: 1}}
cloud:
  notifications: {{mode: "off"}}
  ollama:
    instances: [{{id: main, host: hub, port: {PORT}}}]
assistant:
  models: {{notifications: "ollama:small:4b", heartbeat: "ollama:small:4b"}}
""")
SECRETS.write_text("PROXY_SHARED_SECRET=" + "p" * 32 + "\nVOICE_GATEWAY_TOKEN=tok\n")
MANIFEST = tmp / "manifest.yml"
unit = """
  {name}:
    role: hub
    units:
      - name: app
        dir: x
        verify:
          - http: "http://127.0.0.1:{{services.{name}.port}}/{path}"
            expect_json: {{{want}}}
            timeout: 600
"""
MANIFEST.write_text("services:" + unit.format(name="home-core", path="ping", want="ok: true")
                    + unit.format(name="home-voice", path="health", want="status: ok")
                    + unit.format(name="faster-whisper", path="health", want="status: ok")
                    + unit.format(name="n8n", path="n8n", want="status: ok")
                    + unit.format(name="nodered", path="x", want="status: ok")
                    + unit.format(name="home-cameras", path="api/ping", want="status: healthy").replace(
                        ".port}", ".web_port}"))
house["/n8n"] = WELL["/n8n"] = {"status": "ok"}

sys.path.insert(0, str(HERE))
import app as A  # noqa: E402
import watch as W  # noqa: E402
W.EDAC, W.BOOT_ID = tmp / "edac", tmp / "boot_id"

NOW = time.time()
W.RETRY_S = 0
SERVICES = ("home-core", "home-voice", "faster-whisper", "home-cameras", "n8n")


def container(name, state="running", status="Up 3 days", **kw):
    return {"name": name, "state": state, "status": status, "image": "i", "project": f"{name}-app", "oneoff": False, **kw}


containers = [container(n) for n in SERVICES]
facts = {}
A._docker_ps = lambda: list(containers)
W._facts = lambda names: {n: facts.get(n, (0, NOW - 9 * W.DAY)) for n in names}
real_deployer = A._deployer


def deployer():
    dep = real_deployer()
    dep.MANIFEST = MANIFEST
    return dep


A._deployer = deployer
A._house_disks = lambda: [("system", tmp)]
A._WatchHost.disks = staticmethod(lambda: A._house_disks())
A._WatchHost.lent = staticmethod(lambda: lent)
A._WatchHost.deploying = staticmethod(lambda: deploying)
lent, deploying = False, set()
GB = 10 ** 9


class Disk:
    f_frsize = 1

    def __init__(self, free, total=900):
        self.f_blocks, self.f_bavail = total * GB, free * GB


disk = Disk(500)
W.os = type("os", (), {**{k: getattr(os, k) for k in ("environ", "path", "replace")}, "statvfs": lambda p: disk})


class BackupTool:
    STAMP = "%Y-%m-%dT%H-%M-%S"
    rows = []

    def catalogue(self, cfg):
        return self.rows


def archive(days, verified="yes"):
    at = time.strftime(BackupTool.STAMP, time.gmtime(NOW - days * W.DAY))
    return {"id": at, "name": at + ".tar.gz", "verified": verified}


BackupTool.rows = [archive(20), archive(3)]
A._backup_module = BackupTool
providers = []
pushed, portal_up = [], True


def portal(host, cfg, body=None):
    if not portal_up:
        raise OSError("down")
    if body is None:
        return {"providers": providers}
    pushed.append(body)
    return {"ok": True}


real_portal, W._portal = W._portal, portal
w = A.watcher


def found(**memo):
    """{id: kind} of one look, starting from a house already known."""
    w._write({"memo": {"known": list(SERVICES), **memo}})
    look, problems, unknown = w.look(NOW)
    return {p["id"]: p["kind"] for p in problems}, unknown, look


# --- a well house -------------------------------------------------------------

print("a house where everything works")
all_well, unknown, _ = found()
check("has no problem", all_well == {}, all_well)
check("and nothing it could not check", unknown == {}, unknown)
check("a service switched off is not asked", "/x" not in asked, asked)

# --- each check fails when its subject does -----------------------------------

print("\nevery check can fail")


def broken(label, want, path=None, said=None, **memo):
    if path:
        house[path] = said
    got, unk, _look = found(**memo)
    house.clear(), house.update(WELL)
    check(label, got == want, (got, unk))


broken("a service that answers something else", {"service:n8n": "service_down"}, "/n8n", {"status": "starting"})
broken("a service that redirects is not answering", {"service:n8n": "service_down"}, "/n8n",
       (302, b"", {"Location": "/health"}))
containers[-1] = container("n8n", status="Up 2 days (unhealthy)")
broken("a container that says it is ill, though its page answers", {"service:n8n": "service_down"})
containers[-1] = container("n8n", state="exited", status="Exited (1) 1 hour ago")
broken("a container that died", {"service:n8n": "service_down"})
containers[-1] = container("n8n")
containers.append(container("n8n-run-1", state="exited", status="Exited (1) 1 hour ago", project="n8n-app", oneoff=True))
broken("a one-off command that failed is not the service", {})
containers.pop()
gone = containers.pop()
broken("a deployed service whose containers are gone", {"service:n8n": "service_down"})
got, _, _ = found(known=["home-core"])
check("one that was never deployed is not a problem", "service:n8n" not in got, got)
containers.append(gone)

facts["n8n"] = (7, NOW - W.DAY)
broken("a container docker keeps restarting, while it says 'Up'", {"service:n8n": "service_loop"},
       restarts={"n8n": [[NOW - 600, 3]]})
broken("one restart is not a loop", {}, restarts={"n8n": [[NOW - 600, 6]]})
broken("nor are three in a day", {}, restarts={"n8n": [[NOW - W.DAY, 3]]})
facts.clear()

disk = Disk(20)
broken("a disk filling up", {"disk:system": "disk_low"})
disk = Disk(0.29)
broken("a disk with 0.29 GB", {"disk:system": "disk_full"})
disk = Disk(10, total=64)
broken("10 GB on a small disk is its share, not a problem", {})
disk = Disk(500)

# The memory's counters, as Linux lays them out. Never this machine's own.
def memory(ce, ue=0, boot="b1"):
    for name, n in (("ce_count", 0), ("ue_count", 0), ("dimm0/dimm_ce_count", 0)):
        (W.EDAC / "mc0" / name).parent.mkdir(parents=True, exist_ok=True)
        (W.EDAC / "mc0" / name).write_text(f"{n}\n")
    (W.EDAC / "mc3" / "dimm1").mkdir(parents=True, exist_ok=True)
    for name, n in (("ce_count", ce), ("ue_count", ue), ("dimm1/dimm_ce_count", ce), ("dimm1/dimm_ue_count", ue),
                    ("dimm1/dimm_label", "SLOT_B1")):
        (W.EDAC / "mc3" / name).write_text(f"{n}\n")
    W.BOOT_ID.write_text(boot)


class Mem:
    memo, conf, now = {}, W.settings({}), NOW


def mem(minutes, *a, **kw):
    Mem.now += minutes * 60
    memory(*a, **kw)
    return [(p["kind"], p["params"].get("n"), p["detail"]) for p in W.check_memory(Mem)]


check("a machine whose memory counts nothing has no problem", W.check_memory(Mem) == [] and Mem.memo == {})
check("errors from before the first look are nobody's news", mem(0, 400) == [])
check("  nor are a few a day, for days", all(mem(12 * 60, 400 + 4 * i) == [] for i in range(1, 9)))
check("many in one day are, with the module's name", mem(5, 442) == [("memory_worn", 18, "SLOT_B1")], Mem.memo)
check("  still while it is over half", mem(12 * 60, 448) == [("memory_worn", 20, "SLOT_B1")], Mem.memo)
check("  over when it is not", mem(30 * 60, 449) == [], Mem.memo)
check("a restart sets the counters back, not the day", mem(5, 9, boot="b2") == [("memory_worn", 10, "SLOT_B1")], Mem.memo)
check("  and counts from there", mem(26 * 60, 9, boot="b2") == [])
check("one error it could not correct is enough", mem(5, 9, 1, boot="b2") == [("memory_broken", None, "SLOT_B1")])
check("  and a restart does not forget it", mem(60, 0, 0, boot="b3") == [("memory_broken", None, "SLOT_B1")])
check("  for a month", mem(31 * 24 * 60, 0, 0, boot="b3") == [])
Mem.memo = {}
check("one from before the first look counts too", mem(5, 0, 1, boot="b3") == [("memory_broken", None, "SLOT_B1")])
(W.EDAC / "mc3" / "ce_count").write_text("?")
got, unk, _ = found()
check("counters that cannot be read are not 'no errors'", "memory" in unk and "memory" not in got, (got, unk))
shutil.rmtree(W.EDAC)

broken("a model server without the role's model", {"model:main": "model_down"}, "/api/tags", {"models": []})
broken("a model server that is down", {"model:main": "model_down"}, "/api/tags", (500, b"", {}))

stub = f"http://127.0.0.1:{PORT}"
check("a llama.cpp server is asked whether its one model is loaded", W._missing_models(stub, "llamacpp", {"x"}) == "")
house["/health"] = {"status": "loading model"}
check("  and one that is not is a problem", W._missing_models(stub, "llamacpp", {"x"}) != "")
house.update(WELL)

broken("a transcriber that hears nothing", {"voice:hears": "voice_deaf"}, "/transcribe", {"text": ""})
broken("a voice that fails", {"voice:speaks": "voice_silent"}, "/v1/tts", (502, b"", {}))
broken("a voice that answers with silence", {"voice:speaks": "voice_silent"}, "/v1/tts", (200, sound(0), {}))
broken("a voice that is not speech", {"voice:speaks": "voice_silent"}, "/transcribe",
       {"text": "la basura sale el martes, cena"})
broken("the backup voice speaking", {"voice:speaks": "voice_backup"}, "/v1/tts",
       (200, sound(2), {"X-Fallback": "1", "X-Engine": "piper"}))
got, unk, _ = found(speech={"ok": True, "at": NOW - 60})
check("while it works it is not made to speak every round", got == {} and asked.count("/v1/tts") and not unk)
n = asked.count("/v1/tts")
found(speech={"ok": True, "at": NOW - 60})
check("  really", asked.count("/v1/tts") == n)
found(speech={"ok": False, "at": NOW - 60})
check("  and once it failed, it is", asked.count("/v1/tts") > n)

broken("a camera without a picture", {"camera:c1": "camera"}, "/api/cameras",
       {**WELL["/api/cameras"], "c1": {"name": "Patio", "state": "error"}})
house["/api/list"] = {"cameras": [{"ip_address": "10.0.0.9", "name": "Taller", "status": "offline",
                                   "last_heartbeat": "2026-12-20 03:00:00"}]}
_, problems, _ = w.look(NOW)
house.update(WELL)
check("a board that went quiet, since its own last word",
      [(p["params"]["name"], p["since"]) for p in problems] == [("Taller", 1797735600.0)], problems)

BackupTool.rows = [archive(20)]
broken("an old backup", {"backup": "backup_old"})
BackupTool.rows = [archive(20), archive(1, "")]
broken("one that was never proved to restore", {"backup": "backup_unverified"})
BackupTool.rows = [archive(0.1, "")]
broken("one written just now is still being verified", {})
BackupTool.rows = []
broken("no backup at all", {"backup": "backup_none"})
BackupTool.rows = [archive(3)]

providers.append({"provider": "anthropic", "name": "Anthropic", "state": "credit", "since": NOW - 9000})
broken("a hosted account out of credit", {"provider:anthropic": "provider_credit"})
providers.clear()

# --- the Programmer's local model ---------------------------------------------

print("\nthe model that stays loaded, and the one that does not")


class Look:
    cfg, dcfg, services = {}, {}, {}
    notes = []

    def __init__(self, card=None, **conf):
        self.studio, self.conf = card, {"keep_loaded": True, "own_card": True, "backend": PORT, **conf}
        self.dep = self

    def need_deployer(self):
        return self

    def opencode_fallback(self, cfg):
        return self.conf

    def programmer_local_roles(self, cfg):
        return ["notifications"]

    def on(self, name):
        return self.studio is not None

    def url(self, *a):
        house["/studio/health"] = self.studio
        return f"http://127.0.0.1:{PORT}/studio"


check("loaded: fine", W._programmer_local(Look()) is None)
off = {"backend": 1}
check("switched off by somebody or something: a problem",
      (W._programmer_local(Look(**off)) or {}).get("kind") == "model_down")
check("on demand: off is how it should be", W._programmer_local(Look(keep_loaded=False, **off)) is None)
check("its card lent to somebody else: fine",
      W._programmer_local(Look(own_card=False, card={"ok": True, "lent": {"holder": "x"}}, **off)) is None)
check("its card free and it is not back: a problem",
      W._programmer_local(Look(own_card=False, card={"ok": True, "lent": None}, **off)) is not None)

# --- not knowing is not "fine" ------------------------------------------------

print("\na check that cannot look says so")
house["/api/cameras"] = (500, b"", {})
got, unk, _ = found()
check("the camera wall not answering is not 'every camera is fine'", "camera" in unk, unk)
house.update(WELL)
keep, containers[:] = list(containers), []
got, unk, _ = found()
check("no docker: the services are unknown, not well and not all broken", "service" in unk and got == {}, (got, unk))
containers[:] = keep
lent = True
got, unk, look = found()
check("during a benchmark the models and the voice are left alone",
      got == {} and {"model", "voice"} <= set(unk) and "service:home-voice" in look.blind, (got, unk, look.blind))
lent = False
A._backup_module = lambda: None
check("a backup tool that will not load is not 'no backup'", "backup" in found()[1])
A._backup_module = BackupTool

# --- one cause, one problem ---------------------------------------------------

print("\none cause is one problem")
house["/health"] = {"status": "error"}
got, _, look = found()
check("two voice services down are two problems, and their voice is not a third",
      set(got) == {"service:home-voice", "service:faster-whisper"}, got)
house.update(WELL)

# --- what is told, and when ---------------------------------------------------

print("\none push when it has lasted, one when it is over")
book, every = {}, 300.0


def rnd(minute, *problems, blind=(), held=()):
    """One round at *minute*; delivers what it says to tell."""
    news, over = W.step(book, list(problems), list(blind), set(held), 1e9 + minute * 60, every)
    for p in news:
        book["problems"][p["id"]]["told"] = p["level"]
    for p in over:
        W.forget(book, p["id"])
    return [p["id"] for p in news], [p["id"] for p in over]


down = W.problem("service:n8n", "service_down", services=["n8n"], params={"name": "n8n"})
quiet = ([], [])
rnd(0)
check("a blip is nobody's news", rnd(5, down) == quiet and rnd(10) == quiet and rnd(15, down) == quiet
      and rnd(20) == quiet and rnd(25, down) == quiet, book)
rnd(30), rnd(35), rnd(40), rnd(45)
check("and is forgotten", book["problems"] == {}, book)
check("not told at once", rnd(50, down) == quiet and rnd(55, down) == quiet)
check("told when it has lasted", rnd(60, down) == (["service:n8n"], []))
check("once, however long it goes on", all(rnd(m, down) == quiet for m in range(65, 600, 5)))
check("a moment of answering is not over", rnd(600) == quiet and rnd(605, down) == quiet and rnd(610) == quiet)
check("over when it stays over, once", rnd(615) == quiet and rnd(620) == ([], ["service:n8n"]) and rnd(625) == quiet)

check("during its deploy nothing is told", all(rnd(m, down, held=["n8n"]) == quiet for m in range(700, 760, 5)))
check("  and it is, when the deploy left it broken", rnd(760, down) == (["service:n8n"], []))
check("a check that could not look does not call it over",
      all(rnd(m, blind=["service"]) == quiet for m in range(765, 860, 5)) and rnd(860, down) == quiet)
check("  nor does one that could not look at that service", all(
    rnd(m, blind=["service:n8n"]) == quiet for m in range(865, 900, 5)))
for m in range(900, 930, 5):
    rnd(m)

low = W.problem("disk:system", "disk_low")
full = W.problem("disk:system", "disk_full", "urgent")
for m in range(930, 965, 5):
    rnd(m, low)
check("a full disk is told at once, though 'low' was told", rnd(965, full) == (["disk:system"], []), book)
check("  and falling back to low is not news", rnd(970, low) == quiet and rnd(975, full) == quiet)
paid = W.problem("provider:x", "provider_credit", push=False)
check("what the portal tells is never told twice", all(rnd(m, paid, low) == quiet for m in range(980, 1100, 5))
      and all(not rnd(m, low)[1] for m in range(1100, 1130, 5)))
check("after a night with nobody looking, a start is not 'it lasted'",
      rnd(5000, down) == ([], []) and "service:n8n" not in rnd(5005, down)[0] and rnd(5010, down)[0] == ["service:n8n"])

print("\n'I know' is quiet, until its date and only about this")
book.clear(), rnd(0)
book["muted"] = {"service:n8n": {"until": 1e9 + 100 * 60, "level": "warn"}}
check("muted: not told", all(rnd(m, down) == quiet for m in range(5, 100, 5)))
check("told when the date passes and it is still broken", rnd(100, down) == (["service:n8n"], []))
book.clear(), rnd(0), rnd(5, low)
book["muted"] = {"disk:system": {"until": 1e12, "level": "warn"}}
check("a disk known to be low that is now full is told", rnd(10, full) == (["disk:system"], []))
book.clear(), rnd(0), rnd(5, down)
book["muted"] = {"service:n8n": {"until": 1e12, "level": "warn"}}
check("over while muted: quiet", all(rnd(m) == quiet for m in range(10, 40, 5)))
check("  and the next time is a new time", book["muted"] == {}, book)

# --- a whole round, as the thread runs it -------------------------------------

print("\nwhole rounds")
w._write({"memo": {"known": list(SERVICES)}})
house["/n8n"] = {}
minutes = [NOW + 60 * m for m in (0, 5, 10, 15, 20)]
for at in minutes:
    w.round(at)
check("five rounds with one broken service are one push", len(pushed) == 1, pushed)
check("  saying what, and what the family notices", pushed and pushed[0] == {"over": False, "problems": [{
    "what": "admin.health.service_down.what", "family": "admin.health.family.n8n",
    "do": "admin.health.service_down.do", "params": {"name": "n8n"}}]}, pushed)
house.update(WELL)
for m in (25, 30, 35, 40, 45):
    w.round(NOW + 60 * m)
check("  and one when it is over", len(pushed) == 2 and pushed[1]["over"] is True, pushed)

pushed.clear()
for name in ("/n8n", "/ping", "/health", "/api/ping"):
    house[name] = {}
for m in (50, 55, 60, 65):
    w.round(NOW + 60 * m)
check("many at once are one push, not one each", len(pushed) == 1 and len(pushed[0]["problems"]) == 5, pushed)
house.update(WELL)

pushed.clear(), w._write({"memo": {"known": list(SERVICES)}})
house["/n8n"], portal_up = {}, False
for at in minutes:
    w.round(at)
check("a push that did not go out is not counted as told", not pushed and not w.read()["problems"]["service:n8n"]["told"])
portal_up = True
w.round(NOW + 60 * 25)
check("  and goes out when it can", len(pushed) == 1, pushed)

print("\nwhen it is the portal that is down")
ntfy, portal_up = [], False
real_fetch = W.fetch
W.fetch = lambda url, **kw: (ntfy.append((url, json.loads(kw["data"]), kw["headers"])), (b"{}", {}))[1]


class Dep:
    notification_urls = staticmethod(lambda cfg: ("http://ntfy.invalid", ""))


SECRETS.write_text(SECRETS.read_text() + "NTFY_CREDENTIALS=a:b\n")
item = W.problem("service:home-core", "service_down", params={"name": "home-core"})
check("the admins are told by ntfy itself", W.tell(A._WatchHost, A.load_config(), [item], False, Dep) is True)
W.fetch, portal_up = real_fetch, True
check("  each admin on their own topic, and nobody else", [n[1]["topic"] for n in ntfy] == ["Tomi"], ntfy)
check("  in words, with the page it opens", ntfy and "home-core" in ntfy[0][1]["title"]
      and "admin.health" not in str(ntfy) and ntfy[0][1]["click"].endswith("/chat"), ntfy)

# --- the page -----------------------------------------------------------------

print("\nthe page")
from flask import session  # noqa: E402,F401
import bcrypt  # noqa: E402

SECRETS.write_text(SECRETS.read_text() + "ADMIN_PASSWORD_HASH="
                   + bcrypt.hashpw(b"a-long-test-password", bcrypt.gensalt(4)).decode() + "\n")
A.app.config.update(TESTING=True)
client = A.app.test_client()
check("asks for the password like every other", client.get("/health").status_code == 302)
with client.session_transaction() as sess:
    sess["authed"], sess["pw"], sess["_csrf"] = True, A._hash_fingerprint(A.admin_password_hash()), "c"


def page(path="/health"):
    r = client.get(path)
    return re.sub(r"\s+", " ", r.get_data(as_text=True)) if r.status_code == 200 else f"HTTP {r.status_code}"


def at(minute, *problems, unknown=None):
    w._write({})
    state = {}
    for m in (minute, 0):
        W.step(state, list(problems), [], set(), time.time() - m * 60, 1e9)
    w._write({**state, "unknown": unknown or {}})


w._write({})
check("before the first look it does not say yes", "nobody has looked lately" in page() and "Yes." not in page())
at(30)
check("a well house: yes", "Yes. Everything" in page(), page()[-900:])
check("  on the overview too", "Yes. Everything" in page("/"))
at(30, unknown={"camera": "the camera wall did not answer"})
check("something unchecked: not a yes", "Yes." not in page() and "Could not be checked" in page() and "Cameras" in page())
at(30, down)
body = page()
check("a problem: no, and the four things to know", "No. 1 thing" in body and "n8n does not work" in body
      and "workflows do not run" in body and "Deploy it again" in body and "(30 min)" in body, body[-2500:])
check("  with the button that does it", 'href="/deploy?target=n8n"' in body)
check("  and named on the overview", "n8n does not work" in page("/"))
check("the deploy page opens on that service", re.search(r'value="n8n" selected', page("/deploy?target=n8n")))
at(1, down)
check("one that just started is not yet a no", "Just noticed" in page() and "Yes. Everything" in page())
at(30, down)
r = client.post("/health/mute", data={"_csrf": "c", "id": "service:n8n", "days": "7"})
body = page()
check("'I know' moves it out of the answer, with its date",
      r.status_code == 302 and "Yes. Everything" in body and "You already know" in body
      and "No notifications until" in body, body[-1500:])
client.post("/health/mute", data={"_csrf": "c", "id": "service:n8n", "days": "0"})
check("  and can be taken back", "No. 1 thing" in page())
client.post("/health/mute", data={"_csrf": "c", "id": "service:n8n", "days": "4000"})
check("  not for ever", "No. 1 thing" in page())
check("a form without its token is refused", client.post("/health/mute", data={
    "id": "service:n8n", "days": "7"}).status_code == 403)
state = w.read()
state["at"] -= W.DAY
w._write(state)
check("a watcher that stopped is not a yes, nor a stale no", "nobody has looked lately" in page())
at(30, down)
house.update(WELL)
r = client.post("/health/check", data={"_csrf": "c"})
check("Check now looks now", r.status_code == 302 and "Yes. Everything" in page(), page()[-1500:])

# --- the words and the shipped manifest ---------------------------------------

print("\nevery problem has its words, in both complete languages")
for lang in ("en", "es"):
    cat = json.loads((HERE.parent / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
    keys = {f"admin.health.check.{c}" for c in W.CHECKS} | {f"admin.health.family.{n}" for n in (*W.FAMILY, "other")}
    keys |= {f"admin.health.verdict_{v}" for v in ("ok", "trouble", "unsure", "stale")}
    keys |= {f"admin.health.push.{k}" for k in ("where", "over", "many", "over_many")}
    for kind in W.WAIT:
        keys |= {v for v in W.words(W.problem("x", kind, params={"name": "n8n"})).values() if isinstance(v, str)}
    check(f"  {lang}", keys <= set(cat), sorted(keys - set(cat)))
check("  the portal lets them through", all(re.fullmatch(r"admin\.health\.[a-z0-9_.-]{1,80}", k) for k in keys))

print("\nthe shipped manifest can be watched")
dep = real_deployer()
dep.out = W._Quiet()
cfg = dep.load_yaml(HERE.parent / "config" / "home-stack.example.yml")
dep.apply_config_defaults(cfg), dep.fill_blank_dns_names(cfg), dep.alias_alfred_mcp_port(cfg)
cfg["derived"] = {"deploy_root": "/d", "hub_address": "h"}
blind, unreadable = set(), []
for name, spec in dep.load_yaml(dep.MANIFEST)["services"].items():
    cheap = [c for u in spec.get("units") or [] for c in u.get("verify") or [] if set(W.CHEAP) & set(c)]
    if spec.get("units") and not cheap:
        blind.add(name)
    for c in cheap:
        try:
            dep.interpolate(c, cfg)
        except dep.DeployError as exc:
            unreadable.append(f"{name}: {exc}")
check("every cheap check reads with the shipped config", not unreadable, unreadable)
# home-search's only check runs real searches on the internet, which a
# deploy may do and a watcher every five minutes may not.
check("and only home-search has none, so only its containers are watched", blind == {"home-search"}, blind)
check("the settings are in the example config, at their defaults",
      W.settings(dep.load_yaml(HERE.parent / "config" / "home-stack.example.yml")) == W.settings({})
      and "health:" in (HERE.parent / "config" / "home-stack.example.yml").read_text())
check("a mistyped setting is its default", W.settings({"services": {"admin": {"health": {
    "disk_warn_gb": "lots"}}}}) == W.settings({}))

print()
if failures:
    print(f"{len(failures)} FAILED: " + "; ".join(failures))
    raise SystemExit(1)
print("all checks passed")

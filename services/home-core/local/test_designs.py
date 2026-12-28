"""A conversation with the Architect or the Designer is a project with a past.
Run: python test_designs.py            against a stand-in for the git server
     GIT_TRY=http://host:port GIT_TRY_PASSWORD=... python test_designs.py
                                       the same checks against a real Forgejo"""
import base64
import json
import os
import re
import shutil
import sys
import tempfile
import time
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import designs as D  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:300]}")
    if not cond:
        failures.append(label)


class Reply:
    def __init__(self, status, body=None, raw=None):
        self.status_code, self.ok = status, status < 400
        self.content = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")

    def json(self):
        return json.loads(self.content)


class FakeForgejo:
    """The calls designs.py makes, refusing what the real one refuses."""

    def __init__(self):
        self.orgs, self.repos, self.calls = set(), {}, 0

    def request(self, method, url, json=None, params=None, auth=None, timeout=None):
        self.calls += 1
        path, params = unquote(url.split("/api/v1", 1)[1]), params or {}
        if auth != ("house", "pw"):
            return Reply(401, {"message": "no"})
        if (method, path) == ("POST", "/orgs"):
            if json["username"] in self.orgs:
                return Reply(422, {"message": "user already exists"})
            self.orgs.add(json["username"])
            return Reply(201, {})
        if m := re.fullmatch(r"/orgs/([^/]+)/repos", path):
            key = (m[1], json["name"])
            if key in self.repos:
                return Reply(409, {"message": "exists"})
            self.repos[key] = []
            return Reply(201, {})
        if (m := re.fullmatch(r"/repos/([^/]+)/([^/]+)", path)) and method == "DELETE":
            return Reply(404, {"message": "no repo"}) if self.repos.pop((m[1], m[2]), None) is None else Reply(204)
        m = re.fullmatch(r"/repos/([^/]+)/([^/]+)/(.*)", path)
        log = self.repos.get((m[1], m[2])) if m else None
        if log is None:
            return Reply(404, {"message": "no repo"})
        now = dict(log[-1]["files"]) if log else {}
        if m[3].startswith("git/trees/"):
            if not log:
                return Reply(400, {"message": "sha not found [main]"})
            return Reply(200, {"tree": [{"type": "blob", "path": p, "sha": D.blob_sha(b)} for p, b in now.items()]})
        if m[3] == "contents":
            for f in json["files"]:
                had = now.get(f["path"])
                if f["operation"] == "create" and had is not None:
                    return Reply(422, {"message": "repository file already exists"})
                if f["operation"] != "create" and (had is None or D.blob_sha(had) != f.get("sha")):
                    return Reply(422, {"message": "sha does not match"})
                if f["operation"] == "delete":
                    del now[f["path"]]
                else:
                    now[f["path"]] = base64.b64decode(f["content"])
            sha = f"{len(log) + 1:040x}"
            log.append({"sha": sha, "files": now, "touched": {f["path"] for f in json["files"]},
                        "commit": {"message": json["message"], "author": {"date": json["dates"]["author"]}}})
            return Reply(201, {"commit": {"sha": sha}})
        if m[3] == "commits":
            if not log:
                return Reply(409, {"message": "Git Repository is empty."})
            return Reply(200, [{"sha": c["sha"], "commit": c["commit"]} for c in reversed(log)
                               if not params.get("path") or params["path"] in c["touched"]])
        if m[3].startswith("raw/"):
            for c in log:
                if c["sha"] == params["ref"] and m[3][4:] in c["files"]:
                    return Reply(200, raw=c["files"][m[3][4:]])
            return Reply(404, {})
        return Reply(500)


root = tempfile.mkdtemp()
LOGIN = "999000111"
said, links = {}, {}
reads = []


def at(login, path):
    return os.path.join(root, login, *path.split("/"))


def listing(login, folder):
    out, base = [], at(login, folder)
    for d, _dirs, names in os.walk(base):
        for n in names:
            f = os.path.join(d, n)
            out.append((os.path.relpath(f, base).replace(os.sep, "/"), os.path.getsize(f), os.path.getmtime(f)))
    return out


def read(login, path):
    reads.append(path)
    with open(at(login, path), "rb") as f:
        return f.read()


def write(login, path, data):
    os.makedirs(os.path.dirname(at(login, path)), exist_ok=True)
    with open(at(login, path), "wb") as f:
        f.write(data)
    write.n += 1
    os.utime(at(login, path), (time.time() + write.n,) * 2)      # a clock that always moves


def move(login, a, b):
    if os.path.exists(at(login, a)):
        os.makedirs(os.path.dirname(at(login, b)), exist_ok=True)
        os.rename(at(login, a), at(login, b))


write.n = 0
real = os.environ.get("GIT_TRY")
fake = None if real else FakeForgejo()
git = D.Git(real or "http://git", os.environ.get("GIT_TRY_PASSWORD", "pw"), fake)
if real:                                    # a person of its own for each run
    LOGIN = f"9990{int(time.time())}"
hooks = D.Hooks(listing, read, write, lambda u, s, c: said.get((u, s, c), ("", "")),
                lambda u, s, c, known: [(p, os.path.getsize(at(u, p)), os.path.getmtime(at(u, p)))
                                        for p in dict.fromkeys([*known, *links.get((u, s, c), ())]) if os.path.exists(at(u, p))],
                copy=lambda u, a, b: write(u, b, read(u, a)), move=lambda u, a, b: move(u, a, b),
                remove=lambda u, p: shutil.rmtree(at(u, p), ignore_errors=True))
ds = D.Designs(os.path.join(root, "designs.db"), hooks, git)
ds.init_db()
ds.init_db()

print("a project's name")
check("out of what was asked", D.slug_of("¡Diseñá un brazo **simple** con servos, impreso en 3D!") == "disena-un-brazo-simple-con-servos", D.slug_of("¡Diseñá un brazo **simple** con servos, impreso en 3D!"))
check("never empty", D.slug_of("🙂 ¿?", "architect") == "architect")
check("never longer than a folder's name should be", len(D.slug_of("palabra " * 40)) <= 40)
for bad in ("../x", "a/../b", "/", "", ".git/config", "a/.git/x", "x\n", "a//b", "~$x.docx", "x.tmp"):
    check(f"  {bad!r} is not a file of a project", D.clean_path(bad) is None, D.clean_path(bad))
check("  'planos/casa ñ.svg' is", D.clean_path("planos/casa ñ.svg") == "planos/casa ñ.svg")

print("\none conversation, one project")
said[(LOGIN, "architect", 100)] = ("Un brazo con servos", "Un brazo con servos")
p = ds.ensure(LOGIN, "architect", 100)
check("made on the first message", p and p["slug"] == "un-brazo-con-servos", p)
check("  and the same one after", ds.ensure(LOGIN, "architect", 100)["slug"] == p["slug"])
said[(LOGIN, "architect", 200)] = said[(LOGIN, "architect", 100)]
p2 = ds.ensure(LOGIN, "architect", 200)
check("the same words again: another project", p2["slug"] == "un-brazo-con-servos-2", p2)
write(LOGIN, "projects/casa/mine.txt", b"by hand")
said[(LOGIN, "designer", 300)] = ("Casa", "")
check("a folder already there is not taken over", ds.ensure(LOGIN, "designer", 300)["slug"] == "casa-2")
check("somebody else's has nothing to do with it", ds.of("999000222", "architect", 100) is None
      and ds.ensure("999000222", "architect", 100, "Un brazo con servos")["slug"] == "un-brazo-con-servos")
check("no conversation, no project", ds.ensure(LOGIN, "architect", 0) is None)

print("\neach answer that changed something is a version")
home = ds.folder(p)
check("nothing made yet, nothing saved", ds.save(p) == "")
write(LOGIN, f"{home}/brazo.svg", b"<svg>1</svg>")
write(LOGIN, f"{home}/fuentes/brazo ñ.json", b"{}")
write(LOGIN, f"{home}/.oculto", b"x")
v1 = ds.save(p)
check("the first", re.fullmatch(r"[0-9a-f]{40}", v1 or ""), v1)
check("  with the files, not the hidden one", sorted(git.tree(ds.owner(LOGIN), p["slug"])) == ["brazo.svg", "fuentes/brazo ñ.json"],
      git.tree(ds.owner(LOGIN), p["slug"]))
reads.clear()
check("nothing changed: no version, and nothing read again", ds.save(p) == "" and not reads, reads)
said[(LOGIN, "architect", 100)] = ("Un brazo con servos", "Más   largo,\nporfa " + "x" * 200)
write(LOGIN, f"{home}/brazo.svg", b"<svg>2</svg>")
v2 = ds.save(p)
vs = ds.versions(p, "brazo.svg")
check("the second is called what was asked", [v["rev"] for v in vs] == [v2, v1] and vs[0]["what"].startswith("Más largo, porfa")
      and len(vs[0]["what"]) <= 120 and vs[1]["what"] == "Un brazo con servos", vs)
check("  and only the file that changed was read", reads == [f"{home}/brazo.svg"], reads)
check("the file it did not touch has one", len(ds.versions(p, "fuentes/brazo ñ.json")) == 1)
check("the old one is still there", ds.file(p, "brazo.svg", v1) == b"<svg>1</svg>" and ds.file(p, "brazo.svg", v2) == b"<svg>2</svg>")
check("a version is a version's name, not a branch or a trick", ds.file(p, "brazo.svg", "main") is None
      and ds.file(p, "../x", v1) is None and ds.file(p, "brazo.svg", "0" * 40) is None)
write(LOGIN, f"{home}/brazo.svg", b"<svg>2</svg>")
check("written again the same: no version", ds.save(p) == "")

print("\nwhat an answer delivered from elsewhere belongs to it")
write(LOGIN, "plans/casa-v1.html", b"<html>")
links[(LOGIN, "architect", 100)] = ["plans/casa-v1.html"]
v3 = ds.save(p)
check("saved under its name", v3 and "casa-v1.html" in git.tree(ds.owner(LOGIN), p["slug"]))
links[(LOGIN, "architect", 100)] = []
check("and not deleted when the link is an old one", ds.save(p) == "" and "casa-v1.html" in git.tree(ds.owner(LOGIN), p["slug"]))
check("its files say where each one is", {f["path"]: f["source"] for f in ds.files(p)}["casa-v1.html"] == "plans/casa-v1.html"
      and len(ds.files(p)) == 3, ds.files(p))
check("  both ways", (ds.path_of(p, "plans/casa-v1.html"), ds.path_of(p, f"{home}/brazo.svg"), ds.path_of(p, "plans/other.html"))
      == ("casa-v1.html", "brazo.svg", None))

print("\ngoing back")
v4 = ds.restore(p, "brazo.svg", v1, "Vuelve a la versión 1")
check("the older one is the file again", read(LOGIN, f"{home}/brazo.svg") == b"<svg>1</svg>")
check("  as a new version: nothing is lost", v4 and [v["rev"] for v in ds.versions(p, "brazo.svg")] == [v4, v2, v1])
try:
    ds.restore(p, "brazo.svg", "f" * 40, "x")
    check("a version that is not there is said", False)
except D.DesignError:
    check("a version that is not there is said", True)
os.remove(at(LOGIN, f"{home}/brazo.svg"))
v5 = ds.save(p)
check("a file taken out of the folder leaves the newest version", v5 and "brazo.svg" not in git.tree(ds.owner(LOGIN), p["slug"]))
check("  not the past", ds.file(p, "brazo.svg", v2) == b"<svg>2</svg>")
check("  and can be brought back", ds.restore(p, "brazo.svg", v2, "De vuelta") and read(LOGIN, f"{home}/brazo.svg") == b"<svg>2</svg>")
row = ds.of(LOGIN, "architect", 100)
check("the project knows how much it has", (row["versions"], row["files"]) == (6, 3) and row["saved"], row)

print("\nwhen the git server is not there")
if not real:
    down = D.Designs(ds.db_path, hooks, D.Git("http://127.0.0.1:9", "pw"))
    write(LOGIN, f"{home}/brazo.svg", b"<svg>3</svg>")
    try:
        down.save(p)
        check("it is said", False)
    except D.GitDown:
        check("it is said", True)
    check("  and the next save has it", ds.save(p) and ds.file(p, "brazo.svg", ds.versions(p, "brazo.svg")[0]["rev"]) == b"<svg>3</svg>")
off = D.Designs(ds.db_path, hooks)
check("switched off: a folder and no versions", off.save(p) is None and off.versions(p, "brazo.svg") == []
      and "version" not in off.told(p, "tomi/alfred"))
tells = ds.told(p, "tomi/alfred")
check("the profession is told the folder, the same words every time",
      "`tomi/alfred/projects/un-brazo-con-servos/`" in tells and tells == ds.told(ds.of(LOGIN, "architect", 100), "tomi/alfred"))

print("\na copy, and what is deleted")
was = {f["path"] for f in ds.files(p)}
twin = ds.fork(p, 900)
ds.save(twin, "Una copia")
check("the copy has every file, and a past of its own", {f["path"] for f in ds.files(twin)} == was
      and [v["what"] for v in ds.versions(twin, "brazo.svg")] == ["Una copia"] and twin["slug"] != p["slug"], ds.files(twin))
check("  and knows whose copy it is", p["slug"] in ds.told(twin, "tomi/alfred") and twin["slug"] in ds.told(twin, "tomi/alfred"))
ds.bin(p)
check("a deleted one is no project, and its name stays taken", ds.of(LOGIN, "architect", 100) is None and ds.ensure(LOGIN, "architect", 100, "x") is None
      and p["slug"] not in [x["slug"] for x in ds.list(LOGIN, "architect")] and not os.path.exists(at(LOGIN, home)))
gone = ds.of(LOGIN, "architect", 100, deleted=True)
ds.unbin(gone)
check("  put back, with its past", ds.of(LOGIN, "architect", 100) and os.path.exists(at(LOGIN, home)) and ds.file(p, "brazo.svg", v2) == b"<svg>2</svg>")
ds.bin(p)
ds.destroy(ds.of(LOGIN, "architect", 100, deleted=True))
check("for good: no folder, no repository, no row", not os.path.exists(at(LOGIN, f"{D.TRASH}/{p['slug']}")) and ds.of(LOGIN, "architect", 100, deleted=True) is None
      and git.call("GET", f"/repos/{ds.owner(LOGIN)}/{p['slug']}/commits") is None)
git.delete(ds.owner(LOGIN), p["slug"])
check("  and again, which is what happens when it stopped half way", True)
check("  the copy is whole", {f["path"] for f in ds.files(twin)} == was and git.tree(ds.owner(LOGIN), twin["slug"]))

shutil.rmtree(root, ignore_errors=True)
print(f"\n{len(failures)} failed: {failures}" if failures else "\nall passed")
sys.exit(1 if failures else 0)

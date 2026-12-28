"""A conversation with the Architect or the Designer is a project (2026-12-27).
Run: python test_design_projects.py

designs.py has its own test. This is the portal's half, on a share that is a
folder of this machine and a git server that is a list: what the profession is
told, what is saved after an answer, what the page may ask for and whose it is."""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta

SRC = os.path.dirname(os.path.abspath(__file__))
top = tempfile.mkdtemp()
dst = os.path.join(top, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("backup_data", "history", "__pycache__"))
os.chdir(dst)
os.makedirs("backup_data", exist_ok=True)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32, GIT_SERVER_URL="")
ME, OTHER = "999000111", "999000222"
with open("users.json", "w", encoding="utf-8") as f:
    json.dump([{"username": ME, "nanobot_id": 1}, {"username": OTHER, "nanobot_id": 2}], f)
sys.path.insert(0, dst)
import app as A  # noqa: E402
import designs as D  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:300]}")
    if not cond:
        failures.append(label)


# --- a share on this disk ---
share = os.path.join(top, "share")


def disk(unc):
    return os.path.join(share, *unc.replace("\\", "/").split("/")[4:])


A.FILES_FOLDERS.clear()
A.FILES_FOLDERS.update({ME: "tomi", OTHER: "mora"})
for who in ("tomi", "mora"):
    os.makedirs(os.path.join(share, who, "alfred"))
A.smbclient = types.SimpleNamespace(
    scandir=lambda u: list(os.scandir(disk(u))), stat=lambda u: os.stat(disk(u)),
    open_file=lambda u, mode="r", **k: open(disk(u), mode), makedirs=lambda u, exist_ok=False: os.makedirs(disk(u), exist_ok=exist_ok),
    replace=lambda a, b: os.replace(disk(a), disk(b)))


class Git:
    """The five calls of designs.Git, in memory."""
    down = False

    def __init__(self):
        self.repos = {}

    def make(self, owner, repo, about=""):
        if self.down:
            raise D.GitDown("away")
        self.repos.setdefault((owner, repo), [])

    def tree(self, owner, repo):
        if self.down:
            raise D.GitDown("away")
        log = self.repos[(owner, repo)]
        return {p: D.blob_sha(b) for p, b in log[-1][1].items()} if log else {}

    def save(self, owner, repo, files, message, who, when=None):
        log = self.repos[(owner, repo)]
        now = dict(log[-1][1]) if log else {}
        for op, path, data, _sha in files:
            now.pop(path, None) if op == "delete" else now.update({path: data})
        log.append((f"{len(log) + 1:040x}", now, {f[1] for f in files}, message))
        return log[-1][0]

    def versions(self, owner, repo, path=None, limit=50):
        if self.down:
            raise D.GitDown("away")
        return [{"sha": c[0], "commit": {"message": c[3], "author": {"date": "2026-12-27T10:00:00Z"}}}
                for c in reversed(self.repos[(owner, repo)]) if path in c[2]]

    def read(self, owner, repo, path, rev):
        return next((c[1].get(path) for c in self.repos[(owner, repo)] if c[0] == rev), None)


git = A.DESIGNS.git = Git()
A.DESIGNS.init_db()
A.init_persona_db()
A.init_theme_db()
A.init_bgtask_db()
A.init_delegations_db()


def client(login):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"] = login
        s["csrf_token"] = "tok"
    return c


me, other = client(ME), client(OTHER)
H = {"X-CSRF-Token": "tok"}
SPACE, HOME = "architect", "tomi/alfred/projects/"
long_ago = int((datetime.now(A.TASKS_TZ) - timedelta(days=9)).timestamp() * 1000)
day0 = datetime.fromtimestamp(long_ago / 1000, A.TASKS_TZ).date().isoformat()
today = A._tasks_today().isoformat()


def say(role, text, ts, conv=long_ago, day=None, who=ME, space=SPACE):
    A.append_user_history(who, {"role": role, "text": text, "ts": ts, "conv": conv}, day or day0, space)


def put(path, data):
    f = os.path.join(share, *path.split("/"))
    os.makedirs(os.path.dirname(f), exist_ok=True)
    with open(f, "wb") as out:
        out.write(data)
    put.n += 1
    os.utime(f, (time.time() + put.n,) * 2)


put.n = 0

print("a project lasts")
say("user", "Un brazo con servos", long_ago)
say("bot", "Empecemos", long_ago + 60_000)
check("picked up nine days later it is the same conversation, and the same session",
      A._conversation_day(ME, today, long_ago, SPACE) == day0, A._conversation_day(ME, today, long_ago, SPACE))
check("  whatever day the page believes it is",
      A._conversation_day(ME, "2026-07-01", long_ago, SPACE) == day0, A._conversation_day(ME, "2026-07-01", long_ago, SPACE))
check("  the ordinary chat's rule is untouched", A._conversation_day(ME, today, long_ago, None) == today)
check("  and one that is not there makes nothing up", A._conversation_day(ME, today, long_ago - 5, SPACE) == today)
now = int(time.time() * 1000)
say("user", "Más grande", now)
check("one entry in the list, not one per silence", [s["start"] for s in A._split_sessions(A.load_user_history(ME, day0, SPACE), SPACE)] == [long_ago])

print("\nwhat the profession is told")
text = A._compose_turn_content(ME, "Un brazo con servos", [], [], SPACE, conv=long_ago)
check("the project's folder", f"`{HOME}un-brazo-con-servos/`" in text, text[-600:])
check("  as standing context, not as something the person said", text.index(HOME) < text.index(A.STANDING_CLOSE))
check("in the Designer's chat too", "projects/" in A._compose_turn_content(ME, "Un afiche", [], [], "designer", conv=now))
for space in (None, "teacher", "private", "programmer"):
    check(f"  not in {space or 'the ordinary chat'}", "alfred/projects/" not in A._compose_turn_content(ME, "Hola", [], [], space, conv=now))

print("\nafter an answer")
put(HOME + "un-brazo-con-servos/brazo.svg", b"<svg>1</svg>")
put("tomi/alfred/documents/lista.html", b"<html>lista</html>")
A._design_wanted.clear()
say("bot", "Listo: [brazo](download:tomi/alfred/projects/un-brazo-con-servos/brazo.svg) y [lista](<download:tomi/alfred/documents/lista.html>) "
           "y [otro](download:mora/alfred/x.svg)", now + 60_000)
check("the answer asks for a save", A._design_wanted == {(ME, SPACE, long_ago)}, A._design_wanted)
git.down = True
A._designs_save_wanted()
check("the git server away: it is tried again", A._design_wanted == {(ME, SPACE, long_ago)})
git.down = False
A._designs_save_wanted()
repo = git.repos.get(("person-999000111", "un-brazo-con-servos"))
check("then the first version has what was made and what was linked", repo and sorted(repo[0][1]) == ["brazo.svg", "lista.html"] and not A._design_wanted,
      repo and sorted(repo[0][1]))
check("  called what was asked", repo[0][3].startswith("Más grande\n"), repo[0][3])
say("user", "Más angosto", now + 120_000)
put(HOME + "un-brazo-con-servos/brazo.svg", b"<svg>2</svg>")

print("\nwhat the page asks for")
q = f"?space={SPACE}&conv={long_ago}"
d = me.get("/chat/project" + q).get_json()
check("the files, newest first, after saving what changed", [f["path"] for f in d["files"]] == ["brazo.svg", "lista.html"]
      and d["project"]["versions"] == 2 and d["project"]["folder"] == HOME + "un-brazo-con-servos", d)
url = d["files"][0]["url"]
vs = me.get(f"/chat/project/versions{q}&file={url}").get_json()["versions"]
check("the versions of one", [v["what"] for v in vs] == ["Más angosto", "Más grande"], vs)
r = me.get(vs[1]["url"])
check("an older one as it was", r.data == b"<svg>1</svg>" and "sandbox" in r.headers["Content-Security-Policy"].lower()
      and r.headers["Content-Disposition"].startswith("attachment"), (r.status_code, dict(r.headers)))
check("the list of conversations says it is one", [(s.get("design") or {}).get("versions") for s in me.get(f"/chat/sessions?space={SPACE}").get_json()["sessions"]] == [2])
r = me.post("/chat/project/restore", json={"space": SPACE, "conv": long_ago, "file": url, "rev": vs[1]["rev"]}, headers=H)
with open(os.path.join(share, *HOME.split("/"), "un-brazo-con-servos", "brazo.svg"), "rb") as f:
    check("an older one put back", r.status_code == 200 and f.read() == b"<svg>1</svg>", r.data)
check("  as one more version, with no leftovers in the folder", len(repo) == 3 and os.listdir(os.path.join(share, *HOME.split("/"), "un-brazo-con-servos")) == ["brazo.svg"])
check("  a version nobody has is refused", me.post("/chat/project/restore", json={"space": SPACE, "conv": long_ago, "file": url, "rev": "f" * 40}, headers=H).status_code == 502)
git.down = True
check("the git server away: the files are still listed", sorted(f["path"] for f in me.get("/chat/project" + q).get_json()["files"]) == ["brazo.svg", "lista.html"])
check("  and the versions say they are not", me.get(f"/chat/project/versions{q}&file={url}").status_code == 502)
git.down = False

check("and a request that is not from our page is refused", me.post("/chat/project/restore", json={}).status_code == 403)

print("\nwhose it is")
check("somebody else sees no project", other.get("/chat/project" + q).get_json() == {"project": None})
check("  no versions", other.get(f"/chat/project/versions{q}&file={url}").get_json() == {"versions": []})
check("  no old file", other.get(vs[1]["url"]).status_code == 404)
check("  and puts nothing back", other.post("/chat/project/restore", json={"space": SPACE, "conv": long_ago, "file": url, "rev": vs[1]["rev"]}, headers=H).status_code == 404)
check("nobody signed in, nothing", A.app.test_client().get("/chat/project" + q).status_code in (302, 401))
for bad in ("/chat/download/mora/alfred/x.svg", "/chat/download/tomi/alfred/projects/un-brazo-con-servos/../../documents/lista.html", "x", ""):
    check(f"  {bad or 'nothing'!r} is not a file of it", me.get(f"/chat/project/versions{q}&file={bad}").get_json() == {"versions": []})
check("the tables with a person in them are in the list", {("designs.db", "design_projects", "username"), ("designs.db", "design_files", "username")} <= set(A.LOGIN_KEYED_TABLES))

print("\nwithout the git server, or without a share")
A.DESIGNS.git = None
d = me.get("/chat/project" + q).get_json()
check("a project is its folder", d["project"]["kept"] is False and sorted(f["path"] for f in d["files"]) == ["brazo.svg", "lista.html"], d)
A.FILES_FOLDERS.pop(OTHER)
check("no folder of their own: the chat goes on as any other", "alfred/projects" not in A._compose_turn_content(OTHER, "Hola", [], [], SPACE, conv=now))
page = me.get("/chat/architect").get_data(as_text=True)
check("the page has the list and the versions", 'data-cv="versions"' in page and 'id="proj-recent"' in page and "IS_PROJECT = true" in page)
check("  and midnight does not end one: a day's link, a new load and a page left open all go on with it",
      "if (LASTS && !dayView && allMsgs.length" in page and "if (last) return openSessionEntry(last);" in page
      and "if (LASTS && !openConv)" in page)
page = me.get("/chat/teacher").get_data(as_text=True)
check("  and a chat that draws nothing does not", 'data-cv="versions"' not in page and 'id="proj-recent"' not in page and "IS_PROJECT = false" in page)

os.chdir("/")
shutil.rmtree(top, ignore_errors=True)
print(f"\n{len(failures)} failed: {failures}" if failures else "\nall passed")
sys.exit(1 if failures else 0)

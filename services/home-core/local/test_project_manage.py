"""Rename, fork and delete, for every profession that has projects (2026-12-27).
Run: python test_project_manage.py

On a share that is a folder of this machine, a git server that is a list, and an
assistant and an omp-serve that write down what they are asked."""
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
    replace=lambda a, b: os.replace(disk(a), disk(b)), rename=lambda a, b: move(a, b))
away = set()                    # what the share refuses to do


def move(a, b):
    if "move" in away:
        raise OSError("sharing violation")
    if os.path.exists(disk(b)):
        raise FileExistsError(b)            # as SMB does
    os.rename(disk(a), disk(b))


def copyfile(a, b):
    if "copy" in away and b.endswith("dos.svg"):
        raise OSError("disk full")
    shutil.copyfile(disk(a), disk(b))


sys.modules["smbclient.shutil"] = types.SimpleNamespace(copyfile=copyfile, rmtree=lambda u: shutil.rmtree(disk(u)))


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

    def delete(self, owner, repo):
        if self.down:
            raise D.GitDown("away")
        self.repos.pop((owner, repo), None)


git = A.DESIGNS.git = Git()
A.DESIGNS.init_db()
A.PROJECT_BIN.init_db()
A.init_chat_titles_db()
A.init_persona_db()
A.init_theme_db()
A.init_bgtask_db()
A.init_delegations_db()

asked, answers = [], {}


def post(url, headers=None, json=None, auth=None, timeout=None, **k):
    what = url.rsplit("/", 1)[-1]
    asked.append((what, json))
    code = answers.get(what, 200)
    if code == 0:
        raise A.requests.ConnectionError("away")
    return types.SimpleNamespace(status_code=code, ok=code < 400, json=lambda: {"ok": code < 400})


A.requests = types.SimpleNamespace(post=post, RequestException=A.requests.RequestException, ConnectionError=A.requests.ConnectionError)
A._omp_url = lambda username: "http://omp"


def client(login):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"] = login
        s["csrf_token"] = "tok"
    return c


me, other = client(ME), client(OTHER)
H = {"X-CSRF-Token": "tok"}
today = A._tasks_today().isoformat()
yesterday = (A._tasks_today() - timedelta(days=1)).isoformat()


def at(day, n=0):
    return int(datetime.fromisoformat(day).replace(tzinfo=A.TASKS_TZ).timestamp() * 1000) + 60_000 * (n + 1)


def go(c, what, space, conv, **more):
    r = c.post(f"/chat/project/{what}", json={"space": space, "conv": conv, **more}, headers=H)
    return r.status_code, r.get_json()


def listed(c, space):
    return [(s["start"], s["title"], s["count"], (s.get("design") or {}).get("files"))
            for s in c.get(f"/chat/sessions?space={space}").get_json()["sessions"]]


def binned(c, space):
    return [(b["conv"], b["name"], b["days"]) for b in c.get(f"/chat/project/bin?space={space}").get_json()["deleted"]]


def texts(space, conv, who=ME):
    return [m["text"] for day in sorted(A._project_days(who, space, conv)) for m in A._project_days(who, space, conv)[day]]


for SPACE in A.LASTING_SPACES:
    draws = SPACE in A.DESIGN_SPACES
    print(f"\n=== {SPACE}")
    conv, beside = at(yesterday), at(yesterday, 30)
    more = {"project": "blog"} if not draws else {}

    def say(role, text, ts, c=conv, day=yesterday, who=ME):
        return A.append_user_history(who, {"role": role, "text": text, "ts": ts, "conv": c, **more}, day, SPACE)

    say("user", f"Un brazo de {SPACE}", conv)
    slug = f"un-brazo-de-{SPACE}"
    folder = os.path.join(share, "tomi", "alfred", "projects")
    if draws:
        A._design_ensure(ME, SPACE, conv)
        os.makedirs(os.path.join(folder, slug))
        for n in ("uno.svg", "dos.svg"):
            with open(os.path.join(folder, slug, n), "w") as f:
                f.write(n)
    say("bot", f"Listo: [uno](download:tomi/alfred/projects/{slug}/uno.svg)", conv + 1000)
    say("user", "Otra cosa", beside, beside)
    say("bot", "Otra respuesta", beside + 1000, beside)
    if draws:
        A._designs_save_wanted()
        p = A.DESIGNS.of(ME, SPACE, conv)
        check("(a project with two files and a version)", (p["slug"], p["files"], p["versions"]) == (slug, 2, 1), p)
    else:
        # The Programmer's is filed under each day it is picked up on.
        say("user", "Sigue", at(today), day=today)
        say("bot", "Sigo", at(today) + 1000, day=today)

    print("rename")
    code, d = go(me, "rename", SPACE, conv, name="  Brazo \n nuevo  ")
    check("it has the name it was given", code == 200 and all(s[1] == "Brazo nuevo" for s in listed(me, SPACE) if s[0] == conv), (code, d, listed(me, SPACE)))
    A._store_chat_title(ME, A._title_key(yesterday, conv, SPACE), "Lo que dice el modelo")
    check("  and the titler does not change it", all(s[1] == "Brazo nuevo" for s in listed(me, SPACE) if s[0] == conv), listed(me, SPACE))
    if not draws:
        A._store_chat_title(ME, A._title_key(today, conv, SPACE), "")
        with A.sqlite3.connect(A.CHAT_TITLES_DB_PATH) as db:
            db.execute("DELETE FROM chat_titles WHERE session_id=?", (A._title_key(today, conv, SPACE),))
        check("  a later day of it wears the same", [s[1] for s in listed(me, SPACE) if s[0] == conv] == ["Brazo nuevo"] * 2, listed(me, SPACE))
    check("  no name is refused", go(me, "rename", SPACE, conv, name=" ")[0] == 400)
    if draws:
        check("  its folder and repository keep theirs", A.DESIGNS.of(ME, SPACE, conv)["slug"] == slug and os.path.isdir(os.path.join(folder, slug)))

    print("whose it is")
    for what in ("rename", "fork", "delete", "undelete"):
        check(f"  somebody else cannot {what} it", go(other, what, SPACE, conv, name="x")[0] == 404)
        check(f"  nor a page that is not ours", me.post(f"/chat/project/{what}", json={"space": SPACE, "conv": conv}).status_code == 403)
        check(f"  nothing there, nothing to {what}", go(me, what, SPACE, conv + 7, name="x")[0] == 404)
    check("  it is all still there", len(texts(SPACE, conv)) == (2 if draws else 4))

    print("fork")
    before = texts(SPACE, conv)
    A._queue_add(A._conv_chat_id(ME, yesterday, conv, SPACE), A._queue_item(ME, yesterday, conv, SPACE, "x", [], []))
    check("not while something waits to be answered", go(me, "fork", SPACE, conv)[0] == 409 and go(me, "delete", SPACE, conv)[0] == 409)
    A._queues.clear()
    if draws:
        answers["fork"] = 0
        check("the assistant away: no copy", go(me, "fork", SPACE, conv)[0] == 503 and len(listed(me, SPACE)) == 2)
        answers.clear()
        away.add("copy")
        asked.clear()
        check("the share fails half way: no copy, and nothing left of it", go(me, "fork", SPACE, conv)[0] == 502
              and len(listed(me, SPACE)) == 2 and sorted(x for x in os.listdir(folder) if SPACE in x) == [slug]
              and len(A.DESIGNS.list(ME, SPACE)) == 2 and asked[-1][0] == "redact", (listed(me, SPACE), os.listdir(folder), asked))
        away.clear()
    asked.clear()
    code, d = go(me, "fork", SPACE, conv)
    new = (d or {}).get("conv")
    check("a second one, named after the first", code == 200 and [s[1] for s in listed(me, SPACE) if s[0] == new] == [d["name"]]
          and "Brazo nuevo" in d["name"] and d["name"] != "Brazo nuevo", (code, d, listed(me, SPACE)))
    got = texts(SPACE, new)
    check("  with what was said, in order", len(got) == len(before) and got[0] == before[0] and [s[2] for s in listed(me, SPACE) if s[0] == new] == [len(before)], got)
    check("  the first as it was", texts(SPACE, conv) == before)
    if draws:
        c = A.DESIGNS.of(ME, SPACE, new)
        check("  its own files, repository and first version", c["slug"] == slug + "-2" and sorted(os.listdir(os.path.join(folder, c["slug"]))) == ["dos.svg", "uno.svg"]
              and len(git.repos[("person-999000111", c["slug"])]) == 1 and c["files"] == 2, c)
        check("  the conversation links to its own", f"projects/{slug}-2/uno.svg" in got[1] and f"projects/{slug}/" not in got[1], got[1])
        check("  the assistant copies all it remembers", asked[0] == ("fork", {"channel": "websocket", "whole": True,
              "source_chat_id": A._conv_chat_id(ME, yesterday, conv, SPACE), "target_chat_id": A._conv_chat_id(ME, today, new, SPACE)}), asked)
        told = A.DESIGNS.told(c, "tomi/alfred")
        check("  and is told where the files are now", f"tomi/alfred/projects/{slug}-2/" in told and f"copy of the project `{slug}`" in told
              and "copy of" not in A.DESIGNS.told(A.DESIGNS.of(ME, SPACE, conv), "tomi/alfred"), told)
        with open(os.path.join(folder, c["slug"], "uno.svg"), "w") as f:
            f.write("cambiado")
        A.DESIGNS.save(c)
        with open(os.path.join(folder, slug, "uno.svg")) as f:
            check("  changing one leaves the other alone", f.read() == "uno.svg" and len(git.repos[("person-999000111", slug)]) == 1)
    else:
        check("  of the same project", A._conversation_project(ME, new) == "blog")
        check("  and the engine will be told all of it", "Un brazo" in A._opencode_handover(ME, new, 0, "go") or len(A._opencode_conv_msgs(ME, new)) == 4)
        say("user", "Fix request #7, asked of Alfred: algo", at(yesterday, 60), at(yesterday, 60))
        check("  a fix request has one conversation", go(me, "fork", SPACE, at(yesterday, 60))[0] == 409)

    print("delete")
    if draws:
        away.add("move")
        check("the share fails: nothing is deleted", go(me, "delete", SPACE, conv)[0] == 502 and texts(SPACE, conv) == before
              and A.DESIGNS.of(ME, SPACE, conv) and binned(me, SPACE) == [])
        away.clear()
    A._conv_write(ME, yesterday, conv, SPACE)
    others = [s for s in listed(me, SPACE) if s[0] != conv]
    code, d = go(me, "delete", SPACE, conv)
    check("it is gone from the list, and nothing else is", code == 200 and listed(me, SPACE) == others, (code, d))
    check("  and from the history", texts(SPACE, conv) == [] and me.get(f"/chat/history?date={yesterday}&space={SPACE}&start={conv}").get_json() == [])
    check("  nor is it where the next message goes", A._conv_read(ME, yesterday, SPACE) != conv)
    check("  it can be put back, for thirty days", binned(me, SPACE) == [(conv, "Brazo nuevo", 30)] and binned(other, SPACE) == [], binned(me, SPACE))
    check("  the assistant forgets nothing yet", [a for a in asked if a[0] == "redact"] == [])
    if draws:
        check("  its folder is out of sight", not os.path.exists(os.path.join(folder, slug)) and sorted(os.listdir(os.path.join(folder, ".trash", slug))) == ["dos.svg", "uno.svg"])
        check("  no project, no file, no version of it", me.get(f"/chat/project?space={SPACE}&conv={conv}").get_json() == {"project": None})
        A._design_changed(ME, SPACE, conv)
        A._designs_save_wanted()
        check("  and nothing makes it again", A.DESIGNS.of(ME, SPACE, conv) is None and not os.path.exists(os.path.join(folder, slug)))
    check("  deleting it twice says it is gone", go(me, "delete", SPACE, conv)[0] == 404)
    for path in ("/chat/send", "/chat/queue"):
        r = me.post(path, json={"space": SPACE, "conv": conv, "content": "hola", "date": yesterday, "project": "blog"}, headers=H)
        check(f"  {path}: nothing more is said in it", r.status_code == 410 and r.get_json()["error"], (r.status_code, r.data[:200]))
    say("bot", "Una respuesta tardía", conv + 5000)
    check("  an answer that was on its way does not bring it back", listed(me, SPACE) == others)

    print("put back")
    if draws:
        away.add("move")
        check("the share fails: it stays deleted", go(me, "undelete", SPACE, conv)[0] == 502 and len(binned(me, SPACE)) == 1 and texts(SPACE, conv) == [])
        away.clear()
    code, d = go(me, "undelete", SPACE, conv)
    back = texts(SPACE, conv)
    check("all of it, with the late answer", code == 200 and sorted(back) == sorted(before + ["Una respuesta tardía"]) and binned(me, SPACE) == [], (code, back))
    check("  in the list, with its name", {s[1] for s in listed(me, SPACE) if s[0] == conv} == {"Brazo nuevo"} and d["conv"] == conv, listed(me, SPACE))
    check("  the one beside it is as it was", texts(SPACE, beside) == ["Otra cosa", "Otra respuesta"])
    if draws:
        check("  its files and its past", sorted(os.listdir(os.path.join(folder, slug))) == ["dos.svg", "uno.svg"]
              and me.get(f"/chat/project?space={SPACE}&conv={conv}").get_json()["project"]["versions"] == 1)

    print("for good")
    go(me, "delete", SPACE, conv)
    asked.clear()
    A._projects_empty_bin(time.time() + 29 * 86400)
    check("not on the 29th day", len(binned(me, SPACE)) == 1 and asked == [])
    late = time.time() + 31 * 86400
    answers["redact"] = 0
    A._projects_empty_bin(late)
    check("the assistant away: tried again later", len(binned(me, SPACE)) == 1 and (not draws or ("person-999000111", slug) in git.repos))
    answers.clear()
    if draws:
        git.down = True
        A._projects_empty_bin(late)
        check("the git server away: tried again later", len(binned(me, SPACE)) == 1)
        git.down = False
    else:
        answers["forget"] = 404
        A._projects_empty_bin(late)
        check("an omp-serve that cannot forget yet: tried again later", len(binned(me, SPACE)) == 1)
        answers.clear()
        A._opencode_seen(f"{ME}:{conv}:go", set_ms=5)
    asked.clear()
    A._projects_empty_bin(late)
    check("then nothing is left", binned(me, SPACE) == [] and go(me, "undelete", SPACE, conv)[0] == 404
          and not [k for k in A._chat_titles(ME) if k.endswith(f":{conv}")], (binned(me, SPACE), A._chat_titles(ME)))
    days = [yesterday] if draws else [yesterday, today]
    check("  the assistant forgets each of its sessions", [a[1]["chat_id"] for a in asked if a[0] == "redact"] == [A._conv_chat_id(ME, x, conv, SPACE) for x in days], asked)
    if draws:
        check("  its folder, its repository and its name", not os.path.exists(os.path.join(folder, ".trash", slug)) and ("person-999000111", slug) not in git.repos
              and A.DESIGNS.of(ME, SPACE, conv, deleted=True) is None)
        check("  the copy goes on by itself", sorted(os.listdir(os.path.join(folder, slug + "-2"))) == ["dos.svg", "uno.svg"] and len(git.repos[("person-999000111", slug + "-2")]) == 2)
    else:
        check("  and omp-serve too", len([a for a in asked if a[0] == "forget"]) == 4 and A._opencode_seen(f"{ME}:{conv}:go") is None, asked)
        check("  the copy goes on by itself", len(texts(SPACE, new)) == 4)

print("\n=== everywhere else")
for space in ("teacher", "private", ""):
    c = at(yesterday)
    A.append_user_history(ME, {"role": "user", "text": "Hola", "ts": c, "conv": c}, yesterday, space)
    check(f"{space or 'the ordinary chat'} has no projects to manage", all(go(me, w, space, c, name="x")[0] == 404 for w in ("rename", "fork", "delete", "undelete"))
          and me.get(f"/chat/project/bin?space={space}").get_json() == {"deleted": []})
    page = me.get(f"/chat/{space}" if space else "/chat").get_data(as_text=True)
    check("  nor the menu", 'id="proj-more"' not in page and "/static/project-menu.js?v=" not in page)
for space in A.LASTING_SPACES:
    page = me.get(f"/chat/{space}").get_data(as_text=True)
    check(f"{space} has the menu", 'id="proj-more"' in page and "/static/project-menu.js" in page and "PROJECT_T" in page)
print("only a project's own folder is ever removed")
for bad in ("projects", "projects/", "projects/.trash", "projects/a/../b", "projects/a/b", "documents", "", "projects/.trash/../x"):
    try:
        A._design_remove(ME, bad)
        check(f"  {bad!r}", False)
    except OSError:
        check(f"  {bad!r} is refused", True)
check("whose they are is a login", ("project_bin.db", "project_bin", "username") in A.LOGIN_KEYED_TABLES)

os.chdir("/")
shutil.rmtree(top, ignore_errors=True)
print(f"\n{len(failures)} failed: {failures}" if failures else "\nall passed")
sys.exit(1 if failures else 0)

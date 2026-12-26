"""A phone that sends something twice gets it done once, and what the house has
taken survives a restart.

Run: python local/test_outbox.py   (needs Flask; skips loudly without it)

The page's half -- writing down before sending, waiting, asking when late -- is
test_outbox.js. This is the half that makes sending again safe:

- **One id, one time.** The same id again, also while the first is being done,
  on every route a person's tap reaches.
- **A refusal is not remembered.** "Reintentar" asks the question again.
- **Not in somebody else's name.** A page left open by the person before.
- **A restart loses nothing.** What waited its turn takes it again; what was
  being answered is never run again by itself, says so, and can be retried.
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-outbox-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
TOMI, MORA = "999000111", "999000222"
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  HOMECORE_MEMBERS="user1,user2", HOMECORE_ADMIN_MEMBERS="user1,user2",
                  HOMECORE_MEMBER_FOLDERS="user1:tomi,user2:mora", FAMILY_FILE=os.path.join(dst, "family.json"),
                  HOME_STACK_DEFAULT_LOCALE="es", HOME_STACK_LOCALES="es,en")
# It is midday in this house whenever this runs: a message is made two hours old
# below, and shortly after midnight that is yesterday's, not in today's history.
os.environ["TASKS_TZ"] = "Etc/GMT%+d" % (time.gmtime().tm_hour - 12)
with open("family.json", "w", encoding="utf-8") as f:
    json.dump({"people": [{"person": "tomi", "member": "user1", "display_name": "Tomi"},
                          {"person": "mora", "member": "user2", "display_name": "Mora"}],
               "groups": [{"id": "family", "name": "Family", "preset": True, "members": ["user1", "user2"]}]}, f)
with open("users.json", "w", encoding="utf-8") as f:
    json.dump([{"username": TOMI, "member": "user1", "nanobot_id": 1, "name": "Tomi"},
               {"username": MORA, "member": "user2", "nanobot_id": 2, "name": "Mora"}], f)

sys.path.insert(0, dst)
import app as A  # noqa: E402

for init in ("init_bgtask_db", "init_persona_db", "init_tasks_db", "init_grocery_db", "init_family_db",
             "init_family_chat_db"):
    getattr(A, init)()
A.send_ntfy = lambda *a, **k: None

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


def wait_until(pred, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


asked = []                      # what the assistant was asked, in order
gate = threading.Event()        # it answers while this is set
gate.set()
status = {"code": 200}


class Answer:
    def __init__(self):
        self.status_code, self.ok = status["code"], status["code"] < 400
        self.headers, self.text = {}, ""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close(self):
        pass

    def json(self):
        return {}

    def iter_lines(self):
        gate.wait()
        yield b"data: " + json.dumps({"choices": [{"delta": {"content": "listo"}}]}).encode()
        yield b"data: [DONE]"


def post(url, **kw):
    if "/chat/completions" in url and status["code"] < 400:
        content = kw["json"]["messages"][-1]["content"]
        asked.append(content if isinstance(content, str) else content[0]["text"])
    return Answer()


A.requests.post = post
A.TURN_RETRY_BACKOFF = (0, 0)
A.app.config["TESTING"] = True


inside, leave, runs = threading.Event(), threading.Event(), []


@A.app.route("/t/slow", methods=["POST"])
@A.api_login_required
def slow():
    runs.append(1)
    inside.set()
    leave.wait()
    return A.jsonify(ok=True)


answers = [409, 500, 200]


@A.app.route("/t/refuse", methods=["POST"])
@A.api_login_required
def refuse():
    code = answers.pop(0)
    if code == 500:
        raise RuntimeError("broken")
    return A.jsonify(ok=code < 400, error="no"), code


def person(login):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf_token"] = login, "tok"
    return c


tomi, mora = person(TOMI), person(MORA)
ids = iter(range(10 ** 6))


def cid():
    return f"w-test-{next(ids):08d}"


def do(c, path, body, i, who=None):
    h = {"X-CSRF-Token": "tok", "X-Client-Id": i}
    if who:
        h["X-Client-User"] = who
    return c.post(path, json=body, headers=h)


def times(text):
    return sum(text in a for a in asked)


def history(space=None, role=None):
    return [m for m in A.load_user_history(TOMI, A._tasks_today().isoformat(), space)
            if role in (None, m["role"])]


CONV = int(time.time() * 1000)


def msg(text, **extra):
    return {"content": text, "said": text, "conv": CONV, "space": "", "images": [], "documents": [], **extra}


print("one id, one time")
i = cid()
first = do(tomi, "/chat/queue", msg("prende la lámpara"), i)
again = [do(tomi, "/chat/queue", msg("prende la lámpara"), i) for _ in range(3)]
wait_until(lambda: not A._queue_running(TOMI, A._conv_chat_id(TOMI, A._tasks_today().isoformat(), CONV, "")))
check("the message reached Alfred once", times("prende la lámpara") == 1, asked)
check("and is in the conversation once", len([m for m in history(role="user") if "lámpara" in m["text"]]) == 1, history())
check("each repeat was told yes", {r.status_code for r in again} == {200} and first.status_code == 200)
check("signed by the house, which is how the page tells it from the proxy", again[0].headers.get("X-House") == "1")

i = cid()
r = do(tomi, "/chat/send", msg("apaga todo", ts=CONV + 5), i)
r.get_data()
r = do(tomi, "/chat/queue", msg("apaga todo"), i)
time.sleep(.2)
check("sent live, repeated through the queue: once", times("apaga todo") == 1 and r.status_code == 200, asked)
check("the live one is filed by the request that asks it",
      [m["ts"] for m in history(role="user") if m["text"] == "apaga todo"] == [CONV + 5], history())

i = cid()
for _ in range(2):
    r = do(tomi, "/grocery/api/add", {"name": "Leche"}, i)
items = tomi.get("/grocery/api/list").get_json()["items"]
check("an item is added once", len([x for x in items if x["name"] == "Leche"]) == 1, items)
item = items[0]["id"]
do(mora, "/grocery/api/toggle", {"id": item, "bought": True}, cid())
do(tomi, "/grocery/api/toggle", {"id": item, "bought": True}, cid())
check("ticked in two places, it is ticked",
      tomi.get("/grocery/api/list").get_json()["items"][0]["status"] == "bought")

i = cid()
for _ in range(2):
    do(tomi, "/family-chat/api/send", {"thread": "g:family", "text": "llego tarde", "client_id": i}, i)
got = tomi.get("/family-chat/api/messages?thread=g:family").get_json()["messages"]
check("a family message is there once", [m["text"] for m in got] == ["llego tarde"], got)

i = cid()
t = threading.Thread(target=lambda: do(person(TOMI), "/t/slow", {}, i))
t.start()
inside.wait()
r = do(tomi, "/t/slow", {}, i)
leave.set()
t.join()
check("again while the first is being done: told to wait, not done twice", r.status_code == 425 and len(runs) == 1, r.status_code)
check("and the house can say it has it", tomi.get(f"/sent?ids={i},nope").get_json()["ids"] == [i])
check("which is nobody else's business", mora.get(f"/sent?ids={i}").get_json()["ids"] == [])

print("a refusal is not remembered")
A.app.config["PROPAGATE_EXCEPTIONS"] = False
A.app.testing = False
i = cid()
check("asked again, it is asked again", [do(tomi, "/t/refuse", {}, i).status_code for _ in range(4)] == [409, 500, 200, 200])
A.app.testing = True

print("not in somebody else's name")
n = len(asked)
r = do(mora, "/chat/queue", msg("lo escribió Tomi"), cid(), who=TOMI)
check("refused, and said to be somebody else's", r.status_code == 409 and r.get_json()["other_person"], r.data)
check("and nobody was asked anything", len(asked) == n)
i = cid()
do(tomi, "/grocery/api/add", {"name": "Pan"}, i)
do(mora, "/grocery/api/add", {"name": "Queso"}, i)
check("the same id from two people is two things",
      {"Pan", "Queso"} <= {x["name"] for x in tomi.get("/grocery/api/list").get_json()["items"]})

print("late, and quoted")
do(tomi, "/chat/queue", msg("salgo ahora", waited=20 * 60 * 1000, reply_to={"who": "Alfred", "text": "¿A qué hora sales?"}), cid())
wait_until(lambda: times("salgo ahora"))
check("Alfred is told when it was written", "20 minutes ago" in asked[-1], asked[-1][-600:])
check("and what it answers", "¿A qué hora sales?" in asked[-1])
do(tomi, "/chat/queue", msg("y vuelvo a las ocho", waited=3000), cid())
wait_until(lambda: times("vuelvo a las ocho"))
check("a few seconds are not late", "delivered only now" not in asked[-1])

print("a restart loses nothing")
gate.clear()
do(tomi, "/chat/queue", msg("esto se está respondiendo"), cid())
wait_until(lambda: times("esto se está respondiendo"))
do(tomi, "/chat/queue", msg("esto espera", reply_to={"who": "Alfred", "text": "listo"}), cid())
do(tomi, "/chat/queue", msg("esto espera hace mucho"), cid())
conn = A._sent_conn()
rows = {json.loads(r[2])["said"]: (r[0], r[1], json.loads(r[2])) for r in conn.execute("SELECT id, state, item FROM taken")}
check("all three are written down", {k: v[1] for k, v in rows.items()} ==
      {"esto se está respondiendo": "running", "esto espera": "queued", "esto espera hace mucho": "queued"}, rows)
old = rows["esto espera hace mucho"][2]
old["ts"] -= 2 * 3600 * 1000
conn.execute("UPDATE taken SET item=? WHERE id=?", (json.dumps(old), old["id"]))
conn.close()
chat_id = A._conv_chat_id(TOMI, A._tasks_today().isoformat(), CONV, "")
# The portal starts again: its memory is gone, the files are not.
A._queues.clear()
A._turns.clear()
gate = threading.Event()
gate.set()
n = len(asked)
A.restore_taken()
check("what waited is in line again", [x["content"] for x in A._queue_list(chat_id)] == ["esto espera"], A._queue_list(chat_id))
check("what was being answered is not run again", len(asked) == n)
cut = [m for m in history(role="bot") if m.get("retry")]
check("both of the others say so", [m["text"] for m in cut] ==
      [A.t_for(TOMI, "chat.waited_too_long"), A.t_for(TOMI, "chat.cut_by_restart")]
      or [m["text"] for m in cut] == [A.t_for(TOMI, "chat.cut_by_restart"), A.t_for(TOMI, "chat.waited_too_long")], cut)
check("and the late one's question is there too",
      any(m["text"] == "esto espera hace mucho" for m in history(role="user")))
A._queue_advance(TOMI, chat_id)
check("the one in line is answered", wait_until(lambda: times("esto espera") >= 1))
check("with what it was answering", "listo" in asked[-1])
wait_until(lambda: not A._queue_running(TOMI, chat_id))

shown = [m for m in tomi.get("/chat/history").get_json() if m.get("retry")]
check("the page is given a way to try again", len(shown) == 2, shown)
target = rows["esto se está respondiendo"][0]
check("which is not somebody else's to press", do(mora, "/chat/retry", {"id": target}, cid()).status_code == 404)
n = times("esto se está respondiendo")
i = cid()
r = [do(tomi, "/chat/retry", {"id": target}, i).status_code for _ in range(2)]
check("pressed twice, asked once more", r == [200, 200] and wait_until(lambda: times("esto se está respondiendo") == n + 1), (r, asked))
wait_until(lambda: not A._queue_running(TOMI, chat_id))
check("the question is not filed a second time",
      len([m for m in history(role="user") if m["text"] == "esto se está respondiendo"]) == 1)
check("and the button is gone", target not in {m.get("retry") for m in tomi.get("/chat/history").get_json()})

print("no answer is said, not left at the question")
status["code"] = 503
do(tomi, "/chat/queue", msg("nadie contesta"), cid())
check("the conversation says so, with a way to try again",
      wait_until(lambda: any(m.get("retry") and A.t_for(TOMI, "chat.turn_unanswered") in m["text"] for m in history(role="bot"))),
      history()[-2:])
status["code"] = 200

print("a private chat")
P = CONV + 1000
status["code"] = 503
do(tomi, "/chat/queue", msg("algo privado", space="private", conv=P), cid())
wait_until(lambda: any(m.get("retry") for m in history("private")))
status["code"] = 200
raw = lambda: b"".join(open(os.path.join("backup_data", f), "rb").read()  # noqa: E731
                       for f in os.listdir("backup_data") if f.startswith("sent.db"))
conn = A._sent_conn()
check("what it said is not in the list of what was sent",
      not conn.execute("SELECT 1 FROM sent WHERE body LIKE '%privado%'").fetchone())
conn.close()
check("(it is kept to try again)", b"algo privado" in raw())
A._forget_in_session = lambda *a: None
q = [m for m in history("private") if m["role"] == "user"][0]
r = tomi.post("/chat/delete", json={"space": "private", "ts": q["ts"]}, headers={"X-CSRF-Token": "tok"})
check("deleting the message deletes that too", r.status_code == 200 and b"algo privado" not in raw(), r.data)

print("housekeeping")
conn = A._sent_conn()
conn.execute("UPDATE sent SET at = at - ?", (A.SENT_KEEP_S + 60,))
conn.close()
do(tomi, "/grocery/api/add", {"name": "Sal"}, cid())
conn = A._sent_conn()
check("the list of what was sent has an end", conn.execute("SELECT COUNT(*) FROM sent").fetchone()[0] == 1)
conn.close()
for table in ("sent", "taken"):
    check(f"{table} moves with a login id that changes", ("sent.db", table, "username") in A.LOGIN_KEYED_TABLES)

print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.stdout.flush()
os._exit(1 if failures else 0)

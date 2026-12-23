"""A picture that takes minutes goes to the conversation that asked for it.

Run: python local/test_studio_pictures.py   (needs Flask; skips loudly without it)

People are the invented household: Tomi and Juana.
"""
import os
import shutil
import sys
import tempfile
import time

SRC = os.path.dirname(os.path.abspath(__file__))
try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-pictures-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  STUDIO_URL="http://studio.test", STUDIO_SECRET="s" * 32)
TOMI, JUANA = "999000111", "999000333"
with open("users.json", "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 1}, {"username": "%s", "nanobot_id": 3}]' % (TOMI, JUANA))
sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_bgtask_db()
A.init_delegations_db()
failures, sent, pushed, plain = [], [], [], []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:400]}")
    if not cond:
        failures.append(label)


answer = {"code": 202, "body": {"queued": True, "id": "job1", "quality": "high"}}


class Reply:
    headers = {"Content-Type": "application/json"}

    def __init__(self):
        self.status_code, self.content = answer["code"], A.json.dumps(answer["body"]).encode()

    def json(self):
        return dict(answer["body"])


real = A.requests
A.requests = type("R", (), {"post": staticmethod(lambda url, **k: sent.append((url, k["json"])) or Reply()),
                            "RequestException": real.RequestException})
A.STUDIO_URL, A.STUDIO_SECRET = "http://studio.test", "s" * 32
A._studio_reachable = lambda: True
A.send_ntfy = lambda *a, **k: pushed.append((a, k)) or True
A._ntfy_topic = lambda u: "tomi"
A._notify_user = lambda *a, **k: plain.append((a, k))
A._wa_studio_deliver = lambda *a: False
DAY, CONV = A._tasks_today().isoformat(), int(time.time() * 1000)


def ask(origin, job="job1"):
    answer["body"] = {**answer["body"], "id": job}
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf_token"] = TOMI, "x"
    return c.post("/studio/v1/images/generations", json={"prompt": "a fox", "origin": origin},
                  headers={"X-CSRF-Token": "x"})


def told(job, secret="s" * 32, login=TOMI, **k):
    return A.app.test_client().post("/studio/api/notify", headers={"X-Studio-Secret": secret}, json={
        "login": login, "job": job, "project": "p1", "title": "a [fox](x)", "text": "it broke", "ok": True,
        "files": ["takes/i1/job1-0.jpg"], **k})


def said(space=None):
    return [m for m in A.load_user_history(TOMI, DAY, space) if m.get("ev") == "ev-studio"]


try:
    r = ask(f"websocket:homeweb:{TOMI}:{DAY}:{CONV}")
    check("the answer says it will come to the chat", r.status_code == 202 and r.get_json()["comes_to_chat"] is True,
          r.get_json())
    check("  and the Studio is not told which conversation", "origin" not in sent[-1][1], sent[-1])
    check("only the Studio may say it is done", told("job1", secret="no").status_code == 401 and not said())
    told("job1", login=JUANA)
    check("  about the person who asked", not said() and len(plain) == 1, (said(), plain))
    told("job1")
    m = said()
    check("done, it is in that conversation, to be seen", len(m) == 1 and m[0]["conv"] == CONV
          and "](/studio/api/projects/p1/file/takes/i1/job1-0.jpg)" in m[0]["text"] and "![a  fox  x](" in m[0]["text"], m)
    check("  with a push that opens it, instead of the Studio's", str(CONV) in str(pushed[-1][1]["click"])
          and len(plain) == 1, (pushed, plain))
    told("job1")
    check("  once", len(said()) == 1 and len(plain) == 2)

    ask(f"websocket:homeweb:{TOMI}:{DAY}:{CONV}", "job2")
    told("job2", ok=False, files=[])
    check("one that failed says why", len(said()) == 2 and "it broke" in said()[1]["text"] and "![" not in said()[1]["text"],
          said())
    ask(f"websocket:homeweb:{TOMI}:{DAY}:{CONV}", "job3")
    told("job3", files=["../../999000333/x.png"])
    check("a path out of the project is not linked", "x.png" not in said()[2]["text"], said()[2])

    scope = A.CHAT_SPACES["teacher"]["scope"]
    ask(f"websocket:homeweb:{TOMI}:{DAY}:{scope}:{CONV + 1}", "job4")
    told("job4")
    check("asked for in the Teacher, it comes to the Teacher", [x["conv"] for x in said("teacher")] == [CONV + 1])
    check("somebody else's conversation, or none, is not believed",
          ask(f"websocket:homeweb:{JUANA}:{DAY}:{CONV}", "job5").get_json()["comes_to_chat"] is False
          and "comes_to_chat" not in ask("", "job6").get_json())
    conn = A._bgtask_conn()
    conn.execute("INSERT INTO delegations (id, username, target, caller, day, conv, brief, status, created) "
                 "VALUES ('dlg-1', ?, 'designer', 'teacher', ?, ?, 'x', 'running', 0)", (TOMI, DAY, CONV + 2))
    conn.commit()
    conn.close()
    ask(f"websocket:homeweb:{TOMI}:{DAY}:dlg-dsg", "job7")
    told("job7")
    check("drawn on commission, it goes to whoever commissioned it",
          [x["conv"] for x in said("teacher")] == [CONV + 1, CONV + 2], said("teacher"))
    answer.update(code=200, body={"data": [{"b64_json": "eA=="}]})
    check("a quick one is handed over as it is", ask(f"websocket:homeweb:{TOMI}:{DAY}:{CONV}").get_json().get("data"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("all checks passed")

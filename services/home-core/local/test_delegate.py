"""One Alfred asking another: the professions, and the person's everyday Alfred.

Run: python local/test_delegate.py   (needs Flask; skips loudly without it)

The Programmer has a shell and the code broker but none of the household's
skills, and answered "I can't reach normal Alfred from this session" instead of
copying a file off the share (2026-12-06). `to: "alfred"` is that reach: a turn
on the person's own assistant, as their everyday Alfred, with a prompt that asks
for the result rather than for a designed piece.
"""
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

tmp = tempfile.mkdtemp(prefix="homecore-delegate-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)

LOGIN = "999000111"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % LOGIN)

sys.path.insert(0, dst)
import app as A  # noqa: E402

turns = []
gate = threading.Event()        # closed while a commission has to be caught working
gate.set()
ends = {"with": ("Here it is: <svg/>", "")}


def work(user, chat_id, text, profile, on_step):
    turns.append({"chat_id": chat_id, "text": text, "profile": profile})
    on_step({"type": "tool", "name": "exec", "detail": "python3 render.py"})
    gate.wait(20)
    return ends["with"]


A._delegate_turn = work
A.init_bgtask_db()
A.init_delegations_db()
pushed = []
A.send_ntfy = lambda *a, **k: pushed.append((a, k)) or True
A._ntfy_topic = lambda u: "tomi"
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:400]}")
    if not cond:
        failures.append(label)


def client():
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"] = LOGIN
        s["csrf_token"] = "x"
    return c


def status():
    return client().get("/chat/api/delegate").get_json()["commissions"]


def until(cond):
    end = time.time() + 15
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


def said(space, conv):
    return [m for m in A.load_user_history(LOGIN, DAY, space) if m.get("conv") == conv and m.get("ev") == "ev-dlg"]


def ask(body):
    return client().post("/chat/api/delegate", json=body, headers={"X-CSRF-Token": "x"})


try:
    r = ask({"to": "alfred", "from": "programmer", "brief": "the contents of pinout.svg in familia/"})
    body = r.get_json()
    check("the everyday Alfred can be asked", r.status_code == 200 and body.get("answer") == "Here it is: <svg/>", body)
    t = turns[-1]
    check("  as the everyday Alfred: no profession's model or standing block",
          t["profile"] is None and A.STANDING_OPEN not in t["text"], t)
    check("  asked for the result, not for a designed piece",
          "answer with the result itself" in t["text"] and "`document` skill" not in t["text"]
          and t["text"].endswith("the contents of pinout.svg in familia/"), t["text"])
    check("  in a session of its own", t["chat_id"].endswith(":dlg-alfred"), t["chat_id"])

    r = ask({"to": "designer", "from": "programmer", "brief": "a pinout diagram"})
    t = turns[-1]
    check("the Designer is still commissioned as before",
          r.status_code == 200 and t["profile"] == "designer" and "`document` skill" in t["text"], t)

    r = ask({"to": "plumber", "brief": "x"})
    check("an unknown one is refused and the answer names alfred among the choices",
          r.status_code == 400 and "alfred" in r.get_json()["error"], r.get_json())

    print("\none that takes longer than the caller can wait")
    DAY, CONV = A._tasks_today().isoformat(), int(time.time() * 1000)
    live = A._turn_new(LOGIN, "x", DAY, CONV, "programmer", project="alfred-house")
    A.DELEGATE_WAIT_S = 0.3
    gate.clear()
    r = ask({"to": "designer", "from": "programmer", "brief": "the menu screen, 800x480"}).get_json()
    check("it says pending, with an id", r.get("pending") is True and r.get("id", "").startswith("dlg-"), r)
    until(lambda: status()[0].get("steps"))        # its first step, on a busy machine
    st = status()[0]
    check("asked how it is going: running, for how long, and its last step",
          st["status"] == "running" and st["running_s"] >= 0 and st["steps"] == 1
          and "render.py" in st["last_step"] and st["last_step_s_ago"] >= 0, st)
    check("it is on the background panel, under its conversation",
          [(t["status"], t["conv"], t["space"]) for t in A._bgtask_list(LOGIN) if t["id"] == r["id"]]
          == [("running", str(CONV), "programmer")])
    again = ask({"to": "designer", "from": "programmer", "brief": "the menu  screen, 800x480"}).get_json()
    check("sent again meanwhile, it is the same one", again.get("duplicate") and again["id"] == r["id"], again)
    second = ask({"to": "designer", "from": "programmer", "brief": "the recipe screen"}).get_json()
    check("another waits its turn instead of being refused", second.get("status") == "queued", second)
    chained = ask({"to": "teacher", "from": "designer", "brief": "x",
                   "origin": f"websocket:homeweb:{LOGIN}:{DAY}:dlg-dsg"})
    check("  and is on the panel already, where it can be stopped",
          any(t["id"] == second["id"] for t in A._bgtask_list(LOGIN)))
    check("whoever is doing one cannot pass it on", chained.status_code == 409, chained.get_json())
    check("  nor when its tool sends no session",
          ask({"to": "teacher", "from": "designer", "brief": "x"}).status_code == 409)
    live["done"] = True            # the Programmer finished its turn long before
    gate.set()
    check("both arrive in the conversation that asked, under its project",
          until(lambda: len(said("programmer", CONV)) == 2)
          and all(m["project"] == "alfred-house" and "<svg/>" in m["text"] for m in said("programmer", CONV)),
          A.load_user_history(LOGIN, DAY, "programmer"))
    check("  and the phone's notice opens it", str(CONV) in str(pushed[-1][1].get("click")), pushed[-1])
    check("  and the status has the answers", [c["status"] for c in status()[:2]] == ["done", "done"]
          and "<svg/>" in status()[0]["answer"])

    print("\none that fails")
    TCONV = CONV + 5000
    ends["with"] = ("", "it was still working after 20 minutes")
    gate.clear()
    ask({"to": "designer", "from": "teacher", "brief": "a plot of y = x^2",
         "origin": f"websocket:homeweb:{LOGIN}:{DAY}:{A.CHAT_SPACES['teacher']['scope']}:{TCONV}"})
    gate.set()
    check("is said, with why and what it was", until(lambda: said("teacher", TCONV))
          and "20 minutes" in said("teacher", TCONV)[0]["text"] and "y = x^2" in said("teacher", TCONV)[0]["text"],
          A.load_user_history(LOGIN, DAY, "teacher"))
    A._opencode_on = lambda space, username=None: space == "programmer"
    told = A._compose_turn_content(LOGIN, "¿y el gráfico?", [], [], "teacher", conv=TCONV)
    check("the Teacher learns it on the next message", "could not do it: it was still working" in told, told[-600:])
    check("  once", "could not do it" not in A._compose_turn_content(LOGIN, "ok", [], [], "teacher", conv=TCONV))
    check("  and another conversation is not told",
          "Delivered in this conversation" not in A._compose_turn_content(LOGIN, "ok", [], [], "teacher", conv=TCONV + 1))
    now = int(time.time() * 1000)
    A.append_user_history(LOGIN, {"role": "user", "text": "¿llegó?", "ts": now + 60000, "conv": CONV}, DAY, "programmer")
    hand = A._opencode_handover(LOGIN, CONV, 1, "go")
    check("the Programmer reads what came back, not that somebody took its place",
          "asked another Alfred for" in hand and "<svg/>" in hand and "You take this conversation over" not in hand, hand)

    print("\na restart in the middle")
    ends["with"] = ("Here it is: <svg/>", "")
    conn = A._bgtask_conn()
    for did, tries in (("dlg-cut", 1), ("dlg-twice", 2)):
        conn.execute("INSERT INTO delegations (id, username, target, caller, day, conv, brief, status, attempts, "
                     "created, started) VALUES (?,?,'designer','teacher',?,?,?,'running',?,?,?)",
                     (did, LOGIN, DAY, TCONV + 9, did, tries, int(time.time()), int(time.time())))
    conn.commit()
    conn.close()
    A._delegate_recover()
    check("the one it cut is done again and delivered, the one cut twice is said to have failed",
          until(lambda: len(said("teacher", TCONV + 9)) == 2)
          and {c["id"]: c["status"] for c in status() if c["id"] in ("dlg-cut", "dlg-twice")}
          == {"dlg-cut": "done", "dlg-twice": "error"}, status())
    check("  told that it had started", "cut off before answering" in turns[-1]["text"])

    print("\nstopped from the panel")
    stops = []
    A.requests = type("R", (), {"post": staticmethod(lambda url, **k: stops.append((url, k["json"]))),
                                "RequestException": A.requests.RequestException})
    gate.clear()
    r = ask({"to": "designer", "from": "teacher", "brief": "not this"}).get_json()
    out = client().post(f"/chat/background-tasks/{r['id']}/cancel", headers={"X-CSRF-Token": "x"}).get_json()
    gate.set()
    until(lambda: not A._delegate_running)
    check("it stops, stays stopped and delivers nothing",
          out.get("cancelled") is True and stops and stops[0][1]["chat_id"].endswith(":dlg-dsg")
          and status()[0]["status"] == "cancelled", (out, stops, status()[0]))
    check("the table is keyed by login", ("bgtasks.db", "delegations", "username") in A.LOGIN_KEYED_TABLES)
finally:
    gate.set()
    shutil.rmtree(tmp, ignore_errors=True)

print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("all checks passed")

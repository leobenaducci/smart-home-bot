"""A chore whose time is up waits for its person's answer, and is asked about.

Run: python local/test_tasks_waiting.py   (needs Flask; skips loudly without it)

Until 2026-12-24 an overdue chore closed itself and took points. The household
asked for the opposite: a strong reminder, and wait for confirmation. Pinned:

- nothing closes and nothing is charged by itself;
- the question comes when the time is up, repeats, stops on an answer, and
  keeps its caps and its hours (never at night, a child's own limit too);
- a recurring chore is one waiting entry that counts how often it was due,
  and buttons on an older notification still answer it;
- a parent closes it with or without the charge; a child can do neither, and
  "I did it" still goes to review;
- the parents get one message a day, not one per chore;
- an existing database gains the columns without touching what is in it.

Invented household (CLAUDE.md): parent Paula, children Tomi (999000111) and Mora.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-waiting-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_i18n):
    shutil.copytree(_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  HOMECORE_MEMBERS="user1,user2,user3", HOMECORE_ADMIN_MEMBERS="user1",
                  HOMECORE_MEMBER_FOLDERS="user1:paula,user2:tomi,user3:mora",
                  HOME_STACK_DEFAULT_LOCALE="es", TASKS_TZ="America/Santiago")
os.environ.pop("TASKS_KIDS_REMIND_UNTIL", None)
PARENT, TOMI, MORA = "999000222", "999000111", "999000333"
with open("users.json", "w", encoding="utf-8") as f:
    json.dump([{"username": u, "member": m, "nanobot_id": i} for i, (u, m) in
               enumerate([(PARENT, "user1"), (TOMI, "user2"), (MORA, "user3")], 1)], f)
sys.path.insert(0, dst)

# The live database as it is before this change: no new columns, rows in it.
_c = sqlite3.connect(os.path.join("backup_data", "tasks.db"))
_c.executescript("""
    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, template_id INTEGER, title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '', icon TEXT NOT NULL DEFAULT '',
        points INTEGER NOT NULL DEFAULT 0, time_start TEXT, time_end TEXT, remind_every INTEGER,
        remind_before INTEGER, snoozed_until INTEGER, assignee TEXT NOT NULL, due_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','review','approved','excused')),
        completed_at INTEGER, reviewed_at INTEGER, reviewed_by TEXT,
        review_note TEXT NOT NULL DEFAULT '', excuse_note TEXT NOT NULL DEFAULT '',
        excused_at INTEGER, last_reminder_at INTEGER, created_by TEXT NOT NULL,
        created_at INTEGER NOT NULL, UNIQUE(template_id, due_date, assignee));
    INSERT INTO tasks (title, points, assignee, due_date, status, reviewed_by, reviewed_at, created_by, created_at)
        VALUES ('Vieja', 10, '999000111', '2026-11-01', 'excused', 'sistema', 5, 'x', 0);
""")
_c.commit()
_c.close()

import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + repr(detail)}")
    if not cond:
        failures.append(label)


print("an existing database")
A.init_tasks_db()
A.init_tasks_db()


def sql(q, *args):
    conn = A._tasks_conn()
    try:
        return conn.execute(q, args).fetchall()
    finally:
        conn.close()


check("gains the columns, twice over, and keeps its rows",
      sql("SELECT title, status, reviewed_by, waiting_since, times_due FROM tasks")
      == [("Vieja", "excused", "sistema", None, 1)], sql("SELECT * FROM tasks"))

pushes = []
A._notify_user = lambda user, msg, **kw: pushes.append({"user": user, "msg": msg, **kw}) or True
A._alfred_notify = lambda user, prompt, **kw: None
A._user_watching = lambda u: False
A._materialize_tasks = lambda day: None         # days are made by hand here
A.app.config["TESTING"] = True

DAY = datetime(2026, 11, 16, tzinfo=A.TASKS_TZ)


def at(hhmm, day=0):
    h, m = map(int, hhmm.split(":"))
    d = DAY.date() + timedelta(days=day)
    return datetime(d.year, d.month, d.day, h, m, tzinfo=A.TASKS_TZ)


def tick(now):
    """One turn of the daily worker, and what it asked."""
    A.time.time = now.timestamp
    pushes.clear()
    conn = A._tasks_conn()
    try:
        A._tasks_auto_resolve(conn, now, now.date())
        A._tasks_ask_waiting(conn, now, now.date())
    finally:
        conn.close()
    return [p for p in pushes if "confirm" in (p.get("tags") or "")]


def asked(day, start="00:00", end="23:55"):
    """Every question of a day, five minutes at a time, as (HH:MM, person)."""
    now, stop, out = at(start, day), at(end, day), []
    while now <= stop:
        out += [(now.strftime("%H:%M"), p["user"]) for p in tick(now)]
        now += timedelta(minutes=5)
    return out


def clean():
    for table in ("tasks", "task_asks", "task_folds", "points_ledger"):
        sql(f"DELETE FROM {table}")


def add(title="Platos", who=TOMI, day=0, start="19:00", end="20:00", tpl=None, points=10):
    sql("INSERT INTO tasks (template_id, title, points, time_start, time_end, assignee, due_date, "
        "created_by, created_at) VALUES (?,?,?,?,?,?,?,?,0)",
        tpl, title, points, start, end, who, at("00:00", day).date().isoformat(), PARENT)
    return sql("SELECT MAX(id) FROM tasks")[0][0]


def row(tid):
    r = sql("SELECT status, waiting_since IS NOT NULL, times_due, excuse_note FROM tasks WHERE id = ?", tid)
    return r[0] if r else None


def balance(user):
    return sql("SELECT COALESCE(SUM(delta), 0) FROM points_ledger WHERE user = ?", user)[0][0]


client = A.app.test_client()


def call(path, user, body=None):
    with client.session_transaction() as s:
        s["user"], s["csrf_token"] = user, "tok"
    r = client.open("/tasks/api/" + path, method="GET" if body is None else "POST", json=body,
                    headers={"X-CSRF-Token": "tok"})
    return r.status_code, r.get_json(silent=True) or {}


print("\nthe moment its time is up")
sql("DELETE FROM tasks")
sql("INSERT INTO points_ledger (user, delta, reason, ref_type, created_at) VALUES (?, 100, 'x', 'ajuste', 0)", TOMI)
t = add()
check("nothing before", tick(at("20:00")) == [] and row(t) == ("pending", 0, 1, ""), row(t))
p = tick(at("20:05"))
check("it waits, and is not closed", row(t) == ("pending", 1, 1, ""), row(t))
check("its person is asked, once", [x["user"] for x in p] == [TOMI], p)
check("in plain Spanish", p and p[0]["title"] == "¿Hiciste esta tarea?"
      and p[0]["msg"] == "Platos: se acabó el tiempo y falta que confirmes.", p)
check("opening the chore", p and p[0]["click"] == A.tasks_link(t), p)
check("tagged as a reminder, so it rings where reminders were chosen", "alarm_clock" in p[0]["tags"].split(","))
check("  and with no urgent priority, which would ring where nobody chose", not p[0].get("priority"))
acts = [(a["label"], json.loads(a["body"])["do"]) for a in p[0]["actions"]]
check("with buttons that answer it", acts[:2] == [("Ya la hice", "complete"), ("Todavía no", "postpone")]
      and acts[2][1] == "excuse" and p[0]["actions"][2].get("reply"), acts)
check("on an address the app may call", {a["url"].split("/", 3)[3] for a in p[0]["actions"]} == {"tasks/api/notify-action"})
check("the ordinary reminder does not come as well", not any("Recordatorio" in x["msg"] for x in pushes), pushes)

print("\nunanswered, for a week")
check("the first evening, no more after the first: the next would be at night", asked(0, "20:10") == [], asked)
for d, want in ((1, ["08:00", "12:00", "16:00"]), (2, ["08:00", "12:00", "16:00"]), (3, ["08:00"]), (7, ["08:00"])):
    got = [h for h, _ in asked(d)]
    check(f"day {d}: {', '.join(want)}", got == want, got)
check("it still waits, and cost nothing", row(t) == ("pending", 1, 1, "") and balance(TOMI) == 100,
      (row(t), balance(TOMI)))

print("\nits hours")
clean()
add(end="23:00", start="19:00", who=PARENT)
check("a time that is up at night is asked in the morning, a parent too",
      asked(0, "22:00") == [] and asked(1, "00:00", "09:00") == [("08:00", PARENT)])
clean()
add(start=None, end=None)
check("a chore with no hour has the whole day", asked(0) == [] and asked(1, "00:00", "08:00") == [("08:00", TOMI)])
clean()
A.TASKS_KIDS_REMIND_UNTIL = "20:30"
add(end="20:30"); add(end="20:30", who=PARENT)
check("a child's own limit holds before that", asked(0, "20:00", "21:00") == [("20:35", PARENT)])
A.TASKS_KIDS_REMIND_UNTIL = "22:00"

print("\nseveral at once")
clean()
for i in range(4):
    add(f"T{i}", end="10:00", start="09:00")
got = [h for h, _ in asked(0)]
gaps = [int(b[:2]) * 60 + int(b[3:]) - int(a[:2]) * 60 - int(a[3:]) for a, b in zip(got, got[1:])]
check("one every half hour at most", got[0] == "10:05" and min(gaps) >= A.TASKS_ASK_GAP_MIN, got)
check("and no more than the day's cap", len(got) == A.TASKS_ASK_PERSON_PER_DAY, got)

print("\nan answer stops it")
clean()
t = add(end="10:00", start="09:00")
tick(at("10:05"))
code, r = call("notify-action", TOMI, {"task_id": t, "do": "postpone"})
check("\"Todavía no\" is taken, and it keeps waiting", code == 200 and row(t)[:2] == ("pending", 1), (code, r))
check("the next question is put off by the interval", asked(0, "10:10") == [("14:05", TOMI), ("18:05", TOMI)])
code, r = call("notify-action", TOMI, {"task_id": t, "do": "complete"})
check("\"Ya la hice\" goes to review, like any chore done", code == 200 and row(t)[0] == "review", row(t))
check("  a parent is told, and no points yet", balance(TOMI) == 0 and pushes[-1]["user"] == PARENT, pushes)
check("and it is asked no more", asked(0, "18:10") == [] and asked(1) == [])
t2 = add(end="10:00", start="09:00", day=2)
tick(at("10:05", 2))
code, r = call("notify-action", TOMI, {"task_id": t2, "do": "excuse", "note": "estaba enfermo"})
check("\"No pude\" keeps the reason for a parent", row(t2)[0] == "excused" and row(t2)[3] == "estaba enfermo")
check("and is asked no more either", asked(3) == [])
check("a reason no parent reviews is charged after its days (TASKS_PENALTY_UNREVIEWED_DAYS)",
      (tick(at("12:00", 60)), balance(TOMI))[1] == 5, balance(TOMI))      # +10: the review approved itself

print("\na recurring chore does not pile up")
clean()
ids = [add(tpl=7, day=d) for d in range(3)]
tick(at("20:05", 0))
tick(at("09:00", 1))
check("today's copy is an ordinary chore until its own time is up", row(ids[1]) == ("pending", 0, 1, ""), row(ids[1]))
check("while it is being reminded of, yesterday's is not asked about", asked(1, "19:00", "20:00") == [])
p = tick(at("20:05", 1))
check("then there is one, due twice", row(ids[0]) == ("pending", 1, 2, "") and row(ids[1]) is None,
      (row(ids[0]), row(ids[1])))
check("and it says so", p and p[0]["msg"] == "Platos: ya tocó 2 veces y falta que confirmes.", p)
tick(at("20:05", 2))
check("three times, still one", sql("SELECT COUNT(*), MAX(times_due) FROM tasks") == [(1, 3)])
other = add(tpl=7, who=MORA, day=2)
tick(at("20:10", 2))
check("another person's copy is their own", row(other) == ("pending", 1, 1, "") and row(ids[0])[2] == 3)
code, body = call("list?scope=today", TOMI)
got = [(x["title"], x["status"], x["waiting"], x["times_due"]) for x in body["tasks"]]
check("the list says it waits, and how many times", got == [("Platos", "pending", True, 3)], got)
code, _ = call("notify-action", TOMI, {"task_id": ids[2], "do": "complete"})
check("a button on the last copy's notification answers the one that waits",
      code == 200 and row(ids[0])[0] == "review", (code, row(ids[0])))
new = add(tpl=7, day=3)
tick(at("20:05", 3))
check("an answered one takes nothing more: the next starts at one", row(new) == ("pending", 1, 1, ""), row(new))
clean()
late = [add(tpl=9, day=d) for d in range(3)]
tick(at("09:00", 5))
check("several found at once become one, the oldest", row(late[0]) == ("pending", 1, 3, "")
      and sql("SELECT COUNT(*) FROM tasks") == [(1,)], sql("SELECT id, times_due FROM tasks"))

print("\nonly a parent ends it")
clean()
sql("INSERT INTO points_ledger (user, delta, reason, ref_type, created_at) VALUES (?, 100, 'x', 'ajuste', 0)", TOMI)
a, b, c, d = (add(f"C{i}", end="10:00", start="09:00") for i in range(4))
early = add("Luego", start="18:00", end="19:00")
tick(at("10:05"))
for path in ("close", "approve", "accept-excuse"):
    check(f"a child cannot {path}", call(path, TOMI, {"task_id": a})[0] == 403 and row(a)[0] == "pending")
code, body = call("review-queue", PARENT)
check("the parent's list has them apart from the ones to review",
      body["tasks"] == [] and {x["id"] for x in body["waiting"]} == {a, b, c, d}, body)
pushes.clear()
code, r = call("close", PARENT, {"task_id": a})
check("closed without the charge", code == 200 and row(a)[0] == "excused" and balance(TOMI) == 100, (r, balance(TOMI)))
check("  the child is told so", len(pushes) == 1 and pushes[0]["user"] == TOMI and "no se descontaron" in pushes[0]["msg"], pushes)
code, r = call("close", PARENT, {"task_id": b, "charge": True})
check("closed with it: half", code == 200 and r["charged"] == 5 and balance(TOMI) == 95, (r, balance(TOMI)))
check("  only `true` charges", call("close", PARENT, {"task_id": c, "charge": "no"})[1].get("charged") == 0
      and balance(TOMI) == 95)
check("a closed one cannot be charged again", call("close", PARENT, {"task_id": b, "charge": True})[0] == 409
      and balance(TOMI) == 95)
check("nor reopened by the child", call("revert", TOMI, {"task_id": b})[0] == 409 and row(b)[0] == "excused")
check("one whose time is not up cannot be closed", call("close", PARENT, {"task_id": early})[0] == 409)
check("a parent who knows it was done pays it", call("approve", PARENT, {"task_id": d})[0] == 200
      and balance(TOMI) == 105, balance(TOMI))
check("a closed one is asked about no more", asked(0, "10:10", "17:00") == [])

print("\na chore moved to another day")
clean()
t = add(end="10:00", start="09:00")
tick(at("10:05"))
with client.session_transaction() as s:
    s["user"], s["csrf_token"] = PARENT, "tok"
client.put(f"/tasks/api/tasks/{t}", json={"due_date": at("00:00", 1).date().isoformat()},
           headers={"X-CSRF-Token": "tok"})
check("waits for nothing", row(t) == ("pending", 0, 1, "") and tick(at("12:00")) == [], row(t))

print("\nthe parents' morning")
clean()
sql("DELETE FROM tasks_meta")
for d in range(2):
    add(tpl=7, day=d)
add("Cama", who=MORA, start=None, end=None)
add("Hoy", who=MORA, day=2)
now = at("07:05", 2)
tick(now)


def digest(when):
    pushes.clear()
    conn = A._tasks_conn()
    try:
        A._tasks_send_daily_digest(conn, when, when.date())
    finally:
        conn.close()
    return list(pushes)


sent = digest(now)
mine = [x for x in sent if x["user"] == PARENT]
check("one message, naming what waits", len(mine) == 1 and "Sin confirmar en casa:" in mine[0]["msg"]
      and "Tomi: Platos (tocó 2 veces)" in mine[0]["msg"] and "Mora: Cama" in mine[0]["msg"], mine)
check("that opens the list where it can be closed", mine[0]["click"] == A.tasks_link(review=True), mine)
kid = [x for x in sent if x["user"] == MORA]
check("a child's has only their own day", len(kid) == 1 and "Hoy" in kid[0]["msg"] and "casa" not in kid[0]["msg"], kid)
check("once a day", digest(at("12:00", 2)) == [])
clean()
sql("DELETE FROM tasks_meta")
check("nothing waiting, nothing sent", digest(at("07:05", 3)) == [])

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} FAILED: {failures}")
    raise SystemExit(1)
print("all checks passed")

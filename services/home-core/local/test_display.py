"""The wall display endpoint, GET /display/<profile>.

Run: python local/test_display.py   (needs Flask and Pillow; skips loudly without)

Pinned here:

- only a device with a live token gets the picture, and only for its own
  profile; a revoked token stops working without touching the others;
- the answer is a baseline JPEG of the profile's size, with an ETag over the pixels, and
  If-None-Match with that ETag is a 304;
- nothing outside the LAN gets in -- not an address outside the private ranges,
  not a request that came down the VPS proxy -- and gets a plain 404;
- the token is shown once and only its hash is stored; only admins manage them;
- the wall shows the house's pending chores, overdue first, without the stale
  copy of a daily chore that is back today;
- the e-ink minuta (`_menu_render`) keeps its size and format: the data was
  split out from it, not the pixels changed.

People are the invented household: Tomi and Mora (parents), Juana.
"""
import io
import json
import os
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
    import PIL  # noqa: F401
except ImportError:
    print("SKIP: Flask or Pillow is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-display-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
_repo_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_repo_i18n):
    shutil.copytree(_repo_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  HOMECORE_MEMBERS="user1,user2,user3", HOMECORE_ADMIN_MEMBERS="user1,user2",
                  FAMILY_FILE=os.path.join(dst, "family.json"))

TOMI, MORA, JUANA = "999000111", "999000222", "999000333"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    json.dump([{"username": TOMI, "member": "user1", "nanobot_id": 1},
               {"username": MORA, "member": "user2", "nanobot_id": 2},
               {"username": JUANA, "member": "user3", "nanobot_id": 3}], f)
with open(os.path.join(dst, "family.json"), "w", encoding="utf-8") as f:
    json.dump({"people": [
        {"person": "tomi", "member": "user1", "display_name": "Tomi", "parents": True, "active": True},
        {"person": "mora", "member": "user2", "display_name": "Mora", "parents": True, "active": True},
        {"person": "juana", "member": "user3", "display_name": "Juana", "parents": False, "active": True}],
        "groups": []}, f)

sys.path.insert(0, dst)
import app as A  # noqa: E402
from datetime import timedelta  # noqa: E402
from PIL import Image  # noqa: E402

A.init_device_db()
A.init_tasks_db()
A.init_menu_db()
A.app.config["TESTING"] = True
A._tasks_display_name = lambda login: {TOMI: "Tomi", MORA: "Mora", JUANA: "Juana"}.get(login, login)
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + repr(detail)}")
    if not cond:
        failures.append(label)


OUTSIDE = {"REMOTE_ADDR": "8.8.8.8"}


def admin_client(user=TOMI):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"] = user
        s["csrf_token"] = "tok"
    return c


CSRF = {"X-CSRF-Token": "tok"}


def create(label="Cocina", profile="crow7", user=TOMI):
    return admin_client(user).post("/display/api/devices", json={"label": label, "profile": profile},
                                   headers=CSRF)


def fetch(token, profile="crow7", headers=None, **kw):
    h = dict(headers or {})
    if token is not None:
        h["X-Device-Token"] = token
    return A.app.test_client().get(f"/display/{profile}", headers=h, **kw)


print("tokens")
r = create()
check("an admin creates a device token", r.status_code == 201, r.get_json())
tok, dev_id = r.get_json()["token"], r.get_json()["id"]
check("a non-admin cannot create one",
      create(user=JUANA).status_code == 403)
check("an unknown profile is refused", create(profile="epd99").status_code == 400)
check("a missing label is refused", create(label=" ").status_code == 400)
check("creating needs the CSRF token",
      admin_client().post("/display/api/devices", json={"label": "x", "profile": "crow7"}).status_code == 403)
listed = admin_client().get("/display/api/devices").get_json()["devices"]
check("the list never carries the token or its hash",
      listed and not any("token" in k for d in listed for k in d), listed)
conn = A._display_conn()
stored = [r[0] for r in conn.execute("SELECT token_hash FROM display_tokens")]
conn.close()
check("only the hash is stored", tok not in stored and A._hash_device_token(tok) in stored)

print("\nthe picture")
r = fetch(tok)
check("a live token gets 200", r.status_code == 200, r.status_code)
img = Image.open(io.BytesIO(r.data))
check("it is a JPEG of 800x480", r.mimetype == "image/jpeg" and img.format == "JPEG" and img.size == (800, 480),
      (r.mimetype, img.format, img.size))
check("  the panel can decode: baseline, with its length, under 400 KB",
      not img.info.get("progressive") and r.headers.get("Content-Length") == str(len(r.data)) and len(r.data) < 400 * 1024,
      (img.info.keys(), r.headers.get("Content-Length"), len(r.data)))
etag = r.headers.get("ETag")
check("it carries an ETag", bool(etag))
check("the same content has the same ETag", fetch(tok).headers.get("ETag") == etag)
r = fetch(tok, headers={"If-None-Match": etag})
check("If-None-Match with the ETag is a 304 with no body", r.status_code == 304 and not r.data, r.status_code)
check("a 304 still carries the ETag", r.headers.get("ETag") == etag)
r = fetch(tok, headers={"If-None-Match": '"stale"'})
check("a different ETag gets the picture", r.status_code == 200)
check("no token is 401", fetch(None).status_code == 401)
check("a wrong token is 401", fetch("nope").status_code == 401)
conn = A._display_conn()
seen = conn.execute("SELECT last_seen FROM display_tokens WHERE id = ?", (dev_id,)).fetchone()[0]
conn.close()
check("a poll records last_seen", seen is not None)

print("\nrevoking")
other = create(label="Pasillo").get_json()
r = admin_client().delete(f"/display/api/devices/{dev_id}", headers=CSRF)
check("an admin revokes one device", r.status_code == 200, r.get_json())
check("its token stops working", fetch(tok).status_code == 401)
check("the other device is untouched", fetch(other["token"]).status_code == 200)
check("revoking twice is a 404",
      admin_client().delete(f"/display/api/devices/{dev_id}", headers=CSRF).status_code == 404)
check("a non-admin cannot revoke",
      admin_client(JUANA).delete(f"/display/api/devices/{other['id']}", headers=CSRF).status_code == 403)

print("\nLAN only")
tok2 = other["token"]
check("a public address gets 404, token or not",
      fetch(tok2, environ_overrides=OUTSIDE).status_code == 404
      and fetch(None, environ_overrides=OUTSIDE).status_code == 404)
via_vps = {"X-Proxy-Secret": "p" * 32, "X-Proxy-User": TOMI}
check("a request that came down the VPS proxy gets 404",
      fetch(tok2, headers=via_vps).status_code == 404)
check("the device list is not reachable from outside either",
      admin_client().get("/display/api/devices", environ_overrides=OUTSIDE).status_code == 404)

print("\nprofiles")
check("a token for another profile's URL is refused", fetch(tok2, profile="epd42").status_code == 404)
A.DISPLAY_PROFILES["fake"] = (1, 1, A.DISPLAY_PROFILES["crow7"][2])
check("a token is bound to its own profile",
      A.app.test_client().get("/display/fake", headers={"X-Device-Token": tok2}).status_code == 403)
del A.DISPLAY_PROFILES["fake"]

print("\nthe chores on the wall")
today = A._tasks_today()
iso = lambda d: d.isoformat()  # noqa: E731
rows = [
    ("Sacar la basura", None, iso(today - timedelta(days=2)), JUANA, "pending"),
    ("Lavar los platos", "19:00", iso(today - timedelta(days=1)), JUANA, "pending"),
    ("Lavar los platos", "19:00", iso(today), JUANA, "pending"),
    ("Regar plantas", "08:30", iso(today), MORA, "pending"),
    ("Hecha", None, iso(today), MORA, "approved"),
    ("Por aprobar", None, iso(today), JUANA, "review"),
    ("Lejana", None, iso(today + timedelta(days=30)), MORA, "pending"),
    ("Pasado mañana", None, iso(today + timedelta(days=2)), TOMI, "pending"),
]
c = A._tasks_conn()
for title, start, due, who, status in rows:
    c.execute("INSERT INTO tasks (title, time_start, due_date, assignee, status, created_by, created_at) "
              "VALUES (?,?,?,?,?,?,0)", (title, start, due, who, status, TOMI))
c.close()
A._materialize_tasks = lambda day: None
from datetime import datetime  # noqa: E402
at = lambda h, m=0: datetime(today.year, today.month, today.day, h, m, tzinfo=A.TASKS_TZ)  # noqa: E731
c = A._tasks_conn()
c.execute("UPDATE tasks SET time_end = '10:00' WHERE title = 'Regar plantas'")
c.execute("UPDATE tasks SET time_end = '01:00' WHERE title = 'Lavar los platos'")
c.close()
rem = A._display_reminders(today, now=at(9))
titles = [r["title"] for r in rem]
check("overdue first, then today by time, then the week",
      titles == ["Sacar la basura", "Regar plantas", "Lavar los platos", "Pasado mañana"], titles)
check("a done chore, and one a month away, are not shown",
      "Hecha" not in titles and "Lejana" not in titles)
check("nor one waiting for a parent's approval", "Por aprobar" not in titles, titles)
late = {x["title"]: (x["when"], x["overdue"]) for x in A._display_reminders(today, now=at(22))}
check("one whose hours are over today stays, waiting for an answer", late["Regar plantas"] == ("¿Hecha?", True), late)
check("  and one that runs past midnight is not late yet", late["Lavar los platos"] == ("Hoy 19:00", False), late)
check("yesterday's copy of a daily chore is dropped when today's exists",
      sum(t == "Lavar los platos" for t in titles) == 1)
check("each row says who", rem[0]["who"] == "Juana" and rem[0]["overdue"] is True, rem[0])
c = A._tasks_conn()
c.execute("UPDATE tasks SET times_due = 3 WHERE title = 'Sacar la basura'")
c.close()
check("one due several times is one row that says so",
      [r["title"] for r in A._display_reminders(today, now=at(9))][0] == "Sacar la basura ×3")
check("the text has no clock in it", rem[1]["when"] == "Hoy 08:30", rem[1])
many = [{"title": f"L{i}", "overdue": True} for i in range(5)] + [{"title": f"P{i}", "overdue": False} for i in range(5)]
pick = lambda x, n: [y["title"] for y in A._display_pick(x, n)]  # noqa: E731
check("when they do not all fit, tonight's are not pushed off by the late ones",
      pick(many, 6) == ["L2", "L3", "L4", "P0", "P1", "P2"] and pick(many[:5], 6) == ["L0", "L1", "L2", "L3", "L4"]
      and pick(many[4:], 6) == ["L4", "P0", "P1", "P2", "P3", "P4"] and pick(many[:7], 6) == ["L1", "L2", "L3", "L4", "P0", "P1"],
      (pick(many, 6), pick(many[:7], 6)))
before = fetch(tok2).headers["ETag"]
c = A._tasks_conn()
c.execute("UPDATE tasks SET status = 'approved' WHERE title = 'Regar plantas'")
c.close()
check("a chore done changes the picture", fetch(tok2).headers["ETag"] != before)

print("\nthe e-ink minuta is as it was")
em = A._menu_render()
check("still 400x300, 1 bit", em.size == (400, 300) and em.mode == "1", (em.size, em.mode))

print()
if failures:
    print(f"{len(failures)} FAILED")
    raise SystemExit(1)
print("all passed")
